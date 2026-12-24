# functions_workflow_structured_execution.py
"""Schema-2 operation boundaries using paged units rather than a growing control map."""

from collections import OrderedDict
from copy import deepcopy

from functions_analysis_access import AnalysisResultUnavailable
from functions_workflow_execution import (
    DurableWorkflowExecution,
    WorkflowSuspended,
    continued_wait,
    execution_fingerprint,
    log_workflow_unit_failure,
)
from functions_m365_approvals import M365ApprovalRequired
from functions_orchestration_waits import KIND_BACKGROUND_OUTPUT, KIND_PUBLICATION
from m365_interaction import M365SignInRequired
from functions_workflow_identity import workflow_execution_id
from functions_workflow_runtime_store import WorkflowRuntimeConflict
from functions_workflow_policy_errors import (
    WorkflowTaskPolicyError,
    safe_workflow_failure_summary,
    workflow_task_failure,
)
from functions_workflow_result_store import load_workflow_node_result, save_workflow_node_result


class StructuredWorkflowExecution(DurableWorkflowExecution):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("save_result", save_workflow_node_result)
        kwargs.setdefault("load_result", load_workflow_node_result)
        super().__init__(*args, **kwargs)
        self.node = None
        self.region_id = self.workflow["flow"]["id"]
        self.iteration_path = []
        self.iteration_inputs = []
        self.lineage_proof_cache = {"closures": OrderedDict(), "sources": {}}

    def set_node(self, node, region_id, *, iteration_path=None, iteration_inputs=None):
        self.node = node
        self.region_id = region_id
        if iteration_path is not None:
            self.iteration_path = deepcopy(iteration_path)
        if iteration_inputs is not None:
            self.iteration_inputs = deepcopy(iteration_inputs)

    def cursor(self):
        return {
            "region_id": self.region_id,
            "node_id": self.node["id"] if self.node else None,
            "execution_id": self.execution_id(),
            "iteration_path": deepcopy(self.iteration_path),
        }

    def check(self):
        record = self.lease.check()
        if self.store._now().isoformat() >= record["deadline_at"]:
            self.store.pause_execution_limit(self.lease.token, "deadline_exceeded")
            raise WorkflowSuspended("paused")
        return record

    def freeze_reference(self, reference, loader):
        key = ["reference", reference["id"]]
        row = self.store.journal_read("unit", key)
        snapshot = None
        if row:
            saved = row["payload"]
            snapshot = self.load_result(
                self.workflow, self.run_id, None, saved["result_ref"], **saved["selectors"],
            )
        value = loader(snapshot=snapshot)
        if row is None:
            root = self.workflow["flow"]["id"]
            selectors = {
                "node_id": root, "execution_id": workflow_execution_id(self.workflow, self.run_id, root),
                "iteration_path": [], "attempt": 1,
            }
            result_ref = self.save_result(self.workflow, self.run_id, None, value, settings=self.settings, **selectors)
            self.store.journal_commit(self.lease.token, "unit", key, {
                "state": "completed", "selectors": selectors, "result_ref": result_ref,
            }, immutable=True)
        return value

    def save_runtime_record(self, record):
        node_id = self.workflow["flow"]["id"]
        selectors = {
            "node_id": node_id, "execution_id": workflow_execution_id(self.workflow, self.run_id, node_id),
            "attempt": 1, "iteration_path": [],
        }
        reference = self.save_result(
            self.workflow, self.run_id, None, {"run_record": record}, settings=self.settings, **selectors,
        )
        return {"result_ref": reference, "selectors": selectors}

    def execution_id(self):
        return workflow_execution_id(
            self.workflow, self.run_id, self.node["id"] if self.node else self.workflow["flow"]["id"],
            self.iteration_path if self.node else [],
        )

    def _key(self, key):
        return [self.execution_id(), key]

    def unit(self, key):
        row = self.store.journal_read("unit", self._key(key))
        return deepcopy(row["payload"]) if row else {}

    def note_unit_effect(self, key):
        self.check()
        row = self.store.journal_read("unit", key)
        if row and row["payload"].get("state") == "running":
            self.store.journal_commit(
                self.lease.token, "unit", key, {**row["payload"], "effect_certainty": "possible"},
            )

    def note_unit_acted(self, key):
        """The running unit is about to start work the run does not own: never replay it blindly."""
        self.check()
        row = self.store.journal_read("unit", key)
        if row and row["payload"].get("state") == "running":
            self.store.journal_commit(
                self.lease.token, "unit", key,
                {**row["payload"], "effect_certainty": "possible", "replay_safe": False},
            )

    def unit_reviewed(self, key):
        """Whether the running unit's start is the one a person's recovery decision allowed."""
        self.check()
        row = self.store.journal_read("unit", key)
        return bool(row) and row["payload"].get("reviewed") is True

    def selectors(self, *, attempt=None):
        task_id = self.node.get("task_id") if self.node else None
        unit = self.unit(f"task:{task_id}") if task_id else {}
        return {
            "execution_id": self.execution_id(), "node_id": self.node["id"] if self.node else self.workflow["flow"]["id"],
            "iteration_path": deepcopy(self.iteration_path) if self.node else [],
            "attempt": attempt or unit.get("attempt") or 1,
        }

    def _save_payload(self, key, payload):
        task_id = self.node.get("task_id") if self.node else None
        return self.save_result(
            self.workflow, self.run_id, task_id, payload, settings=self.settings,
            **self.selectors(attempt=payload.get("attempt")),
        )

    def _saved(self, unit, key):
        task_id = self.node.get("task_id") if self.node else None
        payload = self.load_result(
            self.workflow, self.run_id, task_id, unit["result_ref"],
            **{**unit["selectors"]},
        )
        if (
            payload.get("unit_id") != key or payload.get("input_digest") != unit.get("input_digest")
            or payload.get("attempt") != unit.get("attempt")
        ):
            raise WorkflowRuntimeConflict("workflow_checkpoint_invalid")
        return payload["value"]

    def _pause(self, key, digest):
        if self.node:
            self.record_execution(state="paused", reason_code="inputs_changed")
        self.store.wait(self.lease.token, state="paused", gate={
            "id": execution_fingerprint([self.execution_id(), key, digest, "pause"]),
            "kind": "pause", "unit_id": key, "input_digest": digest, **self.selectors(),
            "definition_revision": self.workflow.get("definition_revision"),
            "reason": "Saved inputs changed. Cancel this run and start a new one.", "choices": ["cancel"],
        })
        raise WorkflowSuspended("paused")

    def pause_input(self, reason, *, code="workflow_input_unavailable"):
        if self.node:
            self.record_execution(state="paused", reason_code=code)
        self.store.wait(self.lease.token, state="paused", gate={
            "id": execution_fingerprint([self.execution_id(), code, reason]),
            "kind": "pause", "unit_id": self.node["id"] if self.node else "inputs",
            "input_digest": self.workflow.get("definition_revision") or "",
            **self.selectors(), "definition_revision": self.workflow.get("definition_revision"),
            "reason": reason, "choices": ["cancel"],
        })
        raise WorkflowSuspended("paused")

    def _gate(self, key, digest, attempt, kind, reason, inputs=None, failure=None):
        gate_id = execution_fingerprint([self.execution_id(), key, digest, attempt, kind])
        row = self.store.journal_read("decision", ["gate", gate_id])
        choice = "approve" if kind == "approval" else "retry"
        if row and all(row["payload"].get(name) == value for name, value in {
            "execution_id": self.execution_id(), "attempt": attempt, "input_digest": digest, "choice": choice,
        }.items()):
            return
        state = "waiting_approval" if kind == "approval" else "waiting_recovery"
        if self.node and self.node["kind"] == "task":
            self.record_execution(
                state=state, attempt=attempt,
                consumed_inputs=(inputs or {}).get("consumed_inputs") or [],
                reference_sources=(inputs or {}).get("references") or [],
                **safe_workflow_failure_summary(failure),
            )
            self._attempt(attempt, state=state, **safe_workflow_failure_summary(failure))
        self.store.wait(self.lease.token, state=state, gate={
            **safe_workflow_failure_summary(failure),
            "id": gate_id, "kind": kind, "unit_id": key, "input_digest": digest,
            **self.selectors(attempt=attempt), "reason": reason,
            "definition_revision": self.workflow.get("definition_revision"),
            "choices": ["approve", "reject"] if kind == "approval" else ["retry", "cancel"],
        })
        raise WorkflowSuspended(state)

    def record_execution(self, **fields):
        if self.node is None:
            return None
        previous = self.store.journal_read("execution", self.execution_id())
        if previous and previous["payload"].get("state") in {"succeeded", "completed", "skipped", "failed", "invalid", "incomplete"}:
            prior = previous["payload"]
            if fields.get("attempt", prior.get("attempt")) == prior.get("attempt") and fields.get("state") == prior.get("state"):
                if fields.get("workflow_result", prior.get("workflow_result")) != prior.get("workflow_result"):
                    raise WorkflowRuntimeConflict("immutable_attempt_conflict")
                return previous
        payload = previous["payload"] if previous else {
            "execution_id": self.execution_id(), "node_id": self.node["id"], "node_kind": self.node["kind"],
            "iteration_path": deepcopy(self.iteration_path), "region_id": self.region_id, "attempt": 0,
            **({"task_id": self.node["task_id"]} if self.node.get("task_id") else {}),
        }
        if previous and fields.get("attempt", payload["attempt"]) != payload["attempt"]:
            payload = {key: value for key, value in payload.items() if key not in {
                "workflow_result", "workflow_validation", "consumed_inputs", "completed_at", "started_at", "reason_code",
            }}
        return self.store.journal_commit(
            self.lease.token, "execution", self.execution_id(), {
                **payload, "iteration_inputs": deepcopy(self.iteration_inputs), **fields,
            },
            updates={"cursor": self.cursor()},
        )

    def run_unit(self, key, operation, *, inputs, replay_safe=False, approval=None):
        self.check()
        self.authorize_iteration()
        digest = execution_fingerprint(inputs)
        unit = self.unit(key)
        if unit and unit.get("input_digest") != digest:
            self._pause(key, digest)
        if unit.get("state") == "completed":
            self.note_parent_effect(self._key(key), replay_safe=bool(unit.get("replay_safe")))
            result = self._saved(unit, key)
            self.check()
            return result
        if unit.get("state") == "failed" and unit.get("terminal_failure"):
            raise WorkflowTaskPolicyError(
                unit.get("error_code") or "workflow_terminal_failure",
                unit.get("error") or "This workflow task failed with a non-retryable error.",
                **{
                    name: value for name, value in safe_workflow_failure_summary(unit).items()
                    if name not in ("error", "error_code")
                },
            )
        execution_row = self.store.journal_read("execution", self.execution_id()) if self.node else None
        if execution_row and execution_row["payload"].get("state") == "paused" and unit.get("state") != "completed":
            self.record_execution(state="queued", reason_code="")
        previous_attempt = int(unit.get("attempt") or 0)
        resuming_wait = unit.get("state") in {"waiting_m365", "waiting_output"}
        attempt = previous_attempt if resuming_wait else previous_attempt + 1
        task_operation = self.node is not None and key == f"task:{self.node.get('task_id')}"
        if task_operation:
            self.record_execution(
                state="queued", attempt=attempt,
                consumed_inputs=inputs.get("consumed_inputs") or [],
                reference_sources=inputs.get("references") or [],
            )
        reviewed = False
        if unit and unit.get("state") in {"running", "failed"} and (
            not unit.get("replay_safe") or previous_attempt >= 3
        ):
            self._gate(key, digest, previous_attempt, "recovery",
                       "Review any external effects before retrying the interrupted task.", inputs)
            reviewed = True
        if approval and approval.get("required") is True:
            self._gate(key, digest, attempt, "approval",
                       str(approval.get("message") or "Review this exact task attempt before execution.")[:1000], inputs)
        selectors = self.selectors(attempt=attempt)
        unit = {
            "state": "running", "attempt": attempt, "input_digest": digest,
            "replay_safe": bool(replay_safe), "selectors": selectors, "execution_id": self.execution_id(),
            # A try the runner asked for after this unit failed. A pass that resumes a wait, or a
            # unit a worker that is gone left running, is the same try (from 1.0.413).
            "try": int(unit.get("try") or 1) + (1 if unit.get("state") == "failed" else 0),
            # A person's decision holds for the start it allowed, until that start fails.
            **({"reviewed": True} if reviewed or (
                unit.get("reviewed") is True and unit.get("state") != "failed"
            ) else {}),
            **({"wait": unit["wait"]} if unit.get("wait") and unit.get("state") == "waiting_output" else {}),
        }
        if task_operation:
            admitted_by_condition = attempt == 1 and self.store.journal_read(
                "decision", ["control", self.execution_id()],
            ) is not None
            if not resuming_wait:
                self.store.journal_commit(
                    self.lease.token, "admission", [self.execution_id(), attempt],
                    {"execution_id": self.execution_id(), "attempt": attempt, "input_digest": digest},
                    admission=not admitted_by_condition, immutable=True,
                    updates={"cursor": self.cursor(), "phase": self.node["id"]},
                )
            self.record_execution(state="running", attempt=attempt, started_at=self.store._now().isoformat(),
                                  consumed_inputs=inputs.get("consumed_inputs") or [])
            self._attempt(attempt, state="running")
        self.store.journal_commit(self.lease.token, "unit", self._key(key), unit)
        self.report_running()
        self.authorize_iteration()
        try:
            result = self.invoke_unit_operation(self._key(key), operation, replay_safe=replay_safe)
        except (M365ApprovalRequired, M365SignInRequired):
            self.check()
            self.store.journal_commit(self.lease.token, "unit", self._key(key), {**unit, "state": "waiting_m365"})
            if task_operation:
                self.record_execution(state="paused", attempt=attempt, reason_code="m365_authorization")
                self._attempt(attempt, state="paused", reason_code="m365_authorization")
            raise
        except Exception as exc:
            self.check()
            self.authorize_iteration()
            # Every failure gets typed facts and a log record before any gate (from 1.0.207). A
            # task that cannot act outside its checkpoints (``replay_safe``) has effect certainty
            # ``none`` unless the journal recorded an effect; any other task's is ``possible``.
            # A unit that started work the run does not own is no longer replay-safe, whatever its
            # task's class (``note_workflow_effect``).
            unit.pop("wait", None)
            recorded = self.unit(key)
            replay_safe = bool(recorded.get("replay_safe", replay_safe))
            resolved_failure = workflow_task_failure(
                exc, task_effect="none" if replay_safe else "possible",
                recorded_effect=recorded.get("effect_certainty"),
            )
            gated = not replay_safe and resolved_failure.get("effect_certainty") in ("possible", "committed")
            self.store.journal_commit(self.lease.token, "unit", self._key(key), {
                **unit, **{name: recorded[name] for name in ("effect_certainty",) if name in recorded},
                "state": "failed",
                **resolved_failure,
                "replay_safe": bool(
                    replay_safe
                    or (
                        resolved_failure.get("terminal_failure") is False
                        and resolved_failure.get("effect_certainty") == "none"
                    )
                ),
            })
            if task_operation:
                self.record_execution(
                    state="failed", attempt=attempt, **resolved_failure,
                )
                self._attempt(
                    attempt, state="failed", **resolved_failure,
                )
            log_workflow_unit_failure(
                self.run_id, key, attempt, resolved_failure,
                decision="gate" if gated else "fail" if resolved_failure.get("terminal_failure") else "retry",
            )
            if gated:
                self._gate(
                    key, digest, attempt, "recovery",
                    "Review any external effects before retrying this failed attempt.",
                    inputs, failure=resolved_failure,
                )
            raise
        self.check()
        unit.pop("wait", None)
        reference = self._save_payload(key, {
            "unit_id": key, "input_digest": digest, "attempt": attempt, "value": result,
        })
        self.store.journal_commit(self.lease.token, "unit", self._key(key), {
            **unit, "state": "completed", "result_ref": reference,
        })
        return result

    def wait_for_m365(self, state):
        return super().wait_for_m365(state, selectors=self.selectors())

    def authorize_iteration(self):
        if any("iteration" in frame for frame in self.iteration_path):
            from functions_workflow_iterations import authorize_iteration_path

            try:
                authorize_iteration_path(
                    self.workflow, self.run_id, self.selectors(),
                    reader_user_id=self.store.read()["actor_user_id"], receipts=self.iteration_inputs,
                    store=self.store, load_result=self.load_result,
                )
            except AnalysisResultUnavailable:
                self.pause_input(
                    "This Repeat round's saved state could not be verified. Saved originals are retained.",
                    code="workflow_repeat_state_invalid",
                )

    def _attempt(self, attempt, **fields):
        row = self.store.journal_read("execution", self.execution_id())
        payload = {**(row["payload"] if row else {}), "attempt": attempt, **fields}
        previous = self.store.journal_read("attempt", [self.execution_id(), attempt])
        if previous and previous["payload"].get("state") not in {"running", "waiting_output", "pending", "waiting_approval", "waiting_recovery", "paused"}:
            if previous["payload"].get("workflow_result") != payload.get("workflow_result"):
                raise WorkflowRuntimeConflict("immutable_attempt_conflict")
            if fields.get("state") not in {previous["payload"]["state"], "waiting_recovery"}:
                raise WorkflowRuntimeConflict("immutable_attempt_conflict")
            return previous
        return self.store.journal_commit(
            self.lease.token, "attempt", [self.execution_id(), attempt], payload,
        )

    def finish_node(self, **fields):
        row = self.record_execution(**fields, completed_at=self.store._now().isoformat())
        if self.node and fields.get("state") != "skipped":
            self._attempt(row["payload"]["attempt"], **{key: value for key, value in fields.items() if key != "attempt"})
        return row

    def snapshot(self, key):
        self.check()
        unit = self.unit(key)
        return self._saved(unit, key) if unit.get("state") == "completed" else None

    def invalidate_task(self, key):
        unit = self.unit(key)
        if unit:
            self.store.journal_commit(self.lease.token, "unit", self._key(key), {**unit, "state": "failed"})

    def replace_unit_result(self, key, value):
        unit = self.unit(key)
        if unit.get("state") != "completed":
            raise WorkflowRuntimeConflict("workflow_checkpoint_unavailable")
        reference = self._save_payload(key, {
            "unit_id": key, "input_digest": unit["input_digest"], "attempt": unit["attempt"], "value": value,
        })
        self.store.journal_commit(self.lease.token, "unit", self._key(key), {**unit, "result_ref": reference})

    def wait_for_publication(self, key, *, reference=None, publication=None, reason, retryable=False):
        control = self.check()
        unit = self.unit(key)
        waiting = publication is not None and publication["state"].startswith("waiting_")
        state = "waiting_output" if waiting else "paused"
        self.record_execution(state=state, reason_code=(publication or {}).get("reason_code") or "publication_unavailable")
        gate = {
            # One wait on the same publication is one gate, so its notice is raised once (from 1.0.381).
            "id": execution_fingerprint([
                self.execution_id(), unit.get("attempt"), key, state, publication, None if waiting else control["version"],
            ]),
            "kind": "output" if waiting else "pause", "unit_id": key,
            "input_digest": unit.get("input_digest") or "", **self.selectors(),
            "definition_revision": self.workflow.get("definition_revision"),
            "reason": reason, "choices": [] if waiting else ["resume", "cancel"] if retryable else ["cancel"],
        }
        if reference is not None:
            gate["references"] = [deepcopy(reference)]
        if publication is not None:
            gate["publication"] = deepcopy(publication)
        if waiting and reference is not None:
            gate["wait"] = continued_wait(
                KIND_PUBLICATION, [reference], previous=unit.get("wait"), now=self.store._now(),
                limit_at=control.get("deadline_at"),
            )
            unit["wait"] = gate["wait"]
            self.store.journal_commit(self.lease.token, "unit", self._key(key), unit)
        self.store.wait(self.lease.token, state=state, gate=gate)
        raise WorkflowSuspended(state)

    def wait_for_output(self, key, references, *, kind=KIND_BACKGROUND_OUTPUT, waits_on=None, awaited=None):
        """As DurableWorkflowExecution's. The run's own deadline is the end of every wait."""
        unit = self.unit(key)
        wait = continued_wait(
            kind, references, previous=unit.get("wait"), now=self.store._now(), waits_on=waits_on, awaited=awaited,
            limit_at=self.check().get("deadline_at"),
        )
        unit["wait"] = wait
        if unit.get("state") == "running":
            unit["state"] = "waiting_output"
        self.store.journal_commit(self.lease.token, "unit", self._key(key), unit)
        self.record_execution(state="waiting_output", attempt=int(unit.get("attempt") or 1))
        self.store.wait(self.lease.token, state="waiting_output", gate={
            "id": execution_fingerprint([self.execution_id(), key, unit.get("attempt"), "output"]),
            "kind": "output", "unit_id": key, "input_digest": unit.get("input_digest", ""),
            **self.selectors(), "reason": "Waiting for the submitted output to finish.",
            "choices": [], "references": references, "wait": wait,
        })
        raise WorkflowSuspended("waiting_output")

    def may_recover_analysis_unit(self, task_id):
        unit = self.unit(f"task:{task_id}")
        attempt = int(unit.get("attempt") or 0) - 1
        gate_id = execution_fingerprint([
            self.execution_id(), f"task:{task_id}", unit.get("input_digest"), attempt, "recovery",
        ])
        row = self.store.journal_read("decision", ["gate", gate_id])
        return bool(row and row["payload"].get("choice") == "retry")
