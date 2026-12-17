#!/usr/bin/env python3
# test_orchestration_step_field_form.py
"""
Functional test for the form a run raises before a step that needs what only the person can give.
Version: 1.0.269
Implemented in: 1.0.268

This test ensures, through the production executor, leases, checkpoints, question store and
continuation claims, that one form asks for everything the plan states as missing before any
email or invite step runs; that the answer reaches the write gate; that going on without
answering, letting the form expire and having nobody to ask each complete the run with the
prepared content in the reply and the reason stated; that nothing is made in those cases; that
only one caller completes an expired form; that a plan saved before 1.0.268 runs as it did; and that
the reply names whoever an email went without, because the person never wrote their address. From
1.0.269 it also takes a form raised at a call of a running step through the same run.

Only the model, the action's own call and storage I/O are doubled.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
from datetime import datetime, timedelta, timezone
import importlib
import json

from flask import Flask, session
import pytest

from test_action_credentials_orchestration_continuation import (
    configure_real_credentials, harness, initialized_continuation,  # noqa: F401
)
from test_action_personal_credentials import CredentialContainer, manifest
from test_orchestration_action_chart_delivery import ACTION, _enable_action, _normalize, _store
from test_orchestration_harness_scheduler import tick
from test_support.orchestration_harness_execution import compose_step, input_binding


DAY = 24 * 60 * 60
PERSON = "reader@example.test"


def capability(function, mode):
    return {
        "function_name": function, "description": function, "execution_intent": "operate", "delivery_mode": mode,
    }


def ask(function, *fields, item=1):
    return [{"function": function, "field": field, "origin": "ask", "item": item} for field in fields]


def operate(step_id, entries, *, source="draft", task="Prepare it for review."):
    return {
        "step_id": step_id, "capability_id": "action_invoke", "title": step_id.capitalize(),
        "arguments": {"action_ref": ACTION["action_ref"], "task": task, "execution_intent": "operate"},
        "inputs": {"content": {"binding": input_binding(source), "allow_partial": False}},
        **({} if entries is None else {"person_fields": entries}),
    }


class World:
    """One conversation, its saved plan, and everything a page or the scheduler does to the run."""

    def __init__(self, harness, monkeypatch, *, mode="draft_manual"):
        self.harness, self.monkeypatch = harness, monkeypatch
        self.state = importlib.import_module("functions_action_credential_state")
        self.questions = importlib.import_module("functions_user_input")
        self.person_fields = importlib.import_module("functions_orchestration_person_fields")
        self.forms = importlib.import_module("functions_orchestration_field_requests")
        self.operations = importlib.import_module("functions_orchestration_operations")
        self.contexts = importlib.import_module("agent_execution_context")
        self.store = CredentialContainer("user_id")
        monkeypatch.setattr(self.state, "_container", self.store)
        executor = importlib.import_module("functions_orchestration_executor")
        adapters = importlib.import_module("functions_orchestration_adapters")
        real_action = executor._dependency_adapter("action_invoke")
        _enable_action(harness, monkeypatch, with_chart=False)
        # The real action step, with only the action's own call and its configuration doubled.
        resolver = executor._dependency_adapter
        monkeypatch.setattr(executor, "_dependency_adapter", lambda capability_id: (
            real_action if capability_id == "action_invoke" else resolver(capability_id)
        ))
        monkeypatch.setattr(adapters, "_external_invocation_capture", lambda *args, **kwargs: (
            lambda *inner, **options: None
        ))
        self.catalog = [{**ACTION, "operation_capabilities": [
            capability("send_mail", mode), capability("create_calendar_invite", mode),
        ]}]
        monkeypatch.setattr(harness.execution, "resolve_action_catalog", lambda *a, **k: deepcopy(self.catalog))
        configure_real_credentials(harness, monkeypatch, manifest())
        self.calls, self.tasks, self.made = [], [], []
        # What the step's model calls, given the task it was sent.
        self.model = self.follow_the_plan
        actions = importlib.import_module("functions_orchestration_actions")

        async def invoke(action_ref, task, context, **kwargs):
            journal = self.operations._journal.get()
            gate = journal.person_gate
            self.tasks.append(task)
            for function, parameters in self.model(task):
                refused = gate.check(function, parameters) if gate is not None else None
                self.calls.append((function, parameters, refused))
                if refused is None:
                    self.made.append((function, parameters))
                    if gate is not None:
                        gate.made(function, parameters)
            return {
                "root_id": None, "invocations": [], "calls": len(self.calls), "findings": "Handled.",
                "artifacts": [], "operation_receipts": [],
            }

        monkeypatch.setattr(actions, "invoke_action", invoke)
        # The offline guard refuses the loopback sockets of a Windows event loop; nothing here waits.
        monkeypatch.setattr(asyncio, "run", self.run_without_a_loop)

    @staticmethod
    def run_without_a_loop(coroutine):
        try:
            coroutine.send(None)
        except StopIteration as finished:
            return finished.value
        raise AssertionError("The doubled action never waits.")

    @staticmethod
    def follow_the_plan(task):
        stated = json.loads(task[task.index('{"person_fields"'):])["person_fields"]["items"]
        return [(item["function"], item["values"]) for item in stated if "values" in item]

    def save(self, steps, *, replies, stated=True, answer_inputs=None, people=(PERSON,)):
        # ``stated=False`` is a plan saved before 1.0.268: no entries and no stamp.
        answer_inputs = answer_inputs or [step["step_id"] for step in steps if step["capability_id"] == "action_invoke"]
        raw = {"steps": [compose_step("draft"), *steps, compose_step("answer", inputs={
            name: {"binding": input_binding(name, "prepared"), "allow_partial": True} for name in answer_inputs
        })], "final_response": input_binding("answer")}
        plan = _normalize(self.harness, raw)
        if stated:
            self.person_fields.settle_person_fields(
                plan, self.catalog, words=self.person_fields.PersonWords([f"Email it to {person}." for person in people]),
            )
        _store(self.harness, plan, replies=replies)

    def identity(self, supports=True):
        app = Flask("step-field-form")
        app.secret_key = "local-test-only"
        with app.test_request_context("/api/v2/orchestration/run", headers={"X-SimpleChat-UI": "v2"}):
            session["user"] = {"oid": "owner"}
            identity = self.contexts.capture_execution_identity("owner", "conversation-1")
        assert identity.supports_user_input is True
        return identity if supports else None

    def start(self, *, supports=True):
        progress = []
        execution = self.harness.prepare(execution_identity=self.identity(supports))
        frames = list(execution.execute(emit=progress.append))
        return "".join([*progress, *frames])

    def request(self):
        rows = [item for item in self.store.items.values() if item.get("record_type") == "user_input_request"]
        assert len(rows) == 1
        return rows[0]

    def named(self, field, item=1):
        return next(
            point["name"] for point in self.request()["field_request"]["points"]
            if (point["field"], point["item"]) == (field, item)
        )

    def answer(self, content=None, *, action="accept"):
        item = self.request()
        return self.questions.answer_request("owner", item["id"], {
            "revision": 1, "submission_id": "submission-1", "context": {},
            "response": {"action": action, "content": content or {}},
        })

    def claim(self, request_id=None):
        return self.harness.continuation.claim_run_continuation(
            "run-1", "owner", "conversation-1",
            authorize=lambda: self.harness.bootstrap.read_owned_conversation("owner", "conversation-1"),
            message_container=self.harness.messages,
            **({"input_request_id": request_id} if request_id else {}),
        )

    def resume(self, claimed, *, supports=True):
        record, lease = claimed
        execution = self.harness.execution.prepare_harness_execution(
            record, settings=self.harness.settings, lease=lease,
            checkpoint_factory=self.harness.continuation.ContinuationCheckpoints,
            execution_identity=self.identity(supports),
        )
        return "".join(execution.execute())

    def continue_answered(self):
        item = self.questions.read_request("owner", self.request()["id"])
        self.state.replace("owner", item, {"status": "continuing", "continuation_claim": "claim"}, item["_etag"])
        return self.resume(self.claim(item["id"]))

    def expire(self):
        """Move the form's end into the past, on the question and on the run that keeps it."""
        passed = datetime.now(timezone.utc).timestamp() - 5
        for item in self.store.items.values():
            if item.get("record_type") == "user_input_request":
                item["expires_at"] = passed
        record = self.harness.runs.items[("conversation-1", "run-1")]
        for entry in record["step_field_requests"]:
            entry["expires_at"] = passed
        if record.get("scheduler_not_before") and not record["scheduler_not_before"].startswith("9999"):
            record["scheduler_not_before"] = datetime.fromtimestamp(passed, tz=timezone.utc).isoformat()

    def reply(self):
        return self.harness.assistant_messages()[-1]["content"]


