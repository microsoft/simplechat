# test_guided_user_input_orchestration.py
"""Functional tests for durable user-input waits in real orchestration execution.

Version: 1.0.426
Implemented in: 0.261.411
Question recovery cache coverage added in: 0.261.412
The initialized question validator says where a specification is wrong: 0.261.495
The route that continues an answered form follows the attempt as its request: 1.0.426
Uses the existing initialized application and SDK-default offline harness.
"""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib
import time
from flask import Blueprint, Flask, session
import pytest

from test_action_credentials_orchestration_continuation import (
    configure_real_credentials, harness, initialized_continuation, record_followers,  # noqa: F401
)
from test_orchestration_action_chart_delivery import ACTION, _enable_action, _normalize, _store
from test_action_personal_credentials import CredentialContainer, manifest
from test_support.orchestration_harness_execution import compose_step, input_binding


class QuestionContainer(CredentialContainer):
    """SDK-default point/write documents with plain, scoped query projections."""

    def query_items(self, query, parameters=None, partition_key=None, **kwargs):
        parameters = {item["name"]: item["value"] for item in parameters or []}
        rows = [
            row for (partition, _key), row in self.items.items()
            if partition == partition_key and row.get("user_id") == parameters["@user"]
            and row.get("record_type") == "pending_elicitation"
            and row["status"] in {"pending", "processing"}
        ]
        return [{"question": deepcopy(row["question"])} for row in rows[:1]]


def test_human_input_wait_uses_the_bounded_existing_deadline_allowance():
    clock = importlib.import_module("action_credential_deadline")
    now = datetime.now(timezone.utc)
    original = now + timedelta(seconds=30)
    record = {
        "execution_deadline_at": original.isoformat(), "status": "waiting",
        "credential_wait_started_at": now.isoformat(),
        "pending_results": {"step": {"kind": "user_input", "request_id": "input-one"}},
    }
    deadline = clock.execution_deadline(record, now=now + timedelta(minutes=10))
    assert deadline == original + timedelta(minutes=10)
    bounded = clock.execution_deadline(record, now=now + timedelta(days=2))
    assert bounded == original + timedelta(days=1)


@pytest.mark.parametrize("outcome,status", [
    ("disabled", 200), ("success", 200), ("missing", 404), ("unavailable", 503),
])
def test_question_recovery_responses_are_never_cached(harness, monkeypatch, outcome, status):
    routes = importlib.import_module("route_backend_orchestration")
    monkeypatch.setattr(routes, "get_settings", lambda: {"enable_chat_orchestration": outcome != "disabled"})
    monkeypatch.setattr(routes, "get_current_user_id", lambda: "owner")
    monkeypatch.setattr(routes, "login_required", lambda function: function)
    monkeypatch.setattr(routes, "user_required", lambda function: function)

    def authorize(conversation_id, user_id):
        if outcome == "missing":
            raise routes.ConversationContextError("Conversation unavailable.")

    def questions(user_id, conversation_id):
        if outcome == "unavailable":
            raise RuntimeError("Storage unavailable in this test.")
        return []

    monkeypatch.setattr(routes, "_authorize_context_conversation", authorize)
    monkeypatch.setattr(routes, "list_pending_questions", questions)
    app = Flask("question-recovery-cache")
    app.secret_key = "local-test-only"
    blueprint = Blueprint("question-recovery-cache", __name__)
    routes.register_route_backend_orchestration(blueprint)
    app.register_blueprint(blueprint)
    response = app.test_client().get("/api/v2/orchestration/questions?conversation_id=conversation-1")
    assert response.status_code == status
    assert response.is_json
    assert response.headers.get("Cache-Control") == "no-store"


