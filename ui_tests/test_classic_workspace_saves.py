# test_classic_workspace_saves.py
"""
Browser regressions for the classic Save to workspace control and the group's waiting files.
Version: 1.0.372
Implemented in: 1.0.372

Loads the real modules on a bare page and answers their requests, so no live application is needed. It
ensures that one press saves without a dialog, that the state comes from the server, that someone who
never saves finds the action in the menu, and that a group's requests are grouped and decided together.
"""

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect


pytestmark = pytest.mark.ui

STATIC = Path(__file__).resolve().parents[1] / "application" / "single_app" / "static"
ORIGIN = "https://simplechat.test"
GROUP = "group-1"
PAGE = """<!doctype html><html><head><link rel="stylesheet" href="/static/css/bootstrap.min.css"></head>
<body class="p-3"><div id="host"></div><select data-artifact-save-mode data-status-id="mode-status" id="mode">
<option value="ask">Ask every time</option><option value="always">Always save</option>
<option value="never">Never save</option></select><span id="mode-status" role="status"></span>
<script src="/static/js/bootstrap/bootstrap.bundle.min.js"></script></body></html>"""


class Server:
    def __init__(self, page):
        self.page = page
        self.saved = []
        self.cancelled = []
        self.decisions = []
        self.settings = []
        self.refused = set()
        self.settings_status = 200
        self.answer = {
            "mode": "ask", "personal_available": True, "files": {},
            "destination": {"workspace_scope": "personal", "name": "My workspace", "approval_required": False, "open": True},
        }
        self.requests = {"can_decide": True, "groups": [], "truncated": False}
        self.publication = {"state": "queued", "document_id": "doc-1"}
        self.errors = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.route("**/*", self.handle)
        page.goto(f"{ORIGIN}/page.html")

    def handle(self, route):
        path = urlsplit(route.request.url).path
        body = json.loads(route.request.post_data or "{}")
        if path == "/page.html":
            route.fulfill(content_type="text/html", body=PAGE)
        elif path.startswith("/static/"):
            asset = STATIC / path.removeprefix("/static/")
            route.fulfill(path=str(asset)) if asset.is_file() else route.fulfill(status=404, body="")
        elif path == "/api/chat_artifacts/saves":
            route.fulfill(json={**self.answer, "files": {
                name: self.answer["files"].get(name, {"state": "not_saved"}) for name in body["message_ids"]
            }})
        elif path == "/api/chat_artifacts/promote":
            self.saved.append(body)
            route.fulfill(json={"publication": self.publication})
        elif path == "/api/chat_artifacts/saves/cancel":
            self.cancelled.append(body)
            route.fulfill(json={"state": "not_saved"})
        elif path == "/api/user/settings":
            self.settings.append(body)
            route.fulfill(status=self.settings_status, json={})
        elif path == f"/api/groups/{GROUP}/documents/save-requests":
            route.fulfill(json=self.requests)
        elif "/artifact/" in path:
            document_id, decision = path.split("/")[-3], path.split("/")[-1]
            self.decisions.append((document_id, decision, body["expected_etag"]))
            route.fulfill(status=409 if document_id in self.refused else 200, json={})
        else:
            route.fulfill(status=404, body="")

    def draw(self):
        self.page.evaluate("""async () => {
            window.userGroups = [{id: 'group-1', name: 'Marketing'}];
            const module = await import('/static/js/chat/chat-workspace-save.js');
            document.getElementById('host').replaceChildren(module.createWorkspaceSaveControl(
                {conversation_id: 'conv-1', artifact_message_id: 'file-1'}, 'report.docx'));
        }""")
        return self.page.locator("#host")

    def draw_requests(self):
        self.page.evaluate("""async () => {
            window.messages = [];
            window.decided = 0;
            const module = await import('/static/js/workspace/group-save-requests.js');
            await module.loadGroupSaveRequests(document.getElementById('host'), 'group-1', {
                onDecided: () => { window.decided += 1; },
                showMessage: (text, kind) => window.messages.push([text, kind]),
            });
        }""")
        return self.page.locator("#host")


