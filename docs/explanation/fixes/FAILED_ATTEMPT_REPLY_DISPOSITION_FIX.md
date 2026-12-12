# Failed Attempt Reply Written From Who Acts Next

Version: 1.0.190
Fixed in: 1.0.190

## Issue

Test run 23 ran 47 cases on build 1.0.187. Twenty-three orchestration attempts failed, and the
server followed 21 of them with another attempt by itself. Nine of those 21 ended
`answer_states_gap`, and every one of them saved this reply:

> I couldn't finish all of this request.
>
> The answer was prepared, and it says that part of what was asked is not in what was gathered.
> Another search or read may find it. Retry delivers the answer as it stands.

The person could not select Retry. The server had already decided to gather again, and a
moment later it started the next attempt. The V2 page hides a held attempt's reply, but
`/api/get_messages`, the classic chat page and a shared conversation's copy all show the saved
text. Run 22's fix ([GATHER_AGAIN_FAILURE_WORDING_FIX.md](GATHER_AGAIN_FAILURE_WORDING_FIX.md))
moved the sentence out of the step failure and into the reply, but the reply still stated it
whether or not the server went on.

## Root Cause

- `failure_causes` appended `FAILURE_NEXT_STEPS[code]` to the cause of every failure with an
  entry, on every attempt. Nothing in the reply knew who would act next.
- The reply is composed and saved in `HarnessExecution._finalize`. The server's decision to
  follow the attempt (`_automatic_continuation`) was made only afterwards, in the route, and it
  changed the last stream frame (`turn_continues`), never the saved reply.
- The classic chat page did not read `superseded_by_run_id` or `retry_of_run_id`, so it showed
  every replaced attempt beside the answer that replaced it.

## The Fix

Every failed attempt that states why it failed carries one typed fact, `turn_disposition`, and
the reply's last paragraph is written from that fact and nothing else.

| Value | When | The reply's last paragraph |
| --- | --- | --- |
| `server_continues` | The server's own decision is to follow the attempt | "The next attempt follows on its own." |
| `person_may_act` | The server does not go on, and the attempt offers Retry, continuing with what was completed, a revised plan to approve, or a step taken by asking again | The next steps that apply now (may be none) |
| `nothing_to_do` | The server does not go on and the attempt offers nothing | None |

- Each `FAILURE_NEXT_STEPS` entry is typed by how the person takes it: `{'through': 'retry'}`
  or `{'through': 'new_request'}`. A `retry` step is stated only while the attempt's recovery
  offers Retry (`recovery.eligible`). The gap step is `retry`; the chart step is removed (see below); "Say which rule to use
  and ask again." is `new_request`. No code is listed as followed or not followed.
- `failure_causes` returns the causes only. `failed_reply_closing(failures, disposition,
  recovery)` is a pure function, and `failure_explanation` ends with its result as its own
  paragraph, in the answered-partial form too. A stopped run and the executor's provisional
  summary have no disposition and no closing.
- The fact is written where it is established, and the reply only when it changes:
  1. At the close: `_finalize` builds the fields it saves about how the attempt ended once
     (`closed_fields`), and asks `continuation_decider`, the route's `_automatic_continuation`
     bound to the request that follows the attempt (`_follow_attempt`), on that record as
     released. The content frame, the done frame, the saved message and the run's `message`
     carry the same text and fact.
  2. When the next attempt is admitted: `_settle_attempt_reply` (was `_mark_attempt_replaced`)
     adds `superseded_by_run_id` and sets `server_continues`.
  3. When the server stops: `_mark_turn_not_continued` sets `person_may_act` or `nothing_to_do`
     from the run's recovery, before it records `server_continuation_ended_at`.
  When the fact changes, the old value's closing is replaced by the new value's, the run's copy
  and fact are saved, and a shared conversation's copy is refreshed
  (`mirror_orchestration_answer`). A reply that does not end with its saved closing (retracted,
  or replaced by its output check) keeps its text; the fact is still saved and a warning logged.
- The V2 page reads `turn_disposition`. When a held attempt is released with no attempt
  following, it reads the saved messages again after showing the reply, so it shows the reply
  as the server wrote it for the person.
- The classic chat page hides a replaced orchestration attempt by the V2 rule
  (`chat-orchestration-lineage.js`): the attempt's `superseded_by_run_id`, or a later
  message's `retry_of_run_id`. This also hides already-saved replaced attempts there.

Not changed: gather-again and its decision, the round limit, `turn_continues`, what the V2 page
hides, the recovery notice and its controls, the notes on delivered answers. Messages saved
before 1.0.190 have no `turn_disposition` and are not rewritten; `/api/get_messages` still
returns replaced attempts (the V2 page needs them for quotes and file lists).

## Files Modified

