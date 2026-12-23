#!/usr/bin/env python3
# test_live_dictation_streaming.py
"""
Functional test for live dictation streamed through SimpleChat.
Version: 1.0.299
Implemented in: 1.0.299

This test ensures that live dictation runs through SimpleChat rather than from the browser to
Azure Speech: the WebSocket adapter completes a real handshake and exchanges frames over a
socket, the session loop relays interim and final text, finishes on Stop, ends at once on
Cancel, times out an idle browser, enforces the session length, reports start failures, and
always closes the recognizer; the limiter caps sessions per user and per process; and the
route is gated, documented and covered by the same-origin boundary.
"""

import json
import os
import socket
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

from websockets.client import ClientProtocol  # noqa: E402
from websockets.frames import Opcode  # noqa: E402
from websockets.uri import parse_uri  # noqa: E402

import functions_live_dictation as live  # noqa: E402
from functions_wsgi_websocket import WebSocketClosed, WsgiWebSocket, closed_response  # noqa: E402


def _read(path):
    return path.read_text(encoding="utf-8")


# --- the WebSocket adapter over a real socket -------------------------------------------------

def _client_handshake(client_sock):
    protocol = ClientProtocol(parse_uri("ws://localhost/api/speech/live"))
    request = protocol.connect()
    protocol.send_request(request)
    for data in protocol.data_to_send():
        client_sock.sendall(data)
    head = request.headers
    environ = {
        "PATH_INFO": "/api/speech/live",
        "HTTP_HOST": head["Host"],
        "HTTP_UPGRADE": head["Upgrade"],
        "HTTP_CONNECTION": head["Connection"],
        "HTTP_SEC_WEBSOCKET_KEY": head["Sec-WebSocket-Key"],
        "HTTP_SEC_WEBSOCKET_VERSION": head["Sec-WebSocket-Version"],
    }
    return protocol, environ


def _client_events(protocol, client_sock):
    client_sock.settimeout(2)
    while True:
        events = protocol.events_received()
        if events:
            return events
        data = client_sock.recv(65536)
        if not data:
            protocol.receive_eof()
            return protocol.events_received()
        protocol.receive_data(data)


def test_adapter_handshake_and_frames():
    """The server side answers the handshake with 101 and exchanges text, binary and close."""
    server_sock, client_sock = socket.socketpair()
    try:
        protocol, environ = _client_handshake(client_sock)
        environ["gunicorn.socket"] = server_sock
        # The request bytes were never read by a server here; drain them like gunicorn would.
        server_sock.recv(65536)

        ws = WsgiWebSocket.accept(environ, max_message_bytes=live.MAX_MESSAGE_BYTES)
        assert ws is not None and ws.mode == "gunicorn"
        events = _client_events(protocol, client_sock)
        assert events[0].status_code == 101

        protocol.send_binary(b"\x01\x02" * 100)
        protocol.send_text(json.dumps({"type": "stop"}).encode("utf-8"))
        for data in protocol.data_to_send():
            client_sock.sendall(data)
        assert ws.receive(timeout=1) == b"\x01\x02" * 100
        assert json.loads(ws.receive(timeout=1)) == {"type": "stop"}
        assert ws.receive(timeout=0.05) is None

        ws.send_text(json.dumps({"type": "final", "text": "hello"}))
        frame = _client_events(protocol, client_sock)[0]
        assert frame.opcode == Opcode.TEXT
        assert json.loads(frame.data) == {"type": "final", "text": "hello"}

        protocol.send_close(1000)
        for data in protocol.data_to_send():
            client_sock.sendall(data)
        try:
            ws.receive(timeout=1)
            raise AssertionError("A closed WebSocket must raise WebSocketClosed")
        except WebSocketClosed:
            pass

        # Gunicorn must close the taken-over connection quietly, without writing a response.
        try:
            closed_response(ws)({}, lambda *args: None)
            raise AssertionError("The gunicorn response must stop the request")
        except StopIteration:
            pass
    finally:
        server_sock.close()
        client_sock.close()


