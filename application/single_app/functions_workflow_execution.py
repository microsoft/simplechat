# functions_workflow_execution.py
"""Step-boundary durable execution for the existing workflow runner."""

import hashlib
import json
import logging
import uuid
from contextvars import ContextVar
from copy import deepcopy

from functions_workflow_execution_context import (
    WorkflowSuspended, current_workflow_execution, workflow_execution_scope,
)
from functions_orchestration_failures import FAILURE_MESSAGES
from functions_orchestration_waits import (
    KIND_BACKGROUND_OUTPUT, WAIT_LIMIT_CODE, open_wait, wait_ended,
)
from functions_workflow_result_store import load_workflow_task_result, save_workflow_task_result
from functions_workflow_runtime_contract import WorkflowRuntimeConflict
from functions_workflow_policy_errors import (
    WorkflowStatedFailure,
    WorkflowTaskPolicyError,
    safe_workflow_failure_summary,
    workflow_task_failure,
)
from functions_m365_approvals import M365ApprovalRequired
from m365_interaction import M365SignInRequired

# The names other modules import from here, including those defined in functions_workflow_execution_context.
__all__ = [
    "DurableWorkflowExecution",
    "WorkflowSuspended",
    "WorkflowWaitEnded",
    "assert_workflow_execution_owned",
    "continued_wait",
    "current_workflow_execution",
    "durable_workflow_enabled",
    "execution_fingerprint",
    "log_workflow_unit_failure",
    "note_workflow_effect",
    "workflow_checkpoint_scope_guard",
    "workflow_execution_scope",
    "workflow_unit",
]


_operation = ContextVar("durable_workflow_operation", default=None)


def execution_fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


class WorkflowWaitEnded(WorkflowStatedFailure):
    """A wait on the run's own work reached its end and the work is still not done (from 1.0.381)."""

    def __init__(self):
        super().__init__(FAILURE_MESSAGES[WAIT_LIMIT_CODE], code=WAIT_LIMIT_CODE)


def continued_wait(kind, references, *, previous, now, waits_on=None, awaited=None, limit_at=None):
    """The record of a wait on the run's own work, or ``WorkflowWaitEnded`` when it is over."""
    wait = open_wait(
        kind, now=now, awaited=awaited if awaited is not None else references, waits_on=waits_on,
        limit_at=limit_at, previous=previous,
    )
    if wait_ended(wait, now):
        raise WorkflowWaitEnded()
    return wait


def durable_workflow_enabled(workflow):
    return workflow.get("durable_execution") is True


def _unit_kind(key):
    """The closed kind of a unit key (``task``, ``analysis-token`` ...), never its ids."""
    name = key[-1] if isinstance(key, (list, tuple)) and key else key
    kind = str(name or "").split(":", 1)[0]
    return kind if kind.replace("-", "").replace("_", "").isalnum() and len(kind) <= 40 else "other"


def log_workflow_unit_failure(run_id, key, attempt, failure, *, decision):
    """One WARNING record for every failed unit, with its typed facts (from 1.0.207).

    Until then a failure no policy named left no record anywhere: the gate it opened raised past
    the runner's own log (run 23, TRIB-10). Hashed run id, the unit's kind and closed codes only.
    """
    # Imported here, not at the top: this module and the policy contract import without any
    # application bootstrap (test_workflow_policy_failures.py), and the logger loads telemetry.
    from functions_appinsights import log_event, workflow_log_context

    log_event(
        "[WORKFLOW_RUNTIME] Task unit failed.",
        extra={
            **workflow_log_context(run_id=run_id if isinstance(run_id, str) else None),
            "unit_kind": _unit_kind(key), "attempt": int(attempt or 0), "decision": decision,
            **{
                name: failure[name] for name in (
                    "error_code", "exception_type", "failure_phase", "effect_certainty", "terminal_failure",
                ) if name in failure
            },
        },
        level=logging.WARNING,
        exceptionTraceback=True,
    )


def note_workflow_effect():
    """Record, before it happens, that the running unit is about to act outside its checkpoints.

    A unit whose task class is effect-free is retried after a failure. When such a unit is about
    to start work the run does not own (a queued background run), it is no longer replay-safe and
    its effect certainty becomes ``possible``, so a later failure opens a recovery gate instead of
    a retry (from 1.0.207).
    """
    parent = _operation.get()
    if parent:
        parent[0].note_unit_acted(parent[1])


def workflow_start_reviewed():
    """Whether a person reviewed the running unit's last attempt and asked for this start of it.

    True only for the start their decision allowed, and for a pass that takes that same start up
    again. A start the runner made on its own is not reviewed (from 1.0.426).
    """
    parent = _operation.get()
    return bool(parent) and parent[0].unit_reviewed(parent[1])


