# A Held Answer Is the Turn's Answer Unless a Later Attempt Completes

Version: 1.0.223
Fixed in: 1.0.223
Found in: test run 24 (build 1.0.217), case OWEB-08

## Issue

An answer that says part of what was asked is not in what was gathered may be held while the
planner's plan gathers again (gather-again, from 0.261.555). The next attempt runs that plan and
answers again. If that attempt, and every attempt after it, ended without an answer, the turn
ended with the failure reply. The answer the first attempt had prepared, and saved with its
check, was never shown.

In run 24, OWEB-08 attempt 1 prepared an answer from one web search (its check passed, three of
three requirements satisfied) and held it for a second search. Attempt 2 ran both searches, then
its answer step's check of the web source's current configuration got no answer from its
service. The error left the step, the attempt was recorded as interrupted with its answer step
still `running`, a later claim of the run failed it with `result_unavailable`, and the server's
decision was `not_eligible` (`result_commit_unconfirmed`). The turn's last reply was "I couldn't
complete this request."

### Root cause

1. **The hold had no end.** The only way a held answer was delivered was an attempt running the
   holder's own plan again. Once the planner's plan followed the holder, nothing named the held
   answer, and the server's one decision (`automatic_continuation`) had no branch for it.
2. **The source check had no step failure.** The read that confirms a retained result's source
   is still set up as it was (`ExternalConfigurationServiceError`, and the same for identity,
   `ExternalIdentityServiceError`) changes nothing, and its error says whether it may pass. The
   executor re-raises these errors on purpose, so an unverified source is never reported as a
   refused one. That also put them outside the rule that retries a read-only step after a
   passing failure, and left the attempt interrupted instead of failed.

Not verified: why the service read failed (the record has the error type and site, not the
status), and which worker claimed attempt 2 five seconds later (by code, the scheduler; the
saved rows hold no scheduler record).

## Technical details

### The hold's end

`held_answer_continuation` (`functions_orchestration_progress.py`) is the last branch of the
server's decision. `_automatic_continuation` (`route_backend_orchestration.py`) takes it when its
reason for not following the failed attempt is one of `HOLD_ENDING_REASONS` and
`_answer_holder` finds, along the attempt's own line (`retry_of_run_id`, each link the one its
parent names, the same turn), the nearest earlier attempt that holds an answer (`answer_held`).
The decision is `{"kind": "held_answer", "recovery": "deliver_held_answer", "held_run_id": ...}`.
Every reader of the decision gets it: the stream end (`_continue_failed_run`), the run read
(`auto_continue`), the failed reply's closing (`turn_disposition`: the next attempt follows), and
the hold on new requests (`_turn_in_progress`).

`prepare_held_answer` (`functions_orchestration_recovery.py`) prepares the attempt that delivers
it, with the same fences, compare-and-swap and idempotent submission as `prepare_retry`; both
now build the new attempt with `_create_attempt`. The new attempt:

- follows the failed attempt (attempt n + 1), so a turn's attempts stay one line;
- runs the holder's plan with the holder's execution binding, inherits the holder's saved steps,
  and is marked `hold_delivery: {held_run_id}` and `retry_scope: check`, with no `gap_round`;
- reads nothing of the failed attempt, so a step it left running cannot stop it;
- is prepared only when the holder is an earlier attempt of the same line, still holds its
  answer, and its saved check exists.

Three lineage checks accept the holder in place of the attempt followed, for an attempt with
`hold_delivery` only, after comparing the turn, plan, binding, root, request and attempt order
(`_validate_held_parent`): `_checkpoint_parent`, `_validate_inherited_parent` and
`validate_resume`.

The attempt's answer step reads the held answer's saved check, as a held answer delivered by
the same plan always did: no model call. `gather_again_decision` gives `hold_ended` for it, so
it never holds again, and the report and ledger say `gather_again: delivered`,
`gather_again_skipped: hold_ended`. `_finalize` adds the note (`held_answer_note`): "Another
search was started for what this answer could not find. It did not finish." The answer keeps
its own statement of what it could not find, and any contradiction its check found is in the
note as before.

| How the attempts after the hold end | Held answer delivered | Why |
|---|---|---|
| A later attempt completes | No | Its answer is the turn's |
| Failed, nothing follows (`not_eligible`, `repeats`, `stalled`, `external_effect`, `confirmation_required`) | Yes | No later attempt completed |
| Round limit | Yes | The delivery is not a round |
| Model call budget spent (`turn_call_budget`) | Yes | The delivery makes no model call |
| Interrupted, closed by the worker that ran it | Yes | It ends as a failed attempt and is followed |
| Interrupted, closed by another worker (scheduler) | No | Nothing follows such an attempt, for any continuation (see Limitations) |
| Cancelled by the person | No | Stop is the person's instruction |
| Still running, or waiting on the person | No | The turn has not ended |
| A revised plan waiting for approval | No | The turn waits on the person |
| Reactive loop or gather-again turned off | No | Nothing is followed with them off |

### The source check

