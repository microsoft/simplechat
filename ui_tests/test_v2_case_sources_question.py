# test_v2_case_sources_question.py
"""
Browser test for the question before a legal workspace is combined with other sources.
Version: 1.0.494
Implemented in: 1.0.484

This test ensures that pressing Send asks whether the case team can read a conversation that also uses
the member's own documents or another case, before anything is sent; that the answer is stored first and
the message then goes to the same conversation; that going back keeps what was typed; that the same
combination is asked once; and that nothing is sent when an agreement can't be saved or the member has
left the chat. It uses the built local bundle with intercepted APIs.
"""

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.group_settings import GroupSettingsFixture
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401

pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

SCREENSHOTS = Path(__file__).resolve().parent / "artifacts" / "case_sources"
CASE, SECOND, MINE = "Case 24-0117 \u00b7 Harbor Supply", "Case 24-0131 \u00b7 Northwind", "My workspace"
MESSAGE = "Compare the March invoices with my interview notes."
ONE, BOTH = "Can the case team read this conversation?", "Can both case teams read this conversation?"
LIBRARY = "Reference library"
SCOPES = {MINE: ("personal", None, "personal"), CASE: ("group", "group-a", "group:group-a"), SECOND: ("group", "case-2", "group:case-2"),
          LIBRARY: ("public", "library", "public:library")}
SAVE_FAILED = "Your answer couldn't be saved. Try again."


class CaseSourcesFixture(GroupSettingsFixture):
    """Two legal workspaces whose teams can read, and the server's stored answers."""

    def __init__(self, page, team_reads=True, plans=False):
        self.team_reads, self.plans = team_reads, plans
        self.searched = False
        self.answers, self.log, self.saved, self.planned = {}, [], [], []
        self.fail_saves = self.fail_reads = False
        self.hold_save, self.held = False, None
        super().__init__(page)

    def _bootstrap(self):
        payload = super()._bootstrap()
        groups = payload["scope"]["groups"]
        case = next(group for group in groups if group["id"] == "group-a")
        case.update({"name": CASE, "keeps_case_record": True, **({"case_team_reads": True} if self.team_reads else {})})
        groups.append({**case, "id": "case-2", "name": SECOND})
        if self.plans:
            payload["features"]["enable_chat_orchestration"] = True
            payload["orchestration"] = {"enabled": True, "capabilities": [], "default_approval_mode": "manual", "show_manual_controls": True}
        return payload

    def state(self, conversation_id):
        """What the server answers: the stored answers, and what it knows about searches of everything."""
        answers = self.answers.get(conversation_id, [])
        return {"answers": answers, "search_all": {"used": self.searched, "agreed_case_ids": sorted({
            case_id for answer in answers if answer["agreed"] and answer["search_all"] for case_id in answer["case_ids"]
        })}}

    def use(self, conversation_id, *names, locked=False):
        """What the server lists for a conversation once its answers drew on these workspaces."""
        record = next(item for item in self.conversations if item["id"] == conversation_id)
        record.update({"scope_locked": locked, "locked_contexts": [
            {"scope": SCOPES[name][0], "id": SCOPES[name][1] or record["user_id"]} for name in names
        ]})

    def _save(self, route, conversation_id):
        body = route.request.post_data_json
        self.saved.append(body)
        if self.fail_saves:
            route.fulfill(status=503, json={"error": SAVE_FAILED})
            return
        cases = [{"kind": "group", "id": case_id} for case_id in body["case_ids"]]
        self.answers.setdefault(conversation_id, []).append({**body, "sources": [*cases, *body["sources"]]})
        route.fulfill(json=self.state(conversation_id))

    def _route(self, route):
        url, method = urlsplit(route.request.url), route.request.method
        found = re.fullmatch(r"/api/conversations/([^/]+)/case-sources", url.path)
        if found and method == "GET":
            self.log.append("read")
            if self.fail_reads:
                route.fulfill(status=503, json={"error": "Your earlier answers couldn't be loaded. Try again."})
            else:
                route.fulfill(json=self.state(found[1]))
        elif found:
            self.log.append(f"answer {found[1]}")
            if self.hold_save:
                self.held = lambda: self._save(route, found[1])
            else:
                self._save(route, found[1])
        elif url.path == "/api/v2/document-sources":
            scopes = [
                {"kind": kind, "id": scope_id, "name": name, "key": key, "document_count": 3, "match_reason": None}
                for name, (kind, scope_id, key) in SCOPES.items()
            ]
            chosen = parse_qs(url.query).get("workspace")
            route.fulfill(json={
                "workspaces": scopes, "eligible_workspace_count": 4, "matching_workspace_count": 4, "workspace_next": None,
                "documents": [], "tags": [], "source_total": 4, "source_next": None, "complete": True,
                "browsed_workspace": next((scope for scope in scopes if chosen == [scope["key"]]), None),
            })
        elif url.path == "/api/v2/orchestration/plan" and method == "POST":
            self.planned.append(route.request.post_data_json)
            route.fulfill(status=503, json={"error": "Planning is not part of this test."})
        else:
            if url.path == "/api/create_conversation":
                self.log.append("create")
            if url.path == "/api/chat/stream" and method == "POST":
                body = route.request.post_data_json
                self.log.append(f"send {body['conversation_id']}")
            super()._route(route)

    def sent(self):
        return [entry.body for entry in self.requests if entry.path == "/api/chat/stream" and entry.method == "POST"]


