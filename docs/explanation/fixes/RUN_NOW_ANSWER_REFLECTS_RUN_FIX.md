# "Run It Now" Answer Reflects the Workflow Run Fix

**Version: 1.0.313**

Fixed in version: **1.0.313**, recorded in `application/single_app/config.py`.

## Issue

When a chat turn started a saved workflow ("run it now"), the answer didn't match what the workflow
did:

- With **Wait For Quick Workflows In Chat** on, the plan waited for the run, the run finished, and the
  answer then said the reviewers' findings, or the telemetry, were missing. The real result reached
  the chat only as a separate "Results from" post. (Run 26: WF-06, WF-10.)
- When the plan couldn't wait, it did the workflow's work again itself (its own agent calls, its own
  Word file) and wrote that the saved workflow "remains proposed… not yet created" or that its status
  was "not established". (Run 26: WF-02, WF-05.)
- "Run it now. I know there's no earlier week yet." right after saving a workflow was planned as a
  one-off agent call: no approval card, and the saved workflow never ran. (Run 26: WF-07.)

## Root cause

One failure class, three gaps.

1. **A plan couldn't read a saved-analysis result.** Agent and model tasks now always save an
   analysis (`workflow_result.analysis_result: true`). The result reader returned such tasks as saved
   analyses for Follow up and made no excerpts, and the plan's reader (`_reader_outcome`) treated any
   saved analysis as `analysis_only`, "a plan can't read yet". So a waited run that finished was
   released to the chat post-back (`posted`), and the answer step was given only the note "its result
   is posted to this chat separately". Every task of the WF-06 and WF-10 runs saved an analysis.
2. **The answer was told nothing typed about a run it couldn't read.** A plan that didn't wait gave
   its answer step no fact about the workflow it started, so the model filled the gap from the earlier
   proposal message in the conversation.
3. **The planner lacked two facts.** Its catalog didn't say which workflow this conversation had just
   saved, so "run it" was read as a one-off request; and nothing told it that a plan starting a workflow
   must not also do that workflow's work. The saved WF-02 and WF-05 plans state the reason in their
   assumptions: the run "does not expose its output to this plan", so the work was "prepared
   independently".

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `functions_workflow_result_reader.py` | `read_workflow_result(..., analysis_as_excerpts=False)`. With it, a saved-analysis task is excerpted from its authoritative output like any other task, counted in `analysis_excerpted`; the all-multi-parent-report refusal applies only without it. |
| `functions_orchestration_workflow_results.py` | The plan's reads and its authorization of stored result contexts use `analysis_as_excerpts=True`. |
| `functions_workflow_result_followup.py` | The result fence adds "Outputs: the saved analysis text each task wrote in this run." when `analysis_excerpted`. |
| `functions_orchestration_workflow_runs.py` | `workflow_run_answer_fact`: per run step, `workflow`, `saved`, `enabled`, `schedule`, `started`, `result` (where the result is), and `not_started` or `not_confirmed`. `started` comes from the step's recorded run, not its status; `null` means it can't be confirmed. No id or handle. |
| `functions_orchestration_workflow_run_outcomes.py` | The `result` codes. |
| `functions_orchestration_workflow_run_wait.py` | `reads_run_step`: whether a step is given a run's result, directly or in an answer written from it. |
| `functions_orchestration_executor.py` | Records each run step's fact in `context.workflow_run_outcomes`, also while the plan waits. A failed or stopped run step keeps its recorded run, which was dropped before, so the reply's note for a failed, cancelled or stopped waited run now appears. |
| `functions_orchestration_schema.py` | Plans run `workflow_run` steps right after workflow proposals, before every other step. A run step depends on nothing, so no edge moves. |
| `functions_orchestration_composition.py` | Each `compose` step gets `started_workflows` and `STARTED_WORKFLOWS_POLICY`; `in_this_answer` only for a step that reads the run; the claim check reads the facts as a source. |
| `functions_orchestration_workflow_context.py` | The catalog query reads `origin.conversation_id`; an entry a proposal in this conversation saved gets `"saved_in_this_conversation": true` and ranks after named workflows. The id never reaches the planner. |
| `functions_orchestration_planner.py` | The run instructions say a plan starting a workflow never also does its work, and that every compose step is given `started_workflows`. `WORKFLOW_RUN_SAVED_HERE_INSTRUCTIONS` is appended only when an entry has the flag. |
| `functional_tests/test_support/workflow_catalog_query.py` | Mirrors the new catalog column. |

