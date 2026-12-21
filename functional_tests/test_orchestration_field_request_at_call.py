#!/usr/bin/env python3
# test_orchestration_field_request_at_call.py
"""
Functional test for a form a running step raises at a call.
Version: 1.0.325
Implemented in: 1.0.269

This test ensures that a step which finds at a call that it lacks something only the person can
give stops at that call, before the operation journal claims it; that the answer is put into that
same call and the step goes on from there; that several directory matches for one person are
offered and never chosen between; that an action that sends without review still sends only to
an address the person gave, a picked match included; that no form is raised after a call that can
write, or where what the step did cannot be read back; that answered values stay out of the
operation's fingerprint and the thread's key; that an answer is put into the one call it was asked
for and into no other email, invite or action; and that a local agent's step is held by the same
gate and items as an action step (from 1.0.325).

The action runner, the agent runtime, Semantic Kernel, the saved thread, the question store's
logic, the form's rules and the Microsoft 365 plugin are real. Storage, tokens, Microsoft Graph
and the model are doubled.
"""

import asyncio
import importlib
import json
import sys
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest
import requests
from flask import session
from semantic_kernel import Kernel
from semantic_kernel.contents import AuthorRole, ChatMessageContent, FunctionCallContent
from semantic_kernel.filters import FilterTypes
from semantic_kernel.functions import kernel_function

from test_action_personal_credentials import CredentialContainer
from test_orchestration_m365_actions import (  # noqa: F401 - the fixtures are used by name
    ACTION_REF, CONVERSATION, REQUEST_KEY, STEP, TENANT, USER, env, world,
)
from test_orchestration_operation_runtime import operations  # noqa: F401


PERSON = "reader@example.test"
SAM_ONE = {"displayName": "Sam Reed", "mail": "sam.reed@example.test", "jobTitle": "Analyst"}
SAM_TWO = {"displayName": "Sam Reedy", "mail": "sam.reedy@example.test", "jobTitle": "Engineer"}


def call(call_id, function, **arguments):
    plugin = {"ask_person": "PersonRequest", "create_calendar_invite": "m365_calendar"}.get(function, "m365_email")
    return ChatMessageContent(role=AuthorRole.ASSISTANT, items=[
        FunctionCallContent(id=call_id, name=f"{plugin}-{function}", arguments=json.dumps(arguments)),
    ])


def mail(call_id="send-1", **arguments):
    return call(call_id, "send_mail", **{"subject": "Update", "body_content": "The prepared content.", **arguments})


def found(field="to_recipients", value="Sam Reed"):
    return {"field": field, "source": "directory", "value": value}


class Run:
    """One operation step of a saved run, executed and continued the way the adapter does."""

    def __init__(self, env, world, operations, monkeypatch):
        self.env, self.world, self.monkeypatch = env, world, monkeypatch
        self.runtime = operations[0]
        self.calls = importlib.import_module("functions_orchestration_call_requests")
        self.fields = importlib.import_module("functions_orchestration_person_fields")
        self.forms = importlib.import_module("functions_orchestration_field_requests")
        self.questions = importlib.import_module("functions_user_input")
        self.threads = importlib.import_module("functions_action_credential_continuation")
        self.credentials = importlib.import_module("functions_action_credentials")
        self.state = importlib.import_module("functions_action_credential_state")
        self.context_vars = importlib.import_module("functions_operation_journal_context")
        self.required = importlib.import_module("agent_interaction_contracts").UserInputRequired
        self.store = CredentialContainer("user_id")
        monkeypatch.setattr(self.state, "_container", self.store)
        monkeypatch.setattr(self.threads, "authorize_conversation", lambda *args: None)
        monkeypatch.setattr(self.threads, "_services", SimpleNamespace(
            collect_sources=lambda: [], authorize_source=lambda *args, **kwargs: None,
            resolve_agent=lambda reference, user_id: dict(reference),
        ))
        monkeypatch.setattr(self.questions, "request_conversation", lambda item: {})
        monkeypatch.setattr(self.questions, "_services", SimpleNamespace(
            normalize_question=lambda spec, key: env.schema.normalize_elicitation(spec, key, revision=1),
            check_display_text=lambda *args, **kwargs: SimpleNamespace(state="shown", stamp=None),
        ))
        self.step = {
            "step_id": STEP, "capability_id": "action_invoke",
            "arguments": {"action_ref": ACTION_REF, "execution_intent": "operate"},
        }
        self.record = {
            "id": "run-2", "user_message": "Email the update to the team.", "step_field_requests": [],
            "plan": {"steps": [self.step]},
        }
        self.can_ask, self.waits, self.items, self.mode = True, None, [], "draft_manual"
        self.intent, self.now = "operate", time.time
        self.sent = []
        self.directory = {}
        world.action["additionalFields"]["m365_capabilities"].update(search_users=True, mark_message_as_read=True)
        graph = requests.request

        def request(method, url, **kwargs):
            if method.upper() == "POST":
                self.sent.append(kwargs.get("json"))
                world.graph_response = (201, {"id": "draft-1", "changeKey": "v1", "isDraft": True})
            elif "/users" in url:
                world.graph_response = (200, deepcopy(self.directory))
            else:
                world.graph_response = (200, {"value": []})
            return graph(method, url, **kwargs)

        monkeypatch.setattr(requests, "request", request)
        plugin = importlib.import_module("semantic_kernel_plugins.msgraph_plugin")
        monkeypatch.setattr(plugin, "schedule_msgraph_pending_action_auto_commit", lambda action, token: None)

    def plugin(self, manifest):
        """The action's real plugin with its name, as the loader adds it."""
        if manifest["type"] == "m365_calendar":
            module = importlib.import_module("semantic_kernel_plugins.m365_calendar_plugin")
            return "m365_calendar", module.M365CalendarPlugin(deepcopy(manifest))
        return "m365_email", self.env.email.M365EmailPlugin(deepcopy(manifest))

    def use_calendar(self):
        run, world = self, self.world
        world.action.update(type="m365_calendar", name="m365_calendar")
        world.action["additionalFields"] = {
            "m365_capabilities": {"create_calendar_invite": True}, "msgraph_calendar_send_mode": "auto_send",
        }
        self.mode = "auto_send"

        class Loader:
            def __init__(self, kernel):
                self.kernel, self.plugin_instances = kernel, []

            def load_plugin_from_manifest(self, manifest, user_id):
                name, instance = run.plugin(manifest)
                self.plugin_instances.append(instance)
                self.kernel.add_plugin(instance.get_kernel_plugin(name))
                return True

        world.loader = Loader

    def send_without_review(self, mode="auto_send"):
        self.mode = mode
        self.world.action["additionalFields"]["msgraph_mail_send_mode"] = mode

    def plan(self, *, stated=None, look_up=()):
        self.items = [{
            "function": "send_mail", "item": 1, "fields": stated or {}, "found": list(look_up),
            "reason": None, "missing": [],
        }]

    def build(self):
        with self.world.app.test_request_context("/api/v2/orchestration/run", base_url="https://simplechat.example"):
            session["user"] = {"oid": USER, "tid": TENANT, "roles": ["User"], "preferred_username": "user@example.test"}
            identity = self.env.contexts.capture_execution_identity(USER, CONVERSATION)
        context = SimpleNamespace(
            action_catalog=[{key: self.world.action[key] for key in (
                "action_ref", "id", "name", "display_name", "description", "type", "scope_type", "scope_id",
            )}],
            active_group_ids=[], token_usage={}, notes=[], user_id=USER, conversation_id=CONVERSATION, run_id="run-2",
            agent_execution_identity=identity, delegation_budget=self.env.contexts.DelegationBudget(),
            plan_steps=[self.step], step_statuses={}, time_zone="UTC",
            pending_results={STEP: self.waits} if self.waits else {},
        )
        context.field_requests = self.forms.FieldRequests(
            read=lambda: deepcopy(self.record), update=self.record.update, user_id=USER,
            conversation_id=CONVERSATION, run_id="run-2", can_ask=self.can_ask, drafts=lambda ids: [], clock=self.now,
        )
        context.field_requests.settle(context)
        return context

    def descriptor(self):
        return {
            "mode": "orchestration", "run_id": "run-2", "step_id": STEP, "turn_id": "turn-1",
            "checkpoint_id": "checkpoint-1", "user_input_enabled": True, **({"resume": True} if self.waits else {}),
        }

    def scope(self, context, gate):
        self.gate = gate
        self.step_calls = self.calls.StepCalls(
            self.step, context, context.field_requests, descriptor=self.descriptor(), gate=gate,
        )
        self.journal = self.world.journal() if self.intent == "operate" else None
        if self.journal is not None and isinstance(gate, self.fields.PersonFieldGate):
            self.journal.person_gate = gate
        return self.step_calls

    def go(self, *replies):
        self.world.replies = list(replies)
        context = self.build()
        calls = self.scope(context, self.fields.PersonFieldGate(
            self.items, modes={"send_mail": self.mode, "create_calendar_invite": self.mode},
            self_address="user@example.test",
        ))
        with (
            self.credentials.credential_continuation(self.descriptor()),
            self.runtime.operation_journal_scope(self.journal), self.context_vars.step_calls_scope(calls),
        ):
            return asyncio.run(self.env.actions.invoke_action(
                ACTION_REF, "Send the update.", context, settings=deepcopy(self.world.settings), user_id=USER,
                cancel_requested=lambda: False, m365_request_key=REQUEST_KEY, execution_intent=self.intent,
                m365_origin={"run_id": "run-2", "attempt_index": 1, "step_id": STEP},
            ))

    def waits_on(self, *replies, run=None):
        with pytest.raises(self.required) as raised:
            (run or self.go)(*replies)
        self.waits = {"kind": "user_input", "request_id": raised.value.input_request["id"]}
        return raised.value.input_request

    def row(self):
        return self.store.read_item(self.waits["request_id"], partition_key=USER)

    def points(self):
        return {point["field"]: point for point in self.row()["field_request"]["points"]}

    def answer(self, action="accept", **values):
        names = {field: point["name"] for field, point in self.points().items()}
        self.state.replace(USER, self.row(), {"status": "continuing", "response": {
            "action": action, "content": {names[field]: value for field, value in values.items()},
        }}, self.row()["_etag"])

    def recipients(self):
        return [[
            person["emailAddress"]["address"]
            for person in (payload.get("message") or payload).get("toRecipients") or ()
        ] for payload in self.sent]

    def thread(self):
        return self.store.read_item("checkpoint-1", partition_key=USER)["value"]


