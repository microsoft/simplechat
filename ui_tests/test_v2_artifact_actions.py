# test_v2_artifact_actions.py
"""
Browser regressions for "Save to workspace" and "Create PowerPoint" on V2 generated-artifact cards.
Version: 1.0.372
Implemented in: 0.261.448

Classic's generated-artifact card offers both actions; the V2 card offered only Download and View.
The V2 actions call the same routes: ``POST /api/chat_artifacts/saves`` (where the conversation saves
to and how far each file got, from 1.0.372), ``POST /api/chat_artifacts/promote`` (the save) and
``POST /api/message/export-powerpoint`` (a deck built from a stored Markdown file beside the reply
that carries it).

Exercises the real card, actions, save control, workspace dialog, stores, toaster and export machinery, bundled
by fixtures/artifact_actions. Only HTTP answers are replaced; no live application data is read or
modified.
"""

import json
import mimetypes
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Imported through the package: a bare `harness_build` would collide with the orchestration
# fixture module of the same name when both suites run in one session.
from ui_tests.fixtures.agent_delegation.harness_build import ensure_bundle  # noqa: E402
from ui_tests.fixtures.playwright_connection import connect_options  # noqa: E402,F401


pytestmark = pytest.mark.ui

FIXTURE = ROOT / "ui_tests" / "fixtures" / "artifact_actions"
BUNDLE = FIXTURE / "harness.bundle.js"
STATIC = ROOT / "application" / "single_app" / "static"
ORIGIN = "https://simplechat.test"
CONVERSATION = "conv-1"
REPLY = "reply-1"
GROUP = "group-1"
PUBLIC_WORKSPACE = "public-1"
MARKDOWN_NAME = "analysis-summary.md"
CSV_NAME = "rows.csv"

REFUSED = "Artifact publication is not permitted."
UNCONFIRMED = (
    "Publication could not be fully confirmed. Check the existing destination; no second copy was created."
)
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def artifact(**extra):
    """A generated file as the card receives it, after readGeneratedArtifacts normalised it."""
    record = {
        "capability": "analyze",
        "artifact_message_id": "art-md",
        "conversation_id": CONVERSATION,
        "document_id": "",
        "export_run_id": "",
        "run_id": "",
        "background_export": False,
        "suppress_assistant_table_export": False,
        "storage_scope": "chat",
        "file_name": MARKDOWN_NAME,
        "output_format": "md",
        "preview_text": "# Findings\n\nEvery state has exactly one capital city.",
    }
    record.update(extra)
    return record


def spreadsheet(**extra):
    return artifact(
        capability="tabular", artifact_message_id="art-csv", file_name=CSV_NAME, output_format="csv",
        row_count=3, preview_text="", preview_rows=[{"State": "Alabama", "Capital": "Montgomery"}], **extra,
    )


def card(record, *, message_id=REPLY, embedded=False):
    return {"artifact": record, "conversationId": CONVERSATION, "messageId": message_id, "embedded": embedded}


PERSONAL = {"workspace_scope": "personal", "name": "My workspace", "approval_required": False, "open": True}
TO_GROUP = {
    "workspace_scope": "group", "group_id": GROUP, "name": "Marketing", "approval_required": True, "open": True,
}


def promotion_answer(status="queued", approval_required=False, **extra):
    """What POST /api/chat_artifacts/promote answers (route_enhanced_citations)."""
    body = {
        "message": "Generated artifact added to your personal workspace.",
        "workspace_scope": "personal",
        "approval_required": approval_required,
        "document": {"id": "doc-1", "file_name": f"{MARKDOWN_NAME} (artifact 000001)", "status": "Queued for processing"},
        "publication": {"id": "receipt-1", "state": status, "document_id": "doc-1", "unresolved_stages": []},
    }
    body.update(extra)
    return body


