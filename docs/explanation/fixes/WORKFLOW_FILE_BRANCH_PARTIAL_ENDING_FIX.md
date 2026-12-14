# Workflow File Branch Partial Ending Fix

**Version: 1.0.211**

Fixed in version: **1.0.211**, recorded in `application/single_app/config.py`.

Related: [Workflow file deliverables](../features/WORKFLOW_FILE_DELIVERABLES.md),
[Chat orchestration workflow hand-off](../features/CHAT_ORCHESTRATION_WORKFLOW_HANDOFF.md).

## Issue

From 1.0.210 a hand-off makes the files the request asked for. A Word, PDF, Markdown or text
file is written first by its own content task, a model task, and then rendered by a file task.
If that content task failed (a model or provider error, a context limit, any exception), or
its output was not accepted, the whole run ended: the report was never delivered and neither
were the other files. In the run-23 four-file shape (two Word documents, a workbook and a
Markdown file), one failed content task cost all four files and the report.

The same held for any version 3 workflow with file tasks: one failed unit cost the whole result.

## Root cause

Error handling is set for the whole run (`error_handling.strategy`, `halt` or `continue`), and a
hand-off halts on the first error. The runner had three exits that ended the task loop on a
failure, and none knew that the failed task fed only files:

| Path | Failure | Before |
| --- | --- | --- |
| A | A task raised (after its attempts) | `raise`, the run ended `failed`. A hand-off's written-file content task runs before the report, so the report never ran. |
| B | A task's output failed its contract or completeness check | `break`, the run ended `invalid` or `incomplete`, with no message |
| C | A file task whose content task failed | `WorkflowInputError` at its input, then path A |
| D | A file task error that is not a typed refusal | path A |
| E | A refused render | already contained in 1.0.210, but the run ended `completed`, not partly complete |

`continue` did not help: the flow runner set `failed` for any task that did not succeed, and
`workflow_run_outcome` makes any failed task a failed run. So the rule has to be about where a
task sits in the flow, not the run-wide strategy.

## The rule

The flow compiler marks the **file branch**: every task node outside a loop that is a file task,
or whose saved outputs are read only by nodes on the branch. The readers come from the compiled
bindings (`dependencies`): tasks, joins, loop and Repeat exports, Collects, conditions and the
flow's own outputs. A task that anything else reads, the report among them, is never on it. This
is structural: no task names, formats, word lists or text.

A failure on the file branch is **contained**:

- The task is recorded failed with the typed facts its unit recorded (PR 2203); the runner does
  not raise or break, under either strategy.
- The flow runner remembers the node as contained instead of setting `failed`, and skips any
  file-branch task that reads it with reason `source_not_produced`. No model is called and no
  file task starts for content that does not exist.
- The file's outcome is `not_delivered` with reason `source_not_produced`, the closed `cause`
  (the content task's `error_code`, or `output_invalid` / `output_incomplete`) and the
  `source_task_id`.
- The run ends `completed_partial` when any outcome is `not_delivered` (only that state counts),
  and saves `partial_causes`: `files_not_delivered`, `accepted_partial_result` or both.

A failure off the branch still ends the run as before. A file-branch task that may have acted
outside the run still waits at the recovery gate (1.0.194); nothing is lost while it waits.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `functions_workflow_flow.py` | `_file_branch`; the compiled flow returns `file_branch` |
| `functions_workflow_flow_runner.py` | `contained`; skip a file-branch task that reads a contained node (`source_not_produced`); a contained node never sets `failed` |
| `functions_workflow_runner.py` | the replay, validation and failure exits do not stop on a file-branch task; its failure takes the unit's typed facts; `file_counts`, `partial_causes` and the `completed_partial` ending; both fields saved on the run record |
| `functions_workflow_deliverables.py` | `source_not_produced`, `cause`, `source_task_id`; one sentence per closed reason |
| `functions_orchestration_deliverables.py` | `delivery_notes(..., file_reasons=)`; chat plans keep their line |
| `functions_workflow_chat_delivery_worker.py` | counts only `not_delivered` in its log |
| `functions_workflow_chat_delivery_status.py` | projects `file_counts`; a finished row carries `files` |
| `functions_workflow_result_reader.py` | the follow-up `partial` flag reads `partial_causes` |
| `v2_ui/src/lib/workflowRunStatus.ts`, `WorkflowRunCard.tsx` | `files` on the row; "3 of 4 files made" |
| `config.py` | 1.0.211 |

### What chat says

The run's message carries the report, the cards of the files that were made, and one line per
missing file:

| Reason | Sentence |
| --- | --- |
| `render_refused` | Its content could not be made into this format. |
| `source_unavailable` | The result it is made from could no longer be read. |
| `source_not_produced` | The step that writes its content did not finish. |
| `task_failed` | Making the file failed. |
| `not_run` | The run ended before it was made. |

The run card shows **Partly completed** and "3 of 4 files made". A follow-up question reads
the report as whole unless the run accepted a partial result; before, any `completed_partial`
run added "The run completed partially, so its result may be incomplete."

### Limits

- Retrying only the missing file after the run ends is not supported: a partly completed run is
  terminal and its message is posted once. Ask for the file again in the chat.
- The recovery gate has no "continue without this file" choice yet (follow-up).
- Hand-off content tasks get no second attempt (`retry_count` 0; follow-up).
- File tasks inside a loop keep the run's own per-item rules.

### Testing

`functional_tests/test_workflow_file_branch_partial_ending.py` runs the real task sequence on a
durable store with a model stub:

- the file branch is the file and content tasks, not the report; content the run also outputs
  is not on it; a loop's file task is not on it;
- a failed content task: report delivered, file task never started, `source_not_produced` with
  cause `workflow_task_exception`, `completed_partial`, `partial_causes == ["files_not_delivered"]`;
- one of three files fails: the other two are delivered;
- every file fails: the report is still delivered;
- content not accepted (`output_invalid`);
- the `continue` strategy ends the same way;
- a refused render ends `completed_partial`; every file made ends `completed`;
- a failed report, or failed content the run also outputs, still halts the run.

`test_workflow_handoff_file_outputs.py` builds the hand-off with the real builder for the 1.0.210
outputs and for the run-23 four-file request (two Word, a workbook, Markdown) and checks that the
file branch is exactly the output tasks. Extended: `test_workflow_deliverable_outcomes.py` (reasons,
causes, sentences), `test_workflow_chat_delivery_status_route.py` (`files` on the row),
`test_workflow_handoff_result_reader.py` (the disclosure by `partial_causes`) and
`test_v2_workflow_run_status.mjs` (the count line).

## Validation

| | Before | After |
| --- | --- | --- |
| A content task fails in a four-file hand-off | run `failed`; no report, no files | run **Partly completed**; report and three files; one "Not delivered" line with the reason |
| A content task's output is not accepted | run `invalid`; no message | same as above, cause `output_invalid` |
| A refused render | run `completed` | run `completed_partial` |
| The report task fails | run `failed` | unchanged |

The run-23 case was checked through the real hand-off builder and compiler with the same four
outputs; no deployed run was made for this change.
