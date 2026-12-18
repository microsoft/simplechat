# Workflow Choose Task Resume Fix

**Version: 1.0.282**

Fixed in version: **1.0.282**, recorded in `application/single_app/config.py`.

## Issue

A durable workflow run failed when it resumed and reached a completed task whose document action is
**Choose at run time**, before any task had run in that pass. Durable runs resume after an approval,
a Microsoft 365 sign-in, a recovery decision or a worker restart. The run ended failed with
`UnboundLocalError`. The same happened for an older definition whose first task takes its document
action from the workflow.

Workflows drafted by the assistant are version 2 and durable, so they take this path. A version 3
(structured) workflow failed the same way.

## Root cause

`_execute_workflow_task_sequence` checks a completed task's saved choice again on resume, so a run
never reuses a decision whose sources or capabilities changed. That check read `resolved_workflow`,
a name the loop binds only while it prepares a task attempt, later in the same pass.

Naming the variable was not enough. The saved choice is fingerprinted on its inputs, and the check
did not build the same inputs as the original pass:

| Input | Original pass | Resume check |
|---|---|---|
| `goal` | the task's assembled prompt: instructions plus run time, earlier task output, shared reference data and output requirements | the task's bare instructions |
| `output_contract` | `None`, because the prepared task carries only its id, name and order | the task's output contract |

When they differed, the durable unit saw changed inputs and paused the run with "The saved task
inputs changed. Cancel this run and start a new one.", with cancel as the only choice. A test of
that version paused 10 of the 14 cases below. Only a plain first task with no output contract, run
time or earlier output fingerprinted the same.

## Technical details

### Change

The code that prepares a task attempt moved, unchanged, into one local function of
`_execute_workflow_task_sequence`, `prepare_task_attempt(task, task_index, document_selection_snapshots)`.
It resolves the runner, loads the task's inputs and assembles its prompt and prepared workflow. The
attempt calls it as before. The resume check calls it for a completed "choose" task and replays the
saved choice against that prepared workflow, with the model not allowed. The check runs inside its
own source fence, as an attempt does.

Whether a completed task's choice is checked is still decided from the workflow definition, so a
completed task with another document action does not load its inputs again on resume. A completed
"choose" task does: its earlier outputs, shared references and run time are read again, and their
access is checked again, on every resume.

Nothing else in the runner changed.

### Files modified

- `application/single_app/functions_workflow_runner.py`: `prepare_task_attempt`, used by the attempt
  and by the resume check.
- `application/single_app/config.py`: version 1.0.282.
- `functional_tests/test_workflow_choose_task_resume.py` (new).
- `functional_tests/fixtures/workflow_choose_task_waiting_runs.json` (new): runs waiting for
  approval, saved by the 1.0.277 runner.
- `functional_tests/cosmos_response_boundaries.json`: the runner's module digest.
- `functional_tests/test_workflow_task_document_actions.py`: its check that the per-task workflow
  is built inside the attempt's retry loop now follows the attempt's call to `prepare_task_attempt`.

## Validation

`test_workflow_choose_task_resume.py` imports the real runner and runs its task sequence under the
real durable execution controllers and runtime store. Only Cosmos containers, document enumeration
and source checks, the model and the selected document action are stand-ins. Each case runs a
workflow to an approval wait, releases the worker, approves, and resumes with a new execution.

| Case | Workflow |
|---|---|
| plain | version 2, first task "choose", second task waits for approval |
| output_contract | the "choose" task has an output contract |
| reads_earlier_output | the "choose" task reads an earlier task's output |
| run_time_context | the run has a run-time context |
| workflow_level_action | an older first task that takes the workflow's document action |
| all_of_them | earlier output, output contract and run time together |
| version 3 | a structured workflow, with and without an output contract on the "choose" task |
| waiting at deployment | each version 2 case above, from a run the 1.0.277 runner left waiting for approval |

Each case checks that the run does not pause or wait again, that the completed task's document
action is not run again, that the action-picking model is not called again, that only the waiting
task calls the task model, and that the resume check fingerprints the same inputs as the original
pass. For a run waiting at deployment, these are the inputs the 1.0.277 runner saved.

Two more checks cover what preparing a completed task again does, on version 2 and version 3 runs
with a shared reference:

- The resume check writes nothing. Every write and delete to the runtime and result stores is
  counted across the check's source fence: none. The reference is read only from its frozen
  snapshot (`freeze_reference` writes only when a reference is first frozen), and
  `flow_runner.resolve` reads saved results without writing. The check fingerprints the same
  inputs as the first pass, reference text included.
- A reference withdrawn before the resume is refused where every pass loads references, before
  any task, as before this fix: a version 2 run raises the typed `WorkflowInputError`, and a
  version 3 run pauses at its shared references. The completed task's check is not reached.

`task_stage` is set to `'runner'` at the start of every attempt and read only by that attempt's
error handling, so the check setting it to `'input'` cannot change a later task's reported stage.

| Runner | Result of the 14 cases |
|---|---|
| 1.0.277, unmodified | 14 failed with `UnboundLocalError` |
| 1.0.277 with only the name fixed | 10 failed, paused with cancel only; 4 passed |
| 1.0.282 | 14 passed |
