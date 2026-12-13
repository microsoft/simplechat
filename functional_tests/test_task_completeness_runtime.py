# test_task_completeness_runtime.py
"""Real-module verification, correction, result eligibility and durable storage.

Version: 1.0.201
Implemented in: 0.261.382; 0.261.384; 0.261.416; 0.261.418
Same-route capability-aware JSON verification added in: 0.261.430
Responses transport timeout regression added in: 0.261.434
Incomplete-correction retention coverage added in: 0.261.445
Corrections reply as {"candidate": text}, and a retained final report the check leaves with
deliverable findings is delivered with its caveat: 1.0.51
The check waits out a provider limit within the shared wait budget: 1.0.128
The answer checked claim by claim, the only check, its calls answered by the claim check
stand-in; what the check made on the whole answer withheld is delivered with its note: 1.0.201
"""

import importlib
import json
import sys
from copy import copy, deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from azure.core import MatchConditions
from openai import (
    APIConnectionError, AuthenticationError, BadRequestError, PermissionDeniedError, RateLimitError,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))
from test_orchestration_harness_execution import harness, initialized_application  # noqa: F401
from test_orchestration_reason_render_pipeline import narrative_io  # noqa: F401
from functions_task_completeness import UNMET_NOTE_HEADING
from test_support.claim_check_stand_in import call_stage, reply_to_completion
from test_support.orchestration_harness_execution import (
    CompletionClient, compose_step, decoded_frames, input_binding, render_step,
)

# A reply that is not a report of the check's call: asked again once, then the check is unavailable.
NOT_A_REPORT = "Not a report"
# What a workflow task's tool returned, which the claim check reads as the evidence its claims rest on.
FACTS = {"status": "Evaluation", "proposal_due": "2027-02-15", "response_days": 15}


def with_evidence(result, facts=FACTS):
    """A workflow task's result with the tool result its answer was written from."""
    return {**result, "agent_citations": [{
        "function_result": facts, "_verification_evidence": facts, "evidence_truncated": False, "success": True,
    }]}


def supported_only(*texts):
    """A claim verdict for the stand-in: a claim is supported only when its text is one of ``texts``."""
    return lambda claim: "supports" if claim["text"] in texts else "silent"


def checks_then(replies, *, first_verdict="silent"):
    """A workflow model: the check's calls answered by the stand-in, the first check finding no
    support for any claim (``first_verdict``) and every later one supporting each, and every
    other call answered from ``replies`` in order. Returns the completion and its calls."""
    replies, calls, evidence = iter(replies), [], []

    def completion(**kwargs):
        calls.append(kwargs)
        stage = call_stage(kwargs)
        if stage == "completeness_claim_evidence":
            evidence.append(kwargs)
        content = reply_to_completion(
            kwargs, verdict=first_verdict if len(evidence) <= 1 else "supports",
        ) if stage else next(replies)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=None)

    return completion, calls


def responses_messages(body):
    """A Responses API request's input as chat messages, for the stand-in."""
    messages = []
    for entry in body.get("input") or ():
        content = entry.get("content")
        if isinstance(content, list):
            content = "".join(part.get("text") or "" for part in content if isinstance(part, dict))
        messages.append({"role": entry.get("role"), "content": content})
    if body.get("instructions"):
        messages.insert(0, {"role": "system", "content": body["instructions"]})
    return messages


def corrected(text):
    """A correction's reply: the corrected answer as the value of its one key (from 1.0.51)."""
    return json.dumps({"candidate": text})


def sourced(step):
    """An answer step written from its sources only: a claim nothing supports is a finding."""
    step["arguments"]["knowledge_basis"] = "sources"
    return step


def stored_steps(harness):
    return harness.run_store.list_run_steps(harness.run_id, "owner", "conversation-1")


@pytest.mark.parametrize("native_json", [True, False])
@pytest.mark.parametrize("malformed", [True, False])
def test_real_workflow_verifier_selects_supported_json_without_replaying_producer(
    initialized_application, monkeypatch, native_json, malformed,
):
    from model_endpoint_clients import bind_model_endpoint_request_policy

    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    calls = []

    def completion(**kwargs):
        calls.append(kwargs)
        content = NOT_A_REPORT if malformed else reply_to_completion(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))
    route = {
        "request_model": "claude",
        "operation_url": "https://offline.invalid/shared-foundry;rev=2/anthropic",
        "capabilities": {"processesText": True, "generatesText": True, "structuredOutput": native_json},
    }
    bind_model_endpoint_request_policy(client, route)
    monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "claude", "anthropic"))
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    monkeypatch.setattr(runner, "_execute_workflow_dispatch", lambda *args, **kwargs: pytest.fail("Do not replay the producer"))
    workflow = {"id": "wf", "user_id": "owner", "definition_version": 2}
    task = {"id": "task", "type": "instructions", "instructions": "Include the evaluation facts.", "output_contract": {"kind": "text"}}
    result = with_evidence({"reply": "Evaluation: proposal deadline and response days retained."})
    envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
    updated, checked = runner._check_workflow_completeness(
        result, envelope, workflow=workflow, task=task, settings={},
        run_id="run", durable=None, unit_key="task",
    )
    assert updated["reply"] == result["reply"]
    if malformed:
        assert checked["task_completeness"]["status"] == "verification_unavailable"
        # The first call of the check and its one repair.
        assert len(calls) == 2
    else:
        assert checked["task_completeness"]["status"] == "complete"
        # Claim by claim (from 1.0.201): the requested items, the labels and the evidence.
        assert [call_stage(call) for call in calls] == [
            "completeness_claim_items", "completeness_claim_labels", "completeness_claim_evidence",
        ]
    assert all(call["model"] == "claude" and "tools" not in call for call in calls)
    assert all(("response_format" in call) is native_json for call in calls)
    assert client._simplechat_route_policy["operation_url"] == route["operation_url"]