@pytest.fixture
def run(env, world, operations, monkeypatch):  # noqa: F811 - fixtures imported above
    return Run(env, world, operations, monkeypatch)


# --- Raised at the call, continued from the call -------------------------------------------------

def test_an_email_the_plan_did_not_foresee_is_asked_for_at_its_call_and_then_made(run):
    shown = run.waits_on(mail(to_recipients="invented@example.test"))
    assert shown["form"] == "step_fields"
    assert list(run.points()) == ["to_recipients"]
    claimed = [item["calls"] for item in run.world.journal_store.items.values() if item.get("calls")]
    assert run.sent == [] and claimed == [], "the journal had not claimed the call"
    run.answer(to_recipients=[PERSON])
    requests_before = len(run.world.requests)
    result = run.go()
    # The paused call itself was made with the answer: the model was not asked to write it again.
    assert run.recipients() == [[PERSON]]
    assert len(run.world.requests) == requests_before + 1
    assert result["operation_receipts"] and run.step_calls.not_made() == []


def test_what_the_model_wrote_stays_in_the_thread_and_the_answer_is_not_called_its_words(run):
    run.waits_on(mail(to_recipients="invented@example.test"))
    run.answer(to_recipients=[PERSON])
    run.go()
    (entry,) = run.thread().values()
    written = [
        item["arguments"] for message in json.loads(entry["history"])["messages"] for item in message["items"]
        if item["content_type"] == "function_call"
    ]
    assert len(written) == 1 and PERSON not in str(written)


def test_the_answer_never_enters_the_fingerprint_or_the_task(run):
    run.waits_on(mail(to_recipients="invented@example.test"))
    before = run.gate.fingerprint_value()
    run.answer(to_recipients=[PERSON])
    run.go()
    assert run.step_calls.outcomes[("send_mail", 1, "to_recipients")] == {"value": [PERSON]}
    assert run.gate.fingerprint_value() == before
    assert PERSON not in json.dumps(run.gate.fingerprint_value())


@pytest.mark.parametrize("mode", ["auto_send", "draft_delayed", "draft_manual"])
def test_another_email_than_the_answer_allows_is_refused(run, mode):
    run.send_without_review(mode)
    run.waits_on(mail(to_recipients="invented@example.test"))
    run.answer(to_recipients=[PERSON])
    run.go(mail("send-2", to_recipients="other@example.test", subject="Second"))
    assert run.recipients() == [[PERSON]]


def test_continuing_without_an_answer_makes_nothing_and_says_why(run):
    run.waits_on(mail(to_recipients="invented@example.test"))
    run.answer("decline")
    result = run.go()
    assert run.sent == [] and result["operation_receipts"] == []
    (entry,) = run.step_calls.not_made()
    assert (entry["function"], entry["fields"]) == ("send_mail", ["to_recipients"])
    assert "you chose to continue without giving the recipient" in run.fields.not_made_text(entry)


def test_a_form_nobody_answered_in_time_starts_the_step_again_and_asks_nothing(run):
    """The thread is gone with the form, so a change may have been made: the step raises no other form."""
    run.waits_on(mail(to_recipients="invented@example.test"))
    later = time.time() + 2 * 24 * 60 * 60
    run.now = lambda: later
    for item in run.store.items.values():
        item["expires_at"] = 1
    result = run.go(mail("send-9", to_recipients="invented@example.test"), call(
        "ask-9", "ask_person", fields=[{"function": "mark_message_as_read", "field": "message_id", "for": "Old note"}],
    ))
    assert run.sent == [] and result["operation_receipts"] == []
    assert run.step_calls.state_unknown is True
    reasons = {entry["function"]: entry["reason"] for entry in run.step_calls.not_made()}
    assert reasons["mark_message_as_read"] == run.fields.AFTER_WRITE
    assert reasons["send_mail"] == run.fields.EXPIRED


def test_nobody_to_ask_gives_the_same_outcome_at_once(run):
    run.can_ask = False
    run.go(mail(to_recipients="invented@example.test"))
    assert run.sent == [] and run.store.items == {}
    assert [entry["reason"] for entry in run.step_calls.not_made()] == [run.fields.NO_ONE_TO_ASK]
    assert "PersonRequest" not in str(run.world.requests)


def test_a_turn_raises_no_more_forms_than_its_limit(run):
    entry = {
        "request_id": "input_old", "run_id": "run-1", "step_id": "earlier", "outcome": "answered", "raised": True,
        "expires_at": time.time() + 60, "values": {}, "points": [],
    }
    run.record["step_field_requests"] = [entry, {**entry, "request_id": "input_older"}]
    run.go(mail(to_recipients="invented@example.test"))
    assert run.sent == []
    assert [entry["reason"] for entry in run.step_calls.not_made()] == [run.fields.LIMIT_REACHED]


# --- Several people for one name -----------------------------------------------------------------