@pytest.fixture
def world(harness, monkeypatch):
    return World(harness, monkeypatch)


def one_email(world):
    world.save([operate("mail", ask("send_mail", "to_recipients"))], replies=["The prepared update.", "The reply."])


def test_the_form_is_raised_before_the_step_and_its_answer_is_what_is_used(world):
    one_email(world)
    frames = world.start()
    record = world.harness.read()
    assert record["status"] == "waiting" and "user_input_required" in frames
    assert world.tasks == [] and world.made == []
    request = world.request()
    shown = world.questions.safe_request(request)
    assert shown["form"] == "step_fields" and shown["choices"] == ["answer", "continue_without", "stop"]
    assert [draft["step_id"] for draft in shown["about"]] == ["draft"]
    assert request["question"]["requested_schema"]["required"] == ["field_1"]
    (entry,) = record["step_field_requests"]
    assert (entry["request_id"], entry["outcome"], entry["step_id"]) == (request["id"], "pending", "mail")
    world.answer({"field_1": [PERSON]})
    world.continue_answered()
    done = world.harness.read()
    assert done["status"] == "completed"
    assert [(name, values["to_recipients"]) for name, values in world.made] == [("send_mail", [PERSON])]
    assert done["step_field_requests"][0]["outcome"] == "answered"
    assert "Not sent or created" not in world.reply()


