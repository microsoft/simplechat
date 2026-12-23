# test_v2_saved_blocks.py
"""
Browser tests for charts and diagrams saved to a workspace, in the V2 interface.
Version: 1.0.380
Implemented in: 1.0.380

Exercises the real message list, charts, diagrams, editors, save control and View dialog, bundled by
fixtures/saved_blocks. A small server in this file answers their requests the way
route_backend_saved_blocks and the block revision routes do. It ensures that one press saves without a
dialog, that a change names the version it was made on, that someone else's change never costs the reader
their own, and that an item from Documents is shown and changed where it was added.
"""

import json
import mimetypes
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ui_tests.fixtures.agent_delegation.harness_build import ensure_bundle  # noqa: E402
from ui_tests.fixtures.playwright_connection import connect_options  # noqa: E402,F401
from ui_tests.fixtures.v2_pending_action_stubs import answer_background_poll  # noqa: E402


pytestmark = pytest.mark.ui

FIXTURE = ROOT / "ui_tests" / "fixtures" / "saved_blocks"
BUNDLE = FIXTURE / "harness.bundle.js"
STATIC = ROOT / "application" / "single_app" / "static"
ORIGIN = "https://simplechat.test"
CONVERSATION = "conv-1"
ITEM = "item-1"
CHART = json.dumps({
    "version": 1, "kind": "bar", "title": "Revenue by region",
    "data": {"labels": ["North", "South"], "datasets": [{"label": "2026", "data": [10, 30]}]},
})
DIAGRAM = "graph TD\n  A[Intake] --> B[Review]"
THEIRS = "graph TD\n  A[Intake] --> C[Approval]"
MINE = "graph TD\n  A[Intake] --> D[Audit]"
PERSONAL = {"workspace_scope": "personal", "name": "My workspace", "approval_required": False, "open": True}


def fingerprint(source):
    value = 0x811C9DC5
    for character in source.strip():
        value = ((value ^ ord(character)) * 0x01000193) & 0xFFFFFFFF
    return f"{value:08x}"


class Item:
    """One saved item: its versions, and what this reader may do with it."""

    def __init__(self, kind, source, title, **access):
        self.kind, self.title, self.original = kind, title, source
        self.access = {"live": True, "can_edit": True, "can_open": True, **access}
        self.revisions = [{"id": "v1", "source": source, "origin": "original"}]
        self.version = 1

    def add(self, source, author="Riley Chen", **fields):
        self.version += 1
        self.revisions.append({
            "id": f"v{self.version}", "source": source, "origin": "manual", "author_name": author,
            "timestamp": f"2026-12-22T10:{self.version:02d}:00Z", **fields,
        })

    def entry(self, complete=True):
        stand_in = [{"id": "v1", "source": "", "origin": "original"}, self.revisions[-1]]
        return {
            "source_hash": fingerprint(self.original),
            "current": len(self.revisions) - 1 if complete else 1,
            "revisions": self.revisions if complete else stand_in, "chat": [],
            "artifact": {
                "document_id": ITEM, "title": self.title, "version": self.version, "complete": complete, **self.access,
            },
        }

    def conflict(self, index="0"):
        latest = self.revisions[-1]
        return {
            "error": f"{latest.get('author_name')} changed this while you were editing.", "code": "saved_item_changed",
            "changed_by": latest.get("author_name"), "changed_in": latest.get("made_in"),
            "block_revisions": {self.kind: {index: self.entry()}},
        }