def test_several_matches_for_one_person_are_offered_and_the_pick_is_used(run):
    run.plan(look_up=[found(value="Sam")])
    run.directory = {"value": [SAM_ONE, SAM_TWO]}
    run.waits_on(call("find-1", "search_users", query="Sam"), mail(to_recipients="sam.reed@example.test"))
    (hint,) = run.row()["question"]["ui_hints"]["fields"].values()
    assert [choice["value"] for choice in hint["choices"]] == ["sam.reed@example.test", "sam.reedy@example.test"]
    assert hint["allow_custom"] is True
    assert [choice["description"] for choice in hint["choices"]] == ["Analyst", "Engineer"]
    assert run.sent == []
    run.answer(to_recipients=["sam.reedy@example.test"])
    run.go()
    assert run.recipients() == [["sam.reedy@example.test"]]


def test_a_single_match_for_the_whole_name_is_not_asked_about(run):
    run.plan(look_up=[found(value="Sam Reed")])
    run.directory = {"value": [SAM_ONE]}
    run.go(call("find-1", "search_users", query="Sam Reed"), mail(to_recipients="sam.reed@example.test"))
    assert run.recipients() == [["sam.reed@example.test"]] and run.record["step_field_requests"] == []


def test_a_search_for_less_than_the_name_is_repeated_before_anybody_is_asked(run):
    """Part of a name finding two people does not show that the whole name does."""
    run.plan(look_up=[found(value="Sam Reed")])
    run.directory = {"value": [SAM_ONE, SAM_TWO]}
    replies = [
        call("find-1", "search_users", query="Sam"), mail("send-1", to_recipients="sam.reed@example.test"),
        call("find-2", "search_users", query="Sam Reed", top=25), mail("send-2", to_recipients="sam.reed@example.test"),
    ]
    run.waits_on(*replies)
    assert "several_people_may_match" in run.world.requests[2]
    assert len(run.points()["to_recipients"]["choices"]) == 2 and run.sent == []


@pytest.mark.parametrize("mode", ["auto_send", "draft_delayed"])
def test_an_action_that_sends_without_review_uses_a_directory_person_only_once_picked(run, mode):
    """Q1's rule for automatic modes, at a call: one match is not the person's own choice either."""
    run.send_without_review(mode)
    run.plan(look_up=[found(value="Sam Reed")])
    run.directory = {"value": [SAM_ONE]}
    run.waits_on(call("find-1", "search_users", query="Sam Reed"), mail(to_recipients="sam.reed@example.test"))
    assert run.sent == []
    run.answer(to_recipients=["sam.reed@example.test"])
    run.go(mail("send-2", to_recipients="sam.reedy@example.test", subject="Second"))
    assert run.recipients() == [["sam.reed@example.test"]]


# --- After a call that can write -----------------------------------------------------------------

def test_no_form_is_raised_once_the_step_has_made_a_change(run):
    run.plan(stated={"to_recipients": [PERSON]})
    result = run.go(
        mail(to_recipients=PERSON),
        call("ask-1", "ask_person", fields=[
            {"function": "mark_message_as_read", "field": "message_id", "for": "Old note"},
        ]),
    )
    assert run.recipients() == [[PERSON]] and result["operation_receipts"]
    assert run.record["step_field_requests"] == []
    (entry,) = run.step_calls.not_made()
    assert (entry["function"], entry["reason"]) == ("mark_message_as_read", run.fields.AFTER_WRITE)
    assert "had already made a change" in run.fields.not_made_text(entry)


@pytest.mark.parametrize("state", [
    None, {}, {"version": 1}, {"version": 2, "writes": []}, {"version": 1, "writes": "none", "misses": 3},
])
def test_a_continued_step_whose_record_cannot_be_read_may_have_written(run, state):
    calls = run.scope(run.build(), run.fields.PersonFieldGate([]))
    run.journal = None
    assert calls.may_have_written() is False
    calls.restore(state)
    assert calls.state_unknown is True and calls.may_have_written() is True


def test_what_the_rules_need_is_saved_with_the_thread_and_read_back(run):
    run.plan(look_up=[found(value="Sam")])
    run.directory = {"value": [SAM_ONE, SAM_TWO]}
    run.waits_on(call("find-1", "search_users", query="Sam"), mail(to_recipients="sam.reed@example.test"))
    (entry,) = run.thread().values()
    saved = entry["step_calls"]
    assert saved["paused"]["call_id"] == "send-1" and saved["returned"] == ["find-1"]
    assert [(record["function"], record["can_write"]) for record in saved["call_records"]] == [("search_users", False)]
    assert "sam.reedy@example.test" in saved["directory"]["directory"]
    run.answer(to_recipients=["sam.reed@example.test"])
    result = run.go()
    # The lookup made before the wait is still part of what the step returned.
    assert result["calls"] == 2 and run.step_calls.state_unknown is False


# --- What the model asks for, and what it leaves out ----------------------------------------------

def test_the_model_can_ask_for_a_field_of_its_action_and_is_given_the_answer(run):
    run.waits_on(call(
        "ask-1", "ask_person", fields=[{"function": "send_mail", "field": "to_recipients", "for": "Update"}],
    ))
    run.answer(to_recipients=[PERSON])
    run.go(mail(to_recipients=PERSON))
    assert run.recipients() == [[PERSON]]
    assert PERSON in run.world.requests[-1] and "person_values" in run.world.requests[-1]


@pytest.mark.parametrize("field, problem", [
    ("cc_recipients", "field_is_never_asked"), ("password", "field_is_never_asked"),
])
def test_an_optional_or_unknown_field_of_an_email_is_never_asked_for(run, field, problem):
    run.go(
        call("ask-1", "ask_person", fields=[{"function": "send_mail", "field": field}]),
        call("find-1", "search_users", query="Sam"),
    )
    assert problem in run.world.requests[1] and run.record["step_field_requests"] == []


def test_a_recipient_left_out_twice_is_asked_for(run):
    run.waits_on(mail("send-1"), mail("send-2"))
    # The first miss was the model's to correct, as it always was.
    assert len(run.world.requests) == 2
    run.answer(to_recipients=[PERSON])
    run.go()
    assert run.recipients() == [[PERSON]]


def test_two_calls_of_one_reply_that_lack_the_same_argument_are_one_miss(run):
    """The model has not seen the first answer when it writes the second call."""
    both = ChatMessageContent(role=AuthorRole.ASSISTANT, items=[
        *mail("send-1").items, *mail("send-2", subject="Second").items,
    ])
    run.waits_on(both, mail("send-3"))
    assert len(run.world.requests) == 2 and run.sent == []


def test_a_stated_recipient_left_out_twice_is_stated_again_and_not_asked(run):
    run.plan(stated={"to_recipients": [PERSON]})
    run.go(mail("send-1"), mail("send-2"), mail("send-3", to_recipients=PERSON))
    assert run.record["step_field_requests"] == [] and run.recipients() == [[PERSON]]
    assert "person_fields" in run.world.requests[2]


def test_another_argument_left_out_twice_is_named_and_not_asked(run):
    """A form never asks the person for an argument only the program knows."""
    run.plan(stated={"to_recipients": [PERSON]})
    bare = {"to_recipients": PERSON}
    run.go(
        call("send-1", "send_mail", **bare), call("send-2", "send_mail", **bare), mail("send-3", to_recipients=PERSON),
    )
    assert run.record["step_field_requests"] == [] and run.recipients() == [[PERSON]]
    assert "argument_missing_again" not in run.world.requests[1]
    assert "argument_missing_again" in run.world.requests[2]
    assert "PersonRequest-ask_person" in run.world.requests[2] and "subject" in run.world.requests[2]


# --- A function of any arguments, from its stored definition --------------------------------------