class ArtifactApi:
    """The two routes the actions call, answered the way route_* answers, with the requests seen."""

    def __init__(self, page):
        self.page = page
        self.promotions = []
        self.cancellations = []
        self.reads = []
        # What POST /api/chat_artifacts/saves answers. Tests change it to move a file along.
        self.mode = "ask"
        self.destination = PERSONAL
        self.personal_available = True
        self.files = {}
        self.promote_answers = []
        self.exports = []
        self.export_answer = None
        # When a list, requests are parked in it and left unanswered until the test answers them.
        self.held_promotions = None
        self.held_exports = None
        self.requests = []
        self.errors = []
        self.unexpected = []
        self.expected_http_failures = set()

    def handle(self, route):
        request = route.request
        parsed = urlsplit(request.url)
        method = request.method
        if f"{parsed.scheme}://{parsed.netloc}" != ORIGIN:
            self.unexpected.append(f"{method} {request.url}")
            route.abort()
            return
        path = parsed.path
        self.requests.append((method, path))
        if method == "GET" and path == "/harness.html":
            route.fulfill(path=str(FIXTURE / "harness.html"), content_type="text/html")
        elif method == "GET" and path == "/harness.bundle.js":
            route.fulfill(path=str(BUNDLE), content_type="application/javascript")
        elif method == "GET" and path == "/favicon.ico":
            route.fulfill(status=204, body="")
        elif method == "GET" and path.startswith("/static/"):
            asset = (STATIC / path.removeprefix("/static/")).resolve()
            if asset.is_relative_to(STATIC.resolve()) and asset.is_file():
                route.fulfill(path=str(asset), content_type=mimetypes.guess_type(asset.name)[0] or "application/octet-stream")
            else:
                self.unexpected.append(f"{method} {path}")
                route.fulfill(status=404, body="")
        elif method == "POST" and path == "/api/chat_artifacts/promote":
            self.promotions.append(request.post_data_json)
            self.answer_promotion(route)
        elif method == "POST" and path == "/api/chat_artifacts/saves":
            body = request.post_data_json
            self.reads.append(body)
            route.fulfill(status=200, json={
                "mode": self.mode, "destination": self.destination, "personal_available": self.personal_available,
                "files": {name: self.files.get(name, {"state": "not_saved"}) for name in body["message_ids"]},
            })
        elif method == "POST" and path == "/api/chat_artifacts/saves/cancel":
            self.cancellations.append(request.post_data_json)
            route.fulfill(status=200, json={"state": "not_saved"})
        elif method == "POST" and path == "/api/message/export-powerpoint":
            self.exports.append(request.post_data_json)
            self.answer_export(route)
        else:
            self.unexpected.append(f"{method} {path}")
            route.fulfill(status=404, json={"error": "Unexpected fixture request."})

    def answer_promotion(self, route):
        if self.held_promotions is not None:
            self.held_promotions.append(route)
            return
        status, body = self.promote_answers.pop(0) if self.promote_answers else (200, promotion_answer())
        if status >= 400:
            self.expected_http_failures.add(("/api/chat_artifacts/promote", status))
        route.fulfill(status=status, json=body)

    def answer_export(self, route):
        if self.held_exports is not None:
            self.held_exports.append(route)
            return
        if self.export_answer:
            status, body = self.export_answer
            self.expected_http_failures.add(("/api/message/export-powerpoint", status))
            route.fulfill(status=status, json=body)
            return
        route.fulfill(status=200, body=b"PK\x03\x04pptx", headers={
            "Content-Type": PPTX,
            "Content-Disposition": 'attachment; filename="message_export_20260102_030405.pptx"',
        })


SEED = r"""
(seed) => {
    const H = window.ArtifactHarness;
    H.stores.bootstrap.useBootstrapStore.setState({
        data: {
            version: '0.261.448',
            user: {id: 'user-1', display_name: 'Riley Chen', roles: []},
            features: seed.features,
            branding: {app_title: 'Contoso Chat'},
            settings: {},
            scope: {
                groups: seed.groups,
                public_workspaces: seed.publicWorkspaces,
                active_group_id: null,
                active_group_name: null,
                active_public_workspace_id: null,
            },
            catalogs: {models: [], agents: [], prompts: []},
        },
        loading: false,
        error: null,
    });
    H.stores.chat.useChatStore.setState({
        activeConversationId: seed.conversation,
        activeConversationKind: seed.kind,
        conversations: [],
        messages: [],
        metadata: null,
    });
    H.stores.saves.useWorkspaceSaveStore.setState({conversations: {}, files: {}, busy: {}});
    H.stores.settings.useUserSettingsStore.setState({settings: {artifactSaveMode: seed.mode}, loading: false});
    H.mount(seed.cards);
}
"""