| File | Change |
| --- | --- |
| `functions_orchestration_schema.py` | Typed `FAILURE_NEXT_STEPS` (the `visual_not_delivered` step removed); `TURN_DISPOSITIONS`, `turn_disposition`, `failure_next_steps`, `failed_reply_closing`; `failure_causes` facts only; `failure_explanation` takes `disposition` and `recovery` |
| `functions_orchestration_execution.py` | `continuation_decider`; `_turn_disposition`; `_finalize` builds `closed_fields` once, decides before composing, saves `turn_disposition` on the run and the message |
| `functions_orchestration_executor.py`, `functions_orchestration_failures.py` | Comments only |
| `route_backend_orchestration.py` | `_follow_attempt` gives the decider; `_settle_attempt_reply`, `_restated_reply`, `_restate_reply_copies`; `_mark_turn_not_continued` settles the reply; the ledger's `attempt_replaced` names the disposition |
| `static/js/chat/chat-orchestration-lineage.js` (new), `chat-messages.js` | Classic page hides replaced attempts |
| `v2_ui/src/lib/orchestration.ts`, `orchestrationController.ts` | `turn_disposition` read; saved messages read after a held attempt is released with no follower |
| `functional_tests/cosmos_response_boundaries.json` | Module digests; `_finalize` reviewed; `_settle_attempt_reply` (renamed) and `_restate_reply_copies` (new) |

## Testing

- New `test_orchestration_failed_reply_disposition.py` (14 tests): the closing for every
  `FAILURE_NEXT_STEPS` code, disposition, Retry offered or not, and the answered-partial form;
  `turn_disposition` from decision and recovery; run 23's saved case; each change of fact and
  the writes it makes; the end of a turn; the decider given to a followed attempt and asked on
  the released record; and through the real HTTP harness, that a followed attempt saves
  `server_continues` with the content frame, done frame, saved message and run copy as one
  text, and an attempt whose turn ends there saves `person_may_act` or `nothing_to_do`.
- New `test_classic_chat_replaced_orchestration_attempt.mjs`; `test_v2_orchestration_held_attempt_reply.mjs`
  gains "a held attempt released with no follower shows the reply the server saved after the release".
- Updated: `test_orchestration_gather_again_failure_wording.py`, `test_orchestration_run18_calculation_rules.py`.
- Run with no change: the gather-again, one-turn, run 14 turn end, continuation, plan revision,
  progress ledger, wider plan approval, harness execution and scheduler, workflow answer and
  Cosmos response contract files; the V2 one-turn, page restore and drawer files; the V2 type check.

## Proof on Run 23's Saved Data

All 23 failed attempts were read back through `/api/get_messages` (read only). For each, the
1.0.187 composition was run on the saved failures and checked to reproduce the saved reply, and
the 1.0.190 composition was run with the disposition the server's own action implies (followed:
`server_continues`; last: `turn_disposition(None, recovery, failures)`).

| Attempts | Failure | Server | 1.0.187 reply ends | 1.0.190 reply ends |
| --- | --- | --- | --- | --- |
| 9 | `answer_states_gap` | followed | "... may find it. Retry delivers the answer as it stands." | "... may find it." / "The next attempt follows on its own." |
| 4 | `calculation_program_invalid` | followed | the cause | the cause / "The next attempt follows on its own." |
| 1 | `completeness_incomplete` | followed | the cause | the cause / "The next attempt follows on its own." |
| 3 + 1 | `result_invalid` | followed, then last | the cause | followed: the closing; last: the cause (no step applies) |
| 3 + 1 | `visual_not_delivered` (answer delivered) | followed, then last | "... this answer may be incomplete." | followed: the closing; last: the cause (no step applies) |
| 1 | `step_failed` | followed | the cause | the cause / "The next attempt follows on its own." |

Followed attempts whose saved reply names Retry: 9 of 21 on 1.0.187, 0 of 21 on 1.0.190. The
1.0.187 composition reproduced all 23 saved replies. (The analysis plan counted 12; the four
chart attempts were answered-partial replies, which never carried a next step.)

`visual_not_delivered` has no next step from this version. Since 1.0.189 a chart or diagram that a
finished answer step was told it owed is delivered with the note, and the failure is left only
where running the same plan again does not make the chart, so "Retry runs the steps that make it
again." would point the person at a step that does not help.

## Limitations

- If the request's worker is lost after the attempt is saved and before the server follows or
  stops, the reply keeps "The next attempt follows on its own.", as the last frame's
  `turn_continues` did. The hold on new requests lapses after its grace as before.
- About 35 step failure messages still carry a next step inside the message (for example
  "then retry"). Moving them to typed `FAILURE_NEXT_STEPS` entries is a separate change.
- A shared conversation's copy of a replaced attempt is refreshed, not hidden.
