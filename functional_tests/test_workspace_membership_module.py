#!/usr/bin/env python3
# test_workspace_membership_module.py

"""
Functional test for the workspace membership module.
Version: 1.0.143
Implemented in: 1.0.143

This test ensures that the membership module preserves the current group
membership reads, writes and Cosmos query text before behavior changes are made.
"""

import copy
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from test_support.agent_delegation import APP_ROOT, execute_functions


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


class QueryCapture:
    def __init__(self):
        self.query = None

    def query_items(self, *, query, **_kwargs):
        self.query = query
        return []


def _load_group_legacy():
    namespace = {}
    execute_functions(
        "functions_group.py",
        {
            "get_user_role_in_group",
            "get_group_document_reviewer_ids",
            "is_user_in_group",
            "_to_group_directory_row",
            "get_user_groups",
            "search_groups",
        },
        namespace,
    )
    return namespace


def _load_membership_legacy(group_namespace):
    namespace = dict(group_namespace)
    execute_functions(
        "functions_group_membership.py",
        {"_string_ids", "_list_field", "_group_view", "_member_entries", "_pending_entries"},
        namespace,
    )
    return namespace


def _load_collaboration_legacy():
    namespace = {}
    execute_functions("collaboration_models.py", {"_clean_string", "normalize_collaboration_user"}, namespace)
    summary_namespace = {
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Optional,
        "normalize_collaboration_user": namespace["normalize_collaboration_user"],
    }
    execute_functions(
        "functions_simplechat_operations.py",
        {"_group_member_summaries", "_get_group_notification_recipient_ids"},
        summary_namespace,
    )
    return summary_namespace


def _list_field(group, key):
    value = group.get(key)
    return value if isinstance(value, list) else []


def _is_member_entry(entry, user_id):
    return isinstance(entry, dict) and entry.get("userId") == user_id


def _remove_id(group, key, user_id):
    values = group.get(key)
    if isinstance(values, list) and user_id in values:
        group[key] = [value for value in values if value != user_id]


def _append_id(group, key, user_id):
    values = _list_field(group, key)
    if user_id not in values:
        group[key] = [*values, user_id]


def _legacy_add_stored_member(group, entry):
    group["users"] = [*_list_field(group, "users"), dict(entry)]
    return group


def _legacy_remove_stored_member(group, user_id):
    users = _list_field(group, "users")
    removed = [entry for entry in users if _is_member_entry(entry, user_id)]
    if removed:
        group["users"] = [entry for entry in users if not _is_member_entry(entry, user_id)]
    _remove_id(group, "admins", user_id)
    _remove_id(group, "documentManagers", user_id)
    return group


def _legacy_set_stored_role(group, user_id, role):
    _remove_id(group, "admins", user_id)
    _remove_id(group, "documentManagers", user_id)
    if role == "Admin":
        _append_id(group, "admins", user_id)
    elif role == "DocumentManager":
        _append_id(group, "documentManagers", user_id)
    return group


def _legacy_set_owner(group, owner):
    group["owner"] = dict(owner)
    return group


def _legacy_append_pending(group, entry):
    group["pendingUsers"] = [*_list_field(group, "pendingUsers"), dict(entry)]
    return group


def _legacy_remove_pending(group, user_id):
    pending = _list_field(group, "pendingUsers")
    if any(_is_member_entry(entry, user_id) for entry in pending):
        group["pendingUsers"] = [
            entry for entry in pending if not _is_member_entry(entry, user_id)
        ]
    return group


def _legacy_implementation():
    group_namespace = _load_group_legacy()
    membership_namespace = _load_membership_legacy(group_namespace)
    collaboration_namespace = _load_collaboration_legacy()

    def user_groups_query():
        container = QueryCapture()
        namespace = {"cosmos_groups_container": container}
        execute_functions("functions_group.py", {"get_user_groups"}, namespace)
        namespace["get_user_groups"]("member-1")
        return container.query

    def user_groups_search_query():
        container = QueryCapture()
        namespace = {"cosmos_groups_container": container}
        execute_functions("functions_group.py", {"search_groups"}, namespace)
        namespace["search_groups"]("", "member-1")
        return container.query

    return SimpleNamespace(
        stored_owner=lambda group: membership_namespace["_group_view"](group)["owner"],
        stored_member_entries=lambda group: membership_namespace["_member_entries"](
            membership_namespace["_group_view"](group)
        ),
        stored_admin_ids=lambda group: membership_namespace["_group_view"](group)["admins"],
        stored_document_manager_ids=lambda group: membership_namespace["_group_view"](group)["documentManagers"],
        stored_pending_entries=membership_namespace["_pending_entries"],
        stored_role=group_namespace["get_user_role_in_group"],
        is_stored_member=group_namespace["is_user_in_group"],
        stored_member_count=lambda group: group_namespace["_to_group_directory_row"](group)["member_count"],
        manager_ids=group_namespace["get_group_document_reviewer_ids"],
        member_summaries=collaboration_namespace["_group_member_summaries"],
        notification_recipient_ids=collaboration_namespace["_get_group_notification_recipient_ids"],
        user_groups_query=user_groups_query,
        user_groups_search_query=user_groups_search_query,
        add_stored_member=_legacy_add_stored_member,
        remove_stored_member=_legacy_remove_stored_member,
        set_stored_role=_legacy_set_stored_role,
        set_owner=_legacy_set_owner,
        append_pending=_legacy_append_pending,
        remove_pending=_legacy_remove_pending,
    )


def _membership_implementation():
    if not MEMBERSHIP_MODULE_PATH.exists():
        return _legacy_implementation()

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


@pytest.fixture(scope="module")
def membership():
    return _membership_implementation()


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