ALL_WORKSPACES = {"enable_user_workspace": True, "enable_group_workspaces": True, "enable_public_workspaces": True}


class Harness(ArtifactApi):
    """The card in a browser page, driven the way a reader drives it."""

    def __init__(self, page, stylesheets):
        super().__init__(page)
        self.stylesheets = stylesheets
        self.seed = None

    def open(self, cards, *, kind="personal", features=None):
        self.page.route("**/*", self.handle)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("console", self.record_console)
        self.page.goto(f"{ORIGIN}/harness.html")
        for stylesheet in self.stylesheets:
            self.page.add_style_tag(path=str(stylesheet))
        self.seed = {
            "conversation": CONVERSATION,
            "kind": kind,
            "mode": self.mode,
            "features": ALL_WORKSPACES if features is None else features,
            "groups": [{"id": GROUP, "name": "Marketing"}],
            "publicWorkspaces": [{"id": PUBLIC_WORKSPACE, "name": "Public library"}],
            "cards": cards,
        }
        self.page.evaluate(SEED, self.seed)

    def reseed(self, **changes):
        """Replace the seeded stores and draw the cards again, as a remount does."""
        self.seed.update(changes)
        self.page.evaluate(SEED, self.seed)

    def record_console(self, message):
        if message.type != "error":
            return
        path = urlsplit(message.location.get("url", "")).path
        status = re.search(r"^Failed to load resource: the server responded with a status of (\d+)", message.text)
        if status and (path, int(status.group(1))) in self.expected_http_failures:
            return
        self.errors.append(message.text)

    def card_of(self, file_name):
        return self.page.locator("section").filter(has_text=file_name)

    def save_button(self, file_name=MARKDOWN_NAME):
        return self.card_of(file_name).get_by_role(
            "button", name=re.compile(r"^(Save to workspace|Save to my workspace|Check again|Cancel request):"),
        )

    def status(self, text, file_name=MARKDOWN_NAME):
        return self.card_of(file_name).get_by_role("status").filter(has_text=text)

    def menu_button(self, file_name=MARKDOWN_NAME):
        return self.card_of(file_name).get_by_role("button", name=f"Save options for {file_name}")

    def powerpoint_button(self, file_name=MARKDOWN_NAME):
        return self.card_of(file_name).get_by_role("button", name=re.compile("^Create PowerPoint"))

    @property
    def dialog(self):
        return self.page.get_by_role("dialog")

    def toast(self, text):
        return self.page.get_by_role("status").filter(has_text=text)

    def alert(self, text):
        return self.page.get_by_role("alert").filter(has_text=text)

    def no_horizontal_scroll(self):
        return self.page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")


@pytest.fixture(scope="module")
def harness_assets():
    index = STATIC / "v2" / "index.html"
    assert index.is_file(), "Build the V2 SPA first: cd application/v2_ui; npx vite build"
    hrefs = re.findall(r'<link\b[^>]*href="([^"]+\.css)"', index.read_text(encoding="utf-8"))
    stylesheets = [STATIC / href.removeprefix("/static/") for href in hrefs]
    assert stylesheets and all(sheet.is_file() for sheet in stylesheets), stylesheets
    ensure_bundle(entry=FIXTURE / "harness_entry.tsx", bundle=BUNDLE)
    yield stylesheets
    BUNDLE.unlink(missing_ok=True)


@pytest.fixture
def harness(page, harness_assets):
    api = Harness(page, harness_assets)
    yield api
    # The requests nobody answered come first: they are the usual cause of a console 404.
    assert not api.unexpected, api.unexpected
    assert not api.errors, api.errors


# Which files get which button -----------------------------------------------------------------