class Tickets:
    """Stands for an OpenAPI action: its functions take ``**kwargs`` and its definition names them."""

    def __init__(self):
        self.made = []

    def call_only_reads(self, name, arguments=None):
        return False

    def call_parameters(self, name, arguments=None):
        return {
            "queue_id": {"required": True, "schema": {"type": "string"}},
            "priority": {"required": True, "schema": {"type": "string", "enum": ["low", "high"]}},
            "token": {"required": False, "schema": {"type": "string", "format": "password"}},
        }

    def missing_parameters(self, name, arguments=None):
        return [key for key in ("queue_id", "priority") if (arguments or {}).get(key) is None]

    @kernel_function(name="create_ticket", description="Create a ticket.")
    def create_ticket(self, **kwargs):
        missing = self.missing_parameters("create_ticket", kwargs)
        if missing:
            return {"success": False, "error": "missing", "error_type": "invalid_argument"}
        self.made.append(kwargs)
        return {"id": "ticket-1"}


def prepared(run, calls, kernel, call_id, **arguments):
    content = FunctionCallContent(id=call_id, name="tickets-create_ticket", arguments=json.dumps({"kwargs": arguments}))
    call, answer = calls.prepare(kernel, content)
    return content, call, answer


def test_a_stored_definitions_required_argument_is_counted_and_a_value_is_put_into_a_copy(run):
    kernel, tickets = Kernel(), Tickets()
    kernel.add_plugin(tickets, plugin_name="tickets")
    calls = run.scope(run.build(), None)
    _written, first, answer = prepared(run, calls, kernel, "t-1", priority="low")
    assert answer is None and first.arguments == json.dumps({"kwargs": {"priority": "low"}})
    _written, _call, answer = prepared(run, calls, kernel, "t-2", priority="low")
    assert (answer["error"], answer["arguments"]) == ("argument_missing_again", ["queue_id"])
    calls.outcomes[("create_ticket", 1, "queue_id")] = {"value": "Q-7"}
    # An answer is for the call it was asked for. This call was never asked about.
    _written, third, answer = prepared(run, calls, kernel, "t-3", priority="low")
    assert answer["error"] == "argument_missing_again" and "Q-7" not in str(third.arguments) + str(answer)
    calls.bound["t-4"] = [["create_ticket", 1, "queue_id"]]
    written, fourth, answer = prepared(run, calls, kernel, "t-4", priority="low")
    assert answer is None and fourth.parse_arguments() == {"kwargs": {"priority": "low", "queue_id": "Q-7"}}
    assert "Q-7" not in str(written.arguments)


def test_a_call_that_worked_without_an_argument_was_no_miss(run):
    """A plugin may supply an argument its definition requires; its calls are never held for it."""
    kernel = Kernel()
    kernel.add_plugin(Tickets(), plugin_name="tickets")
    calls = run.scope(run.build(), None)
    for number in range(4):
        _written, _call, answer = prepared(run, calls, kernel, f"t-{number}", priority="low")
        assert answer is None
        calls.note_result("tickets", "create_ticket", True)


def test_a_field_the_model_asks_for_is_shown_by_its_definition_and_a_secret_never_is(run):
    kernel = Kernel()
    kernel.add_plugin(Tickets(), plugin_name="tickets")
    calls = run.scope(run.build(), None)
    shown = run.waits_on(run=lambda: calls.request(kernel, [
        {"function": "create_ticket", "field": "priority", "for": "Broken door"},
        {"function": "create_ticket", "field": "token", "for": "Broken door"},
    ]))
    assert shown["form"] == "step_fields"
    (point,) = run.points().values()
    assert (point["title"], point["values"], point["reason"]) == ("Priority", ["low", "high"], "step_requested")
    run.answer("decline")
    continued = run.scope(run.build(), None)
    _written, _call, answer = prepared(run, continued, kernel, "t-1", queue_id="Q-7", priority="high")
    assert answer["not_given"][0]["field"] == "priority", "the model may not supply what the person did not"
    assert [run.fields.not_made_text(entry) for entry in continued.not_made()] == [
        'The action for "Broken door" was not run: you chose to continue without giving "Priority".',
    ]


def test_the_plugins_state_a_calls_parameters_from_their_stored_definitions():
    from semantic_kernel_plugins.mcp_plugin import McpPlugin
    from semantic_kernel_plugins.openapi_plugin import OpenApiPlugin

    api = OpenApiPlugin(base_url="https://tickets.example.test", openapi_spec_content={
        "openapi": "3.0.0", "info": {"title": "Tickets", "version": "1"}, "paths": {"/queues/{queue-id}": {"post": {
            "operationId": "createTicket",
            "parameters": [{"name": "queue-id", "in": "path", "required": True, "schema": {"type": "string"}},
                           {"name": "dry", "in": "query", "schema": {"type": "boolean"}}],
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object", "required": ["title"],
                "properties": {"title": {"type": "string"}, "note": {"type": "string"}},
            }}}},
        }}},
    })
    by_name = api.call_parameters("createTicket")
    assert {name for name, parameter in by_name.items() if parameter["required"]} == {"queue-id", "title"}
    assert set(by_name) == {"queue-id", "dry", "title", "note"}
    assert api.missing_parameters("createTicket", {"queue_id": "Q-7"}) == ["title"]
    assert api.missing_parameters("call_operation", {"operation_id": "createTicket", "title": "T"}) == ["queue-id"]
    assert api.call_parameters("unknown") is None and api.missing_parameters("unknown", {}) == []

    tool = {"function_name": "create_ticket", "original_name": "create-ticket", "input_schema": {
        "type": "object", "properties": {"queue": {"type": "string"}, "note": {"type": "string"}}, "required": ["queue"],
    }}
    server = McpPlugin.__new__(McpPlugin)
    server._tools = [tool]
    assert server.missing_parameters("create_ticket", {"note": "n"}) == ["queue"]
    assert server.missing_parameters("create_ticket", {"queue": "Q-7"}) == []
    assert server.call_parameters("other") is None and server.missing_parameters("call_tool", {}) == []


def test_a_question_is_a_call_that_only_reads():
    from semantic_kernel_plugins.person_request_plugin import PersonRequestPlugin
    from semantic_kernel_plugins.user_input_plugin import UserInputPlugin

    assert UserInputPlugin().call_only_reads("request_user_input") is True
    assert PersonRequestPlugin(None).call_only_reads("ask_person") is True


def test_an_agents_own_question_in_an_operation_step_waits_and_can_be_made_again(run):
    """The journal used to end the step as one with an unknown outcome."""
    class Question:
        waiting = True

        def call_only_reads(self, name, arguments=None):
            return True

        @kernel_function(name="request_user_input")
        def request_user_input(self):
            if self.waiting:
                raise run.required({"id": "input_1"})
            return "answered"

    question, results = Question(), []
    for _attempt in range(2):
        kernel, journal = Kernel(), run.world.journal()
        kernel.add_plugin(question, plugin_name="UserInput")
        kernel.add_filter(FilterTypes.FUNCTION_INVOCATION, journal.function_filter)
        try:
            results.append(str(asyncio.run(kernel.invoke(plugin_name="UserInput", function_name="request_user_input"))))
        except Exception:
            results.append(journal.failure)
        question.waiting = False
    assert results == [None, "answered"]
    assert journal.write_may_have_been_made() is False


# --- One answer, one call ---------------------------------------------------------------------------

BOB, CAROL = "bob@example.test", "carol@example.test"
NOTHING, EMPTY, OTHER = {}, {"to_recipients": ""}, {"to_recipients": CAROL}


def bob(call_id="send-1", **arguments):
    return mail(call_id, **{"to_recipients": "bob.guess@example.test", "subject": "For Bob", **arguments})


