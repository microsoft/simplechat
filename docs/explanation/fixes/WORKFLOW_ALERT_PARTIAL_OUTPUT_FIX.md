# Workflow Alert Partial Output Fix (v1.0.322)

## Issue

Workflow alert rules could be decided on part of a run's output, or on none of it, and nothing said
so.

- **A model judged rule read at most 12,000 characters.** `build_model_evaluation_prompt` pooled
  the scoped texts of every model judged rule, joined them and cut the result at
  `WORKFLOW_ALERT_EVALUATION_TEXT_LIMIT` (12,000 characters). A run's final output is every task's
  reply in order, so the last task, usually the summary, was the first thing lost. The cut was on the
  pooled text, so one rule's sections could push another rule's out entirely, and each condition was
  judged on sections outside its own scope.
- **Output text rules read at most 20,000 characters** of each text (`WORKFLOW_ALERT_MATCH_TEXT_LIMIT`).
- **Rules scoped to one task, or to any task, read no task text.** `build_workflow_alert_facts` read
  each task as `task_result['task']['id']` and `task_result['result']['reply']`, but the runner passes
  the merged task results, which are flat (`task_id`, `task_name`, `status`, a 220-character
  `response_preview`) and hold neither. Every task output was empty and every task id blank. A
  `text_match` or `model_evaluation` rule with those scopes read nothing, `no_output` with those
  scopes always matched, and `task_status` scoped to one task never matched. This was so from the
  first release of alert rules (0.250.213); the unit tests passed the nested shape, so they did not
  see it.
- **Nothing was recorded.** The saved `alert_decision` kept no model evaluation state, so a run could
  not say whether a model judged rule was judged, skipped, cut or failed. With
  `alert_evaluation.on_error: skip`, the default, a failure left only a log line.

Fixed in version: **1.0.322**, tracked in `application/single_app/config.py`. Found in run 26 of the
orchestration review (workflow alert follow-up).

## Root cause

The 12,000 and 20,000 character limits came with the first release of alert rules as cost bounds.
Nothing tied them to a model: the evaluator runs on the workflow's own model, whose recorded input
budget on the review deployment is 903,560 tokens, so 12,000 characters (about 3,000 tokens) was
0.3% of what the model can read. The evaluator was also built after the task sequence, outside any
workflow budget scope, so its request was never checked against that budget.

The task-scope defect is a shape mismatch between the runner and the alert facts: the facts were
written for the task sequence's in-memory results, but receive the merged results the run record
saves.

## Technical details

### Files modified

- `application/single_app/functions_workflow_runner.py`
  - `_merge_workflow_task_execution_results` adds `alert_task_outputs`: each task's id, name, status,
    error and whole reply, for this run's alert rules only. It is not saved on the run record.
  - `_create_workflow_priority_alert` builds and calls the evaluator inside
    `workflow_context_budget_scope`, on a budget record of its own, so the existing guard checks the
    whole request against the model's input budget and reserves the response length.
  - `_build_workflow_alert_model_evaluator` turns the guard's `WorkflowContextBudgetError` into
    `WorkflowAlertInputExceedsModel`.
  - `_record_workflow_alert_decision` saves `unevaluated_rules` and `model_evaluation` (state, rule
    ids, error code and counts) through the new `_saved_model_evaluation_state`.
- `application/single_app/functions_workflow_alerts.py`
  - `build_workflow_alert_facts` reads `alert_task_outputs`; the final output is the run's whole
    reply. The saved 220-character preview is never judged in its place.
  - `build_model_evaluation_sections` and `build_model_evaluation_prompt` send each scoped text whole,
    once, as a numbered section; each condition lists only its own scope's sections. No cut.
  - `evaluate_workflow_alert_rules` records `model_evaluation.state` (`judged`, `not_judged`,
    `not_needed`), `input` counts, and `unevaluated_rules` with a reason code. `on_error: alert`
    raises a not-judged rule as a failure.
  - Output text: contains modes search the whole text; a regex searches up to
    `WORKFLOW_ALERT_REGEX_TEXT_LIMIT` (200,000 characters) and a longer text is not searched at all
    (`workflow_alert_text_exceeds_regex_limit`).
  - `summarize_alert_decision` says how many rules were not checked.
