# test_classic_shared_map_viewer.py
"""
UI test for the classic shared map viewer.
Version: 1.0.487
Implemented in: 1.0.487

The real page template, script and styles run on a page served from the repository, against a synthetic map in the shape
the map API returns now. This test ensures that the classic viewer still draws that map, asks for nothing it no longer
uses, and has no controls for the features that are in the V2 interface only.
"""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from jinja2 import DictLoader, Environment
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ui_tests.fixtures.shared_map_history import MAP_ID, SharedMapHistoryServer  # noqa: E402

pytestmark = pytest.mark.ui
STATIC = ROOT / "application" / "single_app" / "static"
TEMPLATE = ROOT / "application" / "single_app" / "templates" / "shared_map_viewer.html"
BASE = """<!doctype html><html lang="en" data-bs-theme="light"><head><meta charset="utf-8"><title>{% block title %}{% endblock %}</title>
<link rel="stylesheet" href="/static/css/bootstrap.min.css"><link rel="stylesheet" href="/static/css/bootstrap-icons.css">
{% block head %}{% endblock %}</head><body>{% block content %}{% endblock %}
<script src="/static/js/chat/bootstrap.bundle.min.js"></script>{% block scripts %}{% endblock %}</body></html>"""
TYPES = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".woff": "font/woff"}


def test_the_viewer_draws_the_current_map(page):
    server = SharedMapHistoryServer()
    problems, requested = [], []
    page.on("pageerror", lambda error: problems.append(str(error)))
    body = Environment(
        loader=DictLoader({"base.html": BASE, "viewer.html": TEMPLATE.read_text(encoding="utf-8")}), autoescape=True,
    ).get_template("viewer.html").render(
        map_id=MAP_ID, conversation_id="conv-1", app_settings={"app_title": "SimpleChat"},
        url_for=lambda _endpoint, filename: f"/static/{filename}",
    )

    def answer(route):
        request = route.request
        path = urlsplit(request.url).path
        if path == f"/maps/{MAP_ID}":
            route.fulfill(content_type="text/html", body=body)
        elif path.startswith("/static/"):
            asset = (STATIC / path[len("/static/"):]).resolve()
            assert STATIC.resolve() in asset.parents, path
            route.fulfill(content_type=TYPES.get(asset.suffix, "application/octet-stream"), body=asset.read_bytes())
        elif path.endswith("/events"):
            route.fulfill(content_type="text/event-stream", body="retry: 60000\n\n")
        else:
            requested.append(path)
            answered = server.answer(request.method, request.url, None)
            if answered is None:
                problems.append(f"{request.method} {path}")
                route.abort()
            elif isinstance(answered[1], bytes):
                route.fulfill(content_type="image/png", body=answered[1])
            else:
                route.fulfill(status=answered[0], content_type="application/json", body=json.dumps(answered[1]))

    page.route("**/*", answer)
    page.goto(f"http://simplechat.test/maps/{MAP_ID}?conversation_id=conv-1")
    expect(page.locator("#shared-map-subtitle")).to_contain_text("Version 4")
    expect(page.locator(".ol-viewport canvas").first).to_be_visible()
    expect(page.get_by_text("History")).to_have_count(0)
    expect(page.get_by_role("button", name="Download")).to_have_count(0)
    assert not [path for path in requested if "/history" in path or "/export" in path]
    assert problems == []
