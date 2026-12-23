# functions_workspace_agreement_settings.py
"""Reading, accepting and changing a group's workspace agreement.

Every member can read it, in any status they can open the group in, and accept it. Only the Owner can
change it, while the group is active or only uploads are turned off, the same rule its name follows.
None of this asks for the agreement itself: a member has to be able to read it before accepting, and
the Owner has to be able to correct a text they haven't accepted.

A changed text is a new version, and everyone accepts again. Changing when it is asked, or turning a
standard group's agreement off and on, keeps the version.
"""

import hashlib
import json

from functions_activity_logging import log_workspace_agreement_changed
from functions_authentication import get_current_user_info
from functions_group import check_group_status_allows_operation
from functions_group_directory import _require_user_id, read_strict_json_object, reject_query_parameters
from functions_group_settings import (
    GROUP_SETTINGS_CHANGED_MESSAGE,
    GroupSettingsError,
    _read_body,
    _stored_timestamp,
    _write,
    caller_role,
    load_group_for_member,
)
from functions_group_settings_policy import (
    GROUP_SETTINGS_MANAGER_ROLES,
    GROUP_STATUS_UNAVAILABLE,
    group_settings_read_only,
)
from functions_legal_workspace_policy import is_legal_workspace
from functions_settings import get_settings
from functions_workspace_agreement import has_accepted, record_acceptance
from functions_workspace_agreement_policy import (
    AGREEMENT_TEXT_MAX_LENGTH,
    ASK_ON,
    DEFAULT_LEGAL_AGREEMENT_TEXT,
    DEFAULT_LEGAL_AGREEMENT_VERSION,
    WORKSPACE_AGREEMENT_FIELD,
    agreement_disclosures,
    current_agreement,
    default_text_changed,
    stored_agreement,
    text_sha256,
    workspace_agreements_enabled,
)

AGREEMENT_FIELDS = ("enabled", "text", "ask_on")
AGREEMENT_OWNER_REQUIRED = "group_owner_required"
AGREEMENTS_DISABLED = "workspace_agreements_disabled"
_EDIT_REFUSALS = {
    AGREEMENT_OWNER_REQUIRED: "Only the group's Owner can change its agreement.",
    AGREEMENTS_DISABLED: "Agreements are turned off for group workspaces.",
    GROUP_STATUS_UNAVAILABLE: "This group is locked or inactive, so its agreement can't be changed.",
}


def _invalid(message):
    return GroupSettingsError(message, 400, error_code="invalid_request")


def _edit_refusal(group, role, settings):
    if role != "Owner":
        return AGREEMENT_OWNER_REQUIRED
    if not is_legal_workspace(group) and not workspace_agreements_enabled(settings):
        return AGREEMENTS_DISABLED
    return GROUP_STATUS_UNAVAILABLE if group_settings_read_only(group) else None


def _require_editor(group, role, settings):
    reason = _edit_refusal(group, role, settings)
    if reason is not None:
        raise GroupSettingsError(_EDIT_REFUSALS[reason], 403, error_code=reason)


def _editable(group):
    """The values the Owner edits, with nothing stored read as the text that applies."""
    # The Owner's own words, without the sentences the platform adds.
    current = stored_agreement(group)
    if is_legal_workspace(group):
        current = {
            **(current or {"version": DEFAULT_LEGAL_AGREEMENT_VERSION, "text": DEFAULT_LEGAL_AGREEMENT_TEXT}),
            "enabled": True, "ask_on": list(ASK_ON),
        }
    current = current or {"enabled": False, "version": 0, "text": "", "ask_on": list(ASK_ON)}
    return {name: current[name] for name in ("enabled", "version", "text", "ask_on")}


def _changed_at(group):
    stored = group.get(WORKSPACE_AGREEMENT_FIELD)
    moment = stored.get("updated_at") if isinstance(stored, dict) else None
    return moment if isinstance(moment, str) and moment else None


def _disclosures(group):
    """The sentences this group's agreement carries that its Owner can't change."""
    return agreement_disclosures() if is_legal_workspace(group) else {}


def _revision(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode("utf-8")).hexdigest()


def build_workspace_agreement(group, role, user_id, settings):
    """What a member sees. Only the Owner is given the editor's values."""
    applies = current_agreement(group, settings)
    payload = {
        "group_id": group["id"],
        "group_name": str(group.get("name") or ""),
        "agreement": None if applies is None else {
            **applies, "accepted": has_accepted(group["id"], user_id, applies),
        },
        "changed_at": _changed_at(group),
        "required": is_legal_workspace(group),
        "can_edit": _edit_refusal(group, role, settings) is None,
        "edit_refusal": _edit_refusal(group, role, settings),
    }
    if role == "Owner":
        values = _editable(group)
        payload["editor"] = {
            **values, "text_max_length": AGREEMENT_TEXT_MAX_LENGTH, "added": list(_disclosures(group).values()),
        }
        if is_legal_workspace(group):
            # The default is offered, never put in place of a text the Owner wrote.
            payload["editor"]["default"] = {
                "text": DEFAULT_LEGAL_AGREEMENT_TEXT, "changed": default_text_changed(group),
            }
        payload["revision"] = _revision(values)
    return payload


