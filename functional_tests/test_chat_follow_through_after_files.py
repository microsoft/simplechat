#!/usr/bin/env python3
# test_chat_follow_through_after_files.py
"""
Functional test for the after-answer step of a normal chat turn that makes files.
Version: 1.0.425
Implemented in: 1.0.425

This test ensures that moving the after-answer step (functions_turn_follow_through) behind the
reply's files costs the person nothing. Through the real /api/chat/stream and /api/chat routes:

- the whole answer has reached the person before the step's model call may even start;
- the step is told the file that was made or could not be made, by the rules the reply's own lines
  are written with, and reads the answer rather than a note about files;
- every memory change the step returns is an offer, and it attempts no write to the memory store;
- it is told of a Microsoft 365 approval card the reply carries while that card has a button;
- a failure while making the file neither stops the step nor loses the answer;
- the step runs when the reply makes no file, and its own failure loses nothing.
"""

import json
import subprocess
import sys
import threading
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import werkzeug


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
TESTS = ROOT / "functional_tests"

ANSWER = "Here are the sites.\n\n| Site | Count |\n| --- | --- |\n| North | 4 |\n| South | 9 |\n"
FOLLOW_UP = "Which site grew the most?"
JSON_ANSWER = '[{"site": "North", "count": 4}, {"site": "South", "count": 9}]'
MEMORY_CHANGES = [
    {"action": "add", "memory_type": "instruction", "value": "Always use three headings.", "memory_id": "",
     "requested": True},
    {"action": "update", "memory_type": "fact", "value": "Leads the site team.", "memory_id": "memory-1",
     "requested": False},
]


