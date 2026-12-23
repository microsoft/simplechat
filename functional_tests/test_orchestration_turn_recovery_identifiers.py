# test_orchestration_turn_recovery_identifiers.py
#!/usr/bin/env python3
"""
Functional test for the identifiers that let an orchestration turn be found again.
Version: 1.0.426
Implemented in: 0.261.099
Chat content-check metadata binding included in: 0.261.131
Shared conversation question posting included in: 0.261.270
Saved source scope returned with the question in: 1.0.193

A run is only recoverable if its question can be found in the thread. The live card stamps
``orchestration_turn_id`` on its optimistic user bubble, but the server saved the same message
without it, so a thread fetched fresh -- after a reload, in another tab, on another device -- had
nothing to match a run against. This adds the stamp on the server side too.

The other half is the re-run guard. Now that a pending approval can be picked up on a second
device, two browsers can hold the same card, and the endpoint has to refuse the second approval
rather than doing the work twice. It already did; this pins that behaviour down so it is not
removed by someone who does not know it is now load-bearing.

This test asserts:

  * The plan route saves the user message with its turn id in metadata.
  * The run record keeps ``turn_id`` and ``user_message_id``, which is why existing runs need no
    migration to become recoverable.
  * The run route refuses a plan that is already running or completed, and says so with a 409.
  * The run route takes the plan, seeds and question from the stored record rather than the
    request body, which is what makes approving from a second device safe.
"""

import ast
import re
import sys
from pathlib import Path
from unittest.mock import Mock

from flask import g, has_request_context

sys.path.append(str(Path(__file__).resolve().parent))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_support.orchestration_attempt_modules import attempt_source  # noqa: E402
from test_support.app_stubs import import_app_module  # noqa: E402


IMPLEMENTED_IN = "0.261.099"

ROOT_DIR = Path(__file__).resolve().parents[1]
ROUTE_FILE = ROOT_DIR / "application" / "single_app" / "route_backend_orchestration.py"


def _function_source(name):
    """The source of one function in the route module, found wherever it is nested."""
    source = attempt_source()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(source, node)
    raise AssertionError(f"{name} is not defined in {ROUTE_FILE.name}")