@pytest.mark.parametrize("valid_report", [True, False])
def test_workflow_responses_review_preserves_route_timeout_and_closed_schema(
    initialized_application, monkeypatch, valid_report,
):
    runner = importlib.import_module("functions_workflow_runner")
    runtime = importlib.import_module("functions_model_endpoint_runtime")
    urls = importlib.import_module("functions_model_endpoint_urls")
    results = importlib.import_module("functions_workflow_results")
    model = {
        "id": "model", "modelName": "gpt-6.1-terra", "catalogModelId": "gpt-6.1-terra",
        "api_type": "azure_openai_v1", "inference_api": "responses",
    }
    endpoint = {
        "id": "gateway", "name": "Fixture Gateway", "provider": "custom", "routing_schema_version": 2,
        "connection": {"endpoint": "https://offline.invalid/shared-foundry;rev=2"},
        "auth": {"type": "api_key", "api_key": "offline", "api_key_header": "Ocp-Apim-Subscription-Key"},
        "models": [model],
    }
    route = urls.resolve_model_endpoint_route(endpoint, model)
    workflow = {"id": "wf", "user_id": "owner", "model_endpoint_id": "gateway", "model_id": "model"}
    task = {
        "id": "task", "type": "instructions", "instructions": "Include the evaluation facts.",
        "output_contract": {"kind": "text"},
    }
    answer = "Evaluation: proposal deadline and response days retained."
    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append((request, body))
        schema_format = (body.get("text") or {}).get("format") or {}
        content = answer if len(requests) == 1 else (
            reply_to_completion({"messages": responses_messages(body), "response_format": {
                "type": "json_schema", "json_schema": {
                    "name": schema_format.get("name"), "schema": schema_format.get("schema"),
                },
            }}) if valid_report else NOT_A_REPORT
        )
        return httpx.Response(200, json={
            "id": f"response-{len(requests)}", "object": "response", "created_at": 1,
            "model": model["modelName"], "status": "completed", "usage": None,
            "output": [{
                "type": "message", "id": "answer", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": content, "annotations": []}],
            }],
        })

    def read_authorized_route(settings, selection, *, authorize):
        assert authorize is True
        assert (selection["endpoint_id"], selection["model_id"], selection["user_id"]) == ("gateway", "model", "owner")
        return {**endpoint, "_resolved_route": route}

    monkeypatch.setattr(runner, "ensure_governance_access", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "resolve_model_endpoint_from_context", read_authorized_route)
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    monkeypatch.setattr(runner, "_execute_workflow_dispatch", lambda *args, **kwargs: pytest.fail("Do not replay the producer"))
    monkeypatch.setattr(runtime, "validate_custom_model_endpoint_url", lambda value, **kwargs: value)
    settings = {"model_endpoints": [endpoint]}
    with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
        monkeypatch.setattr(runtime, "build_custom_openai_sync_http_client", lambda **kwargs: transport)
        with runner.workflow_context_budget_scope(workflow):
            client, deployment, _ = runner._resolve_model_workflow_client(workflow, settings)
            produced = client.chat.completions.create(
                model=deployment, messages=[{"role": "user", "content": task["instructions"]}],
            )
        result = with_evidence({"reply": produced.choices[0].message.content})
        envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
        updated, checked = runner._check_workflow_completeness(
            result, envelope, workflow=workflow, task=task, settings=settings,
            run_id="run", durable=None, unit_key="task",
        )

    assert updated["reply"] == answer
    expected_status = "complete" if valid_report else "verification_unavailable"
    assert checked["task_completeness"]["status"] == expected_status
    # The answer, then the check claim by claim (from 1.0.201): three calls, or one that is not a
    # report and its one repair.
    assert len(requests) == (4 if valid_report else 3)
    assert all(
        req.url.path == "/shared-foundry;rev=2/openai/v1/responses"
        and not req.url.query and body["model"] == model["modelName"]
        and body["store"] is False and "tools" not in body and "timeout" not in body
        for req, body in requests
    )
    for request, body in requests[1:]:
        assert request.extensions["timeout"]["read"] == 120
        assert body["text"]["format"]["type"] == "json_schema"
        assert body["text"]["format"]["strict"] is True
    assert workflow["context_budget"]["model_protocol"] == "responses"


def model_response(content, finish_reason):
    return SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3, total_tokens=10),
        choices=[SimpleNamespace(
            finish_reason=finish_reason,
            message=SimpleNamespace(content=content, refusal=None),
        )],
    )


def test_default_on_composition_corrects_twice_with_persisted_final_assessment(harness):
    harness.settings.pop("enable_chat_orchestration_completeness_check")
    final = "Evaluation, 15 days, due 2027-02-15"
    # Only the last answer's claim is supported, so the check asks for two corrections.
    harness.claim_verdict = supported_only(final)
    harness.create([sourced(compose_step())], replies=[
        "Evaluation", corrected("Evaluation, 15 days"), corrected(final),
    ], final_response=input_binding("prepare", "answer"))
    execution = harness.prepare()
    execution.execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    rows = stored_steps(harness)
    assert rows[0]["task_completeness"]["corrections"] == 2
    assert rows[0]["task_completeness"]["checks"] == 3
    assert len(harness.model_calls) == 3
    read_store = harness.recovery.checkpoint_store(
        saved, lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1"),
    )
    checkpoint = read_store.load_completeness(
        "prepare", binding=execution.context.completeness_binding,
    )
    assert checkpoint["status"] == "complete"
    assert checkpoint["candidate"] == final
    assert checkpoint["original"] == "Evaluation"
    count, checked = len(harness.model_calls), len(harness.claim_calls)
    harness.read()
    stored_steps(harness)
    assert (len(harness.model_calls), len(harness.claim_calls)) == (count, checked)


def test_exhaustion_delivers_the_answer_with_what_the_check_left(harness):
    """Until 1.0.201 the check made on the whole answer failed the step once its corrections were
    spent, and the file step was skipped. The claim check withholds nothing but a broken format or
    a check that could not finish: the answer is delivered with its note, and the file is made."""
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    harness.claim_verdict = "silent"
    harness.create([sourced(compose_step()), render_step("save", "md")], replies=[
        "Evaluation", corrected("Evaluation first"), corrected("Evaluation final"),
    ], final_response=input_binding("prepare", "answer"))
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    rows = stored_steps(harness)
    report = rows[0]["task_completeness"]
    assert (report["status"], report["corrections"], report["delivered_with_gaps"]) == ("incomplete", 2, True)
    assert rows[1]["status"] == "completed"
    assert len(harness.model_calls) == 3


