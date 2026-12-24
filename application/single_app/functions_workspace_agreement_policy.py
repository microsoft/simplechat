# functions_workspace_agreement_policy.py
"""The agreement a group's members accept before they use its content.

The current text is stored on the group as ``workspace_agreement``. A new text is a new version, and
every member accepts again, the Owner included.

- A standard group has one only while an administrator allows it and its Owner has turned it on.
- A legal workspace always has one. Until its Owner writes a text, the default below applies as
  version 1, so a legal workspace created before this existed has one too.

This module is pure: it reads only the values it is given. The refusals are here so that any module can
recognise one without loading the stores.
"""

import hashlib

from functions_legal_workspace_policy import is_legal_workspace
from public_error_types import PublicPermissionError

WORKSPACE_AGREEMENT_FIELD = "workspace_agreement"
WORKSPACE_AGREEMENTS_ENABLED_SETTING = "enable_group_workspace_agreements"
AGREEMENT_TEXT_MAX_LENGTH = 20000

# When a member has to have accepted: before reading the workspace's documents, before adding to
# them, and before a chat, an agent or a workflow uses them.
ASK_ON_OPEN = "open"
ASK_ON_UPLOAD = "upload"
ASK_ON_CHAT = "chat"
ASK_ON = (ASK_ON_OPEN, ASK_ON_UPLOAD, ASK_ON_CHAT)

# It says only what is true of a legal workspace today. A changed text needs a higher version, and
# everyone in a workspace that uses it accepts again. A text an Owner wrote is never replaced.
DEFAULT_LEGAL_AGREEMENT_VERSION = 1
DEFAULT_LEGAL_AGREEMENT_TEXT = (
    "This is a legal workspace for an investigation or a case.\n\n"
    "- It is on legal hold. Its documents, and the conversations that use them, are kept. You may not "
    "be able to delete them.\n"
    "- Use it only for work on this case.\n"
    "- Share its documents and answers only with people who are allowed to see them."
)


# Whether the application lets the Owner and Admins of a legal workspace read the conversations that use
# it (functions_case_reading). It is not a setting: an administrator may turn reading on at any time, so
# the agreement has to say so before that. What a person wrote before accepting it never opens.
CASE_READING_AVAILABLE = True
CASE_TEAM_READS_CONVERSATIONS = "case_team_reads_conversations"
CASE_READING_SENTENCE = "The Owner and Admins of this workspace can read conversations that use it."


def agreement_disclosures():
    """What every legal workspace's agreement has to tell people now, as ``{code: sentence}``.

    The platform adds each sentence below whatever the Owner wrote. The Owner sees it but can't edit or
    remove it, and adding one makes every member accept again.
    """
    return {CASE_TEAM_READS_CONVERSATIONS: CASE_READING_SENTENCE} if CASE_READING_AVAILABLE else {}


class WorkspaceAgreementError(PublicPermissionError):
    """A refusal because of the agreement. It is a ``PermissionError``, so every caller that already
    refuses a person who is not a member refuses this too."""

    status_code = 403
    code = ""

    def __init__(self, message, group_id):
        super().__init__(message)
        self.group_id = group_id

    def payload(self):
        return {"error": self.public_message, "error_code": self.code, "group_id": self.group_id}


class WorkspaceAgreementRequired(WorkspaceAgreementError):
    """The person has not accepted the current text. The name is safe: only a member gets here."""

    code = "workspace_agreement_required"

    def __init__(self, group, version, user_id=None):
        name = str(group.get("name") or "").strip() or "the group workspace"
        super().__init__(f"Open {name} and accept its agreement, then try again.", group["id"])
        self.version = version
        # Whose acceptance is missing, for telling them about a run that stopped.
        self.user_id = user_id


class WorkspaceAgreementUnavailable(WorkspaceAgreementError):
    status_code = 503
    code = "workspace_agreement_unavailable"

    def __init__(self, group_id):
        super().__init__("The workspace agreement could not be checked. Try again.", group_id)


def text_sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def workspace_agreements_enabled(settings):
    return (settings or {}).get(WORKSPACE_AGREEMENTS_ENABLED_SETTING) is True


def stored_agreement(group):
    """The stored agreement if it is usable, or ``None``. Never raises."""
    raw = group.get(WORKSPACE_AGREEMENT_FIELD) if isinstance(group, dict) else None
    if not isinstance(raw, dict):
        return None
    text, version = raw.get("text"), raw.get("version")
    if not isinstance(text, str) or not text or isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return None
    ask_on = raw.get("ask_on")
    moments = [moment for moment in ASK_ON if moment in ask_on] if isinstance(ask_on, list) else list(ASK_ON)
    return {
        "enabled": raw.get("enabled") is True, "version": version, "text": text, "ask_on": moments,
        "default_sha256": raw.get("default_sha256"),
    }


def default_text_changed(group):
    """Whether the default changed after the Owner of a legal workspace wrote their own text."""
    stored = stored_agreement(group) if is_legal_workspace(group) else None
    return bool(
        stored and stored["default_sha256"] and stored["text"] != DEFAULT_LEGAL_AGREEMENT_TEXT
        and stored["default_sha256"] != text_sha256(DEFAULT_LEGAL_AGREEMENT_TEXT)
    )


def current_agreement(group, settings):
    """``{version, text, text_sha256, ask_on, disclosures}`` that applies to the group now, or ``None``."""
    stored = stored_agreement(group)
    if is_legal_workspace(group):
        # Always, at every moment, whatever is stored and whether or not the setting is on.
        stored = stored or {"version": DEFAULT_LEGAL_AGREEMENT_VERSION, "text": DEFAULT_LEGAL_AGREEMENT_TEXT}
        ask_on = list(ASK_ON)
        disclosures = agreement_disclosures()
    elif stored and stored["enabled"] and workspace_agreements_enabled(settings):
        ask_on = stored["ask_on"]
        disclosures = {}
    else:
        return None
    text = "\n\n".join((stored["text"], *disclosures.values()))
    return {
        "version": stored["version"], "text": text, "text_sha256": text_sha256(text), "ask_on": ask_on,
        "disclosures": sorted(disclosures),
    }


def agreement_asks(agreement, moment):
    """Whether ``agreement`` has to be accepted before ``moment``.

    Uploading and chatting both read the workspace, so an agreement asked before opening covers them.
    """
    return moment in agreement["ask_on"] or ASK_ON_OPEN in agreement["ask_on"]


def acceptance_id(user_id, agreement):
    """One id for each person and text, so accepting twice is one record.

    The hash of the text is part of it: a changed default text has the same version number, and an
    acceptance of the old words is not an acceptance of the new ones.
    """
    identity = f"{user_id}\n{agreement['version']}\n{agreement['text_sha256']}"
    return "acceptance-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