def test_a_replayed_plan_with_two_emails_and_no_subjects_sends_each_once(world):
    """As a workflow saved by 1.0.268 replays it: matched by the stated values, with nothing filled in."""
    replay = importlib.import_module("functions_workflow_plan_replay")
    second = "second@example.test"
    entries = [
        {"function": "send_mail", "field": "to_recipients", "item": number, "origin": "request", "value": [person]}
        for number, person in ((1, PERSON), (2, second))
    ]
    world.catalog[0]["operation_capabilities"][0]["delivery_mode"] = "auto_send"
    world.save([operate("mail", entries)], replies=["The prepared update.", "The reply."], people=(PERSON, second))
    contract = replay.normalize_plan_contract(world.harness.read()["plan"])
    saved = next(step for step in contract["steps"] if step["step_id"] == "mail")
    assert [entry["value"] for entry in saved["person_fields"]] == [[PERSON], [second]]
    assert all("subject" not in entry for entry in saved["person_fields"])
    world.model = lambda task: [
        ("send_mail", {"to_recipients": who, "subject": "Update", "body_content": body})
        for who, body in ((second, "One."), (PERSON, "One."), (PERSON, "Two."))
    ]
    world.start()
    assert [values["to_recipients"] for _name, values in world.made] == [second, PERSON]
    assert "extra one" in world.reply()


def test_one_form_asks_for_every_step_and_each_step_gets_its_own_answer(world):
    world.save([
        operate("mail", ask("send_mail", "to_recipients")),
        operate("meeting", ask("create_calendar_invite", "start_datetime", "end_datetime")),
    ], replies=["The prepared update.", "The reply."])
    world.start()
    request = world.request()
    assert [point["field"] for point in request["field_request"]["points"]] == [
        "to_recipients", "start_datetime", "end_datetime",
    ]
    rows = {row["step_id"]: row for row in world.harness.read()["execution_steps"]}
    assert (rows["mail"]["status"], rows["meeting"]["status"]) == ("waiting", "waiting")
    world.answer({
        world.named("to_recipients"): [PERSON], world.named("start_datetime"): "2026-12-18T10:00",
        world.named("end_datetime"): "2026-12-18T10:30",
    })
    world.continue_answered()
    assert world.harness.read()["status"] == "completed"
    assert [name for name, _values in world.made] == ["send_mail", "create_calendar_invite"]
    assert world.made[1][1]["start_datetime"] == "2026-12-18T10:00"
    assert len(world.harness.read()["step_field_requests"]) == 1


