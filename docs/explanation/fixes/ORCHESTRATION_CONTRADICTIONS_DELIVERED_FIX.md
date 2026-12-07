# Orchestration Contradictions Delivered Fix

Version: 1.0.83
Fixed in: 1.0.83

## Issue

In test run 18, on 1.0.64, four turns ended with `completeness_correction_repeated` after the
final answer check found one contradicted claim: USFS-03 turn 1, ARMY-10 turn 3, FDA-10 turn 3
and TRE-10 turn 4. The failed attempt started another one, which checked the same answer, found
the same claim and stopped. USFS-03 lost its whole answer over one statement.

Three of the four were not contradictions of a source at all:

- **FDA-10 turn 3.** The answer's CSV lists the records the person should request. "Signed
  closure record for the exercise reviewer request" was read as a claim that such a record
  exists. The source says no signed closure exists, so the check said it contradicted the answer.
- **TRE-10 turn 4.** "Reconciliation CSV: a 20-record reconciliation register ..." describes the
  CSV the run itself exports. It was checked against the run's record, whose file list was empty
  while the check ran, and was contradicted.
- **ARMY-10 turn 3.** The person asked for a new accountable role on each outstanding item. Each
  new role differs from the prior register, which the answer step was given as a source, and
  each was contradicted.

USFS-03's was a real difference: the answer said the searched content holds no route geometry,
and the track geometry in its inputs held some.

The 36 caveats the run delivered also quoted bare values. FDA-10's third attempt ended "Some
statements could not be confirmed against the sources: "prior-inspection follow-up";
"prior-reviewer-request-signed-closure"; ...". Since 1.0.56 the check hides a value's JSON
path, so a cell of a CSV output was shown with neither its column nor its row.

### Run 18A: stated gaps that never gathered again

Test run 18A repeated run 18's cases on the same build with "Gather again when the answer states
a gap" on. Three first turns stated a gap and were delivered without gathering again, and nothing
recorded why:

- **FDA-10 turn 1.** The check recorded `requested_content` as met by a stated gap. It also
  found claims no source supported, so it did not pass, and the answer was delivered with the
  caveat. The hold was never reached: it runs only after a check that passed, and the
  delivered-with-gaps exit comes first.
- **OWEB-05 turn 1 and W-09 turn 1.** Each answer gave one of the figures asked for and said
  the others were "Not stated in the retrieved material". The check recorded the requested
  item as met by the answer, so the gaps never reached gather-again. Public sources hold the
  missing figures.

This change adds `conflicting` to the statuses an answer is delivered with, so more answers
would take that exit.

## Decision

Decided 2026-12-07: a contradiction the final check finds is not a failure.

- The answer is delivered.
- Its note tells the person what was contradicted: what the answer says, and what the source
  says.
- The note presents this as information, not as a failure.
- A contradiction alone never fails an attempt and never starts another one.

## Root cause

1. **A contradicted claim withheld the answer.** Under the claim check,
   `answer_deliverable_with_gaps` delivered an answer whose unmet requirements were missing,
   uncertain or unsupported (from 1.0.51). It withheld one with a conflicting requirement. The
   failed step started an automatic continuation, which checked the same answer again.
2. **A proposal was asked of the evidence.** From 1.0.56 a proposal rests on the claims it uses,
   as a conclusion does. It was still asked of the evidence like a statement of fact. A change the
   person asked for (ARMY-10) and a record the answer says to request (FDA-10) differ from the
   sources by design, and the evidence call said "contradicts". A proposal that rests on nothing
   was unsupported under the sources-only basis, so every cell the answer composed in FDA-10's
   first two attempts was listed as unconfirmed.
3. **The run's record did not hold the run's own outputs.** A statement about the run's work was
   asked with the run's record alone: its steps, their states and the files in
   `context.artifacts`. The record did not say which file a render step makes or which results
   each step reads, and its file list was empty while the check ran. The results the answer step
   reads, with their counts and coverage, were given only to the calls about source claims.
