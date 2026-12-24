# functions_case_details_policy.py
"""The case details of a legal workspace: what they hold and which values are allowed.

They are stored on the group as ``case_details``. A legal workspace without them is an open case
with nothing entered. Administrators define the case types and any extra fields.

``archived`` is a status the approved archive sets. It is never accepted from a person, and a case
that has it keeps it. ``disposition_date`` reminds people; nothing is deleted because of it.

This module is pure: it reads only the values it is given.
"""

import re
from datetime import date

CASE_DETAILS_FIELD = "case_details"
CASE_TYPES_SETTING = "case_types"
CASE_CUSTOM_FIELDS_SETTING = "case_custom_fields"

CASE_STATUS_OPEN = "open"
CASE_STATUS_CLOSED = "closed"
CASE_STATUS_ARCHIVED = "archived"
CASE_EDITABLE_STATUSES = (CASE_STATUS_OPEN, "cold", CASE_STATUS_CLOSED)
CASE_STATUSES = (*CASE_EDITABLE_STATUSES, CASE_STATUS_ARCHIVED)

CASE_TEXT_FIELDS = ("case_number", "case_title", "lead_investigator", "records_schedule", "classification")
CASE_DATE_FIELDS = ("opened_on", "closed_on", "disposition_date")
CASE_FIELDS = (
    *CASE_TEXT_FIELDS, "case_type", "status", *CASE_DATE_FIELDS, "related_cases", "reference_numbers", "custom",
)
CASE_FIELD_LABELS = {
    "case_number": "Case number", "case_title": "Case title", "lead_investigator": "Lead investigator",
    "records_schedule": "Records schedule", "classification": "Classification", "case_type": "Case type",
    "status": "Status", "opened_on": "Opened", "closed_on": "Closed", "disposition_date": "Disposition date",
    "related_cases": "Related cases", "reference_numbers": "Reference numbers",
}

CASE_TEXT_MAX_LENGTH = 200
CASE_LIST_MAX_ENTRIES = 50
CASE_TYPE_MAX_LENGTH = 80
CUSTOM_FIELD_TYPES = ("text", "date", "number", "choice")
CUSTOM_FIELD_LABEL_MAX_LENGTH = 80
CUSTOM_FIELD_MAX_FIELDS = 30
CUSTOM_FIELD_MAX_OPTIONS = 50
CUSTOM_FIELD_KEY = re.compile(r"^[a-z0-9_]{1,60}$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_NUMBER = 1e15


class CaseDetailsValueError(ValueError):
    """A value that can't be saved. The message is safe to show."""


def _single_line(value):
    return " ".join(value.split())


def _is_date(value):
    if not isinstance(value, str) or not ISO_DATE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------------------
# The administrator's lists
# ---------------------------------------------------------------------------

def case_types(settings):
    stored = (settings or {}).get(CASE_TYPES_SETTING)
    return [item for item in stored if isinstance(item, str) and item] if isinstance(stored, list) else []


def case_custom_fields(settings):
    """The stored extra fields that are usable. An unusable one is left out rather than guessed at."""
    stored = (settings or {}).get(CASE_CUSTOM_FIELDS_SETTING)
    fields, error = normalize_custom_fields(stored) if isinstance(stored, list) else ([], None)
    if error is None:
        return fields
    usable = []
    for item in stored:
        kept, problem = normalize_custom_fields([*usable, item])
        if problem is None:
            usable = kept
    return usable


def _field_key(label, taken):
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:50] or "field"
    key, number = base, 2
    while key in taken:
        key, number = f"{base}_{number}", number + 1
    return key


def normalize_custom_fields(value):
    """Return ``(fields, error)`` for the administrator's extra fields.

    Case values are stored by ``key``, which stays the same when a field is renamed. A new field
    arrives without one and gets it here.
    """
    if not isinstance(value, list):
        return None, "Expected a list of fields."
    if len(value) > CUSTOM_FIELD_MAX_FIELDS:
        return None, f"Add at most {CUSTOM_FIELD_MAX_FIELDS} fields."
    taken = {item["key"] for item in value if isinstance(item, dict) and isinstance(item.get("key"), str)}
    fields, labels, keys = [], set(), set()
    for number, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            return None, f"Field {number} is not an object."
        label = _single_line(item["label"]) if isinstance(item.get("label"), str) else ""
        if not label or len(label) > CUSTOM_FIELD_LABEL_MAX_LENGTH:
            return None, f"Field {number} needs a name of up to {CUSTOM_FIELD_LABEL_MAX_LENGTH} characters."
        if label.casefold() in labels:
            return None, f'Two fields are named "{label}". Each name must be unique.'
        field_type = item.get("type")
        if field_type not in CUSTOM_FIELD_TYPES:
            return None, f"Field {number} needs a type: text, date, number or choice."
        key = item.get("key")
        if key in (None, ""):
            key = _field_key(label, taken)
            taken.add(key)
        elif not isinstance(key, str) or not CUSTOM_FIELD_KEY.match(key) or key in keys:
            return None, f"Field {number} has an invalid key."
        field = {"key": key, "label": label, "type": field_type}
        if field_type == "choice":
            raw = item.get("options")
            options = [_single_line(option) for option in raw if isinstance(option, str)] if isinstance(raw, list) else []
            options = list(dict.fromkeys(option for option in options if option))
            if not options or len(options) > CUSTOM_FIELD_MAX_OPTIONS:
                return None, f"Field {number} needs between 1 and {CUSTOM_FIELD_MAX_OPTIONS} choices."
            if any(len(option) > CASE_TEXT_MAX_LENGTH for option in options):
                return None, f"Keep each choice of field {number} to {CASE_TEXT_MAX_LENGTH} characters."
            field["options"] = options
        labels.add(label.casefold())
        keys.add(key)
        fields.append(field)
    return fields, None