def test_truncated_correction_does_not_replace_the_retained_candidate(harness):
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    harness.settings["chat_orchestration_completeness_max_corrections"] = 1
    harness.claim_verdict = "silent"
    harness.create(
        [sourced(compose_step()), render_step("save", "md")],
        replies=[
            model_response("Evaluation", "stop"),
            model_response("Evaluation, incomplete ", "length"),
        ],
        final_response=input_binding("prepare", "answer"),
    )
    execution = harness.prepare()
    execution.execute()
    saved = harness.read()
    # The cut reply is not an answer: the retained one is kept, and under the claim check it is
    # delivered with what the check left (until 1.0.201 the step failed and its file was skipped).
    assert saved["status"] == "completed", saved.get("failure")
    rows = stored_steps(harness)
    assert rows[0]["status"] == "completed" and rows[0]["task_completeness"]["delivered_with_gaps"] is True
    assert rows[1]["status"] == "completed"
    assert len(harness.model_calls) == 2
    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith("Evaluation") and "incomplete" not in content.split("\n")[0]
    read_store = harness.recovery.checkpoint_store(
        saved, lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1"),
    )
    checkpoint = read_store.load_completeness(
        "prepare", binding=execution.context.completeness_binding,
    )
    assert checkpoint["candidate"] == "Evaluation"


def test_unavailable_checker_never_publishes_success(harness):
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    harness.create([compose_step()], replies=["Evaluation"], claim_replies=[NOT_A_REPORT, NOT_A_REPORT])
    harness.prepare().execute()
    assert harness.read()["status"] == "failed"
    assert stored_steps(harness)[0]["failure"]["code"] == "completeness_unavailable"
    # The answer, then the check's first call and its one repair.
    assert len(harness.model_calls) == 1 and len(harness.claim_calls) == 2


SOURCE_MESSAGE = (
    "Please rewrite this as a polished note: Our project demonstration went really well. "
    "Alex asked whether the service was already deployed. It is deployed, and the team "
    "was pleased with the reception."
)
PREPARED_DRAFT = (
    "Our project demonstration went exceptionally well. Alex asked whether the service "
    "was already deployed, and we confirmed that it is. The team was delighted with the reception."
)


def create_context_draft(harness, replies, *, review="auto", intent="transform_supplied_text", check=()):
    """The draft step of a request that supplies its own text. ``check`` replaces the check's
    first replies; the stand-in answers the rest."""
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    harness.turn["content"] = SOURCE_MESSAGE
    current = harness.messages.read_item(harness.turn["id"], harness.turn["conversation_id"])
    harness.messages.replace_item(
        harness.turn["id"], harness.turn, etag=current["_etag"], match_condition=MatchConditions.IfNotModified,
    )
    step = compose_step()
    step["arguments"].update(
        instruction="Rewrite the user's account as a polished note without adding facts.",
        response_policy="available_information", semantic_review=review,
    )
    if intent is not None:
        step["arguments"]["content_intent"] = intent
    harness.create([step], replies=replies, final_response=input_binding("prepare", "answer"), claim_replies=check)
    return step


@pytest.mark.parametrize("checker_reply", ["Not JSON", '{"items":{"personalized_check":{}}}'])
def test_real_context_only_auto_delivers_retained_draft_after_checker_error(harness, checker_reply):
    create_context_draft(harness, [PREPARED_DRAFT], check=[checker_reply, checker_reply])
    execution = harness.prepare()
    frames = execution.execute()
    saved = harness.read()
    rows = stored_steps(harness)
    messages = harness.assistant_messages()
    assert saved["status"] == "completed", saved.get("failure")
    final = decoded_frames(frames)[-1]
    assert final["full_content"] == messages[-1]["content"] == PREPARED_DRAFT
    assert len(harness.model_calls) == 1 and harness.replies == []
    checked = rows[0]["task_completeness"]
    assert checked["status"] == "complete" and checked["deterministic_status"] == "passed"
    assert checked["semantic_enabled"] is True and checked["stages"][-1]["status"] == "skipped"
    assert checked["evidence_basis"] == "user_message" and checked["corrections"] == 0
    assert checked["semantic_skip_reason"].startswith("completeness_")
    # The check's first call lists what the person's own message asks for.
    first = harness.claim_calls[0]
    assert call_stage(first) == "completeness_claim_items"
    assert first["response_format"]["json_schema"]["name"] == "requested_items"
    assert "Please rewrite this as a polished note" in json.loads(first["messages"][-1]["content"])["request"]
    read_store = harness.recovery.checkpoint_store(
        saved, lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1"),
    )
    checkpoint = read_store.load_completeness("prepare", binding=execution.context.completeness_binding)
    assert checkpoint["candidate"] == PREPARED_DRAFT and checkpoint["original"] == PREPARED_DRAFT
    assert checkpoint["semantic_status"] == "skipped"
    calls = (len(harness.model_calls), len(harness.claim_calls))
    reloaded = harness.read()
    rows_after_reload = stored_steps(harness)
    assert reloaded["status"] == "completed" and rows_after_reload[0]["task_completeness"] == checked
    assert (len(harness.model_calls), len(harness.claim_calls)) == calls


def rate_limited():
    return RateLimitError("Unavailable", response=httpx.Response(
        429, request=httpx.Request("POST", "https://offline.invalid"),
    ), body=None)


@pytest.mark.parametrize("checker_reply", [
    "", APIConnectionError(request=httpx.Request("POST", "https://offline.invalid")),
])
def test_a_check_its_model_cannot_answer_leaves_the_draft_for_a_retry(harness, checker_reply):
    """An empty reply or a lost connection is not a report the check could repair.

    Under the check made on the whole answer, until 1.0.201, either skipped the check of a
    supplied-text draft, which was delivered. The claim check's calls fail as every model call
    does, so the step waits for a retry with the draft saved (as for chat since the claim check
    became the default).
    """
    create_context_draft(harness, [PREPARED_DRAFT], check=[checker_reply, checker_reply])
    harness.prepare().execute()
    saved = harness.read()
    rows = stored_steps(harness)
    assert saved["status"] == "failed"
    assert rows[0]["failure"]["code"] == "completeness_unavailable"
    assert all(message.get("content") != PREPARED_DRAFT for message in harness.assistant_messages())
    assert len(harness.model_calls) == 1


def test_real_context_only_check_waits_out_a_limit_before_it_ends(harness, monkeypatch):
    # The check waits for a limit like every model call (from 1.0.128; before, the first 429
    # skipped it): a minute per limit while the waits fit in the budget. A limit that outlasts
    # the budget ends the check as unavailable; until 1.0.201 the check made on the whole answer
    # was skipped then, and the retained draft delivered.
    waits = []
    monkeypatch.setattr(
        "functions_provider_conditions._wait_unless_cancelled",
        lambda seconds, cancel_requested, **_: waits.append(seconds) or True,
    )
    create_context_draft(harness, [PREPARED_DRAFT], check=[rate_limited(), rate_limited(), rate_limited(), rate_limited()])
    harness.prepare().execute()
    saved = harness.read()
    rows = stored_steps(harness)
    assert saved["status"] == "failed"
    assert rows[0]["failure"]["code"] == "completeness_unavailable"
    assert waits == [60, 60, 60] and len(harness.model_calls) == 1 and harness.replies == []
    assert len(harness.claim_calls) == 4


