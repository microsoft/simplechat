# functions_case_details.py
"""Reading and changing the case details of a legal workspace, and reminding people of its
disposition date.

Every member of the workspace can read the details, except that only the Owner and Admins can while
the group is inactive, as with the rest of its pages. The Owner and Admins can change them while the
group is active or only uploads are turned off, the same rule its name and logo follow.

A case can name related cases. That another case exists is itself case information, so a person is
told about a related case only when they are a member of it. The ones they can't see are left out
with nothing said, are kept when they save, and are left out of the revision they are given, so
neither a count nor a conflict can give one away. ``Related cases`` is one-way: nothing is written
to the other case.

A disposition date only reminds the Owner and Admins when it arrives. Nothing is deleted.
"""

import hashlib
import json
import logging
from datetime import datetime, timezone
from urllib.parse import quote

from functions_activity_logging import log_case_details_changed
from functions_appinsights import log_event
from functions_authentication import get_current_user_info
from functions_case_details_policy import (
    CASE_DETAILS_FIELD,
    CASE_EDITABLE_STATUSES,
    CASE_FIELDS,
    CASE_STATUS_ARCHIVED,
    CaseDetailsValueError,
    apply_case_changes,
    case_custom_fields,
    case_types,
    changed_case_fields,
    stored_case_details,
    visible_custom_values,
)
from functions_group import (
    check_group_status_allows_operation,
    find_group_by_id,
    get_user_groups,
    update_group_document_with_etag_guard,
)
from functions_group_directory import _require_user_id, reject_query_parameters
from functions_group_settings import (
    GROUP_SETTINGS_CHANGED_MESSAGE,
    GroupSettingsError,
    _read_body,
    _stored_timestamp,
    _write,
    caller_role,
    load_group_for_member,
    refusal,
)
from functions_group_settings_policy import (
    GROUP_MANAGER_REQUIRED,
    GROUP_SETTINGS_MANAGER_ROLES,
    GROUP_STATUS_UNAVAILABLE,
    group_settings_read_only,
)
from functions_legal_workspace_policy import WORKSPACE_TYPE_FIELD, WORKSPACE_TYPE_LEGAL, is_legal_workspace
from functions_notifications import create_notification
from functions_settings import get_settings
from functions_workspace_agreement import require_workspace_agreement
from functions_workspace_agreement_policy import ASK_ON_OPEN

CASE_DETAILS_SCHEMA_VERSION = 1
CASE_STATUS_REFUSAL_MESSAGE = "This group is locked or inactive, so its case details can't be changed."
RELATED_CASE_REFUSAL_MESSAGE = "You can only relate legal workspaces that you are a member of."
DISPOSITION_REMINDER_NOTIFICATION_TYPE = "case_disposition_due"


def _today():
    return datetime.now(timezone.utc).date().isoformat()


def _require_legal(group):
    if not is_legal_workspace(group):
        raise GroupSettingsError(
            "Only a legal workspace has case details.", 404, error_code="not_a_legal_workspace",
        )


def _edit_refusal(group, role):
    if role not in GROUP_SETTINGS_MANAGER_ROLES:
        return GROUP_MANAGER_REQUIRED
    return GROUP_STATUS_UNAVAILABLE if group_settings_read_only(group) else None


def _require_editor(group, role):
    reason = _edit_refusal(group, role)
    if reason == GROUP_STATUS_UNAVAILABLE:
        raise GroupSettingsError(CASE_STATUS_REFUSAL_MESSAGE, 403, error_code=reason)
    if reason is not None:
        raise refusal(reason, group)


def _cases_of(user_id, group_id):
    """``{id: group}`` for every other legal workspace the person is a member of."""
    return {
        group["id"]: group for group in get_user_groups(user_id)
        if group["id"] != group_id and is_legal_workspace(group)
    }


def _visible_related(details, cases):
    return [case_id for case_id in details["related_cases"] if case_id in cases]


