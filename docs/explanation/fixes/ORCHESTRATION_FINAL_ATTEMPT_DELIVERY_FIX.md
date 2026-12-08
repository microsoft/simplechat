# The Turn's Last Attempt Delivers Its Answer When Only The Check Failed

## Header

**Version:** 1.0.85

**Fixed in:** 1.0.85

**Issue.** When the last attempt of a turn failed only because the answer's check did not pass (`completeness_incomplete` or `completeness_unavailable`), the turn ended with no answer at all. The answer step failed, the steps that depend on it were skipped, and the reply said only that the requested file "was not created".

Test run 18A (build 1.0.64) had 18 such failures, against 10 in run 18. Two cases show the pattern:

- **An Excel reviewer worksheet.** The answer step failed its check on all three attempts, so the render step never ran. Run 18 had made the same workbook on its first attempt.
- **A "revised Word review copy".** The same thing happened on all three attempts. Run 18 had answered the same turn.

**Root cause.** The delivered-with-gaps rule (`answer_deliverable_with_gaps`) delivers an answer whose check left something missing or uncertain. It still withholds an answer whose check found a claim that a source contradicts. Under the check made on the whole answer, it also withholds an unsupported claim. An attempt with no attempt after it applied the same rule as every earlier attempt, so the answer was withheld once more. Nothing then followed that could deliver it.

**Why each case failed.** From the saved runs and the run's telemetry:

- **The Excel worksheet.** On all three attempts the claim check gave the requirement "Every claim of the answer holds against what it was written from" the verdict `conflicting`. In the first two attempts the contradicted claim was one identifier-style term. In the third, it was a sentence saying some fields remain unknown until they are validated. The answer passed its format rules every time and met every requested item. Only the contradiction verdict withheld it, and with it the workbook.
- **The Word review copy.** All three attempts were withheld by one `conflicting` verdict, on the sentence "All twelve kits are fully accepted in the supplied review file."
- **The telemetry agrees.** Every "Answer check did not pass." record of both turns has `requirement_conflicting_count` 1 and `deterministic_status` passed. On each attempt the check failed, was checked once more inside the attempt (`recheck_answer`), and failed again.

Since 1.0.83 (decided 2026-12-07), a contradiction under the claim check is delivered with the difference stated, so these two turns no longer depend on this fix alone. This fix covers every check verdict on the last attempt.

**The Word review copy was planned from a presentation instruction.** The second turn said: "Keep each reviewer's comment and reply attached to the passage it discusses." The planner read that as a request for a revised Word file, with an explicit `file` deliverable and a render step. Nothing typed marks a file that the person never asked for. The request resolver records no "a file was asked for" fact that the plan could be checked against. A wording rule would be a heuristic, and the project does not use them. So that cause is recorded here, not fixed. A contained fix needs a typed fact from request resolution that the planner's deliverables are validated against.

## Technical Details

### Files Modified

| File | Change |
| --- | --- |
| `functions_orchestration_final_attempt.py` | New. `attempt_is_final`, `deliver_on_final_attempt` and `final_attempt_note`. |
| `functions_task_completeness.py` | `FINAL_ATTEMPT_KEY`. `answer_deliverable_with_gaps` delivers a marked state whose format passed. |
| `functions_orchestration_progress.py` | `ProgressLedger.would_recover`: whether a recovery would follow, with no change to the ledger. |
| `functions_orchestration_executor.py` | Sets `context.final_attempt` and `context.progress_ledger`. |
| `functions_orchestration_composition.py` | The answer step and the retained final answer call `deliver_on_final_attempt`. |
| `functions_orchestration_execution.py` | The reply adds `final_attempt_note` after the delivered-with-gaps note. |
| `config.py` | Version 1.0.85. |

### Code Changes

**Which attempt is the last.** `attempt_is_final(settings, attempt_index=...)` is true once `attempt_index - 1 >= round_limit(settings)`. That is the attempt after which `automatic_continuation` returns `round_limit`. The executor sets `context.final_attempt` before any step runs, from typed state only. When the person starts the attempts by hand, as they do while the reactive loop is off, the same index marks the last one. The first attempts behave as before, so another attempt can still do better.

**Delivering the answer.** After the check, the answer step calls `deliver_on_final_attempt(state, report, context, step)`. On the last attempt, it marks the check's state with `final_attempt` when three things hold:

- the check did not pass (`incomplete` or `verification_unavailable`);
- the delivered-with-gaps rule alone would withhold the answer;
- the answer passed its format rules.

