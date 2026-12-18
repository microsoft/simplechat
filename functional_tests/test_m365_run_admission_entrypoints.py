#!/usr/bin/env python3
# test_m365_run_admission_entrypoints.py
"""
Functional test for the M365User run check at the inbound MCP tool and the hand-off accept.
Version: 1.0.294
Implemented in: 1.0.294

This test ensures that the inbound MCP execute_workflow tool checks the roles in the caller's
delegated token before it queues or runs a workflow that uses Microsoft 365. A token with no
roles is refused while the requirement is on, and the requirement off admits everyone. It also
runs the storage readers in the two modules this change touched against the installed Cosmos
SDK's response types: point reads return CosmosDict, queries return plain JSON rows. That is the
owner-runtime evidence the Cosmos boundary inventory records for them.

The real module functions run over in-memory SDK-shaped containers; no live service is used.
"""

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosResourceNotFoundError

TESTS = Path(__file__).resolve().parent
APP = TESTS.parent / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(TESTS))

from test_support.m365 import CosmosContainer  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

# The shared Enterprise Connections plugin admits every caller; these tests check the real role.
pytestmark = pytest.mark.m365_enterprise_policy

SETTING = "require_member_of_m365_user"
ROLE = "M365User"
OWNER = "owner-1"
MANIFEST = [{"id": "m365-mail", "type": "m365_email", "enabled_functions": ["search_mail"]}]


@pytest.fixture
def tools(monkeypatch):
    """functions_mcp_server_tools with its delegated-user checks and workflow store replaced."""
    module = importlib.import_module("functions_mcp_server_tools")
    runtime = importlib.import_module("functions_m365_runtime")
    settings_module = importlib.import_module("functions_settings")
    state = SimpleNamespace(settings={SETTING: True}, manifests=list(MANIFEST), queued=[], ran=[], resolved=[])

    def manifests(workflow):
        state.resolved.append(workflow["id"])
        return list(state.manifests), dict(workflow)

    monkeypatch.setattr(settings_module, "get_settings", lambda: dict(state.settings))
    monkeypatch.setattr(runtime, "load_current_workflow", lambda workflow: dict(workflow))
    monkeypatch.setattr(runtime, "workflow_m365_manifests", manifests)
    monkeypatch.setattr(module, "_require_delegated_user_id", lambda auth_context: OWNER)
    monkeypatch.setattr(module, "_require_personal_workflow_execution_enabled", lambda auth_context: None)
    state.workflow = {"id": "wf-1", "user_id": OWNER, "durable_execution": True}
    monkeypatch.setattr(module, "get_personal_workflow", lambda user_id, workflow_id: dict(state.workflow))
    workflow_runtime = importlib.import_module("functions_workflow_runtime")

    def queue(workflow, **options):
        state.queued.append(workflow["id"])
        return {"run": {"id": "run-1", "status": "queued", "success": False}}

    monkeypatch.setattr(workflow_runtime, "queue_durable_workflow_run", queue)
    monkeypatch.setattr(module, "_build_mcp_workflow_invocation_metadata", lambda auth_context: {})
    monkeypatch.setattr(
        module, "_serialize_workflow_execution_result", lambda workflow, run, success: {"run_id": run["id"]},
    )
    monkeypatch.setattr(module, "acquire_distributed_task_lock", lambda *args, **kwargs: None)
    state.module = module
    return state


def _call(tools, roles):
    return tools.module.execute_workflow(SimpleNamespace(roles=roles), {"workflow_id": "wf-1"})


def test_mcp_caller_without_the_role_is_refused_before_the_run_is_queued(tools):
    with pytest.raises(PermissionError, match="has not given you access to Microsoft 365"):
        _call(tools, ("User",))
    assert tools.queued == []
    assert tools.resolved == ["wf-1"]


def test_mcp_token_without_roles_is_refused_while_the_requirement_is_on(tools):
    with pytest.raises(PermissionError):
        _call(tools, ())
    assert tools.queued == []


def test_mcp_non_durable_run_is_refused_before_it_takes_the_run_lock(tools):
    tools.workflow = {"id": "wf-1", "user_id": OWNER, "durable_execution": False}
    with pytest.raises(PermissionError):
        _call(tools, ("User",))
    # The run lock stub returns None, which would surface as a conflict if the check came later.
    assert tools.queued == []


def test_mcp_holder_and_workflows_without_m365_are_queued(tools):
    assert _call(tools, ("User", ROLE))["accepted"] is True
    assert tools.resolved == [], "A holder's run should not resolve the manifest"
    tools.manifests = []
    assert _call(tools, ("User",))["accepted"] is True
    assert tools.queued == ["wf-1", "wf-1"]


