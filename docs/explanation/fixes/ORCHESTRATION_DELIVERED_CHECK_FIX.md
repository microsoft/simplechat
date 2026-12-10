# The Answer Check Judges What the Turn Delivers Fix

Version: 1.0.147
Fixed in: 1.0.147

## Issue

In test run 21, on 1.0.139, two orchestration turns told the person that part of the request
might be missing, or that the answer differed from the run's record, although a later step of
the same turn made the file in question.

- **ARMY-08, turn 3.** The plan was `read_setup_sources` (action_invoke) →
  `prepare_setup_report` (compose) → `render_setup_report` (render_file, a `.docx`). The compose
  step's check listed "DOCX export containing the resource checklist and tabletop setup
  timeline" as a requested item. No part of the Markdown answer could be that file, so the check
  recorded `requested_content` as missing. It spent its one correction on it and ended
  `completeness_correction_repeated`. The reply said "Part of what you asked for may not be
  covered", and the next step made the `.docx`.
- **FAA-10, turn 2.** The plan ended `draft_word_brief` (compose) → `render_word_brief`
  (render_file). The answer said "Word briefing made: `daily_exercise_performance_briefing.docx`".
  The claim check asked this statement about the run's own work against the run's record,
  which gave `render_word_brief` the state `not_run_yet`. The verdict was `contradicts`, and the
  reply's note stated the difference "this run's record shows `"state":"not_run_yet"`", although
  the file was delivered with the answer.

Both answers were checked when the answer step ran, before the step that makes the file. The
reply's note was then built from that check.

## Root cause

- **What a render step owns was judged in the compose step's check.** The items call is given
  the outputs the run delivers with the answer (`_delivered_outputs`), but only files already
  made. A file of a later render step was not among them, so an item that asks for the file
  itself could be provided only by the answer's text, which cannot be a file.
- **The run's record described the run when the answer was written, not when it is read.** A
  step after the answer step was `not_run_yet`, and `files` held only files already made. A
  statement that the file was made was checked against a record that, at that moment, said it
  was not.
- **The note was built from those checks as made.** Nothing confirmed or settled what a later
  step did before the note was written.

## Technical details

### Files modified

