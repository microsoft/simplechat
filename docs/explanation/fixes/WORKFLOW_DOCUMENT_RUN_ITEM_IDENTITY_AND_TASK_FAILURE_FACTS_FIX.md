# Workflow Document Run Item Identity and Task Failure Facts Fix

**Version: 1.0.207**

Fixed in version: **1.0.207**, recorded in `application/single_app/config.py`.

## Issue

Every durable workflow task that runs an **Analyze** or **Compare** document action over a
document that did not come from File Sync failed on its first write, before it read the document
or called a model. The failure left no facts and no log record, and the run waited at a recovery
gate that asked the person to "Review any external effects before retrying this failed attempt",
for a task that had none.

Run 23 of the orchestration test set found it. The only two one-time hand-off workflows ever
accepted on the test deployment (TRIB-10, 19 documents each) both stopped this way on their first
For each item, 0.2 to 0.5 seconds after the item started, and sat at the gate for a day.

## Root cause

Three defects, one after the other.

1. **The document run item wrote File Sync's workspace under the journal's identity keys.**
   `_save_document_run_item` (`functions_workflow_runner.py`) records each document an Analyze or
   Compare task reads. It set the item's `scope_type` and `scope_id` from the document's File Sync
   details, which are `None` for a document chosen any other way. A durable run writes run items
   through its runtime journal, and the journal owns `scope_type` and `scope_id` as part of its
   identity (`personal` and the owner, or `group` and the group). `_runtime_record`
   (`functions_workflow_runtime_store.py`) refuses a record whose identity key holds anything else,
   with `WorkflowRuntimeConflict("identity_mismatch")`. So the first write of every such task
   failed. A File Sync document from another workspace would have failed the same way.
2. **A failure no policy names was recorded with no facts.** `run_unit`
   (`functions_workflow_structured_execution.py`, and the same block in
   `functions_workflow_execution.py`) projected only policy and model-endpoint errors into failure
   facts. Anything else gave an empty record and, for a task not marked replay-safe, a recovery
   gate.
