#!/usr/bin/env python3
# test_agent_paths_run17.py
"""
Functional test for the run 17 agent-path fixes.
Version: 1.0.332
Implemented in: 1.0.59
The continued reply reads the turn's earlier outputs from: 1.0.194
The continued reply owes the files of the turn's request-intent record from: 1.0.332

This test ensures that:
- an agent's turn context states its scope as typed data: its description, the actions
  attached to it (callable on every turn, whatever the chat's own search toggle) and its
  assigned knowledge as counts and flags (AGT-01, AGT-03, AGT-06);
- an agent that may ask the person a question may instead decline a request outside its scope,
  as a typed, recorded outcome (AGT-03);
- a reply written after the person answered the agent's form goes through the same file
  publication as a first reply, so a CSV request ends with the file, or with a reply that says
  the file could not be made (NASA-02 turn 3).
"""

import ast
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SINGLE_APP_DIR = ROOT / "application" / "single_app"
CHAT_ROUTE_FILE = SINGLE_APP_DIR / "route_backend_chats.py"
sys.path.insert(0, str(SINGLE_APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from semantic_kernel import Kernel  # noqa: E402
from semantic_kernel.functions import kernel_function  # noqa: E402
from agent_interaction_contracts import (  # noqa: E402
    AGENT_EMPTY_REPLY_NO_FILE_NOTE, AGENT_EMPTY_REPLY_NOTE, REPLY_NO_FILE_NOTE,
)
from functions_generated_file_exports import has_generated_file_output  # noqa: E402
import functions_request_intent as request_intent  # noqa: E402
from action_runtime_contracts import register_action_plugin  # noqa: E402
from functions_action_manifest import bind_action_origin  # noqa: E402
from functions_agent_turn_scope import describe_agent_scope  # noqa: E402
from functions_assigned_knowledge import describe_assigned_knowledge  # noqa: E402
from functions_conversation_context import build_conversation_context_snapshot  # noqa: E402
from semantic_kernel.contents import ChatMessageContent, FunctionCallContent  # noqa: E402
# Loaded before the question runtime's fixtures lay stub logging modules over the app's.
import semantic_kernel_plugins.agent_scope_plugin as agent_scope_plugin  # noqa: E402

# The real local-agent question runtime: a Semantic Kernel agent with a scripted model.
from test_action_credentials_sk_continuation import continuation_services, runtime  # noqa: E402,F401
from test_guided_user_input import input_runtime  # noqa: E402,F401

# The run 17 agent's record, reduced to what scope reads (no ids that name anything real).
RUN17_AGENT = {
    "name": "Exercise-Reviewer",
    "is_global": False,
    "is_group": False,
    "other_settings": {"assigned_knowledge": {
        "enabled": False, "document_ids": [], "tags": [], "web_sources": [],
        "allow_user_workspace_context": False,
        "allowed_user_workspace_actions": ["search", "analyze", "compare"],
        "scopes": {"personal": False, "group_ids": [], "public_workspace_ids": []},
    }},
}


class _ActionPlugin:
    def __init__(self, manifest):
        self.manifest = manifest

    @kernel_function(description="Search documents.")
    def search(self) -> str:
        return ""

    @kernel_function(description="Read a document.")
    def read(self) -> str:
        return ""


class _BuiltInPlugin:
    @kernel_function(description="The current time.")
    def now(self) -> str:
        return ""


def _kernel():
    manifest = bind_action_origin({
        "id": "action-1", "name": "document_search", "type": "document_search",
        "description": "Search and read documents in my personal workspace.",
    }, "personal", "owner")
    kernel = Kernel()
    # Registered as the loader registers a configured action; the built-in plugin is added
    # directly, as the loader adds the application's own plugins.
    register_action_plugin(kernel, _ActionPlugin(manifest), manifest)
    kernel.add_plugin(_BuiltInPlugin(), plugin_name="Time")
    return kernel


def _agent():
    return SimpleNamespace(
        name="Exercise-Reviewer", display_name="Exercise Reviewer", deployment_name="model-1",
        description="Reviews fictional exercise evidence.", kernel=_kernel(),
        assigned_knowledge_scope=describe_assigned_knowledge(RUN17_AGENT),
    )


def test_assigned_knowledge_is_counts_and_flags():
    knowledge = describe_assigned_knowledge(RUN17_AGENT)
    assert knowledge == {
        "enabled": False, "document_count": 0, "tag_count": 0, "personal_workspace": False,
        "group_workspace_count": 0, "public_workspace_count": 0, "web_source_count": 0,
        "user_workspace_context_allowed": False,
    }
    assigned = describe_assigned_knowledge({"other_settings": {"assigned_knowledge": {
        "enabled": True, "document_ids": ["d1", "d2"], "tags": ["t"],
        "scopes": {"personal": True, "group_ids": [], "public_workspace_ids": []},
    }}})
    assert assigned["enabled"] is True and assigned["document_count"] == 2 and assigned["personal_workspace"]
    # Ids and tag values never enter the scope.
    assert "d1" not in str(assigned) and "'t'" not in str(assigned)
    assert describe_assigned_knowledge(None) is None


def test_scope_lists_only_attached_actions_as_callable():
    scope = describe_agent_scope(_agent())
    assert scope["version"] == 1
    assert scope["description"] == "Reviews fictional exercise evidence."
    assert scope["actions"] == [{
        "name": "document_search", "type": "document_search",
        "description": "Search and read documents in my personal workspace.",
        "callable": True, "functions": ["read", "search"],
    }]
    assert scope["assigned_knowledge"]["enabled"] is False
    # A request-owned facade forwards to its agent; a plain dict is not a loaded agent.
    facade = type("Facade", (), {"__init__": lambda self, agent: setattr(self, "agent", agent),
                                 "__getattr__": lambda self, name: getattr(self.agent, name)})
    assert describe_agent_scope(facade(_agent()))["actions"][0]["name"] == "document_search"
    assert describe_agent_scope({"name": "x"}) is None
    assert describe_agent_scope(None) is None


def test_turn_context_carries_the_scope_beside_the_chats_own_search_state():
    metadata = {"button_states": {"document_search": False},
                "capability_usage": {"workspace": {"enabled": False, "selected_document_count": 0}}}
    snapshot = build_conversation_context_snapshot(
        metadata, application_version="1.0.59", agent_name="Exercise-Reviewer",
        agent_display_name="Exercise Reviewer", agent_model="model-1",
        agent_scope=describe_agent_scope(_agent()),
    )
    scope = snapshot["runtime"]["agent"]["scope"]
    assert scope["actions"][0]["name"] == "document_search" and scope["actions"][0]["callable"] is True
    assert snapshot["message_metadata"]["button_states"]["document_search"] is False
    plain = build_conversation_context_snapshot(metadata, application_version="1.0.59")
    assert "agent" not in plain["runtime"]


def test_chat_route_passes_the_agent_scope_to_the_context():
    source = CHAT_ROUTE_FILE.read_text(encoding="utf-8")
    fields = source[source.index("def _get_conversation_context_agent_fields("):]
    fields = fields[:fields.index("\ndef ")]
    assert "'agent_scope': describe_agent_scope(agent)," in fields
    assert "'agent_scope': None," in fields
    loader = (SINGLE_APP_DIR / "semantic_kernel_loader.py").read_text(encoding="utf-8")
    assert loader.count("agent_obj.assigned_knowledge_scope = describe_assigned_knowledge(agent_cfg)") == 2


def _finalizer(generated=None, assistant_file=None, owed="csv", background="", withheld=False):
    calls = []
    namespace = {
        "deepcopy": __import__("copy").deepcopy,
        "get_tabular_generated_output_run_status": lambda user_id, run_id: None,
        "AGENT_EMPTY_REPLY_NOTE": AGENT_EMPTY_REPLY_NOTE,
        "AGENT_EMPTY_REPLY_NO_FILE_NOTE": AGENT_EMPTY_REPLY_NO_FILE_NOTE,
        "REPLY_NO_FILE_NOTE": REPLY_NO_FILE_NOTE,
        "ACTION_FILE_EXPORT": "file_export",
        "action_withheld": lambda message, action, conversation_id=None: withheld,
        "has_generated_file_output": has_generated_file_output,
        "XsdGeneratedOutputValidationError": type("XsdGeneratedOutputValidationError", (ValueError,), {}),
        "restore_request_intent": request_intent.restore_request_intent,
        "bind_request_intent": lambda record, conversation_id=None: record,
        "owed_files": request_intent.owed_files,
        "maybe_create_generated_file_output": lambda **kwargs: calls.append(("file", kwargs)) or generated,
        "maybe_create_assistant_file_generated_output": (
            lambda **kwargs: calls.append(("assistant_file", kwargs)) or assistant_file
        ),
        "_build_active_tabular_background_handoff_content": lambda outputs: background,
        "_build_generated_analysis_metadata": lambda generated_analysis_artifacts, generated_tabular_outputs: {
            "generated_analysis_artifacts": list(generated_analysis_artifacts),
            "generated_tabular_outputs": list(generated_tabular_outputs),
        },
    }
    tree = ast.parse(CHAT_ROUTE_FILE.read_text(encoding="utf-8"), filename=str(CHAT_ROUTE_FILE))
    # The owed-file outcome and its note (from 1.0.90) run with the finalizer.
    names = {
        "finalize_resumed_agent_reply", "_build_assistant_file_output_handoff",
        "resolve_owed_file_outcome", "note_owed_file_not_made", "publish_owed_files", "owed_files_not_made",
        "_generated_output_failed", "_generated_output_attached", "_generated_output_pending",
        # The turn's own earlier outputs, re-read when the turn resumes (from 1.0.194).
        "_current_turn_outputs", "note_tabular_background_work",
    }
    nodes = [node for node in tree.body if (isinstance(node, ast.FunctionDef) and node.name in names) or (
        isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "OWED_FILE_NOTE_FORMATS" for target in node.targets)
    )]
    assert len(nodes) == 12
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(CHAT_ROUTE_FILE), "exec"), namespace)
    # The turn's request-intent record as the question kept it (from 1.0.332): the files owed.
    saved = {
        "contract_version": request_intent.REQUEST_INTENT_CONTRACT_VERSION, "status": "answered",
        "files": [{"format": owed, "format_named": True}] if owed else [],
        "permissions": {"file_export": "allowed" if owed else "withheld", "background_run": "withheld"},
    }

    def finalize(**kwargs):
        return namespace["finalize_resumed_agent_reply"](**{"request_intent": saved, **kwargs})
    return finalize, calls


