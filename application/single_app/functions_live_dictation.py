# functions_live_dictation.py
"""
Live dictation: the browser streams microphone audio to SimpleChat, which recognizes it.

The browser never talks to the transcription service. Most deployments put Speech on a private
network that only SimpleChat can reach, so the audio goes over one WebSocket to SimpleChat, and
SimpleChat feeds it to Azure Speech with its own credentials (key or managed identity, any
cloud), exactly as the record-and-upload path does. Interim and final text come back on the same
WebSocket.

One connection carries both directions on purpose. App Service runs SimpleChat on several
instances without session affinity, and each instance runs several gunicorn worker processes.
A recognizer lives in one process, so audio sent as separate requests could reach a process
that has never heard of the session. A WebSocket is one TCP connection, held by one thread of
one process for its whole life.

Protocol (``/api/speech/live``):

    browser -> server   binary: 16 kHz mono 16-bit little-endian PCM, about 250 ms a message
                        text:   {"type": "stop"}    finish: deliver the utterance in flight
                                {"type": "cancel"}  stop at once
    server -> browser   {"type": "ready"}                     recognition has started
                        {"type": "interim", "text": "..."}    hypothesis for the utterance
                        {"type": "final", "text": "..."}      final text ("" = nothing heard)
                        {"type": "limit"}                      session length reached; finishing
                        {"type": "error", "reason": "..."}    recognition failed or ended; the
                                                               server closes
                        {"type": "done"}                       finished; the server closes

``open_live_transcription_session`` is the provider seam: it returns an object with
``start / write / end_audio / stopped / close`` and reports through ``emit``. A later
transcription provider adds a branch there; the route, the loop and the browser stay the same.
"""

import json
import logging
import os
import queue
import threading
import time

from functions_appinsights import log_event


LIVE_PROVIDER_AZURE_SPEECH = "azure_speech"

SAMPLE_RATE = 16000
# Longest session; the browser finishes cleanly when told it was reached.
MAX_SESSION_SECONDS = 180
# A browser that stops sending audio for this long has gone away.
IDLE_TIMEOUT_SECONDS = 10
# How long Stop waits for the utterance in flight.
FINISH_TIMEOUT_SECONDS = 4
# Messages are about 8 KB; anything over two seconds of audio is not this client.
MAX_MESSAGE_BYTES = SAMPLE_RATE * 2 * 2
# Each session holds one request thread for its length.
MAX_SESSIONS_PER_USER = 2
RECEIVE_POLL_SECONDS = 0.05


