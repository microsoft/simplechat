# test_v2_saved_images.py
"""
Browser tests for generated images saved to a workspace, in the V2 interface.
Version: 1.0.418
Implemented in: 1.0.418

Exercises the real message list, image editor, save control and View dialog, bundled by
fixtures/saved_blocks. A small server in this file answers their requests the way
route_backend_saved_blocks and the image revision routes do. It ensures that one press saves an image
without a dialog, that a change names the version it was made on, that someone else's change is shown
before the reader makes another, and that an image from Documents is shown where it was added.
"""

import io
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ui_tests.fixtures.playwright_connection import connect_options  # noqa: E402,F401
from ui_tests.test_v2_saved_blocks import CONVERSATION, ITEM, Server, stylesheets  # noqa: E402,F401


pytestmark = pytest.mark.ui

MESSAGE = "image-1"
TITLE = "A red lighthouse"
SAVED = {"state": "saved", "own": True, "workspace_scope": "personal", "document_id": ITEM, "live_item_id": ITEM}
CAPABILITY = {
    "enabled": True, "mode": "edit", "model_name": "image-model", "provider_label": "Provider", "cloud_label": "Cloud",
    "availability": "documented", "editing": True, "masking": False, "sizes": [], "qualities": [], "backgrounds": [],
    "max_reference_images": 4,
}


def png(color):
    data = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(data, format="PNG")
    return data.getvalue()


class SavedImage:
    """One saved image: its versions, and what this reader may do with it."""

    def __init__(self, **access):
        self.access = {"live": True, "can_edit": True, "can_open": True, **access}
        self.revisions = [{"id": "v1", "origin": "original", "prompt": TITLE, "instruction": ""}]
        self.current, self.version = 0, 1

    def add(self, instruction, author="Riley Chen", **fields):
        self.version += 1
        self.revisions.append({
            "id": f"v{self.version}", "origin": "ai", "prompt": f"{TITLE}. {instruction}", "instruction": instruction,
            "author_name": author, "method": "edit", "timestamp": f"2026-12-22T10:{self.version:02d}:00Z", **fields,
        })
        self.current = len(self.revisions) - 1

    def entry(self, complete=True):
        shown = self.revisions[self.current]
        return {
            "current": self.current if complete or not self.current else 1,
            "revisions": self.revisions if complete else [{"id": "v1", "origin": "original", "prompt": "", "instruction": ""}, shown]
            if self.current else [shown], "chat": [],
            "artifact": {"document_id": ITEM, "title": TITLE, "version": self.version, "complete": complete, **self.access},
        }


