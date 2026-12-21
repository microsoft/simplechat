#!/usr/bin/env python3
# test_orchestration_run6_findings.py
"""
Functional test for the 30 November 2026 second-run findings.
Version: 1.0.50
Implemented in: 0.261.509

This test ensures that a user settings document is copied as a plain dict without the Cosmos
response headers, that the plan card shows no approval buttons while the server is starting
a plan that was approved automatically, and that a refused tabular requirement names the
documents it is about.
"""

import copy
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_dependency_planner import planner  # noqa: E402,F401 (fixture)
from test_orchestration_dependency_runtime import runtime  # noqa: E402,F401 (fixture)
from test_support.app_stubs import APP_ROOT  # noqa: E402

UI_ROOT = os.path.join(os.path.dirname(str(APP_ROOT)), "v2_ui", "src")


def _read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as handle:
        return handle.read()


def _clone():
    """The copy function, taken from the settings module's source (the module needs a database)."""
    source = _read(str(APP_ROOT), "functions_settings.py")
    begin = source.index("def _clone_user_settings_doc(doc):")
    scope = {"copy": copy}
    exec(source[begin:source.index("\n\n\n", begin)], scope)  # noqa: S102 - this repository's own source
    return scope["_clone_user_settings_doc"]


class _Headers:
    """Stands for the response headers another request is changing: it cannot be copied."""

    def __deepcopy__(self, memo):
        raise RuntimeError("OrderedDict mutated during iteration")


class _Response(dict):
    """A Cosmos point-read response: a dict that also carries the response headers."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._response_headers = _Headers()


def test_a_settings_document_is_copied_without_the_response_headers():
    clone = _clone()
    response = _Response(id="user-1", settings={"theme": "dark", "items": [1, 2]})
    # Copying the response itself walks the shared headers, which is what failed in the run.
    with pytest.raises(RuntimeError, match="mutated during iteration"):
        copy.deepcopy(response)
    copied = clone(response)
    assert type(copied) is dict and copied == {"id": "user-1", "settings": {"theme": "dark", "items": [1, 2]}}
    assert not hasattr(copied, "_response_headers")
    # The copy is independent of the document it came from.
    copied["settings"]["items"].append(3)
    assert response["settings"]["items"] == [1, 2]
    assert clone(None) == {} and clone({}) == {}


def test_the_plan_card_asks_for_no_approval_while_the_server_starts_the_run():
    card = _read(UI_ROOT, "components", "chat", "OrchestrationPlanCard.tsx")
    # The signal is the saved question's planning status, set by the controller for a turn the
    # server manages: `planning` for an automatically approved plan, `awaiting_review` otherwise.
    controller = _read(UI_ROOT, "lib", "orchestrationController.ts")
    assert "status: normalized.approval.mode === 'auto' ? 'planning' : 'awaiting_review'," in controller
    # 0.261.524: the card also stays hidden once the server has marked the run running.
    assert "status === 'planning' || status === 'running'" in card
    guard = card.index("if (serverIsStartingRun && !awaitingApproval && !held && !plan.requires_fresh_review")
    buttons = card.index("aria-label={held || continuedAutomatically ? 'Run the saved plan' : 'Approve and run the plan'}")
    running = card.index("if (runInFlight || waiting) {")
    # After the running view, before the approval buttons, and it renders nothing.
    assert running < guard < buttons
    assert "&& !planHasApprovalFloor(plan)) {\n        return null;" in card[guard:buttons].replace("\r\n", "\n")


def _tabular_plan(read_ids, required_ids):
    return {"steps": [
        {"step_id": "read", "capability_id": "document_search", "enabled": True,
         "arguments": {"document_ids": list(read_ids)}},
        {"step_id": "answer", "capability_id": "compose", "enabled": True,
         "arguments": {"tabular_requirement": {"mode": "overview", "document_ids": list(required_ids)}},
         "inputs": {"evidence": {"binding": {"step_id": "read", "output_name": "prepared"}}}},
    ]}


def test_a_refused_tabular_requirement_names_the_sources(planner):  # noqa: F811
    schema = sys.modules["functions_orchestration_schema"]
    kinds = {"file-a": "tabular", "file-b": "tabular"}

    with pytest.raises(schema.PlanValidationError) as caught:
        schema._validate_tabular_composition_requirements(
            _tabular_plan(["file-a"], ["file-a", "file-b"]), kinds, selected_document_ids=list(kinds),
        )
    error = caught.value
    assert (error.code, error.rule) == ("plan_arguments_invalid", "tabular_requirement_sources_invalid")
    assert error.feedback["tabular_requirement_document_ids_not_read_upstream"] == ["file-b"]
    assert error.feedback["document_ids_read_upstream_of_this_step"] == ["file-a"]

    with pytest.raises(schema.PlanValidationError) as caught:
        schema._validate_tabular_composition_requirements(
            _tabular_plan(["file-a", "file-b"], ["file-a"]), kinds, selected_document_ids=list(kinds),
        )
    error = caught.value
    assert (error.code, error.rule) == ("plan_arguments_invalid", "tabular_requirement_sources_incomplete")
    assert error.feedback["tabular_document_ids_missing_from_requirement"] == ["file-b"]
    # The planner is asked to correct this refusal, and is told the names.
    assert planner.plan_refusal_correctable(error.code, error.rule)
    assert '"file-b"' in planner.plan_repair_message(error)

    # A requirement that names exactly what is read is accepted as before.
    schema._validate_tabular_composition_requirements(
        _tabular_plan(["file-a", "file-b"], ["file-a", "file-b"]), kinds, selected_document_ids=list(kinds),
    )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
