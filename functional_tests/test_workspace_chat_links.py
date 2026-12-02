# test_workspace_chat_links.py
"""
Functional tests for workspace chat launch links.
Version: 0.261.523
Implemented in: 0.261.473
Whole-workspace and reasoning support: 0.261.474
Owners, links without documents, the admin switch and builder options: 0.261.523

These tests verify strict configuration capture, selectable lifetimes, exact
recipient authorization, send-time binding, owner-scoped management (personal,
group, public and global links), links without documents, the enable_chat_links
switch, and the builder options each owner is offered.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from azure.cosmos._cosmos_responses import CosmosDict


APP_DIR = Path(__file__).resolve().parents[1] / "application" / "single_app"
ROOT_DIR = Path(__file__).resolve().parents[1]
FIXED_NOW = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
REFERENCE_A = "ABCDEFGHIJKLMNOPQRSTUV"
REFERENCE_B = "WXYZ0123456789abcdefgh"


class FakePages:
    def __init__(self, rows, continuation_token=None):
        self.rows = rows
        self.continuation_token = continuation_token
        self._read = False

    def __iter__(self):
        return self

    def __next__(self):
        if self._read:
            raise StopIteration
        self._read = True
        self.continuation_token = None
        return [dict(row) for row in self.rows]


class FakeQuery:
    def __init__(self, rows, continuation_token=None):
        self.rows = rows
        self.continuation_token = continuation_token

    def by_page(self, continuation_token=None):
        assert continuation_token in (None, self.continuation_token)
        return FakePages(self.rows, self.continuation_token)


class FakeChatLinkContainer:
    def __init__(self):
        self.items = {}
        self.create_count = 0
        self.query_token = None
        self.last_query = None

    def create_item(self, body):
        from azure.cosmos.exceptions import CosmosResourceExistsError

        self.create_count += 1
        if body["id"] in self.items:
            raise CosmosResourceExistsError(message="Collision")
        self.items[body["id"]] = dict(body)
        return CosmosDict(body, response_headers={})

    def read_item(self, item, partition_key):
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        assert item == partition_key
        if item not in self.items:
            raise CosmosResourceNotFoundError(message="Missing")
        return CosmosDict(self.items[item], response_headers={})

    def delete_item(self, item, partition_key):
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        assert item == partition_key
        if item not in self.items:
            raise CosmosResourceNotFoundError(message="Missing")
        del self.items[item]

    def query_items(self, **kwargs):
        self.last_query = kwargs
        rows = list(self.items.values())
        parameters = {
            item["name"]: item["value"]
            for item in kwargs.get("parameters", [])
        }
        # Mirrors the owner condition list_chat_links builds: a version 1 link has no owner and
        # belongs to its creator's personal links.
        owner_kind = parameters.get("@owner_kind")
        owner_id = parameters.get("@owner_id")
        if owner_kind == "personal":
            rows = [
                row for row in rows
                if (row.get("owner") or {}).get("id") == owner_id
                or ("owner" not in row and row["created_by_user_id"] == owner_id)
            ]
        elif owner_kind:
            rows = [
                row for row in rows
                if (row.get("owner") or {}).get("kind") == owner_kind
                and (owner_kind == "global" or row["owner"].get("id") == owner_id)
            ]
        rows.sort(key=lambda row: row["created_at"], reverse=True)
        return FakeQuery(rows, self.query_token)


def dependency(monkeypatch, name, **values):
    module = ModuleType(name)
    module.__dict__.update(values)
    monkeypatch.setitem(sys.modules, name, module)
    return module


@pytest.fixture
def chat_links(monkeypatch):
    monkeypatch.syspath_prepend(str(APP_DIR))
    monkeypatch.delitem(sys.modules, "functions_chat_links", raising=False)
    container = FakeChatLinkContainer()
    settings = {
        "enable_user_workspace": True,
        "enable_group_workspaces": True,
        "enable_public_workspaces": True,
    }
    groups = {
        "group-1": {
            "id": "group-1", "name": "Policy team",
            "owner": {"id": "group-owner"}, "admins": ["group-admin"],
            "documentManagers": ["group-manager"], "users": [{"userId": "group-member"}],
        },
        "group-2": {
            "id": "group-2", "name": "Finance",
            "owner": {"id": "finance-owner"}, "admins": [], "documentManagers": [], "users": [],
        },
    }
    public_workspaces = {
        "public-1": {
            "id": "public-1", "name": "Policy library",
            "owner": {"userId": "public-owner"}, "admins": ["public-admin"], "documentManagers": [],
        },
    }
    dependency(monkeypatch, "config", cosmos_chat_links_container=container)

    @contextmanager
    def strict_source_authority():
        yield

    access = dependency(monkeypatch, "content_screening.access")
    access.strict_source_authority = strict_source_authority
    contracts = dependency(monkeypatch, "content_screening.contracts")
    for name in (
        "DocumentHeldError",
        "ScreeningConflictError",
        "SourceAuthorityUnavailableError",
        "SourceAuthorityUnverifiedError",
    ):
        setattr(contracts, name, type(name, (Exception,), {}))

    agents = {
        "global:global:agent-1": {
            "id": "agent-1",
            "name": "Planner",
            "display_name": "Planner",
            "catalog_key": "global:global:agent-1",
            "scope_type": "global",
            "scope_id": None,
            "assigned_knowledge": {"enabled": False},
        },
        "personal:creator-1:agent-2": {
            "id": "agent-2",
            "name": "Mine",
            "display_name": "Mine",
            "catalog_key": "personal:creator-1:agent-2",
            "scope_type": "personal",
            "scope_id": "creator-1",
        },
        "group:group-1:agent-3": {
            "id": "agent-3",
            "name": "Team helper",
            "display_name": "Team helper",
            "catalog_key": "group:group-1:agent-3",
            "scope_type": "group",
            "scope_id": "group-1",
        },
        "global:global:agent-4": {
            "id": "agent-4",
            "name": "Own knowledge",
            "display_name": "Own knowledge",
            "catalog_key": "global:global:agent-4",
            "scope_type": "global",
            "scope_id": None,
            "assigned_knowledge": {"enabled": True, "allow_user_workspace_context": False},
        },
    }
    dependency(
        monkeypatch,
        "functions_agent_catalog",
        build_accessible_agent_catalog=lambda user_id, **kwargs: list(agents.values()),
        build_agent_catalog_key=lambda agent: str(agent.get("catalog_key") or ""),
        is_chat_agent_allowed_by_governance=lambda *args, **kwargs: True,
    )
    dependency(monkeypatch, "functions_appinsights", log_event=Mock())
    models = [
        {
            "selection_key": "global:global:endpoint-1:model-1",
            "display_name": "Example model",
            "deployment_name": "deployment-1",
            "model_id": "model-1",
            "endpoint_id": "endpoint-1",
            "provider": "aoai",
            "scope_type": "global",
            "scope_id": "global",
            "reasoning_capabilities": {
                "status": "supported",
                "efforts": ["low", "medium", "high"],
                "default_effort": "medium",
            },
        },
        {
            "selection_key": "personal:creator-1:endpoint-2:model-2",
            "display_name": "My model",
            "deployment_name": "deployment-2",
            "model_id": "model-2",
            "endpoint_id": "endpoint-2",
            "provider": "aoai",
            "scope_type": "personal",
            "scope_id": "creator-1",
        },
    ]
    dependency(
        monkeypatch,
        "functions_chat_model_catalog",
        build_chat_model_catalog=lambda **kwargs: [dict(model) for model in models],
    )
    dependency(
        monkeypatch,
        "functions_document_source_discovery",
        source_catalog=lambda *args, **kwargs: [
            {"kind": "personal", "id": None, "name": "My workspace"},
            {"kind": "group", "id": "group-1", "name": "Policy team"},
            {"kind": "public", "id": "public-1", "name": "Policy library"},
        ],
        admit_document_source_selection=lambda value, *args, **kwargs: (value, value["sources"]),
    )

    def role_in_group(group, user_id):
        if not group:
            return None
        if group["owner"]["id"] == user_id:
            return "Owner"
        if user_id in group["admins"]:
            return "Admin"
        if user_id in group["documentManagers"]:
            return "DocumentManager"
        return "User" if any(item["userId"] == user_id for item in group["users"]) else None

    def role_in_public(workspace, user_id):
        if not workspace:
            return None
        if workspace["owner"]["userId"] == user_id:
            return "Owner"
        return "Admin" if user_id in workspace["admins"] else "User"

    dependency(
        monkeypatch,
        "functions_group",
        get_user_groups=lambda user_id: [{"id": "group-1", "name": "Policy team"}],
        find_group_by_id=lambda group_id: groups.get(group_id),
        get_user_role_in_group=role_in_group,
        search_all_groups=lambda query, limit=10: [
            group for group in groups.values() if query.lower() in group["name"].lower()
        ][:limit],
    )
    dependency(
        monkeypatch,
        "functions_public_workspaces",
        find_public_workspace_by_id=lambda workspace_id: public_workspaces.get(workspace_id),
        get_user_role_in_public_workspace=role_in_public,
    )
    dependency(
        monkeypatch,
        "functions_settings",
        get_settings=lambda: settings,
        get_user_settings=lambda user_id: {"settings": {}},
    )
    module = importlib.import_module("functions_chat_links")
    return SimpleNamespace(
        module=module,
        container=container,
        agents=agents,
        settings=settings,
        groups=groups,
    )


def payload(lifetime_days=90):
    return {
        "routing": {
            "kind": "agent",
            "selection_key": "global:global:agent-1",
        },
        "workspace": {"kind": "personal"},
        "document_source_selection": {
            "version": 1,
            "mode": "selected",
            "sources": [{
                "kind": "document",
                "id": "document-1",
                "scope": {"kind": "personal"},
            }],
        },
        "lifetime_days": lifetime_days,
        "reasoning_effort": None,
    }


def whole(workspace):
    return {"version": 1, "mode": "selected", "sources": [{"kind": "workspace", "scope": workspace}]}


def no_documents(selection_key="global:global:agent-1", kind="agent"):
    return {
        "routing": {"kind": kind, "selection_key": selection_key},
        "workspace": None,
        "document_source_selection": None,
        "lifetime_days": 90,
        "reasoning_effort": None,
    }


def fixed_references(chat_links, monkeypatch, *references):
    remaining = iter(references or (REFERENCE_A, REFERENCE_B))
    monkeypatch.setattr(chat_links.module.secrets, "token_urlsafe", lambda length: next(remaining))


def test_chat_link_contract_is_exact_and_lifetime_is_explicit(chat_links):
    normalized = chat_links.module.normalize_chat_link_configuration(payload())
    assert normalized["lifetime_days"] == 90
    assert normalized["document_source_selection"]["mode"] == "selected"
    assert chat_links.module.normalize_chat_link_configuration(
        payload(None)
    )["lifetime_days"] is None

    for invalid in (
        {"version": 1, "mode": "all", "sources": []},
        {
            "version": 1,
            "mode": "selected",
            "sources": [{
                "kind": "tag",
                "tag": "policy",
                "scope": {"kind": "personal"},
            }],
        },
    ):
        value = payload()
        value["document_source_selection"] = invalid
        with pytest.raises(chat_links.module.ChatLinkValidationError):
            chat_links.module.normalize_chat_link_configuration(value)

    mixed = payload()
    mixed["document_source_selection"]["sources"].append({
        "kind": "document",
        "id": "document-2",
        "scope": {"kind": "group", "id": "group-1"},
    })
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.normalize_chat_link_configuration(mixed)

    # A workspace and its documents come together or not at all.
    half = payload()
    half["document_source_selection"] = None
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.normalize_chat_link_configuration(half)


@pytest.mark.parametrize("workspace", [
    {"kind": "personal"},
    {"kind": "group", "id": "group-1"},
    {"kind": "public", "id": "public-1"},
])
def test_whole_workspace_sources_are_allowed(chat_links, workspace, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    value = payload()
    value["workspace"] = workspace
    value["document_source_selection"] = whole(workspace)
    normalized = chat_links.module.normalize_chat_link_configuration(value)
    assert normalized["document_source_selection"]["sources"] == [{
        "kind": "workspace",
        "scope": workspace,
    }]
    # A group's or public workspace's documents are linked from that workspace's own links.
    owner, creator = {
        "personal": ({"kind": "personal", "id": "creator-1"}, "creator-1"),
        "group": ({"kind": "group", "id": "group-1"}, "group-admin"),
        "public": ({"kind": "public", "id": "public-1"}, "public-owner"),
    }[workspace["kind"]]
    created = chat_links.module.create_chat_link(
        creator,
        value,
        owner=owner,
        now=FIXED_NOW,
    )
    assert created["projection"]["workspace"]["kind"] == workspace["kind"]
    assert created["projection"]["all_documents"] is True
    assert created["projection"]["owner"] == owner


def test_creation_uses_opaque_reference_and_selected_lifetime(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch)
    created = chat_links.module.create_chat_link(
        "creator-1",
        payload(90),
        now=FIXED_NOW,
    )
    record = chat_links.container.items[REFERENCE_A]
    assert record["id"] == REFERENCE_A
    assert record["schema_version"] == 2
    assert record["owner"] == {"kind": "personal", "id": "creator-1"}
    assert record["ttl"] == 90 * 24 * 60 * 60
    assert record["expires_at"] == "2027-02-22T12:00:00Z"
    assert created["projection"]["document_count"] == 1
    assert "instructions" not in created["projection"]

    never = chat_links.module.create_chat_link(
        "creator-1",
        payload(None),
        now=FIXED_NOW,
    )
    record = chat_links.container.items[REFERENCE_B]
    assert record["expires_at"] is None and "ttl" not in record
    assert never["projection"]["lifetime_days"] is None


def test_whole_workspace_projection_reports_all_documents(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    value = payload()
    value["document_source_selection"] = whole({"kind": "personal"})
    created = chat_links.module.create_chat_link(
        "creator-1",
        value,
        now=FIXED_NOW,
    )
    assert created["projection"]["all_documents"] is True
    assert created["projection"]["document_count"] is None
    assert created["projection"]["reasoning_effort"] is None


def test_reference_collision_retries_without_reusing_an_item(chat_links, monkeypatch):
    chat_links.container.items[REFERENCE_A] = {"id": REFERENCE_A}
    fixed_references(chat_links, monkeypatch)
    created = chat_links.module.create_chat_link(
        "creator-1",
        payload(),
        now=FIXED_NOW,
    )
    assert created["record"]["id"] == REFERENCE_B
    assert chat_links.container.items[REFERENCE_A] == {"id": REFERENCE_A}


def test_expiry_and_missing_permission_are_fail_closed(chat_links):
    chat_links.container.items[REFERENCE_A] = {
        "id": REFERENCE_A,
        "record_type": chat_links.module.CHAT_LINK_RECORD_TYPE,
        "schema_version": 1,
        "created_by_user_id": "creator-1",
        "created_at": "2026-11-01T00:00:00Z",
        "expires_at": "2026-11-02T00:00:00Z",
        "ttl": 86400,
        **payload(1),
    }
    # One-day is intentionally not a supported stored lifetime.
    with pytest.raises(chat_links.module.ChatLinkUnavailableError):
        chat_links.module.resolve_chat_link(
            REFERENCE_A,
            "recipient-1",
            now=FIXED_NOW,
        )

    valid = chat_links.module.create_chat_link(
        "creator-1",
        {**payload(90), "lifetime_days": 90},
        now=FIXED_NOW,
        container=chat_links.container,
    )
    chat_links.agents.clear()
    with pytest.raises(chat_links.module.ChatLinkPermissionError):
        chat_links.module.resolve_chat_link(
            valid["record"]["id"],
            "recipient-1",
        )


def test_exact_configuration_is_bound_again_at_send_time(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    created = chat_links.module.create_chat_link(
        "creator-1",
        payload(),
        now=FIXED_NOW,
    )
    request = {
        **payload(),
        "chat_link_reference": created["record"]["id"],
        "agent_info": {
            "catalog_key": "global:global:agent-1",
            "id": "agent-1",
            "name": "Planner",
            "is_global": True,
            "is_group": False,
        },
    }
    request.pop("routing")
    request.pop("workspace")
    request.pop("lifetime_days")
    assert chat_links.module.authorize_chat_link_request(
        request,
        "creator-1",
    )["record"]["id"] == created["record"]["id"]

    request["document_source_selection"]["sources"][0]["id"] = "document-2"
    with pytest.raises(chat_links.module.ChatLinkConflictError):
        chat_links.module.authorize_chat_link_request(request, "creator-1")


def test_model_link_requires_the_exact_multi_endpoint_identity(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    value = payload()
    value["routing"] = {
        "kind": "model",
        "selection_key": "global:global:endpoint-1:model-1",
    }
    value["reasoning_effort"] = "high"
    created = chat_links.module.create_chat_link(
        "creator-1",
        value,
        now=FIXED_NOW,
    )
    assert created["record"]["reasoning_effort"] == "high"
    assert created["record"]["_reasoning_effort_bound"] is True
    request = {
        "chat_link_reference": created["record"]["id"],
        "document_source_selection": value["document_source_selection"],
        "agent_info": None,
        "model_deployment": "deployment-1",
        "model_id": "model-1",
        "model_endpoint_id": "endpoint-1",
        "model_provider": "aoai",
        "model_scope_type": "global",
        "model_scope_id": "global",
        "reasoning_effort": "high",
    }
    chat_links.module.authorize_chat_link_request(request, "creator-1")
    request["model_endpoint_id"] = "endpoint-2"
    with pytest.raises(chat_links.module.ChatLinkConflictError):
        chat_links.module.authorize_chat_link_request(request, "creator-1")

    request["model_endpoint_id"] = "endpoint-1"
    request["reasoning_effort"] = "medium"
    with pytest.raises(chat_links.module.ChatLinkConflictError):
        chat_links.module.authorize_chat_link_request(request, "creator-1")


def test_model_link_rejects_an_unsupported_reasoning_effort(chat_links):
    value = payload()
    value["routing"] = {
        "kind": "model",
        "selection_key": "global:global:endpoint-1:model-1",
    }
    value["reasoning_effort"] = "xhigh"
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.create_chat_link(
            "creator-1",
            value,
            now=FIXED_NOW,
        )


def test_legacy_link_without_reasoning_remains_readable(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    created = chat_links.module.create_chat_link(
        "creator-1",
        payload(),
        now=FIXED_NOW,
    )
    legacy = dict(chat_links.container.items[REFERENCE_A])
    legacy.pop("reasoning_effort")
    chat_links.container.items[REFERENCE_A] = legacy

    resolved = chat_links.module.resolve_chat_link(
        created["record"]["id"],
        "creator-1",
    )
    assert resolved["record"]["reasoning_effort"] is None
    assert resolved["record"]["_reasoning_effort_bound"] is False
    assert resolved["projection"]["reasoning_effort_bound"] is False


def test_version_one_links_stay_their_creators_personal_links(chat_links):
    """Links made before owners existed keep opening, and list and revoke as personal links."""
    chat_links.container.items[REFERENCE_A] = {
        "id": REFERENCE_A,
        "record_type": chat_links.module.CHAT_LINK_RECORD_TYPE,
        "schema_version": 1,
        "created_by_user_id": "creator-1",
        "created_at": "2026-11-20T00:00:00Z",
        "expires_at": None,
        "lifetime_days": None,
        **{key: value for key, value in payload(None).items() if key != "lifetime_days"},
        "workspace": {"kind": "group", "id": "group-1"},
        "document_source_selection": whole({"kind": "group", "id": "group-1"}),
    }
    resolved = chat_links.module.resolve_chat_link(REFERENCE_A, "group-member", now=FIXED_NOW)
    assert resolved["record"]["owner"] == {"kind": "personal", "id": "creator-1"}
    assert resolved["projection"]["audience"] == "access"

    listed = chat_links.module.list_chat_links(
        owner={"kind": "personal", "id": "creator-1"}, now=FIXED_NOW,
    )
    assert [link["reference"] for link in listed["links"]] == [REFERENCE_A]
    assert listed["links"][0]["owner"] == {"kind": "personal", "id": "creator-1"}
    assert "ARRAY_CONTAINS(@schema_versions, c.schema_version)" in chat_links.container.last_query["query"]

    with pytest.raises(chat_links.module.ChatLinkUnavailableError):
        chat_links.module.revoke_chat_link(REFERENCE_A, "group-admin")
    chat_links.module.revoke_chat_link(REFERENCE_A, "creator-1")
    assert REFERENCE_A not in chat_links.container.items


def test_a_link_without_documents_opens_with_only_its_agent(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    created = chat_links.module.create_chat_link("creator-1", no_documents(), now=FIXED_NOW)
    record = chat_links.container.items[REFERENCE_A]
    assert record["workspace"] is None and record["document_source_selection"] is None
    assert created["projection"]["workspace"] is None
    assert created["projection"]["document_count"] == 0
    assert created["projection"]["all_documents"] is False

    resolved = chat_links.module.resolve_chat_link(REFERENCE_A, "recipient-1")
    assert resolved["projection"]["document_source_selection"] is None

    agent_info = {"catalog_key": "global:global:agent-1", "id": "agent-1", "is_global": True, "is_group": False}
    request = {"chat_link_reference": REFERENCE_A, "agent_info": agent_info}
    chat_links.module.authorize_chat_link_request(request, "recipient-1")
    # Choosing documents departs from the link.
    request["document_source_selection"] = whole({"kind": "personal"})
    with pytest.raises(chat_links.module.ChatLinkConflictError):
        chat_links.module.authorize_chat_link_request(request, "recipient-1")


def test_an_agent_with_its_own_knowledge_can_be_linked_only_without_documents(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    with_documents = payload()
    with_documents["routing"]["selection_key"] = "global:global:agent-4"
    with pytest.raises(chat_links.module.ChatLinkUnavailableError):
        chat_links.module.create_chat_link("creator-1", with_documents, now=FIXED_NOW)
    created = chat_links.module.create_chat_link(
        "creator-1", no_documents("global:global:agent-4"), now=FIXED_NOW,
    )
    assert created["projection"]["routing"]["display_name"] == "Own knowledge"


def test_the_audience_says_who_a_personal_link_works_for(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A, REFERENCE_B, "CDEFGHIJKLMNOPQRSTUVWX")
    personal_agent = chat_links.module.create_chat_link(
        "creator-1", no_documents("personal:creator-1:agent-2"), now=FIXED_NOW,
    )
    assert personal_agent["projection"]["audience"] == "creator"
    personal_documents = chat_links.module.create_chat_link("creator-1", payload(), now=FIXED_NOW)
    assert personal_documents["projection"]["audience"] == "shared_documents"
    whole_workspace = payload()
    whole_workspace["document_source_selection"] = whole({"kind": "personal"})
    assert chat_links.module.create_chat_link(
        "creator-1", whole_workspace, now=FIXED_NOW,
    )["projection"]["audience"] == "access"


def test_only_a_groups_owner_and_admins_manage_its_links(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch)
    owner = {"kind": "group", "id": "group-1"}
    value = payload()
    value["workspace"] = {"kind": "group", "id": "group-1"}
    value["document_source_selection"] = whole(value["workspace"])
    for user in ("group-manager", "group-member", "outsider"):
        with pytest.raises(chat_links.module.ChatLinkManagerError):
            chat_links.module.create_chat_link(user, value, owner=owner, now=FIXED_NOW)

    created = chat_links.module.create_chat_link(
        "group-admin", value, owner=owner, creator_display_name="  Group Admin  ", now=FIXED_NOW,
    )
    assert created["record"]["created_by_display_name"] == "Group Admin"
    listed = chat_links.module.list_chat_links(owner=owner, now=FIXED_NOW)
    assert [link["reference"] for link in listed["links"]] == [REFERENCE_A]
    assert listed["links"][0]["created_by_display_name"] == "Group Admin"
    assert "created_by_user_id" not in listed["links"][0]

    # Another manager of the group revokes it; a member cannot, and is told it is unavailable.
    with pytest.raises(chat_links.module.ChatLinkUnavailableError):
        chat_links.module.revoke_chat_link(REFERENCE_A, "group-member")
    chat_links.module.revoke_chat_link(REFERENCE_A, "group-owner")
    assert REFERENCE_A not in chat_links.container.items


def test_a_group_link_uses_only_that_group_and_shared_agents(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch)
    owner = {"kind": "group", "id": "group-1"}
    other_group = payload()
    other_group["workspace"] = {"kind": "public", "id": "public-1"}
    other_group["document_source_selection"] = whole(other_group["workspace"])
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.create_chat_link("group-owner", other_group, owner=owner, now=FIXED_NOW)
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.create_chat_link(
            "group-owner", no_documents("personal:creator-1:agent-2"), owner=owner, now=FIXED_NOW,
        )
    group_agent = chat_links.module.create_chat_link(
        "group-owner", no_documents("group:group-1:agent-3"), owner=owner, now=FIXED_NOW,
    )
    assert group_agent["projection"]["owner"] == owner


def test_personal_links_use_only_your_own_workspace(chat_links):
    value = payload()
    value["workspace"] = {"kind": "group", "id": "group-1"}
    value["document_source_selection"] = whole(value["workspace"])
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.create_chat_link("group-member", value, now=FIXED_NOW)


def test_a_public_link_uses_only_global_agents_and_models(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch)
    owner = {"kind": "public", "id": "public-1"}
    with pytest.raises(chat_links.module.ChatLinkManagerError):
        chat_links.module.create_chat_link("reader", no_documents(), owner=owner, now=FIXED_NOW)
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.create_chat_link(
            "public-owner", no_documents("group:group-1:agent-3"), owner=owner, now=FIXED_NOW,
        )
    created = chat_links.module.create_chat_link(
        "public-admin",
        no_documents("global:global:endpoint-1:model-1", kind="model"),
        owner=owner,
        now=FIXED_NOW,
    )
    assert created["projection"]["routing"]["kind"] == "model"


def test_global_links_are_made_only_through_control_center(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch)
    owner = {"kind": "global"}
    with pytest.raises(chat_links.module.ChatLinkManagerError):
        chat_links.module.create_chat_link("admin-1", no_documents(), owner=owner, now=FIXED_NOW)

    # A whole group the administrator does not belong to: allowed, since everyone who opens the
    # link is checked for membership.
    finance = {"kind": "group", "id": "group-2"}
    value = payload()
    value["workspace"] = finance
    value["document_source_selection"] = whole(finance)
    created = chat_links.module.create_chat_link(
        "admin-1", value, owner=owner, control_center=True, now=FIXED_NOW,
    )
    assert created["projection"]["workspace"]["display_name"] == "Finance"
    assert created["record"]["owner"] == {"kind": "global"}

    documents = payload()
    documents["workspace"] = finance
    documents["document_source_selection"]["sources"][0]["scope"] = finance
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.create_chat_link("admin-1", documents, owner=owner, control_center=True, now=FIXED_NOW)
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.create_chat_link("admin-1", payload(), owner=owner, control_center=True, now=FIXED_NOW)
    with pytest.raises(chat_links.module.ChatLinkValidationError):
        chat_links.module.create_chat_link(
            "admin-1", no_documents("personal:creator-1:agent-2"), owner=owner, control_center=True, now=FIXED_NOW,
        )

    # Only the Control Center path revokes a global link.
    with pytest.raises(chat_links.module.ChatLinkUnavailableError):
        chat_links.module.revoke_chat_link(REFERENCE_A, "admin-1")
    chat_links.module.revoke_chat_link(REFERENCE_A, "admin-1", allow_admin=True)
    assert REFERENCE_A not in chat_links.container.items


def test_owner_requests_never_name_someone_elses_personal_links(chat_links):
    module = chat_links.module
    assert module.normalize_chat_link_owner_request(None, "user-1") == {"kind": "personal", "id": "user-1"}
    assert module.normalize_chat_link_owner_request({"kind": "personal"}, "user-1") == {"kind": "personal", "id": "user-1"}
    with pytest.raises(module.ChatLinkManagerError):
        module.normalize_chat_link_owner_request({"kind": "personal", "id": "user-2"}, "user-1")
    for invalid in ({"kind": "group"}, {"kind": "global", "id": "x"}, {"kind": "team", "id": "x"}, "personal"):
        with pytest.raises(module.ChatLinkValidationError):
            module.normalize_chat_link_owner_request(invalid, "user-1")
    with pytest.raises(module.ChatLinkManagerError):
        module.authorize_chat_link_owner("user-1", {"kind": "personal", "id": "user-2"})


def test_turning_chat_links_off_stops_creating_and_opening_them(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    chat_links.module.create_chat_link("creator-1", payload(), now=FIXED_NOW)
    chat_links.settings["enable_chat_links"] = False
    with pytest.raises(chat_links.module.ChatLinksDisabledError):
        chat_links.module.create_chat_link("creator-1", payload(), now=FIXED_NOW)
    with pytest.raises(chat_links.module.ChatLinksDisabledError):
        chat_links.module.resolve_chat_link(REFERENCE_A, "creator-1")
    with pytest.raises(chat_links.module.ChatLinksDisabledError):
        chat_links.module.chat_link_builder_options("creator-1", {"kind": "personal", "id": "creator-1"})
    # The link is kept and opens again once links are back on.
    chat_links.settings["enable_chat_links"] = True
    assert chat_links.module.resolve_chat_link(REFERENCE_A, "creator-1")["record"]["id"] == REFERENCE_A


def test_builder_options_offer_only_what_the_owner_may_use(chat_links):
    module = chat_links.module
    personal = module.chat_link_builder_options("creator-1", {"kind": "personal", "id": "creator-1"})
    assert {agent["selection_key"] for agent in personal["agents"]} == set(chat_links.agents)
    assert {model["selection_key"] for model in personal["models"]} == {
        "global:global:endpoint-1:model-1", "personal:creator-1:endpoint-2:model-2",
    }
    assert personal["workspaces"] == [{"kind": "personal", "display_name": "My workspace", "documents": True}]
    own_knowledge = next(agent for agent in personal["agents"] if agent["id"] == "agent-4")
    assert own_knowledge["allows_workspace"] is False
    model = next(item for item in personal["models"] if item["scope_type"] == "global")
    assert model["reasoning_efforts"] == ["low", "medium", "high"]
    assert model["default_reasoning_effort"] == "medium"

    group = module.chat_link_builder_options("group-admin", {"kind": "group", "id": "group-1"})
    assert group["owner"]["display_name"] == "Policy team"
    assert {agent["selection_key"] for agent in group["agents"]} == {
        "global:global:agent-1", "group:group-1:agent-3", "global:global:agent-4",
    }
    assert {model["selection_key"] for model in group["models"]} == {"global:global:endpoint-1:model-1"}
    assert group["workspaces"] == [{"kind": "group", "id": "group-1", "display_name": "Policy team", "documents": True}]

    global_options = module.chat_link_builder_options("admin-1", {"kind": "global"}, control_center=True)
    assert {agent["scope_type"] for agent in global_options["agents"]} == {"global"}
    assert global_options["workspaces"] == [
        {"kind": "public", "id": "public-1", "display_name": "Policy library", "documents": True},
    ]
    assert module.search_chat_link_groups("fin") == [
        {"kind": "group", "id": "group-2", "display_name": "Finance", "documents": False},
    ]
    assert module.search_chat_link_groups("   ") == []
    with pytest.raises(module.ChatLinkManagerError):
        module.chat_link_builder_options("group-member", {"kind": "group", "id": "group-1"})


def test_owner_and_control_center_revocation_are_object_checked(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch)
    first = chat_links.module.create_chat_link("creator-1", payload(), now=FIXED_NOW)
    second = chat_links.module.create_chat_link("creator-1", payload(None), now=FIXED_NOW)

    with pytest.raises(chat_links.module.ChatLinkUnavailableError):
        chat_links.module.revoke_chat_link(first["record"]["id"], "other-user")
    chat_links.module.revoke_chat_link(first["record"]["id"], "creator-1")
    assert first["record"]["id"] not in chat_links.container.items
    chat_links.module.revoke_chat_link(
        second["record"]["id"],
        "control-center-admin",
        allow_admin=True,
    )
    assert second["record"]["id"] not in chat_links.container.items


def test_admin_listing_uses_parameterized_cross_partition_query(chat_links, monkeypatch):
    fixed_references(chat_links, monkeypatch, REFERENCE_A)
    chat_links.module.create_chat_link("creator-1", payload(), now=FIXED_NOW)
    result = chat_links.module.list_chat_links(now=FIXED_NOW)
    assert len(result["links"]) == 1
    assert result["links"][0]["created_by_user_id"] == "creator-1"
    assert result["links"][0]["owner"] == {"kind": "personal", "id": "creator-1"}
    assert chat_links.container.last_query["enable_cross_partition_query"] is True
    assert "@owner_kind" not in chat_links.container.last_query["query"]
    assert "@now" in chat_links.container.last_query["query"]
    assert chat_links.container.last_query["parameters"]


def test_storage_deployment_parity_and_backup_exclusion_are_explicit():
    config_source = (APP_DIR / "config.py").read_text(encoding="utf-8")
    bicep_source = (
        ROOT_DIR / "deployers" / "bicep" / "modules" / "cosmosDb.bicep"
    ).read_text(encoding="utf-8")
    terraform_source = (
        ROOT_DIR / "deployers" / "terraform" / "main.tf"
    ).read_text(encoding="utf-8")
    cli_source = (
        ROOT_DIR / "deployers" / "azurecli" / "deploy-simplechat.ps1"
    ).read_text(encoding="utf-8")
    generated_arm = (
        ROOT_DIR / "deployers" / "bicep" / "main.json"
    ).read_text(encoding="utf-8")
    data_management = (
        APP_DIR / "functions_data_management.py"
    ).read_text(encoding="utf-8")

    assert 'cosmos_chat_links_container_name = "chat_links"' in config_source
    assert "name: 'chat_links'" in bicep_source and "defaultTtl: -1" in bicep_source
    assert '"chat_links"' in generated_arm
    assert 'chat_links                         = { partition_key_path = "/id", default_ttl = -1 }' in terraform_source
    assert 'Name = "chat_links"; PartitionKeyPath = "/id"; DefaultTtl = -1' in cli_source
    assert '"name": "chat_links"' not in data_management


def test_links_are_made_in_workspaces_and_control_center_not_in_the_chat():
    control_routes = (
        APP_DIR / "route_backend_control_center.py"
    ).read_text(encoding="utf-8")
    chat_routes = (
        APP_DIR / "route_backend_chats.py"
    ).read_text(encoding="utf-8")
    link_routes = (APP_DIR / "route_chat_links.py").read_text(encoding="utf-8")
    classic_template = (
        APP_DIR / "templates" / "chats.html"
    ).read_text(encoding="utf-8")
    classic_admin = (
        APP_DIR / "templates" / "control_center.html"
    ).read_text(encoding="utf-8")
    v2_src = ROOT_DIR / "application" / "v2_ui" / "src"
    v2_composer = (v2_src / "components" / "chat" / "Composer.tsx").read_text(encoding="utf-8")
    v2_admin = (v2_src / "pages" / "ControlCenterPage.tsx").read_text(encoding="utf-8")
    v2_admin_links = (v2_src / "components" / "controlCenter" / "ChatLinksSection.tsx").read_text(encoding="utf-8")
    v2_personal = (v2_src / "pages" / "workspace" / "sections.tsx").read_text(encoding="utf-8")
    v2_group = (v2_src / "pages" / "GroupWorkspacePage.tsx").read_text(encoding="utf-8")
    v2_public = (v2_src / "pages" / "PublicWorkspacePage.tsx").read_text(encoding="utf-8")
    classic_launch = (
        APP_DIR / "static" / "js" / "chat" / "chat-onload.js"
    ).read_text(encoding="utf-8")
    classic_links = (
        APP_DIR / "static" / "js" / "chat" / "chat-links.js"
    ).read_text(encoding="utf-8")
    classic_requests = (
        APP_DIR / "static" / "js" / "chat" / "chat-messages.js"
    ).read_text(encoding="utf-8")
    classic_reasoning = (
        APP_DIR / "static" / "js" / "chat" / "chat-reasoning.js"
    ).read_text(encoding="utf-8")
    classic_documents = (
        APP_DIR / "static" / "js" / "chat" / "chat-documents.js"
    ).read_text(encoding="utf-8")

    assert "api_v2_control_center_chat_links" in control_routes
    assert "api_v2_control_center_revoke_chat_link" in control_routes
    assert "api_v2_control_center_create_chat_link" in control_routes
    assert "control_center=True" in control_routes
    assert control_routes.count("control_center_required('admin')") >= 5
    assert '"/api/chat-links/options"' in link_routes
    assert 'Create global links from Control Center.' in link_routes
    assert chat_routes.count("@_with_chat_link_request") == 2

    # Nothing in either chat creates a link any more; both still open one.
    assert 'id="create-chat-link-btn"' not in classic_template
    assert 'id="chat-link-modal"' not in classic_template
    assert 'id="chat-link-launch-error"' in classic_template
    assert "/api/chat-links', {\n            method: 'POST'" not in classic_links
    assert "ChatLinkDialog" not in v2_composer and "Create chat link" not in v2_composer
    assert "initialChatLinkLaunch" in v2_composer
    assert not (v2_src / "components" / "chat" / "ChatLinkDialog.tsx").exists()

    # Every workspace has a Links section, and Control Center manages global links.
    assert "<LinksSection owner={{ kind: 'personal' }} />" in v2_personal
    assert "<LinksSection owner={{ kind: 'group', id: context.scope.id }} />" in v2_group
    assert "<LinksSection owner={{ kind: 'public', id: context.scope.id }} />" in v2_public
    assert "owner={{ kind: 'global' }}" in v2_admin_links
    assert 'id="chat-links-tab"' in classic_admin
    assert "ChatLinksSection" in v2_admin and "'chat-links'" in v2_admin

    assert "hasActiveChatLinkBinding()" in classic_launch
    assert "getChatLinkReferenceForRequest" in classic_requests
    assert "chatLinkRequestSelection" in classic_requests
    assert "documentActionType === DOCUMENT_ACTION_NONE" in classic_requests
    assert "hideSearchDocumentsPanel" in classic_links
    assert "selectReasoningForChatLink" in classic_reasoning
    assert "kind: 'workspace'" in classic_documents


def test_workspace_contexts_report_a_links_section_for_managers():
    contract = (APP_DIR / "chat_link_contract.py").read_text(encoding="utf-8")
    context = (APP_DIR / "functions_workspace_context.py").read_text(encoding="utf-8")
    sections = (APP_DIR / "functions_workspace_sections.py").read_text(encoding="utf-8")
    assert 'CHAT_LINK_WORKSPACE_MANAGER_ROLES = ("Owner", "Admin")' in contract
    assert 'CHAT_LINKS_SECTION_GROUP = "sharing"' in contract
    assert context.count('sections["links"] = {') == 2
    assert '"links": "sharing"' in sections
    assert '"links": _section(chat_links_enabled(source_settings), CHAT_LINKS_DISABLED_REASON)' in sections
