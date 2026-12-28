#!/usr/bin/env python3
# test_orchestration_workflow_run_wait_off_golden.py
"""
Functional test for the Wait For Quick Workflows In Chat setting-off golden.
Version: 1.0.262
Implemented in: 0.261.309

This test ensures that, with ``enable_chat_orchestration_workflow_run_wait`` off (the default),
starting a saved workflow from a chat plan is byte-identical to the release before waiting
existed. Run Workflows From Chat is on, Use Workflow Results In Chat is on or off, and the user's
"Weekly digest" is a quick workflow that the wait would accept. Against a committed golden fixture
it compares:

- the workflow planning context and the storage reads it makes: no waitable flags, no wait
  marker and no read of the saved definitions;
- the exact messages the planner model receives, its repair message, and the plan it returns when
  the model's compose step reads the run step: the run step is dropped, as before;
- ``drop_workflow_runs`` for a run step that a compose step reads, one that the final response
  reads, and one that nothing reads;
- the plan ``normalize_plan`` compiles when nothing reads the run step, and how it rejects a plan
  whose compose step or final response does;
- a plan executed end to end: the run step's record and retained result, what was queued, the
  run's chat invocation and post-back record, the plan's status and the reply's text.

Each way the wait can be off is compared: the key absent, ``False``, the string ``"true"``, ``1``,
and a real ``True`` without Use Workflow Results In Chat, which the wait requires.

The fixture was captured on the unmodified base, ``e1657efd9`` (before any wait change).

Recaptured in 1.0.377 (the workflow limit per operation, and every saved workflow listed, run 27).
Every difference is one of these: every saved workflow is listed, newest created first,
with workflow_counts and its instructions; a user at the limit gets the whole planning context, the
proposal capability and the typed limit finding with its numbers; and the limit's sentence.

Recaptured in 1.0.478 (map files an action saves). The only differences are two sentences of the
planner prompt, on the files an action_invoke step may deliver.

Recaptured in 1.0.325 (one check for every route that sends email or invites). The capture was
diffed line by line against the fixture, and every difference is one deliberate change: the planner
prompt tells an agent step that may send to state person_fields, and the person-field instructions
are shown wherever an agent step is offered.

Recaptured in 1.0.262 (what a follow-up acts on, run 25). Every difference is the planner
contract's description of request_resolution.acts_on and acts_on_not_offered.

Recaptured in 1.0.254 (an answer step's empty cells, and authored rows over records, run 25).
Every difference is the planner contract's paragraph on a compose records-v1 output: what nullable
false says, and that the planner is told once which records inputs an authored output's step reads.

Recaptured in 1.0.250 (offered results follow lineage, run 25). Every difference is the planner
contract's description of made_from_not_offered and runs_not_offered.

Recaptured in 1.0.230 (earlier outputs a later turn changes). The capture was diffed line by
line against the fixture, and every difference is one of these deliberate changes:
- planner prompt: retained_results describes made_by, shown_outputs, made_from and rendered_as,
  and states that a step using an earlier output's maker reads it or what it was made from.

Recaptured in 1.0.313 (run 26: a "run it now" answer reflects the run). The capture was diffed
line by line against the fixture, and every difference is one of these deliberate changes:
- planner prompt: the workflow run instructions say every compose step is given started_workflows,
  and that a plan starting a saved workflow never also does that workflow's own work;
- plans: a workflow_run step is ordered before the compose step.

Never regenerate it to make this test pass. After merging an upstream change to these paths, regenerate
it from the upstream commit itself, without this feature:

    python functional_tests/test_orchestration_workflow_run_wait_off_golden.py --write-golden

Recaptured in 1.0.232 (records outputs state what they enumerate). Every difference is the
planner contract's sentence on enumerates for a compose records-v1 output.

Recaptured in 1.0.231 (run 24 class 4, typed form answers). The capture was diffed line by line
against the fixture, and every difference is one of these deliberate changes:
- planner prompt: the clarification reasons gain workflow_choice and merge_layout; accepted_choices
  are described as facts the plan is checked against; the workflow choice and the proposed merge
  layout are asked with server-written questions.

Recaptured in 1.0.229 (per-column value counts on retained results). Every difference is
the planner contract's sentence on rows_with_a_value for an earlier result's columns.

Recaptured in 1.0.224 (run 24 class 5, answerable questions). The capture was diffed line by
line against the fixture, and every difference is one of these deliberate changes:
- planner prompt: the question shape gains clarification_context.reason, with the rule that one
  reason is asked once a turn; retained_results describes read_by_shown_answers.

Recaptured in 1.0.193 (run 23 fix A: the chat's source scope is a server record). Every
difference is the planner context's new ``source_scope`` field, each earlier run's
``source_scope`` in place of ``requested_sources``, and the rewritten descriptions of those fields
in the planner and resolver instructions.

Recaptured in 1.0.200 (earlier turns as typed planner facts). Every difference is the
planner instructions' new description of each earlier run's ``outcome``, or the sentence on
selected answers bound to an answer step moved ahead of the conversation_only passage and
stated for either source policy.

Recaptured in 1.0.180 (run 22: native inspection evidence kept as the answer step's
native_evidence records). Every difference is the compose capability's when_to_use text.

Recaptured in 1.0.178 (agent steps bounded only by the plan's step limit, run 22 fix B). Every
difference is agent_invoke's ``max_per_plan``, from 1 to null, in the capability list the planner
is given.

Recaptured in 1.0.97 (run 19: an answer that states a saved workflow). Every difference is
the end of the workflow proposal instructions in the planner prompt (a saved workflow that
already does what the user asks is asked about through the elicitation shape, and an answer
that states it names it in compose's "workflows"), that compose argument in the capability
contracts where the request's catalog lists a workflow.

Recaptured in 1.0.56 (answer check caveats from test run 17). Every difference is the
'x-content' mark on the content fields of the prepared slide deck schema, which the answer
check reads; validation ignores it.

Recaptured in 0.261.520 on Development e597f4a06 (batch 14 of the known-failures cleanup). The old
fixture still passed where it was captured; the encoded documents were then diffed field by field
against a capture at e597f4a06, and every difference traces to a deliberate change to the planner
that applies whatever the gated setting says:
- new capabilities: ddd9f81f5 (document_inspect, document_create_from_reference, document_refresh,
  document_transform_v1), 4ab75b0bb #1835 (conversation_search/read/send, conversation_references);
- capability contracts: fa44f17d5 (action execution_intent), 41839359c and 493e105c0 (Analyze
  options, default_arguments, document_binding_supported), 0a2e368c8 (Web IQ result_types),
  572a3c71b and 0fb76cda5 (native comments), 5c808833c, 391a86f95, 97cd34571 and 135f98d45
  (multi-file and prepared tabular calculations, tabular_requirement), 8b41be548 and dbe6951b5
  (compose content_intent, semantic_review, conversation_attachments), 385966035 (compose
  response_policy, added as available_information to normalized compose steps);
- prepared-content profiles: efccad962 (slide geometry), 8002279ce (Mermaid diagrams);
- planner prompt: e93122687 (source_policy), e5ca5cf54, 99c295d7b, 65b028b71, 0d0b74b58, 989d9845a,
  197d9e498 (file deliverables only when asked), 0e4ed5462 (image guidance only when generate_image
  is offered, chart versus diagram, saved memory instructions),
  f2d47fee1 (0.261.445: Plan limits on every request, one correction for an over-budget plan),
  5aea1e9eb (request_resolution.open_question).
- workflow planning (proposals on): 17d2a5cc7 (min_interval_seconds 3600 -> 1, honor requested
  cadence), 112be3b95 (native workflow alerts in workflow_propose).
- run steps: 385966035 also adds response_policy to the compose steps of the executed plan.

Recaptured in 1.0.58 (relative dates read against the selected data's date range). Every
difference is the planner's request_calendar paragraph, which now states each selected table's
date_columns and what to do when a relative date names a day outside them.

Recaptured in 1.0.55 (calculation operations and output limits). Every difference is the
calculation program in the capability contracts: the sort, rank, top_n, distinct, window,
unpivot, pivot, allocate_sequential and resolve_chain steps, the semi join and
alphanumeric_casefold keys, five aggregate measures, the output's carried columns and field
limits, rules_not_defined, and the grammar's text on them.

Recaptured in 1.0.11 (calculations the design deferred). Every difference is the calculation
program in the capability contracts: the stack step, a dataset's date_formats, and the grammar's
text on stacking tables, declared date formats and a declared reading that contradicts the
reading a column was found to have.

Recaptured in 1.0.6 (calendar facts for the planner). Every difference is the planner's
"request_calendar", which replaces "request_time_utc": the prompt sentence that describes it
and the value in the planner's context.

Recaptured in 1.0.2 (findings of the eleventh orchestration test run). Every difference is
the step limit of a calculation program in the capability contracts (32 to 64).

Recaptured in 0.261.549 (findings of the eighth orchestration test run). Every difference is
the calculation column rules in the capability contracts: the values allocation_status and
cumulative_status hold.

Recaptured in 1.0.209 (per-plan capability limits). Every difference is a capability's
max_per_plan (null for every capability that only reads or computes), the per-step document
refusal's feedback without a count that no longer exists, or the workflow results instructions
without a count.

Recaptured in 1.0.208 (calculation resource bounds and hand-off admission). Every difference is
the plan shape's intent.delivery and its definition in the planner prompt, tabular_analyze's
per-plan step limit (null), the normalized intent's delivery, or the per-step document refusal's
text and feedback.

Recaptured in 0.261.540 (findings of the sixth orchestration test run). Every difference is
the calculation grammar's text in the capability contracts (an empty effective date, and one
reading of a date).

Recaptured in 0.261.524 (findings of the fifth orchestration test run). The capture at that
commit was diffed line by line against the fixture, and every difference is one of two
deliberate changes that apply whatever the gated setting says:
- planner prompt: retained_results is described where existing-result bindings are;
- capability contracts: the calculation grammar says an empty cell is no value and that a
  column's decimal mark is read from the whole column.

Checks raise ``AssertionError`` explicitly, so they also run under ``python -O``.
"""