def test_a_markdown_file_offers_both_actions_and_a_spreadsheet_only_the_workspace(harness):
    harness.open([card(artifact()), card(spreadsheet())])

    markdown = harness.card_of(MARKDOWN_NAME)
    expect(markdown.get_by_role("button", name=re.compile("^Download MD"))).to_be_visible()
    expect(harness.powerpoint_button()).to_have_accessible_name(f"Create PowerPoint from {MARKDOWN_NAME}")
    expect(harness.save_button()).to_have_accessible_name(f"Save to workspace: {MARKDOWN_NAME}")

    expect(harness.save_button(CSV_NAME)).to_be_visible()
    expect(harness.powerpoint_button(CSV_NAME)).to_have_count(0)
    assert sorted(harness.reads[0]["message_ids"]) == ["art-csv", "art-md"], "One request asks for both files"


def test_a_withheld_file_offers_neither(harness):
    harness.open([card(artifact(approval={"state": "pending_approval", "viewer_can_approve": False}))])

    expect(harness.page.get_by_text("waiting for approval", exact=False).first).to_be_visible()
    expect(harness.save_button()).to_have_count(0)
    expect(harness.powerpoint_button()).to_have_count(0)
    assert not harness.reads


def test_an_orchestration_file_card_can_be_saved_too(harness):
    harness.open([card(spreadsheet(), embedded=True)])

    expect(harness.page.get_by_role("button", name=re.compile("^Download CSV"))).to_be_visible()
    harness.page.get_by_role("button", name=f"Save to workspace: {CSV_NAME}").click()
    expect(harness.page.get_by_role("status").filter(has_text="Saved to workspace")).to_be_visible()
    assert harness.promotions[0]["message_id"] == "art-csv"


# Save to workspace ----------------------------------------------------------------------------


def test_saving_takes_one_press_and_opens_no_dialog(harness):
    harness.open([card(artifact())])
    harness.save_button().click()

    expect(harness.status("Saved to workspace")).to_be_visible()
    expect(harness.dialog).to_have_count(0)
    # An explicit destination and nothing else: no request_id, so a retry is not a second copy.
    assert harness.promotions == [{"conversation_id": CONVERSATION, "message_id": "art-md", "workspace_scope": "personal"}]
    link = harness.status("Saved to workspace").get_by_role("link")
    expect(link).to_have_attribute("href", "/workspace/documents?document_id=doc-1")
    expect(harness.save_button()).to_have_count(0)


@pytest.mark.parametrize("mode", ["ask", "always", "never"])
def test_a_file_saved_earlier_says_so_after_a_reload_in_every_mode(harness, mode):
    harness.mode = mode
    harness.files["art-md"] = {
        "state": "saved", "own": True, "workspace_scope": "group", "group_id": GROUP, "document_id": "doc-9",
    }
    harness.open([card(artifact())])

    expect(harness.status("Saved to workspace").get_by_role("link")).to_have_attribute(
        "href", re.compile(rf"{GROUP}/documents\?document_id=doc-9$"))
    expect(harness.save_button()).to_have_count(0)
    assert not harness.promotions


def test_someone_who_never_saves_sees_no_button_and_can_still_save_from_the_menu(harness):
    harness.mode = "never"
    harness.open([card(artifact())])

    expect(harness.menu_button()).to_be_visible()
    expect(harness.save_button()).to_have_count(0)
    harness.menu_button().click()
    harness.page.get_by_role("button", name="Save to workspace", exact=True).click()
    expect(harness.status("Saved to workspace")).to_be_visible()


def test_an_automatic_save_shows_up_without_a_reload(harness):
    harness.mode = "always"
    harness.open([card(artifact())])
    expect(harness.save_button()).to_be_visible()

    harness.files["art-md"] = {"state": "saved", "own": True, "workspace_scope": "personal", "document_id": "doc-1"}
    expect(harness.status("Saved to workspace")).to_be_visible(timeout=8000)
    assert not harness.promotions, "The server saved it"