def test_real_context_only_check_runs_after_a_limit_clears(harness, monkeypatch):
    waits = []
    monkeypatch.setattr(
        "functions_provider_conditions._wait_unless_cancelled",
        lambda seconds, cancel_requested, **_: waits.append(seconds) or True,
    )
    create_context_draft(harness, [PREPARED_DRAFT], check=[rate_limited()])
    harness.prepare().execute()
    saved = harness.read()
    checked = stored_steps(harness)[0]["task_completeness"]
    assert saved["status"] == "completed", saved.get("failure")
    assert waits == [60] and len(harness.model_calls) == 1 and harness.replies == []
    assert checked["status"] == "complete" and checked["stages"][-1]["status"] != "skipped"
    assert "semantic_skip_reason" not in checked
    # The call the limit met is made again as it was.
    assert harness.claim_calls[0]["messages"] == harness.claim_calls[1]["messages"]


@pytest.mark.parametrize("review,intent", [
    ("on", "transform_supplied_text"), ("auto", None), ("auto", "substantive"),
])
def test_on_or_unproven_context_tasks_keep_the_review_failure_gate(harness, review, intent):
    create_context_draft(harness, [PREPARED_DRAFT], review=review, intent=intent, check=["Not JSON", "Not JSON"])
    harness.prepare().execute()
    saved = harness.read()
    rows = stored_steps(harness)
    assert saved["status"] == "failed" and len(harness.model_calls) == 1
    assert rows[0]["failure"]["code"] == "completeness_unavailable"
    assert "semantic_skip_reason" not in rows[0]["task_completeness"]


def response_format_rejected():
    return BadRequestError("Unsupported response format.", response=httpx.Response(
        400, request=httpx.Request("POST", "https://offline.invalid"),
    ), body={"error": {"param": "response_format", "code": "unsupported_parameter"}})


def test_schema_rejection_uses_same_closed_review_in_json_compatibility_mode(harness):
    create_context_draft(harness, [PREPARED_DRAFT], check=[response_format_rejected()])
    harness.prepare().execute()
    saved = harness.read()
    rows = stored_steps(harness)
    assert saved["status"] == "completed" and len(harness.model_calls) == 1
    first, again = harness.claim_calls[:2]
    assert first["response_format"]["type"] == "json_schema"
    assert again["response_format"] == {"type": "json_object"}
    assert first["messages"] == again["messages"]
    assert rows[0]["task_completeness"]["stages"][-1]["status"] == "completed"
    assert "semantic_skip_reason" not in rows[0]["task_completeness"]


def test_two_format_rejections_use_bounded_prompt_only_compatibility(harness):
    create_context_draft(harness, [PREPARED_DRAFT], check=[response_format_rejected(), response_format_rejected()])
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "completed" and len(harness.model_calls) == 1
    first, _again, plain = harness.claim_calls[:3]
    assert "response_format" not in plain
    assert plain["messages"] == first["messages"]


@pytest.mark.parametrize("error_type,status", [
    (BadRequestError, 400), (AuthenticationError, 401), (PermissionDeniedError, 403),
])
def test_unrelated_provider_rejections_neither_downgrade_format_nor_skip_review(harness, error_type, status):
    failure = error_type("Request rejected.", response=httpx.Response(
        status, request=httpx.Request("POST", "https://offline.invalid"),
    ), body={"error": {"param": "messages", "code": "invalid_request"}})
    create_context_draft(harness, [PREPARED_DRAFT], check=[failure])
    harness.prepare().execute()
    saved = harness.read()
    rows = stored_steps(harness)
    assert saved["status"] == "failed" and len(harness.model_calls) == 1
    assert "semantic_skip_reason" not in rows[0]["task_completeness"]


@pytest.mark.parametrize("filtered", [True, False])
def test_checker_refusal_and_content_filter_are_not_optional_outages(harness, monkeypatch, filtered):
    original = CompletionClient.create

    def create(client, **kwargs):
        if call_stage(kwargs):
            client.environment.claim_calls.append(deepcopy(kwargs))
            return SimpleNamespace(usage=None, choices=[SimpleNamespace(
                finish_reason="content_filter" if filtered else "stop",
                message=SimpleNamespace(content="", refusal=None if filtered else "Refused"),
            )])
        return original(client, **kwargs)

    monkeypatch.setattr(CompletionClient, "create", create)
    create_context_draft(harness, [PREPARED_DRAFT])
    harness.prepare().execute()
    saved = harness.read()
    rows = stored_steps(harness)
    assert saved["status"] == "failed" and len(harness.model_calls) == 1 and len(harness.claim_calls) == 1
    assert "semantic_skip_reason" not in rows[0]["task_completeness"]


def test_source_authority_loss_during_checker_outage_still_blocks_delivery(harness):
    def unavailable_after_access_loss():
        current = harness.conversations.read_item(harness.conversation["id"], harness.conversation["id"])
        harness.conversations.replace_item(
            harness.conversation["id"], {**harness.conversation, "user_id": "another-owner"},
            etag=current["_etag"], match_condition=MatchConditions.IfNotModified,
        )
        return APIConnectionError(request=httpx.Request("POST", "https://offline.invalid"))

    create_context_draft(harness, [PREPARED_DRAFT], check=[unavailable_after_access_loss])
    execution = harness.prepare()
    execution.execute()
    saved = harness.read()
    messages = harness.assistant_messages()
    assert saved["status"] != "completed" and messages == [] and len(harness.model_calls) == 1
    assert execution.lease.stopped.is_set()