class Server:
    def __init__(self, page, stylesheets):
        self.page, self.stylesheets = page, stylesheets
        self.mode = "ask"
        self.destination = PERSONAL
        self.states = {}
        self.item = None
        self.attached = []
        self.saves, self.cancels, self.changes, self.reads = [], [], [], []
        self.unexpected, self.errors = [], []

    def handle(self, route):
        request = route.request
        parsed = urlsplit(request.url)
        method, path = request.method, parsed.path
        if path in ("/harness.html", "/harness.bundle.js"):
            route.fulfill(path=str(FIXTURE / path[1:]), content_type=mimetypes.guess_type(path)[0])
        elif path == "/favicon.ico":
            route.fulfill(status=204, body="")
        elif path.startswith("/static/"):
            asset = STATIC / path.removeprefix("/static/")
            route.fulfill(path=str(asset)) if asset.is_file() else route.fulfill(status=404, body="")
        elif path.startswith("/vendor/"):
            # The harness page sits at the root, so the vendored copy is asked for from there.
            route.fulfill(path=str(STATIC / "v2" / path[1:]), content_type="text/javascript")
        elif path == "/api/saved-blocks/state":
            blocks = request.post_data_json["blocks"]
            route.fulfill(json={
                "mode": self.mode, "destination": self.destination, "personal_available": True,
                "blocks": [{**{key: block[key] for key in ("message_id", "block_kind", "block_index")},
                            **self.states.get(block["block_kind"], {"state": "not_saved"})} for block in blocks],
            })
        elif path == "/api/saved-blocks" and method == "POST":
            body = request.post_data_json
            self.saves.append(body)
            if self.destination["approval_required"] and body.get("workspace_scope") != "personal":
                route.fulfill(json={"state": "waiting_approval", "own": True, "workspace_scope": "group", "group_id": "team-1"})
                return
            if self.item is None:
                self.item = Item(body["block_kind"], body["original_source"].strip(), "Revenue by region")
            elif body.get("as_version_of"):
                self.item.add(body["original_source"].strip())
            route.fulfill(json={
                "state": "saved", "own": True, "workspace_scope": "personal", "document_id": ITEM, "live_item_id": ITEM,
            })
        elif path == "/api/saved-blocks/cancel":
            self.cancels.append(request.post_data_json)
            route.fulfill(json={"state": "not_saved"})
        elif path == f"/api/saved-blocks/{ITEM}" and method == "GET":
            self.reads.append(parse_qs(parsed.query))
            self.answer_item(route)
        elif path.startswith(f"/api/saved-blocks/{ITEM}/") or path.endswith("/block-revision"):
            body = request.post_data_json
            self.changes.append((path, body))
            if body.get("expected_version") != self.item.version:
                route.fulfill(status=409, json=self.item.conflict())
                return
            self.item.add(body["source"])
            if path.endswith("/block-revision"):
                route.fulfill(json={
                    "success": True, "message_id": "reply-1", "block_revisions": {self.item.kind: {"0": self.item.entry()}},
                })
            else:
                self.answer_item(route)
        elif path == f"/api/conversations/{CONVERSATION}/saved-blocks":
            route.fulfill(json={"items": self.attached})
        elif not answer_background_poll(route):
            self.unexpected.append(f"{method} {path}")
            route.fulfill(status=404, json={"error": "Unexpected fixture request."})

    def answer_item(self, route):
        item = self.item
        route.fulfill(json={
            "document_id": ITEM, "title": item.title, "block_kind": item.kind, "block_index": 0,
            "source_hash": fingerprint(item.original), "original_source": item.original,
            "block_revisions": {item.kind: {"0": item.entry()}},
        })

    def attach(self, **fields):
        self.attached = [{
            "document_id": ITEM, "artifact_type": "diagram", "block_kind": "mermaid", "message_id": "question-1",
            "title": "Intake process", "source": self.item.revisions[-1]["source"], "version": self.item.version,
            **self.item.access, **fields,
        }]

    def open(self, reply=None, saved=None, dialog=None):
        self.page.route("**/*", self.handle)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(f"{ORIGIN}/harness.html")
        for stylesheet in self.stylesheets:
            self.page.add_style_tag(path=str(stylesheet))
        kind, source = reply or ("simplechart", CHART)
        metadata = {"block_revisions": {kind: {"0": saved}}} if saved else {}
        self.page.evaluate("""(seed) => {
            const H = window.SavedBlocksHarness;
            H.bootstrap.setState({loading: false, error: null, data: {
                version: '1.0.380', user: {id: 'user-1', display_name: 'Riley Chen', roles: []},
                features: {enable_user_workspace: true}, branding: {app_title: 'Contoso Chat'}, settings: {},
                scope: {groups: [], public_workspaces: []}, catalogs: {models: [], agents: [], prompts: []},
            }});
            H.settings.setState({settings: {artifactSaveMode: seed.mode}, loading: false});
            H.chat.setState({
                activeConversationId: seed.conversation, activeConversationKind: 'personal', conversations: [],
                messages: seed.messages, messagesLoading: false, messagesError: null, metadata: null,
            });
            H.mount({dialog: seed.dialog});
        }""", {
            "mode": self.mode, "conversation": CONVERSATION, "dialog": dialog,
            "messages": [
                {"id": "question-1", "conversation_id": CONVERSATION, "role": "user", "content": "Show it."},
                {"id": "reply-1", "conversation_id": CONVERSATION, "role": "assistant",
                 "content": f"Here it is.\n\n```{kind}\n{source}\n```\n", "metadata": metadata},
            ],
        })
        return self.page


