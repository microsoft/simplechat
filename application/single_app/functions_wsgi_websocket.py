# functions_wsgi_websocket.py
"""
A WebSocket on a plain Flask route, for gunicorn's threaded worker and the development server.

SimpleChat runs as WSGI, which has no WebSocket support of its own. Both servers it runs under
expose the client socket in the request environ (``gunicorn.socket``, ``werkzeug.socket``), so a
route can complete the WebSocket handshake on that socket and talk WebSocket frames directly.
The framing is the sans-I/O protocol from ``websockets``, which the app already depends on, so
no new package is needed. The route keeps its usual decorators: the handshake is an ordinary
authenticated GET until this module answers it with 101.

When the handler is done, ``closed_response`` hands back a response that tells the server the
connection was taken over, so it neither writes an HTTP response nor reuses the connection.
This is the same arrangement flask-sock uses.

The connection is used by one thread at a time: the request's, or, after ``hand_off``, the live
dictation hub's. ``hand_off`` takes the connection's own handle on the socket, so the server
closing its handle when the request returns leaves the connection open for the new owner.
"""

import select
import socket
import ssl
import time

from flask import Response
from websockets.datastructures import Headers
from websockets.frames import Opcode
from websockets.http11 import Request
from websockets.server import ServerProtocol


RECEIVE_CHUNK_BYTES = 65536
# How long close waits for the browser's half of the closing handshake.
CLOSE_REPLY_SECONDS = 1.0


class WebSocketClosed(Exception):
    """The browser closed the connection or it dropped."""


def is_websocket_upgrade(environ):
    """True when the request asks to become a WebSocket."""
    upgrade = (environ.get("HTTP_UPGRADE") or "").lower()
    connection = (environ.get("HTTP_CONNECTION") or "").lower()
    return upgrade == "websocket" and "upgrade" in connection


def _environ_socket(environ):
    if "gunicorn.socket" in environ:
        return environ["gunicorn.socket"], "gunicorn"
    if "werkzeug.socket" in environ:
        return environ["werkzeug.socket"], "werkzeug"
    return None, None


def _request_headers(environ):
    headers = Headers()
    for key, value in environ.items():
        if key.startswith("HTTP_"):
            headers[key[5:].replace("_", "-").title()] = value
    return headers


def websocket_available(environ):
    """True when the server running this request exposes its socket."""
    return _environ_socket(environ)[0] is not None


