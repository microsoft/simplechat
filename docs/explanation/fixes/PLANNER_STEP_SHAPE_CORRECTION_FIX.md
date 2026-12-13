# Planner Step Shape Correction Fix

**Version:** 1.0.99

## Issue

In a 100-case test run on 1.0.93, the follow-up question "Break it down by airport and time of day." could not be planned:

- The planner wrote the plan's second step as a JSON string, not an object. The server refused the plan with `plan_structure_invalid` / `step_shape_invalid`.
- The planner returned the same plan in its next attempt. A refusal that repeats ends planning, so planning stopped at attempt 2 of 6.
- The V2 page showed the failure as an alert under the question ("The request could not be planned. Please retry."), with Retry. The alert did not show the failure's code or rule. The test harness counts assistant messages, so it recorded the turn as having no reply.

## Root Cause

When a step is not an object, the server's correction told the planner only:

- the step's index
- the kind of value (`string`)
- its length
- the allowed field names

The planner could not see what it had written in that place, so it wrote the same thing again.

## Technical Details

### Files Modified

- `application/single_app/functions_orchestration_schema.py`
    - `validate_dependency_plan`: when a step is not an object, the model-only correction feedback now includes `step_value_feedback(raw)`. This replaces `items_in_the_value`. The call site has the same number of lines as before, so the line numbers that the planner fixtures pin do not move.
    - At the end of the module: `PLAN_FEEDBACK_MAX_STEP_VALUE` (600), `STEP_OBJECT_SHAPE` and `step_value_feedback`. The correction now carries:
        - `step_value_written`: the value the planner wrote, up to 600 characters. A string is shown exactly as written; any other value is shown as its JSON text.
        - `step_value_truncated` and `step_value_length`, only when the value was cut.
        - `step_object_shape`: the kind (`object`), the required fields (`capability_id`, `step_id`), and the kind of each field the validator reads.
    - This feedback goes only to the planner that wrote the plan, in its correction request. It is never logged. Diagnostics still record only the index and the kind of value.
- `application/single_app/functions_orchestration_planning.py`: `public_planning_message` also adds `planning_error_code` and `planning_error_rule` to the question's public metadata. A masked or deleted question drops them along with the other planning fields.
- `application/v2_ui/src/lib/chatRetryAttempts.ts`:
    - `initialPlanningState` reads the code and the rule.
    - The new `selectedAttemptErrorDetail` returns `Error code: <code> (<rule>)` for a question whose planning failed.
- `application/v2_ui/src/components/chat/MessageList.tsx`: `ResponseError` shows that detail as a small line under the alert's sentence. Retry is unchanged.
- `application/v2_ui/src/lib/orchestration.ts`, `orchestrationController.ts`: the error frame's `error_rule` is read. The page then saves the code and the rule on the question as soon as planning fails, so the detail line appears without a reload.
- `functional_tests/cosmos_response_boundaries.json`: the module digests of the four owners in `functions_orchestration_planning.py` are refreshed, each with a 1.0.99 review sentence. Their own code is unchanged.

### Recording the Failure

The failure was already recorded in both places below; this change adds the tests that hold it:

- **Planner telemetry.** "The request could not be planned." records:
    - `validation_code` and `validation_rule`
    - the attempt
    - `refusal_repeated`
    - `step_value_kind`
- **Turn ledger.** It holds a `plan` / `planner` / `ended` entry with the outcome `failed`, the code and the rule. The route's "Turn recorded." summary records `turn_outcome: plan_failed`.

### Not Built: A Saved Assistant Reply for a Failed Planning

Saving a separate assistant reply for a failed planning was considered and not built. The failure is already saved on the question, and the page shows it with Retry, both live and after a reload. A second record of the same state would need its own rules for hiding the alert and for removing the reply when the turn is planned again.

### Testing

`functional_tests/test_orchestration_planner_step_shape_value.py` (new) covers:

- A string step is shown back with the step shape.
- A long value is cut to the limit, and the correction says so.
- The planner's second request carries the value, and the log does not.
- The question's public metadata carries the code and the rule.
- Through the real plan route, the following all record `plan_structure_invalid` / `step_shape_invalid`:
    - the error frame
    - the turn status
    - the planner telemetry
    - the turn ledger's `ended` entry
    - the turn summary
- The page's detail line, run as a TypeScript check (`test_orchestration_planning_failure_detail_logic.ts`).

### Impact

- A planner that writes a step as a string, or as any other value that is not an object, now sees what it wrote and the shape it needs, so it can correct it on the next attempt.
- The alert for a failed planning keeps its plain sentence for the user and adds the code and rule for support.

## Validation

- **Before:** the correction said only `step_is_not_an_object`, `step_value_kind: string` and the value's length. The planner repeated the plan. The alert showed only the sentence.
- **After:** the correction also carries `step_value_written` and `step_object_shape`. The alert shows "Error code: plan_structure_invalid (step_shape_invalid)" under the sentence.
