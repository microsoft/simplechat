#!/usr/bin/env python3
# test_workspace_membership_module.py

"""
Functional test for the workspace membership module.
Version: 1.0.157
Implemented in: 1.0.148

This test ensures that the membership module preserves the current group
membership reads, writes and Cosmos query text before behavior changes are made.
"""

import copy
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from collaboration_models import normalize_collaboration_user
from test_support.agent_delegation import APP_ROOT, execute_functions
from test_support.m365 import CosmosContainer


MEMBERSHIP_MODULE_PATH = APP_ROOT / "functions_workspace_membership.py"

EXPECTED_USER_GROUPS_QUERY = """
        SELECT *
        FROM c
        WHERE EXISTS (
            SELECT VALUE x
            FROM x IN c.users
            WHERE x.userId = @user_id
        )
    """

EXPECTED_USER_GROUPS_SEARCH_QUERY = """
        SELECT *
        FROM c
        WHERE EXISTS (
            SELECT VALUE u
            FROM u IN c.users
            WHERE u.userId = @user_id
        )
    """

EXPECTED_GROUPS_BY_IDS_QUERY = """
        SELECT c.id, c.name, c.description, c.users
        FROM c
        WHERE (c.type = 'group' OR NOT IS_DEFINED(c.type)) AND ARRAY_CONTAINS(@ids, c.id)
    """

EXPECTED_ADMIN_DIRECTORY_QUERY = """
        SELECT c.id, c.name, c.description, c.users
        FROM c
        WHERE (c.type = 'group' OR NOT IS_DEFINED(c.type))
        OFFSET 0 LIMIT @limit
    """


class QueryCapture:
    def __init__(self):
        self.query = None

    def query_items(self, *, query, **_kwargs):
        self.query = query
        return []


