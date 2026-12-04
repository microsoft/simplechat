#!/usr/bin/env python3
# test_m365_enterprise_connections.py
"""
Functional test for the Microsoft 365 Enterprise Connection switches.
Version: 0.261.557
Implemented in: 0.261.557

This test ensures that Admin Settings > Enterprise Connections is the one bound on
Microsoft 365: a source is on only while an enabled global action allows it, a switch
creates, adopts and turns off the global action behind it, personal and group actions
can be saved and run only inside that bound, and sign-in asks only for the permissions
the allowed operations need.
"""

import os
import sys
from pathlib import Path

import pytest
from flask import Flask

APP_DIR = Path(__file__).resolve().parents[1] / "application" / "single_app"
sys.path.insert(0, str(APP_DIR))
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import functions_global_actions as global_actions  # noqa: E402
import functions_m365_connections as connections  # noqa: E402
import functions_m365_enterprise as enterprise  # noqa: E402
import functions_m365_execution as execution  # noqa: E402
from functions_m365_operations import get_m365_default_config  # noqa: E402
from json_schema_validation import normalize_m365_action_payload  # noqa: E402
from test_support.m365_enterprise import set_m365_source_policy  # noqa: E402

pytestmark = pytest.mark.m365_enterprise_policy


def typed_action(action_type, capabilities=None, **fields):
    config = get_m365_default_config(action_type)
    if capabilities is not None:
        config["additionalFields"]["m365_capabilities"] = {
            key: key in capabilities for key in config["additionalFields"]["m365_capabilities"]
        }
    return {"id": f"{action_type}-id", "name": action_type, "is_enabled": True, **config, **fields}


class GlobalActionStore:
    """The global action functions the switches call, over a list instead of Cosmos."""

    def __init__(self, actions=()):
        self.actions = [dict(action) for action in actions]
        self.saved = []

    def get_global_actions(self, include_disabled=False, **_kwargs):
        return [
            dict(action) for action in self.actions
            if include_disabled or action.get("is_enabled") is not False
        ]

    def save_global_action(self, action_data, user_id=None, managed=False):
        assert managed is True, "Only the switches write global Microsoft 365 actions."
        normalized = normalize_m365_action_payload(action_data)
        normalized.setdefault("id", f"{normalized['type']}-created")
        self.saved.append(normalized)
        self.actions = [action for action in self.actions if action["id"] != normalized["id"]] + [normalized]
        return normalized

    def update_global_action_enabled(self, action_id, is_enabled, user_id=None):
        for action in self.actions:
            if action["id"] == action_id:
                action["is_enabled"] = is_enabled
        return None


@pytest.fixture
def store(monkeypatch):
    def install(actions=()):
        fake = GlobalActionStore(actions)
        for name in ("get_global_actions", "save_global_action", "update_global_action_enabled"):
            monkeypatch.setattr(global_actions, name, getattr(fake, name))
        enterprise.forget_m365_source_policy()
        return fake
    return install


def test_policy_is_the_union_of_enabled_global_actions():
    policy = enterprise.m365_source_policy_from_actions([
        typed_action("m365_email", {"get_my_messages"}),
        typed_action("m365_calendar", {"get_my_events", "create_calendar_invite"}, is_enabled=False),
        typed_action("m365_onedrive", set()),
        typed_action("m365_sharepoint"),
        {"id": "mcp", "type": "mcp", "is_enabled": True},
    ])
    assert policy["email"] == frozenset({"get_my_messages"})
    assert "calendar" not in policy, "A disabled action allows nothing."
    assert "onedrive" not in policy, "An action with every operation off allows nothing."
    assert "search_files" in policy["spo"]
    assert enterprise.m365_enabled_sources(policy) == ["email", "spo"]


