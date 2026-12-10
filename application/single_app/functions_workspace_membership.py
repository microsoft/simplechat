# functions_workspace_membership.py

from collaboration_models import normalize_collaboration_user


def _list_field(group, key):
    value = group.get(key)
    return value if isinstance(value, list) else []


def _string_ids(values):
    return [value for value in values if isinstance(value, str)] if isinstance(values, list) else []


def stored_owner(group):
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    owner_id = owner.get("id") if isinstance(owner.get("id"), str) and owner.get("id") else None
    return {
        "id": owner_id,
        "displayName": owner.get("displayName"),
        "email": owner.get("email"),
    }


def stored_membership_view(group):
    users, seen = [], set()
    for entry in _list_field(group, "users"):
        user_id = entry.get("userId") if isinstance(entry, dict) else None
        if isinstance(user_id, str) and user_id and user_id not in seen:
            seen.add(user_id)
            users.append(entry)
    return {
        "owner": stored_owner(group),
        "admins": stored_admin_ids(group),
        "documentManagers": stored_document_manager_ids(group),
        "users": users,
    }


def stored_member_entries(group):
    users, seen = [], set()
    for entry in _list_field(group, "users"):
        user_id = entry.get("userId") if isinstance(entry, dict) else None
        if isinstance(user_id, str) and user_id and user_id not in seen:
            seen.add(user_id)
            users.append(entry)

    owner = stored_owner(group)
    if owner["id"] and not any(entry["userId"] == owner["id"] for entry in users):
        users.append({
            "userId": owner["id"],
            "displayName": owner["displayName"],
            "email": owner["email"],
        })
    return users


def stored_admin_ids(group):
    return _string_ids(group.get("admins"))


def stored_document_manager_ids(group):
    return _string_ids(group.get("documentManagers"))


def stored_pending_entries(group):
    return _list_field(group, "pendingUsers")


def new_group_membership(owner):
    return {
        "owner": {
            "id": owner["id"],
            "email": owner["email"],
            "displayName": owner["displayName"],
        },
        "admins": [],
        "documentManagers": [],
        "users": [{
            "userId": owner["id"],
            "email": owner["email"],
            "displayName": owner["displayName"],
        }],
        "pendingUsers": [],
    }


def stored_role(group, user_id):
    if not group:
        return None

    if group.get("owner", {}).get("id") == user_id:
        return "Owner"
    if user_id in group.get("admins", []):
        return "Admin"
    if user_id in group.get("documentManagers", []):
        return "DocumentManager"

    for entry in group.get("users", []):
        if entry["userId"] == user_id:
            return "User"
    return None


def is_stored_member(group, user_id):
    if group.get("owner", {}).get("id") == user_id:
        return True

    for entry in group.get("users", []):
        if entry["userId"] == user_id:
            return True
    return False


def stored_member_count(group):
    return len(group.get("users") or [])


def manager_ids(group):
    group = group or {}
    candidates = [
        (group.get("owner") or {}).get("id"),
        *(group.get("admins") or []),
        *(group.get("documentManagers") or []),
    ]
    return sorted({
        user_id for user_id in candidates
        if isinstance(user_id, str) and user_id
        and stored_role(group, user_id) in {"Owner", "Admin", "DocumentManager"}
    })


def member_summaries(group):
    if not isinstance(group, dict):
        return []
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    raw_members = [
        {
            "userId": owner.get("id"),
            "displayName": owner.get("displayName"),
            "email": owner.get("email"),
        },
        *(group.get("users") or []),
    ]
    members = {}
    for raw_member in raw_members:
        summary = normalize_collaboration_user(raw_member)
        if summary:
            members.setdefault(summary["user_id"], summary)
    return list(members.values())


def notification_recipient_ids(group):
    recipient_ids = set()
    owner_user_id = str(((group or {}).get("owner") or {}).get("id") or "").strip()
    if owner_user_id:
        recipient_ids.add(owner_user_id)

    for member in list((group or {}).get("users", []) or []):
        member_user_id = str(member.get("userId") or "").strip()
        if member_user_id:
            recipient_ids.add(member_user_id)

    return sorted(recipient_ids)


def user_groups_query():
    return """
        SELECT *
        FROM c
        WHERE EXISTS (
            SELECT VALUE x
            FROM x IN c.users
            WHERE x.userId = @user_id
        )
    """


