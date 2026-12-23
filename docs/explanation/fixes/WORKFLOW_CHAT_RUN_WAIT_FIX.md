# Workflow Waits on Its Own Work Fix

**Version:** 1.0.381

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
  nothing new writes only when to look next. A definition version 3 run that waits on its person is
  looked at every 10 minutes, and at its deadline. The person's decision puts the run back to work
  at once; the slow look is for a decision that was saved while the workflow's own record of it was
  not.
- **End.** The workflow's own wait ends at the limit of what it waits on, or after 24 hours when
  that states none. A definition version 3 run keeps its deadline. A wait on the person gets no new
  end.

### An output that gives no result

A background output that is gone, has no final result to read, or failed ends its task with a code:
`background_output_unreadable` or `background_output_failed`. Before, the workflow paused without a
code, and in definition versions 1 and 2 without an end. Its only choice was to cancel.

### Who may continue a paused run

What a run needs is compared with what the caller holds.

| The run needs | Chat scheduler (nothing) | Workflow worker (its principal) | The person's page (session) |
|---|---|---|---|
| Nothing | Yes | Yes | Yes |
| Roles, to read results from an external source | No | Yes | Yes |
| The person: an action step left to run, or an open question | No | No | Yes |

A workflow whose chat run needs the person cannot ask, so the task fails and says that, as soon as
the run first waits. Each read is still authorized when it is made.

### What a person sees

- While it waits: **Running: waiting on a calculation** (or a file, another run or a publication).
  No notice is sent.
- When it fails: the cause, in the task, the run and the chat. For example: "failed: the run reached
  its total time limit before all work could finish."
- A calculation stopped because its run ended says that in its own record, not that the person
  cancelled it.
- When a reply is written after the workflow it started has ended, the reply says it ended.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_waits.py` | New: the wait record, its looks and end, who may continue, and the verdict on a workflow's chat run. |
| `functions_orchestration_scheduler.py`, `functions_orchestration_field_requests.py` | The comparison replaces the check of the mark. A run past its deadline is closed even when its files need a session. |
| `functions_orchestration_execution.py`, `functions_tabular_generated_exports.py` | A calculation still running when its run ends is cancelled, and its record says who stopped it (`canceled_by`). A close by the scheduler is recorded in the run's ledger. |
| `functions_orchestration_recovery.py`, `functions_orchestration_continuation.py` | Both read the deadline with the time spent waiting on the person credited. |
| `functions_workflow_readiness.py`, `functions_workflow_runtime_worker.py`, `functions_workflow_runtime.py` | The look, the claim that lets one instance take it, and the scan. |
| `functions_workflow_execution.py`, `functions_workflow_structured_execution.py`, `functions_workflow_runtime_contract.py` | The gate carries its wait and keeps its id while the wait is the same. |
| `functions_workflow_chat_execution.py`, `functions_workflow_policy_errors.py`, `functions_orchestration_failures.py` | The chat run's code and sentence reach the task and the run. |
| `functions_workflow_runner.py` | The runtime alone writes a durable run's state. A cause that a task states passes the handler for results that could not be saved. |
| `functions_person_wait.py`, `functions_workflow_chat_delivery*.py` | Only a publication awaiting approval is an output review. The failure sentence covers every code of the harness's table, which holds the wording for use inside a sentence. |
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

A version 3 run that waits on its person was visited in every pass before, up to 720 times an hour
for one run. It is now looked at 6 times an hour, with one write of the workflow record each time.
These looks use the same two workers: 100 such runs take 600 of the 1,440 looks an hour, and with
more than 240 of them the time between two looks grows past 10 minutes.

## Validation

- `test_workflow_child_run_wait.py`: the saved control record and chat run of the failed workflow,
  with ids and names replaced. While the calculation runs, an hour of scans writes neither the
  control record nor the run record, and sends no notice. When it ends, the run continues. When it
  never ends, the cause reaches the task and the chat.
- The same file runs the saved case through the workflow's own task: an agent step whose result is
  kept, then a calculation. The runtime, the workflow's identity and the reader that checks each
  result are the real ones; the agent's reply, the model and storage are stand-ins.

  | The same paused run, its calculation finished | Result |
  |---|---|
  | With the earlier guard (before) | Three looks leave it waiting. At its deadline it fails with `run_timeout`. |
  | With the comparison (after) | The next look continues it. The agent's result is read again and the run completes. |
  | With an action step left to run | It is closed with `person_needed_in_workflow`, and the action does not run. |
  | The kept result opened without the workflow's identity | Refused. |
- Also there, through the real runner: a background output that never ends, that can no longer be read
  or that failed, fails its task with that cause.
- `test_orchestration_waits.py`: the look times, the ends, and the comparison.

## Limitations

- Until 1.0.426 a failed step inside a workflow's chat run ended the task. It now gets the next
  attempts a chat run gets ([One Follower for Every Run](ORCHESTRATION_ONE_FOLLOWER_FIX.md)).
- A workflow without saved checkpoints waits up to ten minutes, as before, because it holds its worker.


## Related

- [Durable Workflow Execution](../features/WORKFLOW_DURABLE_EXECUTION.md)
- [Scheduler Person Waits](ORCHESTRATION_SCHEDULER_PERSON_WAITS_FIX.md)