def test_continuing_without_answering_completes_the_run_with_the_content_and_the_reason(world):
    one_email(world)
    world.start()
    world.answer(action="decline")
    world.continue_answered()
    done = world.harness.read()
    assert done["status"] == "completed" and world.tasks == [] and world.made == []
    assert done["step_field_requests"][0]["outcome"] == "continued_without"
    assert "The email was not made: you chose to continue without giving the recipient." in world.reply()
    # The step that writes the reply is given the prepared content the email was to carry.
    assert "The prepared update." in json.dumps(world.harness.model_calls[-1]["messages"])


def given(field, *addresses):
    return {"function": "send_mail", "field": field, "origin": "request", "item": 1, "value": list(addresses)}


@pytest.mark.parametrize("mode", ["auto_send", "draft_delayed"])
def test_the_reply_names_whoever_an_email_went_without(harness, monkeypatch, mode):  # noqa: F811
    """The email goes out to the person the request gave, and never to the one it did not."""
    world = World(harness, monkeypatch, mode=mode)
    world.save(
        [operate("mail", [given("to_recipients", PERSON), given("cc_recipients", "bob@example.test")])],
        replies=["The prepared update.", "The reply."],
    )
    world.start()
    assert world.harness.read()["status"] == "completed"
    assert [(name, values) for name, values in world.made] == [("send_mail", {"to_recipients": [PERSON]})]
    assert world.reply().count("bob@example.test is not copied on the email") == 1
    # The step that writes the reply is told too, so it does not say the person received it.
    assert "bob@example.test is not copied" in json.dumps(world.harness.model_calls[-1]["messages"])


def test_an_email_planned_for_a_card_is_not_sent_once_the_action_shows_none(world):
    """The address was never compared with the person's words, because they were to see it."""
    world.save([operate("mail", [given("to_recipients", "bob@example.test")])], replies=["The update.", "The reply."])
    for entry in world.catalog[0]["operation_capabilities"]:
        entry["delivery_mode"] = "auto_send"
    world.start()
    assert world.harness.read()["status"] == "completed" and world.made == []
    assert "The email was not made: it would go out without your review" in world.reply()


def test_a_value_the_field_cannot_hold_is_refused_and_the_form_stays_open(world):
    one_email(world)
    world.start()
    with pytest.raises(world.questions.UserInputError) as refused:
        world.answer({"field_1": ["not an address"]})
    assert refused.value.public_message == "Enter each person as one email address."
    assert world.request()["status"] == "pending"


def test_a_run_with_nobody_to_ask_takes_the_same_outcome_at_once(world):
    one_email(world)
    world.start(supports=False)
    done = world.harness.read()
    assert done["status"] == "completed" and done["field_requests_allowed"] is False
    assert not [item for item in world.store.items.values() if item.get("record_type") == "user_input_request"]
    assert world.made == []
    assert "there was nobody to ask in this run" in world.reply()


def test_a_run_a_workflow_started_is_never_asked(world, monkeypatch):
    one_email(world)
    record = world.harness.runs.items[("conversation-1", "run-1")]
    record["workflow_execution"] = {"workflow_id": "workflow-1"}
    execution_module = world.harness.execution
    bound = []
    original = execution_module.HarnessExecution._bind_field_requests

    def bind(execution):
        execution.record["workflow_execution"] = {"workflow_id": "workflow-1"}
        original(execution)
        bound.append(execution.context.field_requests.can_ask)

    monkeypatch.setattr(execution_module.HarnessExecution, "_bind_field_requests", bind)
    world.start()
    assert bound == [False] and world.made == []