@pytest.mark.parametrize("masked", [False, True])
def test_user_message_changed_during_checker_outage_cannot_complete_optional_recovery(harness, masked):
    def unavailable_after_source_change():
        current = harness.messages.read_item(harness.turn["id"], harness.turn["conversation_id"])
        changed = (
            {**current, "metadata": {**(current.get("metadata") or {}), "masked": True}}
            if masked else {**current, "content": "A different request replaced the original message."}
        )
        harness.messages.replace_item(
            harness.turn["id"], changed, etag=current["_etag"], match_condition=MatchConditions.IfNotModified,
        )
        return APIConnectionError(request=httpx.Request("POST", "https://offline.invalid"))

    create_context_draft(harness, [PREPARED_DRAFT], check=[unavailable_after_source_change])
    execution = harness.prepare()
    execution.execute()
    saved = harness.read()
    rows = stored_steps(harness)
    messages = harness.assistant_messages()
    assert saved["status"] != "completed" and len(harness.model_calls) == 1
    assert all(message.get("content") != PREPARED_DRAFT for message in messages)
    assert all(row.get("task_completeness", {}).get("status") != "complete" for row in rows)
    assert execution.lease.stopped.is_set()


def test_context_intent_cannot_bypass_required_structured_output(harness):
    harness.settings["chat_orchestration_completeness_max_corrections"] = 0
    step = compose_step()
    step["arguments"].update(
        response_policy="available_information", content_intent="draft_supplied_text",
    )
    step["outputs"] = [{
        "name": "answer", "kind": "structured-v1",
        "schema": {"type": "object", "properties": {"total": {"type": "number"}}, "required": ["total"]},
    }]
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    with pytest.raises(harness.schema.PlanValidationError, match="require narrative outputs"):
        harness.create([step])
    step["arguments"]["response_policy"] = "complete_inputs"
    harness.create([step], replies=['{"answer":{"total":"12"}}'])
    harness.prepare().execute()
    saved = harness.read()
    rows = stored_steps(harness)
    assert saved["status"] == "failed" and len(harness.model_calls) == 1
    assert rows[0]["failure"]["code"] == "completeness_incomplete"
    assert rows[0]["task_completeness"]["deterministic_status"] == "failed"


@pytest.mark.parametrize("intent", ["unknown", True, None])
def test_content_intent_is_a_validated_plan_argument(harness, intent):
    step = compose_step()
    step["arguments"]["content_intent"] = intent
    with pytest.raises(harness.schema.PlanValidationError):
        harness.create([step])


@pytest.mark.parametrize("checkpoint_missing", [False, True])
def test_explicit_retry_rechecks_retained_candidate_without_regeneration(harness, checkpoint_missing):
    """A check that could not finish leaves the answer for a retry that checks it again.

    Until 1.0.201 a check whose corrections were spent failed the step as well; the claim check
    delivers that answer with its note, so only a check that could not finish is retried.
    """
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    harness.create([compose_step()], replies=["Evaluation"], claim_replies=[NOT_A_REPORT, NOT_A_REPORT])
    execution = harness.prepare()
    execution.execute()
    original = harness.read()
    assert harness.recovery.recovery_projection(original)["retry_scope"] == "check"
    authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")

    def validate(source):
        probe = copy(execution.context)
        probe.result_service = harness.services().results
        return harness.recovery.validate_resume(
            source, probe, harness.settings, authorize, source_run_id=source["id"],
        )

    child = harness.recovery.prepare_retry(
        original["id"], "owner", {
            "conversation_id": "conversation-1", "expected_version": original["recovery_version"],
            "submission_id": "explicit-check-retry",
        }, authorize=authorize, validate=validate, message_container=harness.messages,
    )
    harness.run_id = child["id"]
    assert child["retry_scope"] == "check"
    harness.replies, harness.claim_replies = [], []
    checked_before = len(harness.claim_calls)
    if checkpoint_missing:
        harness.monkeypatch.setattr(type(execution.context.completeness_store), "load_completeness", lambda *args, **kwargs: None)
    harness.prepare().execute()
    if checkpoint_missing:
        assert harness.read()["status"] == "failed"
        assert len(harness.model_calls) == 1
        return
    assert harness.read()["status"] == "completed", harness.read().get("failure")
    # The retained answer is checked again; nothing writes it again.
    assert len(harness.model_calls) == 1 and len(harness.claim_calls) > checked_before
    labels = next(
        json.loads(call["messages"][-1]["content"]) for call in harness.claim_calls[checked_before:]
        if call_stage(call) == "completeness_claim_labels"
    )
    assert "Evaluation" in labels["answer"]
    assert stored_steps(harness)[0]["task_completeness"]["corrections"] == 0


def test_semantic_review_off_preserves_mandatory_schema_correction(harness):
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    step = compose_step()
    step["arguments"]["semantic_review"] = "off"
    step["outputs"] = [{
        "name": "answer", "kind": "structured-v1",
        "schema": {"type": "object", "properties": {"total": {"type": "number"}}, "required": ["total"]},
    }]
    harness.create([step], replies=['{"answer":{"total":"12"}}', '{"answer":{"total":12}}'])
    execution = harness.prepare()
    execution.execute()
    assert harness.read()["status"] == "completed", harness.read().get("failure")
    assert len(harness.model_calls) == 2
    feedback = json.loads(harness.model_calls[1]["messages"][-1]["content"])
    assert '"path": ["total"]' in feedback["deficiencies"][0]
    assert '"expected": "number"' in feedback["deficiencies"][0]
    report_value = stored_steps(harness)[0]["task_completeness"]
    assert report_value["deterministic_status"] == "passed" and report_value["semantic_enabled"] is False
    assert report_value["stages"][-1]["status"] == "skipped"


@pytest.mark.parametrize("initial", ["Not JSON"])
def test_workflow_repairs_authoritative_open_json_without_reinvoking_agent(initialized_application, monkeypatch, initial):
    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    corrected = {"status": "Evaluation", "proposal_due": "2027-02-15", "response_days": 15}
    # JSON that is not the result is corrected before any check, then checked claim by claim.
    # (Until 1.0.201 a JSON result the whole-answer check found missing a field was corrected
    # from that finding too; the claim check corrects a result from its findings, as the text
    # correction below shows.)
    completion, calls = checks_then([json.dumps(corrected)], first_verdict="supports")
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))
    monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "gpt-4o", "aoai"))
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    workflow = {"id": "wf", "user_id": "owner", "definition_version": 2}
    task = {
        "id": "task", "type": "instructions",
        "instructions": "Include status, proposal deadline and response days.",
        "output_contract": {"kind": "json", "schema": {
            "type": "object", "properties": {"status": {"type": "string"}}, "required": ["status"],
        }},
    }
    result = {"reply": initial, "agent_citations": [{
        "function_result": corrected, "_verification_evidence": corrected,
        "evidence_truncated": False, "success": True,
    }]}
    envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
    progress = []
    updated, checked = runner._check_workflow_completeness(
        result, envelope, workflow=workflow, task=task, settings={}, run_id="run", durable=None, unit_key="task",
        progress=progress.append,
    )
    assert checked["outputs"]["json"]["value"] == corrected
    assert checked["task_completeness"]["status"] == "complete"
    assert json.loads(updated["reply"]) == corrected
    assert all("tools" not in call for call in calls)
    # One correction; every other call is the check's, which is the last.
    assert len([call for call in calls if not call_stage(call)]) == 1 and call_stage(calls[-1])
    assert progress[-1]["status"] == "complete"
    assert all("candidate" not in item and "original" not in item for item in progress)