def write(page, *names, text=MESSAGE):
    page.get_by_role("textbox", name=re.compile("message", re.I)).first.fill(text)
    for name in names:
        documents = page.get_by_role("button", name=re.compile("^Documents")).first
        if not documents.is_visible():
            page.get_by_role("button", name="Tools").first.click()
        documents.click()
        picker = page.get_by_role("region", name="Document sources")
        picker.get_by_role("button", name=re.compile(re.escape(name))).first.click()
        picker.get_by_role("button", name=re.compile("Select whole workspace")).first.click()
        picker.get_by_role("button", name="Done").click()
        expect(picker).to_have_count(0)


def search_everything(page, on=True):
    page.get_by_role("button", name=re.compile("^Documents")).first.click()
    picker = page.get_by_role("region", name="Document sources")
    picker.get_by_role("button", name="Search all documents" if on else "Choose sources").first.click()
    picker.get_by_role("button", name="Done").click()


def press_send(page):
    page.get_by_role("button", name=re.compile("^Send")).first.click()


def line(page):
    return page.get_by_role("note", name="Case record")


def picture(page, name):
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.wait_for_timeout(300)
    page.screenshot(path=str(SCREENSHOTS / f"{name}.png"))


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_agreeing_is_stored_before_the_message_is_sent(page, theme, width, height):
    ui = CaseSourcesFixture(page)
    ui.open("/chat", theme=theme, width=width, height=height)
    write(page, CASE, MINE)
    expect(line(page)).to_contain_text("This conversation is kept as part of")
    press_send(page)
    dialog = page.get_by_role("dialog", name=ONE)
    expect(dialog).to_contain_text(f"You\u2019re using {CASE} together with your own documents.")
    expect(dialog).to_contain_text("including anything it takes from your documents.")
    assert not ui.log
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    picture(page, f"ask-{theme}-{width}")

    dialog.get_by_role("button", name="Agree and send").click()
    expect(page.get_by_text("Workspace review response.")).to_be_visible()
    expect(dialog).to_have_count(0)
    chat = ui.conversations[-1]["id"]
    assert [entry for entry in ui.log if entry != "read"] == ["create", f"answer {chat}", f"send {chat}"]
    assert ui.saved == [{"agreed": True, "case_ids": ["group-a"], "sources": [{"kind": "personal"}], "search_all": False}]
    (sent,) = ui.sent()
    assert sent["message"] == MESSAGE and len(sent["document_source_selection"]["sources"]) == 2
    expect(page.get_by_role("textbox", name=re.compile("message", re.I)).first).to_have_value("")

    # The same combination isn't asked again.
    ui.use(chat, CASE, MINE)
    write(page, MINE, text="And what about April?")
    press_send(page)
    page.wait_for_timeout(1500)
    assert len(ui.sent()) == 2 and len(ui.saved) == 1
    ui.assert_clean()


def test_sending_without_agreeing_is_stored_and_not_asked_again(page):
    ui = CaseSourcesFixture(page)
    ui.use("existing-workspace-chat", CASE)
    ui.open("/chat")
    page.get_by_text("Existing conversation").first.click()
    expect(line(page)).to_contain_text("that its Owner and Admins can read")
    write(page, MINE)
    press_send(page)
    page.get_by_role("dialog", name=ONE).get_by_role("button", name="Send without agreeing").click()
    expect(page.get_by_text("Workspace review response.")).to_be_visible()
    assert [body["agreed"] for body in ui.saved] == [False] and "create" not in ui.log
    write(page, MINE, text="And what about April?")
    expect(line(page)).to_contain_text("need approval to read the conversation from that point on")
    picture(page, "refused-line")
    press_send(page)
    page.wait_for_timeout(1500)
    assert len(ui.sent()) == 2 and len(ui.saved) == 1
    ui.assert_clean()