def carol(call_id="send-2", **arguments):
    return mail(call_id, subject="For Carol", body_content="A private note for Carol.", **arguments)


def subjects(run):
    return [(payload.get("message") or payload).get("subject") for payload in run.sent]


def told(run):
    return [run.fields.not_made_text(entry) for entry in run.step_calls.not_made()]


def only_bob_was_written_to(run):
    assert list(zip(subjects(run), run.recipients())) == [("For Bob", [BOB])]
    (text,) = told(run)
    assert text.startswith('The email "For Carol" was not made: it needs the recipient')


def check_second_email(run, second, together):
    """The second call comes twice: a missing argument is the model's to correct once."""
    run.send_without_review()
    first = [ChatMessageContent(role=AuthorRole.ASSISTANT, items=[*bob().items, *carol(**second).items])] if (
        together
    ) else [bob()]
    run.waits_on(*first)
    run.answer(to_recipients=[BOB])
    before = len(run.world.requests)
    run.go(carol("send-3", **second), carol("send-4", **second))
    only_bob_was_written_to(run)
    for request in run.world.requests[before:]:
        # The address of the first email is never offered for the second.
        assert "person_values" not in request and BOB not in request.split("For Carol", 1)[-1]


@pytest.mark.parametrize("together", [False, True])
@pytest.mark.parametrize("second", [NOTHING, EMPTY, OTHER])
def test_an_action_steps_second_email_never_takes_the_first_ones_answer(run, second, together):
    check_second_email(run, second, together)


@pytest.mark.parametrize("together", [False, True])
@pytest.mark.parametrize("second", [NOTHING, EMPTY, OTHER])
def test_an_agents_second_email_never_takes_the_first_ones_answer(agent_run, second, together):
    check_second_email(agent_run, second, together)


@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_a_second_email_the_model_never_comes_back_to_is_stated(request, kind):
    run = request.getfixturevalue(kind)
    run.send_without_review()
    run.waits_on(bob())
    run.answer(to_recipients=[BOB])
    run.go(carol())
    assert run.recipients() == [[BOB]]
    assert told(run) == [
        'The email "For Carol" was not made: its step tried to make it without the recipient, and did not try again.',
    ]


@pytest.mark.parametrize("mode", ["auto_send", "draft_delayed"])
@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_a_second_email_to_the_address_the_person_gave_is_an_email_of_its_own(request, kind, mode):
    """Tracker #3: the answer was for "For Bob". Another email to Bob that nobody sees first is a new
    email, and after a write no form can ask for it, so it is not made (from 1.0.325)."""
    run = request.getfixturevalue(kind)
    run.send_without_review(mode)
    run.waits_on(bob())
    run.answer(to_recipients=[BOB])
    run.go(bob("send-2", subject="Also for Bob", to_recipients=BOB))
    assert run.recipients() == [[BOB]]
    (text,) = told(run)
    assert text.startswith('The email "Also for Bob" was not made')


@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_a_second_email_on_a_card_may_be_written_to_the_address_the_person_gave(request, kind):
    run = request.getfixturevalue(kind)
    run.send_without_review("draft_manual")
    run.waits_on(bob())
    run.answer(to_recipients=[BOB])
    run.go(bob("send-2", subject="Also for Bob", to_recipients=BOB))
    assert run.recipients() == [[BOB], [BOB]] and told(run) == []


@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_a_second_email_after_a_declined_form_says_it_was_asked_before(request, kind):
    run = request.getfixturevalue(kind)
    run.send_without_review()
    run.waits_on(bob())
    run.answer("decline")
    run.go(carol(**OTHER), bob("send-3"))
    assert run.sent == []
    texts = sorted(told(run))
    assert 'The email "For Bob" was not made: you chose to continue without giving the recipient.' in texts
    assert any(text.startswith(
        'The email "For Carol" was not made: it needs the recipient, and this turn had already asked',
    ) for text in texts)


@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_the_form_says_which_email_it_is_for(request, kind):
    run = request.getfixturevalue(kind)
    run.send_without_review()
    run.waits_on(bob())
    question = run.row()["question"]
    assert 'the email "For Bob"' in question["message"]
    (field,) = question["requested_schema"]["properties"].values()
    assert field["description"].startswith('For the email "For Bob".')


def invite(call_id, subject, **times):
    return call(call_id, "create_calendar_invite", **{"subject": subject, "body_content": "Agenda.", **times})


@pytest.mark.parametrize("together", [False, True])
@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_a_second_invite_never_takes_the_first_ones_times(request, kind, together):
    run = request.getfixturevalue(kind)
    run.use_calendar()
    empty = {"start_datetime": "", "end_datetime": ""}
    first, second = invite("make-1", "First", **empty), invite("make-2", "Second", **empty)
    run.waits_on(ChatMessageContent(role=AuthorRole.ASSISTANT, items=[*first.items, *second.items]) if together else first)
    assert {point["label"] for point in run.row()["field_request"]["points"]} == {"First"}
    run.answer(start_datetime="2030-01-07T10:00", end_datetime="2030-01-07T11:00")
    run.go(invite("make-3", "Second", **empty))
    assert subjects(run) == ["First"]
    (text,) = told(run)
    assert text.startswith('The calendar invite "Second" was not made: it needs')


def two_planned(run):
    run.items = [{
        "function": "send_mail", "item": number, "fields": {}, "found": [found(value=name)], "reason": None,
        "missing": [],
    } for number, name in ((1, "Bob"), (2, "Carol"))]
    run.directory = {"value": [SAM_ONE, SAM_TWO]}


def test_two_planned_emails_keep_their_own_outcomes(run):
    """Item 2's outcome used to be dropped once item 1 had one for the same field."""
    two_planned(run)
    run.waits_on(call("find-1", "search_users", query="Carol"), carol(to_recipients=SAM_ONE["mail"]))
    (point,) = run.row()["field_request"]["points"]
    # The address came from the search for Carol, so it is the plan's second email that is asked about.
    assert (point["item"], point["named"], point["label"]) == (2, "Carol", "For Carol")
    run.answer(to_recipients=[CAROL])
    run.directory = {"value": [SAM_TWO, SAM_ONE]}
    run.go(call("find-2", "search_users", query="Bob"), bob(to_recipients=SAM_TWO["mail"]))
    assert list(zip(subjects(run), run.recipients())) == [("For Carol", [CAROL])]
    assert {key: list(value) for key, value in run.step_calls.gate.at_call.items()} == {
        ("send_mail", 2): ["to_recipients"], ("send_mail", 1): ["to_recipients"],
    }
    assert CAROL not in run.world.requests[-1].split("For Bob", 1)[-1]
    assert len(told(run)) == 1 and 'The email "For Bob" was not made' in told(run)[0]


def test_an_email_that_is_none_of_two_planned_ones_is_refused_and_told_them(run):
    """It used to be asked about as a third email, which the plan never stated."""
    two_planned(run)
    run.send_without_review()
    run.go(carol(to_recipients="invented@example.test"))
    assert run.sent == [] and run.record["step_field_requests"] == []
    refused = run.gate.check("send_mail", {"subject": "For Carol", "to_recipients": "invented@example.test"})
    assert refused["reason"] == run.fields.NOT_TIED
    assert [entry["item"] for entry in refused["person_fields"]] == [1, 2]
    assert {entry["reason"] for entry in run.step_calls.not_made()} == {run.fields.NOT_TIED}


# --- One planned item, one call ---------------------------------------------------------------------

def planned(run, *items, mode="auto_send"):
    run.send_without_review(mode)
    run.items = [{
        "function": "send_mail", "item": number, "fields": {"to_recipients": [person]}, "found": [], "reason": None,
        "missing": [], **({"subject": subject} if subject else {}),
    } for number, (subject, person) in enumerate(items, 1)]


