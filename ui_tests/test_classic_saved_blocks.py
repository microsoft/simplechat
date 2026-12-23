# test_classic_saved_blocks.py
"""
Browser test for the Save to workspace control on charts, diagrams and images in the classic chat.
Version: 1.0.436
Implemented in: 1.0.408

Loads the real diagram and save modules on a bare page and answers their requests. It ensures that each
diagram of a reply gets one control however often the reply is drawn, that saving names the block by its
place and original source, that a saved one opens in the modern interface, and that the control's words
never become part of the text a person selects to mask.
"""

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect


pytestmark = pytest.mark.ui

STATIC = Path(__file__).resolve().parents[1] / "application" / "single_app" / "static"
ORIGIN = "https://simplechat.test"
REPLY = "Before\n\n```mermaid\ngraph TD\n  A --> B\n```\n\nMiddle\n\n```mermaid\ngraph TD\n  C --> D\n```\n\nAfter"
PAGE = """<!doctype html><html><head><link rel="stylesheet" href="/static/css/bootstrap.min.css"></head>
<body><div class="message ai-message" data-message-id="reply-1"><div class="message-text" id="text"></div></div>
<script src="/static/js/bootstrap/bootstrap.bundle.min.js"></script></body></html>"""


class Server:
    def __init__(self, page):
        self.page = page
        self.mode = "ask"
        self.saved, self.cancelled, self.asked = [], [], []
        self.states = {}
        self.answer = {"state": "saved", "own": True, "workspace_scope": "personal", "document_id": "doc-1"}
        self.errors = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.route("**/*", self.handle)
        page.goto(f"{ORIGIN}/page.html")

    def handle(self, route):
        path = urlsplit(route.request.url).path
        if path == "/page.html":
            route.fulfill(content_type="text/html", body=PAGE)
        elif path.startswith("/static/"):
            asset = STATIC / path.removeprefix("/static/")
            route.fulfill(path=str(asset)) if asset.is_file() else route.fulfill(status=404, body="")
        elif path == "/api/saved-blocks/state":
            body = json.loads(route.request.post_data)
            self.asked.append(body)
            route.fulfill(json={
                "mode": self.mode, "personal_available": True,
                "destination": {"workspace_scope": "personal", "name": "My workspace", "approval_required": False, "open": True},
                "blocks": [{**block, **self.states.get(block["block_index"], {"state": "not_saved"})} for block in body["blocks"]],
            })
        elif path == "/api/saved-blocks":
            self.saved.append(json.loads(route.request.post_data))
            route.fulfill(json=self.answer)
        elif path == "/api/saved-blocks/cancel":
            self.cancelled.append(json.loads(route.request.post_data))
            route.fulfill(json={"state": "not_saved"})
        else:
            route.fulfill(status=404, body="")

    def draw(self, times=1):
        self.page.evaluate("""async ([markdown, times]) => {
            window.currentConversationId = 'conv-1';
            const diagrams = await import('/static/js/chat/chat-inline-diagrams.js');
            const saves = await import('/static/js/chat/chat-workspace-save.js');
            const found = diagrams.extractInlineDiagramBlocks(markdown);
            const html = found.markdown.split('\\n\\n').filter(Boolean).map((part) => `<p>${part}</p>`).join('');
            const message = document.querySelector('.message');
            document.getElementById('text').innerHTML = diagrams.injectInlineDiagramHtml(html, found.blocks);
            for (let count = 0; count < times; count += 1) saves.attachBlockSaveControls(message);
        }""", [REPLY, times])
        return self.page.locator("#text")


@pytest.fixture
def server(page):
    fixture = Server(page)
    yield fixture
    assert not fixture.errors, fixture.errors


