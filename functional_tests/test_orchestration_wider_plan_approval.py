#!/usr/bin/env python3
# test_orchestration_wider_plan_approval.py
"""
Functional test for the approval of a revised plan that adds to the approved plan.
Version: 1.0.145
Implemented in: 1.0.3

This test ensures that a revised plan which uses a capability or names a source outside
the approved plan is told to the planner once, is then kept for the person's approval
with what it adds, is never started by the server, and stands only while what it adds is
what was saved with it (open item 75 of the orchestration loop proposal).
"""
import importlib
import os
import sys
from copy import deepcopy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.orchestration_attempt_modules import attempt_source
from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_plan_revision import (  # noqa: E402
    _approved, _failed_record, _revised_plan, _revision, _rule, _step,
)

schema = importlib.import_module("functions_orchestration_schema")
successor = importlib.import_module("functions_orchestration_plan_successor")
progress = importlib.import_module("functions_orchestration_progress")
recovery = importlib.import_module("functions_orchestration_recovery")

STATED = {"not_delivered": ["workbook"]}


def _source(*parts):
    """The text of a file of the application, read and closed."""
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


def _wider_plan(*steps):
    approved = _approved()
    answer = _revised_plan()["steps"][1]
    return _revised_plan(
        steps=[*steps, answer], deliverables=approved["deliverables"][:1], not_delivered=[{"id": "workbook"}],
    )


WEB = _step("look_up", "web_search", role="gather", arguments={"query": "tolerance"})
OTHER = _step("read_other", "document_search", role="gather", arguments={
    "query": "tolerance", "document_ids": ["doc-elsewhere"],
})


def _checked(revision, plan):
    revision.merge({"steps": [], "not_delivered": ["workbook"]})
    return revision.check(plan)


def test_a_wider_plan_is_told_once_and_then_kept_for_approval():
    print("Testing a revised plan that adds a capability to the approved plan...")
    revision = _revision(reusable=None)
    # Told once, as a finding with the names: a plan inside the approved one runs now.
    refused = _rule(lambda: _checked(revision, _wider_plan(WEB)))
    assert refused.rule == "plan_adds_to_the_approved_plan"
    assert refused.feedback["capabilities_not_in_the_approved_plan"] == ["web_search"]
    assert "web_search" not in refused.feedback["capabilities_the_approved_plan_uses"]
    assert revision.wider == {}
    # The same plan again stands, with what it adds.
    plan = _checked(revision, _wider_plan(WEB))
    assert revision.wider == {"capabilities": ["web_search"]}
    assert [step["step_id"] for step in plan["steps"]][:1] == ["find_policy"]
    # A plan inside the approved one adds nothing, before or after.
    inside = _revision(reusable=None)
    _checked(inside, _revised_plan(deliverables=_approved()["deliverables"][:1]))
    assert inside.wider == {}
    # A source outside the approved plan and the person's selection is kept the same way.
    sources = _revision(reusable=None)
    _rule(lambda: _checked(sources, _wider_plan(OTHER)))
    _checked(sources, _wider_plan(OTHER, WEB))
    assert sources.wider == {"capabilities": ["web_search"], "sources": ["doc-elsewhere"]}
    print("Test passed!")


def test_a_step_that_acts_outside_the_conversation_is_still_refused():
    print("Testing that approval does not cover a step that acts outside the conversation...")
    revision = _revision(reusable=None)
    acting = _step("send", "action_invoke", role="gather", arguments={"action": "notify"})
    for _try in range(2):
        refused = _rule(lambda: _checked(revision, _wider_plan(acting)))
        assert refused.rule == "step_needs_approval"
    # A plan the server writes itself is held to the approved plan, as before.
    refused = _rule(lambda: successor.check_successor_plan(_approved(), _wider_plan(WEB), {"find_policy"}))
    assert refused.rule == "capability_outside_approved_plan"
    refused = _rule(lambda: successor.check_successor_plan(_approved(), _wider_plan(OTHER), {"find_policy"}))
    assert refused.rule == "source_outside_approved_plan"
    print("Test passed!")


