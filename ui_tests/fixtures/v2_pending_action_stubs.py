# v2_pending_action_stubs.py
"""
The saved-action list request the V2 chat makes whenever a conversation is open.
Version: 1.0.257
Implemented in: 0.261.307
One call for every closed-API fixture, and one message for a request none answers: 1.0.257
The Admin Settings page's document readiness read answered here too: 1.0.336

The chat reads a conversation's saved Microsoft 365 actions (an email or a calendar change
waiting behind Send, Send now and Cancel) when the conversation opens, when the window comes back
into view, and after each reply ends. Closed-API fixtures that serve the built SPA answer it with
these helpers, as a user with nothing saved would see it, so a suite about something else is not
failed by a request it was never written to expect.

A suite about the cards themselves builds the list with `pending_actions_payload(actions)`.

Every background request the chat makes is listed in this file and nowhere else. A fixture
calls `answer_background_poll(route)` first in its route handler; a request it still cannot
answer is reported with `unanswered_requests_message(requests)`, which names the route and
says where it belongs. Nothing here answers a route it does not list.
"""

from urllib.parse import urlsplit

PENDING_ACTIONS_PATH = "/api/msgraph/pending-actions"


def pending_actions_payload(actions=None, continuation_token=None):
    """The answer of the pending-actions list route: one page of saved actions."""
    return {
        "success": True,
        "pending_actions": list(actions or []),
        "continuation_token": continuation_token,
    }


def is_pending_actions_list(method, path):
    """The conversation's list request. One action is read at `PATH/<id>`, which this skips."""
    return method == "GET" and path == PENDING_ACTIONS_PATH


# The other requests the V2 chat makes in the background while a conversation is open
# (0.261.491): action credentials waiting for re-entry, guided user-input requests, and
# orchestration questions. Each is answered as a user with nothing waiting would see it.
BACKGROUND_POLL_PAYLOADS = {
    "/api/action-credentials/pending": lambda: {"requests": [], "csrf_token": "fixture-csrf"},
    "/api/v2/user-input/pending": lambda: {"requests": [], "csrf_token": "fixture-csrf"},
    "/api/v2/orchestration/questions": lambda: {"questions": [], "csrf_token": "fixture-csrf"},
}


# Requests the V2 Admin Settings page makes on every load (1.0.53): the document readiness
# checklist shown beside the document sections. Answered as a deployment where nobody has begun
# setting documents up, so the checklist stays hidden. A suite about the checklist answers the
# path itself before calling `answer_background_poll`.
ADMIN_BACKGROUND_READ_PAYLOADS = {
    "/api/v2/admin/document-readiness": lambda: {
        "ready": False,
        "started": False,
        "requirements": [],
        "sections": [],
    },
}


# Where a generated file's card asks how far the file got into a workspace (1.0.372). An answer that
# names no file draws no Save to workspace control, so a suite about something else sees none.
WORKSPACE_SAVES_PATH = "/api/chat_artifacts/saves"


def workspace_saves_payload():
    return {"mode": "ask", "destination": None, "personal_available": False, "files": {}}


# The same question for a reply's charts and diagrams, and the ones from Documents that the open
# conversation shows (1.0.408). A conversation without any reads as one that shows none.
BLOCK_SAVES_PATH = "/api/saved-blocks/state"


def block_saves_payload():
    return {"mode": "ask", "destination": None, "personal_available": False, "blocks": []}


def is_attached_blocks_list(method, path):
    return method == "GET" and path.startswith("/api/conversations/") and path.endswith("/saved-blocks")


def is_group_save_requests(method, path):
    """The group documents page's read of files waiting for approval (1.0.372)."""
    return method == "GET" and path.startswith("/api/groups/") and path.endswith("/documents/save-requests")


def group_save_requests_payload():
    return {"can_decide": False, "groups": [], "truncated": False}


def background_poll_payload(method, path):
    """Return the empty answer for one of the chat's background polls, or None for other requests.

    A closed-API fixture calls this before its own routing so a suite about something else is
    not failed by a poll it was never written to expect::

        payload = background_poll_payload(request.method, path)
        if payload is not None:
            route.fulfill(json=payload)
            return
    """
    if method == "POST" and path == WORKSPACE_SAVES_PATH:
        return workspace_saves_payload()
    if method == "POST" and path == BLOCK_SAVES_PATH:
        return block_saves_payload()
    if is_attached_blocks_list(method, path):
        return {"items": []}
    if is_group_save_requests(method, path):
        return group_save_requests_payload()
    if method != "GET":
        return None
    if path == PENDING_ACTIONS_PATH:
        return pending_actions_payload()
    factory = BACKGROUND_POLL_PAYLOADS.get(path) or ADMIN_BACKGROUND_READ_PAYLOADS.get(path)
    return factory() if factory else None


def answer_background_poll(route):
    """Answer a Playwright route if it is one of the chat's background polls; say whether it was.

    A closed-API fixture calls this first in its route handler, before it records or routes
    anything of its own, so the polls are not among the requests a suite counts::

        if answer_background_poll(route):
            return

    A suite about one of these requests answers that path itself before this call. A fixture
    that forwards part of the API to the real routes forwards first and calls this for the rest.
    """
    request = route.request
    payload = background_poll_payload(request.method, urlsplit(request.url).path)
    if payload is None:
        return False
    route.fulfill(json=payload)
    return True


def unanswered_requests_message(requests):
    """The failure message for requests a closed-API fixture refused, each named once."""
    names = ", ".join(dict.fromkeys(str(request) for request in requests))
    return (
        f"The page made requests this fixture does not answer: {names}. "
        "If the V2 chat or Admin Settings page now makes one in the background on every load, add its "
        "path to BACKGROUND_POLL_PAYLOADS or ADMIN_BACKGROUND_READ_PAYLOADS in "
        "ui_tests/fixtures/v2_pending_action_stubs.py, which "
        "every closed-API suite shares. Otherwise answer it in this suite's own route handler."
    )