def test_the_scheduler_completes_an_expired_form_once_its_time_has_passed(world):
    one_email(world)
    world.start()
    waiting = world.harness.read()
    assert waiting["continuation_requires_session"] is False
    assert not waiting.get("execution_lease")
    assert datetime.fromisoformat(waiting["scheduler_not_before"]) > datetime.now(timezone.utc) + timedelta(hours=23)
    assert world.claim() is None
    early, _queries, _logs = tick(world.harness)
    assert early["counts"]["run_selectors"] == 0
    world.expire()
    result, _queries, _logs = tick(world.harness)
    done = world.harness.read()
    assert result["errors"] == [] and done["status"] == "completed"
    assert done["step_field_requests"][0]["outcome"] == "expired"
    assert done["scheduler_not_before"] is None and world.made == []
    assert "the form asking for the recipient was not answered in time" in world.reply()


def test_an_expired_form_whose_question_is_already_deleted_still_completes(world):
    one_email(world)
    world.start()
    world.expire()
    world.store.items.clear()
    tick(world.harness)
    assert world.harness.read()["status"] == "completed"
    assert "was not answered in time" in world.reply()


def test_a_run_with_other_work_for_the_session_waits_for_its_page(world):
    world.save([
        operate("mail", ask("send_mail", "to_recipients")),
        operate("told", [{"function": "send_mail", "field": "to_recipients", "origin": "request", "value": [PERSON]}],
                source="draft"),
    ], replies=["The prepared update.", "The reply."])
    # The second step also reads what the first one did, so it is still to run.
    record = world.harness.runs.items[("conversation-1", "run-1")]
    told = next(step for step in record["plan"]["steps"] if step["step_id"] == "told")
    assert told["person_fields"][0]["origin"] == "request"
    world.start()
    waiting = world.harness.read()
    # What did not need an answer is done first; nothing is left that needs the session.
    assert [name for name, _values in world.made] == ["send_mail"]
    assert waiting["continuation_requires_session"] is False
    fields = deepcopy(waiting)
    next(row for row in fields["execution_steps"] if row["step_id"] == "told")["status"] = "pending"
    assert world.forms.session_needed_after_forms(fields) is True
    assert world.forms.scheduler_not_before(fields, True) == world.forms.NO_SCHEDULED_TIME


def test_only_one_caller_completes_an_expired_form(world):
    one_email(world)
    world.start()
    world.expire()
    errors = importlib.import_module("functions_orchestration_recovery")

    def attempt(_number):
        try:
            return world.claim()
        except errors.RecoveryError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as callers:
        outcomes = list(callers.map(attempt, range(2)))
    won = [outcome for outcome in outcomes if isinstance(outcome, tuple)]
    assert len(won) == 1
    world.resume(won[0], supports=False)
    assert world.harness.read()["status"] == "completed"
    assert len(world.harness.assistant_messages()) == 1
    assert world.claim() is None


def test_an_answer_saved_before_the_end_is_used_whoever_continues_the_run(world):
    one_email(world)
    world.start()
    world.answer({"field_1": [PERSON]})
    world.expire()
    world.resume(world.claim())
    assert world.harness.read()["step_field_requests"][0]["outcome"] == "answered"
    assert [values["to_recipients"] for _name, values in world.made] == [[PERSON]]


def test_stopping_withdraws_the_form_and_the_scheduler_finishes_the_stop(world):
    one_email(world)
    world.start()
    recovery = importlib.import_module("functions_orchestration_recovery")
    recovery.request_cancellation(
        "run-1", "owner", "conversation-1",
        lambda: world.harness.bootstrap.read_owned_conversation("owner", "conversation-1"),
    )
    # The form has hours left, and the stop is still acted on at the next look.
    tick(world.harness)
    stopped = world.harness.read()
    assert stopped["status"] == "cancelled" and world.made == []
    assert world.request()["status"] == "cancelled"


def test_a_waiting_run_does_not_hold_the_conversation(world):
    one_email(world)
    world.start()
    waiting = world.harness.read()
    route = importlib.import_module("route_backend_orchestration")
    assert not waiting.get("execution_lease")
    settings = {**world.harness.settings, "enable_chat_orchestration_reactive_loop": True,
                "enable_chat_orchestration_one_turn": True}
    assert route._turn_in_progress("conversation-1", "owner", settings, "turn-2") is None