def test_a_group_request_waits_and_can_be_cancelled(harness):
    harness.destination = TO_GROUP
    harness.promote_answers = [(202, promotion_answer("pending_approval", True, workspace_scope="group", group_id=GROUP))]
    harness.open([card(artifact())])
    harness.save_button().click()

    expect(harness.status("Waiting for approval")).to_be_visible()
    assert harness.promotions == [{
        "conversation_id": CONVERSATION, "message_id": "art-md", "workspace_scope": "group", "group_id": GROUP,
    }]
    expect(harness.save_button()).to_have_accessible_name(f"Cancel request: {MARKDOWN_NAME}")
    harness.save_button().click()
    expect(harness.save_button()).to_have_accessible_name(f"Save to workspace: {MARKDOWN_NAME}")
    assert harness.cancellations == [{"conversation_id": CONVERSATION, "message_id": "art-md"}]


def test_a_file_the_group_did_not_approve_can_go_to_the_readers_own_workspace(harness):
    harness.destination = TO_GROUP
    harness.files["art-md"] = {"state": "rejected", "own": True, "workspace_scope": "group", "group_id": GROUP}
    harness.open([card(artifact())])

    expect(harness.status("Not approved")).to_be_visible()
    harness.save_button().click()
    expect(harness.status("Saved to workspace")).to_be_visible()
    assert harness.promotions[0]["workspace_scope"] == "personal"


def test_a_file_that_cannot_be_saved_says_why(harness):
    harness.files["art-md"] = {"state": "blocked", "reason_code": "workspace_uploads_closed"}
    harness.open([card(artifact())])

    expect(harness.status("The group is not accepting files at the moment.")).to_be_visible()
    expect(harness.save_button()).to_have_count(0)


def test_a_document_deleted_from_the_workspace_can_be_saved_again(harness):
    harness.files["art-md"] = {"state": "removed", "own": True, "workspace_scope": "personal"}
    harness.open([card(artifact())])

    expect(harness.status("No longer in the workspace")).to_be_visible()
    harness.save_button().click()
    expect(harness.status("Saved to workspace")).to_be_visible()


def test_another_workspace_is_chosen_from_the_menu(harness):
    harness.promote_answers = [(202, promotion_answer("pending_approval", True, workspace_scope="public"))]
    harness.open([card(artifact())])
    harness.menu_button().click()
    harness.page.get_by_role("button", name="Save to another workspace").click()

    dialog = harness.dialog
    expect(dialog).to_have_accessible_name("Choose workspace")
    expect(dialog.get_by_role("radio")).to_have_count(2)
    dialog.get_by_role("radio", name=re.compile("Public library")).check()
    dialog.get_by_role("button", name="Save to selected workspace").click()
    expect(harness.dialog).to_have_count(0)
    expect(harness.status("Waiting for approval")).to_be_visible()
    assert harness.promotions[0]["public_workspace_id"] == PUBLIC_WORKSPACE


def test_a_refusal_is_shown_on_the_card_and_can_be_tried_again(harness):
    harness.promote_answers = [(403, {"error": REFUSED})]
    harness.open([card(artifact())])
    harness.save_button().click()

    expect(harness.alert(REFUSED)).to_be_visible()
    harness.save_button().click()
    expect(harness.status("Saved to workspace")).to_be_visible()
    expect(harness.alert(REFUSED)).to_have_count(0)
    assert len(harness.promotions) == 2 and harness.promotions[0] == harness.promotions[1], (
        "The retry is the same request, which the server answers with the save that exists"
    )


def test_an_unconfirmed_save_is_never_shown_as_saved(harness):
    harness.promote_answers = [
        (409, promotion_answer("uncertain", False, message=UNCONFIRMED)),
        (200, promotion_answer()),
    ]
    harness.open([card(artifact())])
    harness.save_button().click()

    expect(harness.status("could not be confirmed")).to_be_visible()
    expect(harness.status("Saved to workspace")).to_have_count(0)
    expect(harness.save_button()).to_have_accessible_name(f"Check again: {MARKDOWN_NAME}")
    harness.save_button().click()
    expect(harness.status("Saved to workspace")).to_be_visible()


def test_a_save_in_progress_cannot_be_pressed_twice(harness):
    held = harness.held_promotions = []
    harness.open([card(artifact())])
    harness.save_button().click()

    expect(harness.status("Saving")).to_be_visible()
    expect(harness.save_button()).to_have_count(0)
    assert len(held) == 1
    held[0].fulfill(status=200, json=promotion_answer())
    expect(harness.status("Saved to workspace")).to_be_visible()