Nothing here is read from model text: the reader branches on the stored result summary, the facts come
from the step's sidecar and the turn's catalog, and the catalog flag from the stored workflow's origin.

### What the answer is given

```json
"started_workflows": [
  {"workflow": "Weekly digest", "saved": true, "enabled": true,
   "schedule": "Manual", "started": true, "result": "in_this_answer"}
]
```

`result` is `in_this_answer`, `not_given_to_this_step`, `posted_to_this_chat`,
`posted_to_this_chat_when_it_finishes`, `on_its_run_page_in_workflows`, `run_failed`, `run_cancelled`,
`unknown` or `none`.

| What happened | `started` | `result` |
| --- | --- | --- |
| Waited run finished; this step reads it | `true` | `in_this_answer` |
| Waited run finished, or is still running; this step doesn't read it | `true` | `not_given_to_this_step` |
| Waited run failed or was cancelled | `true` | `run_failed`, `run_cancelled` |
| Wait timed out, or the user stopped the plan | `true` | `posted_to_this_chat_when_it_finishes` |
| The step failed, or completed, with no readable record of its run | `null` | `unknown` |
| Refused with a reason, skipped, or no signed-in session | `false` | `none` |

### Tests

- `functional_tests/test_orchestration_workflow_run_reads_saved_analysis.py`: the saved WF-06 (three
  tasks) and WF-10 (two tasks) run shapes, scrubbed. Without the plan mode the reader returns only saved
  analyses (the run 26 cause); with it, every task's text is excerpted, final output first, with the
  same digest; `_reader_outcome` returns `read`; Follow up's fence is unchanged.
- `functional_tests/test_orchestration_workflow_run_answer_facts.py`: the facts from
  results of the real resume path (completed, failed, cancelled, stopped, timed out, still running,
  storage error); plans executed end to end whose answer doesn't read a failed or cancelled run, whose
  start was never confirmed, or that had no signed-in session; `in_this_answer` only for a step given
  the run; no ids; run steps ordered first; only compose steps get the facts; the catalog flag only for this conversation, ranking, no id; the planner instructions only with a flag.
- The existing wait, results, Follow up, planning-context and off-golden suites, run one file at a time.

- `functional_tests/test_workflow_chat_delivery_off_golden.py`: the `answer_and_run` message was recaptured
  (2026-12-21). Only the order of `plan_summary.capabilities_used` and `reused_step_ids` changed,
  because a plan now starts its workflows before it writes its answer. The reply's text is unchanged.
- `functional_tests/test_workflow_handoff_result_reader.py`: the expected result summary includes
  `analysis_excerpted`, which every read now returns.

### Impact

- A waited run of agent or model tasks is now consumed: the answer is written from the run's result,
  and the note says "Its results were used in this answer." No second post.
- A plan that can't wait states the workflow's real status and where its result will appear.
- Follow up and the chat post-back read results as before.

## Validation

| Case | Before | After |
| --- | --- | --- |
| WF-06, WF-10 (waited) | Reader: `analysis_only` → released → `posted`; answer: findings missing | Reader: `read`, three and two excerpts → `consumed`; answer from the result |
| WF-02, WF-05 (not waitable) | Plan redid the work; answer: "remains proposed", "not established" | Planner told not to redo; answer told `saved`, `enabled`, `started`, `posted_to_this_chat_when_it_finishes` |
| WF-07 | "Run it now" planned as an agent call, no run | Catalog flags the workflow saved here; planner told "it" names that workflow |

Not changed here, and follow-ups: WF-05's workflow was saved with a Microsoft 365 run-as user although
none of its tasks uses Microsoft 365, which keeps it from ever being waitable; a `render_file` step
can't read a waited run's composed answer (WF-02 asked for a Word file); and the post-back for a
saved-analysis run says only "finished with a saved analysis". All three are fixed in 1.0.409; see
["Run It Now" Wait Gaps Fix](RUN_NOW_WAIT_GAPS_FIX.md).
