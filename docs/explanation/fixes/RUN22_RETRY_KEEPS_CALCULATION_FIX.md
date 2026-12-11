# A Retry Keeps the Calculation, and the Calculation's Author Sees Long Rule Text

Version: 1.0.176
Fixed in: 1.0.176

Finding G of run 22 (build 1.0.170), TRE-10: ten CSV files whose rows trace one month of
spending from contract to accepted receipt. In nine files the rule for the file is written in
one cell of a `source_rule` column, 535 to 814 characters long; the receipts file repeats a
273-character rule on every row.

- **Turn 1.** The calculation step ended `calculation_rule_undefined`. The planner's revision
  dropped the calculation step and lowered the answer's requirement from `calculation` to
  `overview`. The answer then came from the prepared rows, and its figures were the composing
  model's own.
- **Turn 2** ("Include all ten files, but don't hide unmatched records."). Attempt 1 failed
  `calculation_program_invalid`. Attempt 2 ran the same plan and "completed", but reported
  every record as an "unresolved source-rule gap".

Two changes, one for each turn: a revised plan keeps the calculation (G1), and the
preparation lists long text values (G2). Both are typed facts given to the model. Neither
reads the question, the rule text or the model's wording.

## Issue 1 (G1): a revision dropped the calculation

### What happened

The plan approved for turn 1 had three steps: prepare, a `relate` calculation over all ten
files, and an answer whose `tabular_requirement` was mode `calculation` for all ten
documents. The calculation failed `calculation_rule_undefined`, which the plan revision does
not treat as revisable within the same plan, so the planner was asked for a revision. It
kept the preparation and wrote one new step: an answer with mode `overview`, reading the
prepared context with `allow_partial`. `check_successor_plan` accepted it: the step used a
capability the approved plan used, named no new source, and kept every deliverable.

### Root cause

The successor check guarded scope (capabilities, sources, actions) and deliverables, but not
how the answer is grounded. Lowering a calculation requirement is a narrower plan by every
check, so it passed. Run 21 TRE-14 did the same.

### Fix

`check_successor_plan` (`functions_orchestration_plan_successor.py`) refuses a successor that
no longer requires a calculation for a document the approved plan required one for:

- `calculation_requirements(plan)` lists the documents an enabled step names in a
  `tabular_requirement` of mode `calculation` or `calculation_answer`, with the mode.
- Any document in the approved plan's list and not in the successor's is refused
  `calculation_requirement_dropped`, under `plan_revision_invalid`, with
  `documents_no_longer_calculated` and `calculation_required_for`, each a list of
  `{mode, document_ids}`.
- `PlanRevision.context()` gives the planner `calculation_required_for` before it writes,
  when there is one. `PLAN_REVISION_INSTRUCTIONS` describes the entry in one bullet.

The check is in the one place every successor passes: the planner's revision, the gap loop,
a plan the server writes, and a saved revision checked again when it is read. The plan
validation already requires a `calculation` requirement to read a calculation step's
results, so a successor that keeps the requirement keeps a calculation step. That step may
be written again with another question.

A calculation that keeps failing now ends the turn failed at the round limit, instead of
answering without it. That consequence was accepted.

## Issue 2 (G2): the rules never reached the calculation's author

### What happened

Turn 2's plan asked the preparation for `source_rule` as a context column of the receipts
file only. For the other nine, the preparation's per-column profile (`column_values`) listed
distinct text values only up to 120 characters, so each file's rule appeared as
`"text_longer_than_listed": 1`. The calculation's author said it could not see the rules. It
then declared one blanket rule undefined over every classification field, and the result was
kept as `rule_already_stated` (the run 21 design, 1.0.161). Attempt 2 ran the same plan, so
the same thing happened.

### Root cause

A text value longer than `TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH` (120) was counted and never
kept, in any budget. A rule written once in a file is exactly such a value.

### Fix

`prepare_tabular_source_context` and `_column_values` (`functions_tabular_merge.py`):

- While reading, the distinct long text of each column is kept within the same count (50)
  and the table's byte budget (24 KB). Past either it is dropped, with the reason
  `more_distinct_values_than_listed` or `table_limit`.
- After every list of shorter values, the long values are listed under `long_text_values`
  from the table budget those left, a column whole or not at all. A column whose long values
  are listed no longer reports `text_longer_than_listed`.
- A column whose long values are not listed keeps the count and says why in
  `long_text_values_not_listed`, with the existing closed reasons
  (`TABULAR_TEXT_VALUES_NOT_LISTED`).
- A context column lists none: its cells are already given whole in `context_columns`.
- `withdraw_text_column_listings` withdraws long lists first (any column, last first), with
  `preparation_limit`, before any short list. A preparation that fit its 96 KB limit before
  1.0.176 keeps everything it had.

The context's version does not change; the new keys are additions to `column_values`.

## Technical details

### Files modified

- `application/single_app/functions_orchestration_plan_successor.py`: the check,
  `calculation_requirements`, and the revision context entry.
- `application/single_app/functions_orchestration_planner.py`: one bullet in
  `PLAN_REVISION_INSTRUCTIONS`.
- `application/single_app/functions_tabular_merge.py`: long text values, their reasons, and
  their withdrawal.
- `application/single_app/config.py`: version 1.0.176.
- `functional_tests/test_orchestration_run22_retry_keeps_calculation.py` (new) and the fixture
  folder `functional_tests/fixtures/orchestration_run22_tre10/`: TRE-10's saved plans
  (`plans.json`) and its ten source files, IDs replaced.
- `functional_tests/test_orchestration_run18_calculation_rules.py` and
  `functional_tests/test_tabular_formatted_numbers_and_column_profile.py`: a long value is now
  listed, not only counted.
- Docs: `MULTI_FILE_TABULAR_CALCULATIONS.md`, `ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md`
  (section 7.5), release notes.

### Impact

- One more check of a successor plan, over its steps' requirements: no model call, no store
  read.
- A preparation can grow by the long values it lists, bounded by the table budget and the
  preparation limit, which withdraws them first.
- A run 21 decision is reversed: a revision may no longer answer in place of a failed
  calculation.

## Validation

The fixture is TRE-10's real data, read from the saved runs: the ten source files, byte for
byte (checked by SHA-256 against the stored files), and the saved plans (checked by a
canonical digest against the stored plans).

### G1 on the saved plans

| Plan | Before | After |
| --- | --- | --- |
| Turn 1's revision (prepare kept, answer in `overview`) | Accepted | Refused `calculation_requirement_dropped`, naming all ten documents |
| Turn 1's plan with the calculation step written again | Accepted | Accepted |
| Turn 2's plan run again (attempt 2) | Accepted | Accepted |

### G2 on the real files

| Preparation | Size before | Size after | Limit | Rules the author sees |
| --- | --- | --- | --- | --- |
| Turn 2 (rule column asked for in receipts only) | 86,126 bytes | 92,365 bytes | 98,304 | Before: 1 (receipts). After: all 10, nothing withdrawn |
| Turn 1 (rule column asked for everywhere) | 94,172 bytes | 94,172 bytes | 98,304 | All 10, unchanged |

### Tests

- `test_orchestration_run22_retry_keeps_calculation.py`: 10 tests (G1 on the saved plans,
  the revision context and instructions; G2 on the real files, the closed reasons, and the
  withdrawal order).
- The plan revision, gap loop, gather again, wider plan approval, tabular preparation,
  run 9/11/15/18/19/21 and planner golden files, one process per file.

Whether a calculation now succeeds on TRE-10 is for the next run to show: these tests prove
what the planner and the author are given and what is refused, not what a model writes.