def test_a_plan_saved_before_this_version_is_not_held(world):
    world.save([operate("mail", None)], replies=["The prepared update.", "The reply."], stated=False)
    world.model = lambda task: [("send_mail", {"to_recipients": [PERSON]})]
    world.start()
    done = world.harness.read()
    assert done["status"] == "completed" and "step_field_requests" not in done
    assert "person_fields" not in world.tasks[0]
    assert [name for name, _values in world.made] == ["send_mail"]


def test_a_new_plan_that_states_nothing_is_held_not_exempt(world):
    world.save([operate("mail", [])], replies=["The prepared update.", "The reply."])
    world.model = lambda task: [("send_mail", {"to_recipients": [PERSON]})]
    world.start()
    done = world.harness.read()
    assert done["status"] == "completed" and world.made == []
    assert world.calls[0][2]["reason"] == "needed_fields_not_stated"
    assert "the plan for this reply did not say what to use for the recipient" in world.reply()


def test_a_point_the_person_left_out_is_not_asked_again_by_a_later_plan_of_the_turn(world):
    one_email(world)
    world.start()
    world.answer(action="decline")
    world.continue_answered()
    record = world.harness.read()
    told = world.forms.person_field_answers(record)
    assert told == {"answers": [], "not_given": [{
        "function": "send_mail", "field": "to_recipients", "item": 1, "reason": "needed_fields_not_given",
    }]}
    later = {"run_id": "run-2", "steps": [operate("mail_again", ask("send_mail", "to_recipients"), task="Another.")]}
    requests = world.forms.FieldRequests(
        read=lambda: record, update=record.update, user_id="owner", conversation_id="conversation-1",
        run_id="run-2", can_ask=True, drafts=lambda steps: [],
    )
    (outcome,) = requests.resolve(later["steps"][0]).values()
    assert outcome == {"reason": "needed_fields_not_given"}



def test_a_prepared_draft_can_be_opened_only_while_its_form_waits(world):
    """What the page's draft route reads: the reply still there, and a draft an open form lists."""
    one_email(world)
    world.start()
    route = importlib.import_module("route_backend_orchestration")
    waiting = world.harness.read()
    assert world.forms.form_draft(waiting, "draft")["state"] == "shown"
    assert world.forms.form_draft(waiting, "mail") is None
    assert not route._run_response_removed({**waiting, "chat_content_checked_output": True})
    world.answer(action="decline")
    world.continue_answered()
    assert world.forms.form_draft(world.harness.read(), "draft") is None


def test_a_retry_of_a_stopped_run_is_free_for_the_scheduler_and_never_asks_again(world):
    """The stopped attempt's wait ends with it; what its form came to stays with the turn."""
    one_email(world)
    execution = world.harness.prepare(execution_identity=world.identity())
    list(execution.execute())
    probe = copy(execution.context)
    probe.result_service = world.harness.services().results
    recovery = world.harness.recovery

    def authorize():
        return world.harness.bootstrap.read_owned_conversation("owner", "conversation-1")

    recovery.request_cancellation("run-1", "owner", "conversation-1", authorize)
    tick(world.harness)
    stopped = world.harness.read()
    assert stopped["status"] == "cancelled"
    child = recovery.prepare_retry(
        "run-1", "owner", {
            "conversation_id": "conversation-1", "submission_id": "retry-once",
            "expected_version": stopped["recovery_version"],
        },
        authorize=authorize, message_container=world.harness.messages,
        validate=lambda current: recovery.validate_resume(
            current, probe, world.harness.settings, authorize, source_run_id=current["id"],
        ),
    )
    assert child.get("scheduler_not_before") is None
    assert [entry["run_id"] for entry in child["step_field_requests"]] == ["run-1"]


def test_a_workflow_replays_a_plan_with_the_version_it_was_saved_with(world):
    """A plan saved before 1.0.268 stays unstamped in its replay, so it is not held there either."""
    replay = importlib.import_module("functions_workflow_plan_replay")
    one_email(world)
    plan = world.harness.read()["plan"]
    kept = replay.normalize_plan_contract(plan)
    assert kept["person_fields_version"] == plan["person_fields_version"]
    assert [step.get("person_fields") for step in kept["steps"]] == [step.get("person_fields") for step in plan["steps"]]
    older = deepcopy(plan)
    older.pop("person_fields_version")
    for step in older["steps"]:
        step.pop("person_fields", None)
    assert world.person_fields.states_person_fields(kept)
    assert not world.person_fields.states_person_fields(replay.normalize_plan_contract(older))