`source_verification_failure` (`functions_orchestration_executor.py`) reads a source check whose
service did not answer: a `retryable` error of either source service, through any wrapper. A
step that only reads (no external effect, no approval floor) then fails with the new transient
code `source_verification_unavailable`, the service's own code as `execution_code`. The retry in
place asks it again under the shared wait policy (`ProviderWaitBudget`: once, after the short
wait), inside a step (`_should_retry_transient` admits the `source_read_failed` mark) and before
a reused step (`_checked_reuse`). When it still gets no answer, the attempt ends as a failed
attempt with a saved reply and a transient failure, which the server follows within the round
limit. A step that acts outside the conversation, and a refusal that would come back the same
way (`metadata_invalid`, `limit_exceeded`, an identity response that is invalid), are raised as
before.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_progress.py` | `HOLD_ENDING_REASONS`, `held_answer_continuation`, `is_hold_delivery`, `hold_ended` |
| `route_backend_orchestration.py` | `_automatic_continuation` takes the hold's end; `_answer_holder`; `_continue_failed_run` prepares the delivery |
| `functions_orchestration_recovery.py` | `prepare_held_answer`, `_create_attempt`, the holder relation in three lineage checks |
| `functions_orchestration_execution.py` | `context.hold_delivery`; the note in `_finalize` |
| `functions_orchestration_deliverables.py` | `HELD_ANSWER_NOTE`, `held_answer_note` |
| `functions_orchestration_executor.py` | the typed source-check failure and its retry in place |
| `functions_orchestration_failures.py` | `source_verification_unavailable`, transient |
| `application/v2_ui/src/lib/orchestration.ts` | the page reads `auto_continue.kind` `held_answer` |
| `support_menu_config.py`, `docs/latest-release/release-100-recovery.md` | one sentence |

## Testing and validation

- `functional_tests/test_orchestration_held_answer_delivered.py`: every row of the table above;
  the holder found along the line and refused across a broken link, another turn or an earlier
  delivery; the whole turn through the real execution harness (attempt 1 holds; attempt 2's
  source check never answers and it fails typed with a saved reply; the round limit leaves
  nothing to follow before this fix; the decision is `held_answer`; the delivery attempt
  completes with the held answer, no model call, `hold_ended` and the note); a later attempt
  that completes delivers only its own answer; five refusals of `prepare_held_answer`; the
  OWEB-08 replay.
- `functional_tests/test_orchestration_source_read_transient.py`: every code of both source
  services, by whether it may pass; the retry in place for reading and acting steps; the check
  before a reused step; a check that answers on the second ask; one that never answers.
- `test_orchestration_automatic_continuation.py`: the page's type includes the new kind.
- Three tests pinned the 0.261.127 contract this fix changes on purpose: a retryable source
  service error inside a step stopped the attempt untouched and left it `running`, the path
  that lost OWEB-08's answer. For those cases only, they now assert the new contract just as
  strictly. The step is asked once more. Answered, it completes with a verified answer;
  unanswered, it fails `source_verification_unavailable` with the service's code. The attempt
  then ends failed with its reply saved and its lease released, a committed sibling stays
  readable, the unverified answer is never published, and no private text leaks. Their
  non-retryable, cancelled and denied cases, and every boundary outside a step (preparation,
  finalization, delivery refresh), keep the old assertions unchanged:
  `test_orchestration_source_authority_runtime.py`, `test_orchestration_harness_execution.py`,
  `test_orchestration_composition_metadata_recovery.py`.

### Proof on run 24's saved data (OWEB-08)

`functional_tests/fixtures/run24_oweb08_held_answer.json` holds the two attempts as saved, read
only from the saved runs, step rows and messages, with ids replaced and no request or query text.

- **Real:** the lineage, both plans (attempt 1: search, answer; attempt 2: two searches, answer),
  every step's state and code, attempt 1's answer check (`complete`, `prepared`, `held`, gap
  decision `gather`), attempt 2's answer step left `running`, its recovery reason
  `result_commit_unconfirmed`, and both saved replies.
- **Replayed:** before this fix the server's decision on attempt 2 is `(None, "not_eligible")`,
  as telemetry recorded. With it, the route reads attempt 1 from attempt 2's line and decides
  `held_answer` for attempt 1, and attempt 2's reply closes as one the server goes on from.
- **Rebuilt:** the held answer's text is in attempt 1's checkpoint store, which no read route
  returns, so its delivery is shown by the harness test in the same shape (held, the next
  attempt fails on a source check, the round ends) rather than with OWEB-08's own text.

## Limitations

- The held answer is delivered by the worker that follows the failed attempt. If that worker is
  lost, or the attempt is closed by another worker such as the scheduler, nothing follows it,
  as for every continuation today: the run read offers the decision, but no page starts an
  attempt (the V2 page only follows the server's), so the held answer is not delivered when the
  conversation is next opened. This fix removes OWEB-08's cause of that: a source check that
  does not answer now ends the attempt on its own worker.
- A hold whose own gather plan adds a capability or source waits for the person's approval,
  with no answer shown. Whether to deliver the held answer there is an open decision.
- A run left `running` by a retryable failure while its reply is saved (`_finalize`'s own
  source check) can still be claimed by the scheduler, which has no session. Not changed here.