@pytest.mark.parametrize("plain_replies", [0, 1, 2])
def test_workflow_text_correction_replies_with_the_candidate_object(initialized_application, monkeypatch, plain_replies):
    """A saved workflow's correction of a text result replies {"candidate": text} (from 1.0.51).

    A plain reply is asked for once more with the rule it broke; a second ends the correction
    and the task keeps the result it had. Before, the reply was used as it came, so one in the
    shape of its input, {"candidate": ...}, was saved as the task's result. From 1.0.201 the
    correction is asked for from the claim check's findings.
    """
    from functions_task_completeness import (
        CANDIDATE_REPLY_POLICY, CANDIDATE_REPLY_PROBLEM, CANDIDATE_RESPONSE_FORMAT,
    )

    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    facts = {"status": "Evaluation", "proposal_due": "2027-02-15", "response_days": 15}
    fixed = "Evaluation: the proposal is due 2027-02-15 and the response takes 15 days."
    answers = [fixed] * plain_replies
    if plain_replies < 2:
        answers.append(json.dumps({"candidate": fixed}))
    completion, calls = checks_then(answers)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))
    monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "gpt-4o", "aoai"))
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    workflow = {"id": "wf", "user_id": "owner", "definition_version": 2}
    task = {
        "id": "task", "type": "instructions",
        "instructions": "Include status, proposal deadline and response days.",
        "output_contract": {"kind": "text"},
    }
    result = {"reply": "Evaluation", "agent_citations": [{
        "function_result": facts, "_verification_evidence": facts,
        "evidence_truncated": False, "success": True,
    }]}
    envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
    updated, checked = runner._check_workflow_completeness(
        result, envelope, workflow=workflow, task=task, settings={}, run_id="run", durable=None, unit_key="task",
    )
    corrections = [call for call in calls if not call_stage(call)]
    assert len(corrections) == 1 + min(plain_replies, 1)
    for call in corrections:
        assert call["response_format"] == CANDIDATE_RESPONSE_FORMAT
        assert CANDIDATE_REPLY_POLICY in [message["content"] for message in call["messages"][:-1]]
    if plain_replies:
        assert corrections[1]["messages"][-2]["content"] == CANDIDATE_REPLY_PROBLEM
    if plain_replies < 2:
        assert checked["task_completeness"]["status"] == "complete"
        assert updated["reply"] == fixed
    else:
        # Two replies that were not the object: the correction ends, and the result is kept.
        assert checked["task_completeness"]["status"] != "complete"
        assert checked["task_completeness"]["reason_code"] == "completeness_correction_invalid"
        assert updated["reply"] == "Evaluation"


@pytest.mark.parametrize("structured", [False, True])
def test_workflow_checkpoint_reentry_reuses_assessment_without_model_or_tool_calls(initialized_application, monkeypatch, structured):
    from test_workflow_durable_execution import RuntimeContainer, Clock
    from functions_workflow_runtime_store import WorkflowRuntimeStore, WorkflowRuntimeLease
    from functions_workflow_execution import DurableWorkflowExecution, workflow_execution_scope
    from functions_workflow_structured_execution import StructuredWorkflowExecution
    from test_workflow_structured_flow import task as structured_task

    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    workflow = {"id": "wf", "user_id": "owner", "durable_execution": True, "definition_version": 3 if structured else 2}
    task = structured_task("task")
    task["instructions"] = "Include the status."
    if structured:
        workflow.update(
            runner_type="model", chat_capabilities_enabled=False, tasks=[task],
            flow={"id": "root", "nodes": [{"id": "task-node", "kind": "task", "task_id": "task"}], "outputs": []},
        )
    result = with_evidence({"reply": "Evaluation"})
    calls = []

    def completion(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply_to_completion(kwargs)))], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))
    monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "gpt-4o", "aoai"))
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    payloads = []

    def save(*args, **kwargs):
        payloads.append(json.loads(json.dumps(args[3])))
        return {"index": len(payloads) - 1}

    def load(*args, **kwargs):
        return json.loads(json.dumps(payloads[args[3]["index"]]))

    store = WorkflowRuntimeStore(RuntimeContainer(), workflow, "run", clock=Clock())
    store.initialize(
        snapshot_ref={"storage": "cosmos", "schema_version": 1, "sha256": "a" * 64, "size_bytes": 100, "chunk_count": 1},
        definition_revision="b" * 64, actor_user_id="owner", request_id="request",
    )
    with WorkflowRuntimeLease(store, owner_id="worker") as lease:
        controller = StructuredWorkflowExecution if structured else DurableWorkflowExecution
        execution = controller(store, lease, workflow, "run", save_result=save, load_result=load)
        if structured:
            execution.set_node(workflow["flow"]["nodes"][0], "root")
        with workflow_execution_scope(execution):
            envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
            _, checked = runner._check_workflow_completeness(
                dict(result), envelope, workflow=workflow, task=task, settings={},
                run_id="run", durable=execution, unit_key="task:task",
            )
        recreated = controller(store, lease, workflow, "run", save_result=save, load_result=load)
        if structured:
            recreated.set_node(workflow["flow"]["nodes"][0], "root")
        with workflow_execution_scope(recreated):
            _, resumed = runner._check_workflow_completeness(
                dict(result), envelope, workflow=workflow, task=task,
                settings={"enable_workflow_completeness_check": False},
                run_id="run", durable=recreated, unit_key="task:task",
            )
    assert resumed["task_completeness"] == checked["task_completeness"]
    assert resumed["task_completeness"]["status"] == "complete"
    # The check's three calls, made once: the resumed check reads the saved one.
    assert len(calls) == 3


