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
that has never heard of the session. A WebSocket is one TCP connection to one process for its
whole life.

Threads: the request thread authenticates, completes the handshake and starts recognition, then
hands the connection to this process's ``LiveDictationHub`` and goes back to serving requests.
One hub thread per process drives every live session (reading audio, relaying words, timing out),
so a session does not hold a request thread while the user talks. Recognizer callbacks run on
the Speech SDK's own threads and only queue events. Closing a recognizer can block, so it runs on
a small closer pool. Where the connection cannot be handed over (the development server, or TLS
terminated by gunicorn itself), the request thread drives the session instead.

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
import selectors
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from functions_appinsights import log_event
from functions_speech_capabilities import TRANSCRIPTION_SELECTION_KEY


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
MAX_SESSIONS_PER_USER = 2
# Live sessions per worker process. Sessions run on the hub thread, not request threads, so
# the bound is the Speech SDK's per-recognizer cost: about 0.6 MB and 3 native threads each.
DEFAULT_MAX_SESSIONS_PER_PROCESS = 64
RECEIVE_POLL_SECONDS = 0.05
# How long one send to a browser may block the hub before that session is dropped.
HUB_SEND_TIMEOUT_SECONDS = 5
# Threads that close recognizers and sockets, so a slow close never stalls the hub.
HUB_CLOSER_THREADS = 4


def _default_process_session_cap():
    configured = os.environ.get("SIMPLECHAT_LIVE_DICTATION_MAX_SESSIONS")
    if configured:
        try:
            return max(0, int(configured))
        except ValueError:
            # Not a number: use the default rather than refuse every session.
            pass
    return DEFAULT_MAX_SESSIONS_PER_PROCESS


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
            # The push stream may already be closed (Stop ends it first); closing the
            # recognizer below is what releases its resources.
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
                    # A signal the recognizer already tore down has nothing left to release.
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


# The classic pages' live dictation module, built with the V2 UI into static/v2 (not committed).
CLASSIC_BUNDLE_PATH = "v2/classic/live-dictation.js"


def classic_bundle_url(static_folder, url_for, version):
    """
    The URL of the classic pages' live dictation module, or None when this deployment has no
    V2 build. The pages record and upload when it is None, instead of requesting a missing file.
    """
    if not static_folder or not os.path.isfile(os.path.join(static_folder, *CLASSIC_BUNDLE_PATH.split("/"))):
        return None
    return f"{url_for('static', filename=CLASSIC_BUNDLE_PATH)}?v={version}"


def live_dictation_not_configured_reason(settings):
    """Why live dictation cannot run with these settings, or None when it can."""
    if not settings.get("enable_speech_to_text_input", False):
        return "speech_input_off"
    selection = settings.get(TRANSCRIPTION_SELECTION_KEY)
    if isinstance(selection, dict) and selection.get("endpoint_id") and selection.get("model_id"):
        # Dictation is transcribed by the model chosen in AI Connections; live recognition runs
        # only on the Azure Speech settings, so voice input records and uploads to that model.
        return "transcription_model_selected"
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


