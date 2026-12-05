#!/usr/bin/env python3
# test_orchestration_run_endings_after_publish.py
"""
Functional test for an error between a run's publish and its close.
Version: 1.0.20
Implemented in: 1.0.20

This test ensures that once a run's answer is published, read back and saved on the run's
record, an error in a step that follows, before the run is closed, changes nothing the client
is told (item 34 of the loop proposal). The steps are refreshing the conversation
(``conversation_touch``), mirroring the answer to a shared conversation
(``shared_thread_mirror``) and reporting token usage (``usage_report``). The client is told
the saved outcome, the saved record keeps it, the next step still runs, and the error is
logged once with its type and the step's stage.
"""

import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import decoded_frames, input_binding  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

ANSWER = "Prepared answer for the published run."
NOT_CONFIRMED = "Headless message publication was not confirmed."
# Each step between the publish and the close, in the order _finalize runs them, with the
# record that logs its error.
STEPS = {
    "conversation_touch": "The saved conversation index could not be refreshed.",
    "shared_thread_mirror": "A published answer could not be mirrored to its shared conversation.",
    "usage_report": "A saved run's token usage could not be reported.",
}


def _capture(monkeypatch):
    execution = importlib.import_module("functions_orchestration_execution")
    events = []
    monkeypatch.setattr(
        execution, "log_event", lambda message, **kwargs: events.append((message, kwargs.get("extra") or {})),
    )
    return execution, events


def _records(events, text):
    return [extra for message, extra in events if text in message]


def _logged(extra):
    return importlib.import_module("functions_appinsights")._build_logger_extra("message", extra)


def _prepare(harness):
    harness.create(replies=[ANSWER], final_response=input_binding("prepare"))
    return harness.prepare()


def _assert_completed(frames, harness):
    done = decoded_frames(frames)[-1]
    saved = harness.read()
    assert saved["status"] == "completed" and saved["message_saved"] is True
    assert saved["finalization_status"] == "saved" and saved["execution_lease"] is None
    assert done["status"] == "completed" and done["message_saved"] is True
    assert done["full_content"] == ANSWER and done["failure"] is None
    assert done["finalization_status"] == saved["finalization_status"]
    assert done["attempt_index"] == saved.get("attempt_index", 1)
    # The answer stays published.
    assert harness.messages.read_item(done["message_id"], "conversation-1")["content"] == ANSWER
    return done


def _steps(monkeypatch, execution_module, execution, failing):
    """Note each step as _finalize calls it, and make the step named ``failing`` raise."""
    calls = []

    def step(stage, real):
        def run(*args, **kwargs):
            calls.append(stage)
            if stage == failing:
                raise RuntimeError(f"PRIVATE {stage} failure")
            return real(*args, **kwargs)

        return run

    monkeypatch.setattr(
        execution, "_touch_conversation", step("conversation_touch", execution._touch_conversation),
    )
    monkeypatch.setattr(
        execution, "_mirror_to_shared_thread", step("shared_thread_mirror", execution._mirror_to_shared_thread),
    )
    monkeypatch.setattr(
        execution_module, "log_plan_token_usage", step("usage_report", execution_module.log_plan_token_usage),
    )
    return calls


def test_version_includes_the_publish_to_close_fix():
    assert_app_version_at_least("1.0.20")


@pytest.mark.parametrize("failing", list(STEPS))
def test_an_error_after_the_publish_does_not_change_what_the_client_is_told(harness, monkeypatch, failing):
    print(f"Testing an error in the {failing} step after the publish...")
    execution_module, events = _capture(monkeypatch)
    execution = _prepare(harness)
    calls = _steps(monkeypatch, execution_module, execution, failing)
    frames = execution.execute()

    _assert_completed(frames, harness)
    # Every step ran once, in order: a step that failed does not stop the next one.
    assert calls == list(STEPS)
    logged = _records(events, STEPS[failing])
    assert len(logged) == 1
    assert logged[0]["stage"] == failing and logged[0]["error_type"] == "RuntimeError"
    assert not [stage for stage, message in STEPS.items() if stage != failing and _records(events, message)]
    assert not _records(events, NOT_CONFIRMED)
    assert "PRIVATE" not in json.dumps(frames) and "PRIVATE" not in repr(events)
    # The stage reaches the log as its value.
    assert _logged(logged[0])["sc_stage"] == failing
    print("Test passed!")


def test_an_error_inside_the_conversation_refresh_is_logged_once_with_its_stage(harness, monkeypatch):
    print("Testing an error inside the conversation refresh after the publish...")
    execution_module, events = _capture(monkeypatch)
    citations = importlib.import_module("functions_m365_citations")

    def broken(conversation, message):
        raise RuntimeError("PRIVATE merge failure")

    # The refresh adds the answer's Microsoft 365 items to the conversation before saving it.
    monkeypatch.setattr(citations, "merge_m365_items_into_conversation", broken)
    frames = _prepare(harness).execute()

    _assert_completed(frames, harness)
    logged = _records(events, STEPS["conversation_touch"])
    # Logged once, by _finalize, with the step's stage and where the step raised. Before
    # 1.0.20 the step logged it itself under the general stage "execution".
    assert len(logged) == 1
    assert logged[0]["stage"] == "conversation_touch" and logged[0]["error_type"] == "RuntimeError"
    assert logged[0]["error_site"].startswith("functions_orchestration_execution.py:_touch_conversation:")
    assert "PRIVATE" not in json.dumps(frames) and "PRIVATE" not in repr(events)
    print("Test passed!")