def test_legacy_microsoft_graph_action_still_counts_by_operation():
    from functions_msgraph_operations import MSGRAPH_CAPABILITY_DEFINITIONS

    # A legacy action leaves an operation it does not mention on, so name every one.
    capabilities = {definition["key"]: definition["key"] == "get_my_events" for definition in MSGRAPH_CAPABILITY_DEFINITIONS}
    legacy = {
        "id": "graph", "type": "msgraph", "is_enabled": True,
        "additionalFields": {"msgraph_capabilities": capabilities},
    }
    policy = enterprise.m365_source_policy_from_actions([legacy])
    assert "get_my_events" in policy.get("calendar", ())
    assert "email" not in policy


def test_operations_outside_the_bound_are_dropped_everywhere(monkeypatch):
    set_m365_source_policy(monkeypatch, {"email": {"get_my_messages"}})
    personal = typed_action("m365_email", {"get_my_messages", "send_mail", "mark_message_as_read"})
    assert enterprise.restrict_m365_functions("m365_email", ["get_my_messages", "send_mail"]) == ["get_my_messages"]
    assert enterprise.restrict_m365_functions("m365_calendar", ["get_my_events"]) == []
    # The execution preflight builds every effective manifest from this.
    assert execution._manifest_functions(personal) == ["get_my_messages"]


def test_personal_and_group_actions_need_their_source_on(monkeypatch):
    set_m365_source_policy(monkeypatch, {"email": {"get_my_messages"}})
    enterprise.require_m365_action_source_enabled(typed_action("m365_email"))
    enterprise.require_m365_action_source_enabled({"type": "openapi"})
    with pytest.raises(enterprise.M365SourceNotEnabled) as raised:
        enterprise.require_m365_action_source_enabled(typed_action("m365_calendar"))
    assert raised.value.code == "m365_source_not_enabled"
    assert isinstance(raised.value, ValueError), "Action save routes answer it as a 400."
    with pytest.raises(enterprise.M365SourceNotEnabled):
        enterprise.require_m365_sources_enabled(["email", "spo"])


def test_global_microsoft_365_actions_have_one_writer():
    with pytest.raises(ValueError, match="Enterprise Connections"):
        global_actions.save_global_action(typed_action("m365_email"), user_id="admin")


def test_sign_in_asks_only_for_what_allowed_operations_need(monkeypatch):
    set_m365_source_policy(monkeypatch, {"email": {"get_my_messages"}, "calendar": {"get_my_events"}})
    assert set(connections.m365_connect_scope_names("email")) == {"User.Read", "Mail.Read"}
    assert "Calendars.ReadWrite" not in connections.m365_connect_scope_names("calendar")

    set_m365_source_policy(monkeypatch, {"email": {"get_my_messages", "send_mail", "search_users"}})
    assert set(connections.m365_connect_scope_names("email")) == {
        "User.Read", "Mail.Read", "Mail.Send", "Mail.ReadWrite", "User.ReadBasic.All",
    }
    # Someone who connected while Email was read-only is asked to reconnect for the rest.
    missing = connections.m365_missing_source_scopes(
        ["email"], ["https://graph.microsoft.com/User.Read", "https://graph.microsoft.com/Mail.Read"],
    )
    assert missing == {"email": ["Mail.ReadWrite", "Mail.Send", "User.ReadBasic.All"]}
    assert connections.m365_missing_source_scopes(["calendar"], []) == {}, "A source that is off needs nothing."


def test_turning_a_source_on_creates_its_global_action(store):
    fake = store()
    result = enterprise.save_m365_enterprise_source(
        "email", {"enabled": True, "capabilities": {"send_mail": False, "mark_message_as_read": False}}, "admin",
    )
    saved = fake.saved[-1]
    assert saved["type"] == "m365_email"
    assert saved["managed_by"] == enterprise.ENTERPRISE_CONNECTION_MANAGER
    assert saved["is_enabled"] is True
    assert saved["additionalFields"]["m365_capabilities"]["send_mail"] is False
    email = next(source for source in result["sources"] if source["source"] == "email")
    assert email["enabled"] is True and email["action_id"] == saved["id"]
    assert enterprise.get_m365_source_policy()["email"] == frozenset({"get_my_messages"})


