#!/usr/bin/env python3
# test_orchestration_plan_reply_context_fill.py
"""
Functional test for the context ring on conversations whose replies came from plans.
Version: 1.0.405
Implemented in: 0.261.536
Updated in: 1.0.405 (the size is read from the answer step's record)

This test ensures that an orchestration plan's reply records the size of the request that wrote
its answer (`metadata.context_fill`), so the V2 context ring and Context tab appear for a
conversation made only of plan replies. A plan's token counts are summed over many requests and
are never used as a size; the compose request is the one that carried the conversation.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

# The application path is established above, before application imports.
import functions_orchestration_usage as plan_usage  # noqa: E402


def test_answer_context_fill_reads_the_provider_count():
    """The fill is the compose request's input count against the answer model's limit."""
    fill = plan_usage.answer_context_fill(
        "gpt-5", {"prompt_tokens": 46000, "completion_tokens": 900, "total_tokens": 46900}, 200000,
    )
    assert fill == {"model": "gpt-5", "peak_request": 46000, "limit": 200000, "percent": 23}

    class Usage:
        prompt_tokens, completion_tokens, total_tokens = 9000, 10, 9010

    assert plan_usage.answer_context_fill("gpt-5", Usage(), None) == {
        "model": "gpt-5", "peak_request": 9000, "limit": None, "percent": None,
    }
    assert plan_usage.answer_context_fill("m", {"prompt_tokens": 5000}, 1000)["percent"] == 100
    # No input count, no fill: the ring stays off rather than showing a guess.
    for usage in (None, {}, {"prompt_tokens": 0}, {"prompt_tokens": "9"}, object()):
        assert plan_usage.answer_context_fill("gpt-5", usage, 200000) is None
    assert plan_usage.answer_context_fill("gpt-5", {"prompt_tokens": 10}, 0)["limit"] is None


def test_compose_requests_record_and_finalize_saves_the_fill():
    """The compose stage is one named constant; its request is recorded and saved on the reply."""
    assert plan_usage.ANSWER_COMPOSE_STAGE == "orchestration_compose"
    composition = (APP / "functions_orchestration_composition.py").read_text(encoding="utf-8")
    assert "from functions_orchestration_usage import ANSWER_COMPOSE_STAGE" in composition
    assert "stage='orchestration_compose'" not in composition
    assert composition.count("stage=ANSWER_COMPOSE_STAGE") == 2

    execution = (APP / "functions_orchestration_execution.py").read_text(encoding="utf-8")
    # From 1.0.405 the compose request is noted in the run's observations and the reply reads
    # the answer step's record (test_orchestration_answer_context_fill_record.py).
    recorded = execution.index("answer_request=stage == ANSWER_COMPOSE_STAGE,")
    observed = execution.index("observations, model.deployment, usage, limit=_request_limit(invoke_prompt),")
    assert recorded > observed
    saved = execution.index('metadata["context_fill"] = context_fill')
    assert saved > execution.index('metadata["usage_by_model"] = public_usage_by_model(usage_rows)')
    assert saved < execution.index('"metadata": metadata, **model_metadata, **reasoning,')


def test_v2_reads_the_fill_for_plan_replies():
    """The V2 reader takes a plan reply's fill as its size and explains it in the Context tab."""
    reader = (ROOT / "application" / "v2_ui" / "src" / "lib" / "contextUsage.ts").read_text(encoding="utf-8")
    assert "const fill = bag(metadata.context_fill);" in reader
    assert "plan: usage.plan," in reader
    view = (ROOT / "application" / "v2_ui" / "src" / "components" / "chat" / "ContextUsage.tsx").read_text(encoding="utf-8")
    assert "if (usage.plan) {" in view
    assert "data-context-plan" in view


def run_all():
    tests = [
        test_answer_context_fill_reads_the_provider_count,
        test_compose_requests_record_and_finalize_saves_the_fill,
        test_v2_reads_the_fill_for_plan_replies,
    ]
    for test in tests:
        print(f"Testing {test.__name__}...")
        try:
            test()
            print("Test passed!")
        except Exception as error:
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
            return False
    return True


if __name__ == "__main__":
    sys.exit(0 if run_all() else 1)