import importlib
import json
import os
import re
import sys
from copy import deepcopy
from difflib import unified_diff
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_run_adapter import RUN_ID, world  # noqa: F401
from test_orchestration_workflow_run_capability import ANSWER, WORKFLOW_RUN, _handle, _raw_plan, _run
from test_orchestration_workflow_run_planning_context import (  # noqa: F401
    DIGEST_ID,
    OWNER,
    RUN_SETTINGS,
    RUNS,
    _build,
    _workflows,
    wf,
)
from test_orchestration_workflow_setting_off_golden import (
    ACTIONS,
    AGENTS,
    BASE_SETTINGS,
    CANDIDATES,
    DEPLOYMENT,
    IDENTITY,
    PLANNER_JSON,
    _binding,
    _Completions,
    _FrozenDatetime,
)
from test_support.orchestration_harness_execution import HarnessEnvironment, compose_step, decoded_frames, input_binding
from test_support.versioning import assert_app_version_at_least
from test_support.workflow_step_preparers import workflow_step_preparers


GOLDEN = Path(__file__).resolve().parent / "test_support" / "orchestration_workflow_run_wait_off_golden.json"
WRITE_ENV = "SIMPLECHAT_WRITE_RUN_WAIT_OFF_GOLDEN"
WAIT = "enable_chat_orchestration_workflow_run_wait"
RESULTS = "enable_chat_workflow_results"
MESSAGE = "Run my weekly digest, then compare its totals with last week."
PLANNER_SETTINGS = {**BASE_SETTINGS, RUNS: True}
AVAILABLE = ("compose", "web_search", WORKFLOW_RUN)
PROFILES = {"results_on": {RESULTS: True}, "results_off": {}}
# Each way the wait is off, per profile. The base ignores the key, so each must match the base.
WAIT_OFF = {
    "results_on": {"absent": None, "false": False, "string_true": "true", "one": 1},
    "results_off": {"absent": None, "true_without_results": True},
}
CASES = [(profile, name) for profile, values in WAIT_OFF.items() for name in values]
# Two plain tasks: with the wait on, the quick-run rule accepts the digest.
TASKS = [
    {"id": "task-1", "type": "instructions", "name": "Gather", "instructions": "Gather the week's totals.", "order": 1},
    {"id": "task-2", "type": "instructions", "name": "Summarize", "instructions": "Summarize the totals.", "order": 2},
]
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
# normalize_plan names a plan it was not given an id for with a random one.
_RANDOM_ID = re.compile(r"^(plan|run|turn)_[0-9a-f]{32}$")


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _with(base, profile, wait):
    settings = {**deepcopy(base), **deepcopy(PROFILES[profile])}
    if wait is None:
        settings.pop(WAIT, None)
    else:
        settings[WAIT] = wait
    return settings