def wait_for_an_answer(harness, monkeypatch):
    """Run a plan up to the step that asks its person. Returns the waiting run and its question."""
    state = importlib.import_module("functions_action_credential_state")
    owner = importlib.import_module("functions_user_input")
    adapters = importlib.import_module("functions_orchestration_adapters")
    executor = importlib.import_module("functions_orchestration_executor")
    stops = importlib.import_module("agent_interaction_contracts")
    monkeypatch.setattr(state, "_container", CredentialContainer("user_id"))
    completed_calls = _enable_action(harness, monkeypatch, with_chart=False)
    configure_real_credentials(harness, monkeypatch, manifest())
    resolver = executor._dependency_adapter
    action = resolver("action_invoke")
    item_id = "input-orchestration-test"

    def wait_then_act(step, context, **kwargs):
        try:
            item = owner.read_request("owner", item_id)
        except LookupError:
            descriptor = adapters._credential_step_continuation(step, context)
            item = state.create("owner", {
                "id": item_id, "record_type": "user_input_request", "conversation_id": "conversation-1",
                "status": "pending", "continuation": descriptor,
                "expires_at": time.time() + 86400,
            })
        if item["status"] == "continuing":
            return action(step, context, **kwargs)
        return adapters._credential_wait_result(stops.UserInputRequired({"id": item_id}), kwargs.get("emit"))

    monkeypatch.setattr(executor, "_dependency_adapter", lambda capability_id:
                        wait_then_act if capability_id == "action_invoke" else resolver(capability_id))
    plan = _normalize(harness, {"steps": [
        compose_step("before"),
        {"step_id": "question", "capability_id": "action_invoke",
         "arguments": {"action_ref": ACTION["action_ref"], "task": "Read one ticket."}},
        compose_step("answer", inputs={"source": {"binding": input_binding("question", "prepared"), "allow_partial": False}}),
    ], "final_response": input_binding("answer")})
    _store(harness, plan, replies=["Retain the completed work.", "Finish after the answers."])
    execution = harness.prepare()
    progress = []
    frames = list(execution.execute(emit=progress.append))
    waiting = harness.read()
    assert waiting["status"] == "waiting" and "user_input_required" in "".join([*progress, *frames])
    return waiting, item_id, completed_calls


def test_user_input_wait_requires_its_claim_and_preserves_completed_steps(harness, monkeypatch):
    state = importlib.import_module("functions_action_credential_state")
    owner = importlib.import_module("functions_user_input")
    waiting, item_id, completed_calls = wait_for_an_answer(harness, monkeypatch)
    before = deepcopy(waiting["task_results"]["before"])
    authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")
    unclaimed = harness.continuation.claim_run_continuation(
        "run-1", "owner", "conversation-1", authorize=authorize, message_container=harness.messages,
    )
    assert unclaimed is None
    item = owner.read_request("owner", item_id)
    state.replace("owner", item, {"status": "continuing", "continuation_claim": "owned"}, item["_etag"])
    claimed = harness.continuation.claim_run_continuation(
        "run-1", "owner", "conversation-1", authorize=authorize, message_container=harness.messages,
        input_request_id=item_id,
    )
    assert claimed is not None
    record, lease = claimed
    app = Flask("input-continuation")
    app.secret_key = "local-test-only"
    contexts = importlib.import_module("agent_execution_context")
    with app.test_request_context("/", headers={"X-SimpleChat-UI": "v2"}):
        session["user"] = {"oid": "owner"}
        identity = contexts.capture_execution_identity("owner", "conversation-1")
    resumed = harness.execution.prepare_harness_execution(
        record, settings=harness.settings, lease=lease, checkpoint_factory=harness.continuation.ContinuationCheckpoints,
        execution_identity=identity,
    )
    list(resumed.execute())
    completed = harness.read()
    assert completed["status"] == "completed"
    assert completed["task_results"]["before"] == before
    assert len(completed_calls) == 1