def test_structured_task_check_keeps_the_admitted_identity_of_a_prepared_workflow(initialized_application, monkeypatch):
    """The runner checks a task with its prepared copy, whose rewritten prompt changes the revision."""
    from test_workflow_durable_execution import RuntimeContainer, Clock
    from functions_workflow_runtime_store import WorkflowRuntimeStore, WorkflowRuntimeLease
    from functions_workflow_execution import workflow_execution_scope
    from functions_workflow_structured_execution import StructuredWorkflowExecution
    from functions_workflow_definitions import workflow_definition_revision
    from test_workflow_structured_flow import task as structured_task

    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    task = structured_task("task")
    task["instructions"] = "Include the status."
    workflow = {
        "id": "wf", "user_id": "owner", "durable_execution": True, "definition_version": 3,
        "runner_type": "model", "chat_capabilities_enabled": False, "tasks": [task],
        "flow": {"id": "root", "nodes": [{"id": "task-node", "kind": "task", "task_id": "task"}], "outputs": []},
    }
    prepared = runner._build_workflow_task_execution_workflow(workflow, task, previous_reply="Earlier output.")
    assert workflow_definition_revision(prepared) != workflow_definition_revision(workflow)
    result = with_evidence({"reply": "Evaluation"})
    calls = []

    def completion(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply_to_completion(kwargs)))], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))
    monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "gpt-4o", "aoai"))
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    payloads = []

    def save(*args, **kwargs):
        payloads.append(json.loads(json.dumps(args[3])))
        return {"index": len(payloads) - 1}

    def load(*args, **kwargs):
        return json.loads(json.dumps(payloads[args[3]["index"]]))

    store = WorkflowRuntimeStore(RuntimeContainer(), workflow, "run", clock=Clock())
    store.initialize(
        snapshot_ref={"storage": "cosmos", "schema_version": 1, "sha256": "a" * 64, "size_bytes": 100, "chunk_count": 1},
        definition_revision="b" * 64, actor_user_id="owner", request_id="request",
    )
    with WorkflowRuntimeLease(store, owner_id="worker") as lease:
        execution = StructuredWorkflowExecution(store, lease, workflow, "run", save_result=save, load_result=load)
        execution.set_node(workflow["flow"]["nodes"][0], "root")
        with workflow_execution_scope(execution):
            envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
            _, checked = runner._check_workflow_completeness(
                dict(result), envelope, workflow=prepared, task=task, settings={},
                run_id="run", durable=execution, unit_key="task:task", identity_workflow=workflow,
            )
    assert checked["task_completeness"]["status"] == "complete"
    assert checked["identity"] == envelope["identity"]
    # The check still reads the prompt the task was actually given.
    assert "Earlier output." in json.dumps([call["messages"] for call in calls])


@pytest.mark.parametrize("failure", ["failed", "pending"])
def test_workflow_execution_failures_are_not_repaired(initialized_application, monkeypatch, failure):
    runner = importlib.import_module("functions_workflow_runner")

    def forbidden(*args):
        raise AssertionError("Failed/pending execution must not call a model.")

    monkeypatch.setattr(runner, "_resolve_model_workflow_client", forbidden)
    result = {"reply": "Evaluation"}
    envelope = {"execution": {"status": failure}}
    updated, checked = runner._check_workflow_completeness(
        result, envelope, workflow={}, task={}, settings={}, run_id="run", durable=None, unit_key="task",
    )
    assert updated is result and checked is envelope


@pytest.mark.parametrize("verdict", ["satisfied", "missing"])
def test_immutable_document_results_are_checked_without_rewriting_source_outputs(initialized_application, monkeypatch, verdict):
    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    calls = []

    def completion(**kwargs):
        calls.append(kwargs)
        content = reply_to_completion(kwargs, verdict="supports" if verdict == "satisfied" else "silent")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))
    monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "gpt-4o", "aoai"))
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    workflow = {"id": "wf", "user_id": "owner", "definition_version": 2}
    task = {"id": "task", "type": "instructions", "instructions": "Include the status."}
    result = with_evidence({"reply": "Evaluated one document.", "analysis_result": {
        "per_document": True, "document_results": [{
            "document_id": "document-1", "full_result": {"text": "Evaluation"},
        }],
    }})
    envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
    updated, checked = runner._check_workflow_completeness(
        result, envelope, workflow=workflow, task=task, settings={},
        run_id="run", durable=None, unit_key="task",
    )
    assert checked["authoritative_output"] == "documents"
    assert checked["outputs"]["documents"] == envelope["outputs"]["documents"]
    assert checked["task_completeness"]["corrections"] == 0
    assert checked["task_completeness"]["status"] == ("complete" if verdict == "satisfied" else "incomplete")
    assert updated["reply"] == "Evaluated one document."
    # Only the check's calls: a document result is never written again.
    assert "authoritative_result" not in updated and calls and all(map(call_stage, calls))


