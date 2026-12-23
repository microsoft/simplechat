# functions_workflow_runtime_contract.py
"""What every part of the durable workflow runtime agrees on: states, gates, conflicts and bounds.

The journal, the runtime store, the result store and the Repeat state all use these definitions,
so they live below all four. Nothing here reads or writes storage.
"""

import json
import math
from copy import deepcopy

from functions_artifact_publication_status import public_publication_status
from functions_m365_workflow_binding import M365_WAITING_STATES
from functions_orchestration_waits import is_wait
from functions_workflow_limit_policy import WORKFLOW_REPEAT_ITERATIONS_MAX


MAX_CONTROL_BYTES = 512 * 1024
MAX_GATE_BYTES = 16 * 1024
CLAIM_STATES = frozenset({"queued", "running"})
WAITING_STATES = frozenset({"waiting_approval", "waiting_output", "waiting_recovery", "paused"}) | M365_WAITING_STATES
TERMINAL_STATES = frozenset({"completed", "completed_partial", "failed", "invalid", "incomplete", "cancelled", "skipped"})
RESUMABLE_STATES = frozenset({"failed", "invalid", "incomplete"})
ALL_STATES = CLAIM_STATES | WAITING_STATES | TERMINAL_STATES | frozenset({"cancelling"})
FORBIDDEN_PAYLOAD_KEY_PARTS = ("token", "secret", "password", "connection")
FORBIDDEN_GATE_KEY_PARTS = FORBIDDEN_PAYLOAD_KEY_PARTS + ("prompt", "result", "payload", "content", "raw")
GATE_ALLOWED_KEYS = frozenset({
    "execution_id", "node_id", "iteration_path", "definition_revision",
    "id",
    "kind",
    "unit_id",
    "input_digest",
    "attempt",
    "reason",
    "choices",
    "references",
    "title",
    "summary",
    "created_at",
    "expires_at",
    "output_ref",
    "output_status",
    "correlation_id",
    "provider",
    "retryable",
    "metadata",
    "publication",
    "reason_code",
    "repeat",
    # What a wait on the run's own work is on, and its end, from 1.0.376 (functions_orchestration_waits).
    "wait",
    "error", "error_code", "failure_phase", "effect_certainty", "terminal_failure",
    "correlation_reference", "provider_status", "provider_error_type",
    "model_protocol", "request_stage", "missing_capability", "request_outcome",
    # The failing exception's class name, from 1.0.207 (functions_workflow_policy_errors).
    "exception_type",
})
GATE_KIND_BY_STATE = {
    **{state: "pause" for state in M365_WAITING_STATES},
    "waiting_approval": "approval",
    "waiting_output": "output",
    "waiting_recovery": "recovery",
    "paused": "pause",
}
CHOICES_BY_GATE_KIND = {
    "approval": frozenset({"approve", "reject"}),
    "recovery": frozenset({"retry", "cancel"}),
    "pause": frozenset({"resume", "cancel"}),
    "output": frozenset(),
}
NEXT_STATE_BY_DECISION = {
    ("approval", "approve"): "queued",
    ("approval", "reject"): "cancelled",
    ("recovery", "retry"): "queued",
    ("recovery", "cancel"): "cancelled",
    ("pause", "resume"): "queued",
    ("pause", "cancel"): "cancelled",
    ("pause", "continue_repeat"): "queued",
}


class WorkflowRuntimeConflict(RuntimeError):
    """A safe, expected conflict caused by stale state, ownership, or input."""

    # Refusals of the record a task wrote: the same task writes the same record again, so they
    # repeat on the same inputs (from 1.0.207). Ownership and concurrency conflicts pass. Kept on
    # the class, so code that loads the class alone has it.
    RECORD_CONFLICT_CODES = frozenset({"identity_mismatch", "invalid_identity", "invalid_payload", "payload_too_large"})

    def __init__(self, code, public_message="Workflow runtime changed. Reload and try again."):
        self.code = code
        self.public_message = public_message
        # Read by the workflow failure facts (functions_workflow_policy_errors), from 1.0.207.
        self.repeats_on_same_inputs = isinstance(code, str) and code in self.RECORD_CONFLICT_CODES
        super().__init__(public_message)


RuntimeConflict = WorkflowRuntimeConflict


def _valid_id(value, *, max_length=256):
    return (
        isinstance(value, str)
        and 0 < len(value) <= max_length
        and value == value.strip()
        and not any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value)
    )


def _require_id(value, name, *, max_length=256):
    if not _valid_id(value, max_length=max_length):
        raise RuntimeConflict("invalid_identity", f"{name} is required.")
    return value


def _json_check(value, *, depth=0):
    if depth > 64:
        raise RuntimeConflict("invalid_payload", "Workflow runtime payload is too deeply nested.")
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if isinstance(value, list):
        for item in value:
            _json_check(item, depth=depth + 1)
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for item in value.values():
            _json_check(item, depth=depth + 1)
        return
    raise RuntimeConflict("invalid_payload", "Workflow runtime payload must be finite JSON.")