def _digest_definition():
    """The Weekly digest's full saved definition, as the wait would read it."""
    listed = next(workflow for workflow in _workflows() if workflow["id"] == DIGEST_ID)
    return {**deepcopy(listed), "user_id": OWNER, "tasks": deepcopy(TASKS)}


def _definitions(user_id, workflow_ids):
    return [_digest_definition()] if user_id == OWNER and DIGEST_ID in workflow_ids else []


def _reader_answer():
    return {
        "step_id": "answer", "capability_id": "compose",
        "arguments": {"instruction": "Compare the digest's totals with last week.", "knowledge_basis": "general_knowledge"},
        "inputs": {"digest": {"binding": input_binding("run_digest", "run")}},
        "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    }


def _canonical(value):
    return json.loads(json.dumps(value, default=str))


def _stable(value):
    """A JSON copy of ``value`` without storage metadata, and with wall-clock times and random ids replaced."""
    def walk(node):
        if isinstance(node, dict):
            return {key: walk(item) for key, item in node.items() if not str(key).startswith("_")}
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, str) and _TIMESTAMP.match(node):
            return "<timestamp>"
        if isinstance(node, str) and _RANDOM_ID.match(node):
            return f"<{node.split('_', 1)[0]} id>"
        return node
    return walk(_canonical(value))


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------