def user_groups_search_query():
    return """
        SELECT *
        FROM c
        WHERE EXISTS (
            SELECT VALUE u
            FROM u IN c.users
            WHERE u.userId = @user_id
        )
    """


def group_directory_query(type_filter):
    return (
        "SELECT c.id, c.name, c.description, "
        "c.owner.id AS ownerId, c.owner.displayName AS ownerDisplayName, "
        "c.heroColor, c.logoVersion, "
        "(IS_STRING(c.logoBase64) AND LENGTH(TRIM(c.logoBase64)) > 0) AS logoPresent, "
        "ARRAY_LENGTH(c.users) AS memberCount, "
        "ARRAY(SELECT VALUE u FROM u IN c.users WHERE u.userId = @user_id) AS callerUsers, "
        "ARRAY(SELECT VALUE a FROM a IN c.admins WHERE a = @user_id) AS callerAdmins, "
        "ARRAY(SELECT VALUE m FROM m IN c.documentManagers WHERE m = @user_id) AS callerDocumentManagers, "
        "ARRAY(SELECT VALUE p FROM p IN c.pendingUsers WHERE p.userId = @user_id) AS callerPendingUsers "
        f"FROM c WHERE {type_filter}"
    )


def directory_row_fields():
    return "c.id, c.name, c.description, c.users"


def _caller_entries(entries, user_id):
    if not isinstance(entries, list):
        return []
    return [
        entry for entry in entries
        if isinstance(entry, dict) and entry.get("userId") == user_id
    ]


def _caller_ids(entries, user_id):
    if not isinstance(entries, list):
        return []
    return [
        entry for entry in entries
        if isinstance(entry, str) and entry == user_id
    ]


def group_directory_membership(group, user_id):
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    users = group.get("users")
    return {
        "ownerId": owner.get("id"),
        "ownerDisplayName": owner.get("displayName"),
        "memberCount": len(users) if isinstance(users, list) else None,
        "callerUsers": _caller_entries(users, user_id),
        "callerAdmins": _caller_ids(group.get("admins"), user_id),
        "callerDocumentManagers": _caller_ids(group.get("documentManagers"), user_id),
        "callerPendingUsers": _caller_entries(group.get("pendingUsers"), user_id),
    }


def group_directory_caller_view(record, user_id):
    return {
        "owner": {"id": record.get("ownerId")},
        "admins": _caller_ids(record.get("callerAdmins"), user_id),
        "documentManagers": _caller_ids(record.get("callerDocumentManagers"), user_id),
        "users": _caller_entries(record.get("callerUsers"), user_id),
        "pendingUsers": _caller_entries(record.get("callerPendingUsers"), user_id),
    }


def has_stored_pending_request(group, user_id):
    return any(_is_member_entry(entry, user_id) for entry in stored_pending_entries(group))


def is_member_entry(entry, user_id):
    return _is_member_entry(entry, user_id)


def _remove_id(group, key, user_id):
    values = group.get(key)
    if isinstance(values, list) and user_id in values:
        group[key] = [value for value in values if value != user_id]


def _append_id(group, key, user_id):
    values = _list_field(group, key)
    if user_id not in values:
        group[key] = [*values, user_id]


def _is_member_entry(entry, user_id):
    return isinstance(entry, dict) and entry.get("userId") == user_id


def add_stored_member(group, entry):
    group["users"] = [*_list_field(group, "users"), dict(entry)]
    return group


def remove_stored_member(group, user_id):
    users = _list_field(group, "users")
    removed = [entry for entry in users if _is_member_entry(entry, user_id)]
    if removed:
        group["users"] = [entry for entry in users if not _is_member_entry(entry, user_id)]
    _remove_id(group, "admins", user_id)
    _remove_id(group, "documentManagers", user_id)
    return group


def set_stored_role(group, user_id, role):
    _remove_id(group, "admins", user_id)
    _remove_id(group, "documentManagers", user_id)
    if role == "Admin":
        _append_id(group, "admins", user_id)
    elif role == "DocumentManager":
        _append_id(group, "documentManagers", user_id)
    return group


def set_owner(group, owner):
    group["owner"] = dict(owner)
    return group


def append_pending(group, entry):
    group["pendingUsers"] = [*_list_field(group, "pendingUsers"), dict(entry)]
    return group


