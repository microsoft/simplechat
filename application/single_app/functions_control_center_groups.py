# functions_control_center_groups.py
"""Server-side group inventory and validated selection for Control Center."""

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from functions_case_details_policy import CASE_STATUSES, stored_case_details
from functions_legal_workspace_policy import WORKSPACE_TYPES, is_legal_workspace, workspace_type


GROUP_STATUSES = ("active", "locked", "upload_disabled", "inactive")
# The case sorts are for the legal workspaces list. A group without a value comes last either way.
CASE_SORTS = ("case_number", "opened_on")
GROUP_SORTS = ("name", "owner", "members", "documents", "tokens", "last_activity", *CASE_SORTS)
GROUP_BULK_LIMIT = 500
CASE_ROW_FIELDS = (
    "case_number", "case_title", "case_type", "lead_investigator", "status", "opened_on", "closed_on", "disposition_date",
)
GROUP_SNAPSHOT_TTL = 90
GROUP_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
GROUP_FILTER_KEYS = {
    "search", "status", "status_filter", "owner", "members_min", "members_max",
    "has_documents", "created_from", "created_to", "activity_from", "activity_to",
    "workspace_type", "case_status", "case_type", "opened_from", "opened_to",
}
# GROUP is a reserved word in Cosmos SQL. A dotted c.group.group_id is a syntax error that
# makes Cosmos reject the whole query, so the nested writer shape is read with brackets.
NESTED_GROUP_ID = "c['group']['group_id']"


class GroupRequestError(ValueError):
    """A reviewed, user-safe validation message, distinct from storage failures."""


def validate_group_id(value):
    if not isinstance(value, str) or not GROUP_ID_PATTERN.fullmatch(value):
        raise GroupRequestError("Invalid group or member ID.")
    return value


def parse_group_filters(values):
    """Accept only documented filters; never interpolate caller values into SQL."""
    filters = {}
    for key in ("search", "owner", "case_type"):
        value = values.get(key, "")
        if not isinstance(value, str) or len(value) > 200:
            raise GroupRequestError("Search, owner and case type filters may not exceed 200 characters.")
        filters[key] = value.strip().casefold()
    filters["status"] = values.get("status", values.get("status_filter", "all"))
    if filters["status"] not in ("all", *GROUP_STATUSES):
        raise GroupRequestError("Invalid group status filter.")
    filters["has_documents"] = values.get("has_documents", "all")
    if filters["has_documents"] not in ("all", "yes", "no"):
        raise GroupRequestError("Invalid documents filter.")
    filters["workspace_type"] = values.get("workspace_type", "all")
    if filters["workspace_type"] not in ("all", *WORKSPACE_TYPES):
        raise GroupRequestError("Invalid workspace type filter.")
    filters["case_status"] = values.get("case_status", "all")
    if filters["case_status"] not in ("all", *CASE_STATUSES):
        raise GroupRequestError("Invalid case status filter.")
    for key in ("members_min", "members_max"):
        raw = values.get(key)
        if raw in (None, ""):
            filters[key] = None
        elif isinstance(raw, bool) or not re.fullmatch(r"\d{1,7}", str(raw)):
            raise GroupRequestError("Member bounds must be non-negative whole numbers.")
        else:
            filters[key] = int(raw)
    if (filters["members_min"] is not None and filters["members_max"] is not None
            and filters["members_min"] > filters["members_max"]):
        raise GroupRequestError("Minimum members may not exceed maximum members.")
    for prefix in ("created", "activity", "opened"):
        for suffix in ("from", "to"):
            key = f"{prefix}_{suffix}"
            raw = values.get(key)
            if not raw:
                filters[key] = None
                continue
            if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                raise GroupRequestError("Date filters must use YYYY-MM-DD.")
            try:
                datetime.strptime(raw, "%Y-%m-%d")
            except ValueError as ex:
                raise GroupRequestError("Invalid calendar date.") from ex
            filters[key] = raw
        if filters[f"{prefix}_from"] and filters[f"{prefix}_to"]:
            if filters[f"{prefix}_from"] > filters[f"{prefix}_to"]:
                raise GroupRequestError("Date range start may not follow its end.")
    filters["sort"] = values.get("sort", "name")
    filters["direction"] = values.get("direction", "asc")
    if filters["sort"] not in GROUP_SORTS or filters["direction"] not in ("asc", "desc"):
        raise GroupRequestError("Invalid group sort or direction.")
    return filters


def _group_text(value):
    """Legacy documents can hold a non-string name or email; never let one break sorting."""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _group_object(value):
    return value if isinstance(value, dict) else {}


