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


def directory_row_fields():
    return "c.id, c.name, c.description, c.users"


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
