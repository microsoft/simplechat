# test_user_input_question_content_check.py
"""
Functional test for the content check on an agent's question text.
Version: 1.0.195
Implemented in: 1.0.195

In check-before-display mode an agent's question (its message, field titles, descriptions and
choices) passes the content check a reply passes, once, before it is saved. A withheld question
is not saved: the agent is told through the question function's finding, and after the finding
limit the turn ends on the reply's withheld notice. A saved question is served from its saved
decision with no second scanner call, checked again once only when its text or the content
settings changed, and served without its text when that check withholds it. Outside the mode
nothing changes. Uses the installed Semantic Kernel loop and SDK-default Cosmos doubles; the
scanners are counted stubs.
"""

import asyncio
import functools
import importlib
import json
import sys
from types import SimpleNamespace

import pytest

from test_support.versioning import assert_app_version_at_least
from test_guided_user_input import (  # noqa: F401  (fixtures)
    PRIVATE_QUESTION, continuation_services, input_runtime, question_call, question_spec, runtime,
)


MODE = {
    "chat_content_output_mode": "check_before_display",
    "enable_content_safety": True, "enable_content_safety_chat_output": True,
    "chat_content_scan_failure_action": "allow_unchecked",
}
OFF = {**MODE, "chat_content_output_mode": "stream_then_check"}
RETURNED = "[USER_INPUT] A question's specification was returned to its author."
OPENED = "[USER_INPUT] An agent's question to the user was opened."


class Scanner:
    """A counted stand-in for the reply's check: each call returns the next status."""

    def __init__(self, checks, statuses):
        self.checks, self.statuses, self.texts = checks, list(statuses), []

    def __call__(self, text, checkpoint, *, user_id, settings=None, required_scanners=None):
        assert checkpoint == "chat_output"
        self.texts.append(text)
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        decision = (
            "block" if status == "findings"
            or status == "not_checked" and settings.get("chat_content_scan_failure_action") == "block"
            else "allow" if status == "passed" else "allow_unchecked"
        )
        notice = (
            self.checks.REMOVED_REPLY_MESSAGE if status == "findings"
            else self.checks.UNCHECKED_REPLY_MESSAGE if decision == "block" else None
        )
        metadata = {
            "schema_version": 1, "checkpoint": checkpoint, "origin": "assistant", "status": status,
            "complete": status != "not_checked", "decision": decision,
            "content_fingerprint": "fingerprint", "attempted_at": "2026-12-12T00:00:00+00:00", "scanners": [],
        }
        return self.checks.ChatContentDecision(checkpoint, status, decision, metadata, notice)


def _checks(monkeypatch, settings, statuses):
    checks = importlib.import_module("functions_chat_content_checks")
    scanner = Scanner(checks, statuses)
    monkeypatch.setattr(checks, "check_chat_content", scanner)
    owner = importlib.import_module("functions_user_input")
    monkeypatch.setattr(owner, "check_display_text", functools.partial(checks.check_display_text, settings=settings))
    monkeypatch.setattr(checks, "log_event", lambda *args, **kwargs: None, raising=False)
    return checks, scanner


def _saved_questions(env):
    return [row for row in env.store.items.values() if row.get("record_type") == "user_input_request"]