def test_adapter_refuses_plain_requests():
    server_sock, client_sock = socket.socketpair()
    try:
        environ = {"PATH_INFO": "/api/speech/live", "gunicorn.socket": server_sock}
        assert WsgiWebSocket.accept(environ) is None
    finally:
        server_sock.close()
        client_sock.close()


# --- the session loop ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeSocket:
    """Plays a script of browser messages; each receive advances the clock."""

    def __init__(self, clock, script, step=0.25):
        self.clock = clock
        self.script = list(script)
        self.step = step
        self.sent = []

    def receive(self, timeout=None):
        self.clock.now += self.step
        if not self.script:
            return None
        item = self.script.pop(0)
        if item == "DROP":
            raise WebSocketClosed()
        return item

    def send_text(self, text):
        self.sent.append(json.loads(text))


class FakeSession:
    def __init__(self, emit, fail_start=False, stop_on_end=True):
        self.emit = emit
        self.fail_start = fail_start
        self.stop_on_end = stop_on_end
        self.audio = []
        self.ended = False
        self.closed = False
        self._stopped = False

    def start(self):
        if self.fail_start:
            raise RuntimeError("service unreachable")

    def write(self, pcm):
        self.audio.append(pcm)
        # The recognizer reports on its own thread; the loop only reads the queue.
        threading.Thread(target=self.emit, args=({"type": "interim", "text": f"word{len(self.audio)}"},)).start()

    def end_audio(self):
        self.ended = True
        if self.stop_on_end:
            self.emit({"type": "final", "text": "the whole phrase"})
            self._stopped = True

    def stopped(self):
        return self._stopped

    def close(self):
        self.closed = True


def _run(script, **kwargs):
    clock = FakeClock()
    ws = FakeSocket(clock, script)
    sessions = []
    session_options = kwargs.pop("session_options", {})

    def open_session(emit):
        session = FakeSession(emit, **session_options)
        sessions.append(session)
        return session

    outcome = live.run_live_dictation(
        ws, open_session, WebSocketClosed, clock=clock, sleep=clock.sleep, **kwargs,
    )
    return outcome, ws.sent, sessions[0] if sessions else None


def _types(sent):
    return [event["type"] for event in sent]


def test_stop_delivers_the_utterance_in_flight():
    pcm = b"\x00\x00" * 4000
    outcome, sent, session = _run([pcm, pcm, json.dumps({"type": "stop"})])
    assert outcome == "stopped"
    assert session.audio == [pcm, pcm]
    assert session.ended and session.closed
    types = _types(sent)
    assert types[0] == "ready"
    assert "interim" in types
    assert sent[-2] == {"type": "final", "text": "the whole phrase"}
    assert types[-1] == "done"


def test_cancel_ends_at_once_without_done():
    outcome, sent, session = _run([b"\x00\x00" * 10, json.dumps({"type": "cancel"})])
    assert outcome == "cancelled"
    assert session.closed and not session.ended
    assert "done" not in _types(sent)


def test_browser_that_goes_quiet_is_timed_out():
    outcome, sent, session = _run([b"\x00\x00" * 10], idle_seconds=2)
    assert outcome == "idle"
    assert session.closed
    assert _types(sent)[-1] == "done"


def test_session_length_is_capped():
    outcome, sent, session = _run([b"\x00\x00" * 10] * 50, max_seconds=3)
    assert outcome == "limit"
    assert "limit" in _types(sent)
    assert _types(sent)[-1] == "done"
    assert session.closed


def test_recognition_that_ends_on_its_own_is_an_error():
    clock = FakeClock()
    ws = FakeSocket(clock, [b"\x00\x00" * 10])
    holder = {}

    def open_session(emit):
        holder["session"] = FakeSession(emit)
        return holder["session"]

    def receive_then_stop(timeout=None):
        holder["session"]._stopped = True
        return FakeSocket.receive(ws, timeout)

    ws.receive = receive_then_stop
    outcome = live.run_live_dictation(ws, open_session, WebSocketClosed, clock=clock, sleep=clock.sleep)
    assert outcome == "recognition_stopped"
    assert ws.sent[-1] == {"type": "error", "reason": "recognition_stopped"}
    assert holder["session"].closed