def workflow_unit(key, operation, *, inputs=None, replay_safe=False, approval=None):
    execution = current_workflow_execution()
    if execution is None:
        return operation()
    return execution.run_unit(
        key, operation, inputs=inputs or {}, replay_safe=replay_safe, approval=approval,
    )


def assert_workflow_execution_owned():
    execution = current_workflow_execution()
    if execution is not None:
        execution.check()


def workflow_checkpoint_scope_guard(record):
    """Mirror existing projections only while the authoritative journal is owned."""
    execution = current_workflow_execution()
    if execution is not None:
        execution.check()
        reference = execution.save_runtime_record(record)
        execution._update(execution.check(), {"run_record_ref": reference})


class DurableWorkflowExecution:
    """Journal operation results without replacing the workflow's task dispatcher."""

    def __init__(self, store, lease, workflow, run_id, *, settings=None,
                 save_result=save_workflow_task_result, load_result=load_workflow_task_result):
        self.store = store
        self.lease = lease
        self.workflow = workflow
        self.run_id = run_id
        self.settings = settings or {}
        # Set by the worker: called once, when this pass starts a unit's work (from 1.0.381).
        self.on_running = None
        self.save_result = save_result
        self.load_result = load_result

    def check(self):
        return self.lease.check()

    def unit(self, key):
        return deepcopy((self.check().get("units") or {}).get(key) or {})

    def save_runtime_record(self, record):
        return self.save_result(
            self.workflow, self.run_id, "runtime:run-record", {"run_record": record}, settings=self.settings,
        )

    def _update(self, record, updates):
        return self.store.update(self.lease.token, updates, expected_version=record["version"])

    def note_unit_effect(self, key):
        record = self.check()
        units = deepcopy(record.get("units") or {})
        if (units.get(key) or {}).get("state") == "running":
            units[key]["effect_certainty"] = "possible"
            self._update(record, {"units": units})

    def note_unit_acted(self, key):
        """The running unit is about to start work the run does not own: never replay it blindly."""
        record = self.check()
        units = deepcopy(record.get("units") or {})
        if (units.get(key) or {}).get("state") == "running":
            units[key].update(effect_certainty="possible", replay_safe=False)
            self._update(record, {"units": units})

    def unit_reviewed(self, key):
        """Whether the running unit's start is the one a person's recovery decision allowed."""
        return ((self.check().get("units") or {}).get(key) or {}).get("reviewed") is True

    def note_parent_effect(self, key, *, replay_safe):
        parent = _operation.get()
        if parent and parent[0] is self and parent[1] != key and not replay_safe:
            # Persist uncertainty on the enclosing operation *before* a nested
            # non-replay-safe unit starts. A later model rejection cannot erase it.
            self.note_unit_effect(parent[1])

    def invoke_unit_operation(self, key, operation, *, replay_safe):
        self.note_parent_effect(key, replay_safe=replay_safe)
        token = _operation.set((self, key))
        try:
            return operation()
        finally:
            _operation.reset(token)

    def fence_batch(self, operations):
        """Compose the workflow fence with a producer's own same-partition CAS."""
        record = self.check()
        replacement = {key: value for key, value in record.items() if not key.startswith("_")}
        replacement["write_nonce"] = uuid.uuid4().hex
        return [
            ("replace", (record["id"], replacement), {"if_match_etag": record["_etag"]}),
            *operations,
        ]

    def _saved(self, unit, key):
        payload = self.load_result(self.workflow, self.run_id, f"runtime:{key}", unit["result_ref"])
        if (
            payload.get("unit_id") != key or payload.get("input_digest") != unit.get("input_digest")
            or payload.get("attempt") != unit.get("attempt")
        ):
            raise WorkflowRuntimeConflict("workflow_checkpoint_invalid")
        return payload["value"]

    def _approval(self, record, key, digest, approval):
        if not approval or approval.get("required") is not True:
            return
        decisions = (record.get("memory") or {}).get("decisions") or []
        if any(
            decision.get("unit_id") == key and decision.get("input_digest") == digest
            and decision.get("choice") == "approve" for decision in decisions
        ):
            return
        gate = {
            "id": uuid.uuid4().hex, "kind": "approval", "unit_id": key,
            "input_digest": digest,
            "reason": str(approval.get("message") or "Review this task before allowing it to execute.")[:1000],
            "choices": ["approve", "reject"],
        }
        self.store.wait(self.lease.token, state="waiting_approval", gate=gate)
        raise WorkflowSuspended("waiting_approval")

    def _recovery(self, record, key, digest, reason):
        decisions = (record.get("memory") or {}).get("decisions") or []
        unit = (record.get("units") or {}).get(key) or {}
        attempt = int(unit.get("attempt") or 0)
        if any(
            decision.get("unit_id") == key and decision.get("input_digest") == digest
            and decision.get("choice") == "retry" and decision.get("attempt") == attempt
            for decision in decisions
        ):
            return
        self.store.wait(self.lease.token, state="waiting_recovery", gate={
            **safe_workflow_failure_summary(unit),
            "id": uuid.uuid4().hex, "kind": "recovery", "unit_id": key,
            "input_digest": digest, "attempt": attempt, "reason": reason,
            "choices": ["retry", "cancel"],
        })
        raise WorkflowSuspended("waiting_recovery")

    def may_recover_analysis_unit(self, task_id):
        record = self.check()
        key = f"task:{task_id}"
        unit = (record.get("units") or {}).get(key) or {}
        return unit.get("state") == "running" and any(
            decision.get("unit_id") == key
            and decision.get("input_digest") == unit.get("input_digest")
            and decision.get("attempt") == int(unit.get("attempt") or 0) - 1
            and decision.get("choice") == "retry"
            for decision in (record.get("memory") or {}).get("decisions") or []
        )

    def run_unit(self, key, operation, *, inputs, replay_safe=False, approval=None):
        record = self.check()
        digest = execution_fingerprint(inputs)
        units = deepcopy(record.get("units") or {})
        unit = units.get(key)
        if unit and unit.get("input_digest") != digest:
            self.store.wait(self.lease.token, state="paused", gate={
                "id": uuid.uuid4().hex, "kind": "pause", "unit_id": key,
                "input_digest": digest, "reason": "The saved task inputs changed. Cancel this run and start a new one.",
                "choices": ["cancel"],
            })
            raise WorkflowSuspended("paused")
        if unit and unit.get("state") == "completed":
            self.note_parent_effect(key, replay_safe=bool(unit.get("replay_safe")))
            result = self._saved(unit, key)
            self.check()
            return result
        if unit and unit.get("state") == "failed" and unit.get("terminal_failure"):
            raise WorkflowTaskPolicyError(
                unit.get("error_code") or "workflow_terminal_failure",
                unit.get("error") or "This workflow task failed with a non-retryable error.",
                **{
                    name: value for name, value in safe_workflow_failure_summary(unit).items()
                    if name not in ("error", "error_code")
                },
            )
        reviewed = False
        if unit and unit.get("state") in {"running", "failed"}:
            if not unit.get("replay_safe") or int(unit.get("attempt", 0)) >= 3:
                self._recovery(
                    record, key, digest,
                    "The previous attempt did not save a completion checkpoint. External actions may have occurred. "
                    "Review their outcome before explicitly retrying this task.",
                )
                reviewed = True
                record = self.check()
                units = deepcopy(record.get("units") or {})
        self._approval(record, key, digest, approval)
        previous = units.get(key) or {}
        attempt = int(previous.get("attempt") or 0)
        if previous.get("state") not in {"waiting_m365", "waiting_output"}:
            attempt += 1
        units[key] = {
            "state": "running", "attempt": attempt, "input_digest": digest,
            "replay_safe": bool(replay_safe),
            # A try the runner asked for after this unit failed. A pass that resumes a wait, or a
            # unit a worker that is gone left running, is the same try (from 1.0.426).
            "try": int(previous.get("try") or 1) + (1 if previous.get("state") == "failed" else 0),
            # A person's decision holds for the start it allowed, until that start fails.
            **({"reviewed": True} if reviewed or (
                previous.get("reviewed") is True and previous.get("state") != "failed"
            ) else {}),
            **({"wait": previous["wait"]} if previous.get("wait") and previous.get("state") == "waiting_output" else {}),
        }
        self._update(record, {"units": units, "phase": key})
        self.report_running()
        try:
            result = self.invoke_unit_operation(key, operation, replay_safe=replay_safe)
        except (M365ApprovalRequired, M365SignInRequired):
            record = self.check()
            units = deepcopy(record.get("units") or {})
            units[key]["state"] = "waiting_m365"
            self._update(record, {"units": units})
            raise
        except Exception as exc:
            record = self.check()
            units = deepcopy(record.get("units") or {})
            # Every failure gets typed facts and a log record before any gate (from 1.0.207).
            # A unit that started work the run does not own is no longer replay-safe, whatever its
            # task's class (``note_workflow_effect``).
            replay_safe = bool(units[key].get("replay_safe", replay_safe))
            resolved_failure = workflow_task_failure(
                exc, task_effect="none" if replay_safe else "possible",
                recorded_effect=units[key].get("effect_certainty"),
            )
            gated = not replay_safe and resolved_failure.get("effect_certainty") in ("possible", "committed")
            units[key].pop("wait", None)
            units[key].update(state="failed", **resolved_failure)
            if (
                resolved_failure.get("terminal_failure") is False
                and resolved_failure.get("effect_certainty") == "none"
            ):
                units[key]["replay_safe"] = True
            self._update(record, {"units": units})
            log_workflow_unit_failure(
                self.run_id, key, int(units[key].get("attempt") or 0), resolved_failure,
                decision="gate" if gated else "fail" if resolved_failure.get("terminal_failure") else "retry",
            )
            # Policy refusals must reach the runner's non-retryable failure path.
            # This never declares the operation replay-safe after earlier effects.
            if gated:
                self._recovery(
                    self.check(), key, digest,
                    "This task failed after it started. Review any external actions before retrying.",
                )
            raise
        self.check()
        payload = {"unit_id": key, "input_digest": digest, "attempt": attempt, "value": result}
        reference = self.save_result(
            self.workflow, self.run_id, f"runtime:{key}", payload, settings=self.settings,
        )
        record = self.check()
        units = deepcopy(record.get("units") or {})
        if units[key].get("attempt") != attempt:
            raise WorkflowRuntimeConflict("workflow_ownership_lost")
        units[key].pop("wait", None)
        units[key].update(state="completed", result_ref=reference)
        self._update(record, {"units": units})
        return result

    def cache(self, key, value):
        """Persist deterministic preparation data under the same ownership boundary."""
        return self.run_unit(key, lambda: value, inputs={}, replay_safe=True)

    def snapshot(self, key):
        record = self.check()
        unit = (record.get("units") or {}).get(key)
        if not unit or unit.get("state") != "completed":
            return None
        return self._saved(unit, key)

    def invalidate_task(self, key):
        """Keep its prior payload but require an explicit new attempt on resume."""
        record = self.check()
        units = deepcopy(record.get("units") or {})
        if key in units:
            units[key]["state"] = "failed"
            self._update(record, {"units": units})

    def prepared(self, key, operation):
        value = self.snapshot(key)
        return value if value is not None else self.run_unit(key, operation, inputs={}, replay_safe=True)

    def replace_unit_result(self, key, value):
        """Reconcile an already-submitted child result without repeating submission."""
        record = self.check()
        units = deepcopy(record.get("units") or {})
        unit = units.get(key)
        if not unit or unit.get("state") != "completed":
            raise WorkflowRuntimeConflict("workflow_checkpoint_unavailable")
        reference = self.save_result(
            self.workflow, self.run_id, f"runtime:{key}",
            {"unit_id": key, "input_digest": unit["input_digest"], "attempt": unit["attempt"], "value": value},
            settings=self.settings,
        )
        record = self.check()
        units = deepcopy(record.get("units") or {})
        units[key]["result_ref"] = reference
        self._update(record, {"units": units})

    def report_running(self):
        """Say once per pass that the run is working, when it starts work and not when it only looks."""
        report, self.on_running = self.on_running, None
        if report is not None:
            report()

    def wait_for_m365(self, state, *, selectors=None):
        record = self.check()
        self.store.wait(self.lease.token, state=state, gate={
            "id": uuid.uuid4().hex, "kind": "pause",
            "unit_id": record.get("phase") or "m365-authorization",
            "input_digest": record["definition_revision"],
            "reason_code": "m365_authorization", "correlation_id": self.run_id,
            "reason": "Waiting for Microsoft 365 approval or sign-in. Resolve it in Approvals or your Microsoft 365 connection settings.",
            "choices": ["cancel"], **(selectors or {}),
        })
        raise WorkflowSuspended(state)

    def wait_for_output(self, key, references, *, kind=KIND_BACKGROUND_OUTPUT, waits_on=None, awaited=None):
        """Release the run until the awaited work ends. The unit keeps when the wait opened and ends.

        Waiting again for the same thing is the same wait: one gate id and one end (from 1.0.381).
        Raises ``WorkflowWaitEnded`` once that end has passed.
        """
        record = self.check()
        units = deepcopy(record.get("units") or {})
        unit = units.setdefault(key, {})
        wait = continued_wait(
            kind, references, previous=unit.get("wait"), now=self.store._now(), waits_on=waits_on, awaited=awaited,
        )
        unit["wait"] = wait
        if unit.get("state") == "running":
            unit["state"] = "waiting_output"
        self._update(record, {"units": units})
        self.store.wait(self.lease.token, state="waiting_output", gate={
            "id": execution_fingerprint([self.run_id, key, unit.get("attempt"), "output"]),
            "kind": "output", "unit_id": key, "input_digest": unit.get("input_digest", ""),
            "reason": "Waiting for the required background output to finish.",
            "choices": [], "references": references, "wait": wait,
        })
        raise WorkflowSuspended("waiting_output")
