# "Run It Now" Wait Gaps Fix

**Version: 1.0.409**

Fixed in version: **1.0.409**, recorded in `application/single_app/config.py`.

## Issue

[Run-now answers reflect the workflow run](RUN_NOW_ANSWER_REFLECTS_RUN_FIX.md) (1.0.313) left three gaps
from test run 26:

- **Some saved workflows could never be waited for** (WF-05, WF-02). A workflow saved from chat could carry
  a Microsoft 365 Run as user that none of its tasks used, and a request for the result as a file always
  kept the plan from waiting.
- **The chat post held no content** (every run-now case). When the wait ran out, or the plan couldn't wait,
  the result arrived as "finished with a saved analysis. Ask a follow-up question about it here."
- **The answer lost details the workflow had stated** (WF-04). A plan that only started a workflow and showed
  its result had a model write the finished note again, and the observation times were gone.

## Root cause

1. **Run as was checked in one direction only.** `_capability_errors` refused a proposal that needed
   `run_as: self` and lacked it, and accepted `self` on a proposal that didn't need it. The draft then stored
   the user as Run as, and `quick_run_eligibility` refuses any workflow with a Run as user.
2. **Only `compose` could use a waited run's result.** `waited_run_consumers_valid` refused every other
   reader, because an answer written from a workflow result is masked once that result is gone or the chat is
   no longer private, and a file would have carried the text past that masking.
3. **The post-back had no text for a saved analysis.** Agent and model tasks always save an analysis, and
   `_result_content` returned a fixed note for any result with one.
4. **The answer step always had a model write.** `adapter_compose` was given the run's text as notes and wrote
   an answer from them, also when the plan asked for nothing but that text.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `functions_orchestration_workflows.py` | `_run_as_need` decides from the typed task and agent facts whether a run needs a Run as user. The preparer clears `run_as` when it is certain that none does. An agent whose actions are unknown keeps it. |
| `functions_workflow_result_reader.py` | `final_output_text`: the run's final output as text, and whether it was cut. |
| `functions_workflow_chat_delivery.py`, `functions_workflow_chat_delivery_worker.py` | A saved-analysis run's final text is posted as the workflow wrote it. |
| `functions_orchestration_workflow_run_wait.py` | `as_written_run_input` decides whether the plan adds nothing. `waited_run_consumers_valid` admits a `render_file` step of the answer's text. `waited_run_file_sources` names the runs a file holds. |
| `functions_orchestration_workflow_results.py` | `waited_run_final_text` reads the text to deliver; `authorize_waited_run_file` authorizes a file. |
| `functions_orchestration_composition.py` | Delivers the text as written, with no model call. |
| `functions_orchestration_bootstrap.py` | Every render, read, download and publication of a file asks `authorize_waited_run_file`. |
| `functions_orchestration_executor.py`, `functions_orchestration_failures.py`, `functions_orchestration_schema.py` | A file of an answer that never got the result is skipped with `workflow_run_file_not_made`, and the reply says so. |
| `functions_orchestration_execution.py`, `functions_orchestration_rendering.py` | Files are removed with an answer whose result changed. |
| `functions_orchestration_services.py` | A later turn gets no reference to a result of a plan that waited for a run. |
| `functions_orchestration_workflow_runs.py` | The reply's note for an answer delivered as written. |
| `functions_orchestration_planner.py` | Says that a file of the answer may use a waited run, and that the server clears an unused Run as. |

### When the plan adds nothing

The answer is the run's own text when the step the final response selects:

1. is a `compose` step whose only input is a required binding to the waited run's `run` output;
2. declares one `text-v1` or `markdown-v1` output with no profile;
3. has no `visuals`, `workflows`, `tabular_requirement` or `annotation_provenance_input`;
4. has `knowledge_basis: sources`.

The wait must also have ended with the result used, the run must have completed in full, and its final output
must be text that was read whole. Otherwise the answer step writes as before. The step's instruction is a
model's text and is never read, so a request to change the result ("run it and translate it") that a plan
expresses only in the instruction also gets the text as written.

### Access

No new way to read a result was added. The text delivered as written and the text of the post are read by the
same reader as before, which authorizes the user and binds the result to its digest. A file made from a waited
run is authorized again on every read: the chat must still be the user's private chat, and the result must
still be readable by its digest. A result that changed or is gone makes the file unavailable; a storage fault
stays a fault and can be tried again.

### Tests

- `test_orchestration_workflow_proposal_run_as.py`: the WF-05 shape is saved with no Run as and can be waited
  for; a Microsoft 365 agent or model task keeps it.
- `test_workflow_chat_delivery_worker.py`: the post holds the final text; a long text is cut outside code
  blocks; a blocked text posts the blocked note; a run with no text output posts the old note.
- `test_orchestration_workflow_run_reads_saved_analysis.py`: the final text of the scrubbed WF-06 and WF-10 runs.
- `test_orchestration_workflow_run_as_written.py`: each condition above, and whole plans run to their reply.
- `test_orchestration_workflow_run_wait_render_file.py`: which plans wait, and the file's access, removal and
  skip, through whole plans.

The WF-02, WF-04 and WF-05 shapes in these tests are synthetic. They follow the recorded plan steps and tasks
of those runs, not the saved records themselves.

## Validation

| Case | Before | After |
| --- | --- | --- |
| WF-05 | Saved with an unused Run as; never waited for | Saved without it; can be waited for |
| WF-02 | A file request kept the plan from waiting | The plan waits, answers and makes the file |
| Post after a wait that ran out | "finished with a saved analysis" | The run's final text |
| WF-04 | A model rewrote the note and dropped the times | The note, word for word |

A workflow already saved with an unused Run as keeps it, and is still not waited for. Clear **Run as** in the
workflow editor.