def test_dropped_connection_closes_the_recognizer():
    outcome, sent, session = _run([b"\x00\x00" * 10, "DROP"])
    assert outcome == "disconnected"
    assert session.closed


def test_finish_waits_only_so_long_for_the_service():
    outcome, sent, session = _run(
        [json.dumps({"type": "stop"})], finish_seconds=1, session_options={"stop_on_end": False},
    )
    assert outcome == "stopped"
    assert _types(sent)[-1] == "done"
    assert session.closed


def test_start_failure_is_reported_and_closed():
    outcome, sent, session = _run([], session_options={"fail_start": True})
    assert outcome == "start_failed"
    assert sent == [{"type": "error", "reason": "start_failed"}]
    assert session.closed


def test_oversized_messages_are_refused():
    outcome, sent, session = _run([b"\x00" * (live.MAX_MESSAGE_BYTES + 1)])
    assert outcome == "message_too_large"
    assert sent[-1] == {"type": "error", "reason": "message_too_large"}
    assert session.closed and session.audio == []


def test_missing_endpoint_means_upload_instead():
    try:
        live.open_live_transcription_session({}, lambda event: None, None, None)
        raise AssertionError("A deployment without a Speech endpoint has no live session")
    except live.LiveDictationUnavailable as unavailable:
        assert unavailable.reason == "endpoint_missing"


def test_provider_uses_the_servers_speech_config():
    calls = []

    def factory(settings, endpoint, locale):
        calls.append((endpoint, locale))
        return object()

    session = live.open_live_transcription_session(
        {"speech_service_endpoint": "https://speech.example/", "speech_service_locale": "fr-FR"},
        lambda event: None, factory, object(),
    )
    assert isinstance(session, live.AzureSpeechLiveSession)
    assert calls == [("https://speech.example", "fr-FR")]


# --- limits ---------------------------------------------------------------------------------------

def test_limiter_caps_per_user_and_per_process():
    limiter = live.LiveSessionLimiter(per_user=2, per_process=3)
    assert limiter.acquire("a") and limiter.acquire("a")
    assert not limiter.acquire("a")
    assert limiter.acquire("b")
    assert not limiter.acquire("c")
    limiter.release("a")
    assert limiter.acquire("c")
    limiter.release("a")
    limiter.release("b")
    limiter.release("c")
    assert limiter.acquire("a") and limiter.acquire("a")


def test_process_cap_is_independent_of_request_threads():
    """Sessions run on the hub, so the per-process cap no longer follows GUNICORN_THREADS."""
    saved = {key: os.environ.get(key) for key in ("GUNICORN_THREADS", "SIMPLECHAT_LIVE_DICTATION_MAX_SESSIONS")}
    try:
        os.environ.pop("SIMPLECHAT_LIVE_DICTATION_MAX_SESSIONS", None)
        os.environ["GUNICORN_THREADS"] = "4"
        assert live._default_process_session_cap() == live.DEFAULT_MAX_SESSIONS_PER_PROCESS == 64
        os.environ["SIMPLECHAT_LIVE_DICTATION_MAX_SESSIONS"] = "7"
        assert live._default_process_session_cap() == 7
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# --- the hub: many sessions on one thread ----------------------------------------------------------

