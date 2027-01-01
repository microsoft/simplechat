# test_v2_new_chat_keeps_first_message.py
"""
Browser regressions for leaving a new chat while its first message is still being sent.
Version: 1.0.337
Implemented in: 1.0.337

Clicking New chat, or opening another chat, used to stop an agent's first message before it
reached the server, and lost any first message whose conversation could not be created. Files
added after Send vanished from the composer. These tests hold each round trip open, leave the
chat inside it, and check that the message is delivered once to its own chat, that everything
added after Send follows the person, and that a message that fails can be sent again.

The production page, stores, composer and SSE readers run in Chromium; only HTTP is synthetic.

Run: python -m pytest .\\ui_tests\\test_v2_new_chat_keeps_first_message.py -q
"""

from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

import test_v2_chat_attachment_isolation as attachments
import test_v2_new_chat_reset as base
from test_v2_first_agent_message import AGENTS

# pytest finds these fixtures by name in this module.
connect_options = base.connect_options
editor_assets = base.editor_assets
editor_browser = base.editor_browser

pytestmark = pytest.mark.ui

QUESTION = base.QUESTION
NEWER = "Newer text typed after sending."
KINDS = ["plain", "agent", "orchestrated"]
CONTEXT = "/api/action-recovery/context"
HEALTH = "/api/chat/action-health"
RECOVERY = {
    "type": "action_recovery_required", "id": "recovery-1", "conversation_id": base.CREATED,
    "agent_name": "Records agent", "all_actions_unavailable": True,
    "actions": [{"key": "records", "name": "Records lookup", "reason": "The service is unavailable.",
                 "scope": "personal", "can_report": False}],
}


class SendApi(attachments.AttachmentApi):
    """Adds the agent's action check, and a creation that can fail."""

    def __init__(self, assets):
        super().__init__(assets)
        self.fail_create = False
        self.hold_path = None
        self.checks = []
        self.fail_health = False
        self.recovery = None

    def create(self, route):
        if self.fail_create:
            route.fulfill(status=503, json={"error": "The chat could not be created."})
            return
        super().create(route)

    def answer_check(self, path, route):
        if path == CONTEXT:
            route.fulfill(json={"csrf_token": "synthetic-csrf"})
        elif self.fail_health:
            route.fulfill(status=503, json={"error": "Unavailable."})
        else:
            route.fulfill(json=self.recovery or {"state": "ready"})

    def release_checks(self):
        self.hold_path = None
        held, self.checks = self.checks, []
        for path, route in held:
            self.answer_check(path, route)

    def release(self):
        super().release()
        self.release_checks()

    def handle(self, route):
        path = urlsplit(route.request.url).path
        if path in (CONTEXT, HEALTH):
            if path == self.hold_path:
                self.checks.append((path, route))
            else:
                self.answer_check(path, route)
            return
        if path == f"/api/action-recovery/{RECOVERY['id']}":
            route.fulfill(json={"recovery": RECOVERY, "pending_body": {
                "message": QUESTION, "conversation_id": base.CREATED, "agent_info": AGENTS[0],
            }})
            return
        super().handle(route)


@pytest.fixture
def send_ui(editor_browser, editor_assets):
    context = editor_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    api = SendApi(editor_assets)
    page.route("**/*", api.handle)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    # A failed request is the point of several cases; the browser logs each one itself.
    page.on("console", lambda message: api.errors.append(message.text)
            if message.type == "error" and "Failed to load resource" not in message.text else None)
    try:
        yield page, api
    finally:
        api.release()
        context.close()
        assert not api.errors, api.errors


def open_new_chat(page, api, kind):
    base.mount(page, api, conversation=None, orchestration=kind == "orchestrated")
    attachments.enable_uploads(page)
    if kind == "agent":
        page.evaluate("""agents => {
            const store = window.OrchHarness.stores.bootstrap.useBootstrapStore;
            store.setState(state => ({data: {...state.data, catalogs: {...state.data.catalogs, agents}}}));
        }""", AGENTS)
        page.get_by_role("button", name="Agent", exact=True).click()
        page.get_by_role("option", name="Records agent", exact=True).click()
    attachments.capture_sends(page)


def send_first(page, text=QUESTION):
    base.draft(page).fill(text)
    base.send_button(page).click()


def sends(page):
    return page.evaluate("() => window.attachmentSends.map(body => ({text: body.message, chat: body.conversation_id}))")


def wait_for_sends(page, count):
    page.wait_for_function("count => window.attachmentSends.length >= count", arg=count)
    attachments.settle_browser(page)
    assert len(sends(page)) == count
    return sends(page)


