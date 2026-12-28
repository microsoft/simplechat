# Durable Workflow Execution

Implemented in version: **0.261.111**

Updated in version: **1.0.413**.

Application version tracking: `application/single_app/config.py`.

Structured control-flow integration in **0.261.116** adds an opt-in version-3
definition and execution-scoped, paged journal records. The ordered version-2
behavior described below remains supported. See
[Structured workflow control flow](WORKFLOW_STRUCTURED_CONTROL_FLOW.md).

## Purpose

Durable execution separates a workflow run from the browser request that
submitted it. Completed operation checkpoints, approval decisions, pending
output references, and the run's definition snapshot are stored in the existing
Cosmos and Blob infrastructure.

This is useful for multi-task work that may outlive a page, wait for a human
decision, or require a background result before the next task can begin. It
extends the existing runner; it is not a second workflow engine.

## Enable durable execution

In the V2 workflow editor, enable **Durable execution**. New native workflows
start with this option enabled. Existing workflows retain their stored setting;
an absent setting does not silently change legacy synchronous execution.

Task details can optionally require approval before execution. An approval
message explains what the reviewer should inspect. Task approvals require
durable execution.

The serialized definition remains version 2:

```json
{
  "definition_version": 2,
  "durable_execution": true,
  "tasks": [
    {
      "id": "review",
      "name": "Review findings",
      "type": "instructions",
      "instructions": "Explain the accepted findings.",
      "approval": {
        "required": true,
        "message": "Review the inputs before allowing this task to run."
      }
    }
  ]
}
```

Approvals are server-owned decisions about a specific task/input fingerprint.
Text in a document, generated result, or run-memory summary cannot approve a
task, change its destination, or enable additional tools.

## Submission and background processing

Durable workflows use the existing personal/group run endpoints. A submission
returns HTTP 202 with its queued run ID rather than keeping the request open
until the model finishes. Clients can include a stable `request_id` UUID so a
retry of the same submission identifies the same logical run.

The existing background scheduler discovers active durable runs. A small,
bounded worker pool executes independent runs while Cosmos leases arbitrate
ownership across processes. Waiting approvals release the worker; closing the
browser does not cancel or forget the run.

Scheduled workflows retain a single active run. An interval that becomes due
while the run is waiting does not start overlapping work. File Sync remains
part of the run's preparation and uses its existing authorization and trigger
rules.

## What is checkpointed

The private runtime journal stores small control metadata and immutable
references, not credentials or serialized Flask sessions. Full values use the
same scoped result store as task outputs.

Checkpoint boundaries include preparation, task invocation, final assistant
publication, and notification operations. The original workflow definition is
snapshotted at submission. Shared references are frozen and reauthorized on
continuation, and completed task outputs retain their exact producer identities
and consumption receipts.

On continuation, an unchanged completed checkpoint supplies its saved value
instead of invoking the model or tool again. Changed inputs cannot silently
reuse an old checkpoint. A later edit to the saved workflow is not substituted
into an existing run.

These are operation-boundary checkpoints. They do not reconstruct an unfinished
provider response or make an arbitrary external tool transactional.

## Run states and gates

| State | Meaning |
| --- | --- |
| `queued` | Accepted and waiting for a worker. |
| `running` | A live worker owns the execution lease. |
| `waiting_approval` | A task is blocked on an authorized human decision. |
| `waiting_output` | A submitted background operation has not produced the required final output. |
| `waiting_recovery` | An interrupted or failed operation may have performed external actions; review is required before replay. |
| `paused` | Changed inputs, unavailable access, an unmet Repeat batch limit, or an unsupported continuation needs attention. |
| `completed` / `completed_partial` | The normal output-validation policy determines the final deliverable outcome. |
| `failed` / `invalid` / `incomplete` | A task or deliverable requirement was not satisfied. |
| `cancelled` | Cancellation fenced further checkpoint/publication work. |
| `skipped` | File Sync found no changes and the existing continuation policy skipped execution. |

### Waiting on the person

From 1.0.194 every state that waits on a person's decision is reported as one typed
wait ([fix](../fixes/WAITING_ON_PERSON_STATE_FIX.md)): `waiting_approval` and the
Microsoft 365 approval states are `approval`, `waiting_recovery` is
`recovery_decision` (choices `retry` and `cancel`), `paused` is `paused` and
`awaiting_sign_in` is `sign_in`. `waiting_output` is `output_review` only when a
publication awaits its destination's approval (from 1.0.381). The
chat status row reports each as waiting on the person, and the run card offers
**Review and decide** for a recovery gate. When a run reaches a new gate, its owner
gets one `waiting_on_you` notification that links to the run; it is removed when
the gate changes or the run stops waiting.

### Waiting on the run's own work

From 1.0.381 a `waiting_output` gate carries a `wait`: what the run waits on
(a calculation, a file, another run or a publication), when the wait opened and
when it ends ([fix](../fixes/WORKFLOW_CHAT_RUN_WAIT_FIX.md)). Nobody has to act, so
it raises no notification, and the chat shows, for example, **Running: waiting on a
calculation**.

