# conversation_access_harness.py
"""A group, its conversations and its grants, held in memory for the approved-access tests.

Point reads and written documents are the SDK's ``CosmosDict`` and query rows are plain, as the SDK
returns them. Only storage, sign-in and the group document are stand-ins; the check, the view and the
activity record are the application's own code.
"""

import copy
import importlib
import sys
import types
from datetime import datetime, timedelta, timezone

from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError,
)

ROLES = {"olga": "Owner", "adam": "Admin", "dora": "DocumentManager", "uma": "User"}
RELOADED = (
    "functions_activity_logging", "functions_conversation_access", "functions_conversation_access_view",
    "route_backend_conversation_access", "public_errors", "functions_workspace_agreement",
)


def days_from_now(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


class Container:
    """Items by id. ``match`` answers a query from its named parameters."""

    def __init__(self, match=None):
        self.items = {}
        self.match = match
        self.error = None
        self.before_replace = None
        self.writes = []
        self.version = 0

    def _point(self, body):
        return CosmosDict(copy.deepcopy(body), response_headers={})

    def _store(self, body):
        self.version += 1
        self.items[body["id"]] = {**copy.deepcopy(body), "_etag": str(self.version)}
        self.writes.append(body["id"])
        return self._point(self.items[body["id"]])

    def add(self, *bodies):
        for body in bodies:
            self._store(body)
        self.writes.clear()

    def read_item(self, item, partition_key):
        if self.error:
            raise self.error
        if item not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="missing")
        return self._point(self.items[item])

    def create_item(self, body):
        if self.error:
            raise self.error
        if body["id"] in self.items:
            raise CosmosResourceExistsError(status_code=409, message="exists")
        return self._store(body)

    def replace_item(self, item, body, etag, match_condition):
        if self.before_replace:
            action, self.before_replace = self.before_replace, None
            action()
        if self.items[item]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(status_code=412, message="changed")
        return self._store(body)

    def query_items(self, query, parameters, partition_key, **_options):
        if self.error:
            raise self.error
        values = {entry["name"]: entry["value"] for entry in parameters}
        return iter([copy.deepcopy(row) for row in self.match(self.items.values(), values)])


def _grants(items, values):
    # Deliberately loose: the application has to check the reader and approver itself.
    return [item for item in items if item["scope_key"] == values["@scope_key"] and item["status"] == values["@status"]]


def _usage(items, values):
    return [
        item["conversation_id"] for item in items
        if item["scope_key"] == values["@scope_key"] and item["conversation_id"] in values["@conversation_ids"]
    ]


def _messages(items, values):
    rows = [
        item for item in items
        if item["conversation_id"] == values["@conversation_id"] and item["role"] in values["@roles"]
    ]
    return sorted(rows, key=lambda item: item["timestamp"])[:values["@limit"]]


