# Third 30 November 2026 Run: Findings That Never Reached Their Author

Version: 0.261.509
Fixed in: 0.261.509

## Issue

The third 40-case test run on 30 November 2026 (deployed build 0.261.508) recorded 101
orchestrated turns: 72 completed, 24 failed, 3 paused, 1 could not be planned and 1 asked a
question. The run before it had 13 failed turns. 21 of the 24 failures were saved as "The
request was only partially completed."

Each failed turn was traced in the server records and in the saved run. They fall into six
causes, and all six are the same kind of fault: something was wrong, and the model that could
have corrected it was not told what.

| Cause | Turns lost | Evidence |
| --- | --- | --- |
| A calculation step stopped after being "told the same finding twice" | 15 of the 31 calculation steps that ended without a result | 9 of the 15 were `relational_source_unused`, a finding that did not say which dataset was unread, so every occurrence had the same identity |
| A join declared `unmatched: error` met a row with no match | 4 turns (two cases that passed the run before) | `relational_match_missing` was not a finding returned to the author. The step ended on the first such row with up to five authoring calls unused |
| The answer check failed an answer for "not placing the chart token" | 2 turns, both attempts each | The check was shown the answer after the server had replaced the token with the chart. No correction could restore it (`completeness_no_progress`) |
| Rows bound to Word comments were refused as "The declared output format is invalid" | 1 turn, both attempts (the same case failed the run before) | The specific rule was known to the server and not told to the rows' author, which returned the same rows |
| A plan named an earlier result it had not been offered | 1 turn | `result_reference_untrusted` was not sent back to the planner. One refusal ended planning |
| A file render refused for its content was run again unchanged | 2 turns, 10 to 12 minutes each | A PDF (`layout_overflow`) and a Word file (`invalid_data`). The second attempt reused the same prepared content and rendered the two files already delivered again |

Three things reported about the run were checked and are not faults:

- **A run "stuck as running".** The run was the second attempt of the PDF case above. It
  finished 12 minutes after it started. It should not have been started, which is the sixth
  cause.
- **The same message "saved twice", or a failure note beside an answer.** Each attempt of a
  turn saves one message, and the earlier one is marked as replaced. The page shows one
  message for the turn. Every turn in both lists had exactly two attempts.
- **A planning failure "not saved".** The failure is saved on the user's message and is shown
  again after a reload.

## Root cause

**The correction rule and a finding with no names.** An author is asked again while the finding
it is given is one it has not been given before. A finding's identity is what the author is
told. `relational_source_unused` said only that the result did not read every declared
dataset, so two programs that left out two different datasets produced the same finding, and
the second ended the step. A second attempt starts with the previous attempt's last finding
already given, so it could end on its second call.

The rule also assumed the author still held the earlier finding. Each call to the calculation
author is a new message that carried only the latest finding and the rejected program. An
author correcting a join could drop a dataset it had been told to keep three calls earlier,
without ever having been shown that finding again.

**An unmatched join.** A join whose matches contradict the cardinality its author declared has
been returned to the author since 0.261.477. `unmatched: error` is the same kind of
declaration and was left out of that list.

**The answer check.** The composer is told to write `[[chart:<id>]]` where a chart belongs, and
the server replaces the token with the chart. The check and its corrections read the text
after that replacement, with the instruction to place the token still in front of them.

**Rows bound to Word comments.** The projection that attaches comment metadata to the rows
raises one of several specific messages. They were collapsed into one result code that the
correction text has no wording for.

**A result the plan was not offered.** The refusal was raised with no rule and no names, and
its code was not one the planner is asked to correct.