- The worker looks after 5, 10 and 20 seconds, then every 30. A look that finds
  nothing new writes only the time of the next one, `runtime_not_before`, on the
  workflow record.
- The wait ends at the limit of what it waits on, or after 24 hours when that states
  none. A definition version 3 run keeps its deadline. The task then fails with the
  code `wait_limit`.
- A background output that cannot be read, or that failed, fails its task at once with
  `background_output_unreadable` or `background_output_failed`.
- A task whose chat run needs the person's answer or session fails with the code
  `person_needed_in_workflow`, because a workflow has no page to ask on.
- A definition version 3 run that waits on its person is looked at every 10 minutes and at
  its deadline, in case a saved decision did not reach the workflow record.
- The worker's scan takes runs with work to do first, then waiting runs in the order
  their next look is due.

### When a task's chat run fails

From 1.0.413 a chat run that a task started is followed as a chat turn is
([fix](../fixes/ORCHESTRATION_ONE_FOLLOWER_FIX.md)):

- The next attempt runs with the workflow's own principal, up to the limit a chat has. The task
  returns the last attempt's outcome.
- An answer that states a gap is put to the planner, which may search again. The next plan must
  keep what the task requires.
- The unit's `try` counts the tries `retry_count` allows. Each is a new chat run with a new plan.
  A unit that resumes a wait, or that a lost worker left running, keeps its try and its run.
  The count is for the whole run, so a later pass does not plan a failed chat task again when none
  is left. Only a person's **Retry** at the recovery gate goes past it.
- When the chat run has ended and its reply is not in the conversation yet, because writing it failed or
  the worker was lost, the next pass or try writes it and returns the answer. It plans nothing.
- When the saved steps of the chat run show that one acted outside the conversation, or may have, the
  unit is no longer replay-safe. Its failure opens the recovery gate, as for any other task that may
  have acted. No new try is planned until a person has chosen **Retry** for that failure, whichever way
  the unit is reached. `person_needed_in_workflow` is a final failure and is not tried again.

### Human approval

Approving a task queues continuation of the same run. Rejecting it cancels that
run. The request includes the current journal version and gate ID, and a stable
decision request ID makes a repeated acknowledgment idempotent.

A decision from an old tab cannot approve a replacement gate. Current personal
ownership or group management rights are checked at the decision endpoint.
Readers without decision rights can inspect authorized progress but cannot
approve or resume it.

### Finite Repeat batches

[Repeat until](WORKFLOW_REPEAT_UNTIL.md) adds post-body state transitions in
**0.261.120**. Each block requires an explicit maximum for one automatic batch.
New runs must fit the separate administrator ceiling (default 25, range
1-1,000); admitted runs freeze that policy and authored batch size.

An unmet condition at the batch maximum creates a `paused` gate with
`reason_code: "repeat_iteration_limit"` and choices `continue_repeat` or
`cancel`. Ordinary Resume is not a batch grant. The decision is bound to the
exact exhausted transition, saved next state, gate/version, and request ID.
Replays and duplicate acknowledgments cannot grant extra batches.

Manual continuation grants the same batch size and resets only its usage.
Lifetime round indexes, accumulated execution admissions (at most 5,000), and
elapsed deadline (at most 86,400 seconds) remain intact. Human waiting counts
toward the deadline. The grant cannot repair invalid state, clear another
pause, approve body tasks, or authorize destination publication.

Committed rounds and before/after state remain reference-based and inspectable.
Exhaustion/continuation counters and audit records are durable; sanitized event
delivery is not a separate execution ledger or a promise of exactly-once
telemetry. Control Center workflow monitoring remains a separate future
capability.

### Readiness

Pending output is not task success. The run retains the original child-run
reference and waits for its producer's completion contract. It does not repeat
Analyze submission merely to obtain a newer status.

Completion alone is not enough to invent final data: a missing final
representation, failed output, or unsupported mixed-source continuation remains
explicitly unavailable or paused. Presentation summaries and diagnostic Markdown
are not substitutes for the authoritative final result.

### Recovery and cancellation

An interrupted operation with no possible external side effects can retry
within a bounded automatic attempt policy. Operations that may have performed
external actions require an explicit recovery decision. The warning remains
important even if the original worker disappeared before reporting an error.

Since **0.261.362**, application-owned input-budget and model-token configuration
refusals finish the task as failed instead of opening a generic recovery gate.
The task retains its safe reason and error code; an oversized request also keeps
its context-budget audit. These refusals do not retry automatically, even when
ordinary task retries are configured. The workflow's existing halt/continue
policy determines whether independent later tasks can run.

A refusal on a later model round does not undo or repeat earlier tool calls.
Worker interruption, unclassified operation failures, approval waits, and
uncertain external effects retain their existing explicit recovery safeguards.
Correcting the saved workflow and explicitly starting a new run leaves the
original failed run intact. Existing waiting runs are not migrated automatically.

