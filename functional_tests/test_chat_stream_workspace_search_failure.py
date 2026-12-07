# test_chat_stream_workspace_search_failure.py
"""
Functional test for workspace search failures in the streaming chat route.
Version: 1.0.1
Implemented in: 1.0.1

This test ensures that a group workspace or group document chosen in the V2 chat
page reaches workspace search and the model through the real /api/chat/stream
route, that a failed search stops the turn with a visible error instead of an
answer written as if the workspace were empty, and that search results the
availability filter removes are logged rather than dropped without a trace.
"""

from copy import deepcopy
from importlib.metadata import version
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import werkzeug


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
TESTS = ROOT / "functional_tests"

GROUP_ID = "group-workspace-1"
PUBLIC_ID = "public-workspace-1"
DOCUMENT_ID = "group-document-1"
EVIDENCE = "GROUP_EVIDENCE: travel requests need manager approval."

# One document per scope: (scope kind, workspace id, document id, owner field, evidence).
SCOPES = {
    "personal": (None, "personal-document-1", "user_id", "PERSONAL_EVIDENCE: expense reports are due monthly."),
    "group": (GROUP_ID, DOCUMENT_ID, "group_id", EVIDENCE),
    "public": (PUBLIC_ID, "public-document-1", "public_workspace_id", "PUBLIC_EVIDENCE: the office opens at eight."),
}


def scope_ref(kind):
    workspace_id = SCOPES[kind][0]
    return {"kind": kind} if workspace_id is None else {"kind": kind, "id": workspace_id}


def selection_for(kind, source):
    if source == "workspace":
        return {"version": 1, "mode": "selected", "sources": [{"kind": "workspace", "scope": scope_ref(kind)}]}
    return {"version": 1, "mode": "selected", "sources": [
        {"kind": "document", "id": SCOPES[kind][1], "scope": scope_ref(kind)},
    ]}


CASES = [(kind, source) for kind in ("group", "personal", "public") for source in ("workspace", "document")]