def test_the_plan_editor_does_not_pass_a_forms_answer_on_as_an_address_for_every_email(world, monkeypatch):
    """The plan being changed states Bob's answer for Carol too, as 1.0.268 could save it."""
    editing = importlib.import_module("functions_orchestration_plan_editing")
    entry = {"function": "send_mail", "field": "to_recipients", "origin": "request"}
    world.save([operate("mail", [
        {**entry, "item": 1, "subject": "For Bob", "value": [PERSON]},
        {**entry, "item": 2, "subject": "For Carol", "value": [PERSON]},
        {**entry, "item": 3, "subject": "For Ann", "value": ["ann@example.test"]},
    ])], replies=[], people=(PERSON, "ann@example.test"))
    point = {
        "key": "earlier:send_mail:1:to_recipients", "step_id": "mail", "function": "send_mail", "item": 1,
        "field": "to_recipients", "type": "people", "subject": "For Bob",
    }
    record = {**world.harness.read(), "step_field_requests": [{
        "request_id": "input_1", "run_id": "run-0", "step_id": "mail", "outcome": "answered", "raised": True,
        "points": [point], "values": {point["key"]: [PERSON]}, "expires_at": 0,
    }]}
    shown = []

    class Planned(Exception):
        """The planner is reached; what it is given is all this test reads."""

    def plan_request(request, context, *args, **kwargs):
        shown.append(context)
        raise Planned

    monkeypatch.setattr(editing, "plan_request", plan_request)
    services = world.harness.services()
    with pytest.raises(Planned):
        editing.build_plan_edit_outcome(
            record, {"action": "ask", "instruction": "Make each one shorter."}, "owner", world.harness.settings,
            identity={"user_roles": [], "user_enable_agents": False},
            conversation_context=record["conversation_context"], conversation=world.harness.conversation,
            export_catalog=services.export_catalog(),
            composition_profiles=world.harness.service_bindings.composition_profiles(),
            **services.capability_request_bindings(),
        )
    (context,) = shown
    assert context["person_words"]["addresses"] == ["ann@example.test"]
    assert context["person_field_answers"]["answers"][0]["subject"] == "For Bob"


# --- 1.0.269: a form raised where a running step stands at a call ---------------------------------

@pytest.fixture
def at_call(world, monkeypatch):
    """The action's model makes one email its plan did not foresee, through the step's own checks."""
    actions = importlib.import_module("functions_orchestration_actions")
    running = importlib.import_module("functions_operation_journal_context")
    credentials = importlib.import_module("functions_action_credentials")
    world.resumed = []

    async def invoke(action_ref, task, context, **kwargs):
        calls = running.current_step_calls()
        world.resumed.append(bool(credentials._continuation.get().get("resume")))
        world.tasks.append(task)
        parameters = {"to_recipients": "invented@example.test", "subject": "Update"}
        for (_function, _item, field), outcome in calls.outcomes.items():
            # The step's kernel puts the answer into the paused call (test_orchestration_field_request_at_call).
            parameters.update({field: outcome["value"]} if "value" in outcome else {})
        calls._facts[None] = {"label": "Update"}
        parameters, refusal, _left_out = calls.check_person_fields(None, "send_mail", parameters)
        if refusal is None:
            world.made.append(("send_mail", parameters))
            calls.gate.made("send_mail", parameters)
        return {
            "root_id": None, "invocations": [], "calls": 1, "findings": "Handled.", "artifacts": [],
            "operation_receipts": [],
        }

    monkeypatch.setattr(actions, "invoke_action", invoke)
    world.save([operate("mail", [])], replies=["The prepared update.", "The reply."])
    return world


