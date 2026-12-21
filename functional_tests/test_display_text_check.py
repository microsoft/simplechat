# test_display_text_check.py
"""
Functional test for the shared check on model-written text shown outside a reply.
Version: 1.0.255
Implemented in: 1.0.195
A finished step's result checked in both output modes in: 1.0.255

``check_display_text`` reads every string the model wrote in an item by the item's typed shape,
checks it once with the reply's own check in check-before-display mode, keeps the decision as a
stamp, and uses a matching stamp again with no scanner call. Outside the mode it does nothing.
"""

import importlib
import sys
from pathlib import Path

import pytest


APP = Path(__file__).resolve().parents[1] / "application" / "single_app"
sys.path.insert(0, str(APP))

checks = importlib.import_module("functions_chat_content_checks")
display = importlib.import_module("functions_display_check")

MODE = {
    "chat_content_output_mode": "check_before_display",
    "enable_content_safety": True, "enable_content_safety_chat_output": True,
    "chat_content_scan_failure_action": "allow_unchecked",
}
QUESTION = {
    "elicitation_id": "input_abc", "contract_version": 1, "run_id": "checkpoint-1", "revision": 1,
    "turn_id": "turn-1",
    "message": "Which report should I build?",
    "requested_schema": {"type": "object", "properties": {
        "report": {"type": "string", "title": "Report", "description": "The report to build",
                   "enum": ["Weekly", "Monthly"], "default": "Weekly"},
    }, "required": ["report"]},
    "ui_hints": {"order": ["report"], "pages": [], "fields": {
        "report": {"input": "choices", "choices": [{"value": "Weekly", "label": "Every week"}]},
    }},
}


class Scanner:
    def __init__(self, status):
        self.status, self.calls = status, []

    def __call__(self, text, checkpoint, *, user_id, settings=None, required_scanners=None):
        self.calls.append(text)
        decision = (
            "block" if self.status == "findings"
            or self.status == "not_checked" and settings.get("chat_content_scan_failure_action") == "block"
            else "allow" if self.status == "passed" else "allow_unchecked"
        )
        return checks.ChatContentDecision(checkpoint, self.status, decision, {"status": self.status})


@pytest.fixture
def scanner(monkeypatch):
    def install(status):
        stub = Scanner(status)
        monkeypatch.setattr(checks, "check_chat_content", stub)
        return stub
    monkeypatch.setitem(sys.modules, "functions_appinsights", type(sys)("functions_appinsights"))
    sys.modules["functions_appinsights"].log_event = lambda *args, **kwargs: None
    return install


def test_every_model_written_string_is_read_and_application_ids_are_not():
    units = checks.display_text_units("agent_question", {**QUESTION, "added_later": {"note": "New text"}})
    for text in ("Which report should I build?", "report", "Report", "The report to build", "Weekly",
                 "Monthly", "Every week", "note", "New text"):
        assert text in units
    for text in ("input_abc", "checkpoint-1", "turn-1"):
        assert text not in units
    with pytest.raises(ValueError):
        checks.display_text_units("unknown_kind", QUESTION)


def test_outside_the_mode_nothing_is_checked_or_kept(scanner):
    stub = scanner("findings")
    for settings in ({**MODE, "chat_content_output_mode": "stream_then_check"},
                     {**MODE, "enable_content_safety_chat_output": False}):
        decision = checks.check_display_text("agent_question", QUESTION, user_id="u", settings=settings)
        assert (decision.state, decision.stamp, decision.checked) == ("not_required", None, False)
    assert stub.calls == []


@pytest.mark.parametrize("status,action,state,reason", [
    ("findings", "allow_unchecked", "withheld", "findings"),
    ("not_checked", "block", "withheld", "not_checked"),
    ("not_checked", "allow_unchecked", "shown", None),
    ("passed", "block", "shown", None),
])
def test_a_check_withholds_as_a_reply_is_withheld(scanner, status, action, state, reason):
    stub = scanner(status)
    settings = {**MODE, "chat_content_scan_failure_action": action}
    decision = checks.check_display_text("agent_question", QUESTION, user_id="u", settings=settings)
    assert (decision.state, decision.reason, decision.checked) == (state, reason, True)
    assert len(stub.calls) == 1
    assert decision.stamp["state"] == state and decision.stamp["chat_content_checks"] == {"status": status}
    assert display.public_display_check(decision.stamp)["state"] == state
    assert "chat_content_checks" not in display.public_display_check(decision.stamp)
    if state == "withheld":
        assert decision.notice == (
            checks.REMOVED_REPLY_MESSAGE if reason == "findings" else checks.UNCHECKED_REPLY_MESSAGE
        )


def test_a_matching_stamp_is_the_decision_and_a_change_checks_once(scanner):
    stub = scanner("passed")
    first = checks.check_display_text("agent_question", QUESTION, user_id="u", settings=MODE)
    again = checks.check_display_text("agent_question", QUESTION, user_id="u", settings=MODE, stamp=first.stamp)
    assert len(stub.calls) == 1 and again.state == "shown" and again.checked is False
    # Application ids are not the model's text: a new id does not check again.
    renamed = {**QUESTION, "elicitation_id": "input_other"}
    checks.check_display_text("agent_question", renamed, user_id="u", settings=MODE, stamp=first.stamp)
    assert len(stub.calls) == 1
    changed = {**QUESTION, "message": "Which other report?"}
    checks.check_display_text("agent_question", changed, user_id="u", settings=MODE, stamp=first.stamp)
    assert len(stub.calls) == 2
    stricter = {**MODE, "content_safety_hate_threshold": 2}
    checks.check_display_text("agent_question", QUESTION, user_id="u", settings=stricter, stamp=first.stamp)
    assert len(stub.calls) == 3


def test_the_settings_fingerprint_is_the_one_the_input_check_used():
    settings = {**MODE, "unrelated_setting": "x", "content_safety_hate_threshold": 4}
    expected = checks.hash_payload({
        key: value for key, value in settings.items()
        if key.startswith(("enable_content_", "chat_content_", "content_safety_"))
    })
    assert checks.content_settings_fingerprint(settings) == expected


@pytest.mark.parametrize("mode", ["stream_then_check", "check_before_display"])
def test_a_finished_steps_result_is_checked_in_both_output_modes(scanner, mode):
    settings = {**MODE, "chat_content_output_mode": mode}
    stub = scanner("passed")
    shown = checks.check_display_text("step_result", {"text": "Findings"}, user_id="u", settings=settings)
    assert (shown.state, shown.checked) == ("shown", True) and shown.stamp and len(stub.calls) == 1
    again = checks.check_display_text(
        "step_result", {"text": "Findings"}, user_id="u", settings=settings, stamp=shown.stamp,
    )
    assert (again.state, again.checked) == ("shown", False) and len(stub.calls) == 1
    blocked = scanner("findings")
    changed = checks.check_display_text(
        "step_result", {"text": "Other findings"}, user_id="u", settings=settings, stamp=shown.stamp,
    )
    assert changed.state == "withheld" and len(blocked.calls) == 1


def test_a_finished_steps_result_is_not_checked_without_an_output_scanner(scanner):
    stub = scanner("findings")
    decision = checks.check_display_text(
        "step_result", {"text": "Findings"}, user_id="u",
        settings={**MODE, "enable_content_safety_chat_output": False},
    )
    assert (decision.state, decision.stamp) == ("not_required", None) and stub.calls == []