def _load(user_id, group_id):
    user_id = _require_user_id(user_id)
    reject_query_parameters()
    group, role = load_group_for_member(user_id, group_id)
    if role not in GROUP_SETTINGS_MANAGER_ROLES:
        allowed, reason = check_group_status_allows_operation(group, "view")
        if not allowed:
            raise GroupSettingsError(reason, 403, error_code=GROUP_STATUS_UNAVAILABLE)
    return group, role


def read_workspace_agreement(user_id, group_id):
    group, role = _load(user_id, group_id)
    return build_workspace_agreement(group, role, user_id, get_settings()), 200


def accept_workspace_agreement(user_id, group_id):
    """Record that the caller accepted the text they were shown, named by ``{version, text_sha256}``."""
    group, role = _load(user_id, group_id)
    body = read_strict_json_object()
    if set(body) != {"version", "text_sha256"}:
        raise _invalid("Send the version and text_sha256 of the agreement you accept.")
    settings = get_settings()
    applies = current_agreement(group, settings)
    if applies is None or (body["version"], body["text_sha256"]) != (applies["version"], applies["text_sha256"]):
        raise GroupSettingsError(
            "The agreement changed while you were reading it. Read the new one.", 409,
            error_code="workspace_agreement_changed",
        )
    record_acceptance(group, user_id, applies)
    return build_workspace_agreement(group, role, user_id, settings), 200


def _changed_values(group, body):
    before = _editable(group)
    after = dict(before)
    if "enabled" in body:
        if not isinstance(body["enabled"], bool):
            raise _invalid("enabled must be true or false.")
        after["enabled"] = body["enabled"]
    if "ask_on" in body:
        asked = body["ask_on"]
        if not isinstance(asked, list) or not asked or any(moment not in ASK_ON for moment in asked):
            raise _invalid("Choose at least one time to ask for the agreement.")
        after["ask_on"] = [moment for moment in ASK_ON if moment in asked]
    if "text" in body:
        if not isinstance(body["text"], str) or len(body["text"]) > AGREEMENT_TEXT_MAX_LENGTH:
            raise _invalid(f"The agreement can have up to {AGREEMENT_TEXT_MAX_LENGTH:,} characters.")
        after["text"] = body["text"].replace("\r\n", "\n").strip()
    if is_legal_workspace(group) and (not after["enabled"] or after["ask_on"] != list(ASK_ON)):
        raise _invalid("A legal workspace always asks for its agreement.")
    if not after["text"]:
        raise _invalid("Write the agreement.")
    if after["text"] != before["text"]:
        after["version"] = before["version"] + 1
    return before, after


def update_workspace_agreement(user_id, group_id):
    """Change ``enabled``, ``text`` or ``ask_on``, sent with ``revision``."""
    group, role = _load(user_id, group_id)
    settings = get_settings()
    _require_editor(group, role, settings)
    body, revision = _read_body(AGREEMENT_FIELDS, "Only enabled, text and ask_on can be changed here.")
    if len(body) < 2:
        raise _invalid("Include a change to the agreement.")
    _changed_values(group, body)
    change = {}

    def apply(fresh):
        _require_editor(fresh, caller_role(fresh, user_id), settings)
        before, after = _changed_values(fresh, body)
        if _revision(before) != revision:
            raise GroupSettingsError(GROUP_SETTINGS_CHANGED_MESSAGE, 409, error_code="group_settings_changed")
        change.clear()
        if after != before:
            # Each version's record says what the platform's own sentences told people, besides the text.
            disclosures = sorted(_disclosures(fresh))
            change.update({"from": before, "to": {**after, "disclosures": disclosures}})
            now = _stored_timestamp()
            fresh[WORKSPACE_AGREEMENT_FIELD] = {
                **after, "text_sha256": text_sha256(after["text"]), "disclosures": disclosures,
                "updated_at": now, "updated_by": user_id,
            }
            if is_legal_workspace(fresh):
                fresh[WORKSPACE_AGREEMENT_FIELD]["default_sha256"] = text_sha256(DEFAULT_LEGAL_AGREEMENT_TEXT)
            fresh["modifiedDate"] = now
        return fresh

    committed = _write(group_id, apply, cache_reason=None)
    if change:
        log_workspace_agreement_changed(
            group_id=group_id, user_id=user_id,
            user_email=str((get_current_user_info() or {}).get("email") or ""),
            before=change["from"], after=change["to"],
        )
    return build_workspace_agreement(committed, caller_role(committed, user_id), user_id, settings), 200