def _default_process_session_cap():
    threads = 16
    try:
        threads = int(os.environ.get("GUNICORN_THREADS") or threads)
    except ValueError:
        pass
    configured = os.environ.get("SIMPLECHAT_LIVE_DICTATION_MAX_SESSIONS")
    if configured:
        try:
            return max(0, int(configured))
        except ValueError:
            pass
    # Leave most request threads for everything else.
    return max(2, threads // 4)


class LiveDictationUnavailable(Exception):
    """Live dictation cannot run here; the browser records and uploads instead."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class LiveSessionLimiter:
    """Caps live sessions per user and per process. Counts are this process's only."""

    def __init__(self, per_user=MAX_SESSIONS_PER_USER, per_process=None):
        self.per_user = per_user
        self.per_process = _default_process_session_cap() if per_process is None else per_process
        self._lock = threading.Lock()
        self._by_user = {}
        self._total = 0

    def acquire(self, user_id):
        with self._lock:
            if self._total >= self.per_process or self._by_user.get(user_id, 0) >= self.per_user:
                return False
            self._by_user[user_id] = self._by_user.get(user_id, 0) + 1
            self._total += 1
            return True

    def release(self, user_id):
        with self._lock:
            count = self._by_user.get(user_id, 0)
            if count <= 1:
                self._by_user.pop(user_id, None)
            else:
                self._by_user[user_id] = count - 1
            self._total = max(0, self._total - 1)


class AzureSpeechLiveSession:
    """Continuous recognition over a push stream, with the server's Speech config."""

    def __init__(self, speech_config, emit, speechsdk):
        self._config = speech_config
        self._emit = emit
        self._sdk = speechsdk
        self._push = None
        self._recognizer = None
        self._started = False
        self._stopped = threading.Event()

    def start(self):
        sdk = self._sdk
        # Dictation mode understands spoken punctuation ("comma", "new line").
        self._config.enable_dictation()
        stream_format = sdk.audio.AudioStreamFormat(
            samples_per_second=SAMPLE_RATE, bits_per_sample=16, channels=1,
        )
        self._push = sdk.audio.PushAudioInputStream(stream_format=stream_format)
        audio_config = sdk.audio.AudioConfig(stream=self._push)
        self._recognizer = sdk.SpeechRecognizer(speech_config=self._config, audio_config=audio_config)

        def recognizing(evt):
            if evt.result.text:
                self._emit({"type": "interim", "text": evt.result.text})

        def recognized(evt):
            if evt.result.reason == sdk.ResultReason.RecognizedSpeech:
                self._emit({"type": "final", "text": evt.result.text or ""})
            elif evt.result.reason == sdk.ResultReason.NoMatch:
                self._emit({"type": "final", "text": ""})

        def canceled(evt):
            if evt.reason == sdk.CancellationReason.Error:
                self._emit({"type": "error", "reason": "recognition_failed"})
                log_event(
                    "[SPEECH] Live dictation recognition failed.",
                    extra={"failure_code": "live_recognition_canceled"},
                    level=logging.WARNING,
                )
            self._stopped.set()

        def session_stopped(_evt):
            self._stopped.set()

        self._recognizer.recognizing.connect(recognizing)
        self._recognizer.recognized.connect(recognized)
        self._recognizer.canceled.connect(canceled)
        self._recognizer.session_stopped.connect(session_stopped)
        self._recognizer.start_continuous_recognition_async().get()
        self._started = True

    def write(self, pcm):
        if self._push is not None and not self._stopped.is_set():
            self._push.write(pcm)

    def end_audio(self):
        """No more audio: the service finishes the utterance in flight, then stops."""
        if self._push is not None:
            self._push.close()
            self._push = None

    def stopped(self):
        return self._stopped.is_set()

    def close(self):
        recognizer = self._recognizer
        self._recognizer = None
        try:
            self.end_audio()
        except Exception:
            pass
        if recognizer is None:
            return
        try:
            if self._started:
                recognizer.stop_continuous_recognition()
        except Exception as stop_error:
            log_event(
                "[SPEECH] Live dictation recognizer did not stop cleanly.",
                extra={"error_type": type(stop_error).__name__},
                debug_only=True,
            )
        finally:
            for signal in (recognizer.recognizing, recognizer.recognized,
                           recognizer.canceled, recognizer.session_stopped):
                try:
                    signal.disconnect_all()
                except Exception:
                    pass


def open_live_transcription_session(settings, emit, speech_config_factory, speechsdk):
    """
    The provider seam: a live session for this deployment's transcription service.

    Uses the same Speech configuration as the upload path, so key and managed identity, and
    every cloud the upload path supports, work the same way.
    """
    endpoint = (settings.get("speech_service_endpoint") or "").strip().rstrip("/")
    if not endpoint:
        raise LiveDictationUnavailable("endpoint_missing")
    locale = (settings.get("speech_service_locale") or "en-US").strip() or "en-US"
    speech_config = speech_config_factory(settings, endpoint, locale)
    return AzureSpeechLiveSession(speech_config, emit, speechsdk)


# The admin connection test: how long to wait for the browser's ping.
PROBE_TIMEOUT_SECONDS = 5
PROBE_MAX_MESSAGE_BYTES = 1024


def live_dictation_not_configured_reason(settings):
    """Why live dictation cannot run with these settings, or None when it can."""
    if not settings.get("enable_speech_to_text_input", False):
        return "speech_input_off"
    if not (settings.get("speech_service_endpoint") or "").strip():
        return "endpoint_missing"
    return None


def run_connection_probe(ws, closed_error, clock=time.monotonic, timeout=PROBE_TIMEOUT_SECONDS):
    """
    The admin connection test on an accepted WebSocket: say ready, answer one ping, finish.

    No Speech session and no audio: it proves only that a WebSocket from the admin's browser
    reaches SimpleChat through whatever sits in front of it, as users' dictation must.
    """
    try:
        _send(ws, {"type": "ready"})
        deadline = clock() + timeout
        while clock() < deadline:
            message = ws.receive(timeout=RECEIVE_POLL_SECONDS)
            if message is None or isinstance(message, (bytes, bytearray)):
                continue
            try:
                kind = json.loads(message).get("type")
            except (AttributeError, TypeError, ValueError):
                continue
            if kind == "ping":
                _send(ws, {"type": "pong"})
                return "pong"
        return "timeout"
    except closed_error:
        return "disconnected"


def _send(ws, event):
    ws.send_text(json.dumps(event, separators=(",", ":")))


def _drain(events, ws):
    while True:
        try:
            event = events.get_nowait()
        except queue.Empty:
            return
        _send(ws, event)


def run_live_dictation(ws, open_session, closed_error, clock=time.monotonic, sleep=time.sleep,
                       max_seconds=MAX_SESSION_SECONDS, idle_seconds=IDLE_TIMEOUT_SECONDS,
                       finish_seconds=FINISH_TIMEOUT_SECONDS):
    """
    Run one live session on an accepted WebSocket until it finishes, is cancelled or drops.

    ``open_session(emit)`` returns the provider session. Recognizer callbacks arrive on the
    SDK's threads, so they only queue events; this thread alone writes to the socket. The
    recognizer is closed on every way out. Returns how the session ended, for logging.
    """
    events = queue.Queue()
    session = None
    try:
        try:
            session = open_session(events.put)
            session.start()
        except LiveDictationUnavailable as unavailable:
            _send(ws, {"type": "error", "reason": unavailable.reason})
            return unavailable.reason
        except Exception as start_error:
            log_event(
                "[SPEECH] Live dictation could not start.",
                extra={"error_type": type(start_error).__name__},
                level=logging.WARNING,
            )
            _send(ws, {"type": "error", "reason": "start_failed"})
            return "start_failed"

        _send(ws, {"type": "ready"})
        started = clock()
        last_audio = started
        outcome = None
        while outcome is None:
            _drain(events, ws)
            if session.stopped():
                # The service ended the session without being asked (a credential or network
                # failure can end it without a cancellation): the browser keeps any words it
                # has and otherwise records instead.
                log_event(
                    "[SPEECH] Live dictation recognition stopped unexpectedly.",
                    extra={"failure_code": "live_recognition_stopped"},
                    level=logging.WARNING,
                )
                _send(ws, {"type": "error", "reason": "recognition_stopped"})
                return "recognition_stopped"
            now = clock()
            if now - started >= max_seconds:
                _send(ws, {"type": "limit"})
                outcome = "limit"
                break
            if now - last_audio >= idle_seconds:
                outcome = "idle"
                break
            try:
                message = ws.receive(timeout=RECEIVE_POLL_SECONDS)
            except closed_error:
                return "disconnected"
            if message is None:
                continue
            if isinstance(message, (bytes, bytearray)):
                if len(message) > MAX_MESSAGE_BYTES:
                    _send(ws, {"type": "error", "reason": "message_too_large"})
                    return "message_too_large"
                session.write(bytes(message))
                last_audio = clock()
                continue
            try:
                control = json.loads(message)
            except (TypeError, ValueError):
                continue
            kind = control.get("type") if isinstance(control, dict) else None
            if kind == "cancel":
                return "cancelled"
            if kind == "stop":
                outcome = "stopped"

        # Finish: let the service deliver the utterance in flight, then say done.
        session.end_audio()
        deadline = clock() + finish_seconds
        while not session.stopped() and clock() < deadline:
            _drain(events, ws)
            sleep(RECEIVE_POLL_SECONDS)
        _drain(events, ws)
        _send(ws, {"type": "done"})
        return outcome
    except closed_error:
        return "disconnected"
    finally:
        if session is not None:
            session.close()