TWO = (("For Bob", BOB), ("For Carol", CAROL))


def test_two_planned_emails_given_each_others_addresses_are_refused(run):
    planned(run, *TWO)
    run.go(bob(to_recipients=CAROL), carol(to_recipients=BOB))
    assert run.sent == []
    assert sorted(entry["label"] for entry in run.step_calls.not_made()) == ["For Bob", "For Carol"]


def test_a_refused_swap_can_be_corrected_and_the_task_names_each_subject(run):
    planned(run, *TWO)
    run.go(bob(to_recipients=CAROL), bob("send-2", to_recipients=BOB), carol("send-3", to_recipients=CAROL))
    assert list(zip(subjects(run), run.recipients())) == [("For Bob", [BOB]), ("For Carol", [CAROL])]
    assert told(run) == []
    assert [entry["subject"] for entry in run.gate.task()["items"]] == ["For Bob", "For Carol"]


@pytest.mark.parametrize("mode, sent", [("auto_send", 1), ("draft_delayed", 1), ("draft_manual", 2)])
def test_the_only_planned_email_is_made_once_where_nobody_sees_it_first(run, mode, sent):
    """A second one with a changed subject used to go out."""
    planned(run, ("For Bob", BOB), mode=mode)
    run.go(bob(to_recipients=BOB), bob("send-2", subject="Reminder", to_recipients=BOB))
    assert len(run.sent) == sent
    texts = told(run)
    assert len(texts) == 2 - sent
    if texts:
        assert texts[0].startswith('The email "Reminder" was not made: it would be an extra one')


def test_the_only_planned_email_may_have_another_subject(run):
    planned(run, ("For Bob", BOB))
    run.go(bob(subject="Hello Bob", to_recipients=BOB))
    assert subjects(run) == ["Hello Bob"] and told(run) == []


@pytest.mark.parametrize("items", [(("For Bob", BOB),), TWO])
def test_the_same_call_again_is_answered_by_the_journal(run, items):
    planned(run, *items)
    run.go(bob(to_recipients=BOB), bob("send-2", to_recipients=BOB))
    assert run.recipients() == [[BOB]]
    assert 'The email "For Bob"' not in str(told(run))


def test_a_call_that_failed_before_it_was_sent_does_not_make_the_item(run):
    planned(run, ("For Bob", BOB))
    run.go(bob(to_recipients=BOB, subject=" "), bob("send-2", to_recipients=BOB))
    assert run.recipients() == [[BOB]] and told(run) == []


@pytest.mark.parametrize("subject", ["Update", None])
def test_emails_that_share_a_subject_or_have_none_are_told_apart_by_their_stated_values(run, subject):
    """The same update to two people separately; None is a plan saved by 1.0.268."""
    planned(run, (subject, BOB), (subject, CAROL))
    run.go(
        mail("a", to_recipients=CAROL), mail("b", to_recipients=f"{BOB}, {CAROL}"), mail("c", to_recipients=BOB),
        mail("d", to_recipients=BOB, body_content="Once more."),
    )
    assert run.recipients() == [[CAROL], [BOB]]
    (text,) = told(run)
    assert "extra one" in text


def test_two_items_that_nothing_tells_apart_are_both_refused(run):
    planned(run, ("Update", BOB), ("Update", BOB))
    run.go(mail("a", to_recipients=BOB))
    assert run.sent == [] and {entry["reason"] for entry in run.step_calls.not_made()} == {run.fields.NOT_TIED}


def test_the_model_asks_about_a_planned_email_by_its_subject(run):
    planned(run, *TWO)
    kernel, calls = Kernel(), run.scope(run.build(), run.fields.PersonFieldGate(run.items, modes={"send_mail": run.mode}))
    name, plugin = run.plugin(run.world.action)
    kernel.add_plugin(plugin.get_kernel_plugin(name))
    asked = [{"function": "send_mail", "field": "to_recipients", "for": "for bob"}]
    result = calls.request(kernel, asked)
    assert result["refused"][0]["problem"] == "for_must_be_one_planned_subject"
    assert run.record["step_field_requests"] == []


def test_a_step_that_starts_again_knows_the_planned_email_by_its_subject(run):
    run.send_without_review("draft_manual")
    run.items = [{
        "function": "send_mail", "item": number, "fields": {}, "found": [found(value=name)], "reason": None,
        "missing": [], "subject": subject,
    } for number, name, subject in ((1, "Bob", "For Bob"), (2, "Carol", "For Carol"))]
    run.directory = {"value": [SAM_ONE, SAM_TWO]}
    run.waits_on(call("find-1", "search_users", query="Carol"), carol(to_recipients=SAM_ONE["mail"]))
    (point,) = run.row()["field_request"]["points"]
    assert (point["item"], point["subject"]) == (2, "For Carol")
    run.answer(to_recipients=[CAROL])
    run.build()
    run.waits = None
    run.store.items.clear()
    run.go(bob(to_recipients=CAROL), mail(
        "again", subject="For Carol", body_content="Other words.", to_recipients="guess@example.test",
    ))
    assert list(zip(subjects(run), run.recipients())) == [("For Carol", [CAROL])]


def test_two_tickets_have_their_own_answers(run):
    kernel, calls = Kernel(), run.scope(run.build(), None)
    kernel.add_plugin(Tickets(), plugin_name="tickets")
    asked = [{"function": "create_ticket", "field": "queue_id", "for": name} for name in ("Door", "Window")]
    run.waits_on(run=lambda: calls.request(kernel, asked))
    points = {point["label"]: point for point in run.row()["field_request"]["points"]}
    titles = [field["description"] for field in run.row()["question"]["requested_schema"]["properties"].values()]
    assert 'For the action "create ticket" for "Door".' in titles[0] and '"Window"' in titles[1]
    run.state.replace(USER, run.row(), {"status": "continuing", "response": {
        "action": "accept", "content": {points["Door"]["name"]: "Q-7"},
    }}, run.row()["_etag"])
    continued = run.scope(run.build(), None)
    result = continued.request(kernel, asked)
    assert [(entry["for"], entry["value"]) for entry in result["person_values"]] == [("Door", "Q-7")]
    assert [entry["for"] for entry in result["not_given"]] == ["Window"]
    # A call without the value is never completed with the other ticket's.
    _written, second, answer = prepared(run, continued, kernel, "t-2", priority="low")
    assert answer is None and "Q-7" not in str(second.arguments)
    _written, _call, answer = prepared(run, continued, kernel, "t-3", priority="low", queue_id="Q-invented")
    assert answer["not_given"][0]["field"] == "queue_id"
    _written, _call, answer = prepared(run, continued, kernel, "t-4", priority="low", queue_id="Q-7")
    assert answer is None
    continued.note_result("tickets", "create_ticket", True)
    assert [entry["label"] for entry in continued.not_made()] == ["Window"], "one ticket made is not both"


def test_a_request_has_to_say_what_it_is_for(run):
    kernel, calls = Kernel(), run.scope(run.build(), None)
    kernel.add_plugin(Tickets(), plugin_name="tickets")
    result = calls.request(kernel, [{"function": "create_ticket", "field": "queue_id"}])
    assert result["refused"][0]["problem"] == "for_required" and run.record["step_field_requests"] == []


@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_a_step_that_starts_again_takes_only_the_same_call_for_the_one_asked_about(request, kind):
    """The thread is gone, so the call's place in it is too."""
    run = request.getfixturevalue(kind)
    run.send_without_review()
    run.waits_on(bob())
    run.answer(to_recipients=[BOB])
    # The answer is taken in, and the step then starts without its thread.
    run.build()
    run.waits = None
    run.store.items.clear()
    run.go(carol(**EMPTY), bob("again-1"), bob("again-2", body_content="Other words."))
    assert list(zip(subjects(run), run.recipients())) == [("For Bob", [BOB])]
    assert any('The email "For Carol" was not made' in text for text in told(run))