NEEDS_APPROVAL = "its Owner and Admins need approval to read the conversation from that point on."
BEFORE_SEARCHING = f"Once you search all documents, {NEEDS_APPROVAL}"
AFTER_SEARCHING = f"You searched all documents, so {NEEDS_APPROVAL}"


def test_a_search_of_everything_locked_to_the_case_is_readable_and_the_line_says_so(page):
    ui = CaseSourcesFixture(page)
    ui.use("existing-workspace-chat", CASE, locked=True)
    ui.open("/chat")
    page.get_by_text("Existing conversation").first.click()
    write(page)
    search_everything(page)
    expect(line(page)).to_contain_text("that its Owner and Admins can read")
    press_send(page)
    expect(page.get_by_text("Workspace review response.")).to_be_visible()
    (sent,) = ui.sent()
    assert sent["document_source_selection"]["mode"] == "all" and not ui.saved
    expect(line(page)).to_contain_text("that its Owner and Admins can read")
    ui.assert_clean()


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_the_line_never_says_a_search_can_be_read_when_nothing_would_prove_it(page, theme, width, height):
    """Beside a public workspace, a regular message saves its search as everything, which doesn't say what that was."""
    ui = CaseSourcesFixture(page)
    ui.use("existing-workspace-chat", CASE, LIBRARY, locked=True)
    ui.open("/chat", theme=theme)
    page.get_by_text("Existing conversation").first.click()
    expect(line(page)).to_contain_text("that its Owner and Admins can read")
    search_everything(page)
    page.set_viewport_size({"width": width, "height": height})
    expect(line(page)).to_contain_text(BEFORE_SEARCHING)
    assert "can read" not in line(page).inner_text()
    # The header changes to its phone layout a moment after the window does.
    page.wait_for_function("document.documentElement.scrollWidth <= window.innerWidth", timeout=5000)
    picture(page, f"searched-line-{theme}-{width}")


@pytest.mark.parametrize("names, question", [((CASE,), None), ((CASE, LIBRARY), None), ((CASE, MINE), ONE), ((SECOND, CASE), BOTH)])
def test_a_planned_search_in_a_locked_chat_names_its_workspaces(page, names, question):
    ui = CaseSourcesFixture(page, plans=True)
    ui.use("existing-workspace-chat", *names, locked=True)
    ui.open("/chat")
    page.get_by_text("Existing conversation").first.click()
    expect(line(page)).to_contain_text("can read")
    page.get_by_role("button", name=re.compile("Manual controls")).first.click()
    search_everything(page)
    expect(line(page)).to_contain_text("can read")
    assert "need approval" not in line(page).inner_text()
    write(page)
    press_send(page)
    if question:
        dialog = page.get_by_role("dialog", name=question)
        expect(dialog).to_be_visible()
        assert not ui.planned
        dialog.get_by_role("button", name="Agree and send").click()
    page.wait_for_function("() => true")
    expect.poll(lambda: len(ui.planned)).to_be(1) if hasattr(expect, "poll") else page.wait_for_timeout(1500)
    (sent,) = ui.planned
    assert sent["sources_from_lock"] is True
    assert sent["document_source_selection"] == {"version": 1, "mode": "selected", "sources": [
        {"kind": "workspace", "scope": {"kind": SCOPES[name][0], **({"id": SCOPES[name][1]} if SCOPES[name][1] else {})}}
        for name in names
    ]}
    # The answer is about what was named, and not about everything.
    assert [saved["search_all"] for saved in ui.saved] == ([False] if question else [])


def test_a_planned_search_in_a_chat_that_is_not_locked_is_unchanged(page):
    ui = CaseSourcesFixture(page, plans=True)
    ui.use("existing-workspace-chat", CASE, locked=False)
    ui.open("/chat")
    page.get_by_text("Existing conversation").first.click()
    page.get_by_role("button", name=re.compile("Manual controls")).first.click()
    search_everything(page)
    write(page)
    press_send(page)
    page.get_by_role("dialog").get_by_role("button", name="Agree and send").click()
    page.wait_for_timeout(1500)
    (sent,) = ui.planned
    assert sent["document_source_selection"] == {"version": 1, "mode": "all", "sources": []} and "sources_from_lock" not in sent
    assert [saved["search_all"] for saved in ui.saved] == [True]