def test_a_question_whose_text_has_a_finding_goes_back_to_its_author_unsaved(input_runtime, monkeypatch):
    assert_app_version_at_least("1.0.195")
    env = input_runtime
    checks, scanner = _checks(monkeypatch, MODE, ["findings", "passed"])
    plugin = importlib.import_module("semantic_kernel_plugins.user_input_plugin")
    logged = []
    monkeypatch.setattr(plugin, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    withheld_spec = {**question_spec(), "message": PRIVATE_QUESTION}
    env.runtime.replies[1:2] = [
        question_call(json.dumps(withheld_spec), "withheld-call"),
        question_call(json.dumps(question_spec()), "question-call"),
    ]
    with pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    # The corrected question opened; the withheld one was never saved.
    assert stopped.value.created is True
    (saved,) = _saved_questions(env)
    assert saved["question"]["message"] == question_spec()["message"]
    assert saved["display_check"]["state"] == "shown" and saved["display_check"]["kind"] == "agent_question"
    assert stopped.value.input_request["display"] == {"state": "shown"}
    # The model was told, as the function's result, with no part of the question's text.
    finding = {
        "error_code": "input_withheld", "validation_rule": "content_check_findings",
        "question_opened": False, "findings_returned": 1, "finding_limit": plugin.SPECIFICATION_FINDING_LIMIT,
    }
    assert json.dumps({"finding": finding}) in env.runtime.requests[-1].replace('\\"', '"')
    assert len([message for message, _details in logged if message == RETURNED]) == 1
    assert PRIVATE_QUESTION not in json.dumps([details["extra"] for _message, details in logged])
    # Each question was checked once, whole: its message, titles and choices together.
    assert len(scanner.texts) == 2 and PRIVATE_QUESTION in scanner.texts[0]
    for unit in ("Who is this for?", "What matters?", "Which format?", "Team", "Leadership", "brief", "full"):
        assert unit in scanner.texts[1]


def test_a_question_withheld_past_the_limit_ends_the_answer_with_its_check(input_runtime, monkeypatch):
    env = input_runtime
    checks, _scanner = _checks(monkeypatch, MODE, ["findings"])
    plugin = importlib.import_module("semantic_kernel_plugins.user_input_plugin")
    logged = []
    monkeypatch.setattr(plugin, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    limit = plugin.SPECIFICATION_FINDING_LIMIT
    env.runtime.replies[1:2] = [
        question_call(json.dumps(question_spec()), f"withheld-{index}") for index in range(limit + 1)
    ]
    contracts = importlib.import_module("agent_interaction_contracts")
    with pytest.raises(contracts.QuestionWithheld) as failure:
        asyncio.run(env.invoke())
    assert (failure.value.code, failure.value.rule) == ("input_withheld", "content_check_findings")
    # The route that ends the turn saves the reply's notice from the private check it carries.
    assert failure.value.decision.notice == checks.REMOVED_REPLY_MESSAGE
    assert failure.value.decision.result.blocked is True
    assert failure.value.orchestration_failure_code == "display_text_withheld"
    assert not _saved_questions(env)
    assert not [message for message, _details in logged if message == OPENED]
    assert env.effects == ["completed-before-question"]


def test_an_unfinished_check_follows_the_reply_failure_action(input_runtime, monkeypatch):
    env = input_runtime
    _checks(monkeypatch, MODE, ["not_checked"])
    with pytest.raises(env.stop):
        asyncio.run(env.invoke())
    (saved,) = _saved_questions(env)
    # allow_unchecked: shown, with the private not-checked record kept beside it.
    assert saved["display_check"]["state"] == "shown"
    assert saved["display_check"]["chat_content_checks"]["status"] == "not_checked"


def test_outside_check_before_display_nothing_changes(input_runtime, monkeypatch):
    env = input_runtime
    _checks_, scanner = _checks(monkeypatch, OFF, ["findings"])
    with pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    (saved,) = _saved_questions(env)
    assert "display_check" not in saved and "display" not in stopped.value.input_request
    assert scanner.texts == []


def _served(env, monkeypatch, settings, statuses, item):
    checks, scanner = _checks(monkeypatch, settings, statuses)
    incidents = []
    monkeypatch.setitem(sys.modules, "functions_chat_content_review", SimpleNamespace(
        record_chat_content_incident=lambda message, user_id: incidents.append((message, user_id)),
    ))
    served = env.owner.checked_request("actor", item)
    return checks, scanner, incidents, served


def test_a_saved_question_is_served_from_its_decision_and_checked_again_only_when_rules_change(
    input_runtime, monkeypatch,
):
    env = input_runtime
    _checks(monkeypatch, MODE, ["passed"])
    with pytest.raises(env.stop):
        asyncio.run(env.invoke())
    (saved,) = _saved_questions(env)
    item = env.owner.read_request("actor", saved["id"])
    # Same text, same rules: no scanner call, served as saved.
    _c, scanner, _i, served = _served(env, monkeypatch, MODE, ["findings"], item)
    assert scanner.texts == [] and env.owner.safe_request(served)["question"] == item["question"]
    # The rules changed while it waited: checked once, the new decision saved, the text withheld.
    stricter = {**MODE, "content_safety_hate_threshold": 2}
    checks, scanner, incidents, served = _served(env, monkeypatch, stricter, ["findings"], item)
    assert len(scanner.texts) == 1 and len(incidents) == 1
    projected = env.owner.safe_request(served)
    assert "question" not in projected
    assert projected["display"] == {
        "state": "withheld", "reason": "findings", "notice": checks.REMOVED_REPLY_MESSAGE,
    }
    assert env.owner.read_request("actor", item["id"])["display_check"]["state"] == "withheld"
    # Served again: the saved decision, with no further call.
    _c, scanner, _i, again = _served(
        env, monkeypatch, stricter, ["passed"], env.owner.read_request("actor", item["id"]),
    )
    assert scanner.texts == [] and "question" not in env.owner.safe_request(again)
    # A withheld question can be cancelled, never answered.
    answer = {"revision": 1, "submission_id": "s-1", "context": {}, "response": {
        "action": "accept", "content": {"audience": "Team", "focus": ["Risks"], "format": "brief"},
    }}
    with pytest.raises(env.owner.UserInputError) as refused:
        env.owner.answer_request("actor", item["id"], answer)
    assert refused.value.rule == "question_withheld"
    cancelled = env.owner.answer_request("actor", item["id"], {
        **answer, "response": {"action": "cancel", "content": {}},
    })
    assert cancelled["status"] == "cancelled"


def test_a_question_served_after_the_mode_is_turned_off_is_shown(input_runtime, monkeypatch):
    env = input_runtime
    _checks(monkeypatch, MODE, ["passed"])
    with pytest.raises(env.stop):
        asyncio.run(env.invoke())
    (saved,) = _saved_questions(env)
    item = {**env.owner.read_request("actor", saved["id"]), "display_check": {
        **saved["display_check"], "state": "withheld", "reason": "findings",
    }}
    _c, scanner, _i, served = _served(env, monkeypatch, OFF, ["findings"], item)
    projected = env.owner.safe_request(served)
    assert scanner.texts == [] and "display" not in projected and projected["question"] == item["question"]


def test_the_wait_says_a_question_was_withheld_and_offers_only_stop():
    person_wait = importlib.import_module("functions_person_wait")
    event = {"type": "user_input_required", "input_request": {
        "id": "input_1", "display": {"state": "withheld", "reason": "not_checked", "notice": "Notice"},
    }}
    waiting = person_wait.interaction_person_wait(event, subject_type="chat_turn", subject_id="turn-1")
    assert waiting["display"] == {"state": "withheld", "reason": "not_checked"}
    assert waiting["choices"] == ["stop"] and person_wait.is_person_wait(waiting)
    shown = person_wait.interaction_person_wait(
        {**event, "input_request": {"id": "input_1", "display": {"state": "shown"}}},
        subject_type="chat_turn", subject_id="turn-1",
    )
    assert shown["choices"] == ["answer", "stop"] and shown["display"] == {"state": "shown", "reason": None}
    plain = person_wait.interaction_person_wait(
        {**event, "input_request": {"id": "input_1"}}, subject_type="chat_turn", subject_id="turn-1",
    )
    assert "display" not in plain and person_wait.is_person_wait(plain)
    assert not person_wait.is_person_wait({**plain, "display": {"state": "hidden", "reason": None}})
    with pytest.raises(person_wait.PersonWaitError):
        person_wait.build_person_wait(
            "approval", subject_type="workflow_run", subject_id="run-1",
            display={"state": "withheld", "reason": "findings"},
        )


def test_a_withheld_question_fails_an_orchestration_step_with_its_own_code():
    from test_support.app_stubs import stubbed_app_imports

    with stubbed_app_imports():
        schema = importlib.import_module("functions_orchestration_schema")
        failures = importlib.import_module("functions_orchestration_failures")
        contracts = importlib.import_module("agent_interaction_contracts")
        checks = importlib.import_module("functions_chat_content_checks")
        decision = checks.DisplayTextDecision("withheld", "findings")
        try:
            raise RuntimeError("agent stopped") from contracts.QuestionWithheld(decision)
        except RuntimeError as error:
            failure = schema.failure_from_exception(error)
        assert failure["code"] == "display_text_withheld"
        assert failure["message"] == failures.FAILURE_MESSAGES["display_text_withheld"]


def _withheld_branches(path, variable):
    import ast
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "application" / "single_app" / path).read_text(encoding="utf-8")
    branches = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ExceptHandler) or not isinstance(node.type, ast.Name) or node.type.id != "Exception":
            continue
        first = node.body[0]
        if (
            isinstance(first, ast.Assign) and isinstance(first.value, ast.Call)
            and getattr(first.value.func, "id", None) == "find_agent_interaction"
            and len(first.value.args) > 1 and getattr(first.value.args[1], "id", None) == "QuestionWithheld"
        ):
            branch = node.body[1]
            assert isinstance(branch, ast.If) and isinstance(branch.body[-1], ast.Return)
            called = {getattr(call.func, "id", None) for call in ast.walk(branch) if isinstance(call, ast.Call)}
            branches.append(called)
    return branches


def test_both_streams_end_a_turn_withheld_past_the_limit_as_a_removed_reply():
    """The classic stream and the answer's continuation save the reply's withheld notice, as a
    removed reply is saved, before any other failure handling runs."""
    (classic,) = _withheld_branches("route_backend_chats.py", "withheld_question")
    assert {"retract_message_content", "remember_checked_reply", "_persist_screened_assistant",
            "public_chat_payload", "blocked_chat_payload"} <= classic
    (continued,) = _withheld_branches("route_backend_user_input.py", "withheld")
    assert {"retract_message_content", "_persist_screened_assistant", "finish_request",
            "finish_chat_turn_wait"} <= continued
