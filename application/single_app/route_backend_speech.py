# route_backend_speech.py
"""
Backend routes for speech-to-text functionality.
"""
from config import *
from flask import jsonify, request
from functions_appinsights import log_event
from functions_authentication import admin_required, login_required, user_required, get_current_user_id
from functions_debug import debug_print
from functions_documents import _get_speech_config, _transcribe_audio_with_fast_api
from functions_live_dictation import (
    HUB_SEND_TIMEOUT_SECONDS,
    MAX_MESSAGE_BYTES,
    PROBE_MAX_MESSAGE_BYTES,
    LiveDictationRun,
    LiveSessionLimiter,
    drive_live_dictation,
    get_live_dictation_hub,
    live_dictation_not_configured_reason,
    open_live_transcription_session,
    run_connection_probe,
)
from functions_settings import get_settings
from functions_ai_connections import AIConnectionError
from functions_speech_capabilities import TRANSCRIPTION_CAPABILITY
from functions_speech_connections import resolve_speech_binding, transcribe_with_speech_model
from functions_wsgi_websocket import (
    WebSocketClosed,
    WsgiWebSocket,
    closed_response,
    is_websocket_upgrade,
    websocket_available,
)
from swagger_wrapper import swagger_route, get_auth_security
import azure.cognitiveservices.speech as speechsdk
import logging
import os
import tempfile
import threading
import time

try:
    from pydub import AudioSegment
    PYDUB_AVAILABLE = True
except ImportError:
    PYDUB_AVAILABLE = False
    log_event("[SPEECH] pydub not available; audio conversion may fail for non-WAV formats.", debug_only=True)


def _transcribe_wav_with_speech_sdk(temp_audio_path, settings, speech_endpoint, speech_locale):
    """Fallback transcription using Azure Speech SDK continuous recognition."""
    speech_config = _get_speech_config(settings, speech_endpoint, speech_locale)
    audio_config = speechsdk.AudioConfig(filename=temp_audio_path)
    speech_recognizer = speechsdk.SpeechRecognizer(
        speech_config=speech_config,
        audio_config=audio_config,
    )

    audio_file_size = os.path.getsize(temp_audio_path)
    debug_print(f"[SPEECH] Audio file size: {audio_file_size} bytes")

    try:
        debug_print("[SPEECH] Starting continuous recognition for longer audio...")

        all_results = []
        done = threading.Event()
        failed = threading.Event()

        def handle_recognized(evt):
            """Handle recognized speech events"""
            if evt.result.reason == speechsdk.ResultReason.RecognizedSpeech and evt.result.text:
                all_results.append(evt.result.text.strip())

        def handle_canceled(evt):
            """Handle cancellation events"""
            if evt.reason == speechsdk.CancellationReason.Error:
                failed.set()
                log_event(
                    "[SPEECH] Speech SDK recognition failed.",
                    extra={"failure_code": "speech_sdk_canceled"},
                    level=logging.ERROR,
                )
            elif evt.reason != speechsdk.CancellationReason.EndOfStream:
                failed.set()
                log_event(
                    "[SPEECH] Speech SDK recognition was interrupted.",
                    extra={"failure_code": "speech_sdk_interrupted"},
                    level=logging.ERROR,
                )
            done.set()

        def handle_session_stopped(evt):
            """Handle session stopped events"""
            debug_print("[SPEECH] Session stopped")
            done.set()

        speech_recognizer.recognized.connect(handle_recognized)
        speech_recognizer.canceled.connect(handle_canceled)
        speech_recognizer.session_stopped.connect(handle_session_stopped)

        try:
            speech_recognizer.start_continuous_recognition()
            completed = done.wait(timeout=120)
        finally:
            speech_recognizer.stop_continuous_recognition()

        if failed.is_set():
            raise RuntimeError("Speech recognition failed. Please try again.")
        if not completed:
            log_event(
                "[SPEECH] Speech SDK recognition timed out.",
                extra={"failure_code": "speech_sdk_timeout"},
                level=logging.ERROR,
            )
            raise TimeoutError("Speech recognition timed out. Please try again.")
        debug_print(f"[SPEECH] Recognition complete. Recognized {len(all_results)} segments")
        return [segment for segment in all_results if segment]
    finally:
        try:
            if speech_recognizer:
                speech_recognizer.recognized.disconnect_all()
                speech_recognizer.canceled.disconnect_all()
                speech_recognizer.session_stopped.disconnect_all()
                time.sleep(0.1)
                debug_print("[SPEECH] Speech recognizer cleanup complete")
        except Exception as recognizer_cleanup_error:
            log_event(
                "[SPEECH] Error during Speech SDK recognizer cleanup.",
                extra={"error_type": type(recognizer_cleanup_error).__name__},
                debug_only=True,
            )