- `application/single_app/functions_workflow_alert_safety.py`: reviewed reason codes and sentences
  for not-checked rules; the projection keeps only reviewed codes and keeps the reviewed
  "does not fit" and "unavailable" errors instead of replacing them with the generic one.
- `application/v2_ui/src/lib/workflowActivitySnapshot.ts`,
  `application/v2_ui/src/components/workflowActivity/WorkflowActivityHero.tsx`: the run's **Alerts**
  line on the Workflow activity page, with each rule that was not checked and why.

### Reason codes

| Code | When |
|---|---|
| `workflow_alert_input_exceeds_model` | The whole judging request does not fit the evaluator model's input budget |
| `workflow_alert_evaluation_failed` | The model call failed, or its answer could not be read |
| `workflow_alert_evaluator_unavailable` | No model could be resolved for the workflow |
| `workflow_alert_text_exceeds_regex_limit` | An output text is longer than a regex may search |

### Tests

- New `functional_tests/test_workflow_alert_evaluation_input.py`: the runner's merge carries whole
  task outputs (a three-task run of 8,489, 11,604 and 9,016 characters, the measured sizes of a saved
  run); task and any-task scopes read them; the saved preview is never read; a model judged rule reads
  the whole final output; each rule lists only its own sections; an output over the model budget is
  not judged under `skip` and `alert`; failed and unavailable evaluators are typed; contains reads
  past 20,000 characters and a regex is whole or not checked; the saved decision keeps counts and
  reviewed codes only; the runner's evaluator types a blocked budget; the evaluator runs in its own
  budget scope.
- Updated to the runtime shape: `test_workflow_alert_rules.py`,
  `test_workflow_alert_model_evaluation.py` (the truncation test is now a whole-output test),
  `test_workflow_ai_alert_capability_parity.py`, `test_workflow_alert_error_redaction.py`,
  `test_workflow_alert_acknowledgment.py`, `test_workflow_alert_bounded_query.py`.
- `test_v2_workflow_activity.py` and its Node probe read the **Alerts** line from a snapshot the
  server builds.
- `test_workflow_plan_replay_off_golden.py` checks the new run-time list of task outputs against the
  run's task results, then leaves it out of the comparison. The golden file is not recaptured.

## Validation

### Measured on saved runs

Read-only through the application, 29 saved runs of 10 workflows on the review deployment. Joined
final outputs ran from 361 to 29,219 characters; 6 of 29 were over 12,000 and 1 over 20,000. Two
runs lost their last task entirely to the old cut: a two-task run of 16,073 characters (the last
task's 3,866 characters unseen) and a three-task run of 29,217 characters (17,231 characters cut,
the last task's 9,016 unseen).

### Proved on the shelter capacity run

The shelter capacity workflow's saved run (two tasks, a `final` scope model judged rule), run
through the old and new code locally:

| Rule | Old: scoped output in the prompt | New: scoped output in the prompt | Model budget check |
|---|---|---|---|
| The saved rule, `final` scope (1,868 characters) | Whole (this run was short) | Whole | `full_input`: 721 of 903,560 tokens, catalog limits |
| The same condition scoped to task 2 (1,018 characters) | None: "(no output was produced)" | Whole | `full_input`: 521 of 903,560 tokens |

The new decision records `state: judged` with `input: {sections: 1, characters: 1868}`. The run's
"no alert" outcome is unchanged and correct on its data (its highest occupancy was 83.33%); its
problem was the task reading only a preview of the spreadsheets, fixed separately.

### Before and after

| | Before | After |
|---|---|---|
| Model judged rule, long output | First 12,000 characters of all rules' text pooled; silent | Whole scoped output, or not judged with a recorded reason |
| Rule scoped to a task | Read nothing | Reads that task's whole output |
| Output text, contains | First 20,000 characters | Whole text |
| Output text, regex | First 20,000 characters | Whole text up to 200,000 characters, else not checked |
| Run record | Matched rules only | Plus not-checked rules and model evaluation state |
| Workflow activity page | Nothing about alerts | **Alerts** line, with each rule not checked and why |
