# test_guided_user_input.py
"""Functional tests for open questions and real local-agent pause/resume.

Version: 0.261.500
Implemented in: 0.261.411
A refused question logs its code, its rule and where it was raised: 0.261.495
A question offered, opened, refused or answered logs how its run stood: 0.261.495
A faulty specification goes back to the model that wrote it, with its rule and position: 0.261.495
Uses the installed SK loop and SDK-default Cosmos doubles, never a provider network.
"""

import asyncio
import importlib
import json
from types import SimpleNamespace

import pytest
from semantic_kernel import Kernel
from semantic_kernel.agents import ChatCompletionAgent
from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior
from semantic_kernel.contents import ChatMessageContent, FunctionCallContent
from semantic_kernel.functions import kernel_function

from test_support.app_stubs import stubbed_app_imports
from test_support.versioning import assert_app_version_at_least
from test_action_personal_credentials import CredentialContainer
from test_action_credentials_sk_continuation import continuation_services, runtime  # noqa: F401


def question_spec():
    return {
        "message": "Three details are needed to continue.",
        "requested_schema": {
            "type": "object",
            "properties": {
                "audience": {"type": "string", "title": "Who is this for?"},
                "focus": {"type": "array", "items": {"type": "string"}, "title": "What matters?"},
                "format": {"type": "string", "enum": ["brief", "full"], "title": "Which format?"},
            },
            "required": ["audience", "focus", "format"],
        },
        "ui_hints": {"fields": {
            "audience": {"input": "choices", "choices": ["Team", "Leadership"], "allow_custom": True},
            "focus": {"input": "choices", "choices": ["Risks", "Timeline"], "allow_custom": True},
        }},
    }


def test_open_suggestions_do_not_weaken_closed_enums():
    assert_app_version_at_least("0.261.411")
    with stubbed_app_imports():
        schema = importlib.import_module("functions_orchestration_schema")
        question = schema.normalize_elicitation(question_spec(), "test-run")
        response, errors = schema.validate_elicitation_response(question, {
            "action": "accept", "content": {"audience": "Partners", "focus": ["Risks", "Costs"], "format": "brief"},
        })
        assert not errors
        assert response["content"]["audience"] == "Partners"
        invalid, errors = schema.validate_elicitation_response(question, {
            "action": "accept", "content": {**response["content"], "format": "invented"},
        })
        assert invalid is None and errors
        question_specification = question_spec()
        question_specification["ui_hints"]["fields"]["format"] = {
            "input": "choices", "choices": ["brief"], "allow_custom": True,
        }
        with pytest.raises(schema.PlanValidationError):
            schema.normalize_elicitation(question_specification, "test-run")