def test_the_step_after_the_files_costs_the_answer_nothing():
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
    from functions_request_intent import BACKGROUND_RUN_KINDS
    from test_support.versioning import assert_app_version_at_least
    from test_support.workflow_result_chat import USER
    from test_support.workflow_result_offline_app import offline_workflow_result_app

    assert_app_version_at_least("1.0.425")
    with offline_workflow_result_app({
        "enable_suggested_follow_ups": True, "enable_memory_suggestions": True, "enable_fact_memory_plugin": True,
    }) as world:
        chats = world.chats
        # Flask 2's test client still reads the version attribute removed in Werkzeug 3.
        world.stack.enter_context(patch.object(werkzeug, "__version__", version("werkzeug"), create=True))
        import semantic_kernel_fact_memory_store as store_module

        state = SimpleNamespace(
            steps=[], order=[], answer_seen=threading.Event(), step_fails=False, answer=ANSWER, writes=[],
        )
        world.stack.enter_context(patch.object(store_module, "generate_embedding", lambda *args, **kwargs: None))
        world.config.cosmos_agent_facts_container.upsert_item({
            "id": "memory-1", "scope_id": USER, "scope_type": "user", "memory_type": "fact",
            "value": "Works on the site team.", "created_at": "2026-12-01T00:00:00Z",
            "updated_at": "2026-12-01T00:00:00Z",
        })

        # Counted, not refused: the step catches its own errors, so a refusal alone would not show.
        def counted(name, write):
            def attempt(self, *args, **kwargs):
                state.writes.append(name)
                return write(self, *args, **kwargs)
            return attempt

        for name in ("set_fact", "update_fact", "delete_fact"):
            store = store_module.FactMemoryStore
            world.stack.enter_context(patch.object(store, name, counted(name, getattr(store, name))))
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)

        def complete(**kwargs):
            if kwargs.get("stream"):
                return iter([
                    SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=state.answer))], usage=None),
                    SimpleNamespace(choices=[], usage=usage),
                ])
            content = state.answer
            schema = (kwargs.get("response_format") or {}).get("json_schema") or {}
            if schema.get("name") == "request_intent":
                content = json.dumps({
                    "file_request": {
                        "files": [{"format": name, "format_named": True} for name in owed["formats"]],
                        "continues_previous_file_request": False, "forbids_files": False,
                    },
                    "background_run": {**{kind: False for kind in BACKGROUND_RUN_KINDS}, "forbidden": False},
                })
            if schema.get("name") == "follow_through":
                # The person must already hold the answer: a stream that kept it back ends here.
                require(state.answer_seen.wait(20), "The answer had not reached the person when the step began.")
                state.steps.append(json.loads(kwargs["messages"][1]["content"]))
                state.order.append("step")
                if state.step_fails:
                    raise TimeoutError("The model did not answer.")
                content = json.dumps({
                    "follow_ups": [{"text": FOLLOW_UP, "basis": "answer"}], "memory_changes": MEMORY_CHANGES,
                })
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
                usage=usage, model="gpt-4o",
            )

        model = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
        world.stack.enter_context(patch.object(chats, "build_legacy_chat_client", lambda *args, **kwargs: model))
        owed, upload = {"formats": []}, {"fails": False}

        # The shared storage double has no batch write; the streaming route saves its reply with one.
        def execute_item_batch(container, batch_operations, partition_key, **_kwargs):
            for operation in batch_operations:
                if operation[0] == "replace":
                    container.replace_item(*operation[1])
                else:
                    require(operation[0] == "create", f"Unexpected batch write {operation[0]}")
                    container.create_item(*operation[1])

        world.stack.enter_context(patch.object(
            type(world.config.cosmos_messages_container), "execute_item_batch", execute_item_batch, create=True,
        ))

        def save_file(**kwargs):
            state.order.append("file")
            if upload["fails"]:
                raise ConnectionError("The file store did not answer.")
            return {
                "message": {"id": "file-message-1"}, "file_name": kwargs["file_name"],
                "conversation_id": kwargs["conversation_id"],
            }

        world.stack.enter_context(patch.object(
            chats, "upload_generated_analysis_artifact_for_current_user", save_file,
        ))
        client = world.signed_in(USER, "Owner")

        def ask(route):
            state.steps.clear()
            state.order.clear()
            state.answer_seen.clear()
            state.writes.clear()
            if state.answer == JSON_ANSWER:
                # The text of a reply that is itself the file is held back from the stream.
                state.answer_seen.set()
            request = {
                "message": "List the sites.", "chat_type": "user", "hybrid_search": False,
                "web_search_enabled": False, "image_generation": False,
            }
            if route == "/api/chat":
                # One response: nothing is shown before it, so there is no order to hold.
                state.answer_seen.set()
                response = client.post(route, json=request)
                require(response.status_code == 200, f"Refused: {response.get_data(as_text=True)}")
                conversation_id = response.get_json()["conversation_id"]
            else:
                response = client.post(route, json=request, buffered=False)
                require(response.status_code == 200, "The stream was refused.")
                shown, final = "", None
                for chunk in response.response:
                    text = chunk.decode() if isinstance(chunk, bytes) else chunk
                    for part in text.split("\n\n"):
                        event = chats._extract_sse_event_payload(part)
                        if not isinstance(event, dict):
                            continue
                        require(not event.get("error"), f"Unexpected error: {event}")
                        if event.get("content") and not event.get("type"):
                            shown += event["content"]
                            if "South" in shown:
                                state.answer_seen.set()
                        final = event if event.get("done") else final
                require(final, "The stream did not finish.")
                conversation_id = final["conversation_id"]
            saved = [
                row for row in world.config.cosmos_messages_container.items.values()
                if row.get("conversation_id") == conversation_id and row.get("role") == "assistant"
            ]
            require(len(saved) == 1, f"Expected one saved reply, found {len(saved)}.")
            return saved[0]

        for route in ("/api/chat/stream", "/api/chat"):
            # A reply with a file: made first, and the step is told about it.
            owed["formats"], upload["fails"], state.step_fails = ["csv"], False, False
            saved = ask(route)
            require(state.order == ["file", "step"], f"{route}: wrong order {state.order}")
            told = state.steps[0]
            require([(file["format"], file["state"]) for file in told["files"]] == [("csv", "ready")], f"{route}: {told}")
            require(told["answer"]["text"].strip() == ANSWER.strip(), f"{route}: the step read {told['answer']}")
            require("South" in saved["content"], f"{route}: the answer was lost")
            follow_through = saved["metadata"]["follow_through"]
            require(follow_through["follow_ups"][0]["text"] == FOLLOW_UP, f"{route}: {follow_through}")
            require(
                [(entry["action"], entry["status"]) for entry in follow_through["memory"]]
                == [("add", "suggested"), ("update", "suggested")], f"{route}: {follow_through}",
            )
            require(state.writes == [], f"{route}: the step attempted {state.writes} on the memory store")
            require(told["saved_memories"][0]["value"] == "Works on the site team.", f"{route}: {told}")
            require(told["open_actions"] == [], f"{route}: {told}")

            # The file cannot be made: the answer is kept and the step still runs.
            upload["fails"] = True
            saved = ask(route)
            require(state.order == ["file", "step"], f"{route}: {state.order} after a failed file")
            require(
                [(file["format"], file["state"]) for file in state.steps[0]["files"]] == [("csv", "not_made")],
                f"{route}: the file the reply says was not made was told as {state.steps[0]['files']}",
            )
            require("South" in saved["content"] and saved["metadata"].get("follow_through"), f"{route}: answer or step lost")

            # The reply is itself a JSON file: the file takes its place, and the step still reads it.
            state.answer, owed["formats"], upload["fails"] = JSON_ANSWER, ["json"], False
            saved = ask(route)
            told = state.steps[0]
            require(state.order == ["file", "step"], f"{route}: {state.order} for a JSON reply")
            require("North" not in saved["content"], f"{route}: the file did not take the reply's place")
            require(told["answer"]["text"] == JSON_ANSWER, f"{route}: the step read {told['answer']}")
            require([file["state"] for file in told["files"]] == ["ready"], f"{route}: {told['files']}")
            state.answer = ANSWER

            # No file at all.
            owed["formats"], upload["fails"] = [], False
            saved = ask(route)
            require(state.order == ["step"] and state.steps[0]["files"] == [], f"{route}: {state.order}")
            require("South" in saved["content"] and saved["metadata"].get("follow_through"), f"{route}: step skipped")

            # The step itself fails: the answer and its file stay.
            owed["formats"], state.step_fails = ["csv"], True
            saved = ask(route)
            require("South" in saved["content"], f"{route}: a failed step lost the answer")
            require(not saved["metadata"].get("follow_through"), f"{route}: a failed step left a result")
            require(saved["metadata"]["generated_analysis_artifacts"], f"{route}: a failed step lost the file")
        state.step_fails = False
        state.answer_seen.set()

        def step_after(conversation_id, **facts):
            state.steps.clear()
            chats.run_chat_turn_follow_through(
                user_message="Export the table.", answer="Here is the table.",
                settings={"enable_suggested_follow_ups": True}, user_settings={},
                conversation_item={"id": conversation_id, "user_id": USER}, user_id=USER,
                conversation_id=conversation_id, scope_type="user", scope_id=USER, selected_agent=object(),
                gpt_client=model, gpt_model="gpt-4o", **facts,
            )
            # With memory changes not allowed here, the reply is corrected once.
            require(state.steps, "The step was not run.")
            return state.steps[0]

        # Every state a file record can have, beside the rules the reply's lines are written with.
        rules = {
            "ready": chats._generated_output_attached, "not_made": chats._generated_output_failed,
            "being_prepared": chats._generated_output_pending,
        }
        for expected, record in (
            ("ready", {"artifact_message_id": "file-1"}),
            ("ready", {"document_id": "document-1"}),
            ("being_prepared", {"export_run_id": "run-1", "status": "queued"}),
            ("being_prepared", {"export_run_id": "run-1", "status": "running"}),
            ("not_made", {"export_run_id": "run-1", "status": "failed"}),
            ("not_made", {"export_run_id": "run-1", "status": "canceled"}),
            ("not_made", {"artifact_message_id": "file-1", "status": "failed"}),
            ("not_made", {"status": "completed"}),
        ):
            record = {"file_name": "sites.csv", "output_format": "csv", **record}
            told = step_after("c-files", generated_files=[record])["files"]
            require([file["state"] for file in told] == [expected], f"{record}: told {told}")
            held = [name for name, rule in rules.items() if rule(record)]
            require(held in ([expected], []) and (held or expected == "not_made"), f"{record}: the reply reads {held}")
        told = step_after(
            "c-files", owed_formats=["csv"],
            generated_files=[{"file_name": "sites.csv", "output_format": "csv", "export_run_id": "r", "status": "canceled"}],
        )["files"]
        require({file["state"] for file in told} == {"not_made"}, f"A stopped export was told as {told}")

        # A Microsoft 365 approval card: told while the card has a button, and only for this reply.
        import functions_msgraph_pending_actions as pending_actions
        from functions_m365_action_cards import record_pending_action_reference
        from functions_m365_context import M365ExecutionContext, m365_execution_context

        buttons = {"can_approve": False, "can_edit": False, "can_send_now": False, "can_cancel": False}
        card = {"id": "action-1", **buttons}
        reads = []

        def read_cards(viewer, conversation_id, *, request_id=None, action_ids=None):
            reads.append((viewer, conversation_id, request_id, action_ids))
            return [card]

        world.stack.enter_context(patch.object(pending_actions, "get_chat_pending_action_cards", read_cards))
        context = M365ExecutionContext(
            USER, USER, "tenant", conversation_id="c-card", request_id="request-1",
            action_configs={"source-action": {"type": "m365_email"}},
        )
        with world.web.test_request_context("/api/chat/stream", method="POST"), m365_execution_context(context):
            require(step_after("c-card")["open_actions"] == [] and reads == [], "No card, so nothing to read.")
            record_pending_action_reference(
                {"id": "action-1", "user_id": USER, "conversation_id": "c-card", "request_id": "request-1"},
            )
            require(step_after("c-card")["open_actions"] == [], "A card with no button was told as open.")
            card["can_cancel"] = True
            require(step_after("c-card")["open_actions"] == ["m365_approval"], "The open card was not told.")
            require(reads[-1] == (USER, "c-card", "request-1", ["action-1"]), f"Read as {reads[-1]}")
            saved = chats.attach_m365_message_provenance(
                {"id": "reply", "conversation_id": "c-card", "role": "assistant", "metadata": {}},
            )
            require(saved["metadata"]["m365_pending_action_ids"] == ["action-1"], f"The reply holds {saved}")
            require(step_after("c-other")["open_actions"] == [], "Another conversation's card was told.")
        require(world.network_attempts == [], f"Network was used: {world.network_attempts}")
    print("Test passed!")
    return True


if __name__ == "__main__":
    if "--probe" in sys.argv:
        sys.exit(0 if run_probe() else 1)
    test_the_step_after_the_files_costs_the_answer_nothing()
    print("Test passed!")
