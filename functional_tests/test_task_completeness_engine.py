# test_task_completeness_engine.py
"""Grounded, bounded task checking and recovery.

Version: 1.0.405
Implemented in: 0.261.382; 0.261.384; 0.261.416; 0.261.418; 0.261.422
Input-budget numbers on an unavailable check added in: 0.261.478
Those numbers logged under names telemetry keeps in: 0.261.490
Moved onto the claim check, the only answer check, in: 1.0.201. The tests of the report the
check made on the whole answer (its transport schema, quotes, evidence references, fixed
requirement ids and size bound) went with it.
"""

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
# The pure module can be exercised without initializing application/cloud clients.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))
from functions_task_completeness import (  # noqa: E402
    CompletenessError, check_and_correct, completeness_policy, context_only_review_step_ids,
    public_completeness_report,
)
from test_support.claim_check_stand_in import CLAIM_STAGES, claim_check_reply  # noqa: E402

ORIGINAL = "The status is Evaluation."
INSTRUCTION = {"approved_request": "Include status, proposal deadline, target award date and response period."}
CONTRACT = {"kind": "text"}
EVIDENCE = {"record": {"status": "Evaluation", "proposal_due": "2027-02-15", "award_target": "2027-04-01"}}


class Model:
    """The check's calls answered by the stand-in: a claim whose text is part of an entry of
    ``supported`` is supported and every other claim is silent; ``failures`` replace the next check replies.
    ``answers`` are what the answer step writes again, in turn, and ``formats`` what a format
    correction replies; ``failures_after_answer`` replace the check replies after it writes."""

    def __init__(self, supported=(), *, answers=(), formats=(), failures=(), failures_after_answer=()):
        self.failures_after_answer = list(failures_after_answer)
        self.supported = set(supported)
        self.answers = list(answers)
        self.formats = list(formats)
        self.failures = list(failures)
        self.calls = []
        self.answered = []

    def __call__(self, messages, stage, *, response_format=None, copies=None):
        self.calls.append(stage)
        if stage in CLAIM_STAGES:
            if self.failures:
                failure = self.failures.pop(0)
                if isinstance(failure, Exception):
                    raise failure
                return failure
            reply = claim_check_reply(stage, messages, response_format)
            if stage == "completeness_claim_evidence":
                # A claim holds when its text is part of an answer or sentence held supported.
                texts = {claim["id"]: claim["text"] for claim in json.loads(messages[-1]["content"])["claims"]}
                verdicts = json.loads(reply)["verdicts"]
                for claim_id, verdict in verdicts.items():
                    if not any(texts[claim_id] in held for held in self.supported):
                        verdict.update(verdict="silent", piece="")
                reply = json.dumps({"verdicts": verdicts})
            return reply
        assert stage == "completeness_correct", stage
        # The caller's own call reads the reply's shape; this engine is given the answer.
        return self.formats.pop(0)

    def answer_again(self, current, findings):
        self.calls.append("answer")
        self.answered.append((current, findings))
        self.failures.extend(self.failures_after_answer)
        return self.answers.pop(0)


def steps(calls):
    """The calls with each run of claim check calls as one ``check``."""
    collapsed = []
    for stage in calls:
        name = "check" if stage in CLAIM_STAGES else stage
        if name != "check" or not collapsed or collapsed[-1] != "check":
            collapsed.append(name)
    return collapsed


def run(model, candidate=ORIGINAL, **options):
    saved = []
    result, state = check_and_correct(
        candidate, instruction=options.pop("instruction", INSTRUCTION), contract=options.pop("contract", CONTRACT),
        evidence=options.pop("evidence", EVIDENCE),
        policy=options.pop("policy", completeness_policy({}, "workflow")),
        invoke=model, validate=options.pop("validate", lambda value: []),
        checkpoint=lambda state: saved.append(deepcopy(state)),
        answer_again=options.pop("answer_again", model.answer_again), **options,
    )
    return result, state, saved


def test_complete_original_has_no_correction():
    model = Model({ORIGINAL})
    _, state, _ = run(model)
    assert state["status"] == "complete" and state["corrections"] == 0
    assert steps(model.calls) == ["check"]