**The repeated render.** Whether a failed attempt gets a next one is decided from each failed
step's failure. A render failure carried no statement of whether the same content could render
differently, so a refusal of the content looked like any other failed step.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `functions_tabular_relational.py` | `relational_source_unused` names the datasets the result reads and does not read, the steps that read an unread dataset, and their positions in the declared order. A join with `unmatched: error` counts every unmatched row, then raises `relational_match_missing` with the side, the counts and the key columns (`left_unmatched`, `right_unmatched`) |
| `functions_orchestration_native_results.py` | `relational_match_missing` is returned to the author. Every finding a step has given is kept (`told`) and sent with each correction as `earlier_rejections`, including the previous attempt's. Two log fields: `unread_dataset_positions` and `finding_returnable` |
| `functions_orchestration_checkpoints.py` | The saved authoring state accepts `told`, and the previous attempt's is read with its program |
| `functions_orchestration_composition.py` | The answer check and its corrections read the answer with chart tokens in place; the delivered answer is placed afterwards. A row rule goes back to the rows' author. One record when a check does not pass |
| `functions_orchestration_excel.py` | `DispositionRowError` for a rule the rows broke, with wording the author can act on. Faults in the comment input stay as they were |
| `functions_task_completeness.py` | A correction call that fails records the error's type and code |
| `functions_orchestration_result_contracts.py`, `functions_orchestration_schema.py`, `functions_orchestration_planner.py` | An unknown earlier result is refused under the rule `existing_result_unknown`, with the name used and the names offered, and is sent back to the planner. The planning record of each step adds `document_count` and `native_operation` |
| `functions_orchestration_rendering.py`, `functions_orchestration_executor.py`, `functions_orchestration_schema.py` | A render refused for its content marks its failure `repeats_on_retry`, which the next-attempt decision reads |

### What did not change

- The correction rule itself: an author is still asked again only for a finding it has not
  been given, and never past six calls. What changed is that findings are specific and the
  author holds all of them.
- A calculation's result must still read every dataset its step is given. See "Open" below.
- An answer the check finds incomplete is still withheld. See "Open" below.
- Image tokens are placed before the check, as before. They follow the same mechanism as
  chart tokens; no turn in the run used one, so that path was left alone.

### New records for reading a run

| Record | Fields |
| --- | --- |
| `Calculation program returned to its author.` | `unread_dataset_positions` (positions in the planned document order), and `native_missing_count` / `native_value_count` on the two findings above |
| `Native result bridge did not complete.` | `finding_returnable`: with the last returned finding of the same step this says whether it stopped on a finding that is not returned, one given before, or the ceiling on calls |
| `Answer check did not pass.` | `check_status`, `reason_code`, `check_kind`, `corrections`, `checks`, `unmet_requirement_count`, `candidate_validation_code`, `candidate_rule_stated`, `chart_count` |
| `Task completeness verification unavailable.` | Now also written when a correction call fails, with `error_type` and `error_code` |
| `Step binding diagnostic.` | `document_count`, `native_operation` |

### Tests

`functional_tests/test_orchestration_run7_findings.py`, seven tests, one per cause and one for
the author's list of findings. Two existing tests were updated for the new finding text and
detail (`test_tabular_relational_calculations.py`, `test_word_comment_extraction.py`).

## Validation

The fixes are covered by the tests above. None of them has been run through the deployed
application. The measure is the next run of the same 40 cases:

| Measure | Third run (0.261.508) | Expected to move |
| --- | --- | --- |
| Calculation steps ended on a finding given before | 15 | Down. The remaining ones are an author that returns a fault it was shown in the same message |
| Calculation steps ended on `relational_match_missing` | 4 | 0 |
| Answer checks ended `completeness_no_progress` with a chart in the answer | 4 (2 turns, 2 attempts) | 0 |
| Second attempts after a content-refused render | 2 | 0 |
| Turns that could not be planned on an unknown earlier result | 1 | 0 |

## Open

These were found in the same run and are not changed here. Each is a decision about the design
more than a defect in it.

1. **One calculation must read every table its step is given.** The largest group of failures
   in every run is a single program over eight to ten tables whose result must derive from all
   of them (`relational_source_unused`, and at planning `tabular_requirement_sources_incomplete`).
   The proposal's principle is that an unread selected source is reported, not refused. Tables
   are the one place that still refuses.
2. **An answer the check finds incomplete is withheld.** In the run a Word note was withheld on
   both attempts because its table rows did not each carry a citation, and the correction call
   failed. Delivering the answer with the unmet requirement stated is the alternative.
3. **A failed step ends the attempt.** A render refused for its content, a web search that was
   rate limited and an action that returned nothing all end the turn. Returning the failure to
   the planner or to the content's author is the unbuilt part of section 7.5 of the proposal.
4. **A rendered file takes two to four minutes.** A 45 KB slide deck took 250 seconds, most of
   it in checks around the render. Not traced.