Since **1.0.207**, every failed operation is recorded with typed facts
(`error_code`, `exception_type`, `failure_phase`, `effect_certainty`,
`terminal_failure`) on the unit, execution, attempt and any gate, and with one
`[WORKFLOW_RUNTIME] Task unit failed.` log record, before any gate opens. Whether
a failed task may be repeated is derived from the task: a model task with no chat
capabilities and no Microsoft 365 source, with no document action or an Analyze
or Compare action, a Merge, a runtime document choice and a chat-execution child
act only inside the run's checkpoints. Their failures finish the task (a failure
that repeats on the same inputs) or retry within the workflow's retry setting (one
that may pass) instead of opening a recovery gate. A unit that is about to queue
work the run does not own, such as a background tabular output run, first records
`effect_certainty: possible` and keeps the gate. See
[Workflow document run item identity and task failure facts](../fixes/WORKFLOW_DOCUMENT_RUN_ITEM_IDENTITY_AND_TASK_FAILURE_FACTS_FIX.md).
See [Workflow budget failure recovery](../fixes/WORKFLOW_BUDGET_FAILURE_RECOVERY_FIX.md)
and [Workflow tool failure status fix](../fixes/WORKFLOW_TOOL_FAILURE_STATUS_FIX.md).

Cancellation revokes the journal's execution ownership. It cannot undo a
previously completed email, upload, or third-party action. A delayed worker
cannot commit another task checkpoint after its lease is lost or the run is
tombstoned.

## Run memory and inspection

The run inspector shows the current gate, checkpoint units/attempts, progress,
and decision history. **Run memory** is a read-only projection of durable state,
not an editable Markdown file and not an authority for validation or approval.

Full task results continue to use their scoped, lineage-verified readers. Since
0.261.231 those readers don't re-check the documents a run read. Since 1.0.282 a
record reader verifies a result's lineage once, when it is opened, and checks
current access before every read. See
[For each and Collect](WORKFLOW_FOR_EACH_COLLECT.md).
Internal journal rows, lease tokens, request payloads, and checkpoint control
records are excluded from ordinary task-item lists.

Private lifecycle tombstones survive run cleanup. Deletion removes result
payloads without allowing a late worker to recreate the deleted run.

Since **0.261.305**, private cleanup also handles explicitly marked, empty HNS
directories, deleting them after their result files. If cleanup fails after a
workflow is marked for deletion, retry **Delete** to finish it; **Cancel** cannot
restore a tombstoned runtime. Deletion-fenced saved outputs are withheld from
history. See [Workflow deletion recovery](../fixes/WORKFLOW_DELETE_HNS_DIRECTORY_FIX.md).

## Runtime API

Use the corresponding personal or group prefix:

```text
GET  /api/user/workflows/<workflow_id>/runs/<run_id>/runtime
POST /api/user/workflows/<workflow_id>/runs/<run_id>/runtime/decision
POST /api/user/workflows/<workflow_id>/runs/<run_id>/runtime/resume
```

Group endpoints replace `user` with `group` and support the existing explicit
`group_id` query parameter. Selecting a group does not alter the user's active
workspace setting.

Runtime reads return a safe `runtime` projection and `can_decide`. Decisions
carry `expected_version`, `gate_id`, `choice`, and `request_id`. Resume requests
carry `expected_version` and `request_id`. Lease tokens are never client inputs.

## Implementation and verification

React V2 integration in **0.261.112** retains workflow token limits alongside
the shared catalog's image operation profiles and embedding policies.
Endpoint-bound agents retain both the model metadata used for workflow budgets
and the Custom connection's API type and configuration used for provider routing.
These describe separate concerns; neither replaces the other.

`functional_tests/test_model_token_limit_resolution.py` covers loading these
metadata families together, and `test_workflow_react_v2_integration.py` covers
the agent configuration resolver in global and per-user execution modes.
The native UI retains both saved Analyze result types and provider-aware image
editing types.

`functions_workflow_runtime_store.py` owns the Cosmos journal and renewable
lease. `functions_workflow_execution.py` provides operation-boundary checkpoints
around the existing dispatcher. `functions_workflow_runtime.py` handles
submission, runtime controls, and progress projections. From 1.0.283, the scheduler's
continuation of a run is in `functions_workflow_runtime_worker.py`, and the access
check both repeat is in `functions_workflow_execution_access.py`.

Functional coverage exercises recreated workers/stores, approval persistence,
input changes, interrupted external actions, stale decisions, cancellation,
claim races, checkpoint integrity, pending outputs, and private-record
visibility. Native V2 tests cover queued responses, run-memory/approval recovery
after reload, and explicit decision permissions.

No new Cosmos container or external workflow service is required. Structured
If/else, Run when, and restricted forward routing are available through the
version-3 List editor. Serial For each and exact Collect were added in
**0.261.117**, followed by finite Repeat until in **0.261.120**. M5A read-only
Flow and M5B accessible visual authoring remain separate later milestones.