def test_a_check_whose_input_does_not_fit_logs_the_budget_numbers():
    """0.261.478: an unavailable check says how far its input was over the model's budget.

    0.261.490: under names telemetry keeps. The audit's own names contain "token", which the
    telemetry filter takes for a credential and replaces with a present flag.
    """
    class BudgetError(Exception):
        audit = {
            "input_tokens": 190000, "input_budget_tokens": 120000, "context_window_tokens": 128000,
            "max_output_tokens": 8192, "output_reserve_tokens": 8192,
            "limit_source": "catalog+configured", "limit_status": "known",
            "output_reservation": "requested", "token_estimator": "utf8_upper_bound",
            "decision": "blocked", "model_id": "PRIVATE-DEPLOYMENT", "safety_tokens": True,
        }

    def invoke(messages, stage, *, response_format=None):
        raise BudgetError("PRIVATE provider text")

    diagnostics = []
    result, state = check_and_correct(
        ORIGINAL, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE,
        policy=completeness_policy({}, "workflow"),
        invoke=invoke, validate=lambda value: [], on_diagnostic=diagnostics.append,
    )
    assert result == ORIGINAL and state["status"] == "verification_unavailable"
    [diagnostic] = diagnostics
    assert diagnostic["error_type"] == "BudgetError"
    assert (diagnostic["input_size"], diagnostic["input_budget"]) == (190000, 120000)
    assert (diagnostic["context_window"], diagnostic["max_output"]) == (128000, 8192)
    assert diagnostic["output_reserve"] == 8192
    # A limit from two origins is one lowercase word, the only form telemetry keeps for a code.
    assert (diagnostic["limit_source"], diagnostic["limit_status"]) == ("catalog_and_configured", "known")
    assert (diagnostic["output_reservation"], diagnostic["budget_decision"]) == ("requested", "blocked")
    # The estimator says whether the sizes above are tokens or a byte upper bound.
    assert diagnostic["size_estimator"] == "utf8_upper_bound"
    # Counts and closed codes only: no model name, no boolean passed off as a count, and no
    # key the telemetry filter would hide.
    assert "model_id" not in diagnostic and "safety_margin" not in diagnostic
    assert not [key for key in diagnostic if "token" in key]
    assert "PRIVATE" not in json.dumps(diagnostic)


def test_a_finding_is_written_again_and_rechecked():
    corrected = "The status is Evaluation and proposals are due on 2027-02-15."
    model = Model({corrected}, answers=[corrected])
    result, state, _ = run(model)
    assert result == corrected and state["status"] == "complete" and state["corrections"] == 1
    assert steps(model.calls) == ["check", "answer", "check"]
    # The answer step is given the answer and the typed findings.
    assert model.answered == [(ORIGINAL, [{"kind": "unsupported", "sentence": ORIGINAL}])]


def test_second_correction_always_has_a_final_check():
    first, final = "The status is Evaluation first.", "The status is Evaluation at last."
    model = Model({final}, answers=[first, final])
    _, state, saved = run(model)
    assert steps(model.calls) == ["check", "answer", "check", "answer", "check"]
    assert state["corrections"] == 2 and state["checks"] == 3 and state["status"] == "complete"
    assert [item["corrections"] for item in saved if item["status"] == "correcting"] == [1, 2]


def test_exhaustion_is_not_success_and_never_a_third_correction():
    model = Model(answers=["The status is Evaluation first.", "The status is Evaluation at last."])
    _, state, _ = run(model)
    assert state["status"] == "incomplete" and state["corrections"] == 2
    assert steps(model.calls) == ["check", "answer", "check", "answer", "check"]


def test_zero_still_checks_and_off_makes_no_calls():
    model = Model()
    zero = {**completeness_policy({}, "workflow"), "max_corrections": 0}
    _, checked, _ = run(model, policy=zero)
    assert checked["status"] == "incomplete" and steps(model.calls) == ["check"]
    model = Model()
    _, disabled, _ = run(model, policy={**zero, "enabled": False})
    assert disabled["status"] == "disabled" and model.calls == []


@pytest.mark.parametrize("reply", ["not json", '{"items": "none"}', RuntimeError("PRIVATE_PROVIDER_MESSAGE")])
def test_invalid_verification_is_explicitly_unavailable(reply):
    model = Model(failures=[reply, reply])
    _, state, _ = run(model)
    assert state["status"] == "verification_unavailable"
    # A reply that is not the report is asked for once more; an error is not.
    assert len(model.calls) == (1 if isinstance(reply, Exception) else 2)
    assert "PRIVATE_PROVIDER_MESSAGE" not in json.dumps(public_completeness_report(state))