# --- The filters' order ---------------------------------------------------------------------------

def test_an_action_steps_thread_filter_runs_before_its_own_filter(run, monkeypatch):
    seen = []
    kernel_class = importlib.import_module("functions_orchestration_step_kernel").StepKernel
    original = kernel_class.add_filter

    def add_filter(kernel, kind, callback):
        if kind == FilterTypes.FUNCTION_INVOCATION:
            seen.append(callback.__name__)
        return original(kernel, kind, callback)

    monkeypatch.setattr(kernel_class, "add_filter", add_filter)
    run.waits_on(mail(to_recipients="invented@example.test"))
    assert seen == ["_function_boundary", "guard_function"]


def test_the_installed_kernel_runs_the_first_added_filter_outermost():
    order, kernel = [], Kernel()

    def named(name):
        async def callback(context, next):
            order.append(name)
            await next(context)
        return callback

    class Plugin:
        @kernel_function(name="act")
        def act(self):
            order.append("call")
            return "done"

    kernel.add_plugin(Plugin(), plugin_name="plugin")
    kernel.add_filter(FilterTypes.FUNCTION_INVOCATION, named("first"))
    kernel.add_filter(FilterTypes.FUNCTION_INVOCATION, named("second"))
    asyncio.run(kernel.invoke(plugin_name="plugin", function_name="act"))
    assert order == ["first", "second", "call"]


def test_another_error_of_a_function_still_ends_the_step_as_before(run, monkeypatch):
    run.plan(stated={"to_recipients": [PERSON]})

    def broken(*args, **kwargs):
        raise RuntimeError("the plugin failed")

    monkeypatch.setattr(run.calls.StepCalls, "check_person_fields", broken)
    with pytest.raises(Exception) as raised:
        run.go(mail(to_recipients=PERSON))
    assert not isinstance(raised.value, run.required)
    assert getattr(raised.value, "orchestration_rule", None) == "action_function_raised"


# --- A local agent's step -------------------------------------------------------------------------

@pytest.fixture
def agent_run(run, monkeypatch):
    """The same step run by a local agent: the real agent runtime on a real agent and kernel."""
    from semantic_kernel.agents import ChatCompletionAgent
    from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior

    runtime = importlib.import_module("agent_delegation_runtime")
    run.built = []

    async def messages(target, task, context, frame, settings):
        return [ChatMessageContent(role="user", content=task)], []

    def load_agent(kernel, target, settings, *args, **kwargs):
        run.built.append(kernel)
        name, plugin = run.plugin(run.world.action)
        kernel.add_service(run.world.service)
        kernel.add_plugin(plugin.get_kernel_plugin(name))
        agent = ChatCompletionAgent(
            kernel=kernel, name="mail_agent", instructions="Help with mail.", service=run.world.service,
            function_choice_behavior=FunctionChoiceBehavior.Auto(maximum_auto_invoke_attempts=5),
        )
        return kernel, {"mail_agent": agent}

    monkeypatch.setattr(sys.modules["functions_activity_logging"], "log_agent_run", lambda *args, **kwargs: None, raising=False)
    loader = sys.modules["semantic_kernel_loader"]
    monkeypatch.setattr(loader, "load_agent_core_plugins", lambda *args, **kwargs: None, raising=False)
    monkeypatch.setattr(loader, "load_single_agent_for_kernel", load_agent, raising=False)
    monkeypatch.setattr(runtime, "_target_messages", messages)
    monkeypatch.setattr(run.threads, "_signature", lambda agent: "signature")
    target = {
        "id": "mail-agent", "name": "mail_agent", "display_name": "Mail agent", "is_global": False, "is_group": False,
        "actions_to_load": ["mail"], "other_settings": {},
    }
    run.world.agents = [target]
    run.step.update(capability_id="agent_invoke", arguments={"agent_name": "mail_agent", "execution_intent": "operate"})
    run.world.plan["plan"]["steps"][0].update(deepcopy(run.step))

    def go(*replies):
        run.world.replies = list(replies)
        context = run.build()
        # The same gate as an action step's (from 1.0.325): the plan's items, or none for an old plan.
        calls = run.scope(context, run.fields.PersonFieldGate(
            run.items, modes={"send_mail": run.mode, "create_calendar_invite": run.mode},
            self_address="user@example.test",
        ))
        frame = run.env.contexts.AgentExecutionFrame(
            context.agent_execution_identity, {"id": "mail-agent", "name": "mail_agent"}, context.delegation_budget,
        )
        with (
            run.world.app.test_request_context("/internal/agent-execution"),
            run.credentials.credential_continuation({**run.descriptor(), "user_input_enabled": False}),
            run.env.contexts.agent_execution(frame) as frame,
            run.runtime.operation_journal_scope(run.journal), run.context_vars.step_calls_scope(calls),
        ):
            session["user"] = {"oid": USER, "tid": TENANT}
            with run.env.orchestration.agent_step_scope(
                target, user_id=USER, conversation_id=CONVERSATION, request_key=REQUEST_KEY,
                origin={"run_id": "run-2", "attempt_index": 1, "step_id": STEP}, execution_intent="operate",
            ):
                return asyncio.run(runtime._execute_prepared_target(
                    target, "Send the update.", "", frame, run.world.settings, "local",
                ))

    run.go = go
    run.send_without_review()
    return run


def test_an_agent_asks_for_an_address_the_person_never_gave_and_sends_to_the_answer(agent_run):
    agent_run.waits_on(mail(to_recipients="invented@example.test"))
    assert agent_run.sent == []
    agent_run.answer(to_recipients=[PERSON])
    agent_run.go()
    assert agent_run.recipients() == [[PERSON]]
    assert type(agent_run.built[0]).__name__ == "StepKernel"


def test_an_agent_sends_to_the_address_its_plan_stated_without_asking(agent_run):
    agent_run.plan(stated={"to_recipients": [PERSON]})
    agent_run.go(mail(to_recipients=PERSON))
    assert agent_run.recipients() == [[PERSON]] and agent_run.record["step_field_requests"] == []


def test_an_agents_email_to_another_address_than_its_plan_stated_is_refused(agent_run):
    agent_run.plan(stated={"to_recipients": [PERSON]})
    agent_run.go(mail(to_recipients="invented@example.test"), mail("send-2", to_recipients=PERSON))
    assert agent_run.recipients() == [[PERSON]]


def test_an_agent_with_nobody_to_ask_makes_no_email_nobody_gave(agent_run):
    agent_run.can_ask = False
    agent_run.go(mail(to_recipients=PERSON))
    assert agent_run.sent == []
    assert [entry["reason"] for entry in agent_run.step_calls.not_made()] == [agent_run.fields.NO_ONE_TO_ASK]


def test_an_agents_copied_person_its_plan_did_not_state_is_refused(agent_run):
    agent_run.plan(stated={"to_recipients": [PERSON]})
    agent_run.go(mail(to_recipients=PERSON, cc_recipients="invented@example.test"), mail("send-2", to_recipients=PERSON))
    assert agent_run.recipients() == [[PERSON]]
    assert not (agent_run.sent[0].get("message") or agent_run.sent[0]).get("ccRecipients")