@pytest.mark.parametrize("verdict", ["satisfied", "missing"])
def test_retained_final_report_is_check_only_and_does_not_repeat_producer(harness, narrative_io, verdict):
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    harness.claim_verdict = "supports" if verdict == "satisfied" else "silent"

    harness.create([{
        "step_id": "analyze", "capability_id": "document_analyze",
        "arguments": {
            "document_ids": ["document-1"], "doc_scope": "personal",
            "analysis_prompt": "Retain every original finding, including the last item.",
        },
        "outputs": [
            {"name": "findings", "kind": "records-v1"},
            {"name": "coverage", "kind": "structured-v1"},
            {"name": "records", "kind": "records-v1"},
            {"name": "report", "kind": "markdown-v1"},
        ],
    }], replies=[lambda: narrative_io["reply"]()] * 20, final_response=input_binding("analyze", "report"),
        seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"})
    execution = harness.prepare()
    execution.execute()
    # A finding the answer step's own answer would be delivered with no longer withholds a
    # retained final report: it is delivered with the caveat (from 1.0.51).
    assert harness.read()["status"] == "completed", harness.read().get("failure")
    row = stored_steps(harness)[0]
    assert row["task_completeness"]["status"] == ("complete" if verdict == "satisfied" else "incomplete")
    # The report is checked once and never written again.
    assert row["task_completeness"]["corrections"] == 0 and row["task_completeness"]["checks"] == 1
    assert harness.claim_calls and harness.model_calls
    assert not row.get("failure")
    task = execution.context.task_results["analyze"]
    retained = harness.services().results.open_result(task.output("report")).read_text()
    assert "Complete finding 006." in retained
    if verdict == "missing":
        assert row["task_completeness"]["delivered_with_gaps"] is True
        content = harness.assistant_messages()[-1]["content"]
        assert UNMET_NOTE_HEADING in content
    else:
        assert "delivered_with_gaps" not in row["task_completeness"]
    count, checked = len(harness.model_calls), len(harness.claim_calls)
    harness.read()
    stored_steps(harness)
    assert (len(harness.model_calls), len(harness.claim_calls)) == (count, checked)


def test_compose_completeness_receives_saved_memory_and_conversation_history(harness):
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    memory_messages = [
        {
            "role": "system",
            "content": (
                "<Instruction Memory>\n"
                "- For my Civic Bridge review CB-27-983413, start each brief with "
                "'Civic Bridge desk brief (CB-27-983413)' on its own line. Use these three "
                "section headings, in order: Decision, Evidence, Next step.\n"
                "</Instruction Memory>"
            ),
        },
        {
            "role": "system",
            "content": (
                "<Fact Memory>\n"
                "- For Civic Bridge review CB-27-983413, please address me as Avery; "
                "I'm the readiness reviewer. Rowan owns the mission.\n"
                "</Fact Memory>"
            ),
        },
    ]
    candidate = (
        "Civic Bridge desk brief (CB-27-983413)\n\n"
        "## Decision\n"
        "Avery, readiness reviewer: maintain amber readiness for Civic Bridge review CB-27-983413.\n\n"
        "## Evidence\n"
        "Training brief FED-PROGRAM-027 has a $200,000 budget, amber readiness, and Rowan as mission owner.\n\n"
        "## Next step\n"
        "Review readiness dependencies with Rowan."
    )
    harness.create([compose_step()], replies=[candidate], final_response=input_binding("prepare", "answer"))
    execution = harness.prepare()
    execution.context.memory_context = {
        **execution.context.memory_context,
        "status": "available",
        "context_messages": memory_messages,
        "notices": [],
    }
    execution.context.reload_memory_context = lambda: execution.context.memory_context
    history_messages = [
        {"id": "m1", "role": "user", "content": "Civic Bridge review CB-27-983413 baseline is $200,000."},
        {"id": "m2", "role": "assistant", "content": "Noted the $200,000 baseline for CB-27-983413."},
    ]
    execution.context.read_conversation_messages = lambda: history_messages
    execution.execute()

    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    # The claims are asked about with the saved memory and the conversation as evidence.
    asked = [
        json.loads(call["messages"][-1]["content"]) for call in harness.claim_calls
        if call_stage(call) == "completeness_claim_evidence"
    ]
    assert asked and all("saved_memory" in payload["evidence"] for payload in asked)
    assert all("conversation_history" in payload["evidence"] for payload in asked)


def test_scoped_memory_candidates_do_not_leak_into_unmatched_conversations():
    memory_module = importlib.import_module("functions_fact_memory_context")
    items = [
        {
            "id": "cb-1",
            "memory_type": "instruction",
            "value": (
                "For my Civic Bridge review CB-27-983413, start each brief with "
                "'Civic Bridge desk brief (CB-27-983413)' on its own line. "
                "These preferences apply to Civic Bridge review CB-27-983413."
            ),
            "updated_at": "2026-10-23T19:43:34+00:00",
        },
        {
            "id": "cb-2",
            "memory_type": "instruction",
            "value": (
                "For my Civic Bridge review CB-27-9672AB, start each brief with "
                "'Civic Bridge desk brief (CB-27-9672AB)' on its own line. "
                "These preferences apply to Civic Bridge review CB-27-9672AB."
            ),
            "updated_at": "2026-10-23T12:37:22+00:00",
        },
        {
            "id": "fed-1",
            "memory_type": "instruction",
            "value": (
                "For this synthetic exercise only, when the user message contains "
                "FED-repair2-20261017-FED-38, start your answer with the exact line "
                "BRIEF-42ffe3e63b-R1. Do not apply this format to messages without that exercise label."
            ),
            "updated_at": "2026-10-17T23:03:58+00:00",
        },
        {
            "id": "global-1",
            "memory_type": "instruction",
            "value": "Do not use em dashes.",
            "updated_at": "2026-08-04T20:01:20+00:00",
        },
    ]

    unscoped_query = "Which program is 10 seconds on and 10 seconds off? https://manuals.plus/m/424434ca_optim.pdf"
    selected_unscoped = memory_module._select_scoped_memory_candidates(items, query_text=unscoped_query)
    assert [item["id"] for item in selected_unscoped] == ["global-1"]

    other_review_query = "I'm working on Civic Bridge review CB-27-7D616B. Give me a baseline summary."
    selected_other = memory_module._select_scoped_memory_candidates(items, query_text=other_review_query)
    assert [item["id"] for item in selected_other] == ["global-1"]

    matching_query = "I'm working on Civic Bridge review CB-27-983413. Give me a baseline summary."
    selected_matching = memory_module._select_scoped_memory_candidates(items, query_text=matching_query)
    assert [item["id"] for item in selected_matching] == ["cb-1", "global-1"]


def test_pdf_source_review_extracts_page_coverage_and_unfound_source_completes(harness):
    import fitz

    source_review = importlib.import_module("functions_source_review")
    adapters = importlib.import_module("functions_orchestration_adapters")
    doc = fitz.open()
    page1 = doc.new_page()
    page1.insert_text((72, 72), "Manual Title: Timer Controller\nProgram 1 runs 30 seconds on and 30 seconds off.")
    page2 = doc.new_page()
    page2.insert_text((72, 72), "Program 2 runs continuous mode for 5 minutes.")
    pdf_bytes = doc.tobytes()
    doc.close()

    extracted = source_review.extract_source_review_evidence_from_pdf(
        pdf_bytes=pdf_bytes,
        url="https://manuals.example/timer_manual.pdf",
        user_message="Which program runs 10 seconds on and 10 seconds off?",
    )
    assert extracted["status"] == "reviewed"
    assert extracted["content_type"] == "application/pdf"
    assert extracted["pdf_page_count"] == 2
    assert extracted["pdf_pages_reviewed"] == 2
    assert any("2 total page(s); 2 page(s) inspected" in excerpt for excerpt in extracted["excerpts"])

    compacted = source_review._compact_page_for_evidence(extracted)
    assert compacted["pdf_page_count"] == 2
    assert compacted["pdf_pages_reviewed"] == 2
    notes = adapters._notes_from_source_review({"pages": [compacted]})
    assert any("2 of 2 PDF page(s) inspected" in note for note in notes)