def _plan(patch, settings, planning, replies):
    """Plan MESSAGE through the real planner with scripted replies. Returns ``(calls, kind, document)``."""
    context_module = importlib.import_module("functions_orchestration_context")
    planner = importlib.import_module("functions_orchestration_planner")
    services = importlib.import_module("functions_orchestration_services")
    patch.setattr(context_module, "datetime", _FrozenDatetime)
    request_context = context_module.build_capability_request_context(
        OWNER, deepcopy(IDENTITY), MESSAGE, deepcopy(AGENTS), deepcopy(ACTIONS), allowed_user_urls=[],
        native_bridge_for_step=_binding, external_source_admission=_binding,
        external_source_authorizer=_binding, external_source_preflight=_binding,
        capture_external_source_configuration=_binding,
    )
    request_context["workflow_planning"] = deepcopy(planning)
    planner_context = context_module.build_planner_context(
        MESSAGE, candidates=deepcopy(CANDIDATES), seeds={}, ledger=None,
        signals=context_module.build_conversation_signals([], MESSAGE), agents=deepcopy(AGENTS),
        original_message=MESSAGE, request_resolution={"relationship": "new_topic", "resolved_message": MESSAGE},
        actions=deepcopy(ACTIONS), answered_questions=[], memory_context=None,
    )
    planner_context["export_catalog"] = []
    calls = []
    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions(deepcopy(replies), calls)))
    patch.setattr(planner, "resolve_planner_client", lambda _settings: (client, DEPLOYMENT))
    kind, document = planner.plan_request(
        MESSAGE, planner_context, "conversation", OWNER, settings=deepcopy(settings),
        authorized_document_ids=["document-record-1"], revision=0, allow_elicitation=True,
        turn_id="turn", seeds={}, document_labels={"document-record-1": "Weekly priorities.docx"},
        request_context=request_context, planner_model=None, existing_results={},
        composition_profiles=services.composition_profiles(), export_catalog=[],
    )
    return calls, kind, document