def test_an_unplanned_agent_emails_written_people_are_offered_and_the_choice_is_used(agent_run):
    """An old plan's agent step: who the call wrote is offered, never taken as given."""
    agent_run.waits_on(mail(to_recipients=PERSON, cc_recipients="invented@example.test"))
    assert agent_run.sent == [] and set(agent_run.points()) == {"to_recipients", "cc_recipients"}
    offered = {
        field: [choice["value"] for choice in point.get("choices") or ()] for field, point in agent_run.points().items()
    }
    assert offered == {"to_recipients": [PERSON], "cc_recipients": ["invented@example.test"]}
    agent_run.answer(to_recipients=[PERSON], cc_recipients=[])
    agent_run.go()
    assert agent_run.recipients() == [[PERSON]]
    assert not (agent_run.sent[0].get("message") or agent_run.sent[0]).get("ccRecipients")


def test_an_agent_that_shows_a_card_is_held_as_an_action_step_is(agent_run):
    agent_run.send_without_review("draft_manual")
    agent_run.waits_on(mail(to_recipients="invented@example.test"))
    assert agent_run.sent == [] and list(agent_run.points()) == ["to_recipients"]


def test_an_agents_email_declined_is_never_sent_to_the_address_it_chose(agent_run):
    agent_run.waits_on(mail(to_recipients="invented@example.test"))
    agent_run.answer("decline")
    agent_run.go(mail("send-2", to_recipients="invented@example.test", subject="Again"))
    assert agent_run.sent == []
    assert {entry["reason"] for entry in agent_run.step_calls.not_made()} == {
        agent_run.fields.NOT_GIVEN, agent_run.fields.ASKED_BEFORE,
    }


def test_an_agent_that_made_its_planned_email_makes_no_second_one(agent_run):
    agent_run.plan(stated={"to_recipients": [PERSON]})
    agent_run.go(mail(to_recipients=PERSON), mail("send-2", to_recipients="invented@example.test", subject="Second"))
    assert agent_run.recipients() == [[PERSON]] and agent_run.record["step_field_requests"] == []
    # Its only planned email was made, and nobody sees a second one first (tracker #3, from 1.0.325).
    assert [entry["reason"] for entry in agent_run.step_calls.not_made()] == [agent_run.fields.ALREADY_MADE]


def test_an_agents_thread_is_found_again_under_the_same_key(agent_run):
    agent_run.waits_on(mail(to_recipients="invented@example.test"))
    before = list(agent_run.thread())
    agent_run.answer(to_recipients=[PERSON])
    agent_run.go()
    assert list(agent_run.thread()) == before and len(before) == 1


def test_an_agent_steps_thread_filter_runs_before_the_journals_filter(agent_run):
    agent_run.waits_on(mail(to_recipients="invented@example.test"))
    names = [callback.__name__ for _identity, callback in reversed(agent_run.built[0].function_invocation_filters)]
    outermost_first = names if names[-1] == "function_filter" else list(reversed(names))
    assert outermost_first.index("_function_boundary") < outermost_first.index("function_filter")
    assert sorted(names) == ["_function_boundary", "function_filter", "function_filter"]


def test_what_the_person_answers_an_agents_own_question_is_no_address(agent_run):
    """An answer is given for its own item only: a reply to the agent's question is not one."""
    agent_run.can_ask = False
    calls = agent_run.scope(agent_run.build(), agent_run.fields.PersonFieldGate([], modes={"send_mail": "auto_send"}))
    calls.note_answer({"who": f"Send it to {PERSON}"})
    points, names = calls.gate.open_points("send_mail", {"to_recipients": PERSON, "subject": "Update"})
    assert [point["field"] for point in points] == ["to_recipients"] and names == []


# --- A group invite that goes out by itself (from 1.0.325) ---------------------------------------

ADA, BEN = "ada@example.test", "ben@example.test"
TIMES = {"start_datetime": "2030-01-07T10:00", "end_datetime": "2030-01-07T11:00"}


def with_group(run, monkeypatch, members=(ADA, BEN), readable=True):
    plugin = importlib.import_module("semantic_kernel_plugins.msgraph_plugin")

    def role(user_id, group_id, allowed_roles=()):
        if not readable:
            raise PermissionError("User is not a member of this group")
        return "User"

    monkeypatch.setattr(plugin, "assert_group_role", role)
    monkeypatch.setattr(plugin, "find_group_by_id", lambda group_id: {
        "id": group_id, "owner": {"email": "user@example.test", "displayName": "Me"},
        "users": [{"email": address, "displayName": address.split("@")[0]} for address in members],
    })


def group_invite(call_id="make-1", **extra):
    return invite(call_id, "Review", include_group_members=True, group_id="group-1", **{**TIMES, **extra})


def attendees(run):
    return [sorted(
        person["emailAddress"]["address"] for person in (payload.get("event") or payload).get("attendees") or ()
    ) for payload in run.sent]


@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_a_group_invite_nobody_sees_first_goes_only_to_the_members_the_person_chose(request, monkeypatch, kind):
    run = request.getfixturevalue(kind)
    run.use_calendar()
    with_group(run, monkeypatch)
    run.waits_on(group_invite())
    points = run.points()
    assert run.sent == [] and set(points) == {"start_datetime", "end_datetime", "attendee_emails"}
    assert [choice["value"] for choice in points["attendee_emails"]["choices"]] == [ADA, BEN]
    assert points["start_datetime"]["proposed"] == TIMES["start_datetime"]
    (field,) = [item for item in run.row()["question"]["requested_schema"]["properties"].values()
                if item["title"] == "Who should the invite go to?"]
    assert "These are the members of the group" in field["description"]
    run.answer(attendee_emails=[ADA], **TIMES)
    run.go()
    assert attendees(run) == [[ADA]]


@pytest.mark.parametrize("kind", ["run", "agent_run"])
def test_a_group_whose_members_cannot_be_listed_is_not_invited(request, monkeypatch, kind):
    run = request.getfixturevalue(kind)
    run.use_calendar()
    with_group(run, monkeypatch, readable=False)
    run.go(group_invite())
    assert run.sent == [] and run.record["step_field_requests"] == []
    (entry,) = run.step_calls.not_made()
    assert entry["reason"] == run.fields.GROUP_UNREADABLE
    assert "could not be read for you to choose from" in run.fields.not_made_text(entry)


def test_a_group_larger_than_one_form_can_list_is_not_invited(run, monkeypatch):
    run.use_calendar()
    with_group(run, monkeypatch, members=[f"person{number}@example.test" for number in range(41)])
    run.go(group_invite())
    assert run.sent == []
    assert [entry["reason"] for entry in run.step_calls.not_made()] == [run.fields.GROUP_TOO_LARGE]


def test_a_planned_group_invite_asks_only_who_of_the_group_it_is_for(run, monkeypatch):
    run.use_calendar()
    with_group(run, monkeypatch)
    run.items = [{
        "function": "create_calendar_invite", "item": 1, "subject": "Review", "found": [], "reason": None,
        "missing": [], "fields": {**TIMES, "include_group_members": True, "group_id": "group-1"},
    }]
    run.waits_on(group_invite())
    assert list(run.points()) == ["attendee_emails"]
    run.answer(attendee_emails=[BEN])
    run.go()
    assert attendees(run) == [[BEN]]


def test_a_group_invite_on_a_card_is_not_asked_about(run, monkeypatch):
    run.use_calendar()
    run.mode = "draft_manual"
    with_group(run, monkeypatch)
    gate = run.fields.PersonFieldGate([], modes={"create_calendar_invite": "draft_manual"})
    gate.group_reader = lambda group_id: [{"address": ADA, "name": "Ada"}]
    gate.call = {}
    parameters = {"subject": "Review", "include_group_members": True, "group_id": "group-1", **TIMES}
    points, _names = gate.open_points("create_calendar_invite", parameters)
    assert {point["field"] for point in points} == {"start_datetime", "end_datetime"}
    assert gate.call_parameters("create_calendar_invite", parameters) == parameters


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