def test_a_wider_plan_is_saved_with_what_it_adds_and_the_server_does_not_start_it():
    print("Testing that the server never starts a plan that adds to the approved one...")
    plan = _wider_plan(WEB)
    saved = recovery.accepted_plan_revision(plan, wider={"capabilities": ["web_search"], "sources": []})
    assert saved["wider"] == {"capabilities": ["web_search"]} and saved["status"] == "accepted"
    assert "wider" not in recovery.accepted_plan_revision(plan)
    assert "wider" not in recovery.accepted_plan_revision(plan, wider={"capabilities": [], "sources": []})

    record = {**_failed_record(), "plan_revision": saved}
    assert recovery.revised_plan_needs_approval(record) == {"capabilities": ["web_search"]}
    assert recovery.revised_plan_needs_approval({**record, "plan_revision": recovery.accepted_plan_revision(plan)}) is None
    assert recovery.revised_plan_needs_approval({**record, "plan_revision": recovery.refused_plan_revision("x")}) is None

    settings = {"enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True}
    ready = {
        "revised_plan_ready": True, "can_use_available_information": True, "eligible": False,
        "requires_confirmation": False, "retry_step_ids": [], "reused_step_ids": [],
    }
    decision, reason = progress.automatic_continuation(record, ready, settings)
    assert decision is not None and decision["kind"] == "available_information" and reason is None, reason
    waiting = {**ready, "revised_plan_needs_approval": True}
    decision, reason = progress.automatic_continuation(record, waiting, settings)
    assert decision is None and reason == progress.OUTCOME_NEEDS_APPROVAL == "needs_approval"

    source = _source("functions_orchestration_recovery.py")
    prepare = source[source.index("def prepare_retry("):]
    assert "server_continuation and use_available and recovery.get('revised_plan_needs_approval') is True" in prepare
    assert "code='approval_required'" in prepare
    route = attempt_source()
    follow = route[route.index("def _continue_failed_run("):route.index("def _mark_turn_not_continued(")]
    # From 1.0.145 an attempt the planner gave no revised plan has ended before the approval check.
    assert follow.index("if not revised:") < follow.index("if recovery.get('revised_plan_needs_approval') is True:")
    assert "accepted_plan_revision(plan, wider=successor.wider)" in route
    print("Test passed!")


def test_a_saved_wider_plan_stands_only_with_what_was_saved_for_approval(monkeypatch):
    print("Testing that a saved plan is read back only with the additions saved with it...")
    plan = _wider_plan(WEB)
    monkeypatch.setattr(recovery, "revision_basis", lambda record: (record["execution_steps"], {"find_policy"}))
    monkeypatch.setattr(recovery, "successor_reused_step_ids", lambda record, candidate: {"find_policy"})

    def stands(revision):
        return recovery._planner_revised_continuation_plan({**_failed_record(), "plan_revision": revision})

    saved = recovery.accepted_plan_revision(plan, wider={"capabilities": ["web_search"]})
    assert stands(saved) == plan
    # The same plan saved as if it added nothing, or as adding something else, gives no plan.
    assert stands(recovery.accepted_plan_revision(plan)) is None
    assert stands({**saved, "wider": {"capabilities": ["deep_research"]}}) is None
    assert stands({**saved, "wider": {"capabilities": ["web_search"], "sources": ["doc-elsewhere"]}}) is None
    # A plan inside the approved one stands with nothing saved, and not with additions claimed.
    inside = _revised_plan(deliverables=_approved()["deliverables"][:1], not_delivered=[{"id": "workbook"}])
    assert stands(recovery.accepted_plan_revision(inside)) == inside
    assert stands({**recovery.accepted_plan_revision(inside), "wider": {"capabilities": ["web_search"]}}) is None
    # A plan changed where it is stored gives no plan.
    changed = deepcopy(saved)
    changed["plan"]["steps"].append(deepcopy(OTHER))
    assert stands(changed) is None

    page = _source("..", "v2_ui", "src", "components", "chat", "OrchestrationRecoveryNotice.tsx")
    assert "Run the revised plan" in page and "It runs only if you start it." in page
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