# ---------------------------------------------------------------------------
# The stored details
# ---------------------------------------------------------------------------

def stored_case_details(group):
    """Every field with a usable value, whatever is stored. Never raises."""
    raw = group.get(CASE_DETAILS_FIELD) if isinstance(group, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    details = {name: raw[name] if isinstance(raw.get(name), str) else "" for name in (*CASE_TEXT_FIELDS, "case_type")}
    details["status"] = raw.get("status") if raw.get("status") in CASE_STATUSES else CASE_STATUS_OPEN
    for name in CASE_DATE_FIELDS:
        details[name] = raw.get(name) if _is_date(raw.get(name)) else None
    for name in ("related_cases", "reference_numbers"):
        stored = raw.get(name)
        details[name] = [item for item in stored if isinstance(item, str) and item] if isinstance(stored, list) else []
    details["custom"] = dict(raw["custom"]) if isinstance(raw.get("custom"), dict) else {}
    return details


def _text(label, value):
    if not isinstance(value, str):
        raise CaseDetailsValueError(f"{label} must be text.")
    value = _single_line(value)
    if len(value) > CASE_TEXT_MAX_LENGTH:
        raise CaseDetailsValueError(f"{label} can be at most {CASE_TEXT_MAX_LENGTH} characters.")
    return value


def _date(label, value):
    if value in (None, ""):
        return None
    if not _is_date(value):
        raise CaseDetailsValueError(f"{label} must be a date, such as 2026-12-31.")
    return value


def _entries(label, value):
    if not isinstance(value, list):
        raise CaseDetailsValueError(f"{label} must be a list.")
    entries = list(dict.fromkeys(entry for entry in (_text(label, item) for item in value) if entry))
    if len(entries) > CASE_LIST_MAX_ENTRIES:
        raise CaseDetailsValueError(f"{label} can have at most {CASE_LIST_MAX_ENTRIES} entries.")
    return entries


def _custom_value(field, value, stored):
    label = field["label"]
    if value in (None, ""):
        return None
    if field["type"] == "date":
        return _date(label, value)
    if field["type"] == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) <= MAX_NUMBER:
            raise CaseDetailsValueError(f"{label} must be a number.")
        return value
    value = _text(label, value)
    if field["type"] == "choice" and value not in field["options"] and value != stored:
        raise CaseDetailsValueError(f"Choose one of the listed values for {label}.")
    return value or None


def apply_case_changes(stored, changes, settings, today):
    """Return the details after ``changes``. ``stored`` comes from ``stored_case_details``.

    ``related_cases`` are only checked as text here: whether the editor may link a case depends on
    membership, which the caller checks.
    """
    unknown = set(changes) - set(CASE_FIELDS)
    if unknown:
        raise CaseDetailsValueError("Only the listed case details can be changed.")
    details = {**stored, "custom": dict(stored["custom"])}
    for name in CASE_TEXT_FIELDS:
        if name in changes:
            details[name] = _text(CASE_FIELD_LABELS[name], changes[name])
    if "case_type" in changes:
        value = _text(CASE_FIELD_LABELS["case_type"], changes["case_type"])
        # A type the administrator has since removed can be kept, not newly chosen.
        if value and value != stored["case_type"] and value not in case_types(settings):
            raise CaseDetailsValueError("Choose one of the listed case types.")
        details["case_type"] = value
    for name in CASE_DATE_FIELDS:
        if name in changes:
            details[name] = _date(CASE_FIELD_LABELS[name], changes[name])
    for name in ("related_cases", "reference_numbers"):
        if name in changes:
            details[name] = _entries(CASE_FIELD_LABELS[name], changes[name])
    if "custom" in changes:
        if not isinstance(changes["custom"], dict):
            raise CaseDetailsValueError("The extra fields must be an object.")
        defined = {field["key"]: field for field in case_custom_fields(settings)}
        for key, value in changes["custom"].items():
            if key not in defined:
                raise CaseDetailsValueError("One of the extra fields no longer exists. Reload the case details.")
            value = _custom_value(defined[key], value, stored["custom"].get(key))
            if value is None:
                details["custom"].pop(key, None)
            else:
                details["custom"][key] = value
    if "status" in changes and changes["status"] != stored["status"]:
        if stored["status"] == CASE_STATUS_ARCHIVED:
            raise CaseDetailsValueError("This case is archived, so its status can't be changed.")
        if changes["status"] not in CASE_EDITABLE_STATUSES:
            raise CaseDetailsValueError("The status must be open, cold or closed.")
        details["status"] = changes["status"]
    if details["status"] == CASE_STATUS_CLOSED:
        details["closed_on"] = details["closed_on"] or today
    elif details["status"] != CASE_STATUS_ARCHIVED:
        if changes.get("closed_on"):
            raise CaseDetailsValueError("Set the status to closed to give the case a closing date.")
        details["closed_on"] = None
    if details["opened_on"] and details["closed_on"] and details["closed_on"] < details["opened_on"]:
        raise CaseDetailsValueError("The case can't close before it opened.")
    return details


def visible_custom_values(details, settings):
    """The values of the fields that still exist. A removed field's value stays stored."""
    return {
        field["key"]: details["custom"][field["key"]]
        for field in case_custom_fields(settings) if field["key"] in details["custom"]
    }


def changed_case_fields(before, after):
    """``{field: {"from": ..., "to": ...}}`` for every field that differs."""
    return {
        name: {"from": before[name], "to": after[name]} for name in CASE_FIELDS if before[name] != after[name]
    }