def test_the_route_that_continues_an_answered_form_follows_the_attempt_as_its_request(harness, monkeypatch):
    """The whole route: the answered form is claimed, its run continues and its request follows it."""
    state = importlib.import_module("functions_action_credential_state")
    owner = importlib.import_module("functions_user_input")
    waiting, item_id, completed_calls = wait_for_an_answer(harness, monkeypatch)
    before = deepcopy(waiting["task_results"]["before"])
    item = owner.read_request("owner", item_id)
    state.replace("owner", item, {"status": "answered", "submission_id": "answer-once"}, item["_etag"])

    routes = importlib.import_module("route_backend_user_input")
    orchestration_routes = importlib.import_module("route_backend_orchestration")
    monkeypatch.setattr(routes, "get_current_user_id", lambda: "owner")
    monkeypatch.setattr(routes, "login_required", lambda function: function)
    monkeypatch.setattr(routes, "user_required", lambda function: function)
    monkeypatch.setattr(routes, "close_person_wait_alerts", lambda **kwargs: 0)
    monkeypatch.setattr(orchestration_routes, "cosmos_conversations_container", harness.conversations)
    monkeypatch.setattr(orchestration_routes, "cosmos_messages_container", harness.messages)
    monkeypatch.setattr(importlib.import_module("functions_authentication"), "get_user_profile_image", lambda: None)
    app = Flask("answered-form")
    app.secret_key = "local-test-only"
    blueprint = Blueprint("answered-form", __name__)
    routes.register_route_backend_user_input(blueprint)
    app.register_blueprint(blueprint)
    client = app.test_client()
    with client.session_transaction() as browser:
        browser["user"] = {"oid": "owner", "roles": ["User"]}
        browser["action_credentials_csrf_token"] = "fixture-token"
    followed_by_its_request = record_followers(monkeypatch)

    response = client.post(
        f"/api/v2/user-input/{item_id}/continue", json={"submission_id": "answer-once"},
        headers={"X-CSRFToken": "fixture-token"},
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.mimetype == "text/event-stream" and response.get_data(as_text=True)
    followed_by_its_request()
    completed = harness.read()
    assert completed["status"] == "completed" and len(completed_calls) == 1
    assert completed["task_results"]["before"] == before
    assert owner.read_request("owner", item_id)["status"] == "completed"


def test_planner_question_projection_and_cancellation_keep_sdk_etags(harness, monkeypatch):
    runs = importlib.import_module("functions_orchestration_runs")
    container = QuestionContainer("conversation_id")
    monkeypatch.setattr(runs, "cosmos_orchestration_runs_container", container)
    question = harness.schema.normalize_elicitation({
        "message": "Which policy applies?",
        "requested_schema": {"properties": {"policy": {"type": "string"}}, "required": ["policy"]},
    }, "run-question")
    question.update(turn_id="turn-question")
    stored = runs.create_pending_elicitation(
        question, {"user_message": "PRIVATE_ORIGINAL", "seeds": {}},
        "owner", "conversation-1", "turn-question",
    )
    assert stored["_etag"]
    projected = runs.list_pending_questions("owner", "conversation-1")
    assert projected == [question]
    assert "PRIVATE_ORIGINAL" not in str(projected)
    runs.cancel_pending_question(
        "owner", "conversation-1", "turn-question", question["elicitation_id"], question["revision"],
    )
    cancelled = runs.get_pending_elicitation("owner", "conversation-1", "turn-question")
    assert cancelled["status"] == "completed" and cancelled["cancelled"]
    remaining = runs.list_pending_questions("owner", "conversation-1")
    assert remaining == []


def test_the_initialized_question_validator_says_where_a_specification_is_wrong(harness, monkeypatch):
    """0.261.495: the validator the application binds refused a faulty requested schema with one
    rule and no position, and a faulty choice hint as "unavailable". Both are faults in what the
    question's author wrote, so each now says where and is marked as correctable by that author."""
    owner = importlib.import_module("functions_user_input")
    monkeypatch.setattr(owner, "_services", owner._services)
    configure_real_credentials(harness, monkeypatch, manifest())
    normalize = owner.services().normalize_question

    def spec(properties, fields=None):
        return {
            "message": "PRIVATE_MESSAGE", "requested_schema": {"type": "object", "properties": properties},
            **({"ui_hints": {"fields": fields}} if fields else {}),
        }

    def refused(specification):
        with pytest.raises(owner.UserInputError) as failure:
            normalize(specification, "checkpoint")
        error = failure.value
        assert (error.code, error.status_code, error.in_specification) == ("input_invalid", 400, True)
        assert "PRIVATE" not in repr(error.detail).upper()
        return error.rule, error.detail

    accepted = normalize(spec({"audience": {"type": "string"}}, {"audience": {
        "input": "choices", "choices": ["Team", "Leadership"], "allow_custom": True,
    }}), "checkpoint")
    assert list(accepted["requested_schema"]["properties"]) == ["audience"]
    assert accepted["ui_hints"]["fields"]["audience"]["allow_custom"] is True

    assert refused(spec({
        "audience": {"type": "string"},
        "PRIVATE_ADDRESS": {"type": "object"},
        "PRIVATE_ROWS": {"type": "array", "items": {"type": "object"}},
    })) == ("requested_schema_invalid", {
        "schema_problem_count": 2, "first_schema_problem_rule": "field_type_unsupported",
        "requested_schema_kind": "object", "unread_name_count": 0,
        "read_names": ["message", "requested_schema", "ui_hints"],
        "schema_problems": [
            {"validation_rule": "field_type_unsupported", "field_index": 1,
             "allowed_values": ["string", "number", "integer", "boolean", "array"]},
            {"validation_rule": "array_items_not_primitive", "field_index": 2,
             "allowed_values": ["string", "number", "integer", "boolean"]},
        ],
    })
    # 0.261.500: a specification with no fields is told where the fields go and what it held
    # there instead, as kinds. The rule alone did not say which part to change.
    missing = {
        "validation_rule": "fields_missing", "argument_path": "requested_schema.properties",
        "expected_type": "object", "minimum_properties": 1,
    }
    names = {"read_names": ["message", "requested_schema", "ui_hints"]}
    assert refused({"message": "PRIVATE_MESSAGE"}) == ("requested_schema_invalid", {
        "schema_problem_count": 1, "first_schema_problem_rule": "fields_missing",
        "requested_schema_kind": "missing", "properties_kind": "missing", "unread_name_count": 0, **names,
        "schema_problems": [{**missing, "requested_schema_kind": "null", "properties_kind": "missing"}],
    })
    # The fields were written under a name the specification is not read by.
    assert refused({"message": "PRIVATE_MESSAGE", "PRIVATE_QUESTIONS": [{"PRIVATE_NAME": "x"}]}) == (
        "requested_schema_invalid", {
            "schema_problem_count": 1, "first_schema_problem_rule": "fields_missing",
            "requested_schema_kind": "missing", "properties_kind": "missing", "unread_name_count": 1, **names,
            "schema_problems": [{**missing, "requested_schema_kind": "null", "properties_kind": "missing"}],
        },
    )
    # A schema that declares an object and lists nothing in it.
    assert refused({"message": "PRIVATE_MESSAGE", "requested_schema": {"type": "object", "properties": {}}}) == (
        "requested_schema_invalid", {
            "schema_problem_count": 1, "first_schema_problem_rule": "fields_missing",
            "requested_schema_kind": "object", "properties_kind": "empty_object", "unread_name_count": 0, **names,
            "schema_problems": [{**missing, "requested_schema_kind": "object", "properties_kind": "empty_object"}],
        },
    )
    # A schema written as text inside the specification, and fields written as a list.
    assert refused({"requested_schema": "PRIVATE_TEXT"})[1]["requested_schema_kind"] == "string"
    assert refused({"requested_schema": {"properties": [{"PRIVATE_NAME": "x"}]}})[1]["properties_kind"] == "array"
    # A closed field that also allows a custom answer: the second declared field.
    assert refused(spec(
        {"audience": {"type": "string"}, "PRIVATE_FORMAT": {"type": "string", "enum": ["PRIVATE_A", "PRIVATE_B"]}},
        {"PRIVATE_FORMAT": {"input": "choices", "choices": ["PRIVATE_A", "PRIVATE_B"], "allow_custom": True}},
    )) == ("allow_custom_with_enum", {"field_index": 1})
    assert refused(spec(
        {"audience": {"type": "string"}},
        {"audience": {"input": "choices", "choices": ["PRIVATE_A", {"value": "PRIVATE_B", "PRIVATE_COLOUR": "red"}]}},
    )) == ("choice_property_unknown", {
        "choice_index": 1, "allowed_properties": ["value", "label", "description"],
        "extra_property_count": 1, "field_index": 0,
    })
