# test_shared_map_viewer_history.py
"""
UI test for History in the classic shared map viewer.
Version: 1.0.384
Implemented in: 1.0.384

The real page template, script and styles run on a page served from the repository, against a synthetic map. This test
ensures that the viewer lists every change, shows an earlier version, asks before it undoes or restores, and offers
neither to someone who may not.
"""

import json
import os
import re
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
ORIGIN = "http://simplechat.test"
BASE = """<!doctype html><html lang="en" data-bs-theme="light"><head><meta charset="utf-8"><title>{% block title %}{% endblock %}</title>
<link rel="stylesheet" href="/static/css/bootstrap.min.css"><link rel="stylesheet" href="/static/css/bootstrap-icons.css">
{% block head %}{% endblock %}</head><body>{% block content %}{% endblock %}
<script src="/static/js/chat/bootstrap.bundle.min.js"></script>{% block scripts %}{% endblock %}</body></html>"""
TYPES = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".woff": "font/woff"}
SCREENSHOTS = os.environ.get("SIMPLECHAT_DOC_SCREENSHOTS", "")


def viewer_page():
    environment = Environment(
        loader=DictLoader({"base.html": BASE, "viewer.html": TEMPLATE.read_text(encoding="utf-8")}), autoescape=True,
    )
    return environment.get_template("viewer.html").render(
        map_id=MAP_ID, conversation_id="conv-1", document_id="", workspace="", as_of_version="",
        app_settings={"app_title": "SimpleChat"}, url_for=lambda _endpoint, filename: f"/static/{filename}",
    )


@pytest.fixture
def viewer(page):
    server = SharedMapHistoryServer()
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))

    def answer(route):
        request = route.request
        path = urlsplit(request.url).path
        if path == f"/maps/{MAP_ID}":
            route.fulfill(content_type="text/html", body=viewer_page())
        elif path.startswith("/static/"):
            asset = (STATIC / path[len("/static/"):]).resolve()
            assert STATIC.resolve() in asset.parents, path
            route.fulfill(content_type=TYPES.get(asset.suffix, "application/octet-stream"), body=asset.read_bytes())
        elif path.endswith("/events"):
            route.fulfill(content_type="text/event-stream", body="retry: 60000\n\n")
        else:
            body = request.post_data_json if request.method == "POST" and request.post_data else None
            answered = server.answer(request.method, request.url, body)
            if answered is None:
                problems.append(f"{request.method} {path}")
                route.abort()
            elif isinstance(answered[1], bytes):
                route.fulfill(content_type="image/png", body=answered[1])
            else:
                route.fulfill(status=answered[0], content_type="application/json", body=json.dumps(answered[1]))

    page.route("**/*", answer)
    page.set_viewport_size({"width": 1360, "height": 860})
    yield page, server
    assert problems == []


def open_viewer(page):
    page.goto(f"{ORIGIN}/maps/{MAP_ID}?conversation_id=conv-1")
    history = page.get_by_role("region", name="History")
    expect(history.get_by_role("listitem")).to_have_count(4)
    return history


def test_history_shows_undoes_and_restores(viewer):
    page, server = viewer
    history = open_viewer(page)
    expect(history.get_by_role("listitem").first).to_contain_text("Removed 1 feature")
    expect(history).to_contain_text("Add the depot by the pier")
    if SCREENSHOTS:
        page.wait_for_timeout(600)
        page.screenshot(path=str(Path(SCREENSHOTS) / "classic.png"))

    history.get_by_role("button", name="Show the map at version 2").click()
    expect(page.locator("#shared-map-subtitle")).to_contain_text("Version 2 of 4")

    history.get_by_role("button", name="Undo the change made in version 4").click()
    dialog = page.get_by_role("dialog", name="Undo this change?")
    expect(dialog).to_contain_text("you can undo it")
    dialog.get_by_role("button", name="Undo", exact=True).click()
    expect(history).to_contain_text("The change was undone.")
    expect(history.get_by_role("listitem").first).to_contain_text("Undid the change made in version 4")
    expect(page.locator("#shared-map-subtitle")).to_contain_text("Version 5 · 3 places")

    server.parts = 2
    history.get_by_role("button", name="Restore version 2").click()
    page.get_by_role("dialog", name="Restore version 2?").get_by_role("button", name="Restore", exact=True).click()
    expect(history).to_contain_text("Restored version 2.")
    expect(page.locator("#shared-map-subtitle")).to_contain_text("Version 7 · 2 places")
    assert [write["body"] for write in server.writes] == [None, *[{"to_version": 2, "seen_version": 5}] * 2]
    assert all(write["query"] == {"conversation_id": "conv-1"} for write in server.writes)


def test_someone_who_may_not_restore_sees_history_only(viewer):
    page, server = viewer
    server.can_restore = False
    history = open_viewer(page)
    expect(history.get_by_role("button", name=re.compile("^(Undo|Restore)"))).to_have_count(0)
    expect(history.get_by_role("button", name="Show the map at version 2")).to_be_visible()
