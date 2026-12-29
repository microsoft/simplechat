# functions_chat_turn_end.py
"""How a chat turn ends: its last stream frame names the saved message that ends it.

A turn whose work fails after the person's message was saved ends with a saved reply that
says so, as an orchestration run does, never with an error frame and nothing in the
conversation (from 1.0.220; in run 24 NASA-02 turn 3 ended with no reply after its form).

The frame has the shape of an orchestration run's done frame for a failed run: ``done``,
``status`` and ``outcome`` ``"failed"``, a typed ``code``, the saved ``message_id`` and
``message_saved: True``, and no ``error`` key, so the page reloads the conversation and
shows the saved reply instead of an error banner. When the failure reply itself cannot be
saved there is no message to name: that frame carries ``error``, ``message_saved: False``
and the code ``message_not_saved``, the one stated exception (the run has the same one).

Callers pass in how a reply is saved (``persist``) and, for a shared conversation, how it
is published, so this module imports no route module.
"""

from datetime import datetime, timezone
import logging

from functions_appinsights import log_event


TURN_END_METADATA = "turn_end"
TURN_FAILED = "failed"
MESSAGE_NOT_SAVED = "message_not_saved"


def turn_end_frame(saved, *, status, code=None, conversation_id=None):
    """The terminal frame of a turn that ended with ``saved``, a message already saved."""
    return {
        "done": True, "status": status, "outcome": status,
        **({"code": code} if code else {}),
        "conversation_id": conversation_id or saved["conversation_id"],
        "message_id": saved["id"], "message_saved": True,
        "full_content": saved.get("content") or "",
        "role": saved.get("role") or "assistant",
        "reload_messages": True,
    }


def failure_reply(
    *, message_id, conversation_id, user_id, content, code, agent_name=None, agent_display_name=None, metadata=None,
):
    """The reply of a turn that failed, not saved yet."""
    now = datetime.now(timezone.utc)
    return {
        "id": message_id, "conversation_id": conversation_id, "user_id": user_id,
        "role": "assistant", "content": content,
        "created_at": now.isoformat(),
        "timestamp": now.replace(tzinfo=None).isoformat(),
        "metadata": {**(metadata or {}), TURN_END_METADATA: {"state": TURN_FAILED, "code": code}},
        "agent_name": agent_name,
        "agent_display_name": agent_display_name or agent_name,
    }


def end_turn_with_failure_reply(
    *, message_id, conversation_id, user_id, content, code, persist,
    saved=None, publish=None, frame_conversation_id=None, agent_name=None, agent_display_name=None,
):
    """Save the reply of a turn that failed and return the terminal frame that names it.

    ``persist(message, user_id)`` saves an assistant message and returns the saved document.
    ``saved`` is the turn's reply when it was already saved before the failure: it is named,
    never replaced. ``publish(saved)`` copies the reply to the conversation the person sees
    when that differs; a failed publication leaves the saved reply named in its own
    conversation. ``code`` is the typed cause the reply's metadata and the frame carry.
    """
    if saved is not None:
        return turn_end_frame(saved, status=TURN_FAILED, code=code, conversation_id=frame_conversation_id)
    message = failure_reply(
        message_id=message_id, conversation_id=conversation_id, user_id=user_id, content=content, code=code,
        agent_name=agent_name, agent_display_name=agent_display_name,
    )
    try:
        saved = persist(message, user_id)
    except Exception as error:
        log_event(
            "[CHAT] A failed turn's reply could not be saved.",
            extra={"code": code, "error_type": type(error).__name__}, level=logging.ERROR,
        )
        return {
            "done": True, "status": TURN_FAILED, "outcome": TURN_FAILED, "code": MESSAGE_NOT_SAVED,
            "error": content, "message_id": None, "message_saved": False,
            "conversation_id": frame_conversation_id or conversation_id,
        }
    if publish is not None:
        try:
            saved = publish(saved)
        except Exception as error:
            log_event(
                "[CHAT] A failed turn's reply was saved but not published.",
                extra={"code": code, "error_type": type(error).__name__}, level=logging.WARNING,
            )
            frame_conversation_id = conversation_id
    return turn_end_frame(saved, status=TURN_FAILED, code=code, conversation_id=frame_conversation_id)