def wait_for_chat(page, condition, *args):
    """Wait until the chat store meets `condition`, a JS expression over its state `S`."""
    page.wait_for_function(
        f"(args) => {{ const S = window.OrchHarness.stores.chat.useChatStore.getState(); return {condition}; }}",
        arg=list(args),
    )


def path_for(kind):
    return base.PLAN if kind == "orchestrated" else base.CHAT


def rail(page):
    return page.get_by_role("navigation", name="Primary")


def unsent(page):
    return page.get_by_role("region", name="Message not sent")


def attached(page):
    return page.get_by_role("list", name="Attached files", exact=True)


def leave(page, how):
    if how == "new-chat":
        base.click_new_chat(page)
        expect(page.get_by_text(base.EMPTY_STATE)).to_be_visible()
    else:
        base.open_from_rail(page, attachments.OTHER_TITLE)


def open_first_chat(page):
    page.evaluate("""chat => window.OrchHarness.stores.chat.useChatStore.getState()
        .selectConversation(chat, {kind: 'personal'})""", base.CREATED)


def hold_send(page, api, kind, stage="create"):
    """Send a first message and stop it inside one round trip."""
    open_new_chat(page, api, kind)
    if stage == "create":
        api.hold_create = True
    else:
        api.hold_path = {"context": CONTEXT, "health": HEALTH}[stage]
    send_first(page)
    base.wait_until(page, lambda: api.pending if stage == "create" else api.checks, f"{stage} was never held.")
    expect(base.draft(page)).to_have_value("")


@pytest.mark.parametrize("how", ["new-chat", "other-chat"])
@pytest.mark.parametrize("kind,stage", [
    ("plain", "create"), ("agent", "create"), ("agent", "context"), ("agent", "health"), ("orchestrated", "create"),
])
def test_first_message_is_delivered_once_and_newer_text_is_kept(send_ui, kind, stage, how):
    page, api = send_ui
    hold_send(page, api, kind, stage)
    base.draft(page).fill(NEWER)
    leave(page, how)
    expect(base.draft(page)).to_have_value(NEWER)
    api.release()

    assert wait_for_sends(page, 1) == [{"text": QUESTION, "chat": base.CREATED}]
    assert len(api.created()) == 1
    # Creating the first chat neither takes the screen nor touches the newer text.
    expect(base.draft(page)).to_have_value(NEWER)
    wait_for_chat(page, "S.activeConversationId === args[0] && !S.streaming",
                  None if how == "new-chat" else attachments.OTHER_CHAT)
    assert QUESTION not in base.chat_state(page)["messages"]
    expect(unsent(page)).to_have_count(0)
    assert not any(path.startswith("/api/chat/stream/cancel") for _, path in api.requests)

    saved = {"id": "saved-question", "conversation_id": base.CREATED, "role": "user", "content": QUESTION}
    api.messages[base.CREATED] = [saved]
    api.conversations[0]["title"] = base.BACKGROUND_TITLE
    persisted = {"type": "user_message_persisted", "conversation_id": base.CREATED,
                 "message_id": saved["id"], "user_message_id": saved["id"]}
    base.emit(page, path_for(kind), base.CREATED, persisted)
    expect(rail(page).get_by_role("button", name=base.BACKGROUND_TITLE, exact=True)).to_be_visible()

    # The answer is in its own chat, and the newer text has been sent nowhere.
    api.messages[base.CREATED].append({"id": "saved-answer", "conversation_id": base.CREATED,
                                       "role": "assistant", "content": base.ANSWER})
    if kind != "orchestrated":
        base.emit(page, base.CHAT, base.CREATED, {
            "done": True, "conversation_id": base.CREATED, "user_message_id": saved["id"],
            "message_id": "saved-answer", "full_content": base.ANSWER,
        })
        attachments.settle_browser(page)
        assert base.ANSWER not in base.chat_state(page)["messages"]
    base.open_from_rail(page, base.BACKGROUND_TITLE)
    expect(page.get_by_text(QUESTION, exact=True)).to_have_count(1)
    expect(page.get_by_text(base.ANSWER, exact=True)).to_be_visible()
    assert len(sends(page)) == 1