@pytest.fixture
def input_runtime(runtime, continuation_services, monkeypatch):
    schema = importlib.import_module("functions_orchestration_schema")
    owner = importlib.import_module("functions_user_input")
    state = importlib.import_module("functions_action_credential_state")
    credentials = importlib.import_module("functions_action_credentials")
    continuation = importlib.import_module("functions_action_credential_continuation")
    stops = importlib.import_module("agent_interaction_contracts")
    store = CredentialContainer("user_id")
    monkeypatch.setattr(state, "_container", store)

    def authorize(user_id, conversation_id):
        if (user_id, conversation_id) != ("actor", "conversation"):
            raise PermissionError("Not this actor's conversation.")
        return {"id": conversation_id, "user_id": user_id}

    def unused(*args, **kwargs):
        raise AssertionError("Question handling must not access credentials.")

    monkeypatch.setattr(credentials, "_services", credentials.CredentialServices(
        current_user_id=lambda: "actor", authorize_conversation=authorize,
        resolve_manifest=unused, read_identity=unused, list_identities=unused,
        identity_supports_usage=unused, read_identity_auth=unused, create_identity=unused, update_identity=unused,
    ))

    def normalize_answer(question, response, context, user_id, conversation_id):
        authorize(user_id, conversation_id)
        normalized, errors = schema.validate_elicitation_response(question, response)
        if errors:
            raise owner.UserInputError("input_invalid", 400)
        return normalized, context if normalized["action"] == "accept" else {}

    monkeypatch.setattr(owner, "_services", owner.UserInputServices(
        lambda spec, checkpoint_id: schema.normalize_elicitation(spec, checkpoint_id),
        normalize_answer,
        importlib.import_module("functions_chat_content_checks").check_display_text,
    ))
    effects = []

    class Tickets:
        @kernel_function
        def lookup(self, ticket: str) -> str:
            effects.append(ticket)
            return "A retained result"

    def make_agent():
        kernel = Kernel()
        kernel.add_service(runtime.service)
        kernel.add_plugin(Tickets(), plugin_name="tickets")
        return kernel, ChatCompletionAgent(
            name="Reader", instructions="Use the answers to finish the task.", kernel=kernel,
            function_choice_behavior=FunctionChoiceBehavior.Auto(),
        )

    kernel, agent = make_agent()
    descriptor = {
        "mode": "chat", "checkpoint_id": "input-test-checkpoint", "user_input_enabled": True,
        "agent_reference": {"id": "reader"},
    }
    frame = runtime.contexts.AgentExecutionFrame(
        runtime.context.agent_execution_identity, {"id": "reader", "name": "Reader"},
        runtime.contexts.DelegationBudget(),
    )

    async def invoke():
        with runtime.contexts.agent_execution(frame), credentials.credential_continuation(descriptor):
            return await continuation.invoke_credential_agent(
                agent, None if descriptor.get("resume") else [ChatMessageContent(role="user", content="Prepare the brief.")],
            )

    def call(name, arguments, call_id):
        return ChatMessageContent(role="assistant", items=[
            FunctionCallContent(id=call_id, name=name, arguments=json.dumps(arguments)),
        ])

    runtime.replies = [
        call("tickets-lookup", {"ticket": "completed-before-question"}, "before"),
        call("UserInput-request_user_input", {"specification": json.dumps(question_spec())}, "question-call"),
        call("tickets-lookup", {"ticket": "after-answers"}, "after"),
    ]
    return SimpleNamespace(
        invoke=invoke, owner=owner, state=state, stop=stops.UserInputRequired, effects=effects,
        descriptor=descriptor, store=store, kernel=kernel, continuation=continuation,
        make_agent=make_agent, identity=runtime.context.agent_execution_identity, runtime=runtime,
    )


def test_real_sk_questions_resume_only_paused_calls(input_runtime):
    env = input_runtime
    with pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    assert env.effects == ["completed-before-question"]
    request_id = stopped.value.input_request["id"]
    checkpoint = env.state.read("actor", env.descriptor["checkpoint_id"])
    assert "completed-before-question" in checkpoint["value"]["root"]["history"]
    body = {
        "revision": 1, "submission_id": "answers-once",
        "response": {"action": "accept", "content": {
            "audience": "Partners", "focus": ["Risks", "Costs"], "format": "brief",
        }},
        "context": {},
    }
    saved = env.owner.answer_request("actor", request_id, body)
    repeated = env.owner.answer_request("actor", request_id, body)
    assert saved["_etag"] == repeated["_etag"]
    env.descriptor["resume"] = True
    result = asyncio.run(env.invoke())
    assert result is not None
    assert env.effects == ["completed-before-question", "after-answers"]
    repeated_result = asyncio.run(env.invoke())
    assert str(repeated_result) == str(result)
    assert env.effects == ["completed-before-question", "after-answers"]
    changed = {**body, "submission_id": "different"}
    with pytest.raises(env.owner.UserInputError):
        env.owner.answer_request("actor", request_id, changed)
    with pytest.raises(LookupError):
        env.owner.read_request("someone-else", request_id)


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_refusals_do_not_forward_drafted_answers(input_runtime, action):
    env = input_runtime
    with pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    request_id = stopped.value.input_request["id"]
    saved = env.owner.answer_request("actor", request_id, {
        "revision": 1, "submission_id": "refusal",
        "response": {"action": action, "content": {"audience": "DO NOT FORWARD"}},
        "context": {"audience": {"text": "DO NOT FORWARD"}},
    })
    assert saved["response"] == {"action": action, "content": {}}
    assert saved["answer_context"] == {}
    assert env.effects == ["completed-before-question"]


def test_noninteractive_agents_do_not_gain_the_tool(input_runtime):
    env = input_runtime
    env.descriptor["user_input_enabled"] = False
    asyncio.run(env.invoke())
    assert "UserInput" not in env.kernel.plugins


def test_workflow_execution_cannot_inherit_an_interactive_tool(input_runtime):
    env = input_runtime
    contexts = importlib.import_module("agent_execution_context")
    with contexts.workflow_identity_scope(env.identity):
        asyncio.run(env.invoke())
    assert "UserInput" not in env.kernel.plugins