def test_each_diagram_has_one_control_and_saving_names_that_diagram(server):
    reply = server.draw(times=2)
    expect(reply.get_by_role("button", name="Save to workspace: diagram")).to_have_count(2)
    reply.get_by_role("button", name="Save to workspace: diagram 2").click()
    link = reply.get_by_role("link", name="Saved to workspace")
    expect(link).to_have_attribute("href", "/v2/workspace/documents?document_id=doc-1")
    body = server.saved[0]
    assert (body["conversation_id"], body["message_id"], body["block_kind"], body["block_index"]) == (
        "conv-1", "reply-1", "mermaid", 1,
    )
    assert body["shared"] is False and body["source_hash"] == server.asked[0]["blocks"][1]["source_hash"]
    assert len({block["source_hash"] for block in server.asked[0]["blocks"]}) == 2


def test_a_group_request_can_be_cancelled_and_a_refused_one_goes_to_the_persons_own_workspace(server):
    server.states = {
        0: {"state": "waiting_approval", "own": True, "workspace_scope": "group", "group_id": "team-1"},
        1: {"state": "rejected", "own": True, "workspace_scope": "group", "group_id": "team-1"},
    }
    reply = server.draw()
    reply.get_by_role("button", name="Cancel request: diagram 1").click()
    expect(reply.get_by_role("button", name="Save to workspace: diagram 1")).to_be_visible()
    reply.get_by_role("button", name="Save to my workspace: diagram 2").click()
    expect(reply.get_by_role("link", name="Saved to workspace")).to_be_visible()
    assert server.saved[0]["workspace_scope"] == "personal" and len(server.cancelled) == 1


def test_a_diagram_saved_to_a_group_opens_in_that_group(server):
    server.states = {0: {"state": "saved", "workspace_scope": "group", "group_id": "team-1", "document_id": "doc-9"}}
    expect(server.draw().get_by_role("link", name="Saved to workspace")).to_have_attribute(
        "href", "/v2/groups/team-1/documents?document_id=doc-9",
    )


def test_someone_who_never_saves_finds_it_in_the_menu(server):
    server.mode = "never"
    reply = server.draw()
    expect(reply.get_by_role("button", name="Save to workspace: diagram 1")).to_have_count(0)
    reply.get_by_role("button", name="Save options for diagram 1").click()
    reply.get_by_role("button", name="Save to workspace: diagram 1").click()
    expect(reply.get_by_role("link", name="Saved to workspace")).to_be_visible()
    assert "workspace_scope" not in server.saved[0]


def test_a_generated_image_has_one_control_and_is_named_by_its_message(server):
    server.page.evaluate("""async () => {
        window.currentConversationId = 'conv-1';
        const saves = await import('/static/js/chat/chat-workspace-save.js');
        document.getElementById('text').innerHTML = '<img alt="Generated" data-save-message-id="image-1">';
        const message = document.querySelector('.message');
        saves.attachBlockSaveControls(message);
        saves.attachBlockSaveControls(message);
    }""")
    button = server.page.get_by_role("button", name="Save to workspace: image")
    expect(button).to_have_count(1)
    button.click()
    expect(server.page.get_by_role("link", name="Saved to workspace")).to_be_visible()
    body = server.saved[0]
    assert (body["message_id"], body["block_kind"], body["block_index"]) == ("image-1", "image", 0)


def test_the_controls_words_are_not_part_of_a_selection(server):
    reply = server.draw()
    expect(reply.get_by_role("button", name="Save to workspace: diagram")).to_have_count(2)
    selected = server.page.evaluate("""async () => {
        const math = await import('/static/js/chat/chat-math.js');
        const root = document.getElementById('text');
        const range = document.createRange();
        range.selectNodeContents(root.lastElementChild);
        const bare = root.cloneNode(true);
        bare.querySelectorAll('.sc-block-save-control').forEach((element) => element.remove());
        const found = math.getMathAwareSelection(root, range);
        return {text: found.text, start: found.start, expected: bare.textContent.lastIndexOf('After')};
    }""")
    assert selected["text"] == "After" and selected["start"] == selected["expected"]