- `application/single_app/functions_claim_check.py` (`CLAIM_CHECK_VERSION` 9)
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/config.py` (1.0.147)
- `functional_tests/test_orchestration_delivered_check.py` (new)
- `functional_tests/fixtures/orchestration_delivered_check_cases.json` (new)
- `functional_tests/test_orchestration_answer_check_caveats.py`,
  `functional_tests/test_orchestration_contradictions_delivered.py` (the record's new state,
  and the evidence call's new field)
- `functional_tests/cosmos_response_boundaries.json` (`HarnessExecution._finalize` reviewed,
  four owners' module digests carried)

### Each judgment is made when the step that owns it has run

One design covers both cases. The answer check runs when the answer step runs, as before.
What belongs to a later step is typed when the check is made, and settled once the run's steps
have run.

**What a later step owns, typed from the plan.**

- `_planned_files` lists each enabled render step of the approved plan that has not run, with
  the file name and format its arguments give.
- `_delivered_outputs` adds each of them as a delivered file with `awaits`, the step that makes
  it. The items call is given the file's kind and description, never the step.
- An item whose `delivered` names such a file keeps `awaits` (`normalize_items`). The item is
  provided by the file, so the answer step is not asked for it.
- `ITEMS_POLICY` now says that a delivered file may be made by a later step, and that a file
  itself, such as an export, is what a delivered file is: the answer's text provides what the
  file contains, never the file.

**The run's record is of what the turn delivers.**

- A step that runs after the answer step has the state `runs_before_delivery`
  (`STATE_BEFORE_DELIVERY`). Before, it was `not_run_yet`.
- `files` lists the files the run delivers with the answer: those it has made and, with
  `made_by`, those such a step makes.
- `ASK_POLICY` tells the evidence call that the answer is read when the run has ended. A
  statement that such a step's work was done, or its file made, is judged by what the record
  lists for that step: supports when the record lists that work or file, contradicts when it
  lists otherwise (another name or format, for example).
- Where a call holds the run's record while such steps exist, its verdict format asks
  `awaits`: a closed choice of those step IDs, or an empty string (`AWAITS_POLICY`). A verdict
  naming any other step is refused and asked again (`verdict_invalid`). A claim whose every
  supporting verdict waits on a step keeps `awaits` (`decide`).
- A call that does not hold the record asks nothing new: its format and policy are unchanged.

**What waits, on the requirement.** A requirement lists what waits in `awaits`
(`requirements_from_claims`). Each entry gives:

- the step;
- its kind: `item` or `claim`;
- the file the step makes (typed from the plan);
- the words the note uses if the step does not do its work: the person's own words for an item,
  and the answer's words for a claim.

The check counts them as `awaited_output_count`, `awaited_item_count` and `awaited_claim_count`.

**Settled once the steps have run.** Before it builds the reply's notes, `_finalize` calls
`settle_answer_checks`, which calls `settle_awaited` for each step's report. Both are
deterministic and model-free.

- A step that makes a file did its work when the output service holds that file completed,
  available and committed: the same facts the reply's file list reads. A step that makes no
  file did its work when its record is `completed`.
- **A step that did its work:** the requirement stands as checked, and the entry is recorded as
  `settled: made`.
- **A step that did not:**
  - an awaited item becomes missing, stated in the person's own words as any missing item is
    (`SHOWN_MISSING`);
  - an awaited claim becomes a difference: "The answer says …; this run's record shows "the
    step that makes <file> did not complete"";
  - the report is delivered with gaps (`delivered_with_gaps`). A check that had passed ends
    `incomplete` with `completeness_awaited_step_not_completed`.
- The settled step records are saved with the reply, in the same update, so the turn's ledger
  and the run's steps show the check as it stands after all steps.
- The log `Answer check settled against the files the run produced.` counts
  `awaited_made_count` and `awaited_not_made_count`.

Only a reply that carries the answer settles anything. An answer held to gather again (class 1,
PR 2157) keeps its check as it was made.

### What stays

- A real missing part is still reported, and so is a file its step did not make.
- A contradiction the check finds is delivered in the note, never a failed turn.
- A check that waits for nothing is unchanged. Its report is returned as it is.
- `delivery_notes` still says "Not delivered: … The file was not created." for a file that never
  started. The note from the settled check says what the answer claimed or the person asked
  for.
- The check made on the whole answer is unchanged. It already has `delivery_verified_separately`.

### Compatibility

`CLAIM_CHECK_VERSION` moves from 8 to 9. A check record saved by version 8 is not resumed or
carried, as with every earlier version change. A report saved before 1.0.147 has no `awaits`,
and `settle_awaited` returns it unchanged.

## Validation

### Tests

`functional_tests/test_orchestration_delivered_check.py` (14 tests, from the run's saved plans,
checks and outputs, fetched read-only from the beta app with IDs, document names, the action
reference and the person's name replaced):

- **ARMY-08 turn 3.**
  - *Before:* with what 1.0.139 gave the check, the check reproduces the run's outcome: one
    correction, `completeness_correction_repeated`, the same `requested_content` reason, and a
    note saying part of the request may not be covered.
  - *After:* the planned `.docx` is a delivered output that `render_setup_report` makes. The
    check passes on the first answer, and nothing is asked of the answer step. Settled against
    the run's saved output, nothing is said after the answer.
  - *Render step fails* (four ways: no output, not completed, unavailable, not committed): the
    export is stated as missing, in the person's words.
- **FAA-10 turn 2.**
  - *Before:* with the record 1.0.139 built, the check reproduces the run's exact difference
    and note.
  - *After:* the record shows `render_word_brief` as `runs_before_delivery` and the `.docx` with
    `made_by`. Only the call holding the record asks `awaits`. The statement holds and waits
    for that step, and the answer's stated gap is still a stated gap. Settled against the run's
    outputs, there is no difference and no note.
  - *Render step fails:* the statement is stated as a difference naming the file.
- **Typed fields.** `awaited_steps`, `normalize_verdicts` refusing a step the call did not list,
  `decide`, `delivered_outputs`, `normalize_items`, a report that waits for nothing, and a later
  step that makes no file, settled by its status.
- **Two full turns** of the run 21 shape (read → write → render), with the models as the only
  stubs:
  - the render step makes the file: no correction, and no note;
  - the render step fails: the reply states the difference and the missing export, the run's
    record keeps the settled check, and the turn is not failed for the check.

### Before and after

| Turn | Before (run 21, 1.0.139) | After (1.0.147, on the saved plan and outputs) |
|---|---|---|
| ARMY-08 t3 | `requested_content` missing, 1 correction, "Part of what you asked for may not be covered" | Export provided by `render_setup_report`; check `complete`, 0 corrections; no note |
| FAA-10 t2 | `claims_hold` conflicting: "this run's record shows `"state":"not_run_yet"`" | Statement supported, waits for `render_word_brief`; settled `made`; no difference |
| Either, render step fails | (not observed) | Missing export or difference stated; answer delivered |

### Test runs

- `test_orchestration_delivered_check.py`: 14 passed.
- 39 existing files that reference the changed modules, one pytest process each: all passed.
  One file crashed at import on a Windows access violation in a subprocess, and passed when run
  alone.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
