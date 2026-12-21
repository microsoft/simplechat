# A Round of the Gap Loop Revises the Held Answer

Fixed/Implemented in version: **1.0.321**

## Issue

When an answer says that something was not found, and the planner chooses to search again, the
next attempt runs a round of the gap loop. Each round wrote and checked a whole new answer.

In test run 25 one turn (OWEB-09) ran three rounds. The answer step was 1,537 seconds of the
turn's 2,042. Each round cost about 390 seconds, for a search of 26 to 28 seconds:

| Attempt | New search | Answer step | Model calls | Corrections |
| --- | --- | --- | --- | --- |
| 1 | 17 s | 370 s | 19 | 2 |
| 2 (round 1) | 28 s | 360 s | 15 | 2 |
| 3 (round 2) | 26 s | 364 s | 11 | 1 |
| 4 (round 3) | 26 s | 442 s | 14 | 2 |

## Root Cause

A round's answer step is a new step of the revised plan (`_v2`), because its inputs changed. A
new step starts with nothing:

- **The whole answer is written again** from the inputs, so its wording changes everywhere, not
  only where the gap was.
- **The check starts again.** It lists the requested items again, labels every part again and
  asks every claim of every input again. A verdict was kept only while the digest of the whole
  evidence was the same, and the round's new input changed it.
- **Findings unrelated to the gap come back.** The held answer had already been corrected for
  them. The new answer was checked afresh, and they were found and corrected again in each of
  the four attempts.

## Technical Details

### Files modified

- `application/single_app/functions_claim_check.py`: check version 12. Each evidence call
  records the digest of every piece it held (`call_pieces`), `carried_verdicts` keeps a verdict
  per call while those pieces are unchanged, a renamed piece is matched by its digest, and items
  are kept for the same request scope (`items_scope`).
- `application/single_app/functions_task_completeness.py`: `check_and_correct(continued=...)`
  starts a revision's check from the held check's record; every call is timed by stage
  (`call_ms`); `answer_timing` and the report's `timing`; new measures.
- `application/single_app/functions_orchestration_composition.py`: `held_answer` and the first
  write from it; the answer step's own writes and gathering calls timed; the saved check keeps
  `outputs_sha256`.
- `application/single_app/functions_orchestration_recovery.py`: `_gap_held_check` loads the held
  answer's saved check for the attempt that runs the round.
- `application/single_app/functions_gap_loop.py`: the round's facts name the held answer step
  (`held`).
- `application/single_app/route_backend_orchestration.py`: `_decide_gap` saves `held`; the ledger
  route's `answer_check` returns `timing` and `continued_from_step_id`.
- `application/single_app/functions_answer_gathering.py`: the `stated_gap` finding in the
  instruction for writing an answer again.
- `scripts/benchmark_gap_round_calls.py` (new).
- `functional_tests/test_orchestration_gap_round_speed.py` (new), and the assertions of
  `test_orchestration_claim_check.py`, `test_orchestration_answer_redesign.py`,
  `test_orchestration_delivered_check.py` and `test_orchestration_gather_again_new_gather.py`
  that pinned the old behavior.
- `functional_tests/cosmos_response_boundaries.json`: module digests of the two changed modules
  with storage owners. No owner's body changed.

### Code changes

1. **The round names its answer.** `gap_round_facts(..., held_step_id=...)` saves
   `held: {step_id}` with the round. `_decide_gap` passes the answer step that asked.
2. **The held check is loaded.** `validate_resume`, which every attempt's checkpoints run, sets
   `context.gap_held_check` from `_gap_held_check`: for an attempt that runs the planner's revised
   plan (`available_information_continuation`) and a round that names a held step, it reads that
   step's saved check from the held attempt's store, under the binding the held attempt ran with,
   and only when the step is held there (`answer_states_gap`).
3. **One write from the held answer.** `held_answer` returns the held check and its findings for
   the turn's answer step when the declared outputs are the same by digest, and never for a
   native audit answer or a document transformation. The step's first write is
   `write(findings, previous=<held answer>)`, the path a correction takes. Each statement of what
   was not found is a `stated_gap` finding with `new_inputs`, the inputs bound to the round's
   gather steps; every finding the held check left is given too. The instruction keeps every other
   part of the answer as it was written.
4. **The check goes on from the held check.** `check_and_correct(continued=held)` seeds a new
   check with the held claim record. The claim check then keeps:
   - the items, when the request, the deliverables and the delivered outputs are the same by
     digest;
   - each verdict of a claim whose wording is the same, for every earlier call whose pieces are
     all unchanged by digest. The claim is asked only of the pieces no kept verdict held.
   Two cases ask a claim of every piece again: a kept verdict that a web page stated it of
   something else, and a web page still to be asked. Only a call that holds both pieces can link
   them.
5. **Every call is timed.** The check's calls by stage (`call_ms`), and the answer step's writes
   and gathering calls. The step's report keeps them (`timing`), the turn's ledger route returns
   them, and `Answer check measured.` logs them.

Unchanged: the hold rule, the planner's decision, the round limit, `no_new_evidence`, gap
closure, the corrections allowance, and that a contradiction the check finds is delivered in the
note, never a failed turn or another attempt.

### Testing