@pytest.fixture
def server(page):
    fixture = Server(page)
    yield fixture
    assert not fixture.errors, fixture.errors


def test_one_press_saves_without_a_dialog(server):
    host = server.draw()
    host.get_by_role("button", name="Save to workspace: report.docx").click()
    expect(host.get_by_role("link", name="Saved to workspace")).to_be_visible()
    assert server.saved == [{"conversation_id": "conv-1", "message_id": "file-1", "workspace_scope": "personal"}]
    expect(server.page.get_by_role("dialog")).to_have_count(0)


def test_a_file_saved_earlier_says_so_when_the_page_loads(server):
    server.answer["files"]["file-1"] = {"state": "saved", "workspace_scope": "group", "group_id": GROUP}
    host = server.draw()
    expect(host.get_by_role("link", name="Saved to workspace")).to_have_attribute("href", "/group_workspaces")
    expect(host.get_by_role("button")).to_have_count(0)


def test_someone_who_never_saves_finds_it_in_the_menu(server):
    server.answer["mode"] = "never"
    host = server.draw()
    expect(host.locator(".generated-artifact-save-btn")).to_have_count(0)
    host.get_by_role("button", name="Save options for report.docx").click()
    host.get_by_role("button", name="Save to Marketing").click()
    expect(host.get_by_role("link", name="Saved to workspace")).to_be_visible()
    assert server.saved[0]["group_id"] == GROUP


def test_a_waiting_request_can_be_cancelled_and_a_rejected_one_saved_elsewhere(server):
    server.publication = {"state": "pending_approval"}
    host = server.draw()
    host.get_by_role("button", name="Save to workspace: report.docx").click()
    expect(host.get_by_text("Waiting for approval")).to_be_visible()
    host.get_by_role("button", name="Cancel request").click()
    expect(host.get_by_role("button", name="Save to workspace: report.docx")).to_be_visible()
    assert server.cancelled

    server.answer["files"]["file-1"] = {"state": "rejected", "own": True}
    server.publication = {"state": "queued"}
    host = server.draw()
    host.get_by_role("button", name="Save to my workspace").click()
    expect(host.get_by_role("link", name="Saved to workspace")).to_be_visible()
    assert server.saved[-1]["workspace_scope"] == "personal"


def _requests(count):
    return {"id": "request-group-1", "requested_by": "<b>Avery</b>", "is_requester": False, "requested_at": "", "files": [
        {"document_id": f"doc-{index}", "etag": f"etag-{index}", "file_name": f"file-{index}.docx", "summary": ""}
        for index in range(count)
    ]}


def test_a_conversations_files_are_decided_together_and_one_refusal_does_not_stop_the_rest(server):
    server.requests["groups"] = [_requests(3)]
    server.refused = {"doc-1"}
    host = server.draw_requests()
    expect(host).to_contain_text("3 files from one conversation, asked for by <b>Avery</b>")
    host.get_by_role("button", name="Approve all").click()
    server.page.wait_for_function("() => window.decided === 1")
    assert server.decisions == [(f"doc-{index}", "approve", f"etag-{index}") for index in range(3)]
    assert server.page.evaluate("() => window.messages") == [
        ["2 files approved. Not confirmed: file-1.docx. Review them again.", "warning"],
    ]


def test_nothing_waiting_shows_nothing(server):
    expect(server.draw_requests()).to_be_hidden()


def test_the_preference_is_stored_when_it_changes_and_restored_when_it_cannot_be(server):
    server.page.evaluate("""async () => {
        window.simplechatUserSettings = {artifactSaveMode: 'never'};
        await import('/static/js/artifact-save-preference.js');
    }""")
    choice = server.page.locator("#mode")
    expect(choice).to_have_value("never")
    choice.select_option("always")
    expect(server.page.locator("#mode-status")).to_have_text("Saved.")
    assert server.settings == [{"settings": {"artifactSaveMode": "always"}}]
    server.settings_status = 500
    choice.select_option("ask")
    expect(server.page.locator("#mode-status")).to_contain_text("could not be saved")
    expect(choice).to_have_value("always")