class LiveDictationRun:
    """
    One live session's state, advanced by whichever thread drives it: the hub, or the request
    thread where the connection cannot be handed over. ``start`` runs once on the request
    thread; then ``handle`` takes each browser message and ``tick`` moves time on. ``done``
    becomes true when the session is over; ``close`` then releases the recognizer.
    """

    def __init__(self, ws, open_session, closed_error, clock=time.monotonic,
                 max_seconds=MAX_SESSION_SECONDS, idle_seconds=IDLE_TIMEOUT_SECONDS,
                 finish_seconds=FINISH_TIMEOUT_SECONDS):
        self.ws = ws
        self._open_session = open_session
        self.closed_error = closed_error
        self.clock = clock
        self.max_seconds = max_seconds
        self.idle_seconds = idle_seconds
        self.finish_seconds = finish_seconds
        self.events = queue.Queue()
        self.session = None
        self.outcome = None
        self.done = False
        self.finishing_until = None
        self._finish_outcome = None
        self.started_at = None
        self.last_audio = None

    @property
    def finishing(self):
        return self.finishing_until is not None

    def _end(self, outcome):
        self.done = True
        self.outcome = outcome

    def start(self):
        """Open and start recognition, then tell the browser. False when the session ended."""
        try:
            self.session = self._open_session(self.events.put)
            self.session.start()
        except LiveDictationUnavailable as unavailable:
            self._send_or_end({"type": "error", "reason": unavailable.reason})
            self._end(unavailable.reason)
            return False
        except Exception as start_error:
            log_event(
                "[SPEECH] Live dictation could not start.",
                extra={"error_type": type(start_error).__name__},
                level=logging.WARNING,
            )
            self._send_or_end({"type": "error", "reason": "start_failed"})
            self._end("start_failed")
            return False
        self.started_at = self.last_audio = self.clock()
        return self._send_or_end({"type": "ready"})

    def _send_or_end(self, event):
        try:
            _send(self.ws, event)
            return True
        except self.closed_error:
            self._end("disconnected")
            return False

    def _drain(self):
        while not self.done:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                return
            self._send_or_end(event)

    def finish(self, outcome):
        """No more audio: deliver the utterance in flight, then say done."""
        if self.done or self.finishing:
            return
        self._finish_outcome = outcome
        self.finishing_until = self.clock() + self.finish_seconds
        try:
            self.session.end_audio()
        except Exception:
            # Ending audio twice, or after the service stopped, is harmless: the finish
            # deadline below still sends done.
            pass

    def handle(self, message):
        """One message from the browser."""
        if self.done:
            return
        if isinstance(message, (bytes, bytearray)):
            if self.finishing:
                return
            if len(message) > MAX_MESSAGE_BYTES:
                self._send_or_end({"type": "error", "reason": "message_too_large"})
                self._end("message_too_large")
                return
            self.session.write(bytes(message))
            self.last_audio = self.clock()
            return
        try:
            control = json.loads(message)
        except (TypeError, ValueError):
            return
        kind = control.get("type") if isinstance(control, dict) else None
        if kind == "cancel":
            self._end("cancelled")
        elif kind == "stop":
            self.finish("stopped")

    def tick(self):
        """Relay what the recognizer said and apply the time limits."""
        if self.done:
            return
        self._drain()
        if self.done:
            return
        if self.finishing:
            if self.session.stopped() or self.clock() >= self.finishing_until:
                self._drain()
                if not self.done:
                    self._send_or_end({"type": "done"})
                    self._end(self._finish_outcome)
            return
        if self.session.stopped():
            # The service ended the session without being asked (a credential or network
            # failure can end it without a cancellation): the browser keeps any words it has
            # and otherwise records instead.
            log_event(
                "[SPEECH] Live dictation recognition stopped unexpectedly.",
                extra={"failure_code": "live_recognition_stopped"},
                level=logging.WARNING,
            )
            self._send_or_end({"type": "error", "reason": "recognition_stopped"})
            self._end("recognition_stopped")
            return
        now = self.clock()
        if now - self.started_at >= self.max_seconds:
            if self._send_or_end({"type": "limit"}):
                self.finish("limit")
            return
        if now - self.last_audio >= self.idle_seconds:
            self.finish("idle")

    def close(self):
        """Release the recognizer. May block; the hub runs it on its closer pool."""
        if self.session is not None:
            session, self.session = self.session, None
            session.close()


def run_live_dictation(ws, open_session, closed_error, clock=time.monotonic, sleep=time.sleep,
                       max_seconds=MAX_SESSION_SECONDS, idle_seconds=IDLE_TIMEOUT_SECONDS,
                       finish_seconds=FINISH_TIMEOUT_SECONDS):
    """
    Drive one live session on the calling thread until it ends. Used where the connection
    cannot be handed to the hub (the development server, TLS in gunicorn) and by tests.
    The recognizer is closed on every way out. Returns how the session ended.
    """
    run = LiveDictationRun(ws, open_session, closed_error, clock=clock, max_seconds=max_seconds,
                           idle_seconds=idle_seconds, finish_seconds=finish_seconds)
    try:
        if run.start():
            drive_live_dictation(run, sleep=sleep)
        return run.outcome
    finally:
        run.close()


def drive_live_dictation(run, sleep=time.sleep):
    """Advance a started run on the calling thread until it is done."""
    while True:
        run.tick()
        if run.done:
            return
        if run.finishing:
            sleep(RECEIVE_POLL_SECONDS)
            continue
        try:
            message = run.ws.receive(timeout=RECEIVE_POLL_SECONDS)
        except run.closed_error:
            run._end("disconnected")
            return
        if message is not None:
            run.handle(message)