def _revision(details, cases):
    """A digest of what this person can see, so it never moves because of a link they can't."""
    seen = {**{name: details[name] for name in CASE_FIELDS}, "related_cases": _visible_related(details, cases)}
    encoded = json.dumps(seen, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _case_row(group):
    details = stored_case_details(group)
    return {"id": group["id"], "name": str(group.get("name") or ""), "case_number": details["case_number"]}


def build_case_details(group, role, settings, cases):
    """What a member who holds ``role`` sees. ``cases`` comes from ``_cases_of`` for that person."""
    details = stored_case_details(group)
    reason = _edit_refusal(group, role)
    visible = {name: details[name] for name in CASE_FIELDS if name not in ("related_cases", "custom")}
    payload = {
        "schema_version": CASE_DETAILS_SCHEMA_VERSION,
        "group_id": group["id"],
        "details": {
            **visible,
            "related_cases": [_case_row(cases[case_id]) for case_id in _visible_related(details, cases)],
            "custom": visible_custom_values(details, settings),
        },
        "custom_fields": case_custom_fields(settings),
        "can_edit": reason is None,
        "edit_refusal": reason,
        "revision": _revision(details, cases),
    }
    if reason is None:
        payload["choices"] = {
            "case_types": case_types(settings),
            "statuses": (
                [CASE_STATUS_ARCHIVED] if details["status"] == CASE_STATUS_ARCHIVED else list(CASE_EDITABLE_STATUSES)
            ),
            "related_cases": sorted((_case_row(case) for case in cases.values()), key=lambda row: row["name"].casefold()),
        }
    return payload


def read_case_details(user_id, group_id):
    """Return ``({"case": ...}, 200)`` for a member of a legal workspace."""
    user_id = _require_user_id(user_id)
    reject_query_parameters()
    group, role = load_group_for_member(user_id, group_id)
    _require_legal(group)
    require_workspace_agreement(group, user_id, ASK_ON_OPEN)
    if role not in GROUP_SETTINGS_MANAGER_ROLES:
        allowed, reason = check_group_status_allows_operation(group, "view")
        if not allowed:
            raise GroupSettingsError(reason, 403, error_code=GROUP_STATUS_UNAVAILABLE)
    return {"case": build_case_details(group, role, get_settings(), _cases_of(user_id, group_id))}, 200


def _changed_details(group, body, settings, cases):
    stored = stored_case_details(group)
    changes = {name: value for name, value in body.items() if name != "revision"}
    try:
        details = apply_case_changes(stored, changes, settings, _today())
    except CaseDetailsValueError as error:
        raise GroupSettingsError(str(error), 400, error_code="invalid_request") from error
    if "related_cases" in changes:
        sent = details["related_cases"]
        if any(case_id not in cases for case_id in sent):
            # One answer for a case that doesn't exist, isn't legal, or isn't theirs.
            raise GroupSettingsError(RELATED_CASE_REFUSAL_MESSAGE, 400, error_code="related_case_unavailable")
        kept = [case_id for case_id in stored["related_cases"] if case_id in sent or case_id not in cases]
        details["related_cases"] = kept + [case_id for case_id in sent if case_id not in kept]
    return stored, details


def update_case_details(user_id, group_id):
    """Change the fields sent with ``revision`` and return ``({"case": ...}, 200)``."""
    user_id = _require_user_id(user_id)
    reject_query_parameters()
    settings = get_settings()
    group, role = load_group_for_member(user_id, group_id)
    _require_legal(group)
    require_workspace_agreement(group, user_id, ASK_ON_OPEN, settings=settings)
    _require_editor(group, role)
    body, revision = _read_body(CASE_FIELDS, "Only the listed case details can be changed.")
    if len(body) < 2:
        raise GroupSettingsError("Include a case detail to change.", 400, error_code="invalid_request")
    cases = _cases_of(user_id, group_id)
    _changed_details(group, body, settings, cases)
    changed = {}

    def apply(fresh):
        _require_legal(fresh)
        _require_editor(fresh, caller_role(fresh, user_id))
        stored = stored_case_details(fresh)
        if _revision(stored, cases) != revision:
            raise GroupSettingsError(GROUP_SETTINGS_CHANGED_MESSAGE, 409, error_code="group_settings_changed")
        stored, details = _changed_details(fresh, body, settings, cases)
        changed.clear()
        changed.update(changed_case_fields(stored, details))
        if changed:
            raw = fresh.get(CASE_DETAILS_FIELD)
            fresh[CASE_DETAILS_FIELD] = {**(raw if isinstance(raw, dict) else {}), **details}
            fresh["modifiedDate"] = _stored_timestamp()
        return fresh

    committed = _write(group_id, apply, cache_reason=None)
    if changed:
        log_case_details_changed(
            group_id=group_id, user_id=user_id,
            user_email=str((get_current_user_info() or {}).get("email") or ""), changes=changed,
        )
    return {"case": build_case_details(committed, caller_role(committed, user_id), settings, cases)}, 200


# ---------------------------------------------------------------------------
# The disposition date
# ---------------------------------------------------------------------------

def _due_disposition(group, today):
    """The disposition date people still have to be reminded of, or ``None``."""
    if not is_legal_workspace(group):
        return None
    due = stored_case_details(group)["disposition_date"]
    if due is None or due > today:
        return None
    lifecycle = group.get("lifecycle")
    reminder = lifecycle.get("disposition_reminder") if isinstance(lifecycle, dict) else None
    return None if isinstance(reminder, dict) and reminder.get("date") == due else due


def _remind(group, due):
    group_id = group["id"]
    people = [(group.get("owner") or {}).get("id"), *(group.get("admins") or [])]
    people = list(dict.fromkeys(person for person in people if isinstance(person, str) and person))
    if not people:
        return False
    name = str(group.get("name") or "This case")
    sent = create_notification(
        notification_type=DISPOSITION_REMINDER_NOTIFICATION_TYPE,
        title="Disposition date reached",
        message=f"{name} reached its disposition date, {due}. Review what should happen to its records.",
        link_url=f"/v2/groups/{quote(group_id, safe='')}/case",
        link_context={"workspace_type": "group", "group_id": group_id},
        metadata={"group_id": group_id, "disposition_date": due},
        assignment={"user_ids": people},
        idempotency_key=f"case_disposition:{group_id}:{due}",
    )
    if not sent:
        return False

    def mark(fresh):
        # A date changed since the reminder gets a reminder of its own.
        lifecycle = fresh.get("lifecycle") if isinstance(fresh.get("lifecycle"), dict) else {}
        fresh["lifecycle"] = {
            **lifecycle, "disposition_reminder": {"date": due, "sent_at": datetime.now(timezone.utc).isoformat()},
        }
        return fresh

    return update_group_document_with_etag_guard(group_id, mark, cache_reason=None) is not None


def remind_due_dispositions_once():
    """Remind the Owner and Admins of every case whose disposition date has arrived, once per date."""
    from config import cosmos_groups_container

    today = _today()
    due_ids = list(cosmos_groups_container.query_items(
        query=(
            f"SELECT VALUE c.id FROM c WHERE c.{WORKSPACE_TYPE_FIELD} = @legal "
            f"AND IS_STRING(c.{CASE_DETAILS_FIELD}.disposition_date) AND c.{CASE_DETAILS_FIELD}.disposition_date <= @today"
        ),
        parameters=[{"name": "@legal", "value": WORKSPACE_TYPE_LEGAL}, {"name": "@today", "value": today}],
        enable_cross_partition_query=True,
    ))
    reminded = 0
    for group_id in due_ids:
        try:
            group = find_group_by_id(group_id)
            due = _due_disposition(group, today) if group else None
            if due and _remind(group, due):
                reminded += 1
        except Exception as error:  # noqa: BLE001 - one case must not stop the reminders of the others
            log_event(
                "[CASE_DETAILS] A disposition reminder could not be sent. It will be tried again.",
                extra={"group_id": group_id, "error_type": type(error).__name__}, level=logging.ERROR,
            )
    return reminded