def _planner_capture(calls, kind, document):
    _require(calls, "The planner model should have been called.")
    first = calls[0]
    later = []
    for call in calls[1:]:
        _require(call[:2] == first, "A later planner call must repeat the first call's messages.")
        later.append([{"role": message["role"], "content": message["content"].split("\n")} for message in call[2:]])
    return {
        "system_prompt": first[0]["content"].split("\n"),
        "planner_payload": json.loads(first[1]["content"]),
        "planner_payload_text": first[1]["content"],
        "later_calls": later,
        "kind": kind,
        "plan": _stable(document),
    }


def _normalize(schema, settings, planning, steps, final="answer"):
    return schema.normalize_plan(
        _raw_plan(steps, final), "conversation-1", OWNER, settings=deepcopy(settings), contract_version=2,
        available_capability_ids=list(AVAILABLE), workflow_planning=deepcopy(planning),
        workflow_step_preparers=workflow_step_preparers(),
    )


def _normalized(schema, settings, planning, steps, final="answer"):
    try:
        plan = _normalize(schema, settings, planning, steps, final)
    except schema.PlanValidationError as exc:
        return {"rejected": {"error": type(exc).__name__, "rule": getattr(exc, "rule", None), "message": str(exc)}}
    return {"plan": _stable(plan)}


def _execute(monkeypatch, world, planning, settings):
    """Run a plan that starts the Weekly digest and answers without reading the run."""
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    world.definitions.patch(OWNER, DIGEST_ID, tasks=deepcopy(TASKS))
    env = HarnessEnvironment(monkeypatch)
    env.settings.update(deepcopy(settings))
    if WAIT not in settings:
        env.settings.pop(WAIT, None)
    real_normalize = env.schema.normalize_plan

    def normalize(raw, *args, **kwargs):
        # The harness offers only its own capabilities and plans without a workflow context.
        capability_ids = kwargs.get("available_capability_ids")
        if capability_ids is not None and WORKFLOW_RUN not in capability_ids:
            kwargs["available_capability_ids"] = [*capability_ids, WORKFLOW_RUN]
        kwargs.setdefault("workflow_planning", planning)
        return real_normalize(raw, *args, **kwargs)

    monkeypatch.setattr(env.schema, "normalize_plan", normalize)
    env.create(
        [_run(_handle(planning, "Weekly digest")), compose_step("answer")], replies=["Your priorities."],
        final_response=input_binding("answer"), workflow_planning=planning,
    )
    execution = env.prepare()
    # The harness prepares a run outside a request, so it has no signed-in session of its own.
    execution.context.signed_in_session = True
    decoded_frames(execution.execute(emit=lambda frame: None))
    record = env.read()
    step = env.steps.read_item("run-1:run_digest", "run-1")
    retained = None
    if isinstance(step.get("task_result"), dict):
        task = contracts.TaskResult.from_dict(step["task_result"])
        retained = env.services().results.open_result(task.output("run"), allow_partial=False).read_value()
    started = world.runs.get(OWNER, RUN_ID) or {}
    return _stable({
        "plan": record["plan"],
        "status": record["status"],
        "task_results": sorted(record.get("task_results") or {}),
        "step": {"status": step["status"], "workflow_run": step.get("workflow_run")},
        "retained": retained,
        "queued": world.queued,
        "run": {key: started.get(key) for key in ("trigger_source", "chat_invocation", "chat_delivery", "status")},
        "replies": [message.get("content") for message in env.assistant_messages()],
    })