4. **A cell of a records output had no place the person can read.** `_segments` gave each value
   a JSON path such as `outstanding_items[0].accountable_role`, and `_claim_words` hides paths. A
   Markdown table cell in the first column had no row.
5. **Only an answer whose check passed could be held.** `stated_gap_requirements` returned
   nothing unless the check's status was `complete`. In the answer step,
   `answer_deliverable_with_gaps` ran before the hold, so an answer that stated a gap and had
   any other unmet requirement was delivered at once. The next attempt could not have
   delivered such an answer as it stood either: it checks again any retained check that did
   not pass.
6. **A partly stated gap was recorded as an answer.** The claim check recorded an item as met by
   a stated gap only when every holding claim that addressed it said the sources do not hold
   something (`_only_stated_as_absent`). One figure given beside two stated as not found made
   the item `answer`.
7. **A skipped hold left no record.** The hold logged and recorded itself. An answer that
   stated a gap and was not held recorded nothing.

## Design

The design was written here before any code changed.

### D0. A contradiction is delivered, with the difference stated

- `conflicting` joins `CLAIM_CHECK_DELIVERABLE_STATUSES`. Under the claim check every content
  finding is now delivered with the note. A broken format still withholds an answer. The check
  made on the whole answer, used when the claim check is off, is unchanged, as it was in 1.0.51.
- The correction round inside the attempt stays. Every finding, a contradiction included, goes
  back to the answer step, which writes the answer again from its inputs. A contradiction that
  remains ends the check as `incomplete`. The answer is delivered with the note and the step
  does not fail, so no automatic continuation starts.
- The claims requirement keeps its status, `conflicting`, and gains `differences`: one line per
  contradicted claim, in the person's terms. Each line gives the answer's words, with their
  column and row, and the words of the piece that states otherwise. A statement about the run's
  own work names the run's record instead of a source. `shown` now holds only what could not be
  confirmed, so a requirement with both kinds of finding carries both.
- The reply's note has two parts. The differences come first, under "A final check found where
  this answer differs from what it was written from:", each as "The answer says "X" (column,
  row); a source says "Y"." Then what could not be confirmed, under the heading used since
  0.261.510. Neither part says the answer failed.
- Each part keeps the cap of 8 lines of at most 400 characters. Past 8 differences, the eighth
  line counts the rest.

### D1. A proposal is judged by its reasons, not by the evidence

- A proposal is not asked of the evidence. It is the answer's own recommendation: no source
  states it, and no source states otherwise.
- A proposal that rests on claims holds when they hold and it follows from them, as since 1.0.56.
- A proposal that rests on nothing holds under every knowledge basis. There is nothing in the
  answer it could fail to follow from.
- A conclusion is unchanged: it is asked of the evidence, and a source can contradict it.

### D2. The run's record holds the run's own outputs

- Each step in the run's record says what it reads and which file it makes, from the approved
  plan:
  - an input bound to the same result as one of the answer step's inputs is named by that
    input's name, which is also the name of its piece;
  - an output of another step is named by that step and output;
  - a result from an earlier turn is marked as one.
  - A render step names the file it makes (`file_name`, `output_format`), whether or not it has
    run yet.
- A statement about the run's work is asked with the run's record and the results the answer
  step reads: a composed answer's inputs, or a retained final report's other outputs. Each
  carries its kind, completeness (counts and coverage), columns and value. "Reconciliation CSV:
  a 20-record register" is then checked against the step that exports it and the 20 records it
  exports.
- Every other claim is asked with all of the evidence, as before. A proposal is asked with none.

### D3. Each cell named by its column and row

- A value of a records output is named by its column and its row.
  - The column is the declared column name, which is the CSV header.
  - The row is named by the value of its key column. The key column is the first declared
    column whose values are present, scalar and distinct in every row. With no such column, the
    row is named by its number.
  - A cell of the key column is named by its row number, so its value is not repeated.