class HubClient:
    """A browser end of a real socket whose server end has been handed to the hub."""

    def __init__(self, sock, protocol):
        self.sock = sock
        self.protocol = protocol
        self.events = []
        self.closed = False

    def send_binary(self, data):
        self.protocol.send_binary(data)
        self._flush()

    def send_json(self, event):
        self.protocol.send_text(json.dumps(event).encode("utf-8"))
        self._flush()

    def _flush(self):
        for data in self.protocol.data_to_send():
            if not data:
                continue
            try:
                self.sock.sendall(data)
            except OSError:
                # The server already closed (BrokenPipeError on Linux, a reset elsewhere):
                # a close or pong reply has no one to go to, but what it sent is still
                # buffered here to read.
                self.closed = True
                return

    def _parse_events(self):
        for event in self.protocol.events_received():
            if getattr(event, "opcode", None) == Opcode.TEXT:
                self.events.append(json.loads(event.data))

    def _read_buffered(self):
        """After the server has closed: parse every byte still waiting in the socket."""
        self._parse_events()
        self.sock.settimeout(0.2)
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                break
            if not data:
                break
            self.protocol.receive_data(data)
            self._parse_events()

    def read_until(self, kind, timeout=5):
        """Read events until one of type ``kind`` arrives or the server closes."""
        import time as _time
        deadline = _time.monotonic() + timeout
        self.sock.settimeout(0.2)
        while _time.monotonic() < deadline:
            for event in self.protocol.events_received():
                if getattr(event, "opcode", None) == Opcode.TEXT:
                    self.events.append(json.loads(event.data))
                elif getattr(event, "opcode", None) == Opcode.CLOSE:
                    self.closed = True
                    self._flush()
            if any(e.get("type") == kind for e in self.events):
                return self.events
            if self.closed:
                self._read_buffered()
                return self.events
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                self.closed = True
                return self.events
            if not data:
                self.closed = True
                self.protocol.receive_eof()
            else:
                self.protocol.receive_data(data)
        return self.events


def _hub_session(hub, ended, user, session_class=None):
    server_sock, client_sock = socket.socketpair()
    protocol, environ = _client_handshake(client_sock)
    environ["gunicorn.socket"] = server_sock
    server_sock.recv(65536)
    ws = WsgiWebSocket.accept(environ, max_message_bytes=live.MAX_MESSAGE_BYTES)
    _client_events(protocol, client_sock)  # the 101
    sessions = []

    def open_session(emit):
        sessions.append((session_class or FakeSession)(emit))
        return sessions[-1]

    run = live.LiveDictationRun(ws, open_session, WebSocketClosed)
    assert run.start()
    assert ws.can_hand_off()
    ws.hand_off(live.HUB_SEND_TIMEOUT_SECONDS)
    # The server's own handle closes when the request returns; the hub's copy keeps it open.
    server_sock.close()
    hub.add(run, ws, on_end=lambda outcome: ended.append((user, outcome)))
    return HubClient(client_sock, protocol), sessions[0]


def _wait(predicate, timeout=5):
    import time as _time
    deadline = _time.monotonic() + timeout
    while _time.monotonic() < deadline:
        if predicate():
            return True
        _time.sleep(0.02)
    return False


def test_hub_runs_fifty_sessions_on_one_thread():
    hub = live.LiveDictationHub()
    ended = []
    threads_before = threading.active_count()
    clients = []
    try:
        for user in range(50):
            clients.append(_hub_session(hub, ended, user))
        assert hub.active() == 50
        # One hub thread, plus the closer pool once sessions end; never a thread per session.
        assert threading.active_count() - threads_before <= 2

        for client, _session in clients:
            assert client.read_until("ready")[0] == {"type": "ready"}
            client.send_binary(b"\x00\x01" * 4000)
        for client, session in clients:
            assert any(e["type"] == "interim" for e in client.read_until("interim"))
        assert all(len(session.audio) == 1 for _client, session in clients)

        # Half stop (and get their last words), half cancel.
        for index, (client, _session) in enumerate(clients):
            client.send_json({"type": "stop" if index % 2 == 0 else "cancel"})
        for index, (client, session) in enumerate(clients):
            events = client.read_until("done")
            if index % 2 == 0:
                assert {"type": "final", "text": "the whole phrase"} in events
                assert events[-1] == {"type": "done"}
        assert hub.wait_until_idle(timeout=60) == 0, hub.active()
        assert len(ended) == 50, len(ended)
        outcomes = sorted(outcome for _user, outcome in ended)
        assert outcomes.count("stopped") == 25 and outcomes.count("cancelled") == 25
        assert all(session.closed for _client, session in clients)
        assert hub.active() == 0
        assert threading.active_count() - threads_before <= 1 + live.HUB_CLOSER_THREADS
    finally:
        for client, _session in clients:
            client.sock.close()


