# Workflow Waits on Its Own Work Fix

**Version:** 1.0.421

## Issue

A workflow task can start a chat run, and that run can wait on a background calculation. In a test
run, such a workflow did nothing for two hours and then failed:

- The workflow looked at its chat run every few seconds, restarted itself each time and never moved.
  It did this 3,352 times.
- Each time, its owner got a notice that a workflow output was waiting for their review. There were
  at least 2,398 of them, and there was nothing to review.
- The run's status went back and forth between running and waiting.
- At the end the chat said "the run stopped before it finished". The cause, a time limit, was known
  to the chat run and was lost on the way.

## Root cause

| Cause | Where |
|---|---|
| The chat run was marked as needing the person's session. The workflow's worker runs under the workflow's own principal, which has the roles the results need, but the check only asked "is it marked", so the worker was refused as if it held nothing. | `functions_orchestration_scheduler.py` |
| A chat run was taken as ready at every look, whatever it was waiting for, so every look restarted the workflow. | `functions_workflow_readiness.py` |
| Every wait on an output was typed as a wait on the person. | `functions_person_wait.py` |
| Two writers wrote the run record's state: the runner and the runtime. | `functions_workflow_runner.py` |
| A chat run's failure became a general error, without its code. | `functions_workflow_chat_execution.py`, `functions_workflow_policy_errors.py` |
| A wait on the workflow's own work had no end of its own. | Both workflow engines |

## Technical details

### The rule

Every wait has an owner, a next look time and an end. `functions_orchestration_waits.py` holds that
once, for chat runs and workflows.

- **Owner.** A wait belongs to the server (a calculation, a file, another run, a publication) or to
  the person (an approval, a decision, a sign-in, a question). Only the second kind raises a notice.
- **Looks.** The server looks after 5, 10 and 20 seconds, then every 30 seconds. A look that finds
  nothing new writes only when to look next.
- **End.** The workflow's own wait ends at the limit of what it waits on, or after 24 hours when
  that states none. A definition version 3 run keeps its deadline. A wait on the person gets no new
  end.

### Who may continue a paused run

What a run needs is compared with what the caller holds.

| The run needs | Chat scheduler (nothing) | Workflow worker (its principal) | The person's page (session) |
|---|---|---|---|
| Nothing | Yes | Yes | Yes |
| Roles, to read results from an external source | No | Yes | Yes |
| The person: an action step left to run, or an open question | No | No | Yes |

A workflow whose chat run needs the person cannot ask, so the task fails and says that. Each read is
still authorized when it is made.

### What a person sees

- While it waits: **Running: waiting on a calculation** (or a file, another run or a publication).
  No notice is sent.
- When it fails: the cause, in the task, the run and the chat. For example: "failed: the run reached
  its total time limit before all work could finish."
- When a reply is written after the workflow it started has ended, the reply says it ended.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_waits.py` | New: the wait record, its looks and end, who may continue, and the verdict on a workflow's chat run. |
| `functions_orchestration_scheduler.py`, `functions_orchestration_field_requests.py` | The comparison replaces the check of the mark. A run past its deadline is closed even when its files need a session. |
| `functions_orchestration_execution.py` | A calculation still running when its run ends is cancelled. A close by the scheduler is recorded in the run's ledger. |
| `functions_orchestration_recovery.py`, `functions_orchestration_continuation.py` | Both read the deadline with the time spent waiting on the person credited. |
| `functions_workflow_readiness.py`, `functions_workflow_runtime_worker.py`, `functions_workflow_runtime.py` | The look, the claim that lets one instance take it, and the scan. |
| `functions_workflow_execution.py`, `functions_workflow_structured_execution.py`, `functions_workflow_runtime_contract.py` | The gate carries its wait and keeps its id while the wait is the same. |
| `functions_workflow_chat_execution.py`, `functions_workflow_policy_errors.py`, `functions_orchestration_failures.py` | The chat run's code and sentence reach the task and the run. |
| `functions_workflow_runner.py` | The runtime alone writes a durable run's state. |
| `functions_person_wait.py`, `functions_workflow_chat_delivery*.py` | Only a publication awaiting approval is an output review. The failure sentence covers every code of the harness's table. |
| `functions_orchestration_workflow_runs.py` | The reply reads the runs it names when it is written. |
| `application/v2_ui/src/lib/workflowRunStatus.ts`, `workflowHandoffs.ts`, `WorkflowProposalRunSummary.tsx` | The labels. |

### Workflow scan

The scan now takes runs with work to do first, then waiting runs in the order their next look is due.
Before, waiting runs shared one list with queued ones and held them back.

## Performance

For one application instance, which scans every 5 seconds and has two workflow workers. "Before" uses
the writes of one cycle as traced in the code: about ten to the control record, three to the run
record and one notice. "After" uses the shipped look times. These are calculated from the scan and
its limits, not measured under load.

| Waiting runs | Control writes an hour | Run record writes an hour | Notices an hour | Workflow record writes an hour |
|---|---|---|---|---|
| 1 | 7,200 → 0 | 2,160 → 0 | 720 → 0 | 720 → 122 |
| 10 | 14,400 → 0 | 4,320 → 0 | 1,440 → 0 | 1,440 → 1,204 |
| 100 | 14,400 → 0 | 4,320 → 0 | 1,440 → 0 | 1,440 → 1,440 |
| 1,000 | 14,400 → 0 | 4,320 → 0 | 1,440 → 0 | 1,440 → 1,440 |

Scan passes until a queued run is taken, with a free worker:

| Waiting runs ahead of it | Before | After |
|---|---|---|
| 0 | 1 | 1 |
| 40 | 21 | 1 |
| 1,000 | 501 | 1 |

A look takes one of the two workers, so one instance keeps the 30-second look for about 12 waiting
runs. With 100, the longest gap between two looks at the same run is about 4 minutes; with 1,000,
about 42 minutes. More instances shorten this. The total was limited in the same way before.

## Validation

- `test_workflow_child_run_wait.py`: the saved control record and chat run of the failed workflow,
  with ids and names replaced. While the calculation runs, an hour of scans writes neither the
  control record nor the run record, and sends no notice. When it ends, the run continues. When it
  never ends, the cause reaches the task and the chat. A step that acts as the person is never
  continued by the workflow.
- `test_orchestration_waits.py`: the look times, the ends, and the comparison.

## Limitations

- A failed step inside a workflow's chat run still ends the task. The next attempts a chat run gets
  are not yet available to workflows.
- A workflow without saved checkpoints waits up to ten minutes, as before, because it holds its worker.

## Related

- [Durable Workflow Execution](../features/WORKFLOW_DURABLE_EXECUTION.md)
- [Scheduler Person Waits](ORCHESTRATION_SCHEDULER_PERSON_WAITS_FIX.md)