def test_question_failure_cannot_be_interpreted_as_a_successful_tool_result(input_runtime, monkeypatch):
    env = input_runtime
    monkeypatch.setattr(env.owner, "_services", None)
    with pytest.raises(env.owner.UserInputError):
        asyncio.run(env.invoke())
    assert env.effects == ["completed-before-question"]


@pytest.mark.parametrize("case,code,rule,status", [
    ("services", "input_unavailable", "services_not_configured", 503),
    ("not_enabled", "input_not_interactive", "user_input_not_enabled", 409),
])
def test_a_refused_question_logs_which_condition_refused_it(input_runtime, monkeypatch, case, code, rule, status):
    """0.261.495: every refusal reads "This question could not be continued" and ended the
    agent's answer, and nothing recorded which condition it was."""
    env = input_runtime
    plugin = importlib.import_module("semantic_kernel_plugins.user_input_plugin")
    logged = []
    monkeypatch.setattr(plugin, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    private = "PRIVATE_QUESTION_TEXT"
    if case == "services":
        monkeypatch.setattr(env.owner, "_services", None)
    else:
        # The function is in the kernel, as an earlier interactive run would leave it; this run is not one.
        env.kernel.add_plugin(plugin.UserInputPlugin(), plugin_name="UserInput")
        env.descriptor["user_input_enabled"] = False
    with pytest.raises(env.owner.UserInputError) as failure:
        asyncio.run(env.invoke())
    assert (failure.value.code, failure.value.rule, failure.value.status_code) == (code, rule, status)
    refusal = "[USER_INPUT] An agent's question to the user could not be opened."
    (record,) = [details["extra"] for message, details in logged if message == refusal]
    assert (record["validation_code"], record["validation_rule"], record["status_code"]) == (code, rule, status)
    assert record["stage"] == "user_input_request" and record["tool_call_id_present"] is True
    # This runtime doubles the logging module, whose stand-in reports the error's type only;
    # the application's own also reports the file, function and line that raised it.
    assert record["error_type"] == "UserInputError"
    # How the run stood when the function was called: the rule says which state was missing,
    # these say whether the run ever had it.
    assert record["agent_execution_present"] is True and record["continuation_present"] is True
    assert (record["continuation_mode"], record["continuation_resumed"], record["agent_depth"]) == ("chat", False, 0)
    assert record["continuation_allows_questions"] is (case != "not_enabled")
    assert record["request_allows_questions"] is env.identity.supports_user_input
    # Neither condition is a fault in the specification, so nothing was returned to the model.
    assert record["specification_finding_count"] == 0
    assert not [message for message, _details in logged if message == RETURNED]
    # A run that may not ask is never offered the function; one that may is offered it once.
    offers = [details["extra"] for message, details in logged if message == OFFERED]
    assert len(offers) == (0 if case == "not_enabled" else 1)
    assert private not in json.dumps([details["extra"] for _message, details in logged])


def question_call(specification, call_id):
    return ChatMessageContent(role="assistant", items=[FunctionCallContent(
        id=call_id, name="UserInput-request_user_input", arguments=json.dumps({"specification": specification}),
    )])


PRIVATE_QUESTION = "PRIVATE_QUESTION_TEXT"
FAULTY_SPECIFICATIONS = {
    # The text is not JSON at its first character.
    "not_json": (PRIVATE_QUESTION, "specification_not_json", {
        "json_error_position": 0, "json_error_line": 1, "json_error_column": 1,
    }),
    "not_object": (json.dumps([PRIVATE_QUESTION]), "specification_not_object", {
        "expected_type": "object", "specification_kind": "array",
    }),
    "too_large": (json.dumps({"message": PRIVATE_QUESTION * 2000}), "specification_too_large", {
        "specification_bytes": len(json.dumps({"message": PRIVATE_QUESTION * 2000})), "schema_limit": 32768,
    }),
}


@pytest.mark.parametrize("case", sorted(FAULTY_SPECIFICATIONS))
def test_a_faulty_specification_goes_back_to_its_author_who_corrects_it(input_runtime, monkeypatch, case):
    """0.261.495: a specification its author could correct ended the agent's answer, as every
    refusal did. It is now the function's result: the rule and where, and that nothing opened."""
    env = input_runtime
    plugin = importlib.import_module("semantic_kernel_plugins.user_input_plugin")
    logged = []
    monkeypatch.setattr(plugin, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    specification, rule, located = FAULTY_SPECIFICATIONS[case]
    # The model's second reply is the faulty question; its third is the corrected one.
    env.runtime.replies[1:2] = [
        question_call(specification, "faulty-call"),
        question_call(json.dumps(question_spec()), "question-call"),
    ]
    with pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    # The corrected question opened, and the work done before it was not repeated.
    assert stopped.value.created is True and env.effects == ["completed-before-question"]
    finding = {
        "error_code": "input_invalid", "validation_rule": rule, **located,
        "question_opened": False, "findings_returned": 1, "finding_limit": plugin.SPECIFICATION_FINDING_LIMIT,
    }
    # What the model was sent before its corrected call: the finding, as the function's result.
    assert json.dumps({"finding": finding}) in env.runtime.requests[-1].replace('\\"', '"')
    (returned,) = [details for message, details in logged if message == RETURNED]
    record = returned["extra"]
    assert (record["validation_code"], record["validation_rule"]) == ("input_invalid", rule)
    assert {name: record[name] for name in located} == located
    assert (record["specification_finding_count"], record["specification_finding_limit"]) == (1, 2)
    assert record["tool_call_id_present"] is True and record["continuation_mode"] == "chat"
    # One question opened, none refused, and no record holds any of the question's text.
    assert len([message for message, _details in logged if message == OPENED]) == 1
    assert not [message for message, _details in logged if message == REFUSED]
    assert PRIVATE_QUESTION not in json.dumps([details["extra"] for _message, details in logged])


def test_a_specification_that_stays_faulty_is_refused_after_the_limit(input_runtime, monkeypatch):
    """The author is told a bounded number of times; the next faulty specification ends the
    answer, as every refusal does, and its record says how many findings went back first."""
    env = input_runtime
    plugin = importlib.import_module("semantic_kernel_plugins.user_input_plugin")
    logged = []
    monkeypatch.setattr(plugin, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    limit = plugin.SPECIFICATION_FINDING_LIMIT
    env.runtime.replies[1:2] = [
        question_call(PRIVATE_QUESTION, f"faulty-call-{index}") for index in range(limit + 1)
    ]
    with pytest.raises(env.owner.UserInputError) as failure:
        asyncio.run(env.invoke())
    assert (failure.value.code, failure.value.rule) == ("input_invalid", "specification_not_json")
    assert failure.value.in_specification is True
    returned = [details["extra"] for message, details in logged if message == RETURNED]
    assert [record["specification_finding_count"] for record in returned] == list(range(1, limit + 1))
    (refused,) = [details["extra"] for message, details in logged if message == REFUSED]
    assert (refused["validation_rule"], refused["specification_finding_count"]) == ("specification_not_json", limit)
    assert refused["json_error_position"] == 0
    # Nothing ran after the refusal, and no question was opened.
    assert env.effects == ["completed-before-question"]
    assert not [message for message, _details in logged if message == OPENED]


CHOICE_FIELD = {"type": "string"}
CLOSED_FIELD = {"type": "string", "enum": ["PRIVATE_A", "PRIVATE_B"]}


@pytest.mark.parametrize("rules,hint,message,rule,detail", [
    ({"type": "number"}, {"choices": ["PRIVATE_A"]},
     "Invalid choice question.", "choice_field_not_string", {"expected_type": "string"}),
    (CHOICE_FIELD, {"choices": ["PRIVATE_A"], "allow_custom": "yes"},
     "Invalid choice question.", "allow_custom_not_boolean", {"expected_type": "boolean"}),
    (CLOSED_FIELD, {"choices": ["PRIVATE_A", "PRIVATE_B"], "allow_custom": True},
     "Invalid choice question.", "allow_custom_with_enum", {}),
    (CHOICE_FIELD, {"choices": ["PRIVATE_A"], "allow_custom": False},
     "Invalid choice question.", "closed_choices_without_enum", {}),
    ({"type": "string", "enum": [7]}, {"choices": ["PRIVATE_A"]},
     "Invalid choice question.", "enum_value_not_string", {"expected_type": "string"}),
    (CHOICE_FIELD, {"choices": "PRIVATE_A"},
     "Invalid choice question.", "choices_not_a_list", {"expected_type": "array"}),
    (CHOICE_FIELD, {"choices": []},
     "Invalid choice question.", "choice_count_out_of_range", {"choice_count": 0, "schema_limit": 40}),
    ({"type": "array", "items": {"type": "string"}}, {"choices": ["PRIVATE_A"] * 41},
     "Invalid choice question.", "choice_count_out_of_range", {"choice_count": 41, "schema_limit": 40}),
    (CHOICE_FIELD, {"choices": ["PRIVATE_A", 3]},
     "Invalid question choice.", "choice_not_text_or_object", {"choice_index": 1}),
    (CHOICE_FIELD, {"choices": [{"value": "PRIVATE_A", "PRIVATE_COLOUR": "red", "PRIVATE_SIZE": 1}]},
     "Invalid question choice.", "choice_property_unknown",
     {"choice_index": 0, "allowed_properties": ["value", "label", "description"], "extra_property_count": 2}),
    (CHOICE_FIELD, {"choices": ["PRIVATE_A", {"value": "  "}]},
     "Invalid question choice.", "choice_value_invalid", {"choice_index": 1, "schema_limit": 500}),
    (CHOICE_FIELD, {"choices": [{"value": "PRIVATE_A", "label": "PRIVATE_L" * 30}]},
     "Invalid question choice.", "choice_label_invalid", {"choice_index": 0, "schema_limit": 200}),
    (CHOICE_FIELD, {"choices": [{"value": "PRIVATE_A", "description": 5}]},
     "Invalid question choice.", "choice_description_invalid", {"choice_index": 0, "schema_limit": 500}),
    (CHOICE_FIELD, {"choices": ["PRIVATE_A", "PRIVATE_B", " PRIVATE_A "]},
     "Invalid question choice.", "choice_value_duplicate", {"choice_index": 2}),
    (CLOSED_FIELD, {"choices": ["PRIVATE_A", "PRIVATE_C"]},
     "Invalid question choice.", "choice_value_not_in_enum", {"choice_index": 1}),
    (CLOSED_FIELD, {"choices": ["PRIVATE_A"]},
     "Closed question hints must preserve every offered value.", "closed_choices_not_all_offered",
     {"choice_count": 1, "enum_value_count": 2}),
])
def test_a_refused_choice_hint_names_its_rule_and_where(rules, hint, message, rule, detail):
    """0.261.495: sixteen conditions raised one of three sentences. Each now names its rule and
    its position, with none of the choices' own text, and the sentences are unchanged."""
    choices = importlib.import_module("elicitation_choices")
    with pytest.raises(ValueError) as refused:
        choices.normalize_choice_hint(rules, hint)
    assert type(refused.value) is choices.ChoiceHintError and str(refused.value) == message
    assert (refused.value.rule, refused.value.detail) == (rule, detail)
    assert "PRIVATE" not in json.dumps(refused.value.detail)


def test_accepted_choice_hints_are_normalized_as_before():
    choices = importlib.import_module("elicitation_choices")
    assert choices.normalize_choice_hint(CHOICE_FIELD, {"choices": [" Team ", {"value": "Leadership", "label": "Leaders"}]}) == {
        "input": "choices", "allow_custom": True, "choices": [
            {"value": "Team", "label": "Team", "description": ""},
            {"value": "Leadership", "label": "Leaders", "description": ""},
        ],
    }
    closed = {"type": "array", "items": {"type": "string", "enum": ["brief", "full"]}}
    assert choices.normalize_choice_hint(closed, {"choices": ["full", "brief"]}) == {
        "input": "choices", "allow_custom": False, "choices": [
            {"value": "full", "label": "full", "description": ""},
            {"value": "brief", "label": "brief", "description": ""},
        ],
    }


def test_a_question_schema_reports_each_departure_by_rule_and_position():
    """The restriction has one implementation. A person is shown its sentences, which are
    unchanged; the question's author is shown the rule and the field's position instead."""
    with stubbed_app_imports():
        schema = importlib.import_module("functions_orchestration_schema")
        requested = {"type": "object", "properties": {
            "audience": {"type": "string"},
            "PRIVATE_ADDRESS": {"type": "PRIVATE_OBJECT"},
            "PRIVATE_ROWS": {"type": "array", "items": {"type": "object"}},
            "PRIVATE_NOTE": "PRIVATE_TEXT",
        }}
        clean, problems = schema.elicitation_schema_problems(requested)
        assert list(clean["properties"]) == ["audience"]
        assert schema.validate_elicitation_schema(requested) == (clean, [
            "Field 'PRIVATE_ADDRESS' uses unsupported type 'private_object'.",
            "Field 'PRIVATE_ROWS' is an array of a non-primitive type.",
            "Field 'PRIVATE_NOTE' is not an object.",
        ])
        locations = schema.elicitation_problem_locations(problems)
        assert locations == [
            {"validation_rule": "field_type_unsupported", "field_index": 1,
             "allowed_values": ["string", "number", "integer", "boolean", "array"]},
            {"validation_rule": "array_items_not_primitive", "field_index": 2,
             "allowed_values": ["string", "number", "integer", "boolean"]},
            {"validation_rule": "field_not_object", "field_index": 3, "expected_type": "object"},
        ]
        assert "PRIVATE" not in json.dumps(locations).upper()
        assert len(schema.elicitation_problem_locations(problems * 5)) == 8
        assert schema.validate_elicitation_schema({"properties": {}}) == (None, ["The question set declared no fields."])
        assert schema.elicitation_problem_locations(schema.elicitation_schema_problems(None)[1]) == [{
            "validation_rule": "fields_missing", "argument_path": "requested_schema.properties",
            "expected_type": "object", "minimum_properties": 1,
            "requested_schema_kind": "null", "properties_kind": "missing",
        }]
        assert [schema.json_value_kind(value) for value in (None, True, 1, 1.5, "x", {}, {"a": 1}, [], object())] == [
            "null", "boolean", "number", "number", "string", "empty_object", "object", "array", "other",
        ]


RETURNED = "[USER_INPUT] A question's specification was returned to its author."
REFUSED = "[USER_INPUT] An agent's question to the user could not be opened."
OFFERED = "[USER_INPUT] The question function was offered to an agent."
OPENED = "[USER_INPUT] An agent's question to the user was opened."
ANSWERED = "[USER_INPUT] An agent received the answer to its question."


def test_a_question_logs_that_it_was_offered_opened_and_answered(input_runtime, monkeypatch):
    """0.261.495: a question that opened left no record, so "none opened" could only be read
    from nothing being there, and nothing said whether a kernel already held the function."""
    env = input_runtime
    plugin = importlib.import_module("semantic_kernel_plugins.user_input_plugin")
    logged = []
    monkeypatch.setattr(plugin, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))

    def records(message):
        return [details["extra"] for logged_message, details in logged if logged_message == message]

    with pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    # First invocation: the kernel is given the function, and the question is saved and opened.
    (offer,) = records(OFFERED)
    assert offer["stage"] == "user_input_offer"
    assert offer["function_already_present"] is False and offer["instructions_already_present"] is False
    assert (offer["continuation_mode"], offer["continuation_allows_questions"], offer["agent_depth"]) == ("chat", True, 0)
    (opened,) = records(OPENED)
    assert opened["stage"] == "user_input_request" and opened["request_saved"] is True
    assert opened["continuation_resumed"] is False and not records(ANSWERED)
    assert stopped.value.created is True

    # The same kernel invoked again, before any answer: it already holds the function, and the
    # question it reaches is the saved one.
    env.descriptor["resume"] = True
    with pytest.raises(env.stop) as stopped_again:
        asyncio.run(env.invoke())
    assert [offer["function_already_present"] for offer in records(OFFERED)] == [False, True]
    assert records(OFFERED)[1]["instructions_already_present"] is True
    assert [opened["request_saved"] for opened in records(OPENED)] == [True, False]
    assert records(OPENED)[1]["continuation_resumed"] is True and stopped_again.value.created is False

    env.owner.answer_request("actor", stopped.value.input_request["id"], {
        "revision": 1, "submission_id": "answers-once",
        "response": {"action": "accept", "content": {
            "audience": "PRIVATE_ANSWER_TEXT", "focus": ["Risks"], "format": "brief",
        }},
        "context": {},
    })
    asyncio.run(env.invoke())
    (answered,) = records(ANSWERED)
    assert answered["stage"] == "user_input_request" and answered["continuation_resumed"] is True
    assert len(records(OPENED)) == 2 and not records("[USER_INPUT] An agent's question to the user could not be opened.")
    # Every record is flags, counts and closed codes: no question, no answer, no raw identifier.
    for _message, details in logged:
        for key, value in details["extra"].items():
            assert (
                value is None or type(value) in (bool, int)
                or (key in {"stage", "continuation_mode"} and value in {"user_input_offer", "user_input_request", "chat"})
                or key.endswith("_hash")
            ), key
            assert value not in ("actor", "conversation", "PRIVATE_ANSWER_TEXT"), key