@pytest.fixture(scope="module")
def stylesheets():
    ensure_bundle(entry=FIXTURE / "harness_entry.tsx", bundle=BUNDLE)
    built = sorted((STATIC / "v2" / "assets").glob("*.css"))
    assert built, "Run npm run build in application/v2_ui before the V2 browser tests."
    return built


@pytest.fixture
def server(page, stylesheets):
    fixture = Server(page, stylesheets)
    yield fixture
    assert not fixture.errors, fixture.errors
    assert not fixture.unexpected, fixture.unexpected


def open_diagram_editor(page):
    page.get_by_role("button", name="Edit", exact=False).filter(has_text="Edit").first.click()
    return page.get_by_role("dialog")


def test_one_press_saves_a_chart_and_the_reply_shows_the_item(server):
    page = server.open()
    page.get_by_role("button", name="Save to workspace: Revenue by region").click()
    link = page.get_by_role("link", name="Saved to workspace: open Revenue by region")
    expect(link).to_have_attribute("href", f"/workspace/documents?document_id={ITEM}")
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert server.saves[0]["source_hash"] == fingerprint(CHART)
    # The reply is the item from here on, so an edit is made on it.
    page.get_by_role("button", name="Edit").first.click()
    expect(page.get_by_text("Saved to workspace · version 1.")).to_be_visible()
    assert server.reads[0]["message_id"] == ["reply-1"]


def test_the_choice_to_never_save_keeps_the_action_in_a_menu(server):
    server.mode = "never"
    page = server.open()
    page.get_by_role("button", name="Save options for Revenue by region").click()
    page.get_by_role("button", name="Save to workspace", exact=True).click()
    expect(page.get_by_role("link", name="Saved to workspace: open Revenue by region")).to_be_visible()


def test_a_group_request_waits_can_be_cancelled_and_goes_to_the_persons_own_workspace_when_refused(server):
    server.destination = {"workspace_scope": "group", "group_id": "team-1", "name": "Team", "approval_required": True, "open": True}
    page = server.open()
    page.get_by_role("button", name="Save to workspace: Revenue by region").click()
    expect(page.get_by_text("Waiting for approval")).to_be_visible()
    page.get_by_role("button", name="Cancel request: Revenue by region").click()
    expect(page.get_by_role("button", name="Save to workspace: Revenue by region")).to_be_visible()
    assert len(server.cancels) == 1

    server.states["simplechart"] = {"state": "rejected", "own": True}
    page = server.open()
    page.get_by_role("button", name="Save to my workspace: Revenue by region").click()
    expect(page.get_by_role("link", name="Saved to workspace: open Revenue by region")).to_be_visible()
    assert server.saves[-1]["workspace_scope"] == "personal"


def test_a_change_names_the_version_it_was_made_on(server):
    server.item = Item("mermaid", DIAGRAM, "Intake process")
    server.states["mermaid"] = {"state": "saved", "own": True, "workspace_scope": "personal", "document_id": ITEM, "live_item_id": ITEM}
    page = server.open(("mermaid", DIAGRAM), server.item.entry(complete=False))
    editor = open_diagram_editor(page)
    editor.get_by_label("Mermaid source").fill(MINE)
    editor.get_by_role("button", name="Save version").click()
    expect(editor.get_by_text("Saved to workspace · version 2.")).to_be_visible()
    path, body = server.changes[0]
    assert path == "/api/message/reply-1/block-revision" and body["expected_version"] == 1


def test_someone_elses_change_never_costs_the_reader_their_own(server):
    server.item = Item("mermaid", DIAGRAM, "Intake process")
    server.states["mermaid"] = {"state": "saved", "own": True, "workspace_scope": "personal", "document_id": ITEM, "live_item_id": ITEM}
    page = server.open(("mermaid", DIAGRAM), server.item.entry(complete=False))
    editor = open_diagram_editor(page)
    source = editor.get_by_label("Mermaid source")
    source.fill(MINE)
    server.item.add(THEIRS, author="Blake Ortiz", made_in={"place": "conversation", "conversation_id": "c-2", "title": "Planning"})
    editor.get_by_role("button", name="Save version").click()

    banner = editor.get_by_role("alert")
    expect(banner).to_contain_text("Blake Ortiz changed this diagram while you were editing, in Planning.")
    expect(source).to_have_value(MINE)
    banner.get_by_role("button", name="Review their version").click()
    expect(editor.get_by_text("Approval")).to_be_visible()
    banner.get_by_role("button", name="Back to mine").click()
    expect(source).to_have_value(MINE)

    banner.get_by_role("button", name="Save mine as the newest version").click()
    expect(editor.get_by_text("Saved to workspace · version 3.")).to_be_visible()
    expect(banner).to_have_count(0)
    assert [body["expected_version"] for _path, body in server.changes] == [1, 2]
    editor.get_by_role("tab", name="History").click()
    expect(editor.get_by_text("Blake Ortiz · in Planning")).to_be_visible()