class ImageServer(Server):
    def __init__(self, page, sheets):
        super().__init__(page, sheets)
        self.served, self.shared = [], False

    def handle(self, route):
        request = route.request
        parsed = urlsplit(request.url)
        path, method = parsed.path, request.method
        if path in (f"/api/image/{MESSAGE}", f"/api/saved-blocks/{ITEM}/image"):
            asked = parse_qs(parsed.query)
            self.served.append((path, asked))
            route.fulfill(content_type="image/png", body=png("green" if asked.get("rev", ["v1"]) != ["v1"] else "red"))
        elif path == "/api/saved-blocks" and method == "POST":
            self.saves.append(request.post_data_json)
            self.item = self.item or SavedImage()
            route.fulfill(json=SAVED)
        elif path.endswith(("/revision", "/current", "/image-revision", "/image-revision/current")):
            body = request.post_data_json
            self.changes.append((path, body))
            if body.get("expected_version") != self.item.version:
                latest = self.item.revisions[-1]
                route.fulfill(status=409, json={
                    "error": f"{latest['author_name']} changed this while you were editing.", "code": "saved_item_changed",
                    "changed_by": latest["author_name"], "changed_in": latest.get("made_in"),
                    "image_revisions": self.item.entry(),
                })
                return
            if path.endswith("/current"):
                self.item.current = next(i for i, item in enumerate(self.item.revisions) if item["id"] == body["revision_id"])
                self.item.version += 1
            else:
                self.item.add(body["instruction"])
            if "/api/message/" in path:
                route.fulfill(json={
                    "success": True, "message_id": MESSAGE, "image_revisions": self.item.entry(),
                    "image_url": f"/api/image/{MESSAGE}?rev={self.item.revisions[self.item.current]['id']}",
                })
            else:
                self.answer_item(route)
        else:
            super().handle(route)

    def answer_item(self, route):
        route.fulfill(json={
            "document_id": ITEM, "title": TITLE, "block_kind": "image", "block_index": 0, "source_hash": "image",
            "image_revisions": self.item.entry(), "image_url": f"/api/saved-blocks/{ITEM}/image?rev=v1",
        })

    def attach(self, **fields):
        self.attached = [{
            "document_id": ITEM, "workspace": "personal", "artifact_type": "image", "block_kind": "image",
            "message_id": "question-1", "title": TITLE, "source": "", "prompt": TITLE,
            "revision_id": self.item.revisions[self.item.current]["id"], "version": self.item.version,
            **self.item.access, **fields,
        }]

    def show(self, saved=False, upload=False, message=True, dialog=False):
        page = self.open(dialog={"documentId": ITEM, "workspace": "personal", "title": TITLE, "image": True} if dialog else None)
        entry = self.item.entry(complete=False) if saved else None
        page.evaluate("""(seed) => {
            const H = window.SavedBlocksHarness;
            const data = H.bootstrap.getState().data;
            H.bootstrap.setState({data: {
                ...data, features: {...data.features, enable_image_generation: true}, capabilities: {image_edit: seed.capability},
            }});
            H.chat.setState({messages: [
                {id: 'question-1', conversation_id: seed.conversation, role: 'user', content: 'Draw it.'},
                ...(seed.message ? [{
                    id: seed.id, conversation_id: seed.conversation, role: 'image', prompt: seed.title,
                    content: `/api/image/${seed.id}${seed.entry ? '?rev=' + seed.entry.revisions[seed.entry.current].id : ''}`,
                    metadata: {...(seed.entry ? {image_revisions: seed.entry} : {}), ...(seed.upload ? {is_user_upload: true} : {})},
                }] : []),
            ]});
        }""", {
            "capability": CAPABILITY, "conversation": CONVERSATION, "id": MESSAGE, "title": TITLE, "entry": entry,
            "message": message and not dialog, "upload": upload,
        })
        return page


@pytest.fixture
def server(page, stylesheets):  # noqa: F811
    fixture = ImageServer(page, stylesheets)
    yield fixture
    assert not fixture.errors, fixture.errors
    assert not fixture.unexpected, fixture.unexpected


def open_editor(page):
    page.locator(f"#message-{MESSAGE}").hover()
    page.get_by_title("Change this image").click()
    return page.get_by_role("dialog", name="Edit image")


def ask(editor, text):
    editor.get_by_label("Describe the change").fill(text)
    editor.get_by_role("button", name="Edit using source image").click()


def test_one_press_saves_an_image_and_an_edit_is_made_on_the_item(server):
    page = server.show()
    button = page.get_by_role("button", name="Save to workspace: image")
    expect(button).to_be_visible()
    button.click()
    expect(page.get_by_role("link", name="Saved to workspace: open image")).to_have_attribute(
        "href", f"/workspace/documents?document_id={ITEM}",
    )
    expect(page.get_by_role("dialog")).to_have_count(0)
    body = server.saves[0]
    assert (body["message_id"], body["block_kind"], body["source_hash"]) == (MESSAGE, "image", "image")
    assert "original_source" not in body
    editor = open_editor(page)
    expect(editor.get_by_text("Saved to workspace · version 1.")).to_be_visible()
    ask(editor, "Make it green")
    expect(editor.get_by_text("Saved to workspace · version 2.")).to_be_visible()
    path, change = server.changes[0]
    assert path == f"/api/message/{MESSAGE}/image-revision" and change["expected_version"] == 1
    assert "expected_revision_count" not in change
    expect(page.locator(f"#message-{MESSAGE} img").first).to_have_attribute("src", re.compile(r"rev=v2$"))


def test_an_upload_has_no_save_control(server):
    page = server.show(upload=True)
    expect(page.locator(f"#message-{MESSAGE} img").first).to_be_visible()
    page.wait_for_timeout(200)
    expect(page.get_by_role("button", name="Save to workspace: image")).to_have_count(0)


def test_history_loads_with_the_editor_and_says_who_changed_it_and_where(server):
    server.item = SavedImage()
    server.states["image"] = SAVED
    server.item.add("At dusk", author="Blake Ortiz", made_in={"place": "conversation", "conversation_id": "c-2", "title": "Planning"})
    server.item.add("With birds")
    page = server.show(saved=True)
    editor = open_editor(page)
    editor.get_by_role("button", name="History").click()
    expect(editor.get_by_text("Blake Ortiz · in Planning")).to_be_visible()
    expect(editor.get_by_role("img", name=re.compile("^Version "))).to_have_count(3)
    editor.get_by_role("button", name="Restore").last.click()
    expect(editor.get_by_text("Saved to workspace · version 4.")).to_be_visible()
    assert server.changes[0][1] == {"conversation_id": CONVERSATION, "revision_id": "v1", "expected_version": 3}