def _transcribe_chat_wav(temp_audio_path, settings, speech_endpoint, speech_locale):
    """
    Transcribe a chat/dictation WAV clip using Azure Speech Fast Transcription API
    on the configured endpoint when available, falling back to Speech SDK.
    """
    normalized_endpoint = (speech_endpoint or "").strip().rstrip("/")
    if AZURE_ENVIRONMENT not in ("usgovernment", "custom"):
        try:
            log_event(
                "[SPEECH] Attempting Fast Transcription API for voice dictation.",
                extra={"locale": speech_locale},
                debug_only=True,
            )
            phrases = _transcribe_audio_with_fast_api(
                temp_audio_path,
                "recording.wav",
                "audio/wav",
                settings,
                normalized_endpoint,
                speech_locale,
            )
            return [phrase for phrase in phrases if phrase]
        except Exception as fast_err:
            log_event(
                "[SPEECH] Fast Transcription API unavailable for voice dictation; falling back to Speech SDK.",
                extra={"error_type": type(fast_err).__name__},
                debug_only=True,
            )

    return _transcribe_wav_with_speech_sdk(
        temp_audio_path,
        settings,
        normalized_endpoint,
        speech_locale,
    )


def register_route_backend_speech(bp):
    """Register speech-to-text routes"""

    # Live sessions in this process. They run on the process's live dictation hub thread, not
    # on request threads, so the cap is about Speech SDK resources rather than gunicorn threads.
    live_session_limiter = LiveSessionLimiter()

    # websocket=True: Werkzeug routes WebSocket handshakes only to rules marked for them.
    @bp.route('/api/speech/live', methods=['GET'], websocket=True)
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def live_dictation_socket():
        """
        Live dictation over one WebSocket: the browser sends microphone audio, SimpleChat
        recognizes it with its own Speech configuration and sends the words back as they form.

        The browser never connects to the Speech service. When this route cannot serve a session
        (voice input off, not a WebSocket request, too many sessions, or the service fails to
        start) the browser records and uploads instead. See functions_live_dictation.py for the
        message protocol.
        """
        user_id = get_current_user_id()
        settings = get_settings()
        if not settings.get('enable_speech_to_text_input', False):
            return jsonify({
                'success': False,
                'error': 'Speech-to-text chat input is not enabled'
            }), 403
        if live_dictation_not_configured_reason(settings) == 'transcription_model_selected':
            # A transcription model chosen in AI Connections handles dictation; the browser
            # records and uploads to it instead.
            return jsonify({'success': False, 'error': 'Live dictation is not used with the selected transcription model'}), 409

        environ = request.environ
        if not is_websocket_upgrade(environ) or not websocket_available(environ):
            return jsonify({'success': False, 'error': 'A WebSocket connection is required'}), 400

        if not live_session_limiter.acquire(user_id):
            log_event(
                "[SPEECH] Live dictation refused: session limit reached.",
                extra={"user_id": user_id, "failure_code": "live_session_limit"},
                level=logging.WARNING,
            )
            return jsonify({'success': False, 'error': 'Too many live dictation sessions'}), 429

        connection = None
        run = None
        handed_off = False
        started = time.monotonic()

        def session_ended(outcome):
            live_session_limiter.release(user_id)
            log_event(
                "[SPEECH] Live dictation session ended.",
                extra={
                    "user_id": user_id,
                    "outcome": outcome,
                    "duration_seconds": round(time.monotonic() - started, 1),
                },
                debug_only=True,
            )

        try:
            connection = WsgiWebSocket.accept(environ, max_message_bytes=MAX_MESSAGE_BYTES)
            if connection is None:
                return jsonify({'success': False, 'error': 'WebSocket handshake failed'}), 400

            run = LiveDictationRun(
                connection,
                lambda emit: open_live_transcription_session(
                    settings, emit, _get_speech_config, speechsdk,
                ),
                WebSocketClosed,
            )
            # Starting recognition is the one slow step; it runs here, then the session moves
            # to this process's hub and this thread goes back to serving requests.
            if run.start():
                if connection.can_hand_off():
                    connection.hand_off(HUB_SEND_TIMEOUT_SECONDS)
                    get_live_dictation_hub().add(run, connection, on_end=session_ended)
                    handed_off = True
                else:
                    drive_live_dictation(run)
        except Exception as session_error:
            log_event(
                "[SPEECH] Live dictation session failed.",
                extra={"user_id": user_id, "error_type": type(session_error).__name__},
                level=logging.WARNING,
            )
        finally:
            if not handed_off:
                if run is not None:
                    run.close()
                if connection is not None:
                    connection.close()
                session_ended(run.outcome if run is not None else None)
        if connection is None:
            return jsonify({'success': False, 'error': 'Live dictation could not start'}), 500
        return closed_response(connection)
    
    @bp.route('/api/admin/speech/live-check', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def live_dictation_admin_check():
        """
        For the admin connection test: whether the saved settings let live dictation run.
        Returns ``{"configured": bool, "reason": "speech_input_off" | "endpoint_missing" | null}``.
        """
        reason = live_dictation_not_configured_reason(get_settings())
        return jsonify({'configured': reason is None, 'reason': reason})

    # websocket=True: Werkzeug routes WebSocket handshakes only to rules marked for them.
    @bp.route('/api/admin/speech/live-probe', methods=['GET'], websocket=True)
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def live_dictation_admin_probe():
        """
        The admin connection test: a WebSocket along the same path as users' dictation that
        answers one ping and closes. It opens no Speech session and takes no audio, so it shows
        only whether App Service and any gateway in front of SimpleChat pass WebSockets.
        """
        environ = request.environ
        if not is_websocket_upgrade(environ) or not websocket_available(environ):
            return jsonify({'success': False, 'error': 'A WebSocket connection is required'}), 400

        connection = None
        outcome = None
        try:
            connection = WsgiWebSocket.accept(environ, max_message_bytes=PROBE_MAX_MESSAGE_BYTES)
            if connection is None:
                return jsonify({'success': False, 'error': 'WebSocket handshake failed'}), 400
            outcome = run_connection_probe(connection, WebSocketClosed)
        except Exception as probe_error:
            log_event(
                "[SPEECH] Live dictation connection test failed.",
                extra={"error_type": type(probe_error).__name__},
                level=logging.WARNING,
            )
        finally:
            if connection is not None:
                connection.close()
        log_event(
            "[SPEECH] Live dictation connection test.",
            extra={"user_id": get_current_user_id(), "outcome": outcome},
            debug_only=True,
        )
        if connection is None:
            return jsonify({'success': False, 'error': 'The connection test could not run'}), 500
        return closed_response(connection)

    @bp.route('/api/speech/transcribe-chat', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def transcribe_chat_audio():
        """
        Transcribe audio from chat speech input.
        Expects audio blob in 'audio' field of FormData.
        Returns JSON with transcribed text or error.
        """
        user_id = get_current_user_id()
        
        # Get settings
        settings = get_settings()
        
        # Check if speech-to-text chat input is enabled
        if not settings.get('enable_speech_to_text_input', False):
            return jsonify({
                'success': False,
                'error': 'Speech-to-text chat input is not enabled'
            }), 403
        
        # Check if audio file was provided
        if 'audio' not in request.files:
            return jsonify({
                'success': False,
                'error': 'No audio file provided'
            }), 400
        
        audio_file = request.files['audio']
        
        if audio_file.filename == '':
            return jsonify({
                'success': False,
                'error': 'Empty audio file'
            }), 400
        
        # Save audio to temporary WAV file
        temp_audio_path = None
        
        try:
            # Create temporary file for uploaded audio (always WAV from frontend)
            with tempfile.NamedTemporaryFile(delete=False, suffix='.wav') as temp_audio:
                audio_file.save(temp_audio.name)
                temp_audio_path = temp_audio.name
            
            speech_endpoint = (settings.get('speech_service_endpoint') or '').strip()
            speech_locale = settings.get('speech_service_locale', 'en-US')

            # A transcription model chosen in AI Connections replaces the Speech settings.
            try:
                transcription_binding = resolve_speech_binding(settings, TRANSCRIPTION_CAPABILITY)
            except AIConnectionError as binding_error:
                return jsonify({'success': False, 'error': binding_error.public_message}), 503
            if transcription_binding is not None:
                phrases = transcribe_with_speech_model(
                    transcription_binding, settings, temp_audio_path, 'recording.wav', 'audio/wav', speech_locale,
                )
                combined_text = ' '.join(phrases).strip()
                if combined_text:
                    return jsonify({'success': True, 'text': combined_text})
                return jsonify({'success': False, 'error': 'No speech could be recognized'})

            if not speech_endpoint:
                return jsonify({
                    'success': False,
                    'error': 'Speech service endpoint not configured'
                }), 500
            
            all_results = _transcribe_chat_wav(
                temp_audio_path,
                settings,
                speech_endpoint,
                speech_locale,
            )
            
            if all_results:
                combined_text = ' '.join(all_results).strip()
                debug_print(f"[SPEECH] Combined text length: {len(combined_text)} characters")
                return jsonify({
                    'success': True,
                    'text': combined_text
                })
            else:
                debug_print("[SPEECH] No speech recognized")
                return jsonify({
                    'success': False,
                    'error': 'No speech could be recognized'
                })
                
        except Exception as e:
            log_event(
                "[SPEECH] Error transcribing chat audio.",
                extra={"user_id": user_id, "error_type": type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({
                'success': False,
                'error': 'Failed to transcribe audio. Please try again.'
            }), 500
            
        finally:
            # Clean up temporary files
            if temp_audio_path and os.path.exists(temp_audio_path):
                try:
                    os.remove(temp_audio_path)
                except PermissionError:
                    try:
                        time.sleep(0.2)
                        os.remove(temp_audio_path)
                    except Exception:
                        log_event(
                            "[SPEECH] Temp audio file still locked; OS will clean up.",
                            debug_only=True,
                        )
                except Exception as cleanup_error:
                    log_event(
                        "[SPEECH] Error cleaning up temporary audio file.",
                        extra={"error_type": type(cleanup_error).__name__},
                        debug_only=True,
                    )
