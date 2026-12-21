#!/usr/bin/env python3
# test_live_dictation_websocket_origin.py
"""
Functional test for the live dictation WebSocket same-origin check behind App Service.
Version: 1.0.302
Implemented in: 1.0.302

This test ensures that a live dictation WebSocket handshake from SimpleChat's own page is
accepted when App Service ends HTTPS in front of the app: browsers send no fetch metadata on
WebSocket handshakes, and the app sees itself on http while the page's Origin is https at the
same host. The Origin is compared exactly with the scheme the site is really served at (from
X-Forwarded-Proto, else https on App Service, else the request's own), so an http Origin on the
site's own host is refused when the site is served over https. It runs the real guard functions
from app.py in a Flask request and checks that other hosts, ports, subdomains and non-WebSocket
requests are refused as before.
"""

import ast
import logging
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, request

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_FILE = REPO_ROOT / "application" / "single_app" / "app.py"
sys.path.insert(0, str(REPO_ROOT / "functional_tests"))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

GUARD_FUNCTIONS = {
    "_normalize_origin_from_url", "_first_forwarded_header_value", "_add_allowed_origin",
    "_origin_matches_allowed_origin", "_origin_matches_any_allowed_origin",
    "_build_allowed_request_origins", "_is_websocket_handshake", "_websocket_site_scheme",
    "_websocket_allowed_origins", "_state_changing_request_has_same_origin_boundary",
}
HOST = "simplechat.example.net"
WEBSOCKET = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13"}


def _guard():
    tree = ast.parse(APP_FILE.read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in GUARD_FUNCTIONS]
    assert {node.name for node in nodes} == GUARD_FUNCTIONS
    namespace = {
        "request": request, "urlparse": urlparse, "logging": logging, "os": os,
        "log_event": lambda *_args, **_kwargs: None,
        "HOME_REDIRECT_URL": "", "LOGIN_REDIRECT_URL": "", "CSRF_TRUSTED_ORIGINS": [],
        "SAME_ORIGIN_FETCH_SITE_VALUES": {"same-origin", "same-site", "none"},
        "get_request_settings": lambda: {},
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(APP_FILE), "exec"), namespace)
    return namespace["_state_changing_request_has_same_origin_boundary"]


def _check(headers, base_url=f"http://{HOST}", on_app_service=True, monkeypatch=None):
    """Run the guard on a request as the app sees it behind App Service: plain http at its host."""
    if on_app_service:
        monkeypatch.setenv("WEBSITE_HOSTNAME", HOST)
    else:
        monkeypatch.delenv("WEBSITE_HOSTNAME", raising=False)
    app = Flask(__name__)
    guard = _guard()
    with app.test_request_context("/api/speech/live", base_url=base_url, headers=headers):
        return guard()


def test_version_at_least_implemented():
    assert_app_version_at_least("1.0.302")


def test_own_page_websocket_is_accepted_behind_app_service(monkeypatch):
    # What the beta app logged: no Sec-Fetch-Site, an https Origin, the app on http at the same host,
    # and no X-Forwarded-Host. On App Service the site is taken to be https.
    allowed, reason = _check({**WEBSOCKET, "Origin": f"https://{HOST}"}, monkeypatch=monkeypatch)
    assert allowed, reason
    assert reason == "websocket origin matched"
    # The front end's X-Forwarded-Proto decides when present, on App Service or not.
    for on_app_service in (True, False):
        allowed, _reason = _check(
            {**WEBSOCKET, "Origin": f"https://{HOST}", "X-Forwarded-Proto": "https"},
            on_app_service=on_app_service, monkeypatch=monkeypatch,
        )
        assert allowed, on_app_service


def test_http_origin_on_own_host_is_refused_when_served_over_https(monkeypatch):
    # A downgraded page on our own host cannot open a socket when the site is really https.
    allowed, reason = _check({**WEBSOCKET, "Origin": f"http://{HOST}"}, monkeypatch=monkeypatch)
    assert not allowed and reason == "origin mismatch"
    allowed, reason = _check(
        {**WEBSOCKET, "Origin": f"http://{HOST}", "X-Forwarded-Proto": "https"},
        on_app_service=False, monkeypatch=monkeypatch,
    )
    assert not allowed and reason == "origin mismatch"


def test_local_development_keeps_the_request_scheme(monkeypatch):
    local = "http://localhost:5000"
    allowed, _reason = _check({**WEBSOCKET, "Origin": local}, base_url=local, on_app_service=False, monkeypatch=monkeypatch)
    assert allowed
    allowed, _reason = _check({**WEBSOCKET, "Origin": "https://localhost:5000"}, base_url=local, on_app_service=False, monkeypatch=monkeypatch)
    assert not allowed


def test_other_origins_are_still_refused(monkeypatch):
    for origin in (
        "https://attacker.example.com",
        f"https://sub.{HOST}",
        f"https://{HOST}.attacker.example.com",
        f"https://{HOST}:8443",
        f"ws://{HOST}",
        "null",
    ):
        allowed, reason = _check({**WEBSOCKET, "Origin": origin}, monkeypatch=monkeypatch)
        assert not allowed, origin
        assert reason == "origin mismatch", (origin, reason)


def test_non_websocket_requests_keep_the_exact_rule(monkeypatch):
    # The site-scheme comparison applies to WebSocket handshakes only; other requests are unchanged.
    allowed, reason = _check({"Origin": f"https://{HOST}"}, monkeypatch=monkeypatch)
    assert not allowed and reason == "origin mismatch"
    allowed, reason = _check({"Origin": f"http://{HOST}"}, monkeypatch=monkeypatch)
    assert allowed and reason == "origin matched"


def test_fetch_metadata_still_decides_first(monkeypatch):
    allowed, reason = _check({**WEBSOCKET, "Origin": f"https://{HOST}", "Sec-Fetch-Site": "cross-site"}, monkeypatch=monkeypatch)
    assert not allowed and reason == "cross-site fetch metadata"
    allowed, _reason = _check({**WEBSOCKET, "Origin": "https://attacker.example.com", "Sec-Fetch-Site": "same-origin"}, monkeypatch=monkeypatch)
    assert allowed, "Unchanged: same-origin fetch metadata is trusted as before"