def test_mcp_requirement_off_admits_everyone_without_reading_the_manifest(tools):
    tools.settings = {SETTING: False}
    assert _call(tools, ())["accepted"] is True
    assert tools.resolved == []


# ---------------------------------------------------------------------------
# Owner-runtime evidence: the readers in the two modules run against installed SDK responses.
# ---------------------------------------------------------------------------

def test_mcp_conversation_read_consumes_an_sdk_point_document(monkeypatch):
    tools = importlib.import_module("functions_mcp_server_tools")
    conversations = CosmosContainer("id")
    conversations.create_item({"id": "conv-1", "user_id": OWNER, "title": "Plan"})
    monkeypatch.setattr(tools, "cosmos_conversations_container", conversations)

    item, source = tools._authorize_personal_conversation_read(OWNER, " conv-1 ")
    assert source == "legacy" and isinstance(item, CosmosDict)
    assert item["title"] == "Plan"
    with pytest.raises(PermissionError):
        tools._authorize_personal_conversation_read("someone-else", "conv-1")

    def missing(conversation_id):
        raise CosmosResourceNotFoundError(status_code=404, message="Not found.")

    monkeypatch.setattr(tools, "get_collaboration_conversation", missing)
    with pytest.raises(LookupError):
        tools._authorize_personal_conversation_read(OWNER, "conv-missing")


def test_mcp_list_readers_consume_plain_sdk_query_rows(monkeypatch):
    tools = importlib.import_module("functions_mcp_server_tools")
    messages = CosmosContainer("conversation_id")
    # The shared container filters @conversation_id on context.conversation_id.
    for message_id, conversation_id, role in (
        ("m-1", "conv-1", "user"), ("m-2", "conv-1", "assistant_artifact"), ("m-3", "conv-2", "user"),
    ):
        messages.create_item({
            "id": message_id, "conversation_id": conversation_id, "role": role, "content": "Hi",
            "context": {"conversation_id": conversation_id},
        })
    conversations = CosmosContainer("id")
    conversations.create_item({"id": "conv-1", "user_id": OWNER, "title": "Plan"})
    prompts = CosmosContainer("user_id")
    prompts.create_item({"id": "p-1", "user_id": OWNER, "name": "Weekly", "type": "user_prompt"})
    monkeypatch.setattr(tools, "cosmos_messages_container", messages)
    monkeypatch.setattr(tools, "cosmos_conversations_container", conversations)
    monkeypatch.setattr(tools, "cosmos_user_prompts_container", prompts)

    loaded = tools._load_legacy_messages("conv-1")
    assert [message["id"] for message in loaded] == ["m-1"]
    assert all(type(message) is dict for message in loaded), "Query rows are plain JSON"

    listed = tools._load_legacy_personal_conversations(OWNER, include_hidden=False, fetch_limit=5)
    assert [conversation["id"] for conversation in listed] == ["conv-1"]
    assert all(type(conversation) is dict for conversation in listed)

    page = tools._load_personal_prompt_page(OWNER, 0, 10)
    assert [prompt["name"] for prompt in page] == ["Weekly"]
    assert all(type(prompt) is dict for prompt in page)


def test_handoff_readers_consume_sdk_point_documents(monkeypatch):
    decisions = importlib.import_module("functions_orchestration_workflow_handoff_decisions")
    drafts = importlib.import_module("functions_workflow_drafts")
    personal = importlib.import_module("functions_personal_workflows")
    config = importlib.import_module("config")
    workflows = CosmosContainer("user_id")
    runs = CosmosContainer("user_id")
    monkeypatch.setattr(personal, "cosmos_personal_workflows_container", workflows)
    monkeypatch.setattr(config, "cosmos_personal_workflow_runs_container", runs, raising=False)

    workflow_id = drafts.orchestration_workflow_id(OWNER, "handoff-1")
    workflows.create_item({
        "id": workflow_id, "user_id": OWNER, "name": "Digest",
        "origin": {"proposal_id": "handoff-1", "one_time": True,
                   "source": drafts.WORKFLOW_ORIGIN_SOURCE_ORCHESTRATION},
    })
    record = decisions._read_workflow(OWNER, "handoff-1")
    assert isinstance(record, CosmosDict) and record["name"] == "Digest"
    assert decisions._read_workflow(OWNER, "handoff-2") is None

    runs.create_item({"id": "run-1", "user_id": OWNER, "status": "queued"})
    run = decisions._read_workflow_run(OWNER, "run-1")
    assert isinstance(run, CosmosDict) and run["status"] == "queued"
    assert decisions._read_workflow_run(OWNER, "run-2") is None


def test_version():
    assert_app_version_at_least("1.0.294")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