def _group_ids(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def group_members(group):
    """Project actual membership roles, including an owner omitted from legacy users.

    Malformed legacy entries are skipped so one bad document cannot fail the inventory.
    """
    owner = _group_object(group.get("owner"))
    raw_users = group.get("users")
    users = [user for user in raw_users if isinstance(user, dict)] if isinstance(raw_users, list) else []
    admins = _group_ids(group.get("admins"))
    managers = _group_ids(group.get("documentManagers"))
    owner_id = owner.get("id") if isinstance(owner.get("id"), str) else None
    if owner_id and not any(user.get("userId") == owner_id for user in users):
        users.append({"userId": owner_id, **{k: owner.get(k, "") for k in ("email", "displayName")}})
    members = {}
    for user in users:
        user_id = user.get("userId")
        if not isinstance(user_id, str) or not user_id:
            continue
        role = ("Owner" if user_id == owner_id else
                "Admin" if user_id in admins else
                "DocumentManager" if user_id in managers else "User")
        members[user_id] = {
            "id": user_id, "display_name": _group_text(user.get("displayName")),
            "email": _group_text(user.get("email")), "role": role,
        }
    return list(members.values())


def case_columns(group):
    """The case fields administrators filter by, or ``None`` for a group that isn't a legal workspace.

    Related cases, reference numbers and the administrator's extra fields stay with the members.
    """
    if not is_legal_workspace(group):
        return None
    details = stored_case_details(group)
    return {name: details[name] for name in CASE_ROW_FIELDS}


def group_row(group, documents, tokens, last_activity):
    owner = _group_object(group.get("owner"))
    metrics = _group_object(group.get("metrics"))
    return {
        "id": group["id"],
        "name": _group_text(group.get("name")),
        "description": _group_text(group.get("description")),
        "owner": {
            "id": owner.get("id") if isinstance(owner.get("id"), str) else None,
            "email": _group_text(owner.get("email")),
            "display_name": _group_text(owner.get("displayName") or owner.get("display_name")),
        },
        "status": group.get("status") if group.get("status") in GROUP_STATUSES else "active",
        "members": len(group_members(group)),
        "documents": documents,
        "tokens": tokens,
        "created_at": group.get("createdDate"),
        "last_activity": last_activity,
        "metrics_calculated_at": metrics.get("calculated_at"),
        "workspace_type": workspace_type(group),
        "case": case_columns(group),
    }


def load_group_inventory(groups_container, documents_container, activity_container):
    """Four batched queries, independent of row count. Fail rather than invent totals.

    The Python Cosmos SDK cannot run cross-partition GROUP BY, so the document, token and
    activity queries stream narrow projections and the totals are aggregated here.
    """
    groups = list(groups_container.query_items(
        query=("SELECT c.id, c.name, c.description, c.owner, c.users, c.admins, "
               "c.documentManagers, c.status, c.createdDate, c.metrics, "
               "c.workspace_type, c.case_details FROM c"),
        enable_cross_partition_query=True,
    ))
    documents = Counter(documents_container.query_items(
        query=("SELECT VALUE c.group_id FROM c "
               "WHERE c.type = 'document_metadata' AND IS_STRING(c.group_id)"),
        enable_cross_partition_query=True,
    ))
    tokens = defaultdict(int)
    for row in activity_container.query_items(
        query=("SELECT c.workspace_context.group_id AS group_id, c.usage.total_tokens AS tokens "
               "FROM c WHERE c.activity_type = 'token_usage' "
               "AND IS_STRING(c.workspace_context.group_id) AND IS_NUMBER(c.usage.total_tokens)"),
        enable_cross_partition_query=True,
    ):
        tokens[row["group_id"]] += row["tokens"]
    # The writers use three group locations. One coalesced expression avoids duplicate
    # records and includes admin CSV and approval events that use top-level group_id.
    group_expression = (
        "IIF(IS_STRING(c.group_id) AND c.group_id != '', c.group_id, "
        f"IIF(IS_STRING({NESTED_GROUP_ID}) AND {NESTED_GROUP_ID} != '', "
        f"{NESTED_GROUP_ID}, c.workspace_context.group_id))"
    )
    activity_times = {}
    for row in activity_container.query_items(
        query=(f"SELECT {group_expression} AS group_id, c.timestamp FROM c "
               f"WHERE IS_STRING({group_expression}) AND {group_expression} != '' "
               "AND IS_STRING(c.timestamp)"),
        enable_cross_partition_query=True,
    ):
        group_id, timestamp = row["group_id"], row["timestamp"]
        if timestamp > activity_times.get(group_id, ""):
            activity_times[group_id] = timestamp
    calculated_at = datetime.now(timezone.utc).isoformat()
    return {
        "rows": [group_row(group, documents.get(group["id"], 0), int(tokens.get(group["id"], 0)),
                           activity_times.get(group["id"])) for group in groups],
        "calculated_at": calculated_at,
    }


def filter_group_inventory(rows, filters):
    """Filter before sorting or paging; missing dates do not match a date window."""
    def matches(row):
        case = row.get("case") or {}
        searched = " ".join((
            row["name"], row["description"],
            *(case.get(name, "") for name in ("case_number", "case_title", "lead_investigator")),
        ))
        if filters["search"] and filters["search"] not in searched.casefold():
            return False
        if filters["workspace_type"] != "all" and row.get("workspace_type") != filters["workspace_type"]:
            return False
        if filters["case_status"] != "all" and case.get("status") != filters["case_status"]:
            return False
        if filters["case_type"] and case.get("case_type", "").casefold() != filters["case_type"]:
            return False
        if filters["status"] != "all" and row["status"] != filters["status"]:
            return False
        owner = row["owner"]
        if filters["owner"] and filters["owner"] not in (
            f"{owner['id'] or ''} {owner['email']} {owner['display_name']}".casefold()
        ):
            return False
        for key, comparator in (("members_min", lambda x, y: x < y), ("members_max", lambda x, y: x > y)):
            if filters[key] is not None and comparator(row["members"], filters[key]):
                return False
        if filters["has_documents"] == "yes" and row["documents"] == 0:
            return False
        if filters["has_documents"] == "no" and row["documents"] != 0:
            return False
        for prefix, value in (
            ("created", row.get("created_at")), ("activity", row.get("last_activity")), ("opened", case.get("opened_on")),
        ):
            date = str(value or "")[:10]
            if filters[f"{prefix}_from"] and (not date or date < filters[f"{prefix}_from"]):
                return False
            if filters[f"{prefix}_to"] and (not date or date > filters[f"{prefix}_to"]):
                return False
        return True

    selected = [row for row in rows if matches(row)]
    field = filters["sort"]
    def sort_value(row):
        if field in CASE_SORTS:
            value = (row.get("case") or {}).get(field) or None
        else:
            value = row["owner"]["display_name"] or row["owner"]["email"] if field == "owner" else row.get(field)
        return value.casefold() if isinstance(value, str) else value
    present = [row for row in selected if sort_value(row) is not None]
    missing = [row for row in selected if sort_value(row) is None]
    present.sort(key=lambda row: row["id"])
    present.sort(key=sort_value, reverse=filters["direction"] == "desc")
    missing.sort(key=lambda row: row["id"])
    return present + missing


def case_summary(rows):
    """What the legal workspaces list needs before it is filtered: how many there are, and the types in use."""
    cases = [row["case"] for row in rows if row.get("case")]
    return {
        "total": len(cases),
        "types": sorted({case["case_type"] for case in cases if case["case_type"]}, key=str.casefold),
    }


def validate_group_status_payload(data):
    if not isinstance(data, dict):
        raise GroupRequestError("A JSON object is required.")
    status = data.get("status")
    reason = data.get("reason", "")
    if status not in GROUP_STATUSES:
        raise GroupRequestError("Invalid group status.")
    if not isinstance(reason, str) or len(reason) > 2000:
        raise GroupRequestError("Reason must be text no longer than 2000 characters.")
    reason = reason.strip()
    if status in ("locked", "inactive") and not reason:
        raise GroupRequestError("A reason is required for locked or inactive status.")
    return status, reason


def select_group_bulk_ids(data, inventory_loader):
    """Resolve exclusions and cap the complete population before any mutation."""
    if ("group_ids" in data) == ("filter" in data):
        raise GroupRequestError("Provide either group_ids or a filter selection.")
    if "group_ids" in data:
        ids = data["group_ids"]
        if not isinstance(ids, list) or len(ids) > GROUP_BULK_LIMIT:
            raise GroupRequestError("Bulk actions are limited to 500 groups.")
        ids = list(dict.fromkeys(validate_group_id(value) for value in ids))
    else:
        values = data["filter"]
        exclusions = data.get("exclude_ids", [])
        if not isinstance(values, dict) or set(values) - GROUP_FILTER_KEYS:
            raise GroupRequestError("Invalid group selection filters.")
        if not isinstance(exclusions, list) or len(exclusions) > GROUP_BULK_LIMIT:
            raise GroupRequestError("Invalid exclusion list.")
        excluded = {validate_group_id(value) for value in exclusions}
        filters = parse_group_filters(values)
        ids = [row["id"] for row in filter_group_inventory(inventory_loader()["rows"], filters)
               if row["id"] not in excluded]
    if not ids:
        raise GroupRequestError("Select at least one group.")
    if len(ids) > GROUP_BULK_LIMIT:
        raise GroupRequestError("Bulk actions are limited to 500 groups.")
    return ids
