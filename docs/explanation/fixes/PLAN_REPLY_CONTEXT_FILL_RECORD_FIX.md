# Plan Reply Context Fill Record Fix

**Version:** 1.0.405

## Issue

The context ring in the V2 composer and chat header, and the Context tab, did not appear in conversations whose replies came from orchestration plans. Every turn now runs as a plan, so a conversation could show no context display at all.

## Root Cause

A plan reply shows the ring from `metadata.context_fill`, the size of the one request that wrote the plan's answer (from 0.261.536). The harness kept that size as an attribute of the run's model-call function, `invoke_prompt`, and read it back from the run's context when it saved the reply. The size was lost in two cases.

- **Auto model routing.** A step with an approved model binding runs on a copy of the run's context, and `step_model_context` gives that copy a new `invoke_prompt` built for the step's model. The answer step recorded the size on that function, which was discarded when the step ended. The reply was saved from the run's own function, which had made no answer request. Every Auto-routed plan saved no `context_fill`.
- **The answer step did not run in this attempt.** An attempt that delivers a held answer, retries after a failure, or continues after a restart uses the answer step's saved result. It makes no answer request, so the function had nothing to give.

The test added in 0.261.536 checked that the two source lines existed. It did not run the model binding, so it could not find either case.

## Technical Details

### Files Modified

- `application/single_app/functions_orchestration_usage.py`
  - `observe_model_request` takes `answer_request`. The run's observations, which every model binding of a run shares, keep the size of the latest answer request per model. `begin_step_observations` clears it for the next step and `end_step_observations` returns it on the step's usage row.
  - `step_answer_context_fill(model_usage)` returns the answer request a step made.
  - `carried_answer_context_fill(step_id, prior_records, inherited)` returns the size a step keeps when its saved result is used.
  - `inherited_answer_context_fills(reused_step_ids, *records)` returns the sizes a new attempt keeps for the steps it reuses.
  - `reply_context_fill(plan, execution_steps, inherited)` returns the size the reply reports: the final response step's, or the last step that made an answer request when the final step made none.
- `application/single_app/functions_orchestration_execution.py`
  - The harness `invoke_prompt` marks a compose request as the answer request in the observations. It no longer keeps the size on itself.
  - The run's context is given the sizes the attempt inherited (`inherited_answer_context_fills`).
  - Finalize builds `metadata.context_fill` with `reply_context_fill` from the saved step records.
- `application/single_app/functions_orchestration_executor.py`
  - Each step record gains `answer_context_fill`: the answer request the step made in this execution, including a step continued after its wait, or the size carried from its saved result.
- `application/single_app/functions_orchestration_recovery.py`
  - A new attempt's record gains `answer_context_fills`, by step id, for the steps it reuses.
- `functional_tests/cosmos_response_boundaries.json`
  - Review notes for `HarnessExecution._finalize` and `_create_attempt`, and refreshed module digests for the three modules.

### Stored Shape

On a step record and in a run's `answer_context_fills`:

```json
{ "model": "gpt-4o", "peak_request": 46000, "limit": 126976, "percent": 36 }
```

`metadata.context_fill` on the reply is unchanged, so the V2 reader needed no change.

### Impact

- Plan replies record a size with Auto routing on.
- A reply delivered by a later attempt keeps the size of the request that wrote its answer.
- The size is the final response step's own. Before, a plan with more than one compose step reported whichever ran last.

### Limitations

- A reply with no answer request has no size: a clarifying question, a failed turn, or a plan whose answer comes from an agent step. The ring then shows the last reply that has one.
- Replies saved before 1.0.405 without `context_fill` stay without it. The ring appears with the next plan reply in that conversation.
- An attempt that reuses a step from an attempt made before 1.0.405 inherits no size for it.

## Validation

- `functional_tests/test_orchestration_answer_context_fill_record.py` (new, 6 tests)
  - Runs the application's `build_harness_invoke_prompt` and `step_model_context` with a stand-in model endpoint: a step bound to its own model makes a gather request and an answer request, and the step's usage rows hold the answer request after the binding is removed.
  - The answer request belongs to the step that made it, and the last one wins.
  - A step that does not run keeps its saved size, from this run's earlier record or from what the attempt inherited.
  - A new attempt inherits sizes only for the steps it reuses, through a chain of attempts.
  - The reply reads the final response step.
- `functional_tests/test_orchestration_plan_reply_context_fill.py` updated for the new source lines.
- `functional_tests/test_workflow_chat_delivery_off_golden.py` runs a plan through the executor and pins the saved reply, `metadata.context_fill` included. It passes unchanged.

| | Before | After |
|---|---|---|
| Plan reply, Auto routing | no `context_fill`, no ring | size of the answer request |
| Reply delivered by an attempt that reused the answer step | no `context_fill`, no ring | size carried from the attempt that wrote the answer |
| Plan reply, one model for the run | size of the answer request | unchanged |