class WriteFails(FakeSession):
    def write(self, pcm):
        raise RuntimeError("recognizer broke")


class TickFails(FakeSession):
    def stopped(self):
        if self.audio or self.ended:
            raise RuntimeError("recognizer broke")
        return False

    def write(self, pcm):
        self.audio.append(pcm)


def test_hub_survives_sessions_that_error():
    """A session that raises ends alone; the hub thread and the other sessions carry on."""
    hub = live.LiveDictationHub()
    ended = []
    healthy, healthy_session = _hub_session(hub, ended, "healthy")
    broken_write, broken_write_session = _hub_session(hub, ended, "write", WriteFails)
    broken_tick, broken_tick_session = _hub_session(hub, ended, "tick", TickFails)
    for client in (healthy, broken_write, broken_tick):
        client.read_until("ready")

    broken_write.send_binary(b"\x00\x01" * 100)
    broken_tick.send_binary(b"\x00\x01" * 100)
    assert _wait(lambda: len(ended) == 2, timeout=60), ended
    assert sorted(user for user, _o in ended) == ["tick", "write"]
    assert sorted(outcome for _u, outcome in ended) == ["failed", "failed"]
    assert broken_write_session.closed and broken_tick_session.closed
    assert hub._thread.is_alive()

    healthy.send_binary(b"\x00\x01" * 4000)
    assert any(e["type"] == "interim" for e in healthy.read_until("interim"))
    healthy.send_json({"type": "stop"})
    events = healthy.read_until("done")
    assert {"type": "final", "text": "the whole phrase"} in events and events[-1] == {"type": "done"}
    assert hub.wait_until_idle(timeout=60) == 0
    assert ("healthy", "stopped") in ended
    for client in (healthy, broken_write, broken_tick):
        client.sock.close()


def test_hub_drops_a_browser_that_disconnects():
    hub = live.LiveDictationHub()
    ended = []
    client, session = _hub_session(hub, ended, "gone")
    client.read_until("ready")
    client.sock.close()
    assert hub.wait_until_idle(timeout=60) == 0
    assert ended == [("gone", "disconnected")]
    assert session.closed


def test_hub_drain_finishes_open_sessions():
    """A recycling worker lets each session deliver its words and say done."""
    hub = live.LiveDictationHub()
    ended = []
    clients = [_hub_session(hub, ended, user) for user in range(3)]
    for client, _session in clients:
        client.read_until("ready")
    # drain returns once every session has closed and run on_end, so nothing below waits.
    assert hub.drain(timeout=60) == 0
    assert sorted(outcome for _u, outcome in ended) == ["shutdown"] * 3
    assert all(session.closed for _client, session in clients)
    # By now the server has closed every socket, so reading also answers its close frame into
    # a closed connection: the client must still get the buffered last words and done.
    for client, _session in clients:
        events = client.read_until("done")
        assert {"type": "final", "text": "the whole phrase"} in events
        assert events[-1] == {"type": "done"}
    for client, _session in clients:
        client.sock.close()


def test_server_send_to_a_gone_browser_ends_the_session_quietly():
    """A send to a browser that has gone raises WebSocketClosed, never a raw socket error."""
    server_sock, client_sock = socket.socketpair()
    protocol, environ = _client_handshake(client_sock)
    environ["gunicorn.socket"] = server_sock
    server_sock.recv(65536)
    ws = WsgiWebSocket.accept(environ, max_message_bytes=live.MAX_MESSAGE_BYTES)
    client_sock.close()
    raised = None
    try:
        # The first sends may still fit the socket buffer; one soon fails.
        for _ in range(1000):
            ws.send_text("x" * 1024)
    except WebSocketClosed as closed:
        raised = closed
    assert raised is not None
    ws.close()  # must not raise either
    server_sock.close()