class WsgiWebSocket:
    """One accepted WebSocket on the request's socket."""

    def __init__(self, sock, mode, protocol, max_message_bytes):
        self.sock = sock
        self.mode = mode
        self.protocol = protocol
        self.max_message_bytes = max_message_bytes
        self.closed = False
        self.owns_socket = False
        self._pending = []
        self._fragments = []
        self._fragment_opcode = None

    @classmethod
    def accept(cls, environ, max_message_bytes=1 << 20):
        """Complete the handshake, or return None when this request cannot be upgraded."""
        sock, mode = _environ_socket(environ)
        if sock is None or not is_websocket_upgrade(environ):
            return None
        protocol = ServerProtocol(max_size=max_message_bytes)
        path = environ.get("RAW_URI") or environ.get("PATH_INFO") or "/"
        response = protocol.accept(Request(path, _request_headers(environ)))
        protocol.send_response(response)
        if response.status_code == 101:
            # The server already read the HTTP request, so the protocol's parser, still
            # waiting for one, restarts reading frames.
            protocol.parser = protocol.parse()
            next(protocol.parser)
        connection = cls(sock, mode, protocol, max_message_bytes)
        connection._flush()
        if response.status_code != 101:
            connection.closed = True
            return None
        return connection

    def _flush(self):
        for data in self.protocol.data_to_send():
            if data:
                self.sock.sendall(data)
            else:
                # An empty chunk means the protocol has finished closing.
                self.closed = True

    def _readable(self, timeout):
        pending = getattr(self.sock, "pending", None)
        if pending and pending():
            return True
        readable, _, _ = select.select([self.sock], [], [], timeout)
        return bool(readable)

    def receive(self, timeout=None):
        """
        The next message (``str`` for text, ``bytes`` for binary), or None when nothing arrived
        within ``timeout`` seconds. Raises ``WebSocketClosed`` once the browser has gone.
        """
        if self._pending:
            return self._pending.pop(0)
        if self.closed:
            raise WebSocketClosed()
        if not self._readable(timeout):
            return None
        try:
            data = self.sock.recv(RECEIVE_CHUNK_BYTES)
        except OSError as error:
            self.closed = True
            raise WebSocketClosed() from error
        if data:
            self.protocol.receive_data(data)
        else:
            self.protocol.receive_eof()
        for frame in self.protocol.events_received():
            self._take_frame(frame)
        # Pongs and the close handshake are answered by the protocol itself.
        try:
            self._flush()
        except OSError:
            self.closed = True
        if self._pending:
            return self._pending.pop(0)
        if not data or self.protocol.close_expected() or self.closed:
            self.closed = True
            raise WebSocketClosed()
        return None

    def _take_frame(self, frame):
        if frame.opcode in (Opcode.TEXT, Opcode.BINARY):
            self._fragment_opcode = frame.opcode
            self._fragments = [frame.data]
        elif frame.opcode == Opcode.CONT:
            self._fragments.append(frame.data)
        else:
            return
        if frame.fin:
            payload = b"".join(self._fragments)
            message = payload.decode("utf-8") if self._fragment_opcode == Opcode.TEXT else payload
            self._pending.append(message)
            self._fragments = []

    def send_text(self, text):
        if self.closed:
            raise WebSocketClosed()
        self.protocol.send_text(text.encode("utf-8"))
        try:
            self._flush()
        except OSError as error:
            self.closed = True
            raise WebSocketClosed() from error

    def can_hand_off(self):
        """
        Whether the connection can outlive the request. Gunicorn closes only its own handle on
        a taken-over connection, so a duplicate keeps it open. Not for the development server,
        which keeps reading the connection, nor for TLS terminated in this process, whose
        state a duplicate does not carry.
        """
        return self.mode == "gunicorn" and not isinstance(self.sock, ssl.SSLSocket)

    def hand_off(self, send_timeout):
        """Take this connection's own handle on the socket before the request returns."""
        self.sock = self.sock.dup()
        # Sends are small; a browser that stops reading for this long is dropped.
        self.sock.settimeout(send_timeout)
        self.owns_socket = True

    def close(self, code=1000, reason=""):
        """Close the WebSocket and make sure the server does not reuse the connection."""
        if not self.closed:
            try:
                self.protocol.send_close(code, reason)
                self._flush()
                self._await_close_reply()
            except Exception:
                # The browser left without a closing handshake; the connection is over either way.
                pass
            self.closed = True
        if self.mode == "werkzeug":
            # The development server would otherwise read the next bytes as a new request.
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                # Already disconnected: there is nothing left for the server to read.
                pass
        if self.owns_socket:
            self.owns_socket = False
            try:
                self.sock.close()
            except OSError:
                # The handle is released even when close reports an error.
                pass

    def _await_close_reply(self):
        deadline = time.monotonic() + CLOSE_REPLY_SECONDS
        while not self.closed and time.monotonic() < deadline:
            if not self._readable(0.1):
                continue
            data = self.sock.recv(RECEIVE_CHUNK_BYTES)
            if not data:
                break
            self.protocol.receive_data(data)
            self.protocol.events_received()
            self._flush()
            if self.protocol.close_expected():
                break


def closed_response(connection):
    """The response a route returns after its WebSocket has finished."""

    class _TakenOverResponse(Response):
        def __call__(self, environ, start_response):
            if connection is not None and connection.mode == "gunicorn":
                # Gunicorn has sent nothing for this request; StopIteration makes it close
                # the connection quietly instead of writing a response to it.
                raise StopIteration()
            if connection is not None and connection.mode == "werkzeug":
                # The development server treats this as a dropped connection and moves on.
                raise ConnectionError()
            return super().__call__(environ, start_response)

    return _TakenOverResponse(status=200)