# Create PowerPoint ----------------------------------------------------------------------------


def test_creating_a_powerpoint_downloads_a_deck_built_from_the_stored_file(harness):
    harness.open([card(artifact())])

    with harness.page.expect_download() as download:
        harness.powerpoint_button().click()
    assert re.fullmatch(r"message_export_\d{8}_\d{6}\.pptx", download.value.suggested_filename), download.value.suggested_filename
    expect(harness.toast("Markdown artifact exported as PowerPoint.")).to_be_visible()

    # The file's id and the reply carrying it, and nothing of the reply's own text.
    assert harness.exports == [{"message_id": REPLY, "conversation_id": CONVERSATION, "artifact_message_id": "art-md"}]
    expect(harness.powerpoint_button()).to_be_enabled()


def test_a_powerpoint_in_progress_says_so_and_cannot_be_started_twice(harness):
    held = harness.held_exports = []
    harness.open([card(artifact())])
    harness.powerpoint_button().click()

    expect(harness.toast("Building your PowerPoint")).to_be_visible()
    button = harness.powerpoint_button()
    expect(button).to_be_disabled()
    expect(button).to_have_attribute("aria-busy", "true")
    expect(button).to_contain_text("Creating")
    harness.page.wait_for_timeout(200)
    assert len(held) == 1

    with harness.page.expect_download():
        held[0].fulfill(status=200, body=b"PK\x03\x04pptx", headers={"Content-Type": PPTX})
    expect(harness.toast("Markdown artifact exported as PowerPoint.")).to_be_visible()
    expect(harness.powerpoint_button()).to_be_enabled()


def test_a_failed_powerpoint_says_why_and_can_be_tried_again(harness):
    harness.export_answer = (404, {"error": "Generated Markdown artifact not found"})
    harness.open([card(artifact())])
    harness.powerpoint_button().click()

    expect(harness.alert("PowerPoint export failed: Generated Markdown artifact not found")).to_be_visible()
    expect(harness.powerpoint_button()).to_be_enabled()
    expect(harness.toast("exported as PowerPoint")).to_have_count(0)

    harness.export_answer = None
    with harness.page.expect_download():
        harness.powerpoint_button().click()
    expect(harness.toast("Markdown artifact exported as PowerPoint.")).to_be_visible()
    assert len(harness.exports) == 2


def test_no_powerpoint_is_offered_in_a_shared_conversation_or_without_the_reply(harness):
    harness.open([card(artifact())], kind="collaborative")
    expect(harness.save_button()).to_be_visible()
    expect(harness.powerpoint_button()).to_have_count(0)

    harness.reseed(kind="personal", cards=[card(artifact(), message_id="")])
    expect(harness.powerpoint_button()).to_have_count(0)
    expect(harness.save_button()).to_be_visible()


# Keyboard and a phone -------------------------------------------------------------------------


def test_the_control_and_its_menu_work_from_the_keyboard(harness):
    harness.open([card(artifact())])

    harness.menu_button().focus()
    harness.page.keyboard.press("Enter")
    expect(harness.page.get_by_role("button", name="Save to another workspace")).to_be_focused()
    harness.page.keyboard.press("Escape")
    expect(harness.menu_button()).to_be_focused()

    harness.save_button().focus()
    harness.page.keyboard.press("Enter")
    expect(harness.status("Saved to workspace")).to_be_visible()


def test_the_actions_fit_a_phone_and_work_there(page, harness):
    page.set_viewport_size({"width": 390, "height": 844})
    harness.open([card(artifact())])

    for button in (harness.powerpoint_button(), harness.save_button(), harness.menu_button()):
        expect(button).to_be_visible()
        box = button.bounding_box()
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= 390, box
        assert box["height"] >= 32, "A comfortable touch target"
    assert harness.no_horizontal_scroll()

    harness.save_button().click()
    expect(harness.status("Saved to workspace")).to_be_visible()
    assert harness.no_horizontal_scroll()

    with page.expect_download():
        harness.powerpoint_button().click()
    expect(harness.toast("Markdown artifact exported as PowerPoint.")).to_be_visible()