def test_structural_and_semantic_repairs_share_allowance():
    fixed = "The status is Evaluation, fixed."

    def validate(candidate):
        return ["invalid format"] if candidate == "broken" else []

    model = Model({fixed}, answers=["broken"], formats=[fixed])
    _, state, _ = run(model, validate=validate)
    assert state["status"] == "complete" and state["corrections"] == 2
    assert steps(model.calls) == ["check", "answer", "completeness_correct", "check"]
    # The candidate that broke the format was checked between those calls.
    assert state["checks"] == 3 and state["attempts"][1]["deficiencies"] == ["invalid format"]


def test_terminal_checkpoint_is_reused_without_model_calls():
    _, state, _ = run(Model({ORIGINAL}))
    model = Model()
    _, resumed, _ = run(model, saved_state=state)
    assert resumed == state and model.calls == []


def test_crash_after_correction_reservation_never_repeats_generation():
    corrected = "The status is Evaluation with dates."
    _, _, checkpoints = run(Model({corrected}, answers=[corrected]))
    reserved = next(item for item in checkpoints if item["status"] == "correcting")
    model = Model()
    _, resumed, _ = run(model, saved_state=reserved)
    assert resumed["status"] == "verification_unavailable"
    assert resumed["corrections"] == 1 and model.calls == []


def test_mismatched_checkpoint_does_not_reset_allowance():
    _, state, _ = run(Model({ORIGINAL}))
    state["identity"] = "changed"
    with pytest.raises(CompletenessError, match="checkpoint_mismatch"):
        run(Model(), saved_state=state)


def test_default_policy_preserves_off_and_zero_and_rejects_invalid_values():
    # A workflow task's check names the gaps its answer states (from 1.0.405).
    assert completeness_policy({}, "workflow") == {
        "enabled": True, "max_corrections": 2, "claim_check": True, "report_stated_gaps": True,
    }
    assert completeness_policy({
        "enable_workflow_completeness_check": False, "workflow_completeness_max_corrections": 0,
    }, "workflow") == {"enabled": False, "max_corrections": 0, "claim_check": True, "report_stated_gaps": True}
    for invalid in (-1, 6, True, "2"):
        with pytest.raises(CompletenessError):
            completeness_policy({"workflow_completeness_max_corrections": invalid}, "workflow")


def test_public_projection_never_contains_candidates_or_evidence():
    corrected = "The status is Evaluation with dates."
    _, state, _ = run(Model({corrected}, answers=[corrected]))
    public = public_completeness_report(state)
    assert ORIGINAL not in json.dumps(public) and corrected not in json.dumps(public)
    assert "2027-02-15" not in json.dumps(public)
    assert {"version", "status", "corrections", "max_corrections", "checks", "reason_code", "requirements",
            "preparation_status", "check_kind", "deterministic_status", "semantic_enabled", "stages"} <= set(public)


def test_semantic_off_still_repairs_and_rechecks_required_format():
    policy = completeness_policy({}, "chat_orchestration", semantic_review="off")
    model = Model(formats=["valid"])
    result, state, _ = run(
        model, policy=policy, validate=lambda candidate: [] if candidate == "valid" else ["Required field: dates"],
    )
    assert result == "valid" and state["status"] == "complete"
    assert model.calls == ["completeness_correct"] and state["checks"] == 2
    public = public_completeness_report(state)
    assert public["deterministic_status"] == "passed"
    assert public["stages"][-1]["status"] == "skipped"


def test_no_progress_correction_stops_without_a_blind_retry():
    model = Model(answers=[ORIGINAL])
    _, state, _ = run(model)
    assert state["status"] == "incomplete" and state["reason_code"] == "completeness_no_progress"
    assert steps(model.calls) == ["check", "answer"]


def test_policy_change_cannot_reuse_previously_checked_candidate():
    _, state, _ = run(Model({ORIGINAL}))
    with pytest.raises(CompletenessError, match="checkpoint_mismatch"):
        run(Model(), saved_state=state, policy={**completeness_policy({}, "workflow"), "semantic_enabled": False})


def test_failed_format_does_not_claim_semantic_review_failed():
    zero = {**completeness_policy({}, "workflow"), "max_corrections": 0}
    _, state, _ = run(Model(), policy=zero, validate=lambda candidate: ["invalid schema"])
    report = public_completeness_report(state)
    assert report["stages"][0]["status"] == "completed"
    assert report["stages"][1]["status"] == "failed"
    assert report["stages"][2]["status"] == "pending"