def test_a_continued_csv_request_ends_with_the_file():
    csv_file = {"output_format": "csv", "file_name": "exceptions.csv", "artifact_message_id": "c1_generated_file_1"}
    finalize, calls = _finalizer(generated=csv_file)
    citations = [{"function_name": "list_parameter_history"}]
    finished = finalize(user_message="Put the exceptions in a CSV.", reply="", conversation_id="c1",
                        user_id="owner", agent_citations=citations)
    # The same publication as a first reply, with the turn's own request and citations.
    assert calls[0][0] == "file" and calls[0][1]["user_question"] == "Put the exceptions in a CSV."
    assert calls[0][1]["output_format"] == "csv"
    assert calls[0][1]["function_results"] == citations
    # The earlier turns' results the first part of the turn kept follow this turn's (1.0.319).
    earlier = [{"function_name": "list_alarms", "earlier_turn": 2}]
    finalize(user_message="Put the exceptions in a CSV.", reply="", conversation_id="c1",
             user_id="owner", agent_citations=citations, earlier_turn_results=earlier)
    assert calls[-1][1]["function_results"] == [*citations, *earlier]
    assert '"exceptions.csv"' in finished["content"] and "CSV" in finished["content"]
    assert finished["metadata"]["generated_tabular_outputs"] == [csv_file]
    assert finished["metadata"]["agent_reply_outcome"] == {
        "reply_written": False, "owed_file_format": "csv", "file_created": True, "file_pending": False,
        "file_failure_reported": False,
        "files": [{"format": "csv", "file_created": True, "file_pending": False, "file_failure_reported": False}],
    }
    # A written reply is kept beside the file.
    finish_written, _ = _finalizer(generated=csv_file)
    kept = finish_written(user_message="Put the exceptions in a CSV.", reply="Here are 5 rows.",
                          conversation_id="c1", user_id="owner", agent_citations=[])
    assert kept["content"] == "Here are 5 rows."