@pytest.mark.parametrize("kind", KINDS)
def test_kept_text_is_sent_once_to_its_own_new_chat(send_ui, kind):
    page, api = send_ui
    hold_send(page, api, kind)
    base.draft(page).fill(NEWER)
    base.click_new_chat(page)
    api.release()
    wait_for_sends(page, 1)
    api.hold_create = False
    api.next_created = ("second-chat", "Second chat")
    base.send_button(page).click()

    assert wait_for_sends(page, 2) == [
        {"text": QUESTION, "chat": base.CREATED}, {"text": NEWER, "chat": "second-chat"},
    ]
    expect(base.draft(page)).to_have_value("")
    wait_for_chat(page, "S.activeConversationId === 'second-chat' && S.streaming")
    # The first message ending in the background leaves the second one's reply running.
    if kind != "orchestrated":
        base.emit(page, base.CHAT, base.CREATED, {
            "done": True, "conversation_id": base.CREATED, "user_message_id": "q", "message_id": "a",
            "full_content": base.ANSWER,
        })
        attachments.settle_browser(page)
        assert base.chat_state(page)["streaming"] is True


@pytest.mark.parametrize("clicks", [1, 2])
@pytest.mark.parametrize("kind", KINDS)
def test_files_and_prompt_added_after_send_move_with_the_text(send_ui, kind, clicks):
    page, api = send_ui
    hold_send(page, api, kind)
    page.evaluate("""() => {
        const store = window.OrchHarness.stores.bootstrap.useBootstrapStore;
        store.setState(state => ({data: {...state.data, catalogs: {...state.data.catalogs, prompts: [
            {id: 'weekly', name: 'Weekly prompt', content: 'Summarise the week.', scope_type: 'personal'},
        ]}}}));
    }""")
    base.draft(page).press_sequentially("/Weekly")
    page.get_by_role("option", name="Weekly prompt").first.click()
    base.draft(page).fill(NEWER)
    attachments.attach_file(page, "newer.txt")
    expect(attached(page)).to_contain_text("Ready")
    for _ in range(clicks):
        base.click_new_chat(page)
    expect(attached(page)).to_contain_text("newer.txt")
    api.release()
    wait_for_sends(page, 1)
    expect(attached(page)).to_contain_text("newer.txt")
    expect(page.get_by_role("button", name="Remove Weekly prompt")).to_be_visible()
    expect(base.draft(page)).to_have_value(NEWER)

    # The chat just created did not take the file.
    open_first_chat(page)
    attachments.settle_browser(page)
    expect(attached(page)).to_have_count(0)


def test_file_uploaded_into_the_first_chat_stays_there_and_says_so(send_ui):
    page, api = send_ui
    hold_send(page, api, "agent", "health")
    base.draft(page).fill(NEWER)
    attachments.attach_file(page, "first-chat.txt")
    expect(attached(page)).to_contain_text("Ready")
    base.wait_until(page, lambda: bool(api.uploads), "The file was never uploaded.")
    assert api.uploads[0]["conversation"] == base.CREATED
    base.click_new_chat(page)
    expect(page.get_by_text("already uploaded to the chat you left", exact=False)).to_be_visible()
    expect(attached(page)).to_have_count(0)
    expect(base.draft(page)).to_have_value(NEWER)
    api.release()
    wait_for_sends(page, 1)
    open_first_chat(page)
    expect(attached(page)).to_contain_text("first-chat.txt")


@pytest.mark.parametrize("leaves", [True, False])
@pytest.mark.parametrize("kind", KINDS)
def test_failed_creation_keeps_both_messages(send_ui, kind, leaves):
    page, api = send_ui
    api.fail_create = True
    hold_send(page, api, kind)
    base.draft(page).fill(NEWER)
    if leaves:
        base.click_new_chat(page)
    api.release()
    expect(unsent(page)).to_contain_text(QUESTION)
    expect(unsent(page)).to_contain_text("The chat could not be created.")
    expect(base.draft(page)).to_have_value(NEWER)
    assert sends(page) == []

    api.fail_create = False
    api.hold_create = False
    unsent(page).get_by_role("button", name="Send again").dblclick()
    assert wait_for_sends(page, 1) == [{"text": QUESTION, "chat": base.CREATED}]
    base.emit(page, path_for(kind), base.CREATED, {
        "type": "user_message_persisted", "conversation_id": base.CREATED, "message_id": "q", "user_message_id": "q",
    })
    if kind != "orchestrated":
        base.emit(page, base.CHAT, base.CREATED, {
            "done": True, "conversation_id": base.CREATED, "user_message_id": "q", "message_id": "a",
            "full_content": base.ANSWER,
        })
    else:
        base.end_stream(page, base.PLAN, base.CREATED)
    expect(unsent(page)).to_have_count(0)
    expect(base.draft(page)).to_have_value(NEWER)
    wait_for_chat(page, "S.activeConversationId === null")