def test_route_hands_sessions_to_the_hub():
    routes = _read(APP / "route_backend_speech.py")
    body = routes[routes.index("def live_dictation_socket"):routes.index("@bp.route('/api/admin/speech/live-check'")]
    assert body.index("run.start()") < body.index("connection.hand_off(") < body.index("get_live_dictation_hub().add(")
    assert "drive_live_dictation(run)" in body, "the development server still runs sessions in the request"
    gunicorn_conf = _read(APP / "gunicorn.conf.py")
    assert "def worker_exit(server, worker):" in gunicorn_conf
    assert "drain_live_dictation_sessions()" in gunicorn_conf


# --- the route ------------------------------------------------------------------------------------

def test_route_is_gated_documented_and_same_origin():
    routes = _read(APP / "route_backend_speech.py")
    route_at = routes.index("@bp.route('/api/speech/live', methods=['GET'], websocket=True)")
    block = routes[route_at:routes.index("def live_dictation_socket")]
    assert block.index("@swagger_route(security=get_auth_security())") < block.index("@login_required")
    assert block.index("@login_required") < block.index("@user_required")
    body = routes[route_at:routes.index("@bp.route('/api/speech/transcribe-chat'")]
    assert "enable_speech_to_text_input" in body and "403" in body
    assert "429" in body and "live_session_limiter.release(user_id)" in body
    assert "closed_response(connection)" in body
    # The browser no longer receives Speech credentials of any kind.
    assert "/api/speech/token" not in routes
    assert "speech_live_dictation_allow_entra_token" not in _read(APP / "functions_settings.py")

    app_source = _read(APP / "app.py")
    prefixes = app_source[app_source.index("GET_STATE_CHANGING_PATH_PREFIXES = ("):]
    prefixes = prefixes[:prefixes.index(")")]
    assert "'/api/speech/live'" in prefixes


def test_deployers_need_no_web_sockets_setting():
    """
    App Service on Linux always accepts WebSockets; its Web sockets setting applies to Windows
    apps only. Every deployer creates a Linux app, so none sets it (since 1.0.301), and the admin
    test's Blocked steps point at a gateway in front of SimpleChat, not at App Service.
    """
    deployers = ROOT / "deployers"
    for module in ("appService.bicep", "appServiceNativePython.bicep"):
        source = _read(deployers / "bicep" / "modules" / module)
        assert "linux" in source and "webSocketsEnabled" not in source, module
    assert "webSocketsEnabled" not in _read(deployers / "bicep" / "main.json")
    terraform = _read(deployers / "terraform" / "main.tf")
    assert "azurerm_linux_web_app" in terraform and "websockets_enabled" not in terraform
    assert "--web-sockets-enabled" not in _read(deployers / "azurecli" / "deploy-simplechat.ps1")

    probe = _read(ROOT / "application" / "v2_ui" / "src" / "lib" / "liveDictationProbe.ts")
    assert "set Web sockets to On" not in probe
    assert "App Service on Linux always accepts WebSockets" in probe


# --- the admin connection test --------------------------------------------------------------------

class ProbeSocket:
    def __init__(self, clock, script):
        self.clock = clock
        self.script = list(script)
        self.sent = []

    def receive(self, timeout=None):
        self.clock.now += timeout or 0.05
        if not self.script:
            return None
        item = self.script.pop(0)
        if item == "DROP":
            raise WebSocketClosed()
        return item

    def send_text(self, text):
        self.sent.append(json.loads(text))


def test_probe_answers_one_ping():
    clock = FakeClock()
    ws = ProbeSocket(clock, [None, b"ignored", "not json", json.dumps({"type": "ping"})])
    assert live.run_connection_probe(ws, WebSocketClosed, clock=clock) == "pong"
    assert ws.sent == [{"type": "ready"}, {"type": "pong"}]


def test_probe_gives_up_and_survives_drops():
    clock = FakeClock()
    ws = ProbeSocket(clock, [])
    assert live.run_connection_probe(ws, WebSocketClosed, clock=clock, timeout=1) == "timeout"
    assert ws.sent == [{"type": "ready"}]
    assert live.run_connection_probe(ProbeSocket(FakeClock(), ["DROP"]), WebSocketClosed, clock=FakeClock()) == "disconnected"