def test_a_continued_request_whose_file_cannot_be_made_says_so():
    finalize, _ = _finalizer(generated=None)
    finished = finalize(user_message="Put the exceptions in a CSV.", reply="  ", conversation_id="c1",
                        user_id="owner", agent_citations=[])
    assert finished["content"] == AGENT_EMPTY_REPLY_NO_FILE_NOTE.format(output_format="CSV")
    assert "no CSV file was made" in finished["content"]
    assert finished["metadata"]["agent_reply_outcome"]["file_created"] is False
    # No file asked for: the existing note.
    plain, calls = _finalizer(owed="")
    finished = plain(user_message="", reply="", conversation_id="c1", user_id="owner", agent_citations=[])
    assert finished["content"] == AGENT_EMPTY_REPLY_NOTE and calls == []


def test_the_continue_route_saves_the_finalized_reply():
    source = (SINGLE_APP_DIR / "route_backend_user_input.py").read_text(encoding="utf-8")
    assert "from route_backend_chats import _persist_screened_assistant, finalize_resumed_agent_reply" in source
    body = source[source.index("written = str(result)"):source.index("saved = _persist_screened_assistant(")]
    assert 'descriptor.get("interaction_payload")' in body
    assert 'written = finished["content"]' in body
    assert '**finished["metadata"], "user_input_answers": accepted_answers' in body


