# "Run It Now" Wait Gaps Fix

**Version: 1.0.331**

Fixed in version: **1.0.331**, recorded in `application/single_app/config.py`.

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
3. **The post-back had no text for a saved analysis.** Most agent and model tasks save an analysis, and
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
| `functions_orchestration_workflow_run_wait.py` | `run_only_answer_input` finds an answer given only a waited run, and `as_written_run_input` reads the planner's choice for it. `run_result_choice_problem` finds a missing or misplaced choice. `waited_run_consumers_valid` admits a `render_file` step of the answer's text. `waited_run_file_sources` names the runs a file holds. |
| `functions_orchestration_workflow_results.py` | `waited_run_final_text` reads the text to deliver; `authorize_waited_run_file` authorizes a file. |
| `functions_orchestration_composition.py` | Delivers the text as written, with no model call. |
| `functions_orchestration_bootstrap.py` | Every render, read, download and publication of a file asks `authorize_waited_run_file`. |
| `functions_orchestration_executor.py`, `functions_orchestration_failures.py`, `functions_orchestration_schema.py` | A file of an answer that never got the result is skipped with `workflow_run_file_not_made`, and the reply says so. |
| `functions_orchestration_execution.py`, `functions_orchestration_rendering.py` | Files are removed with an answer whose result changed. |
| `functions_orchestration_services.py` | A later turn gets no reference to a result of a plan that waited for a run. |
| `functions_orchestration_workflow_runs.py` | The reply's note for an answer delivered as written. A plan whose run step is dropped loses the choice with it. |
| `functions_orchestration_registry.py`, `functions_orchestration_checkpoints.py`, `functions_orchestration_plan_editing.py`, `OrchestrationRunView.tsx` | The `saved_run_result` argument, the unchanged fingerprint of a step without it, revisions of saved plans, and its row in the run view. |
| `functions_orchestration_planner.py` | Tells the planner that a file of the answer may use a waited run, and that the answer step states its choice. |

### When the answer is the run's own text

The answer step the final response selects can only show or work on the result when it:

1. is a `compose` step whose only input from this plan is a required binding to the waited run's `run` output.
   Results of earlier turns may be bound beside it;
2. declares one `text-v1` or `markdown-v1` output with no profile;
3. has no `visuals`, `workflows`, `tabular_requirement` or `annotation_provenance_input`.

"Run it and show me" and "run it and translate it" have this same shape, so the shape alone can't tell them
apart. The planner states which it is in the step's `saved_run_result` argument:

| Value | What the step does |
| --- | --- |
| `as_is` | Delivers the run's final text unchanged. No model reads the instruction. |
| `work_on` | Writes the answer from the result by following its instruction, as before. |

The argument is shown to the planner only when its catalog marks a workflow `waitable`. A new plan is checked
where it is validated, and a refusal goes back to the planner through the usual correction round:

| Refusal | When |
| --- | --- |
| `run_result_choice_missing` | A step that meets rules 1-3 states no choice. No default is assumed. |
| `argument_schema_invalid` | The value is not one of the two. |
| `run_result_as_is_not_applicable` | `as_is` on any other compose step. `work_on` there says what the step does anyway and is accepted. |

A plan saved before 1.0.331 has no choice and is written by its answer step, also when it is checked again for a
revision, where there is no planner to ask.

`as_is` also needs the wait to have ended with the result used, a run that completed in full, and a final text
output that was read whole. Otherwise the answer step writes as before.

`knowledge_basis` is not part of the rule. It says what a model may write from, and no model writes an `as_is`
answer. Requiring `sources` as well would have the step quietly rewrite a result the plan said to show.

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
- `test_orchestration_workflow_run_as_written.py`: each rule and refusal above, `work_on`, an older saved plan, and whole plans run to their reply.
- `test_orchestration_workflow_run_wait_render_file.py`: which plans wait, and the file's access, removal and
  skip, through whole plans.

The WF-02, WF-04 and WF-05 plans in these tests are the saved ones, scrubbed: step roles, inputs, outputs,
arguments and task facts are kept, and every id, name and text is replaced. They showed that each run-now
answer step also binds the earlier message that proposed the workflow, which is why rule 1 allows earlier
results. WF-02's saved plan also called the agent again, which 1.0.313 told the planner not to do and which
still keeps a plan from waiting, so its test plan leaves that step out.

## Validation

| Case | Before | After |
| --- | --- | --- |
| WF-05 | Saved with an unused Run as; never waited for | Saved without it; can be waited for |
| WF-02 | A file request kept the plan from waiting | The plan waits, answers and makes the file |
| Post after a wait that ran out | "finished with a saved analysis" | The run's final text |
| WF-04 | A model rewrote the note and dropped the times | The note, word for word, when the plan states `as_is` |

A workflow already saved with an unused Run as keeps it, and is still not waited for. Clear **Run as** in the
workflow editor.