class World:
    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.logs = []
        self.groups = {name: {"id": name, "name": f"Group {name}", "status": "active", "roles": dict(ROLES)} for name in ("gx", "gy")}
        self.settings = {
            "enable_workspace_conversation_usage_index": True,
            "enable_group_workspace_conversation_visibility": True,
            "enable_workspace_conversation_access_requests": True,
            "conversation_access_max_days": 30,
            "conversation_access_content_scope": "whole",
        }
        self.grants, self.usage = Container(_grants), Container(_usage)
        self.conversations, self.messages = Container(), Container(_messages)
        self.shared, self.shared_messages = Container(), Container(_messages)
        self.activity = Container()
        self.agreements = Container()
        self.withheld_for = []
        self.module(
            "config",
            cosmos_conversation_access_grants_container=self.grants,
            cosmos_workspace_conversation_usage_container=self.usage,
            cosmos_conversations_container=self.conversations, cosmos_messages_container=self.messages,
            cosmos_collaboration_conversations_container=self.shared,
            cosmos_collaboration_messages_container=self.shared_messages,
            cosmos_activity_logs_container=self.activity,
            cosmos_workspace_agreements_container=self.agreements,
        )
        self.module("functions_appinsights", log_event=lambda *args, **kwargs: self.logs.append((args, kwargs)))
        self.module("functions_debug", debug_print=lambda *args, **kwargs: None)
        self.module("functions_settings", get_settings=lambda: self.settings)
        self.module(
            "functions_group",
            find_group_by_id=self.groups.get,
            get_user_role_in_group=lambda group, user_id: (group or {}).get("roles", {}).get(user_id),
            check_group_status_allows_operation=lambda group, _operation: (group["status"] != "inactive", ""),
        )
        self.module("functions_saved_analysis", sanitize_saved_analysis_messages=self.saved_analysis)
        self.module("functions_chat_checked_history", refresh_checked_message=lambda message: self.refresh(message))
        self.refresh = lambda message: message
        for name in RELOADED:
            monkeypatch.delitem(sys.modules, name, raising=False)
        self.access = importlib.import_module("functions_conversation_access")
        self.view = importlib.import_module("functions_conversation_access_view")

    def saved_analysis(self, messages, user_id):
        self.withheld_for.append(user_id)
        return messages

    def module(self, name, **values):
        stub = types.ModuleType(name)
        vars(stub).update(values)
        self.monkeypatch.setitem(sys.modules, name, stub)

    def close(self):
        for name in RELOADED:
            sys.modules.pop(name, None)

    def add_usage(self, conversation_id="c1", *, group="gx", kind="personal", state="active", documents=("doc-x",),
                  first_used_at=None, others=()):
        self.usage.add({
            "id": f"group:{group}|{conversation_id}", "scope_key": f"group:{group}", "scope_type": "group",
            "scope_id": group, "conversation_id": conversation_id, "conversation_kind": kind,
            "conversation_state": state, "conversation_title": "Listed title", "user_id": "sam",
            "user_display_name": "Sam", "user_email": "sam@example.test",
            "first_used_at": first_used_at or days_from_now(-5),
            "documents": [{"document_id": value} for value in documents],
            "other_workspaces": [{"scope_type": "group", "scope_id": value} for value in others],
        })

    def add_grant(self, grant_id="g1", *, reader="adam", approver="olga", group="gx", conversations=("c1",),
                  granted=-1, expires=6, **changes):
        self.grants.add({
            "id": grant_id, "type": "conversation_access_grant", "scope_key": f"group:{group}",
            "scope_type": "group", "scope_id": group, "status": "active", "approval_id": "a1",
            "coverage": {"mode": "conversations", "conversation_ids": list(conversations)},
            "grantee": {"user_id": reader, "email": f"{reader}@example.test"},
            "approved_by": {"user_id": approver, "email": f"{approver}@example.test"},
            "justification": "Audit", "case_number": "24-1",
            "granted_at": days_from_now(granted), "expires_at": days_from_now(expires), **changes,
        })

    def add_conversation(self, conversation_id="c1", *messages, **changes):
        self.conversations.add({"id": conversation_id, "user_id": "sam", "title": "Bank records", **changes})
        for index, message in enumerate(messages):
            self.messages.add({
                "id": f"{conversation_id}-m{index}", "conversation_id": conversation_id,
                "timestamp": f"2026-12-01T10:{index:02d}:00", **message,
            })

    def set_agreement(self, version=1, group="gx", **changes):
        self.settings["enable_group_workspace_agreements"] = True
        self.groups[group]["workspace_agreement"] = {
            "enabled": True, "version": version, "text": f"Words {version}.", "ask_on": ["open"], **changes,
        }

    def accept(self, user="adam", group="gx"):
        """Accept the group's current text through the application's own code."""
        agreement = importlib.import_module("functions_workspace_agreement")
        policy = importlib.import_module("functions_workspace_agreement_policy")
        agreement.record_acceptance(self.groups[group], user, policy.current_agreement(self.groups[group], self.settings))

    def resolve(self, reader="adam", conversation_id="c1", *, scope_type="group", group="gx"):
        return self.access.resolve_conversation_content_access(reader, scope_type, group, conversation_id)

    def read(self, *args, **kwargs):
        return self.view.read_granted_conversation(self.resolve(*args, **kwargs))

    def activities(self):
        return [item["activity_type"] for item in self.activity.items.values()]