def _membership_implementation():
    app_root = str(Path(APP_ROOT))
    if app_root not in sys.path:
        sys.path.insert(0, app_root)
    spec = importlib.util.spec_from_file_location(
        "_tested_functions_workspace_membership",
        MEMBERSHIP_MODULE_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _legacy_group_role(group, user_id):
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


def _legacy_is_member_entry(entry, user_id):
    return isinstance(entry, dict) and entry.get("userId") == user_id


def _legacy_string_ids(values):
    return [value for value in values if isinstance(value, str)] if isinstance(values, list) else []


def _legacy_list_field(group, key):
    value = group.get(key)
    return value if isinstance(value, list) else []


def _legacy_group_view(group):
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    owner_id = owner.get("id") if isinstance(owner.get("id"), str) and owner.get("id") else None
    users, seen = [], set()
    for entry in _legacy_list_field(group, "users"):
        user_id = entry.get("userId") if isinstance(entry, dict) else None
        if isinstance(user_id, str) and user_id and user_id not in seen:
            seen.add(user_id)
            users.append(entry)
    return {
        "owner": {
            "id": owner_id,
            "displayName": owner.get("displayName"),
            "email": owner.get("email"),
        },
        "admins": _legacy_string_ids(group.get("admins")),
        "documentManagers": _legacy_string_ids(group.get("documentManagers")),
        "users": users,
    }


def _legacy_role_of(view, user_id):
    return _legacy_group_role(view, user_id) if user_id else None


def _legacy_member_entries(view):
    entries = list(view["users"])
    owner_id = view["owner"]["id"]
    if owner_id and not any(entry["userId"] == owner_id for entry in entries):
        entries.append({
            "userId": owner_id,
            "displayName": view["owner"]["displayName"],
            "email": view["owner"]["email"],
        })
    return entries


def _legacy_transfer_target(view, user_id):
    return next(
        (
            entry
            for entry in view["users"]
            if entry["userId"] == user_id
        ),
        None,
    )


def _legacy_transfer_has_previous_owner(view, user_id):
    return any(entry["userId"] == user_id for entry in view["users"])


def _legacy_remove_id(group, key, user_id):
    values = group.get(key)
    if isinstance(values, list) and user_id in values:
        group[key] = [value for value in values if value != user_id]


def _legacy_append_id(group, key, user_id):
    values = _legacy_list_field(group, key)
    if user_id not in values:
        group[key] = [*values, user_id]


def _legacy_pending_entries(group):
    return _legacy_list_field(group, "pendingUsers")


def _legacy_clear_pending(group, user_id):
    pending = _legacy_pending_entries(group)
    if any(_legacy_is_member_entry(entry, user_id) for entry in pending):
        group["pendingUsers"] = [
            entry
            for entry in pending
            if not _legacy_is_member_entry(entry, user_id)
        ]


def _legacy_native_membership():
    return SimpleNamespace(
        _is_member_entry=_legacy_is_member_entry,
        _string_ids=_legacy_string_ids,
        _list_field=_legacy_list_field,
        _group_view=_legacy_group_view,
        _role_of=_legacy_role_of,
        _member_entries=_legacy_member_entries,
        _remove_id=_legacy_remove_id,
        _append_id=_legacy_append_id,
        _pending_entries=_legacy_pending_entries,
        _clear_pending=_legacy_clear_pending,
    )


def _legacy_classic_admins_for_details(group):
    return list(group.get("admins") or [])


def _legacy_classic_document_managers_for_details(group):
    return list(group.get("documentManagers") or [])


def _legacy_classic_has_stored_role(group, user_id):
    users = [
        entry for entry in group.get("users") or []
        if isinstance(entry, dict) and "userId" in entry
    ]
    return bool(_legacy_group_role({**group, "users": users}, user_id))


def _legacy_classic_pending_entries(group):
    return group.get("pendingUsers", [])


def _legacy_classic_append_pending(group, entry):
    group["pendingUsers"] = [*(group.get("pendingUsers") or []), entry]
    return group


def _legacy_classic_append_stored_member(group, entry):
    group["users"].append(entry)
    return group


def _legacy_classic_clear_stored_elevated_roles(group, user_id):
    changed = False
    if user_id in group.get("admins", []):
        group["admins"].remove(user_id)
        changed = True
    if user_id in group.get("documentManagers", []):
        group["documentManagers"].remove(user_id)
        changed = True
    return changed


def _legacy_classic_remove_stored_member(group, user_id):
    removed_member = None
    updated_users = []
    for entry in group["users"]:
        if entry["userId"] == user_id:
            removed_member = entry
            continue
        updated_users.append(entry)
    changed = removed_member is not None
    group["users"] = updated_users
    changed = _legacy_classic_clear_stored_elevated_roles(group, user_id) or changed
    return removed_member, changed


def _legacy_classic_member_details(group, user_id):
    for entry in group.get("users", []):
        if entry.get("userId") == user_id:
            return entry.get("displayName", "Unknown"), entry.get("email", "unknown")
    return "Unknown", "unknown"


def _legacy_classic_set_stored_role(group, user_id, role):
    _legacy_classic_clear_stored_elevated_roles(group, user_id)
    if role == "Admin":
        group["admins"].append(user_id)
    elif role == "DocumentManager":
        group["documentManagers"].append(user_id)
    return group


def _legacy_classic_member_rows(group, search="", role_filter=""):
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


def _legacy_classic_find_stored_member(group, user_id):
    for entry in group["users"]:
        if entry["userId"] == user_id:
            return entry
    return None


def _legacy_classic_has_stored_admin(group, user_id):
    return user_id in (group.get("admins", []))


@pytest.fixture(scope="module")
def membership():
    return _membership_implementation()


@pytest.fixture(scope="module")
def legacy_native_membership():
    return _legacy_native_membership()


def group_document():
    return {
        "owner": {
            "id": "owner-1",
            "displayName": "Olive Owner",
            "email": "olive.owner@example.test",
        },
        "admins": ["admin-1"],
        "documentManagers": ["manager-1"],
        "users": [
            {
                "userId": "owner-1",
                "displayName": "Olive Owner",
                "email": "olive.owner@example.test",
            },
            {
                "userId": "admin-1",
                "displayName": "Adam Admin",
                "email": "adam.admin@example.test",
            },
            {
                "userId": "manager-1",
                "displayName": "Mia Manager",
                "email": "mia.manager@example.test",
            },
            {
                "userId": "member-1",
                "displayName": "Max Member",
                "email": "max.member@example.test",
            },
        ],
        "pendingUsers": [
            {
                "userId": "applicant-1",
                "displayName": "Ana Applicant",
                "email": "ana.applicant@example.test",
            }
        ],
    }


def read_cases():
    normal = group_document()

    owner_missing = group_document()
    owner_missing["users"] = owner_missing["users"][1:]

    malformed = group_document()
    malformed["admins"] = ["admin-1", 7, {"userId": "not-a-string-id"}]
    malformed["documentManagers"] = ["manager-1", None]
    malformed["users"] = [
        {
            "userId": "member-1",
            "displayName": "First Member",
            "email": "first@example.test",
        },
        {
            "userId": "member-1",
            "displayName": "Duplicate Member",
            "email": "duplicate@example.test",
        },
        {"displayName": "Missing ID", "email": "missing@example.test"},
        {"userId": 8},
        {"userId": ""},
        None,
    ]
    malformed["pendingUsers"] = [
        {"userId": "applicant-1", "displayName": "Ana Applicant", "email": "ana@example.test"},
        {"email": "missing@example.test"},
        None,
    ]

    return [
        pytest.param(
            normal,
            {
                "owner": normal["owner"],
                "members": normal["users"],
                "admins": ["admin-1"],
                "managers": ["manager-1"],
                "pending": normal["pendingUsers"],
                "roles": {
                    "owner-1": "Owner",
                    "admin-1": "Admin",
                    "manager-1": "DocumentManager",
                    "member-1": "User",
                    "outsider-1": None,
                },
                "member_flags": {
                    "owner-1": True,
                    "admin-1": True,
                    "manager-1": True,
                    "member-1": True,
                    "outsider-1": False,
                },
                "count": 4,
                "manager_ids": ["admin-1", "manager-1", "owner-1"],
                "summaries": [
                    {"user_id": "owner-1", "display_name": "Olive Owner", "email": "olive.owner@example.test"},
                    {"user_id": "admin-1", "display_name": "Adam Admin", "email": "adam.admin@example.test"},
                    {"user_id": "manager-1", "display_name": "Mia Manager", "email": "mia.manager@example.test"},
                    {"user_id": "member-1", "display_name": "Max Member", "email": "max.member@example.test"},
                ],
                "recipients": ["admin-1", "manager-1", "member-1", "owner-1"],
            },
            id="normal",
        ),
        pytest.param(
            owner_missing,
            {
                "owner": owner_missing["owner"],
                "members": [
                    *owner_missing["users"],
                    {
                        "userId": "owner-1",
                        "displayName": "Olive Owner",
                        "email": "olive.owner@example.test",
                    },
                ],
                "admins": ["admin-1"],
                "managers": ["manager-1"],
                "pending": owner_missing["pendingUsers"],
                "roles": {
                    "owner-1": "Owner",
                    "admin-1": "Admin",
                    "manager-1": "DocumentManager",
                    "member-1": "User",
                },
                "member_flags": {
                    "owner-1": True,
                    "admin-1": True,
                    "manager-1": True,
                    "member-1": True,
                },
                "count": 3,
                "manager_ids": ["admin-1", "manager-1", "owner-1"],
                "summaries": [
                    {"user_id": "owner-1", "display_name": "Olive Owner", "email": "olive.owner@example.test"},
                    {"user_id": "admin-1", "display_name": "Adam Admin", "email": "adam.admin@example.test"},
                    {"user_id": "manager-1", "display_name": "Mia Manager", "email": "mia.manager@example.test"},
                    {"user_id": "member-1", "display_name": "Max Member", "email": "max.member@example.test"},
                ],
                "recipients": ["admin-1", "manager-1", "member-1", "owner-1"],
            },
            id="owner-missing-from-users",
        ),
        pytest.param(
            malformed,
            {
                "owner": malformed["owner"],
                "members": [
                    {
                        "userId": "member-1",
                        "displayName": "First Member",
                        "email": "first@example.test",
                    },
                    {
                        "userId": "owner-1",
                        "displayName": "Olive Owner",
                        "email": "olive.owner@example.test",
                    },
                ],
                "admins": ["admin-1"],
                "managers": ["manager-1"],
                "pending": malformed["pendingUsers"],
                "roles": {
                    "owner-1": "Owner",
                    "admin-1": "Admin",
                    "manager-1": "DocumentManager",
                    "member-1": "User",
                },
                "member_flags": {
                    "owner-1": True,
                    "member-1": True,
                    "admin-1": KeyError,
                    "manager-1": KeyError,
                    "outsider-1": KeyError,
                },
                "count": 6,
                "manager_ids": ["admin-1", "manager-1", "owner-1"],
                "summaries": [
                    {"user_id": "owner-1", "display_name": "Olive Owner", "email": "olive.owner@example.test"},
                    {"user_id": "member-1", "display_name": "First Member", "email": "first@example.test"},
                    {"user_id": "8", "display_name": "Unknown User", "email": ""},
                ],
                "recipients": AttributeError,
            },
            id="duplicates-and-malformed-entries",
        ),
        pytest.param(
            {},
            {
                "owner": {"id": None, "displayName": None, "email": None},
                "members": [],
                "admins": [],
                "managers": [],
                "pending": [],
                "roles": {},
                "member_flags": {},
                "count": 0,
                "manager_ids": [],
                "summaries": [],
                "recipients": [],
            },
            id="empty-document",
        ),
    ]


def native_membership_parity_cases():
    owner_missing = group_document()
    owner_missing["users"] = owner_missing["users"][1:]

    malformed = group_document()
    malformed["admins"] = ["admin-1", 7, {"userId": "not-a-string-id"}]
    malformed["documentManagers"] = ["manager-1", None]
    malformed["users"] = [
        {
            "userId": "member-1",
            "displayName": "First Member",
            "email": "first@example.test",
        },
        {
            "userId": "member-1",
            "displayName": "Duplicate Member",
            "email": "duplicate@example.test",
        },
        {"displayName": "Missing ID", "email": "missing@example.test"},
        {"userId": 8},
        {"userId": ""},
        None,
    ]
    malformed["pendingUsers"] = [
        {"userId": "member-1", "displayName": "Member request"},
        {"userId": "applicant-1", "displayName": "Ana Applicant"},
        {"userId": "applicant-1", "displayName": "Duplicate Applicant"},
        {"email": "missing@example.test"},
        None,
    ]

    return [
        pytest.param(owner_missing, id="owner-missing-from-users"),
        pytest.param(malformed, id="duplicates-and-malformed-entries"),
        pytest.param({}, id="empty-document"),
    ]


def classic_membership_parity_cases():
    duplicates = group_document()
    duplicates["admins"] = ["admin-1", "admin-1", "member-1"]
    duplicates["documentManagers"] = ["manager-1", "member-1", "manager-1"]
    duplicates["users"].extend([
        copy.deepcopy(duplicates["users"][3]),
        {"displayName": "Missing ID"},
        None,
    ])
    duplicates["pendingUsers"] = [
        {"userId": "applicant-1", "displayName": "Ana Applicant"},
        {"userId": "applicant-1", "displayName": "Duplicate Applicant"},
        {"displayName": "Missing ID"},
        None,
    ]

    null_fields = group_document()
    null_fields.update({
        "admins": None,
        "documentManagers": None,
        "pendingUsers": None,
    })

    return [
        pytest.param(group_document(), id="normal"),
        pytest.param(duplicates, id="duplicates-and-malformed-entries"),
        pytest.param(null_fields, id="null-role-and-pending-fields"),
        pytest.param({}, id="missing-fields"),
    ]


def _classic_call_outcome(call):
    try:
        return "result", call()
    except Exception as error:  # noqa: BLE001 - parity records the legacy exception type
        return "exception", type(error), str(error)


@pytest.mark.parametrize("group", classic_membership_parity_cases())
def test_classic_route_reads_match_the_frozen_legacy_contract(membership, group):
    reads = (
        (_legacy_classic_admins_for_details, membership.classic_admins_for_details, ()),
        (
            _legacy_classic_document_managers_for_details,
            membership.classic_document_managers_for_details,
            (),
        ),
        (_legacy_classic_has_stored_role, membership.classic_has_stored_role, ("member-1",)),
        (_legacy_classic_has_stored_role, membership.classic_has_stored_role, ("outsider-1",)),
        (_legacy_classic_pending_entries, membership.classic_pending_entries, ()),
        (_legacy_classic_member_details, membership.classic_member_details, ("member-1",)),
        (_legacy_classic_member_rows, membership.classic_member_rows, ("max", "")),
        (_legacy_classic_member_rows, membership.classic_member_rows, ("", "Admin")),
        (_legacy_classic_find_stored_member, membership.classic_find_stored_member, ("member-1",)),
        (_legacy_classic_has_stored_admin, membership.classic_has_stored_admin, ("admin-1",)),
    )

    for legacy, current, arguments in reads:
        legacy_group = copy.deepcopy(group)
        current_group = copy.deepcopy(group)
        assert _classic_call_outcome(lambda: legacy(legacy_group, *arguments)) == (
            _classic_call_outcome(lambda: current(current_group, *arguments))
        )


@pytest.mark.parametrize("group", classic_membership_parity_cases())
def test_classic_route_mutations_match_the_frozen_legacy_contract(membership, group):
    mutations = (
        (
            _legacy_classic_append_pending,
            membership.classic_append_pending,
            ({"userId": "new-applicant", "displayName": "New Applicant"},),
        ),
        (
            _legacy_classic_append_stored_member,
            membership.classic_append_stored_member,
            ({"userId": "new-member", "displayName": "New Member"},),
        ),
        (
            _legacy_classic_clear_stored_elevated_roles,
            membership.classic_clear_stored_elevated_roles,
            ("member-1",),
        ),
        (
            _legacy_classic_remove_stored_member,
            membership.classic_remove_stored_member,
            ("member-1",),
        ),
        (
            _legacy_classic_set_stored_role,
            membership.classic_set_stored_role,
            ("member-1", "Admin"),
        ),
        (
            _legacy_classic_set_stored_role,
            membership.classic_set_stored_role,
            ("member-1", "User"),
        ),
    )

    for legacy, current, arguments in mutations:
        legacy_group = copy.deepcopy(group)
        current_group = copy.deepcopy(group)
        legacy_result = _classic_call_outcome(
            lambda: legacy(legacy_group, *copy.deepcopy(arguments))
        )
        current_result = _classic_call_outcome(
            lambda: current(current_group, *copy.deepcopy(arguments))
        )
        assert current_result == legacy_result
        assert current_group == legacy_group


def test_classic_append_preserves_the_legacy_in_place_entry_identity(membership):
    group = {"users": []}
    entry = {"userId": "member-1"}

    result = membership.classic_append_stored_member(group, entry)

    assert result is group
    assert group["users"][-1] is entry


def test_classic_append_pending_preserves_the_legacy_entry_identity(membership):
    group = {"pendingUsers": []}
    entry = {"userId": "applicant-1"}

    result = membership.classic_append_pending(group, entry)

    assert result is group
    assert group["pendingUsers"][-1] is entry


@pytest.mark.parametrize("group", native_membership_parity_cases())
def test_legacy_native_membership_reads_match_the_preserved_contract(
    legacy_native_membership,
    membership,
    group,
):
    group = copy.deepcopy(group)
    view = legacy_native_membership._group_view(group)

    if group:
        assert view["owner"] == {
            "id": group["owner"]["id"],
            "displayName": group["owner"]["displayName"],
            "email": group["owner"]["email"],
        }
        assert [entry["userId"] for entry in view["users"]] == (
            ["admin-1", "manager-1", "member-1"]
            if group["users"][0].get("userId") == "admin-1"
            else ["member-1"]
        )
        assert view["admins"] == ["admin-1"]
        assert view["documentManagers"] == ["manager-1"]
    else:
        assert view == {
            "owner": {"id": None, "displayName": None, "email": None},
            "admins": [],
            "documentManagers": [],
            "users": [],
        }

    entries = legacy_native_membership._member_entries(view)
    entry_ids = [entry["userId"] for entry in entries]
    if group:
        assert entry_ids == (
            ["admin-1", "manager-1", "member-1", "owner-1"]
            if group["users"][0].get("userId") == "admin-1"
            else ["member-1", "owner-1"]
        )
        assert legacy_native_membership._role_of(view, "owner-1") == "Owner"
        assert legacy_native_membership._role_of(view, "admin-1") == "Admin"
        assert legacy_native_membership._role_of(view, "member-1") == "User"
    else:
        assert entries == []
        assert legacy_native_membership._role_of(view, "owner-1") is None

    assert legacy_native_membership._pending_entries(group) == group.get("pendingUsers", [])
    assert legacy_native_membership._is_member_entry({"userId": "member-1"}, "member-1")
    assert not legacy_native_membership._is_member_entry(
        {"userId": 8},
        "8",
    )
    assert not legacy_native_membership._is_member_entry(None, "member-1")
    module_view = membership.stored_membership_view(group)
    assert module_view == view
    assert membership.stored_member_entries(module_view) == entries
    assert membership.stored_pending_entries(group) == legacy_native_membership._pending_entries(group)
    assert membership.is_member_entry({"userId": "member-1"}, "member-1")
    assert not membership.is_member_entry({"userId": 8}, "8")
    assert not membership.is_member_entry(None, "member-1")
    assert membership.stored_role(module_view, "owner-1") == legacy_native_membership._role_of(
        view,
        "owner-1",
    )
    assert membership.stored_role(module_view, "member-1") == legacy_native_membership._role_of(
        view,
        "member-1",
    )


@pytest.mark.parametrize(
    ("users", "user_id"),
    [
        pytest.param(
            [
                {"userId": "member-1", "displayName": "First"},
                {"userId": "member-1", "displayName": "Duplicate"},
            ],
            "member-1",
            id="first-matching-entry",
        ),
        pytest.param(
            [{"userId": "member-1"}],
            "missing",
            id="not-found",
        ),
        pytest.param([], "missing", id="empty-users"),
        pytest.param(
            [{}, {"userId": "member-1"}],
            "member-1",
            id="malformed-entry-preserves-key-error",
        ),
    ],
)
def test_stored_view_member_matches_transfer_expressions(
    membership,
    users,
    user_id,
):
    view = {"users": users}

    legacy_target = _classic_call_outcome(
        lambda: _legacy_transfer_target(view, user_id)
    )
    module_target = _classic_call_outcome(
        lambda: membership.stored_view_member(view, user_id)
    )
    legacy_contains = _classic_call_outcome(
        lambda: _legacy_transfer_has_previous_owner(view, user_id)
    )
    module_contains = _classic_call_outcome(
        lambda: membership.stored_view_member(view, user_id) is not None
    )

    assert module_target == legacy_target
    assert module_contains == legacy_contains


def _assert_in_place_mutation(legacy, module, group, legacy_change, module_change):
    legacy_group = copy.deepcopy(group)
    module_group = copy.deepcopy(group)

    legacy_result = legacy_change(legacy, legacy_group)
    module_result = module_change(module, module_group)

    assert legacy_group == module_group
    assert legacy_result is legacy_group
    assert module_result is module_group


@pytest.mark.parametrize("group", native_membership_parity_cases())
def test_legacy_native_membership_mutations_match_module_helpers(
    legacy_native_membership,
    membership,
    group,
):
    def legacy_add(legacy, target):
        entry = {"userId": "new-member", "displayName": "New Member"}
        target["users"] = [*legacy._list_field(target, "users"), dict(entry)]
        legacy._append_id(target, "documentManagers", "new-member")
        legacy._clear_pending(target, "new-member")
        return target

    def legacy_role(legacy, target):
        legacy._remove_id(target, "admins", "member-1")
        legacy._remove_id(target, "documentManagers", "member-1")
        legacy._append_id(target, "admins", "member-1")
        return target

    def legacy_remove(legacy, target):
        users = legacy._list_field(target, "users")
        removed = [
            entry
            for entry in users
            if legacy._is_member_entry(entry, "member-1")
        ]
        if removed:
            target["users"] = [
                entry
                for entry in users
                if not legacy._is_member_entry(entry, "member-1")
            ]
        legacy._remove_id(target, "admins", "member-1")
        legacy._remove_id(target, "documentManagers", "member-1")
        return target

    def legacy_owner(_legacy, target):
        target["owner"] = dict({
            "id": "member-1",
            "displayName": "Max Member",
            "email": "max.member@example.test",
        })
        return target

    def legacy_clear_pending(legacy, target):
        legacy._clear_pending(target, "member-1")
        return target

    def module_add(module, target):
        module.add_stored_member(
            target,
            {"userId": "new-member", "displayName": "New Member"},
        )
        module.set_stored_role(target, "new-member", "DocumentManager")
        module.remove_pending(target, "new-member")
        return target

    _assert_in_place_mutation(
        legacy_native_membership,
        membership,
        group,
        legacy_add,
        module_add,
    )
    _assert_in_place_mutation(
        legacy_native_membership,
        membership,
        group,
        legacy_role,
        lambda module, target: module.set_stored_role(target, "member-1", "Admin"),
    )
    _assert_in_place_mutation(
        legacy_native_membership,
        membership,
        group,
        legacy_remove,
        lambda module, target: module.remove_stored_member(target, "member-1"),
    )
    _assert_in_place_mutation(
        legacy_native_membership,
        membership,
        group,
        legacy_owner,
        lambda module, target: module.set_owner(target, {
            "id": "member-1",
            "displayName": "Max Member",
            "email": "max.member@example.test",
        }),
    )
    _assert_in_place_mutation(
        legacy_native_membership,
        membership,
        group,
        legacy_clear_pending,
        lambda module, target: module.remove_pending(target, "member-1"),
    )


@pytest.mark.parametrize("group,expected", read_cases())
def test_read_helpers_preserve_legacy_results(membership, group, expected):
    assert membership.stored_owner(group) == expected["owner"]
    assert membership.stored_member_entries(group) == expected["members"]
    assert membership.stored_admin_ids(group) == expected["admins"]
    assert membership.stored_document_manager_ids(group) == expected["managers"]
    assert membership.stored_pending_entries(group) == expected["pending"]
    for user_id, role in expected["roles"].items():
        assert membership.stored_role(group, user_id) == role
    for user_id, is_member in expected["member_flags"].items():
        if isinstance(is_member, type) and issubclass(is_member, Exception):
            with pytest.raises(is_member):
                membership.is_stored_member(group, user_id)
        else:
            assert membership.is_stored_member(group, user_id) is is_member
    assert membership.stored_member_count(group) == expected["count"]
    assert membership.manager_ids(group) == expected["manager_ids"]
    assert membership.member_summaries(group) == expected["summaries"]
    if isinstance(expected["recipients"], type) and issubclass(expected["recipients"], Exception):
        with pytest.raises(expected["recipients"]):
            membership.notification_recipient_ids(group)
    else:
        assert membership.notification_recipient_ids(group) == expected["recipients"]


def test_raw_role_predicates_preserve_malformed_entry_behavior(membership):
    group = {
        "owner": {},
        "admins": [],
        "documentManagers": [],
        "users": [{"email": "missing@example.test"}, {"userId": "member-1"}],
    }

    with pytest.raises(KeyError):
        membership.stored_role(group, "member-1")
    with pytest.raises(KeyError):
        membership.is_stored_member(group, "member-1")


def test_query_builders_return_current_text_byte_for_byte(membership):
    assert membership.user_groups_query() == EXPECTED_USER_GROUPS_QUERY
    assert membership.user_groups_search_query() == EXPECTED_USER_GROUPS_SEARCH_QUERY


def test_directory_queries_keep_current_text_byte_for_byte(membership):
    container = QueryCapture()
    namespace = {
        "GROUP_DIRECTORY_TYPE_FILTER": "(c.type = 'group' OR NOT IS_DEFINED(c.type))",
        "GROUP_DIRECTORY_DEFAULT_LIMIT": 50,
        "GROUP_DIRECTORY_MAX_LIMIT": 200,
        "cosmos_groups_container": container,
        "workspace_membership": membership,
    }
    execute_functions(
        "functions_group.py",
        {"_to_group_directory_row", "find_groups_by_ids", "list_groups_for_admin_directory"},
        namespace,
    )

    namespace["find_groups_by_ids"](["group-1"])
    assert container.query == EXPECTED_GROUPS_BY_IDS_QUERY

    namespace["list_groups_for_admin_directory"]()
    assert container.query == EXPECTED_ADMIN_DIRECTORY_QUERY


def test_new_group_membership_matches_create_group_body(membership):
    cache_bumps = []
    store = CosmosContainer("id")
    namespace = {
        "DEFAULT_WORKSPACE_HERO_COLOR": "#0078d4",
        "bump_chat_bootstrap_global_cache_version": (
            lambda *, reason: cache_bumps.append(reason)
        ),
        "cosmos_groups_container": store,
        "datetime": __import__("datetime").datetime,
        "functions_authentication": SimpleNamespace(get_current_user_info=lambda: {
            "userId": "owner-1",
            "email": "owner@example.test",
            "displayName": "Olive Owner",
        }),
        "uuid": __import__("uuid"),
        "workspace_membership": membership,
    }
    execute_functions("functions_group.py", {"create_group"}, namespace)

    result = namespace["create_group"]("Team", "Shared workspace")
    stored = store.read_item(item=result["id"], partition_key=result["id"])
    membership_fields = (
        "owner", "admins", "documentManagers", "users", "pendingUsers",
    )
    returned_membership = {key: result[key] for key in membership_fields}
    stored_membership = {key: stored[key] for key in membership_fields}

    assert stored_membership == {
        "owner": {
            "id": "owner-1",
            "email": "owner@example.test",
            "displayName": "Olive Owner",
        },
        "admins": [],
        "documentManagers": [],
        "users": [{
            "userId": "owner-1",
            "email": "owner@example.test",
            "displayName": "Olive Owner",
        }],
        "pendingUsers": [],
    }
    assert stored_membership == returned_membership
    assert cache_bumps == ["group_created"]


def test_add_stored_member_preserves_existing_entries_and_copies_the_new_entry(membership):
    group = {"users": [{"userId": "member-1"}, "malformed", None]}
    entry = {"userId": "new-1", "email": "new@example.test"}

    result = membership.add_stored_member(group, entry)
    entry["email"] = "changed@example.test"

    assert result is group
    assert group["users"] == [
        {"userId": "member-1"},
        "malformed",
        None,
        {"userId": "new-1", "email": "new@example.test"},
    ]


def test_remove_stored_member_clears_member_and_elevated_roles(membership):
    group = {
        "users": [
            {"userId": "member-1", "displayName": "First"},
            "malformed",
            {"userId": "member-1", "displayName": "Duplicate"},
            {"userId": "other-1"},
        ],
        "admins": ["member-1", "other-1", "member-1"],
        "documentManagers": ["member-1"],
    }

    result = membership.remove_stored_member(group, "member-1")

    assert result is group
    assert group == {
        "users": ["malformed", {"userId": "other-1"}],
        "admins": ["other-1"],
        "documentManagers": [],
    }


@pytest.mark.parametrize(
    "role,admins,managers",
    [
        ("User", ["other-1"], ["manager-1"]),
        ("Admin", ["other-1", "member-1"], ["manager-1"]),
        ("DocumentManager", ["other-1"], ["manager-1", "member-1"]),
    ],
)
def test_set_stored_role_replaces_only_elevated_roles(membership, role, admins, managers):
    group = {
        "admins": ["member-1", "other-1", "member-1"],
        "documentManagers": ["manager-1", "member-1"],
    }

    result = membership.set_stored_role(group, "member-1", role)

    assert result is group
    assert group == {"admins": admins, "documentManagers": managers}


def test_set_owner_copies_the_supplied_owner(membership):
    group = {"owner": {"id": "old-1"}}
    owner = {"id": "owner-1", "displayName": "Olive Owner", "email": "olive@example.test"}

    result = membership.set_owner(group, owner)
    owner["displayName"] = "Changed"

    assert result is group
    assert group["owner"] == {
        "id": "owner-1",
        "displayName": "Olive Owner",
        "email": "olive@example.test",
    }


def test_append_and_remove_pending_preserve_legacy_list_behavior(membership):
    group = {"pendingUsers": [{"userId": "old-1"}, "malformed", None]}
    entry = {"userId": "applicant-1", "email": "applicant@example.test"}

    appended = membership.append_pending(group, entry)
    entry["email"] = "changed@example.test"
    assert appended is group
    assert group["pendingUsers"] == [
        {"userId": "old-1"},
        "malformed",
        None,
        {"userId": "applicant-1", "email": "applicant@example.test"},
    ]

    removed = membership.remove_pending(group, "applicant-1")
    assert removed is group
    assert group["pendingUsers"] == [{"userId": "old-1"}, "malformed", None]


def test_mutation_helpers_initialize_non_list_fields_as_today(membership):
    group = {"users": None, "pendingUsers": "not-a-list"}

    membership.add_stored_member(group, {"userId": "member-1"})
    membership.append_pending(group, {"userId": "applicant-1"})

    assert group["users"] == [{"userId": "member-1"}]
    assert group["pendingUsers"] == [{"userId": "applicant-1"}]


def test_empty_document_mutations_are_in_place_and_preserve_unrelated_fields(membership):
    group = copy.deepcopy({"id": "group-1", "name": "Shared"})

    result = membership.add_stored_member(group, {"userId": "member-1"})
    membership.set_stored_role(result, "member-1", "DocumentManager")
    membership.append_pending(result, {"userId": "applicant-1"})

    assert result == {
        "id": "group-1",
        "name": "Shared",
        "users": [{"userId": "member-1"}],
        "documentManagers": ["member-1"],
        "pendingUsers": [{"userId": "applicant-1"}],
    }


def _legacy_control_center_group_text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _legacy_control_center_group_object(value):
    return value if isinstance(value, dict) else {}


def _legacy_control_center_group_ids(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _legacy_control_center_group_members(group):
    owner = _legacy_control_center_group_object(group.get("owner"))
    raw_users = group.get("users")
    users = [user for user in raw_users if isinstance(user, dict)] if isinstance(raw_users, list) else []
    admins = _legacy_control_center_group_ids(group.get("admins"))
    managers = _legacy_control_center_group_ids(group.get("documentManagers"))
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
            "id": user_id,
            "display_name": _legacy_control_center_group_text(user.get("displayName")),
            "email": _legacy_control_center_group_text(user.get("email")),
            "role": role,
        }
    return list(members.values())


def control_center_group_member_cases():
    return [
        pytest.param(
            {
                "owner": {"id": "owner-1"},
                "admins": ["duplicate-1", 7],
                "documentManagers": [],
                "users": [
                    {
                        "userId": "first-1",
                        "displayName": "First Member",
                        "email": "first@example.test",
                    },
                    {
                        "userId": "duplicate-1",
                        "displayName": "Old Duplicate",
                        "email": "old@example.test",
                    },
                    {
                        "userId": "last-1",
                        "displayName": "Last Member",
                        "email": "last@example.test",
                    },
                    {
                        "userId": "duplicate-1",
                        "displayName": 8,
                        "email": None,
                    },
                ],
            },
            [
                {
                    "id": "first-1",
                    "display_name": "First Member",
                    "email": "first@example.test",
                    "role": "User",
                },
                {
                    "id": "duplicate-1",
                    "display_name": "8",
                    "email": "",
                    "role": "Admin",
                },
                {
                    "id": "last-1",
                    "display_name": "Last Member",
                    "email": "last@example.test",
                    "role": "User",
                },
                {
                    "id": "owner-1",
                    "display_name": "",
                    "email": "",
                    "role": "Owner",
                },
            ],
            id="duplicate-keeps-first-position-and-last-fields",
        ),
        pytest.param(
            {
                "owner": {"id": 7, "displayName": "Not a String ID"},
                "admins": "admin-1",
                "documentManagers": [None, 8],
                "users": [
                    None,
                    "member",
                    {"displayName": "Missing ID"},
                    {"userId": 9},
                    {"userId": ""},
                ],
            },
            [],
            id="malformed-entries-and-non-string-ids",
        ),
        pytest.param(
            {
                "owner": {"id": "owner-1"},
                "admins": [],
                "documentManagers": [],
                "users": [],
            },
            [{
                "id": "owner-1",
                "display_name": "",
                "email": "",
                "role": "Owner",
            }],
            id="owner-missing-from-users",
        ),
        pytest.param(
            {
                "owner": {"id": "", "displayName": "Empty ID Owner"},
                "admins": [],
                "documentManagers": [],
                "users": [{
                    "userId": "member-1",
                    "displayName": "Member",
                    "email": "member@example.test",
                }],
            },
            [{
                "id": "member-1",
                "display_name": "Member",
                "email": "member@example.test",
                "role": "User",
            }],
            id="empty-owner-id",
        ),
        pytest.param({}, [], id="empty-document"),
    ]


@pytest.mark.parametrize("group,expected", control_center_group_member_cases())
def test_control_center_group_members_preserve_the_current_contract(
    membership,
    group,
    expected,
):
    assert _legacy_control_center_group_members(group) == expected
    assert membership.control_center_group_members(group) == expected


def test_control_center_group_inventory_query_keeps_current_text_byte_for_byte(membership):
    assert membership.control_center_group_inventory_query() == (
        "SELECT c.id, c.name, c.description, c.owner, c.users, c.admins, "
        "c.documentManagers, c.status, c.createdDate, c.metrics FROM c"
    )


# WP 1.5b: frozen copies of the Control Center group-route membership behavior.
def _legacy_control_center_route_membership_field(group, key):
    return group.get(key, [])


def _legacy_control_center_route_user_groups_query():
    return (
        "SELECT c.id, c.name, c.owner, c.admins, c.documentManagers, c.users "
        "FROM c WHERE c.owner.id = @user_id "
        "OR ARRAY_CONTAINS(c.admins, @user_id) "
        "OR ARRAY_CONTAINS(c.documentManagers, @user_id) "
        "OR EXISTS (SELECT VALUE member FROM member IN c.users WHERE member.userId = @user_id)"
    )


def _legacy_control_center_route_user_group_role(group, user_id):
    if (group.get("owner") or {}).get("id") == user_id:
        return "Owner"
    if user_id in (group.get("admins") or []):
        return "Admin"
    if user_id in (group.get("documentManagers") or []):
        return "DocumentManager"
    return "User"


def _legacy_control_center_route_transfer_members(group):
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


def _legacy_control_center_route_find_group_member(group, user_id):
    for member in group.get("users", []):
        if member.get("userId") == user_id:
            return member
    return None


def _legacy_control_center_route_add_group_member(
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


def _legacy_control_center_route_remove_group_special_roles(group, user_id):
    if user_id in group.get("admins", []):
        group["admins"].remove(user_id)
    if user_id in group.get("documentManagers", []):
        group["documentManagers"].remove(user_id)
    return group


def _capture_control_center_route_call(change, group, *args):
    try:
        return {
            "result": change(group, *args),
            "group": copy.deepcopy(group),
        }
    except Exception as ex:
        return {
            "error": type(ex),
            "group": copy.deepcopy(group),
        }


def test_control_center_route_legacy_membership_contracts_are_frozen(membership):
    projected = {
        "users": None,
        "admins": ["admin-1"],
        "documentManagers": (),
    }
    for key, expected in (
        ("users", None),
        ("admins", ["admin-1"]),
        ("documentManagers", ()),
        ("pendingUsers", []),
    ):
        assert _legacy_control_center_route_membership_field(projected, key) == expected
        assert membership.control_center_route_membership_field(projected, key) == expected
    assert _legacy_control_center_route_user_groups_query() == (
        "SELECT c.id, c.name, c.owner, c.admins, c.documentManagers, c.users "
        "FROM c WHERE c.owner.id = @user_id "
        "OR ARRAY_CONTAINS(c.admins, @user_id) "
        "OR ARRAY_CONTAINS(c.documentManagers, @user_id) "
        "OR EXISTS (SELECT VALUE member FROM member IN c.users WHERE member.userId = @user_id)"
    )
    assert (
        membership.control_center_route_user_groups_query()
        == _legacy_control_center_route_user_groups_query()
    )

    projected = {
        "owner": {"id": "owner-1"},
        "admins": ["admin-1"],
        "documentManagers": ["manager-1"],
    }
    assert _legacy_control_center_route_user_group_role(projected, "owner-1") == "Owner"
    assert _legacy_control_center_route_user_group_role(projected, "admin-1") == "Admin"
    assert (
        _legacy_control_center_route_user_group_role(projected, "manager-1")
        == "DocumentManager"
    )
    assert _legacy_control_center_route_user_group_role(projected, "member-1") == "User"
    for user_id in ("owner-1", "admin-1", "manager-1", "member-1"):
        assert membership.control_center_route_user_group_role(
            projected,
            user_id,
        ) == _legacy_control_center_route_user_group_role(projected, user_id)


@pytest.mark.parametrize(
    "group,user_id,expected",
    [
        pytest.param(
            {
                "owner": {"id": "owner-1"},
                "users": [
                    {"userId": "owner-1", "displayName": "Owner"},
                    {"userId": "member-1"},
                    {"userId": "member-1", "email": "last@example.test"},
                ],
            },
            None,
            [
                {"userId": "member-1", "email": "No email", "displayName": "Unknown User"},
                {
                    "userId": "member-1",
                    "email": "last@example.test",
                    "displayName": "Unknown User",
                },
            ],
            id="transfer-list-keeps-order-duplicates-and-defaults",
        ),
        pytest.param(
            {
                "users": [
                    {"userId": "first", "email": "first@example.test"},
                    {"userId": "target", "email": "target@example.test"},
                ],
            },
            "target",
            {"userId": "target", "email": "target@example.test"},
            id="finds-first-matching-entry",
        ),
    ],
)
def test_control_center_route_legacy_member_reads_are_frozen(
    membership,
    group,
    user_id,
    expected,
):
    if user_id is None:
        assert _legacy_control_center_route_transfer_members(group) == expected
        assert membership.control_center_route_transfer_members(group) == expected
    else:
        assert _legacy_control_center_route_find_group_member(group, user_id) == expected
        assert membership.control_center_route_find_group_member(group, user_id) == expected


@pytest.mark.parametrize(
    "group,role",
    [
        pytest.param(
            {"users": [], "admins": [], "documentManagers": []},
            "admin",
            id="admin-add",
        ),
        pytest.param(
            {"users": [], "admins": [], "documentManagers": ["manager-2"]},
            "document_manager",
            id="document-manager-add",
        ),
        pytest.param(
            {"users": [], "admins": None, "documentManagers": None},
            "user",
            id="user-add-does-not-touch-role-fields",
        ),
        pytest.param(
            {"users": [], "admins": ["member-1"]},
            "admin",
            id="existing-role-is-not-duplicated",
        ),
    ],
)
def test_control_center_route_legacy_member_additions_match_success_contract(
    membership,
    group,
    role,
):
    legacy_group = copy.deepcopy(group)
    module_group = copy.deepcopy(group)

    legacy_result = _legacy_control_center_route_add_group_member(
        legacy_group,
        "member-1",
        "member@example.test",
        "Member",
        role,
    )
    module_result = membership.control_center_route_add_group_member(
        module_group,
        "member-1",
        "member@example.test",
        "Member",
        role,
    )

    assert legacy_result is True
    assert module_result == legacy_result
    assert module_group == legacy_group


@pytest.mark.parametrize(
    "group",
    [
        pytest.param({"users": None}, id="null-users"),
        pytest.param({"users": [None]}, id="malformed-entry"),
        pytest.param(
            {"users": [{"userId": "member-1"}, None]},
            id="first-match-before-malformed-entry",
        ),
    ],
)
def test_control_center_route_legacy_member_lookup_matches_failure_and_short_circuiting(
    membership,
    group,
):
    legacy = _capture_control_center_route_call(
        _legacy_control_center_route_find_group_member,
        group,
        "member-1",
    )
    module = _capture_control_center_route_call(
        membership.control_center_route_find_group_member,
        copy.deepcopy(group),
        "member-1",
    )
    assert module == legacy


@pytest.mark.parametrize("field", ["users", "admins", "documentManagers"])
def test_control_center_route_legacy_mutations_preserve_partial_changes_on_failure(
    membership,
    field,
):
    group = {
        "users": [],
        "admins": [],
        "documentManagers": [],
    }
    group[field] = None

    if field == "users":
        frozen = _capture_control_center_route_call(
            _legacy_control_center_route_add_group_member,
            group,
            "member-1",
            "member@example.test",
            "Member",
            "admin",
        )
        assert frozen["error"] is TypeError
        assert frozen["group"] == group
    elif field == "admins":
        frozen = _capture_control_center_route_call(
            _legacy_control_center_route_add_group_member,
            group,
            "member-1",
            "member@example.test",
            "Member",
            "admin",
        )
        assert frozen["error"] is TypeError
        assert frozen["group"]["users"] == [{
            "userId": "member-1",
            "email": "member@example.test",
            "displayName": "Member",
        }]
    else:
        frozen = _capture_control_center_route_call(
            _legacy_control_center_route_add_group_member,
            group,
            "member-1",
            "member@example.test",
            "Member",
            "document_manager",
        )
        assert frozen["error"] is TypeError
        assert frozen["group"]["users"] == [{
            "userId": "member-1",
            "email": "member@example.test",
            "displayName": "Member",
        }]

    module_group = {
        "users": [],
        "admins": [],
        "documentManagers": [],
    }
    module_group[field] = None
    role = "document_manager" if field == "documentManagers" else "admin"
    module_result = _capture_control_center_route_call(
        membership.control_center_route_add_group_member,
        module_group,
        "member-1",
        "member@example.test",
        "Member",
        role,
    )
    assert module_result == frozen


def test_control_center_route_legacy_special_role_removal_preserves_partial_changes(
    membership,
):
    legacy_group = {
        "admins": ["member-1", "member-1"],
        "documentManagers": None,
    }
    module_group = copy.deepcopy(legacy_group)

    legacy = _capture_control_center_route_call(
        _legacy_control_center_route_remove_group_special_roles,
        legacy_group,
        "member-1",
    )
    module = _capture_control_center_route_call(
        membership.control_center_route_remove_group_special_roles,
        module_group,
        "member-1",
    )
    assert legacy["error"] is TypeError
    assert module == legacy


def test_control_center_route_legacy_mutations_preserve_first_match_semantics(membership):
    duplicate = {
        "users": [{"userId": "member-1"}],
        "admins": ["member-1", "member-1", "admin-2"],
        "documentManagers": ["member-1", "member-1", "manager-2"],
    }

    assert not _legacy_control_center_route_add_group_member(
        duplicate,
        "member-1",
        "member@example.test",
        "Member",
        "admin",
    )
    assert duplicate["admins"] == ["member-1", "member-1", "admin-2"]
    assert _legacy_control_center_route_remove_group_special_roles(
        duplicate,
        "member-1",
    ) is duplicate
    assert duplicate["admins"] == ["member-1", "admin-2"]
    assert duplicate["documentManagers"] == ["member-1", "manager-2"]

    module_duplicate = {
        "users": [{"userId": "member-1"}],
        "admins": ["member-1", "member-1", "admin-2"],
        "documentManagers": ["member-1", "member-1", "manager-2"],
    }
    assert not membership.control_center_route_add_group_member(
        module_duplicate,
        "member-1",
        "member@example.test",
        "Member",
        "admin",
    )
    assert module_duplicate == {
        "users": [{"userId": "member-1"}],
        "admins": ["member-1", "member-1", "admin-2"],
        "documentManagers": ["member-1", "member-1", "manager-2"],
    }
    assert membership.control_center_route_remove_group_special_roles(
        module_duplicate,
        "member-1",
    ) is module_duplicate
    assert module_duplicate == duplicate


# WP 1.6: remaining readers


def _legacy_add_group_member_with_role(group, member, role, target_user_id):
    group.setdefault("users", []).append(dict(member))
    if role == "admin":
        if target_user_id not in group.get("admins", []):
            group.setdefault("admins", []).append(target_user_id)
    elif role == "document_manager":
        if target_user_id not in group.get("documentManagers", []):
            group.setdefault("documentManagers", []).append(target_user_id)
    pending_users = group.get("pendingUsers")
    if isinstance(pending_users, list):
        group["pendingUsers"] = [
            entry
            for entry in pending_users
            if not (isinstance(entry, dict) and entry.get("userId") == target_user_id)
        ]
    return group


def _legacy_group_member_summaries(group_doc):
    if not isinstance(group_doc, dict):
        return []
    owner = group_doc.get("owner") if isinstance(group_doc.get("owner"), dict) else {}
    raw_members = [
        {"userId": owner.get("id"), "displayName": owner.get("displayName"), "email": owner.get("email")},
        *(group_doc.get("users") or []),
    ]
    members = {}
    for raw_member in raw_members:
        summary = normalize_collaboration_user(raw_member)
        if summary:
            members.setdefault(summary["user_id"], summary)
    return list(members.values())


def _legacy_generated_file_approver_ids(group_doc):
    approver_ids = []
    owner_user_id = str((group_doc.get("owner") or {}).get("id") or "").strip()
    if owner_user_id:
        approver_ids.append(owner_user_id)
    for candidate_id in list(group_doc.get("admins", []) or []) + list(
        group_doc.get("documentManagers", []) or []
    ):
        normalized_candidate_id = str(candidate_id or "").strip()
        if normalized_candidate_id and normalized_candidate_id not in approver_ids:
            approver_ids.append(normalized_candidate_id)
    return approver_ids


def _legacy_group_member_lookup(group_doc):
    member_lookup = {}
    if not isinstance(group_doc, dict):
        return member_lookup

    owner = group_doc.get("owner", {}) if isinstance(group_doc.get("owner"), dict) else {}
    owner_summary = normalize_collaboration_user({
        "userId": owner.get("id"),
        "displayName": owner.get("displayName"),
        "email": owner.get("email"),
    })
    if owner_summary:
        member_lookup[owner_summary["user_id"]] = owner_summary

    for raw_member in list(group_doc.get("users", []) or []):
        member_summary = normalize_collaboration_user(raw_member)
        if not member_summary:
            continue
        member_lookup[member_summary["user_id"]] = member_summary
    return member_lookup


def _legacy_notification_recipient_ids(group_doc):
    recipient_ids = set()
    owner_user_id = str(((group_doc or {}).get("owner") or {}).get("id") or "").strip()
    if owner_user_id:
        recipient_ids.add(owner_user_id)
    for member in list((group_doc or {}).get("users", []) or []):
        member_user_id = str(member.get("userId") or "").strip()
        if member_user_id:
            recipient_ids.add(member_user_id)
    return sorted(recipient_ids)


def _legacy_group_member_names(group):
    names = {}
    for entry in group.get("users") or []:
        if isinstance(entry, dict) and isinstance(entry.get("userId"), str) and entry["userId"]:
            display_name = entry.get("displayName")
            names[entry["userId"]] = display_name if isinstance(display_name, str) else ""
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    if isinstance(owner.get("id"), str) and owner["id"]:
        display_name = owner.get("displayName")
        names[owner["id"]] = display_name if isinstance(display_name, str) else names.get(owner["id"], "")
    return names


def _legacy_stored_member_count_if_list(group):
    users = group.get("users")
    return len(users) if isinstance(users, list) else 0


def _legacy_workflow_member_entries(group):
    return [
        group.get("owner") or {},
        *(group.get("admins") or []),
        *(group.get("documentManagers") or []),
        *(group.get("users") or []),
    ]


def _legacy_owner_and_user_entries(group):
    entries = []
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    if owner:
        entries.append(owner)
    entries.extend(group.get("users", []))
    return entries


def _legacy_owner_and_admin_candidates(group):
    return [(group.get("owner") or {}).get("id"), *(group.get("admins") or [])]


def wp16_read_cases():
    malformed_user_list = [
        {"userId": "member-1", "displayName": "First", "email": "first@example.test"},
        {"userId": "member-1", "displayName": "Last", "email": "last@example.test"},
        None,
        "member",
        {"userId": "", "displayName": "Empty"},
        {"userId": 8, "displayName": "Number"},
    ]
    return [
        pytest.param(group_document(), id="normal"),
        pytest.param(
            {
                "owner": {"id": "member-1", "displayName": 9, "email": None},
                "admins": ["admin-1", 0, "admin-1"],
                "documentManagers": [None, "manager-1"],
                "users": malformed_user_list,
                "pendingUsers": None,
            },
            id="duplicates-and-malformed-entries",
        ),
        pytest.param(
            {
                "owner": None,
                "admins": None,
                "documentManagers": None,
                "users": None,
                "pendingUsers": "not-a-list",
            },
            id="stored-nulls",
        ),
        pytest.param({}, id="empty-document"),
    ]


def test_wp16_frozen_legacy_contracts():
    group = group_document()
    added = _legacy_add_group_member_with_role(
        copy.deepcopy(group),
        {"userId": "new-1", "displayName": "New Member"},
        "admin",
        "new-1",
    )
    assert added["users"][-1] == {"userId": "new-1", "displayName": "New Member"}
    assert added["admins"] == ["admin-1", "new-1"]
    assert added["pendingUsers"] == group["pendingUsers"]

    with pytest.raises(AttributeError):
        _legacy_add_group_member_with_role(
            {"users": None},
            {"userId": "new-1"},
            "user",
            "new-1",
        )

    assert _legacy_group_member_summaries(group)[0]["user_id"] == "owner-1"
    assert _legacy_generated_file_approver_ids(group) == [
        "owner-1",
        "admin-1",
        "manager-1",
    ]
    assert _legacy_group_member_lookup(group)["owner-1"]["display_name"] == "Olive Owner"
    assert _legacy_notification_recipient_ids(group) == [
        "admin-1",
        "manager-1",
        "member-1",
        "owner-1",
    ]
    assert _legacy_group_member_names(group)["owner-1"] == "Olive Owner"
    assert _legacy_stored_member_count_if_list({"users": {"member-1": {}}}) == 0
    assert len(_legacy_workflow_member_entries(group)) == 7
    assert len(_legacy_owner_and_user_entries(group)) == 5
    assert _legacy_owner_and_admin_candidates(group) == ["owner-1", "admin-1"]


def _wp16_result(call):
    try:
        return "result", call()
    except Exception as error:
        return "exception", type(error)


@pytest.mark.parametrize("group", wp16_read_cases())
def test_wp16_reader_helpers_match_frozen_legacy_contracts(membership, group):
    parity_pairs = [
        (_legacy_group_member_summaries, membership.member_summaries),
        (_legacy_generated_file_approver_ids, membership.ordered_manager_ids),
        (_legacy_group_member_lookup, membership.group_member_lookup),
        (_legacy_notification_recipient_ids, membership.notification_recipient_ids),
        (_legacy_group_member_names, membership.group_member_display_names),
        (_legacy_stored_member_count_if_list, membership.stored_member_count_if_list),
        (_legacy_workflow_member_entries, membership.workflow_member_entries),
        (
            _legacy_owner_and_user_entries,
            lambda value: list(membership.owner_and_member_entries(value)),
        ),
        (_legacy_owner_and_admin_candidates, membership.owner_and_admin_ids),
    ]

    for legacy_function, module_function in parity_pairs:
        legacy_result = _wp16_result(lambda: legacy_function(copy.deepcopy(group)))
        module_result = _wp16_result(lambda: module_function(copy.deepcopy(group)))
        assert module_result == legacy_result


@pytest.mark.parametrize(
    "role",
    ["user", "admin", "document_manager"],
)
@pytest.mark.parametrize("group", wp16_read_cases())
def test_wp16_member_addition_helper_matches_frozen_legacy_contract(
    membership,
    group,
    role,
):
    member = {
        "userId": "new-1",
        "displayName": "New Member",
        "email": "new@example.test",
    }

    legacy_group = copy.deepcopy(group)
    module_group = copy.deepcopy(group)
    legacy_result = _wp16_result(
        lambda: _legacy_add_group_member_with_role(
            legacy_group,
            member,
            role,
            "new-1",
        )
    )
    module_result = _wp16_result(
        lambda: membership.add_stored_member_with_role(
            module_group,
            member,
            role,
            "new-1",
        )
    )

    assert module_result == legacy_result
    assert module_group == legacy_group


# WP 1.8: frozen copies of the remaining direct group-membership readers.


def _legacy_audience_membership_snapshot(group):
    return {
        key: group.get(key)
        for key in ("owner", "admins", "documentManagers", "users")
    }


def _legacy_conversation_cache_member_entries(group):
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    yield owner
    for collection_name in ("admins", "documentManagers", "users"):
        for member in group.get(collection_name, []) or []:
            yield member


def _legacy_content_screening_reviewer_candidates(group):
    owner = group.get("owner") or {}
    candidates = [owner.get("id")] if isinstance(owner, dict) else []
    for field in ("admins", "documentManagers"):
        for member in group.get(field) or []:
            candidates.append(
                member.get("userId") if isinstance(member, dict) else member
            )
    return candidates


def _legacy_add_group_cache_user_ids(user_ids, group):
    owner = group.get("owner") if isinstance(group.get("owner"), dict) else {}
    owner_id = str(owner.get("id") or owner.get("userId") or "").strip()
    if owner_id:
        user_ids.add(owner_id)
    for collection_name in ("admins", "documentManagers", "users"):
        for member in group.get(collection_name, []) or []:
            if not isinstance(member, dict):
                continue
            user_id = str(member.get("userId") or member.get("id") or "").strip()
            if user_id:
                user_ids.add(user_id)


def _module_add_group_cache_user_ids(membership, user_ids, group):
    for index, member in enumerate(
        membership.conversation_cache_member_entries(group)
    ):
        if not isinstance(member, dict):
            continue
        if index == 0:
            user_id = member.get("id") or member.get("userId")
        else:
            user_id = member.get("userId") or member.get("id")
        normalized_user_id = str(user_id or "").strip()
        if normalized_user_id:
            user_ids.add(normalized_user_id)


def _wp18_result(call):
    try:
        return "result", call()
    except Exception as error:
        return "exception", type(error)


def wp18_read_cases():
    return [
        pytest.param(group_document(), id="normal"),
        pytest.param(
            {
                "owner": {
                    "id": "owner-1",
                    "userId": "owner-fallback",
                    "displayName": "Owner",
                },
                "admins": [
                    {"userId": "admin-1", "id": "ignored-admin"},
                    "bare-admin",
                    None,
                ],
                "documentManagers": [
                    {"id": "manager-1"},
                    {"userId": "manager-2"},
                ],
                "users": [
                    {"userId": "member-1"},
                    {"id": "member-2"},
                    {"userId": ""},
                ],
            },
            id="duplicates-malformed-and-id-fallbacks",
        ),
        pytest.param(
            {
                "owner": "legacy-owner",
                "admins": None,
                "documentManagers": (),
                "users": "not-a-list",
            },
            id="stored-null-and-non-list-fields",
        ),
        pytest.param({}, id="empty-document"),
    ]


@pytest.mark.parametrize("group", wp18_read_cases())
def test_wp18_reader_helpers_match_frozen_legacy_contracts(membership, group):
    assert (
        membership.audience_membership_snapshot(copy.deepcopy(group))
        == _legacy_audience_membership_snapshot(copy.deepcopy(group))
    )
    assert list(
        membership.conversation_cache_member_entries(copy.deepcopy(group))
    ) == list(_legacy_conversation_cache_member_entries(copy.deepcopy(group)))
    legacy_candidates = _wp18_result(
        lambda: _legacy_content_screening_reviewer_candidates(copy.deepcopy(group))
    )
    module_candidates = _wp18_result(
        lambda: membership.content_screening_reviewer_candidates(copy.deepcopy(group))
    )
    assert module_candidates == legacy_candidates


@pytest.mark.parametrize(
    "group",
    [
        pytest.param(
            {
                "owner": {"id": "owner-1", "userId": "owner-fallback"},
                "admins": [{"userId": "admin-1"}],
                "documentManagers": [{"id": "manager-1"}],
                "users": [{"userId": "member-1"}],
            },
            id="normal",
        ),
        pytest.param(
            {
                "owner": {"id": "owner-1"},
                "admins": 9,
                "documentManagers": [{"userId": "manager-1"}],
                "users": [{"userId": "member-1"}],
            },
            id="failure-keeps-owner-added-before-malformed-list",
        ),
    ],
)
def test_wp18_conversation_cache_helper_preserves_partial_changes(
    membership,
    group,
):
    legacy_user_ids = set()
    module_user_ids = set()
    legacy = _wp18_result(
        lambda: _legacy_add_group_cache_user_ids(legacy_user_ids, group)
    )
    module = _wp18_result(
        lambda: _module_add_group_cache_user_ids(
            membership,
            module_user_ids,
            group,
        )
    )

    assert module == legacy
    assert module_user_ids == legacy_user_ids


def test_wp18_set_owner_preserves_copy_assignment(membership):
    legacy_group = {"owner": {"id": "old-owner"}}
    module_group = copy.deepcopy(legacy_group)
    legacy_owner = {
        "id": "new-owner",
        "email": "new.owner@example.test",
        "displayName": "New Owner",
    }
    module_owner = copy.deepcopy(legacy_owner)

    legacy_result = legacy_group
    legacy_group["owner"] = dict(legacy_owner)
    module_result = membership.set_owner(module_group, module_owner)
    legacy_owner["id"] = "mutated-legacy"
    module_owner["id"] = "mutated-module"

    assert module_result is module_group
    assert legacy_result == module_result