def _capture(monkeypatch, world, wf, profile, wait):
    """Everything the golden pins, for one settings profile and one way the wait is off."""
    runs = importlib.import_module("functions_orchestration_workflow_runs")
    schema = importlib.import_module("functions_orchestration_schema")
    planner_settings = _with(PLANNER_SETTINGS, profile, wait)
    reads = []
    planning = _build(wf, reads, _with(RUN_SETTINGS, profile, wait), wait_workflows=_definitions)
    handle = _handle(planning, "Weekly digest")
    reading = _raw_plan([_run(handle), _reader_answer()])
    # Scoped, so the stand-in planner model and frozen clock are gone before the plan executes.
    with monkeypatch.context() as patch:
        calls, kind, document = _plan(patch, planner_settings, planning, [reading, reading])
    raws = {
        "compose_reads_run": reading,
        "final_reads_run": _raw_plan([_run(handle), deepcopy(ANSWER)], final=input_binding("run_digest", "run")),
        "nothing_reads_run": _raw_plan([_run(handle), deepcopy(ANSWER)]),
    }
    dropped = {}
    for name, raw in raws.items():
        plan, notes, remaining = runs.drop_workflow_runs(deepcopy(raw), workflow_planning=deepcopy(planning))
        dropped[name] = {"plan": plan, "notes": notes, "remaining": remaining}
    normalized = {
        "compose_reads_run": _normalized(schema, planner_settings, planning, [_run(handle), _reader_answer()]),
        "final_reads_run": _normalized(
            schema, planner_settings, planning, [_run(handle), deepcopy(ANSWER)],
            final=input_binding("run_digest", "run"),
        ),
        "nothing_reads_run": _normalized(schema, planner_settings, planning, [_run(handle), deepcopy(ANSWER)]),
    }
    return {
        "context": {"context": _canonical(planning), "reads": reads},
        "planner": _planner_capture(calls, kind, document),
        "drop": _stable(dropped),
        "normalize": normalized,
        "execution": _execute(monkeypatch, world, planning, _with(RUN_SETTINGS, profile, wait)),
    }


def _golden_from(captured):
    golden = deepcopy(captured)
    golden["planner"].pop("planner_payload_text")
    return golden


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------

def _load_golden():
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def _pretty(value):
    return json.dumps(value, indent=1, ensure_ascii=False, default=str)


def _diff(expected, actual, label):
    return "\n".join(list(unified_diff(
        expected.split("\n"), actual.split("\n"), fromfile=f"golden {label}", tofile=f"actual {label}", lineterm="",
    ))[:80])


def _assert_same(expected, actual, label):
    if _pretty(expected) != _pretty(actual):
        raise AssertionError(_diff(_pretty(expected), _pretty(actual), label))


def _assert_matches(golden, captured, label):
    _assert_same(golden["context"], captured["context"], f"{label} planning context")
    expected, actual = golden["planner"], captured["planner"]
    _assert_same(expected["system_prompt"], actual["system_prompt"], f"{label} system prompt")
    payload = json.dumps(expected["planner_payload"], **PLANNER_JSON)
    if actual["planner_payload_text"] != payload:
        raise AssertionError(_diff(
            _pretty(expected["planner_payload"]), _pretty(json.loads(actual["planner_payload_text"])),
            f"{label} planner payload",
        ))
    for key in ("later_calls", "kind", "plan"):
        _assert_same(expected[key], actual[key], f"{label} planner {key}")
    for key in ("drop", "normalize", "execution"):
        _assert_same(golden[key], captured[key], f"{label} {key}")


def test_version_includes_the_wait_off_golden():
    """Waiting for quick workflows ships in 0.261.309."""
    assert_app_version_at_least("0.261.309")