def test_switch_adopts_an_existing_global_action_and_turns_every_one_off(store):
    older = typed_action("m365_calendar", id="calendar-old", created_at="2026-01-01")
    newer = typed_action("m365_calendar", id="calendar-new", created_at="2026-06-01")
    fake = store([older, newer])
    view = enterprise.describe_m365_enterprise_connection()
    calendar = next(source for source in view["sources"] if source["source"] == "calendar")
    assert calendar["action_id"] == "calendar-old"
    assert [action["id"] for action in calendar["other_actions"]] == ["calendar-new"]

    enterprise.save_m365_enterprise_source("calendar", {"enabled": False}, "admin")
    assert fake.saved[-1]["id"] == "calendar-old" and fake.saved[-1]["is_enabled"] is False
    assert all(action["is_enabled"] is False for action in fake.actions)
    assert "calendar" not in enterprise.get_m365_source_policy()

    enterprise.save_m365_enterprise_source("calendar", {"enabled": True}, "admin")
    assert fake.saved[-1]["id"] == "calendar-old", "Turning it back on keeps the action agents reference."
    assert enterprise.m365_enabled_sources() == ["calendar"]


def test_switch_options_are_validated_before_anything_is_written(store):
    fake = store()
    for change, code in (
        ({"enabled": "yes"}, "enabled_invalid"),
        ({"enabled": True, "capabilities": {"delete_everything": True}}, "capabilities_invalid"),
        ({"enabled": True, "maximum_sharing_acknowledgement": "forever"}, "sharing_invalid"),
        ({"enabled": True, "delivery": {"mode": "auto_send"}}, "delivery_not_offered"),
        ({"enabled": True, "unexpected": 1}, "unexpected_fields"),
    ):
        with pytest.raises(enterprise.M365EnterpriseChangeRefused) as raised:
            enterprise.save_m365_enterprise_source("onedrive", change, "admin")
        assert raised.value.code == code
        assert str(raised.value) == enterprise.M365_ENTERPRISE_CHANGE_MESSAGES[code]
    with pytest.raises(enterprise.M365EnterpriseChangeRefused) as raised:
        enterprise.save_m365_enterprise_source("email", {"enabled": True, "delivery": {"delay_seconds": 3}}, "admin")
    assert raised.value.code == "delivery_delay_invalid"
    with pytest.raises(LookupError):
        enterprise.save_m365_enterprise_source("teams", {"enabled": True}, "admin")
    assert fake.saved == []


def test_the_admin_routes_never_answer_with_exception_text():
    import ast

    source = (APP_DIR / "route_backend_enterprise_connections.py").read_text(encoding="utf-8")
    calls = [
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str"
    ]
    assert calls == [], "A refusal is answered with M365_ENTERPRISE_CHANGE_MESSAGES by code."


def test_delivery_options_reach_the_saved_action(store):
    fake = store()
    enterprise.save_m365_enterprise_source(
        "email",
        {"enabled": True, "maximum_sharing_acknowledgement": "today",
         "delivery": {"mode": "draft_delayed", "delay_seconds": 120}},
        "admin",
    )
    fields = fake.saved[-1]["additionalFields"]
    assert fields["maximum_sharing_acknowledgement"] == "today"
    assert fields["msgraph_mail_send_mode"] == "draft_delayed"
    assert fields["msgraph_mail_delay_seconds"] == 120


def test_action_type_lists_follow_the_bound(monkeypatch):
    import route_backend_plugins

    set_m365_source_policy(monkeypatch, {"email": {"get_my_messages"}})
    app = Flask("enterprise-types", root_path=str(APP_DIR))
    with app.test_request_context("/"):
        workspace = route_backend_plugins.get_plugin_types(m365_scope="workspace").get_json()
        organization = route_backend_plugins.get_plugin_types(m365_scope="global").get_json()
    workspace_m365 = {entry["type"]: entry for entry in workspace if entry["type"].startswith("m365_")}
    assert list(workspace_m365) == ["m365_email"]
    assert [item["function_name"] for item in workspace_m365["m365_email"]["capabilities"]] == ["get_my_messages"]
    assert not [entry for entry in organization if entry["type"].startswith("m365_")]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