- The labels call and the evidence call are given the same place. The answer step is still given
  the path as well.
- A Markdown table cell in the first column gets its row number. The other cells keep the row's
  first cell, as before.
- `_claim_words` shows a value as `"value" (column, row)`.
- Other structured outputs keep the 1.0.56 behavior.

These labels and places come from typed structure the run already has: the kinds the labels call
assigns, the plan's bindings and render arguments, the result handles, and the declared columns.
Nothing reads the answer's wording to decide anything.

### D4. An answer delivered with what it could not confirm may still gather again

Added after run 18A, with the decision above unchanged: a contradiction is delivered with its
note and never fails an attempt.

- `stated_gap_requirements` returns the requirements met by a stated gap whenever the answer may
  be delivered as it stands. That means the check passed, or it left only what an answer is
  delivered with (`answer_deliverable_with_gaps`). An answer the check withholds is never held.
  It fails as before.
- In the answer step, the hold comes before the delivered-with-gaps exit. When the attempt
  admits a hold, an answer whose check reports a stated gap is held, whether or not the other
  requirements were met. A difference or a claim no source supports does not stop the hold.
  The held answer, or the one a plan that gathers more writes, is delivered with its note.
- When no plan gathers more, the next attempt delivers the held answer from its saved check
  with no model call, as it does for a check that passed. A retained check that left only what
  an answer is delivered with is final: it is not checked again. A retained check whose answer
  was withheld is checked again, as before.
- A stated gap that is not held is recorded with why:
  - `not_the_turns_answer`: the step does not write the turn's answer;
  - `attempt_not_admitted`: the attempt was not admitted to hold one. An attempt is not
    admitted when it is a later attempt, nothing follows it, its plan has no step that gathers
    or has one that acts outside the conversation, or the setting is off;
  - `retained_final_answer`: the turn's answer is a final report an earlier step made, which is
    checked but never written again.

  The record is:
  - `gather_again_skipped` on the step's answer-check report;
  - an `answer_states_gap` observation in the turn's ledger, with `outcome` `delivered` and the
    reason as its `rule`;
  - a log line with the attempt's index and whether the attempt is followed.

  A held answer's observation gets `outcome` `held`.

### D5. A stated gap is the check's own typed outcome

- Under the claim check, a requested item is met by a stated gap when a claim that addresses it
  says what was gathered does not hold something (kind `absence`) and holds, that is, no piece
  holds what it says is missing. This holds in whole or in part: claims that give what was
  found may address the same item. A figure given beside two stated as not found is a stated
  gap.
- An absence claim that addresses no requested item, such as a remark about coverage, is not a
  stated gap. An absence claim a piece contradicts is a difference, stated in the note.
- For each such item, the requirement's reason names the answer's own statements of what was
  not found, each with its column and row. The planner is given this reason.
- It is read from the kinds the labels call assigns, the items each claim addresses and the
  evidence call's verdicts. Nothing reads the answer's wording.
- The check made on the whole answer is unchanged. How a requirement was met is that check's
  own judgment, and its policy already says "in whole or in part".

### What this does not change

- A conclusion is still judged for following from the claims it rests on. An answer's own
  classification labeled as a conclusion can still be found not to follow (TRIB-04's ids and
  dispositions, a Priority column).
- A structured output whose schema marks no content field is content throughout, so its values
  carry no column or row (the USFS-03 map overlay).
- Framing sentences, form blanks and fenced blocks are checked as before.
- An item shown as missing although the answer addresses it is not changed here.
- The check made on the whole answer still withholds an unsupported or conflicting answer.
- When an attempt may hold its answer (`gather_again_admitted`) is unchanged, and the planner is
  still asked once per turn.
- A gap no source could fill, such as a placeholder code, is held like any other. The planner is
  asked once, and the held answer is delivered when it writes no plan.
- An answer checked against the application's three requirements that leaves a requested item
  unaddressed is not held, even when it states a gap for another item. There the requested
  items are one requirement, which is missing rather than met by a stated gap. The answer is
  delivered with what is missing stated, as before. An answer checked item by item is held for
  the item it states as not found.