- `functional_tests/test_orchestration_gap_round_speed.py` (12 tests): a piece added, changed,
  renamed, and the web cases; a new piece that states otherwise is a difference; the first check
  asks every piece; a revision's check starts from the held check; calls and milliseconds by
  stage; a contradiction in a revision delivered in the note; the round names its answer; with the
  real services, an answer held, its round saved, and the next attempt given the held check and
  each statement of what was not found; the saved rounds of run 25.
- Run locally, one process per file: the 64 test files that reference the changed functions and
  the new file. All pass. The rest is left to CI.

### Impact

- A round's answer step writes once from the held answer and is checked from the held check.
- Every answer step's record carries its calls and milliseconds by stage, so a run can be timed
  through the application with the detailed log off. Run 26 could not be timed below the step,
  because its detailed log was off.
- Check records saved before this version (claim check version 11) are not resumed or carried. A
  turn in flight across the deploy is checked afresh, as after every version change.

## Validation

### Proof on saved data (run 25, OWEB-09)

From the saved attempts (`functional_tests/fixtures/orchestration_run25_gap_rounds_saved_attempts.json`):

| Round | Answer inputs | Kept from the held check | New input | Statements given to the revision |
| --- | --- | --- | --- | --- |
| 1 | 5 | 4 (one renamed by the planner, matched by digest) | `verified_fda_manual_sources` | 18 |
| 2 | 6 | 5 | `precise_fda_iom_sources` | 11 |
| 3 | 7 | 6 | `additional_official_iom_sources` | 10 |

Each new input in this turn is a page of the public web, so unchanged claims are asked of every
piece again, in the same calls. In this turn the saving is in the calls not made, not in the
evidence calls' input.

### Before and after, per configuration

`python scripts/benchmark_gap_round_calls.py` runs Development's claim check from git and this
change's on the same stand-in model. It counts the calls and the input bytes of the round's
check, for an answer the round revises. It does not write answers or make findings, so it
shows only what the code decides, not what the model does.

| Round adds | Claims | Inputs (size each) | Before: calls (items, labels, evidence) | After | Before: input bytes | After |
| --- | --- | --- | --- | --- | --- | --- |
| A document or table | 25 | 4 (20 KB) | 3 (1, 1, 1) | 2 (0, 1, 1) | 104,434 | 24,252 |
| A document or table | 100 | 4 (20 KB) | 4 (1, 2, 1) | 3 (0, 2, 1) | 121,187 | 41,005 |
| A document or table | 100 | 6 (60 KB) | 4 (1, 2, 1) | 3 (0, 2, 1) | 441,213 | 81,005 |
| A web page | 25 | 4 (20 KB) | 3 | 2 | 104,463 | 104,333 |
| A web page | 100 | 4 (20 KB) | 4 | 3 | 121,216 | 121,086 |
| A web page | 100 | 6 (60 KB) | 4 | 3 | 441,242 | 441,112 |
| No round (a correction, control) | 25 to 100 | 4 to 6 | 1 to 2 | the same | 1,360 to 9,484 | the same |

Per round, on every configuration: one call fewer (the items call). When the round adds a
document or a table: 66% to 82% less input to the check. The control is unchanged.

Seconds, as an estimate: run 25's answer steps averaged 26 seconds a model call (1,537 seconds,
59 calls). One call fewer is about 26 seconds a round.

**Not measured, and expected to be the larger part:** the corrections a round no longer repeats.
In OWEB-09, rounds 1 to 3 made 5 corrections, each a full rewrite and a check (about 4 calls, or
about 100 seconds). The held answer was already corrected for findings unrelated to the gap.
Now its wording is kept and its unchanged claims keep their verdicts, so those findings are not
made again. If a round then needs at most one correction, the estimate is 360 to 442 seconds a
round down to about 100 to 150 seconds. Only a run through the deployed application can show it;
the ledger route's `timing` now records each stage of each answer step for that.

### 1 to 1,000 users

Assumptions, each a choice for illustration, not a measurement: 10 orchestrated turns a person a
day; a turn holds its answer at run 25's rate (1 turn in about 70, with 3 rounds); one round
saves 26 seconds and one model call for certain, and up to 290 seconds (442 down to 150) if the
corrections are not repeated. Run 26 held no answer in 73 turns, which makes every figure zero.

| People | Rounds a day | Calls saved a day | Waiting saved a day: certain | Waiting saved a day: if corrections are not repeated |
| --- | --- | --- | --- | --- |
| 1 | 0.4 | 0.4 | 11 s | 2 min |
| 10 | 4.3 | 4.3 | 1.9 min | 21 min |
| 100 | 43 | 43 | 19 min | 3.5 h |
| 1,000 | 429 | 429 | 3.1 h | 34.5 h |

The waiting is the people's, summed over their turns, not server time. Each call saved is also
one fewer request against the model deployment's rate limit, with its input: 24 KB to 440 KB a
round in the table above.

### Benchmarks after the deploy

Run 27, with the detailed log on, read from the ledger route's `answer_check.timing`:

- every answer step: calls and milliseconds by stage, and `continued_from_step_id` for a round;
- per round: seconds of the answer step, calls, corrections, and the claims kept against those
  asked (`Answer check measured.`: `carried_claim_count`, `partly_carried_claim_count`,
  `asked_claim_count`);
- OWEB-09, which held its answer three times in run 25, in the case list.

If run 27 holds no answer, this document keeps the call counts above and says the seconds are not
measured.