def test_probe_reports_why_live_dictation_is_not_configured():
    reason = live.live_dictation_not_configured_reason
    assert reason({}) == "speech_input_off"
    assert reason({"enable_speech_to_text_input": True, "speech_service_endpoint": "  "}) == "endpoint_missing"
    assert reason({"enable_speech_to_text_input": True, "speech_service_endpoint": "https://speech.example/"}) is None


def test_probe_routes_are_admin_only_and_same_origin():
    routes = _read(APP / "route_backend_speech.py")
    for rule, handler in (
        ("@bp.route('/api/admin/speech/live-check', methods=['GET'])", "def live_dictation_admin_check"),
        ("@bp.route('/api/admin/speech/live-probe', methods=['GET'], websocket=True)", "def live_dictation_admin_probe"),
    ):
        block = routes[routes.index(rule):routes.index(handler)]
        assert block.index("@swagger_route(security=get_auth_security())") < block.index("@login_required")
        assert block.index("@login_required") < block.index("@admin_required"), rule
    probe = routes[routes.index("def live_dictation_admin_probe"):routes.index("@bp.route('/api/speech/transcribe-chat'")]
    # A connection check only: no Speech session, no audio.
    assert "run_connection_probe(connection, WebSocketClosed)" in probe
    assert "open_live_transcription_session" not in probe
    assert "PROBE_MAX_MESSAGE_BYTES" in probe
    assert "closed_response(connection)" in probe

    app_source = _read(APP / "app.py")
    prefixes = app_source[app_source.index("GET_STATE_CHANGING_PATH_PREFIXES = ("):]
    prefixes = prefixes[:prefixes.index(")")]
    assert "'/api/admin/speech/live-probe'" in prefixes


def test_admin_decorator_refuses_non_admins():
    """The probe's gate: admin_required answers 403 to a signed-in user without the Admin role."""
    from flask import Flask, session
    import functions_authentication as auth

    app = Flask(__name__)
    app.secret_key = "test"

    @app.route("/api/admin/speech/live-check")
    @auth.admin_required
    def check():
        return "ok"

    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["user"] = {"roles": ["User"]}
    assert client.get("/api/admin/speech/live-check").status_code == 403
    with client.session_transaction() as flask_session:
        flask_session["user"] = {"roles": ["Admin"]}
    assert client.get("/api/admin/speech/live-check").status_code == 200


def test_admin_test_button_on_both_admin_pages():
    fields = _read(APP / "admin_settings_fields.py")
    assert '"component": "live-dictation-connection-test"' in fields
    page = _read(ROOT / "application" / "v2_ui" / "src" / "pages" / "AdminSettingsPage.tsx")
    assert "case 'live-dictation-connection-test':" in page
    assert "<LiveDictationConnectionTest" in page
    component = _read(ROOT / "application" / "v2_ui" / "src" / "components" / "admin" / "LiveDictationConnectionTest.tsx")
    assert "probeLiveDictation()" in component and "PROBE_BLOCKED_STEPS" in component
    assert "'Test again'" in component

    pane = _read(APP / "templates" / "admin" / "_panes" / "audio-video.html")
    assert 'id="live_dictation_test_btn"' in pane
    assert 'id="live_dictation_test_result"' in pane and "d-none" in pane
    template = _read(APP / "templates" / "admin_settings.html")
    assert "js/admin/admin_live_dictation_test.js" in template
    script = _read(APP / "static" / "js" / "admin" / "admin_live_dictation_test.js")
    assert script.startswith("// admin_live_dictation_test.js")
    assert "api.probe()" in script and "probeBlockedSteps" in script
    assert "alert(" not in script.replace("alert-", "")
    assert "display" not in script and "innerHTML" not in script
    classic = _read(ROOT / "application" / "v2_ui" / "src" / "classic" / "liveDictationClassic.ts")
    assert "probe: probeLiveDictation" in classic


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:
            failed += 1
            print(f"FAIL {test.__name__}: {error}")
    sys.exit(1 if failed else 0)