## Technical details

### Files modified

- `application/single_app/functions_claim_check.py`: proposals are not asked of the evidence
  and hold when they rest on nothing; work claims are asked with the run's record and the
  results the step reads; records cells and first-column table cells carry their column and row;
  the claims requirement carries `differences`; `CLAIM_CHECK_VERSION` 5. A requested item the
  answer says, in whole or in part, that what was gathered does not hold is met by a stated gap,
  and its reason quotes those statements with their places (`_stated_as_absent`,
  `STATED_GAP_REASON`).
- `application/single_app/functions_task_completeness.py`: `conflicting` is deliverable under
  the claim check; the note states the differences first; `differences` is in the public report;
  `check_and_correct` passes the names of the results the step reads. `stated_gap_requirements`
  also gives the stated gaps of an answer delivered with its gaps.
- `application/single_app/functions_orchestration_composition.py`: the run's record names what
  each step reads and the file each render step makes; both answer checks pass the results the
  step reads; the delivered log counts the differences. The hold comes before the
  delivered-with-gaps exit; a retained check that left only what an answer is delivered with is
  final; a stated gap that is not held is recorded with why (`_gap_not_held`), and a held one's
  observation has `outcome` `held`.
- `application/single_app/config.py`: version 1.0.83.
- `functional_tests/test_orchestration_contradictions_delivered.py`: new. Its turn's models can
  label a part of the answer as a stated gap.
