# functions_case_record_policy.py
"""Which groups keep a case record, where a record starts, and what a stored message holds.

A legal workspace keeps its own copy of the conversations that use it: the case record. A standard
group never has one, so there is nothing of a standard group to read or search through it.

A record starts at the turn that first used the case, and never before the group became legal. What
a member said earlier in the same conversation is not case material.

This module is pure: it reads only the values it is given.
"""

from datetime import datetime, timezone

from functions_legal_workspace_policy import LEGAL_WORKSPACES_ENABLED_SETTING, is_legal_workspace, legal_since

CASE_RECORDS_ENABLED_SETTING = "enable_legal_case_records"

# Message metadata that points to files or results stored outside the message.
_KEPT_ELSEWHERE = (
    "workspace_attachment", "image_revisions", "saved_analysis", "saved_analyses", "analysis_attempt_message_id",
)


def case_records_enabled(settings):
    return (settings or {}).get(CASE_RECORDS_ENABLED_SETTING) is True


def keeps_case_record(group, settings):
    """Whether this group keeps a copy of the conversations that use it.

    A group whose time of becoming legal is missing or can't be read keeps none, because nothing
    says where its record may start.
    """
    return case_records_enabled(settings) and is_legal_workspace(group) and legal_since(group) is not None


def parse_time(value):
    """A stored time as an aware datetime, or ``None``. Most messages store UTC without saying so."""
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _is_attachment(message):
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    if message.get("role") == "file":
        return metadata.get("is_generated_chat_artifact") is not True
    return message.get("role") == "image" and metadata.get("is_user_upload") is True


def turn_start(messages, used_at):
    """When the turn that was running at ``used_at`` began, or ``None`` when no question is found.

    ``used_at`` falls inside a turn or just after it, so the turn's question is the last one asked by
    then. Files attached just before a question were attached for it and belong to its turn.
    """
    timed = sorted(
        ((time, message) for message in messages if (time := parse_time(message.get("timestamp"))) and time <= used_at),
        key=lambda entry: entry[0],
    )
    question = next((index for index in reversed(range(len(timed))) if timed[index][1].get("role") == "user"), None)
    if question is None:
        return None
    first = question
    while first and _is_attachment(timed[first - 1][1]):
        first -= 1
    return timed[first][0]


def belongs_to_record(message, since):
    """Whether a message is recent enough for the record. One whose time can't be read is kept."""
    time = parse_time(message.get("timestamp"))
    return time is None or time >= since


def holds_its_content(message):
    """Whether everything a message shows is stored on the message itself.

    A list of what is known to be inline, not of what is known to be elsewhere: a new kind of file
    then counts as missing until someone decides otherwise.
    """
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    if message.get("file_content_source") or message.get("blob_path") or message.get("workspace_document_id"):
        return False
    if message.get("artifact_kind") == "conversation_memory":
        return False
    if any(metadata.get(name) for name in _KEPT_ELSEWHERE):
        return False
    role = message.get("role")
    if role == "file":
        return isinstance(message.get("file_content"), str)
    if role == "image":
        # The first part of a large image says so; its other parts are messages of their own.
        return str(message.get("content") or "").startswith("data:")
    return True


def case_record_setting_errors(updates, current_settings):
    """A field error for turning case records on without legal workspaces.

    Turning legal workspaces off later is allowed: existing ones stay legal and keep their records.
    """
    if updates.get(CASE_RECORDS_ENABLED_SETTING) is not True:
        return {}
    if {**(current_settings or {}), **updates}.get(LEGAL_WORKSPACES_ENABLED_SETTING) is True:
        return {}
    return {CASE_RECORDS_ENABLED_SETTING: "Turn on legal workspaces first."}
