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


def stored_view_member(view, user_id):
    return next(
        (
            entry
            for entry in view["users"]
            if entry["userId"] == user_id
        ),
        None,
    )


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


def classic_admins_for_details(group):
    return list(group.get("admins") or [])


def classic_document_managers_for_details(group):
    return list(group.get("documentManagers") or [])


def classic_has_stored_role(group, user_id):
    users = [
        entry for entry in group.get("users") or []
        if isinstance(entry, dict) and "userId" in entry
    ]
    return bool(stored_role({**group, "users": users}, user_id))


def classic_pending_entries(group):
    return group.get("pendingUsers", [])


def classic_append_pending(group, entry):
    group["pendingUsers"] = [*(group.get("pendingUsers") or []), entry]
    return group


def classic_append_stored_member(group, entry):
    group["users"].append(entry)
    return group


def classic_clear_stored_elevated_roles(group, user_id):
    changed = False
    if user_id in group.get("admins", []):
        group["admins"].remove(user_id)
        changed = True
    if user_id in group.get("documentManagers", []):
        group["documentManagers"].remove(user_id)
        changed = True
    return changed


def classic_remove_stored_member(group, user_id):
    removed_member = None
    updated_users = []
    for entry in group["users"]:
        if entry["userId"] == user_id:
            removed_member = entry
            continue
        updated_users.append(entry)
    changed = removed_member is not None
    group["users"] = updated_users
    changed = classic_clear_stored_elevated_roles(group, user_id) or changed
    return removed_member, changed


def classic_member_details(group, user_id):
    for entry in group.get("users", []):
        if entry.get("userId") == user_id:
            return entry.get("displayName", "Unknown"), entry.get("email", "unknown")
    return "Unknown", "unknown"


def classic_set_stored_role(group, user_id, role):
    classic_clear_stored_elevated_roles(group, user_id)
    if role == "Admin":
        group["admins"].append(user_id)
    elif role == "DocumentManager":
        group["documentManagers"].append(user_id)
    return group


def classic_member_rows(group, search="", role_filter=""):
    results = []
    for entry in group.get("users") or []:
        user_id = entry.get("userId") if isinstance(entry, dict) else None
        if not user_id:
            continue
        user_role = (
            "Owner" if user_id == group["owner"]["id"] else
            "Admin" if user_id in group.get("admins", []) else
            "DocumentManager" if user_id in group.get("documentManagers", []) else
            "User"
        )

        if role_filter and role_filter != user_role:
            continue

        display_name = str(entry.get("displayName") or "").lower()
        email = str(entry.get("email") or "").lower()
        if search and (search not in display_name and search not in email):
            continue

        results.append({
            "userId": user_id,
            "displayName": entry.get("displayName", ""),
            "email": entry.get("email", ""),
            "role": user_role,
        })
    return results


def classic_find_stored_member(group, user_id):
    for entry in group["users"]:
        if entry["userId"] == user_id:
            return entry
    return None


def classic_has_stored_admin(group, user_id):
    return user_id in (group.get("admins", []))


# WP 1.5b: Control Center group-route compatibility helpers.
def control_center_route_membership_field(group, key):
    return group.get(key, [])


def control_center_route_user_groups_query():
    return (
        "SELECT c.id, c.name, c.owner, c.admins, c.documentManagers, c.users "
        "FROM c WHERE c.owner.id = @user_id "
        "OR ARRAY_CONTAINS(c.admins, @user_id) "
        "OR ARRAY_CONTAINS(c.documentManagers, @user_id) "
        "OR EXISTS (SELECT VALUE member FROM member IN c.users WHERE member.userId = @user_id)"
    )


def control_center_route_user_group_role(group, user_id):
    if (group.get("owner") or {}).get("id") == user_id:
        return "Owner"
    if user_id in (group.get("admins") or []):
        return "Admin"
    if user_id in (group.get("documentManagers") or []):
        return "DocumentManager"
    return "User"


def control_center_route_transfer_members(group):
    members = []
    for member in group.get("users", []):
        if member.get("userId") == group.get("owner", {}).get("id"):
            continue
        members.append({
            "userId": member.get("userId"),
            "email": member.get("email", "No email"),
            "displayName": member.get("displayName", "Unknown User"),
        })
    return members


def control_center_route_find_group_member(group, user_id):
    for member in group.get("users", []):
        if member.get("userId") == user_id:
            return member
    return None


def control_center_route_add_group_member(
    group,
    user_id,
    email,
    display_name,
    role,
):
    if any(member.get("userId") == user_id for member in group.get("users", [])):
        return False

    group.setdefault("users", []).append({
        "userId": user_id,
        "email": email,
        "displayName": display_name,
    })

    if role == "admin":
        if user_id not in group.get("admins", []):
            group.setdefault("admins", []).append(user_id)
    elif role == "document_manager":
        if user_id not in group.get("documentManagers", []):
            group.setdefault("documentManagers", []).append(user_id)
    return True


def control_center_route_remove_group_special_roles(group, user_id):
    if user_id in group.get("admins", []):
        group["admins"].remove(user_id)
    if user_id in group.get("documentManagers", []):
        group["documentManagers"].remove(user_id)
    return group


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


# WP 1.8: security-review compatibility helpers.


def audience_membership_snapshot(group):
    return {
        key: group.get(key)
        for key in ("owner", "admins", "documentManagers", "users")
    }


def conversation_cache_member_entries(group):
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    yield owner
    for collection_name in ("admins", "documentManagers", "users"):
        for member in group.get(collection_name, []) or []:
            yield member


def content_screening_reviewer_candidates(group):
    owner = group.get("owner") or {}
    candidates = [owner.get("id")] if isinstance(owner, dict) else []
    for field in ("admins", "documentManagers"):
        for member in group.get(field) or []:
            candidates.append(
                member.get("userId") if isinstance(member, dict) else member
            )
    return candidates