- `functional_tests/test_orchestration_stated_gaps_gather_again.py`: new (run 18A).
- Updated tests: `test_orchestration_claim_check.py` (a contradiction is now deliverable, the
  first column's row number, the `differences` line) and `test_orchestration_answer_redesign.py`
  (the runtime case now completes with the difference stated instead of failing).
- `docs/explanation/features/ORCHESTRATION_CLAIM_CHECK.md`,
  `docs/explanation/features/ORCHESTRATION_GATHER_AGAIN.md` and the release notes.

### Testing

`functional_tests/test_orchestration_contradictions_delivered.py` covers, with cases built from
USFS-03 and the three run 18 misreads:

- a full turn whose check finds only a contradiction: the answer step gets one correction round,
  writes the same answer, and the answer is delivered in the same attempt. The run completes,
  the step does not fail, no further check or attempt starts, and the reply ends with the
  difference under its own heading;
- a full turn with a statement about the file a later render step makes (TRE-10): it is asked
  with the run's record and the result the answer step reads, and the record names what each
  step reads and the file the render step makes before it runs;
- the note's two parts, their order, the cap and the wording of each kind of line;
- a records cell named by its column and its row's key, a key cell by its row number, rows
  without a key by number, and a Markdown table's first column by its row number (FDA-10);
- proposals that are not asked of the evidence (ARMY-10 and FDA-10), a conclusion that still is,
  and a proposal's judgment carried while it and its reasons are unchanged;
- `_input_pieces` and `_run_record` with render steps and a result from an earlier turn.

`functional_tests/test_orchestration_stated_gaps_gather_again.py` covers, with cases built from
run 18A:

- a requested item given in part and stated as not found in part (OWEB-05, W-09) is met by a
  stated gap, with the answer's statements and their places as its reason. A remark about
  coverage that addresses no item, and a statement a source contradicts, are not. The same holds
  for the per-item requirements used without the application's three obligations;
- which checks give their stated gaps: one that left something missing does; the check made on
  the whole answer, which withholds an unsupported or conflicting answer, does not, and under the
  claim check the same findings do; a broken format does not;
- a full turn whose answer states a gap and differs from a source (FDA-10): it is held, the
  planner writes no plan, and the next attempt delivers it from its saved check with no model
  call. The reply carries the difference, and the skip is recorded with why;
- a full turn nothing follows: the answer is delivered at once, and the skip is recorded on the
  report, in the turn's ledger and in the log;
- a step that does not write the turn's answer, an attempt not admitted, and a retained final
  report, each with its reason.

Targeted runs, one pytest process per file, all passing:

| File | Result |
|------|--------|
| `test_orchestration_stated_gaps_gather_again.py` | 6 passed |
| `test_orchestration_contradictions_delivered.py` | 10 passed |
| `test_orchestration_claim_check.py` | 14 passed |
| `test_orchestration_gather_again.py` | 9 passed |
| `test_orchestration_answer_redesign.py` | 20 passed |
| `test_task_completeness_runtime.py` | 56 passed |
| `test_orchestration_answer_check_caveats.py` | 8 passed |
| `test_task_completeness_presentation_findings.py` | 14 passed |
| `test_orchestration_reported_not_refused.py` | 4 passed |
| `test_orchestration_run12_findings.py` | 17 passed |
| `test_orchestration_run13_findings.py` | 24 passed |
| `test_orchestration_run17_settings_binding.py` | 12 passed |
| `test_orchestration_conversation_references.py` | 5 passed |
| `test_orchestration_workflow_proposal_answer_outcome.py` | 26 passed |
| `test_orchestration_server_continuation.py` | 10 passed |
| `test_orchestration_result_contracts.py` | 47 passed |
| `test_orchestration_run9_findings.py` | 11 passed |
| `test_orchestration_turn_ledger_recording.py` | 6 passed |
| `test_orchestration_document_derivation_reliability.py` | 29 passed |
| `test_document_analysis_evidence_matching.py` | 193 passed |
| `test_document_analysis_final_results.py` | 54 passed |
| `test_document_analysis_observation_identity.py` | 20 passed |
| `test_docs_release_notes_integrity.py` | 1 passed |
| `test_docs_release_notes_earlier_major_line.py` | 2 passed |
| `test_versioning_helper.py` | 2 passed |

No golden fixture covers these modules, and none of them is in the Cosmos boundary inventory.
The full suite was not run: `log_event`, settings and shared fixtures are unchanged. The fix has
not been measured by a test run in the deployed app; the design was checked against the 36
caveats and four failed checks saved from run 18. The saved checks of the three run 18A first
turns were recomputed with this code from their saved claims and verdicts, with no model call:
FDA-10's requested content stays met by a stated gap, and OWEB-05's and W-09's change from
`answer` to `stated_gap`.

## Validation

### Before

- A contradicted claim withheld the answer, failed the step and started another attempt that
  checked the same answer.
- A caveat quoted a records cell as `"prior-reviewer-request-signed-closure"`.
- With gather-again on, an answer that stated a gap and had a claim no source supported was
  delivered without gathering again, and nothing recorded why (FDA-10 turn 1).
- An item given in part and stated as not found in part was recorded as met by the answer, so
  its gap never reached gather-again (OWEB-05 and W-09 turn 1).

### After

- The answer is delivered. Its note reads, for example:

  ```
  A final check found where this answer differs from what it was written from:
  - The answer says "The searched content does not contain route geometry."; a source says "Track T1 runs 12 km north-east from the staging area.".
  ```

- A records cell reads `"prior-reviewer-request-signed-closure" (record_id, row 4)`, and a cell
  in that row reads `"Signed closure record ..." (supporting_record,
  prior-reviewer-request-signed-closure)`.
- Such an answer is held when its attempt may hold one, and its requirement reads, for example:

  ```
  For "FY 2025 receipts, outlays and deficit", the answer says the sources do not hold: "Not stated in the retrieved material" (Amount, Federal receipts); "Not stated in the retrieved material" (Amount, Federal outlays).
  ```

- When no plan gathers more, the next attempt delivers the held answer from its saved check,
  with its note. A stated gap that is not held carries `gather_again_skipped`
  (`attempt_not_admitted`, `not_the_turns_answer` or `retained_final_answer`) on its report, an
  observation in the turn's record, and a log line.