`answer_deliverable_with_gaps` then returns true. From there the existing path runs:

- the step completes and carries `answer_check_requirements_unmet`;
- the steps that depend on the answer run, so the file is made;
- the reply's delivered-with-gaps note lists what was left unmet.

The public report is marked too. A broken format still withholds the answer, because the files cannot be made from it.

**One more check comes first.** Within an attempt, the progress ledger gives a failed check one recheck (`recheck_answer`). The last attempt asks the ledger first, with `would_recover`, which changes nothing. If a recheck would follow, the step fails as before and the recheck runs. The answer is delivered only once nothing more follows. A retained final answer is never checked again, so that path does not ask.

**The note.** Since 1.0.83 the delivered-with-gaps note lists every verdict the check gave, a difference included. `final_attempt_note` adds the one thing that note cannot say: that the check never finished ("The final check of this answer could not be completed."). It uses closed words only, never the check's reasoning.

**Telemetry.** One record, `[ORCHESTRATION_EXECUTOR] Answer delivered on the turn's last attempt without passing its check.`, holds only codes and counts:

- `attempt_index`, `check_status` and `reason_code`;
- `retained_final_answer`;
- `requirement_{missing,unsupported,conflicting,uncertain}_count`.

The existing "Answer delivered with unmet requirements stated." record follows it.

**Overlap with 1.0.83 (PR 2112).** That change edits `functions_task_completeness.py` and `functions_orchestration_composition.py`. This change keeps out of the lines it changes:

- the new constant and the new branch are at the top of `answer_deliverable_with_gaps`;
- each call in composition is one line after the public report is built;
- the note is a separate function.

### Testing

`functional_tests/test_orchestration_final_attempt_delivery.py`:

- Only the attempt that reaches the round limit is the last. An index the run does not hold counts as the first attempt.
- On the last attempt, any answer whose format passed is delivered, including one whose check could not finish. A broken format, a format not yet checked, an empty answer or a passed check is not.
- The mark is set only when it changes the outcome, and its record holds no requirement's words. It is not set while the ledger says a recheck follows. The retained path does not ask the ledger.
- `ProgressLedger.would_recover` is true before a recheck, false after one, and false with the loop off. Asking it adds no entry.
- The note adds nothing for a finished check, whose verdicts the delivered-with-gaps note lists. It says once, in closed words, that a check could not finish. It adds nothing for a report that was not marked or not delivered.
- A stated gap on the last attempt is found (since 1.0.83 a delivered answer has its stated gaps), and the last attempt is never one admitted to hold its answer, whatever the round limit. So the gap is recorded as not held, and the answer is delivered.
- Through the executor, with the check made on the whole answer, which still withholds an unsupported claim (the claim check delivers every verdict from 1.0.83):
  - an earlier attempt still withholds the answer;
  - the last attempt delivers it;
  - with the loop on, the last attempt runs its recheck first and then delivers.

### Impact

- A turn is no longer lost because its last answer did not pass the check. The person gets the best draft, any file built from it, and a note saying what the check could not confirm.
- Earlier attempts are unchanged, so the turn still tries to do better first.

## Validation

**Test results.** `test_orchestration_final_attempt_delivery.py` passes, 10 tests. These files also pass, each run in its own process:

- `test_orchestration_answer_redesign.py`
- `test_orchestration_reported_not_refused.py`
- `test_orchestration_progress_ledger.py`
- `test_orchestration_claim_check.py`
- `test_orchestration_run13_findings.py`
- `test_task_completeness_presentation_findings.py`
- `test_orchestration_automatic_continuation.py`
- `test_orchestration_gather_again.py`
- `test_orchestration_dependency_runtime.py`
- `test_orchestration_execution_user_time_zone.py`
- `test_orchestration_harness_execution.py`
- `test_orchestration_turn_ledger.py`
- `test_orchestration_turn_ledger_recording.py`
- `test_docs_release_notes_integrity.py`

The Cosmos boundary check reports no review gaps.

**Before.** On its third attempt, the Excel worksheet turn failed `completeness_incomplete` on one `conflicting` verdict. The render step was skipped with `dependency_unavailable`, and the reply said "The file was not created."

**After.** On the third attempt, the answer step completes with `delivered_with_gaps` and `final_attempt`. The render step makes the workbook, and the reply ends with the note.

**Not covered.** An attempt before the round limit that the server does not follow, because it stalled or could not be continued, still ends the turn with no answer. Only the attempt at the round limit is known to be the last before its steps run.