@pytest.mark.parametrize("kind", KINDS)
def test_failed_creation_returns_the_message_to_an_untouched_composer(send_ui, kind):
    page, api = send_ui
    api.fail_create = True
    open_new_chat(page, api, kind)
    send_first(page)
    expect(base.draft(page)).to_have_value(QUESTION)
    expect(page.get_by_text("The chat could not be created.")).to_be_visible()
    expect(unsent(page)).to_have_count(0)


def test_unsent_message_can_be_dismissed(send_ui):
    page, api = send_ui
    api.fail_create = True
    hold_send(page, api, "plain")
    base.click_new_chat(page)
    api.release()
    # The new chat is a different composer, so the message is not dropped into it.
    expect(base.draft(page)).to_have_value("")
    unsent(page).get_by_role("button", name="Dismiss").click()
    expect(unsent(page)).to_have_count(0)


def test_failed_agent_check_after_leaving_keeps_the_message(send_ui):
    page, api = send_ui
    hold_send(page, api, "agent", "health")
    base.draft(page).fill(NEWER)
    base.click_new_chat(page)
    api.fail_health = True
    api.release()
    expect(unsent(page)).to_contain_text(QUESTION)
    assert sends(page) == []
    api.fail_health = False
    unsent(page).get_by_role("button", name="Send again").click()
    assert wait_for_sends(page, 1) == [{"text": QUESTION, "chat": base.CREATED}]
    assert len(api.created()) == 1


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("kind", ["plain", "orchestrated"])
def test_lost_connection_checks_the_chat_before_calling_a_message_unsent(send_ui, kind, saved):
    page, api = send_ui
    hold_send(page, api, kind)
    base.click_new_chat(page)
    api.release()
    wait_for_sends(page, 1)
    if saved:
        api.messages[base.CREATED] = [{"id": "q", "conversation_id": base.CREATED, "role": "user", "content": QUESTION}]
    page.evaluate("key => window.__streams[key].error(new TypeError('Connection lost'))",
                  f"{path_for(kind)}|{base.CREATED}")
    if saved:
        base.wait_until(page, lambda: ("GET", "/api/get_messages") in api.requests, "The chat was not checked.")
        attachments.settle_browser(page)
        expect(unsent(page)).to_have_count(0)
        return
    expect(unsent(page)).to_contain_text(QUESTION)
    # It turns out to have arrived after all, so sending again must not ask twice.
    api.messages[base.CREATED] = [{"id": "q", "conversation_id": base.CREATED, "role": "user", "content": QUESTION}]
    unsent(page).get_by_role("button", name="Send again").click()
    expect(page.get_by_text("had already reached its chat", exact=False)).to_be_visible()
    expect(unsent(page)).to_have_count(0)
    assert len(sends(page)) == 1


@pytest.mark.parametrize("shown_first", [False, True])
def test_unavailable_action_waits_in_the_messages_own_chat(send_ui, shown_first):
    page, api = send_ui
    api.recovery = RECOVERY
    if shown_first:
        open_new_chat(page, api, "agent")
        send_first(page)
        expect(page.get_by_text("Records lookup")).to_be_visible()
        # The question covers the page, so the chat is left the way a keyboard shortcut or link would.
        page.evaluate("() => window.OrchHarness.stores.chat.useChatStore.getState().startNewConversation()")
    else:
        hold_send(page, api, "agent", "health")
        base.click_new_chat(page)
        api.release()
    expect(page.get_by_text("waiting in its own chat", exact=False)).to_be_visible()
    expect(page.get_by_text("Records lookup")).to_have_count(0)
    expect(unsent(page)).to_have_count(0)
    assert sends(page) == []
    open_first_chat(page)
    expect(page.get_by_text("Records lookup")).to_be_visible()


def test_deleting_the_chat_stops_its_message(send_ui):
    page, api = send_ui
    hold_send(page, api, "agent", "health")

    def delete(route):
        route.fulfill(json={"success": True})

    page.route("**/api/conversations/fresh-chat", delete)
    page.evaluate("chat => window.OrchHarness.stores.chat.useChatStore.getState().removeConversation(chat)", base.CREATED)
    api.release()
    attachments.settle_browser(page)
    assert sends(page) == []
    expect(unsent(page)).to_have_count(0)


@pytest.mark.parametrize("kind", KINDS)
def test_new_chat_with_nothing_sending_is_unchanged(send_ui, kind):
    page, api = send_ui
    open_new_chat(page, api, kind)
    base.draft(page).fill(NEWER)
    attachments.attach_file(page, "idle.txt")
    expect(attached(page)).to_contain_text("Ready")
    base.click_new_chat(page)
    expect(base.draft(page)).to_have_value(NEWER)
    expect(attached(page)).to_have_count(0)
    attachments.settle_browser(page)
    assert sends(page) == []
    assert api.created() == []