def test_historical_report_does_not_invent_new_stage_history():
    historical = {"version": 1, "status": "complete", "policy": {"enabled": True, "max_corrections": 2}}
    projected = public_completeness_report(historical)
    assert projected["version"] == 1 and projected["status"] == "complete"
    assert "stages" not in projected and "preparation_status" not in projected


def test_historical_checkpoint_keeps_its_original_identity(monkeypatch):
    import functions_task_completeness as engine

    with monkeypatch.context() as legacy:
        legacy.setattr(engine, "REPORT_VERSION", 1)
        _, state, _ = run(Model({ORIGINAL}))
    model = Model()
    _, resumed, _ = run(model, saved_state=state)
    assert resumed == state and model.calls == []


def test_candidate_revisions_advance_only_after_a_changed_answer_is_retained():
    first, final = "The status is Evaluation with a date.", "The status is Evaluation with dates."
    _, state, saved = run(Model({final}, answers=[first, final]))
    reserved = next(item for item in saved if item["status"] == "correcting")
    assert reserved["candidate_revision"] == 0 and reserved["corrections"] == 1
    assert state["candidate_revision"] == 2 and len(state["attempts"]) == 3
    assert state["original"] == ORIGINAL
    assert state["attempts"][1]["candidate"] == first
    assert state["candidate"] == final


SUPPLIED_NOTE = (
    "Our project demonstration went well. Alex asked whether the service is already deployed. "
    "It is deployed, and the team was pleased with the reception."
)
TEXT_CONTRACT = {
    "response_policy": "available_information",
    "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    "knowledge_basis": "sources_only",
}
SENTENCES = (
    "Our project demonstration went well.", "Alex asked whether the service is already deployed.",
    "It is deployed, and the team was pleased with the reception.",
)


def check_supplied_text(model, *, policy=None, evidence=None, saved_state=None, legacy_evidence=None,
                        instruction=None, validate=None):
    checkpoints = []
    value, state = check_and_correct(
        SUPPLIED_NOTE,
        instruction=instruction if instruction is not None else {
            "instruction": "Rewrite the supplied account without adding facts.",
            "approved_request": SUPPLIED_NOTE,
        },
        contract=TEXT_CONTRACT,
        evidence=evidence if evidence is not None else {"user_provided_content": SUPPLIED_NOTE},
        policy=policy if policy is not None else completeness_policy(
            {}, "chat_orchestration", allow_semantic_error_skip=True,
        ),
        invoke=model, validate=validate if validate is not None else lambda value: [],
        checkpoint=lambda checkpoint: checkpoints.append(deepcopy(checkpoint)),
        saved_state=saved_state, legacy_evidence=legacy_evidence, evidence_basis="user_message",
        answer_again=model.answer_again,
    )
    return value, state, checkpoints


@pytest.mark.parametrize("failure", [
    "Not JSON", '{"items": {}}', CompletenessError("completeness_checker_unavailable"),
])
def test_context_only_auto_recovers_from_checker_error_without_rewriting(failure):
    model = Model(failures=[failure, failure])
    value, state, checkpoints = check_supplied_text(model)
    report = public_completeness_report(state)
    assert value == SUPPLIED_NOTE and state["original"] == SUPPLIED_NOTE
    assert state["status"] == "complete" and state["semantic_status"] == "skipped"
    assert state["deterministic_status"] == "passed" and state["corrections"] == 0
    assert model.calls and set(model.calls) <= CLAIM_STAGES
    assert report["semantic_enabled"] is True
    assert report["stages"][-1]["status"] == "skipped"
    assert report["requirements"] == []
    assert report["semantic_skip_reason"].startswith("completeness_")
    assert checkpoints[-1]["candidate"] == SUPPLIED_NOTE


def test_context_only_checking_retry_skips_known_checker_error_after_required_validation():
    _, _, checkpoints = check_supplied_text(Model(failures=["Not JSON", "Not JSON"]))
    retained = next(item for item in checkpoints if item.get("semantic_status") == "running")
    retained.update(
        status="checking", deterministic_status="pending", semantic_status="pending",
        retry_semantic_error="completeness_report_invalid",
    )
    validated = []
    model = Model()
    value, state, _ = check_supplied_text(
        model, saved_state=retained, validate=lambda candidate: validated.append(candidate) or [],
    )
    assert value == SUPPLIED_NOTE and validated == [SUPPLIED_NOTE] and model.calls == []
    assert state["semantic_status"] == "skipped" and state["corrections"] == retained["corrections"]
    assert state["checks"] == retained["checks"] + 1