class LiveDictationHub:
    """
    Drives every live session in this process from one thread.

    The request thread completes the handshake, starts recognition and calls ``add``; from then
    on the hub reads each socket when it has data, relays recognizer events and applies the
    limits. A session that ends is closed on a small pool, and ``on_end(outcome)`` runs there.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._selector = selectors.DefaultSelector()
        self._wake_read, self._wake_write = socket.socketpair()
        self._wake_read.setblocking(False)
        self._selector.register(self._wake_read, selectors.EVENT_READ, None)
        self._incoming = queue.Queue()
        self._runs = {}
        # Sessions the hub has let go of whose recognizer, socket and on_end have not finished
        # on the closer pool yet. A session counts as active until then.
        self._closing = 0
        self._lock = threading.Lock()
        self._settled = threading.Condition(self._lock)
        self._draining = False
        self._closer = ThreadPoolExecutor(
            max_workers=HUB_CLOSER_THREADS, thread_name_prefix="live-dictation-close",
        )
        self._thread = threading.Thread(target=self._loop, name="live-dictation-hub", daemon=True)
        self._thread.start()

    def add(self, run, ws, on_end=None):
        """Take over a started run whose socket ``ws`` the hub now owns."""
        with self._lock:
            self._runs[id(run)] = (run, ws, on_end)
        self._incoming.put((run, ws))
        self._wake()

    def active(self):
        """Sessions not yet fully over: still running, or still closing."""
        with self._lock:
            return len(self._runs) + self._closing

    def _wake(self):
        try:
            self._wake_write.send(b"\0")
        except OSError:
            # The wake pipe is full, so a wake is already pending; the hub also wakes on
            # its own every poll interval.
            pass

    def drain(self, timeout):
        """Finish every session (deliver what was said, then done) and wait for them to end."""
        self._draining = True
        self._wake()
        return self.wait_until_idle(timeout)

    def wait_until_idle(self, timeout):
        """
        Wait until every session is fully over: recognizer and socket closed and on_end run, not
        only released by the hub. Returns how many are still active (0 when idle).
        """
        deadline = time.monotonic() + timeout
        with self._settled:
            while self._runs or self._closing:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._settled.wait(remaining)
            return len(self._runs) + self._closing

    def _register_incoming(self):
        while True:
            try:
                run, ws = self._incoming.get_nowait()
            except queue.Empty:
                return
            try:
                self._selector.register(ws.sock, selectors.EVENT_READ, (run, ws))
            except (ValueError, OSError):
                run._end("disconnected")

    def _read(self, run, ws):
        """Everything the browser sent that is ready now. A failure ends only this session."""
        try:
            message = ws.receive(timeout=0)
            while message is not None and not run.done:
                run.handle(message)
                message = ws.receive(timeout=0)
        except run.closed_error:
            run._end("disconnected")
        except Exception as session_error:
            log_event(
                "[SPEECH] Live dictation session failed.",
                extra={"error_type": type(session_error).__name__},
                level=logging.WARNING,
            )
            run._end("failed")

    def _loop(self):
        while True:
            try:
                self._turn()
            except Exception as hub_error:
                # One bad session must not stop the others.
                log_event(
                    "[SPEECH] Live dictation hub error.",
                    extra={"error_type": type(hub_error).__name__},
                    level=logging.WARNING,
                )
                time.sleep(RECEIVE_POLL_SECONDS)

    def _turn(self):
        self._register_incoming()
        for key, _mask in self._selector.select(timeout=RECEIVE_POLL_SECONDS):
            if key.data is None:
                try:
                    while self._wake_read.recv(4096):
                        continue
                except OSError:
                    # BlockingIOError: the wake pipe is empty, which is what draining it means.
                    pass
                continue
            run, ws = key.data
            self._read(run, ws)
        with self._lock:
            runs = list(self._runs.values())
        for run, ws, on_end in runs:
            if self._draining and not run.done:
                run.finish("shutdown")
            try:
                run.tick()
            except Exception as session_error:
                log_event(
                    "[SPEECH] Live dictation session failed.",
                    extra={"error_type": type(session_error).__name__},
                    level=logging.WARNING,
                )
                run._end("failed")
            if run.done:
                self._retire(run, ws, on_end)

    def _retire(self, run, ws, on_end):
        try:
            self._selector.unregister(ws.sock)
        except (KeyError, ValueError, OSError):
            # Never registered (it ended before the hub took it) or its socket is already
            # closed; either way the selector no longer watches it.
            pass
        with self._lock:
            self._runs.pop(id(run), None)
            self._closing += 1
        self._closer.submit(self._close, run, ws, on_end)

    def _close(self, run, ws, on_end):
        try:
            self._release(run, ws, on_end)
        finally:
            with self._settled:
                self._closing -= 1
                self._settled.notify_all()

    @staticmethod
    def _release(run, ws, on_end):
        try:
            run.close()
        except Exception as close_error:
            log_event(
                "[SPEECH] Live dictation recognizer did not close cleanly.",
                extra={"error_type": type(close_error).__name__},
                level=logging.WARNING,
            )
        try:
            ws.close()
        except Exception:
            # The browser has usually gone already; close() still releases the socket handle
            # on its own error paths.
            pass
        if on_end is not None:
            try:
                on_end(run.outcome)
            except Exception as end_error:
                # on_end releases the session limit; a failure here would leave a slot taken.
                log_event(
                    "[SPEECH] Live dictation session cleanup failed.",
                    extra={"error_type": type(end_error).__name__},
                    level=logging.ERROR,
                )


_hub = None
_hub_lock = threading.Lock()


def get_live_dictation_hub():
    """This process's hub, started on first use (after gunicorn forks, never before)."""
    global _hub
    with _hub_lock:
        if _hub is None:
            _hub = LiveDictationHub()
        return _hub


def drain_live_dictation_sessions(timeout=FINISH_TIMEOUT_SECONDS + 2):
    """For gunicorn's worker_exit: let open sessions finish before the worker goes away."""
    hub = _hub
    if hub is None or not hub.active():
        return 0
    return hub.drain(timeout)