def remove_pending(group, user_id):
    pending = _list_field(group, "pendingUsers")
    if any(_is_member_entry(entry, user_id) for entry in pending):
        group["pendingUsers"] = [
            entry for entry in pending if not _is_member_entry(entry, user_id)
        ]
    return group


def _control_center_member_text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def control_center_group_members(group):
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    users = [
        entry
        for entry in _list_field(group, "users")
        if isinstance(entry, dict)
    ]
    admins = _string_ids(group.get("admins"))
    managers = _string_ids(group.get("documentManagers"))
    owner_id = owner.get("id") if isinstance(owner.get("id"), str) else None
    if owner_id and not any(entry.get("userId") == owner_id for entry in users):
        users.append({
            "userId": owner_id,
            **{
                key: owner.get(key, "")
                for key in ("email", "displayName")
            },
        })

    members = {}
    for entry in users:
        user_id = entry.get("userId")
        if not isinstance(user_id, str) or not user_id:
            continue
        role = (
            "Owner" if user_id == owner_id else
            "Admin" if user_id in admins else
            "DocumentManager" if user_id in managers else
            "User"
        )
        members[user_id] = {
            "id": user_id,
            "display_name": _control_center_member_text(entry.get("displayName")),
            "email": _control_center_member_text(entry.get("email")),
            "role": role,
        }
    return list(members.values())


def control_center_group_inventory_query():
    return (
        "SELECT c.id, c.name, c.description, c.owner, c.users, c.admins, "
        "c.documentManagers, c.status, c.createdDate, c.metrics FROM c"
    )


# WP 1.6: remaining readers


def add_stored_member_with_role(group, member, role, user_id):
    group.setdefault("users", []).append(dict(member))
    if role == "admin":
        if user_id not in group.get("admins", []):
            group.setdefault("admins", []).append(user_id)
    elif role == "document_manager":
        if user_id not in group.get("documentManagers", []):
            group.setdefault("documentManagers", []).append(user_id)

    pending_users = group.get("pendingUsers")
    if isinstance(pending_users, list):
        group["pendingUsers"] = [
            entry
            for entry in pending_users
            if not (isinstance(entry, dict) and entry.get("userId") == user_id)
        ]
    return group


def ordered_manager_ids(group):
    approver_ids = []
    owner_user_id = str((group.get("owner") or {}).get("id") or "").strip()
    if owner_user_id:
        approver_ids.append(owner_user_id)
    candidates = list(group.get("admins", []) or []) + list(
        group.get("documentManagers", []) or []
    )
    for candidate_id in candidates:
        normalized_candidate_id = str(candidate_id or "").strip()
        if normalized_candidate_id and normalized_candidate_id not in approver_ids:
            approver_ids.append(normalized_candidate_id)
    return approver_ids


def group_member_lookup(group):
    member_lookup = {}
    if not isinstance(group, dict):
        return member_lookup

    owner = group.get("owner", {}) if isinstance(group.get("owner"), dict) else {}
    owner_summary = normalize_collaboration_user({
        "userId": owner.get("id"),
        "displayName": owner.get("displayName"),
        "email": owner.get("email"),
    })
    if owner_summary:
        member_lookup[owner_summary["user_id"]] = owner_summary

    for raw_member in list(group.get("users", []) or []):
        member_summary = normalize_collaboration_user(raw_member)
        if not member_summary:
            continue
        member_lookup[member_summary["user_id"]] = member_summary
    return member_lookup


def group_member_display_names(group):
    names = {}
    for entry in group.get("users") or []:
        if isinstance(entry, dict) and isinstance(entry.get("userId"), str) and entry["userId"]:
            display_name = entry.get("displayName")
            names[entry["userId"]] = display_name if isinstance(display_name, str) else ""
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    if isinstance(owner.get("id"), str) and owner["id"]:
        display_name = owner.get("displayName")
        names[owner["id"]] = (
            display_name
            if isinstance(display_name, str)
            else names.get(owner["id"], "")
        )
    return names


def stored_member_count_if_list(group):
    users = group.get("users")
    return len(users) if isinstance(users, list) else 0


def workflow_member_entries(group):
    return [
        group.get("owner") or {},
        *(group.get("admins") or []),
        *(group.get("documentManagers") or []),
        *(group.get("users") or []),
    ]


def owner_and_member_entries(group):
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    if owner:
        yield owner
    yield from group.get("users", [])


def owner_and_admin_ids(group):
    return [(group.get("owner") or {}).get("id"), *(group.get("admins") or [])]