@pytest.mark.parametrize("failure", [
    PermissionError("PRIVATE_PERMISSION"), RuntimeError("PRIVATE_REFUSAL"),
    CompletenessError("completeness_context_limit"), CompletenessError("completeness_correction_interrupted"),
])
def test_auto_does_not_skip_nonoptional_failures(failure):
    model = Model(failures=[failure])
    _, state, _ = check_supplied_text(model)
    assert state["status"] == "verification_unavailable" and len(model.calls) == 1
    assert "semantic_skip_reason" not in state
    assert "PRIVATE_" not in json.dumps(public_completeness_report(state))


def test_auto_checker_outage_does_not_erase_real_content_findings():
    # The first check finds an unsupported claim; every call of the second fails.
    model = Model(answers=["A revised account."], failures_after_answer=["Not JSON", "Not JSON"])
    _, state, _ = check_supplied_text(model)
    assert state["status"] == "verification_unavailable" and state["corrections"] == 1
    assert "semantic_skip_reason" not in state
    assert steps(model.calls) == ["check", "answer", "check"]


@pytest.mark.parametrize("scope", ["on", "workflow"])
def test_explicit_on_and_workflow_never_inherit_context_only_fallback(scope):
    policy = completeness_policy(
        {}, "workflow" if scope == "workflow" else "chat_orchestration",
        semantic_review="on", allow_semantic_error_skip=scope != "workflow",
    )
    model = Model(failures=["Not JSON", "Not JSON"])
    _, state, _ = check_supplied_text(model, policy=policy)
    assert state["status"] == "verification_unavailable" and len(model.calls) == 2
    assert "semantic_error_policy" not in policy


def test_legacy_user_source_representation_upgrade_preserves_identity_and_allowance():
    policy = completeness_policy({}, "chat_orchestration", semantic_review="on")
    _, retained, _ = check_supplied_text(Model(set(SENTENCES)), policy=policy, evidence={})
    retained.update(status="checking", deterministic_status="pending", semantic_status="pending")
    retained.pop("claim_check", None)
    model = Model(set(SENTENCES))
    _, state, _ = check_supplied_text(model, policy=policy, saved_state=retained, legacy_evidence={})
    assert state["identity"] != retained["identity"]
    assert state["original"] == retained["original"] and state["corrections"] == retained["corrections"]
    assert state["checks"] == retained["checks"] + 1 and model.calls
    changed_request = {"approved_request": "A different message.", "instruction": "Rewrite it."}
    with pytest.raises(CompletenessError, match="completeness_checkpoint_mismatch"):
        check_supplied_text(
            Model(), policy=policy, saved_state=retained, legacy_evidence={}, instruction=changed_request,
            evidence={"user_provided_content": "A different message."},
        )


def test_context_only_eligibility_requires_declared_intent_and_actual_plain_text_plan():
    step = {
        "step_id": "draft", "enabled": True, "capability_id": "compose", "inputs": {},
        "arguments": {"content_intent": "transform_supplied_text", "response_policy": "available_information"},
        "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    }
    eligible = context_only_review_step_ids([step])
    assert eligible == frozenset(("draft",))
    for change in (
        {"capability_id": "document_analyze"},
        {"inputs": {"facts": {"binding": "gathered"}}},
        {"arguments": {"response_policy": "available_information"}},
        {"arguments": {"content_intent": "substantive", "response_policy": "available_information"}},
        {"arguments": {"content_intent": "transform_supplied_text", "response_policy": "complete_inputs"}},
        {"arguments": {
            "content_intent": "transform_supplied_text", "response_policy": "available_information",
            "visuals": ["diagram"],
        }},
        {"outputs": [{"name": "answer", "kind": "structured-v1"}]},
    ):
        eligible = context_only_review_step_ids([{**step, **change}])
        assert eligible == frozenset()
    eligible = context_only_review_step_ids([step, {
        "step_id": "search", "enabled": True, "capability_id": "web_search",
    }])
    assert eligible == frozenset()