def test_someone_elses_change_is_shown_before_another_is_made(server):
    server.item = SavedImage()
    server.states["image"] = SAVED
    page = server.show(saved=True)
    editor = open_editor(page)
    expect(editor.get_by_text("Saved to workspace · version 1.")).to_be_visible()
    server.item.add("At dusk", author="Blake Ortiz", made_in={"place": "elsewhere"})
    ask(editor, "Make it green")
    banner = editor.get_by_role("alert").filter(has_text="Blake Ortiz changed this image")
    expect(banner).to_contain_text("in another conversation")
    expect(banner.get_by_role("button", name="Save mine as the newest version")).to_have_count(0)
    banner.get_by_role("button", name="Review their version").click()
    expect(editor.get_by_role("img", name=TITLE)).to_have_attribute("src", re.compile(r"rev=v2$"))
    banner.get_by_role("button", name="Use their version").click()
    expect(banner).to_have_count(0)
    expect(editor.get_by_text("Saved to workspace · version 2.")).to_be_visible()
    ask(editor, "Make it green")
    expect(editor.get_by_text("Saved to workspace · version 3.")).to_be_visible()
    assert [body["expected_version"] for _path, body in server.changes] == [1, 2]


def test_an_image_opened_from_documents_is_changed_there_and_can_be_downloaded(server):
    server.item = SavedImage()
    page = server.show(dialog=True)
    editor = page.get_by_role("dialog", name="Edit image")
    link = editor.get_by_role("link", name="Download this image")
    expect(link).to_have_attribute("href", f"/api/saved-blocks/{ITEM}/image?workspace=personal&rev=v1&download=1")
    ask(editor, "Make it green")
    expect(editor.get_by_text("Saved to workspace · version 2.")).to_be_visible()
    path, body = server.changes[0]
    assert path == f"/api/saved-blocks/{ITEM}/revision"
    assert (body["workspace"], body["expected_version"], body["operation"]) == ("personal", 1, "edit")
    expect(editor.get_by_role("img", name=TITLE)).to_have_attribute("src", re.compile(r"rev=v2$"))


def test_someone_who_may_only_view_gets_no_way_to_change_it(server):
    server.item = SavedImage(can_edit=False)
    server.item.add("At dusk")
    page = server.show(dialog=True)
    editor = page.get_by_role("dialog", name="Edit image")
    expect(editor.get_by_text("You can view this image but not change it.")).to_be_visible()
    expect(editor.get_by_label("Describe the change")).to_be_disabled()
    editor.get_by_role("button", name="History").click()
    expect(editor.get_by_role("button", name="Restore")).to_be_disabled()


def test_an_image_from_documents_is_shown_with_the_question_that_added_it(server):
    server.item = SavedImage()
    server.attach()
    page = server.show(message=False)
    card = page.get_by_role("region", name=f"{TITLE} from Documents")
    expect(card.get_by_role("img", name=TITLE)).to_have_js_property("naturalWidth", 64)
    assert server.served[0][1] == {"conversation_id": [CONVERSATION], "shared": ["false"], "rev": ["v1"]}
    card.get_by_role("button", name="Use as reference").click()
    references = page.evaluate("() => window.SavedBlocksHarness.chat.getState().composerImageReferences")
    assert references == [{"type": "document", "document_id": ITEM, "scope": "personal", "scope_id": None}]
    card.get_by_role("button", name="Edit").click()
    expect(page.get_by_role("dialog", name="Edit image")).to_be_visible()


def test_an_image_no_longer_shared_keeps_the_version_last_shown(server):
    server.item = SavedImage(live=False, can_edit=False, can_open=False)
    server.attach(frozen_reason="unshared")
    page = server.show(message=False)
    card = page.get_by_role("region", name=f"{TITLE} from Documents")
    expect(card.get_by_text("This image is no longer shared with you.")).to_be_visible()
    expect(card.get_by_role("img", name=TITLE)).to_be_visible()
    expect(card.get_by_role("button")).to_have_count(0)
    assert server.reads == []
