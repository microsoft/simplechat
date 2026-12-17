# Workflow Answers Delivered Fix

**Version:** 1.0.273
**Fixed in:** 1.0.273

## Issue

Saved workflows that had completed every day began to end **Incomplete**, and the run showed
"Task failed: Output requirements were not met" in place of the answer. The task had written a
full answer. Two scheduled workflows showed it on every run since their answers were first
checked claim by claim (1.0.201):

| Workflow | What the check found |
| --- | --- |
| A daily briefing written from selected documents | The line saying when the briefing was prepared, sometimes with a few statements about its own limits |
| A weekly summary of new documents | No statement that there were no new documents, in an answer that listed four |

## Root Cause

1. **A workflow had no way to deliver an answer with findings.** In chat, an answer the check
   leaves findings on is delivered with a note that states them
   (`answer_deliverable_with_gaps`). The workflow runner failed the task on any status other than
   `complete`. The check made claim by claim finds more than the check it replaced, so the gap
   began to fail ordinary runs.
2. **A statement about the run could never hold.** Such a statement is judged only against the
   run's record and the turn's context. A workflow's check was given neither.
3. **A request's condition was lost.** "Clearly state when no new documents are found" was listed
   as something every answer must provide.

An answer written from selected documents is never rewritten (`max_corrections: 0`), so for the
briefing one finding ended the run.

## Technical Details

### Files Modified

- `application/single_app/functions_answer_delivery.py` (new): what an answer's check does to the
  answer, shared by chat turns and workflow tasks: the last attempt's rule, the notes below the
  answer, and the local date and time the check is given.
- `application/single_app/functions_orchestration_final_attempt.py`,
  `application/single_app/functions_orchestration_composition.py`,
  `application/single_app/functions_orchestration_execution.py`: use the shared module in place of
  their own copies. What a chat turn does is unchanged.
- `application/single_app/functions_workflow_answer_check.py` (new): what is a workflow's own, the
  run's clock and record, and the task's outcome.
- `application/single_app/functions_workflow_runner.py`
  - `_check_workflow_completeness` marks the report `delivered_with_gaps` by chat's rules, keeps
    the last corrected answer, and gives the check the run's clock, record and inputs.
  - The task fails only when the check withholds the answer (`check_withholds`).
  - The run's reply states each task's findings below its answer.
- `application/single_app/functions_claim_check.py` (check version 11): an item keeps the condition
  the request puts on it (`only_when`). Where there is one, the labels call also returns
  `not_called_for`: the item, and the part of the answer that shows its case does not apply.
- `application/single_app/functions_task_completeness.py`: two counts for the run's log.
- `application/v2_ui/src/lib/taskCompleteness.ts`,
  `application/v2_ui/src/components/ui/TaskCompletenessDetails.tsx`,
  `application/single_app/static/js/workflow/completeness.js`: a delivered answer reads
  **Delivered with points to confirm**, not as one that needs revision.
- `application/single_app/config.py`: version 1.0.273.

### What happens to a task

| The check | Before | From 1.0.273 |
| --- | --- | --- |
| Passes | Succeeded | Succeeded |
| Leaves findings: something missing, unconfirmed, or stated otherwise by a source | Incomplete, answer withheld | Succeeded; the reply states the findings below the answer |
| The answer breaks its required format | Incomplete | Incomplete |
| The check could not finish | Incomplete, answer withheld | Succeeded; the reply says the check could not be completed |

The note is part of the run's reply only. A later task, and a file made from the output, are given
the answer without it.

### Rules worth knowing

- A chat turn delivers an answer whose check could not finish only on its last attempt, because an
  earlier attempt may do better. No attempt follows a workflow task's check, so a task is always on
  its last one.
- One note differs in its wording. Chat asks the person to add what only they can give in their next
  message; a workflow asks them to add it to the task's instructions.
- The server, not the model, decides that a conditional item is not called for: the part that shows
  it must be a claim of the answer, and that claim must hold against the evidence.
- The run's record lists the tasks up to the one writing the answer. A later task is left out,
  because the answer is read after that task has run.
- The run's start is the one saved with the run, so a resumed run gives its check the same time.
- A check saved by an earlier version goes on with the evidence it was made with. **Resume run** on a
  run that ended incomplete only because of its check therefore delivers the answer it already wrote,
  with no new model call.
- Chat uses the same claim check, so a conditional item is settled the same way there.

### Cost

No call is added. Where the answer makes a statement about the run, the call that checks it now
also carries the task's inputs.

## Testing

- `functional_tests/test_workflow_answers_delivered.py` (new) uses the shape of the two workflows'
  answers and findings with a stand-in model: delivery with the note, the same outcome and notes as a
  chat turn's last attempt for each kind of check result, a broken format that is still withheld, the clock and record, a corrected answer, resuming an earlier run, and conditional
  items that are settled, left open, or shown by a claim that does not hold.
- What a real model answers is measured only by runs of the deployed application.
- `functional_tests/test_workflow_handoff_end_to_end.py` skips its 200-document case. Its fixture
  model cannot answer the check, so the run used to end at its first task; now it goes on to
  authorize every saved record again at each read, which grows with the square of the documents.
  With the check passing, 10, 20 and 40 documents take 5, 15 and 55 seconds with this fix and
  without it. The case was a listed known failure before.

## Impact

- Workflows that ended **Incomplete** only because of their check now complete.
- Tasks after such a task run, where they were skipped before.
- An alert rule that matches incomplete runs no longer matches these.