3. **That gate raised past the runner's log.** The runner logs `[WORKFLOW_RUNNER] Task execution
   failed` in its `except Exception` handler. The gate raises `WorkflowSuspended`, a
   `BaseException`, from inside `run_unit`, so the handler never ran.

And replay safety was decided in one inline expression that counted a model task as replay-safe
only with **no** document action, so Analyze and Compare tasks always went to the gate.

Three existing tests stub `_initialize_document_run_items`, and the hand-off end-to-end test
replaces the whole dispatch, so no test ran the real write.

## Technical details

### Files modified

| File | Change |
|---|---|
| `functions_workflow_runner.py` | The document run item keeps File Sync's workspace in `file_sync_scope_type` / `file_sync_scope_id`. `_workflow_task_effect_free` derives replay safety from the task. `_queue_tabular_output_as_workflow_effect` records a possible effect before Analyze queues a background tabular run. |
| `route_backend_workflows.py` | **Resume failed items** reads the File Sync workspace from the new fields, and from `scope_type` / `scope_id` on items saved before 1.0.207. |
| `functions_workflow_policy_errors.py` | `workflow_task_failure` gives every exception typed facts. New allowlisted field `exception_type`. |
| `functions_workflow_structured_execution.py`, `functions_workflow_execution.py` | `run_unit` records the facts and one WARNING log record for every failed unit before any gate, and reads replay safety from the journal. `note_unit_acted` and `note_workflow_effect`. |
| `functions_workflow_runtime_store.py`, `functions_analysis_access.py` | Recovery gates may carry `exception_type`. `WorkflowRuntimeConflict` and `AnalysisResultUnavailable` state `repeats_on_same_inputs` themselves, so the failure facts import neither. |
| `functions_tabular_analysis.py` | `direct_tabular_plan_queues_output`, the one rule for when a plan queues a background run. |

### Failure facts

Every exception a task unit raises is now recorded on the unit, the execution, the attempt and
any gate with:

| Field | Value |
|---|---|
| `error_code` | The exception's own closed code (for example `identity_mismatch`), or `workflow_task_exception` |
| `error` | The exception's application-owned message, or a fixed one. Never arbitrary exception text. |
| `exception_type` | The exception's class name |
| `failure_phase` | `execution` (or the provider phase a model error already gives) |
| `effect_certainty` | `none` for an effect-free task, `possible` otherwise, or what the journal recorded |
| `terminal_failure` | `true` when the same inputs fail again: a runtime refusal of the record itself (`identity_mismatch`, `invalid_identity`, `invalid_payload`, `payload_too_large`) or an unavailable analysis source. Ownership and concurrency conflicts are not terminal. |

One record per failed unit: `[WORKFLOW_RUNTIME] Task unit failed.` at WARNING, with the hashed run
id, the unit's kind (`task`, never its ids), the attempt, the decision (`gate`, `fail` or
`retry`), the fields above and the traceback.

### Replay safety, derived from the task

`_workflow_task_effect_free` is the one place that decides whether a failure may be repeated:

- a **model** task with no chat capabilities, no Microsoft 365 source and no document action, or
  an **Analyze** or **Compare** action (new in 1.0.207);
- a **Merge** or a runtime document **choice**, on any runner;
- a chat-execution child, whose own checkpoints hold any uncertain effect.

Analyze and Compare qualify because a durable run owns their work end to end: each attempt has its
own analysis checkpoint binding, a new attempt links to the last as its successor and revokes its
writes, completed work units are reused and a unit left running is done again. In a background run
they create no chat artifacts. The one thing Analyze can start that the run does not own is a
background tabular output run; just before it queues one, `note_workflow_effect` marks the running
unit `effect_certainty: possible` and no longer replay-safe, so a later failure opens a recovery
gate instead of a retry.

An agent runner, chat capabilities, Microsoft 365 sources and a Search document action are not
effect-free and keep the gate.

### Runtime decisions

| Failure | Before | After |
|---|---|---|
| Effect-free task, failure that may pass | gate, no facts, no log (Analyze and Compare); retried (no action) | failed with facts and a log record; retried within the run's own retry setting and the runtime's three attempts |
| Effect-free task, failure that repeats | gate, no facts, no log | failed with facts (`terminal_failure: true`) and a log record, not retried |
| Task that may have acted | gate, no facts, no log | gate carrying the facts, and a log record |
| Policy or model-endpoint failure | facts, no log | the same facts, and a log record |

## Validation

### Reproduction

A copy of `test_workflow_handoff_end_to_end.py` that keeps the runner's real dispatch reproduced
the failure exactly: state `waiting_recovery`, gate "Review any external effects before retrying
this failed attempt.", first loop item, attempt 1, with
`WorkflowRuntimeConflict: Workflow runtime record identity does not match this journal.` raised
from `_save_document_run_item` through `_initialize_document_run_items`. On this branch the same
run writes its document run items and continues.

### Saved data

TRIB-10's two saved hand-off workflows have the same shape as the test's hand-off (the builder is
deterministic): a For each over 19 named documents with a current-item Analyze task, then a Collect
and a report. Their saved runs show `waiting_recovery` on attempt 1 of the first item, an attempt
record with no failure fields, and no log record. The two runs on the test deployment were left to
expire; neither was retried or cancelled.

### Tests

- `functional_tests/test_workflow_task_failure_facts.py` (new): a hand-off whose Analyze runs
  through the runner's real dispatch and real document run item writes, two documents, completes;
  each item keeps the journal's identity and empty File Sync fields. An unnamed failure in an
  effect-free task ends with facts and a log record and no gate; a failure that repeats is
  terminal; a task that recorded an effect waits at a gate that carries the facts; replay safety
  per task kind; failure facts are never empty.
- `functional_tests/test_workflow_handoff_end_to_end.py`: the fixture keeps the real dispatch
  for the new test.
- The existing workflow runtime, durable execution, hand-off, policy failure, loop, repeat,
  publication and route tests that touch the changed modules, one process per file.

### Not covered here

- A hand-off run past the document read on real infrastructure: no hand-off has completed on a
  deployment yet. Run TRIB-10 on the test deployment after this is deployed.
- Hand-off workflows still save `error_handling.retry_count: 0`, so a failure that may pass ends
  the run after one attempt (now with facts, and without a gate). Allowing retries there costs a
  run admission per attempt and so lowers the largest hand-off; it is a follow-up.