def test_a_form_raised_at_a_call_waits_and_its_answer_continues_that_step(at_call):
    world = at_call
    frames = world.start()
    record = world.harness.read()
    assert record["status"] == "waiting" and "user_input_required" in frames
    assert len(world.tasks) == 1 and world.made == []
    (entry,) = record["step_field_requests"]
    assert (entry["at_call"], entry["step_id"], entry["outcome"]) == (True, "mail", "pending")
    shown = world.questions.safe_request(world.request())
    assert shown["form"] == "step_fields" and [draft["step_id"] for draft in shown["about"]] == ["draft"]
    world.answer({"field_1": [PERSON]})
    world.continue_answered()
    done = world.harness.read()
    assert done["status"] == "completed"
    # The step goes on from its paused call; a form raised before a step starts that step instead.
    assert world.resumed == [False, True]
    assert [(name, values["to_recipients"]) for name, values in world.made] == [("send_mail", [PERSON])]
    assert "Not sent or created" not in world.reply()


def test_a_form_at_a_call_can_be_continued_without_and_the_reply_says_why(at_call):
    world = at_call
    world.start()
    world.answer(action="decline")
    world.continue_answered()
    assert world.harness.read()["status"] == "completed" and world.made == []
    assert 'The email "Update" was not made: you chose to continue without giving the recipient.' in world.reply()
    assert "The prepared update." in json.dumps(world.harness.model_calls[-1]["messages"])


def test_a_step_that_stands_at_a_call_is_continued_only_with_the_persons_session(at_call):
    world = at_call
    world.start()
    waiting = world.harness.read()
    assert waiting["continuation_requires_session"] is True
    assert waiting["scheduler_not_before"] == world.forms.NO_SCHEDULED_TIME


def test_an_expired_form_at_a_call_is_settled_when_the_person_returns(at_call):
    world = at_call
    world.start()
    world.expire()
    world.resume(world.claim())
    done = world.harness.read()
    assert done["status"] == "completed" and world.made == []
    assert "the form asking for the recipient was not answered in time" in world.reply()


def test_a_form_at_a_call_leaves_the_plans_own_form_to_be_raised(world):
    """The turn's bound counts both. The rule that a plan asks once counts only what plans ask."""
    point = {"key": "a:send_mail:1:to_recipients", "function": "send_mail", "field": "to_recipients", "item": 1}
    record = {"step_field_requests": [{
        "request_id": "input_1", "run_id": "run-1", "step_id": "mail", "outcome": "answered", "raised": True,
        "at_call": True, "points": [point], "values": {point["key"]: [PERSON]}, "expires_at": 0,
    }]}
    requests = world.forms.FieldRequests(
        read=lambda: record, update=record.update, user_id="owner", conversation_id="conversation-1", run_id="run-2",
        can_ask=True, drafts=lambda steps: [],
    )
    assert requests._raised_before(None) == 1 and requests._raised_before(None, for_plan=True) == 0
    # A later plan of the turn may still state another field as one to ask for.
    told = world.forms.person_field_answers(record)
    plan = {"steps": [operate("meeting", ask("create_calendar_invite", "start_datetime", "end_datetime"))]}
    findings = world.person_fields.person_field_findings(plan, world.catalog, asked=told["answers"])
    assert not any(finding["rule"] == world.person_fields.RULE_ALREADY_ASKED for finding in findings)


def test_the_words_an_agents_addresses_are_held_to_leave_out_what_others_wrote(world, monkeypatch):
    """The run's own history, for the messages this person typed."""
    one_email(world)
    execution = world.harness.prepare(execution_identity=world.identity())
    monkeypatch.setattr(execution.context, "conversation_context", {"messages": [
        {"id": "typed", "role": "user", "content": "Write to ada@example.test."},
        {"id": "workflow", "role": "user", "content": "Write to bob@example.test."},
        {"id": "other", "role": "user", "content": "Write to cy@example.test."},
        {"id": "gone", "role": "user", "content": "Write to dee@example.test."},
    ]})
    for message_id, metadata in (
        ("typed", {}), ("workflow", {"workflow_id": "workflow-1"}), ("other", {"user_info": {"user_id": "another"}}),
    ):
        world.harness.messages.create_item({
            "id": message_id, "conversation_id": "conversation-1", "role": "user", "content": "x", "metadata": metadata,
        })
    read = execution._typed_messages(["typed", "workflow", "other", "gone"])
    assert read == ["Write to ada@example.test."]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