def test_the_line_remembers_an_earlier_search_of_everything(page):
    ui = CaseSourcesFixture(page)
    ui.use("existing-workspace-chat", CASE, locked=True)
    ui.open("/chat")
    page.get_by_text("Existing conversation").first.click()
    expect(line(page)).to_contain_text("that its Owner and Admins can read")
    # The server finds the question once the answer is there, and the page asks after each turn.
    ui.searched = True
    write(page, CASE)
    press_send(page)
    expect(page.get_by_text("Workspace review response.")).to_be_visible()
    expect(line(page)).to_contain_text(AFTER_SEARCHING)
    ui.assert_clean()


@pytest.mark.parametrize("leave", ["Go back", "Close", "Escape"])
def test_going_back_sends_nothing_and_keeps_the_message(page, leave):
    ui = CaseSourcesFixture(page)
    ui.open("/chat")
    write(page, CASE, SECOND)
    press_send(page)
    dialog = page.get_by_role("dialog", name=BOTH)
    expect(dialog).to_contain_text(f"You\u2019re using {CASE} and {SECOND} together.")
    if leave == "Escape":
        page.keyboard.press("Escape")
    else:
        dialog.get_by_role("button", name=leave).click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("textbox", name=re.compile("message", re.I)).first).to_contain_text(MESSAGE)
    expect(page.get_by_role("button", name=re.compile(f"^Remove .*{re.escape(SECOND)}")).first).to_be_visible()
    assert not ui.log and not ui.saved
    # Pressing Send again asks again.
    press_send(page)
    expect(dialog).to_be_visible()
    ui.assert_clean()


def test_an_agreement_that_cannot_be_saved_holds_the_message(page):
    ui = CaseSourcesFixture(page)
    ui.fail_saves = True
    ui.open("/chat")
    write(page, CASE, MINE)
    press_send(page)
    dialog = page.get_by_role("dialog", name=ONE)
    dialog.get_by_role("button", name="Agree and send").click()
    expect(dialog.get_by_role("alert")).to_have_text(SAVE_FAILED)
    assert not ui.sent()
    picture(page, "not-saved")
    # Nothing opens without a stored answer, so the message can still go without agreeing.
    dialog.get_by_role("button", name="Send without agreeing").click()
    expect(page.get_by_text("Workspace review response.")).to_be_visible()
    assert ui.log.count("create") == 1 and len(ui.sent()) == 1


def test_leaving_the_chat_while_the_answer_is_saved_sends_nothing(page):
    ui = CaseSourcesFixture(page)
    ui.hold_save = True
    ui.open("/chat")
    write(page, CASE, MINE)
    press_send(page)
    page.get_by_role("dialog", name=ONE).get_by_role("button", name="Agree and send").click()
    page.wait_for_timeout(500)
    assert ui.held
    page.get_by_text("Existing conversation").first.dispatch_event("click")
    expect(page.get_by_text("An earlier conversation.").first).to_be_visible()
    expect(page.get_by_role("dialog", name=ONE)).to_have_count(0)
    ui.held()
    page.wait_for_timeout(1000)
    assert not ui.sent()


@pytest.mark.parametrize("team_reads, names", [(True, [CASE]), (True, [MINE]), (False, [CASE, MINE])])
def test_nothing_is_asked_when_there_is_nothing_to_agree_to(page, team_reads, names):
    ui = CaseSourcesFixture(page, team_reads=team_reads)
    ui.open("/chat")
    write(page, *names)
    press_send(page)
    expect(page.get_by_text("Workspace review response.")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert len(ui.sent()) == 1 and not ui.saved


@pytest.mark.parametrize("reads", ["answered", "failing"])
def test_earlier_answers_are_read_from_the_server(page, reads):
    ui = CaseSourcesFixture(page)
    chat = "existing-workspace-chat"
    ui.use(chat, CASE, MINE)
    ui.answers[chat] = [{"agreed": True, "case_ids": ["group-a"], "search_all": False,
                         "sources": [{"kind": "group", "id": "group-a"}, {"kind": "personal"}]}]
    ui.fail_reads = reads == "failing"
    ui.open("/chat")
    page.get_by_text("Existing conversation").first.click()
    expect(line(page)).to_contain_text("that its Owner and Admins can read")
    write(page, MINE)
    press_send(page)
    if reads == "failing":
        # Asked again rather than sent without knowing.
        page.get_by_role("dialog", name=ONE).get_by_role("button", name="Agree and send").click()
    expect(page.get_by_text("Workspace review response.")).to_be_visible()
    assert len(ui.sent()) == 1 and len(ui.saved) == (1 if reads == "failing" else 0)