def test_stream_group_workspace_search_runtime():
    """Run the probe in a fresh process: the offline app boot patches module state."""
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--probe"],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, f"{result.stdout[-4000:]}\n{result.stderr[-12000:]}"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def run_probe():
    # The harness imports real application modules only after isolating external I/O.
    sys.path.insert(0, str(APP))
    sys.path.insert(0, str(TESTS))
    from test_support.workflow_result_chat import USER
    from test_support.workflow_result_offline_app import offline_workflow_result_app

    with offline_workflow_result_app({
        "enable_user_workspace": True, "enable_group_workspaces": True, "enable_public_workspaces": True,
    }) as world:
        chats, config = world.chats, world.config
        # Workspace search runs only when AI Search, embeddings and Document Intelligence are set up.
        # This offline app has no services to configure, so the readiness answer says they are;
        # test_document_readiness_gate.py tests the real answer.
        world.stack.enter_context(patch.object(
            chats, "withhold_unavailable_document_request", lambda settings, data: False,
        ))
        # Flask 2's test client still reads the version attribute removed in Werkzeug 3.
        world.stack.enter_context(patch.object(werkzeug, "__version__", version("werkzeug"), create=True))
        model_requests = []
        reply = "Here is what the workspace says."

        def complete(**kwargs):
            model_requests.append(deepcopy(kwargs))
            if kwargs.get("stream"):
                return iter([
                    SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=reply))], usage=None),
                    SimpleNamespace(
                        choices=[],
                        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                    ),
                ])
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="Summary"))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

        model = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
        world.stack.enter_context(patch.object(chats, "build_legacy_chat_client", lambda *args, **kwargs: model))

        config.cosmos_groups_container.upsert_item({
            "id": GROUP_ID, "name": "Team workspace", "owner": {"id": USER},
            "admins": [], "documentManagers": [],
            "users": [{"userId": USER, "email": "owner@example.test", "displayName": "Owner"}],
        })
        config.cosmos_public_workspaces_container.upsert_item({
            "id": PUBLIC_ID, "name": "Office information", "status": "active",
            "owner": {"userId": USER}, "admins": [], "documentManagers": [],
        })
        containers = {
            "personal": config.cosmos_user_documents_container,
            "group": config.cosmos_group_documents_container,
            "public": config.cosmos_public_documents_container,
        }
        for kind, (workspace_id, document_id, owner_field, _evidence) in SCOPES.items():
            containers[kind].upsert_item({
                "id": document_id, "user_id": USER, owner_field: workspace_id or USER,
                "file_name": f"{kind}.pdf", "title": kind.title(), "version": 1, "status": "Processing Complete",
            })

        search_calls = []
        search_failure = {"error": None}
        current = {"kind": "group"}

        def search(**kwargs):
            search_calls.append(kwargs)
            if search_failure["error"] is not None:
                raise search_failure["error"]
            workspace_id, document_id, owner_field, evidence = SCOPES[current["kind"]]
            return [{
                "id": f"{document_id}_1", "document_id": document_id, "chunk_id": f"{document_id}_1",
                "chunk_text": evidence, owner_field: workspace_id or USER, "file_name": f"{current['kind']}.pdf",
                "page_number": 1, "chunk_sequence": 1, "version": 1,
            }]

        world.stack.enter_context(patch.object(chats, "hybrid_search", side_effect=search))
        logged = []
        original_log_event = chats.log_event

        def record_log_event(message, *args, **kwargs):
            logged.append((message, kwargs))
            return original_log_event(message, *args, **kwargs)

        world.stack.enter_context(patch.object(chats, "log_event", side_effect=record_log_event))
        client = world.signed_in(USER, "Owner")

        def ask(selection):
            search_calls.clear()
            model_requests.clear()
            # The exact fields the V2 composer sends for a chip in the composer.
            response = client.post("/api/chat/stream", json={
                "message": "what is the travel policy?", "chat_type": "user",
                "hybrid_search": True, "web_search_enabled": False, "image_generation": False,
                "document_source_selection": selection,
            })
            require(response.status_code == 200, f"Stream refused: {response.get_data(as_text=True)}")
            events = [
                event for event in map(chats._extract_sse_event_payload, response.get_data(as_text=True).split("\n\n"))
                if isinstance(event, dict)
            ]
            answers = [request for request in model_requests if request.get("stream")]
            return events, answers

        for kind, source in CASES:
            label = f"{kind} {source}"
            workspace_id, document_id, _owner_field, evidence = SCOPES[kind]
            selection = selection_for(kind, source)
            current["kind"] = kind

            # The chip reaches search with its scope (and document), and its evidence the model.
            events, answers = ask(selection)
            require(len(search_calls) == 1, f"{label} did not reach search: {search_calls}")
            call = search_calls[0]
            require(call.get("doc_scope") == kind, f"{label} scope was lost: {call}")
            require(call.get("document_source_selection") == selection, f"{label} source selection was lost.")
            if kind == "group":
                require(call.get("active_group_ids") == [GROUP_ID], f"{label} group id was lost: {call}")
            if kind == "public":
                require(call.get("active_public_workspace_id") == [PUBLIC_ID], f"{label} workspace id was lost: {call}")
            if source == "document":
                require(call.get("document_ids") == [document_id], f"{label} document id was lost: {call}")
            require(not [event for event in events if event.get("error")], f"{label} unexpected error: {events}")
            require(answers and evidence in json.dumps(answers[-1]["messages"]), f"{label} evidence did not reach the model.")

            # A failed search stops the turn with a visible error and is logged.
            logged.clear()
            search_failure["error"] = RuntimeError("index rejected the filter")
            events, answers = ask(selection)
            search_failure["error"] = None
            errors = [event for event in events if event.get("error")]
            require(len(search_calls) == 1, f"{label} search was not attempted.")
            require(errors, f"A failed {label} search produced no error: {events}")
            require("search" in errors[0]["error"].lower(), f"The error does not name the search: {errors}")
            require(not answers, f"The model answered without the {label} it was asked to use.")
            answer_text = [event for event in events if event.get("content") and not event.get("type")]
            require(not answer_text, f"Answer text streamed after a failed {label} search: {answer_text}")
            failures = [kwargs for message, kwargs in logged if "Workspace search failed" in message]
            require(failures, f"The failed {label} search was not logged: {[message for message, _ in logged]}")
            extra = failures[0].get("extra") or {}
            require(extra.get("error_type") == "RuntimeError", f"The failure type was not logged: {extra}")
            require(extra.get("document_scope") == kind, f"The {label} scope was not logged: {extra}")

        # Results the availability filter removes are logged with why, not dropped silently.
        from content_screening import access
        import functions_appinsights

        dropped = []
        world.stack.enter_context(patch.object(
            functions_appinsights, "log_event",
            side_effect=lambda message, *args, **kwargs: dropped.append((message, kwargs)),
        ))

        def unreadable(**kwargs):
            raise PermissionError("Document not found or access denied.")

        kept = access.filter_available_results([
            {"id": f"{DOCUMENT_ID}_1", "document_id": DOCUMENT_ID, "group_id": GROUP_ID, "chunk_text": "a", "version": 1},
            {"id": f"{DOCUMENT_ID}_2", "document_id": DOCUMENT_ID, "group_id": GROUP_ID, "chunk_text": "b", "version": 1},
        ], user_id=USER, metadata_reader=unreadable)
        require(kept == [], f"Unreadable results were kept: {kept}")
        removal = [kwargs for message, kwargs in dropped if "removed" in message.lower()]
        require(removal, f"Removed results were not logged: {dropped}")
        extra = removal[0].get("extra") or {}
        require(extra.get("removed_count") == 2 and extra.get("input_count") == 2, f"Counts were not logged: {extra}")
        require(extra.get("reasons") == {"PermissionError": 1}, f"The reason was not logged per document: {extra}")
        require(extra.get("scopes") == {"group": 2}, f"The scope was not logged: {extra}")

        # A clean pass logs nothing.
        dropped.clear()
        kept = access.filter_available_results([
            {"id": f"{DOCUMENT_ID}_1", "document_id": DOCUMENT_ID, "group_id": GROUP_ID, "chunk_text": "a", "version": 1},
        ], user_id=USER, metadata_reader=lambda **kwargs: {
            "id": DOCUMENT_ID, "group_id": GROUP_ID, "version": 1, "status": "Processing Complete",
        })
        require(len(kept) == 1, f"An available result was dropped: {kept}")
        require(not [message for message, _ in dropped if "removed" in message.lower()], "A clean pass was logged.")

    print("Test passed!")
    return True


if __name__ == "__main__":
    if "--probe" in sys.argv:
        try:
            sys.exit(0 if run_probe() else 1)
        except Exception as error:
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
            sys.exit(1)
    try:
        test_stream_group_workspace_search_runtime()
        print("Test passed!")
        sys.exit(0)
    except AssertionError as error:
        print(f"Test failed: {error}")
        sys.exit(1)
