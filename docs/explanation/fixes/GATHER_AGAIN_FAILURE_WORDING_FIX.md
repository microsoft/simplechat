# Gather Again Failure Wording Fix

Version: 1.0.175
Fixed in: 1.0.175

> From 1.0.190 the rule "said only in the reply of the attempt that failed" is "said only in the
> reply of the attempt where the person can take it": the reply's last paragraph is written from
> who acts next ([fix](FAILED_ATTEMPT_REPLY_DISPOSITION_FIX.md)). Run 23 showed the reply below
> still saved on 9 of 9 followed gap attempts.

## Issue

Test run 22 ran 80 cases on build 1.0.170. On ten turns the first attempt ended
`answer_states_gap`: its answer said that part of what was asked was not in what was gathered.
In each case the server then started a second attempt by itself, which gathered more and
completed.

- The step failure for `answer_states_gap` ended "Retry delivers the answer as it stands."
  That breaks the 1.0.88 rule ([fix](RUN18_CALCULATION_RULE_STATEMENTS_FIX.md)): what the
  person can do is said only in the reply of the attempt that failed (`FAILURE_NEXT_STEPS`),
  and the page shows that reply only when no attempt follows.
- `visual_not_delivered` had the same shape: "Retry runs the steps that make it again."
- A page watching the turn showed the first attempt's reply, "I couldn't finish all of this
  request. ... Retry delivers the answer as it stands.", in the reply area until the second
  attempt's answer replaced it. Retry was not offered. 1.0.82
  ([fix](PAGE_SESSION_EXPIRY_AND_RUN_RESTORE_FIX.md), part C) had already hidden the failure
  notice and Retry for such an attempt, but not the streamed reply.

After a reload the page was already right: the first attempt's saved reply is marked as replaced
(`superseded_by_run_id`) and the thread hides it (`isSupersededOrchestrationAttempt`). A
replaced attempt opened from "View previous attempt" says only that a newer attempt exists.

## Root Cause

- The two sentences were written into the step failure messages (`FAILURE_MESSAGES`) before the
  1.0.88 rule, and were not moved when it was made.
- The server streams an attempt's reply (`build_content_event`) and then its last frame. Only
  that last frame says the turn goes on (`turn_continues`, added by `_with_turn_continuation`),
  and it also carries the reply (`replace_content`). The page held the attempt
  (`holdFailedAttempt`) but kept the streamed reply in the reply area.

## Technical Details

### Files modified

- `application/single_app/functions_orchestration_schema.py`
  - The `answer_states_gap` message states the facts only: "The answer was prepared, and it
    says that part of what was asked is not in what was gathered. Another search or read may
    find it."
  - The `visual_not_delivered` message: "A chart or diagram you asked for could not be created
    or shown."
  - `FAILURE_NEXT_STEPS` holds "Retry delivers the answer as it stands." and "Retry runs the
    steps that make it again." for those codes. `failure_causes` adds each to the reply, so the
    text of a reply is unchanged.
- `application/v2_ui/src/lib/orchestrationController.ts`
  - `holdFailedAttempt` empties the reply area for the held turn. It is decided by the
    server's `turn_continues`, not by the reply's text. The reply stays with `settleFailed`,
    which shows it as the turn's end if no attempt follows.
- `docs/explanation/features/ORCHESTRATION_GATHER_AGAIN.md`: the held attempt's wording.

The planner is not given a held answer's failure message: the plan successor passes the code
only, so its input does not change.

### Tests

- `functional_tests/test_orchestration_gather_again_failure_wording.py`: the step failure of
  both codes has no next-steps sentence; the reply of an attempt that failed with either ends
  with its next-steps sentence; the reply of run 22's first attempt is the text that attempt
  saved; and every `FAILURE_NEXT_STEPS` code is a failure code whose own message does not hold
  its next steps.
- `functional_tests/test_v2_orchestration_held_attempt_reply.mjs`: runs the real chat store,
  orchestration store and controller. The run stream sends the first attempt's reply and its
  last frame with `turn_continues`. The reply area is empty while the page looks for the next
  attempt. When no attempt follows, the failed reply is the turn's end. An attempt the turn does
  not go on from shows its reply at once.
- `functional_tests/test_v2_page_session_and_run_restore.mjs`: the gap message it renders is
  the new step text.

Saved run data in `functional_tests/fixtures/orchestration_gap_loop_cases.json` keeps the
message those runs saved.

### Impact

- A step failure says what happened; what the person can do is said once, in the reply, and
  only when no attempt follows.
- Runs saved before 1.0.175 keep their saved messages.

## Validation

- The new page test failed on 1.0.170 ("the held attempt's reply is not shown": the reply area
  held the full "I couldn't finish..." text) and passes with the fix.
- Run 22's first attempt, with its ids replaced, built through `build_failure` and
  `failure_explanation`:

| | Before (1.0.170) | After (1.0.175) |
|---|---|---|
| Step failure | "... Another search or read may find it. Retry delivers the answer as it stands." | "... Another search or read may find it." |
| Reply when no attempt follows | "I couldn't finish all of this request. ... Retry delivers the answer as it stands." | Same text |
| Page while the next attempt is prepared | The reply above, without Retry | No reply; "That attempt did not finish. Trying another way." |

- Run 23: watch one gap turn on the page as it happens.