def test_the_fixture_covers_the_cases_that_matter():
    """The golden pins a dropped consumed run step, a rejection, a plain run and its post-back."""
    golden = _load_golden()
    _require(sorted(golden["profiles"]) == sorted(PROFILES), "Both settings profiles should be captured.")
    for profile, captured in golden["profiles"].items():
        _require("wait_workflows" not in captured["context"]["reads"], f"{profile}: the base never reads definitions.")
        entries = captured["context"]["context"]["catalog"]["workflows"]
        _require("Weekly digest" in [entry["name"] for entry in entries], f"{profile}: the digest is offered.")
        _require(len(captured["planner"]["later_calls"]) == 1, f"{profile}: a read run step is repaired once.")
        _require(WORKFLOW_RUN not in json.dumps(captured["planner"]["plan"].get("steps")),
                 f"{profile}: a run step that a compose step reads is dropped.")
        _require(captured["drop"]["compose_reads_run"]["remaining"] == 0, f"{profile}: a read run step is dropped.")
        _require(captured["drop"]["compose_reads_run"]["notes"] == [{"reason": "workflow_run_invalid", "name": "Weekly digest"}],
                 f"{profile}: a read run step is dropped as invalid.")
        # When no single run step fails its own check, the fallback drops every run step.
        _require(captured["drop"]["nothing_reads_run"]["remaining"] == 0, f"{profile}: the fallback drops all.")
        _require(captured["normalize"]["compose_reads_run"]["rejected"]["rule"] == "workflow_run_consumed",
                 f"{profile}: a read run step is rejected by the consumer rule.")
        _require("workflow_run_waits" not in captured["normalize"]["nothing_reads_run"]["plan"],
                 f"{profile}: the base plan has no wait marker.")
        execution = captured["execution"]
        _require(execution["status"] == "completed", f"{profile}: the plan completed.")
        _require(execution["step"]["workflow_run"]["status"] == "queued", f"{profile}: the plan started the run.")
        _require(execution["retained"] is not None and "wait" not in execution["retained"],
                 f"{profile}: the retained run result has no wait.")
    on = golden["profiles"]["results_on"]["execution"]["run"]["chat_delivery"]
    _require(isinstance(on, dict) and "plan_wait" not in on, "With results on the run's post-back is seeded, unheld.")
    _require(golden["profiles"]["results_off"]["execution"]["run"]["chat_delivery"] is None,
             "With results off nothing is posted back.")


def test_the_golden_would_see_a_wait(modules, wf):
    """With the wait on, the same request is no longer the golden's: the digest is quick."""
    wait_module = importlib.import_module("functions_orchestration_workflow_run_wait")
    on = _with(RUN_SETTINGS, "results_on", True)
    eligible, reason = wait_module.quick_run_eligibility(_digest_definition(), on)
    _require(eligible is True, f"The digest should be a quick run, got {reason!r}.")
    reads = []
    planning = _build(wf, reads, on, wait_workflows=_definitions)
    entry = next(entry for entry in planning["catalog"]["workflows"] if entry["name"] == "Weekly digest")
    _require("wait_workflows" in reads and entry.get("waitable") is True, "With the wait on the digest is waitable.")
    golden = _load_golden()["profiles"]["results_on"]["context"]["context"]
    _require(_canonical(planning) != golden, "With the wait on the planning context must differ from the golden.")


@pytest.mark.parametrize("profile,wait_name", CASES)
def test_with_the_wait_off_planning_and_running_match_the_base(modules, monkeypatch, world, wf, profile, wait_name):
    """Every way the wait is off plans and runs exactly as the base did."""
    golden = _load_golden()["profiles"][profile]
    captured = _capture(monkeypatch, world, wf, profile, WAIT_OFF[profile][wait_name])
    _assert_matches(golden, captured, f"{profile}/{wait_name}")
    run = captured["execution"]["run"]
    _require(not isinstance(run.get("chat_delivery"), dict) or "plan_wait" not in run["chat_delivery"],
             "With the wait off the run's post-back is never held.")


if os.environ.get(WRITE_ENV) == "1":
    @pytest.mark.parametrize("profile", sorted(PROFILES))
    def test_write_the_golden(modules, monkeypatch, world, wf, profile):
        """Capture one profile, with the wait key absent, into the golden fixture."""
        captured = _capture(monkeypatch, world, wf, profile, None)
        version = importlib.import_module("config").VERSION
        golden = _load_golden() if GOLDEN.exists() else {"captured_from": f"e1657efd9 (before waiting); recaptured on {version} after a field-by-field trace", "profiles": {}}
        golden["profiles"][profile] = _golden_from(captured)
        GOLDEN.write_text(_pretty(golden) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if "--write-golden" in sys.argv:
        os.environ[WRITE_ENV] = "1"
        if GOLDEN.exists():
            GOLDEN.unlink()
        raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider", "-k", "write_the_golden"]))
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