def test_taking_their_version_drops_the_readers_draft_only_when_asked(server):
    server.item = Item("mermaid", DIAGRAM, "Intake process")
    page = server.open(("mermaid", DIAGRAM), server.item.entry(complete=False))
    editor = open_diagram_editor(page)
    editor.get_by_label("Mermaid source").fill(MINE)
    server.item.add(THEIRS, author="Blake Ortiz", made_in={"place": "elsewhere"})
    editor.get_by_role("button", name="Save version").click()
    expect(editor.get_by_role("alert")).to_contain_text("in another conversation")
    editor.get_by_role("button", name="Discard mine and use theirs").click()
    expect(editor.get_by_label("Mermaid source")).to_have_value(THEIRS)


def test_an_item_opened_from_documents_is_changed_there(server):
    server.item = Item("mermaid", DIAGRAM, "Intake process")
    page = server.open(dialog={"documentId": ITEM, "workspace": "personal", "title": "Intake process"})
    editor = page.get_by_role("dialog", name="Editing Intake process")
    editor.get_by_label("Mermaid source").fill(MINE)
    editor.get_by_role("button", name="Save version").click()
    expect(editor.get_by_text("Saved to workspace · version 2.")).to_be_visible()
    path, body = server.changes[0]
    assert path == f"/api/saved-blocks/{ITEM}/revision"
    assert body["workspace"] == "personal" and body["expected_version"] == 1


def test_someone_who_may_only_view_gets_no_way_to_change_it(server):
    server.item = Item("mermaid", DIAGRAM, "Intake process", can_edit=False)
    page = server.open(dialog={"documentId": ITEM, "workspace": "personal", "title": "Intake process"})
    editor = page.get_by_role("dialog", name="Editing Intake process")
    expect(editor.get_by_text("You can view this diagram but not change it.")).to_be_visible()
    editor.get_by_label("Mermaid source").fill(MINE)
    expect(editor.get_by_role("button", name="Save version")).to_be_disabled()


def test_an_item_from_documents_is_shown_with_the_question_that_added_it(server):
    server.item = Item("mermaid", DIAGRAM, "Intake process")
    server.attach()
    page = server.open(("mermaid", THEIRS))
    card = page.get_by_role("region", name="Intake process from Documents")
    expect(card).to_be_visible()
    order = page.evaluate("""() => [...document.querySelectorAll('[data-scroll-message-id]')]
        .find((row) => row.querySelector('section[aria-label$="from Documents"]')).dataset.scrollMessageId""")
    assert order == "question-1"
    assert server.reads[0]["conversation_id"] == [CONVERSATION]


def test_a_revised_block_is_offered_as_a_new_version_and_never_added_by_itself(server):
    server.item = Item("mermaid", DIAGRAM, "Intake process")
    server.attach()
    page = server.open(("mermaid", THEIRS))
    page.get_by_role("button", name="Save options for graph TD").click()
    assert server.saves == []
    page.get_by_role("button", name="Save as a new version of “Intake process”").click()
    expect(page.get_by_role("link", name="Saved to workspace: open Intake process")).to_be_visible()
    assert server.saves[0]["as_version_of"] == ITEM


def test_an_item_that_was_deleted_keeps_the_version_last_shown(server):
    server.item = Item("mermaid", DIAGRAM, "Intake process", live=False, can_edit=False, can_open=False)
    server.attach(frozen_reason="unshared")
    page = server.open(("mermaid", THEIRS))
    card = page.get_by_role("region", name="Intake process from Documents")
    expect(card.get_by_text("no longer shared with you")).to_be_visible()
    expect(card.get_by_text("Review")).to_be_visible()
    assert server.reads == []