def _json_bytes(value):
    _json_check(value)
    try:
        return json.dumps(
            value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RuntimeConflict("invalid_payload", "Workflow runtime payload must be finite JSON.") from exc


def _bounded_json_copy(value, *, max_bytes=MAX_CONTROL_BYTES):
    copied = deepcopy(value)
    if len(_json_bytes(copied)) > max_bytes:
        raise RuntimeConflict("payload_too_large", "Workflow runtime payload is too large.")
    return copied


def _has_forbidden_key(value, forbidden_parts, *, allow_ref_suffix=False):
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = key.lower()
            safe_reference_key = allow_ref_suffix and (lowered.endswith("_ref") or lowered.endswith("_refs"))
            if any(part in lowered for part in forbidden_parts) and not safe_reference_key:
                return True
            if _has_forbidden_key(item, forbidden_parts, allow_ref_suffix=allow_ref_suffix):
                return True
    if isinstance(value, list):
        return any(_has_forbidden_key(item, forbidden_parts, allow_ref_suffix=allow_ref_suffix) for item in value)
    return False


def _validate_gate(gate, state):
    expected_kind = GATE_KIND_BY_STATE[state]
    if not isinstance(gate, dict):
        raise RuntimeConflict("invalid_gate", "Workflow runtime gate is invalid.")
    if set(gate) - GATE_ALLOWED_KEYS:
        raise RuntimeConflict("invalid_gate", "Workflow runtime gate contains unsupported fields.")
    if _has_forbidden_key(gate, FORBIDDEN_GATE_KEY_PARTS, allow_ref_suffix=True):
        raise RuntimeConflict("invalid_gate", "Workflow runtime gate contains unsafe fields.")
    gate_id = _require_id(gate.get("id"), "gate_id")
    kind = gate.get("kind")
    if kind != expected_kind:
        raise RuntimeConflict("invalid_gate", "Workflow runtime gate kind does not match state.")
    choices = gate.get("choices")
    repeat_limit = gate.get("reason_code") == "repeat_iteration_limit"
    allowed_choices = frozenset({"continue_repeat", "cancel"}) if repeat_limit else CHOICES_BY_GATE_KIND[kind]
    if repeat_limit:
        if kind != "pause" or choices != ["continue_repeat", "cancel"]:
            raise RuntimeConflict("invalid_gate", "Repeat continuation requires its exact exhaustion gate.")
        validate_repeat_gate_summary(gate.get("repeat"))
    elif "repeat" in gate:
        raise RuntimeConflict("invalid_gate", "Repeat state requires an exhaustion gate.")
    if choices is None:
        choices = sorted(allowed_choices)
    if not isinstance(choices, list) or any(not _valid_id(choice, max_length=64) for choice in choices):
        raise RuntimeConflict("invalid_gate", "Workflow runtime gate choices are invalid.")
    if set(choices) - allowed_choices:
        raise RuntimeConflict("invalid_gate", "Workflow runtime gate choices are not allowed.")
    if state in M365_WAITING_STATES and (
        gate.get("reason_code") != "m365_authorization" or choices != ["cancel"]
    ):
        raise RuntimeConflict("invalid_gate", "Microsoft 365 authorization must use its dedicated approval or sign-in flow.")
    if kind != "output" and not choices:
        raise RuntimeConflict("invalid_gate", "Workflow runtime gate choices are required.")
    if kind == "output" and choices:
        raise RuntimeConflict("invalid_gate", "Output gates cannot declare human approval choices.")
    if "wait" in gate and not is_wait(gate["wait"]):
        raise RuntimeConflict("invalid_gate", "The wait of a workflow runtime gate is invalid.")
    normalized = _bounded_json_copy({**gate, "id": gate_id, "kind": kind, "choices": choices}, max_bytes=MAX_GATE_BYTES)
    if "publication" in normalized:
        normalized["publication"] = public_publication_status(normalized["publication"])
    return normalized


REPEAT_SUMMARY_FIELDS = frozenset({
    "execution_id", "node_id", "completed_iteration", "next_iteration", "batch_number", "batch_size",
    "batch_usage", "completed_count", "exhaustion_count", "continuation_count", "state", "partial",
})


def repeat_summary(head):
    return {
        **{name: deepcopy(head[name]) for name in REPEAT_SUMMARY_FIELDS if name in head},
        "completed_iteration": head["completed_count"] - 1,
    }


def validate_repeat_gate_summary(value):
    if (
        not isinstance(value, dict) or set(value) != REPEAT_SUMMARY_FIELDS
        or any(not isinstance(value.get(name), str) or not value[name] for name in ("execution_id", "node_id"))
        or any(type(value.get(name)) is not int or value[name] < 0 for name in (
            "completed_iteration", "next_iteration", "batch_number", "batch_size", "batch_usage",
            "completed_count", "exhaustion_count", "continuation_count",
        ))
        or not 1 <= value["batch_size"] <= WORKFLOW_REPEAT_ITERATIONS_MAX
        or value["batch_usage"] != value["batch_size"]
        or value["next_iteration"] != value["completed_count"]
        or value["completed_iteration"] + 1 != value["next_iteration"]
        or value["state"] != "waiting_manual_continue" or type(value["partial"]) is not bool
    ):
        raise WorkflowRuntimeConflict("invalid_repeat_gate")
    return value


def log_repeat_event(store, decision):
    # Logging initialization depends on application configuration; use the existing
    # logger only after an authoritative journal decision has committed.
    from functions_appinsights import log_event

    event = "workflow_repeat_manually_continued" if decision.get("choice") == "continue_repeat" else "workflow_repeat_batch_exhausted"
    log_event(
        f"[WORKFLOW_SCHEDULER] {event}",
        extra={
            "event_name": event, "event_id": decision["event_id"],
            **{name: value for name, value in store.identity.items() if name in {"workflow_id", "run_id", "scope_type", "scope_id"}},
            **{name: decision[name] for name in ("execution_id", "node_id", "gate_id", "request_id", "actor_user_id", "decided_at") if name in decision},
            **{name: value for name, value in (decision.get("repeat") or {}).items()
               if name in {"batch_number", "batch_size", "completed_count", "exhaustion_count", "continuation_count"}},
        },
    )