def test_version_is_at_least_the_implementing_release():
    """The turn id stamp shipped in IMPLEMENTED_IN, so the app must be at least it."""
    print("Testing the app version is at least the implementing release...")
    try:
        assert_app_version_at_least(IMPLEMENTED_IN)
        print(f"  ok  config.py VERSION is at least {IMPLEMENTED_IN}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        return False


def test_user_message_is_saved_with_its_turn_id():
    """The saved question carries orchestration_turn_id, so a fetched thread can be matched."""
    print("Testing the user message is stamped with its turn id...")
    try:
        # The plan route delegates the save, so the stamp lives in the helper. What matters
        # is that the helper writes it for every orchestrated question -- the flat key is
        # what the reloaded thread matches on, and a stamp applied only in some cases is the
        # same as no stamp at all for the cases it misses.
        body = _function_source("_save_turn_message")

        assert "orchestration_turn_id" in body, (
            "the question must be saved with its turn id in metadata"
        )

        metadata_block = re.search(
            r"metadata\s*=\s*\{(.*?)\n    \}", body, flags=re.DOTALL
        ) or re.search(r"metadata\s*=\s*\{([^}]*)\}", body, flags=re.DOTALL)
        assert metadata_block, "could not find the metadata the helper builds"
        assert "orchestration_turn_id" in metadata_block.group(1), (
            "the turn id must be stamped unconditionally, not inside a branch:\n"
            + metadata_block.group(1)
        )
        assert re.search(r"['\"]orchestration_turn_id['\"]\s*:\s*turn_id", metadata_block.group(1)), (
            "the stamp must carry the turn id itself, not a literal"
        )

        # And the plan route must still route through that helper.
        plan_body = _function_source("orchestration_plan")
        persistence_body = _function_source("_persist_planned_turn")
        assert "_persist_planned_turn(" in plan_body and "_save_turn_message(" in persistence_body, (
            "the plan route must reach the stamping helper through its persistence boundary"
        )
        print("  ok  the question is saved with its turn id")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_save_message_accepts_metadata():
    """The helper the plan route uses must actually persist the metadata it is handed."""
    print("Testing _save_message persists metadata...")
    try:
        body = _function_source("_save_message")
        signature = body.split("\n", 1)[0]
        assert "metadata" in signature, (
            f"_save_message must take metadata, saw {signature!r}"
        )
        # It has to reach the document, not just the signature.
        assert re.search(r"metadata", body.split("\n", 1)[1]), (
            "the metadata argument must be written onto the message document"
        )
        print("  ok  _save_message takes and stores metadata")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_run_record_keeps_the_turn_and_question_ids():
    """The stored run keeps turn_id and user_message_id, so old runs recover without migration."""
    print("Testing the run record keeps its turn and question ids...")
    try:
        saved_messages = []
        created_runs = []
        turn_context = {'turn_id': 'turn-1', 'user_message': 'The original question'}

        def save_message(conversation_id, user_id, turn_id, message, **kwargs):
            saved_messages.append((conversation_id, user_id, turn_id, message))
            assert kwargs['previous'] is turn_context
            return 'saved-question', 'question-fingerprint', None

        def create_run(plan, user_id, **kwargs):
            created_runs.append((plan, user_id, {**kwargs, 'turn_context': dict(kwargs['turn_context'])}))

        memory = import_app_module("functions_orchestration_memory")
        checks = import_app_module("functions_chat_content_checks")
        context = import_app_module("functions_orchestration_context")
        authorize = Mock(return_value={"id": "conversation-1", "user_id": "user-1"})
        latest_run = Mock(return_value=None)
        mirror = Mock()
        namespace = {
            '_save_turn_message': save_message, 'create_orchestration_run': create_run,
            'validate_memory_context': memory.validate_memory_context,
            '_authorize_context_conversation': authorize,
            'get_latest_turn_run': latest_run,
            '_mirror_planned_turn': mirror,
            'CHECK_METADATA': checks.CHECK_METADATA,
            'image_reference_provenance_from_seeds': context.image_reference_provenance_from_seeds,
            'g': g, 'has_request_context': has_request_context,
        }
        for name in ('_validate_turn_memory_context', '_persist_planned_turn'):
            exec(compile(_function_source(name), str(ROUTE_FILE), 'exec'), namespace)
        plan = {'run_id': 'run-1'}
        namespace['_persist_planned_turn'](plan, turn_context, 'user-1', 'conversation-1')

        authorize.assert_called_once_with('conversation-1', 'user-1')
        latest_run.assert_called_once_with('conversation-1', 'user-1', 'turn-1')
        # A shared conversation's question is posted to its thread under the saved message id.
        mirror.assert_called_once_with('conversation-1', 'user-1', 'saved-question', turn_context)
        assert saved_messages == [('conversation-1', 'user-1', 'turn-1', 'The original question')]
        assert len(created_runs) == 1, 'the turn must be persisted once'
        stored_plan, stored_user, arguments = created_runs[0]
        assert stored_plan == plan and stored_user == 'user-1'
        assert arguments['conversation_id'] == 'conversation-1'
        assert arguments['idempotent'] is True
        assert arguments['expected_previous_run'] is None
        assert arguments['turn_context'] == {
            'turn_id': 'turn-1',
            'user_message': 'The original question',
            'user_message_id': 'saved-question',
            'user_message_fingerprint': 'question-fingerprint',
        }, 'identifiers must already be present when the run is created'
        print("  ok  the run record keeps both identifiers")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_run_route_refuses_a_plan_that_already_ran():
    """A second approval, from a second device, is refused rather than doing the work twice."""
    print("Testing the run route refuses an already-run plan...")
    try:
        route_body = _function_source("orchestration_run")
        assert "return _run_saved_plan(" in route_body
        assert "_admit_attempt(data, " in _function_source("_run_saved_plan")
        body = _function_source("_admit_attempt")

        guard = re.search(
            r"if\s+(?:record\.get\('started_at'\)\s+or\s+)?record\.get\('status'\)\s+in\s+\(([^)]*)\)", body
        )
        assert guard, "the run route must guard against re-running a plan"
        guarded = guard.group(1)
        assert "PLAN_STATUS_RUNNING" in guarded, "a running plan must not be run again"
        assert "PLAN_STATUS_COMPLETED" in guarded, "a completed plan must not be run again"
        assert "record.get('started_at') or" in guard.group(0), (
            "a previously started run must remain protected even after its status changes"
        )

        after = body[guard.end():guard.end() + 400]
        assert "409" in after, (
            "the refusal must be a 409 so the client can tell it apart from a failure"
        )
        print("  ok  a plan that is running or completed is refused with a 409")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_run_route_trusts_the_record_not_the_request():
    """The plan, seeds and question come from the stored run, not from whoever posted."""
    print("Testing the run route reads the plan from the stored record...")
    try:
        route_body = _function_source("orchestration_run")
        assert "return _run_saved_plan(" in route_body
        assert "_admit_attempt(data, " in _function_source("_run_saved_plan")
        body = _function_source("_admit_attempt")

        for field in ("plan", "seeds", "user_message"):
            assert re.search(rf"record\.get\('{field}'", body), (
                f"{field!r} must be read from the stored record, so a second device only has "
                "to name the run rather than reconstruct it"
            )
        print("  ok  the run route takes its inputs from the record")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


TESTS = [
    test_version_is_at_least_the_implementing_release,
    test_user_message_is_saved_with_its_turn_id,
    test_save_message_accepts_metadata,
    test_run_record_keeps_the_turn_and_question_ids,
    test_run_route_refuses_a_plan_that_already_ran,
    test_run_route_trusts_the_record_not_the_request,
]


def main():
    results = []
    for test in TESTS:
        print(f"\nRunning {test.__name__}...")
        results.append(test())
    print(f"\nResults: {sum(results)}/{len(results)} tests passed")
    return all(results)


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