def test_the_decline_is_typed_and_returns_a_faulty_call_to_its_author(monkeypatch):
    plugin_module = agent_scope_plugin
    logged = []
    monkeypatch.setattr(plugin_module, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    plugin = plugin_module.AgentScopePlugin()
    explanation = "Treasury reconciliation is not part of the Orbit-1 exercise review."
    assert json.loads(plugin.decline(explanation)) == {"declined": True, "code": "outside_agent_scope"}
    finding = json.loads(plugin.decline("  "))["finding"]
    assert finding["error_code"] == "explanation_length" and finding["declined"] is False
    assert json.loads(plugin.decline("x" * 601))["finding"]["explanation_limit"] == 600
    # Records hold codes and lengths, never the explanation.
    assert [details["extra"].get("decline_code") for _message, details in logged] == ["outside_agent_scope", None, None]
    assert explanation not in str(logged)


def test_an_agent_that_may_ask_may_also_decline(input_runtime, monkeypatch):
    """AGT-03: the question form was the agent's only interaction, so it asked for files."""
    env = input_runtime
    plugin_module = agent_scope_plugin
    logged = []
    monkeypatch.setattr(plugin_module, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    env.runtime.replies = [ChatMessageContent(role="assistant", items=[FunctionCallContent(
        id="decline-call", name="AgentScope-decline_request",
        arguments=json.dumps({"explanation": "Treasury ledgers are outside this exercise review."}),
    )])]
    result = asyncio.run(env.invoke())
    # The agent declined and wrote its reply: no question opened, no action run.
    assert "AgentScope" in env.kernel.plugins and "UserInput" in env.kernel.plugins
    assert str(result) and env.effects == []
    assert [details["extra"]["decline_code"] for _message, details in logged] == ["outside_agent_scope"]


def test_the_decline_is_offered_only_where_the_question_form_is(input_runtime):
    env = input_runtime
    env.descriptor["user_input_enabled"] = False
    asyncio.run(env.invoke())
    assert "AgentScope" not in env.kernel.plugins and "UserInput" not in env.kernel.plugins


if __name__ == "__main__":
    tests = [
        test_assigned_knowledge_is_counts_and_flags,
        test_scope_lists_only_attached_actions_as_callable,
        test_turn_context_carries_the_scope_beside_the_chats_own_search_state,
        test_chat_route_passes_the_agent_scope_to_the_context,
        test_a_continued_csv_request_ends_with_the_file,
        test_a_continued_request_whose_file_cannot_be_made_says_so,
        test_the_continue_route_saves_the_finalized_reply,
    ]
    # The decline tests take pytest fixtures; run them with pytest.
    failed = 0
    for test in tests:
        try:
            test()
            print(f"{test.__name__}: passed")
        except Exception as error:
            failed += 1
            print(f"{test.__name__}: failed: {error}")
    sys.exit(1 if failed else 0)
