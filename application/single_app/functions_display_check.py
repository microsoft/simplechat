# functions_display_check.py
"""What a content check decided about model-written text shown outside a reply (from 1.0.195).

The decision is kept on the item's own record as ``display_check``. This module holds its
vocabulary and what the page is told of it, and nothing else: it imports no application owner, so
the agent's question function, which the credential modules import, can read a saved decision
without reaching settings or storage. The check itself is ``check_display_text`` in
``functions_chat_content_checks``.
"""

REMOVED_REPLY_MESSAGE = "This AI reply was removed because it did not meet the application's content rules."
UNCHECKED_REPLY_MESSAGE = "This AI reply is unavailable because the required content checks could not finish."

# ``step_result`` (from 1.0.255): a completed step's result opened under a reply that has no answer.
DISPLAY_TEXT_KINDS = ("agent_question", "step_result")
DISPLAY_CHECK_SCHEMA_VERSION = 1
DISPLAY_CHECK_STATES = ("shown", "withheld")
DISPLAY_CHECK_REASONS = ("findings", "not_checked")


def public_display_check(stamp):
    """What the page is told of a saved decision: its state, its reason and the notice."""
    if not isinstance(stamp, dict) or stamp.get("state") not in DISPLAY_CHECK_STATES:
        return None
    if stamp["state"] == "shown":
        return {"state": "shown"}
    reason = stamp.get("reason") if stamp.get("reason") in DISPLAY_CHECK_REASONS else "not_checked"
    return {
        "state": "withheld", "reason": reason,
        "notice": REMOVED_REPLY_MESSAGE if reason == "findings" else UNCHECKED_REPLY_MESSAGE,
    }
