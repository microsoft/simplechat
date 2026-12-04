# An Unread Table and an Unmet Answer Requirement Are Reported, Not Refused

Version: 0.261.510
Fixed in: 0.261.510

## Issue

Two rules ended a turn where reporting would have kept it. Both were found in the third test
run of 30 November 2026 (build 0.261.508).

| Rule | What it cost |
| --- | --- |
| A calculation's result must derive from every table its step is given | 12 turns ended `calculation_program_invalid`. One step was a single program over ten tables. The author moved between "read every table" and the other rules of a join, to the ceiling on calls |
| An answer its check does not pass is withheld, with every file made from it | A Word note was withheld on both attempts because its table rows were not each cited and the correction call failed |

## Root cause

The proposal's fifth principle is that selected-source coverage is "reported as an observation
before finishing, not as a plan rejection". Sources by name (0.261.500) built that for a plan.
A calculation program kept the older rule: a declared table the result does not read was a
refusal every time it was seen.

The answer check gives each requirement one of five statuses: satisfied, missing, unsupported,
conflicting, uncertain. The step failed on any status other than satisfied. Something left out
was treated the same as something wrong.

## Technical details

### An unread table

- The first time a program's result leaves a declared table unread, the author is given the
  finding, with the tables named (0.261.509). This is unchanged.
- A later program in the same step, or in the next attempt, that still leaves a table unread
  is accepted. The ledger records it as an observation (`unread_dataset_stands`), and one log
  record is written with the positions of the unread tables.
- The calculation's coverage states it: each source has `read_by_result`, and
  `sources_not_read` lists the tables the result did not derive from. The answer step reads
  that coverage.
- Still refused: a result that names no dataset or step, and a result that reads no table.
- A program the planner writes itself, outside the authoring loop, is checked as before.

### An unmet answer requirement

- After corrections, an answer is delivered when its format rules passed, the check assessed
  this exact answer, and every unmet requirement is `missing` or `uncertain`.
- The reply states what the check left unmet, after the answer, under "The check of this
  answer found these requested items not fully covered:". The result carries the limitation
  `answer_check_requirements_unmet`, and files that depend on the answer are made.
- Still withheld: an answer with an `unsupported` or `conflicting` requirement, an answer whose
  format rules failed, and an answer the check never assessed.

### Files modified

| File | Change |
| --- | --- |
| `functions_tabular_relational.py` | `allow_unread` on the program check and the calculation; `result_datasets`; `read_by_result` and `sources_not_read` in the coverage |
| `functions_orchestration_native_results.py` | `_unread_stands`; the authoring loop accepts a program with unread tables once its author has been told |
| `functions_task_completeness.py` | `answer_deliverable_with_gaps`, `unmet_requirements_note` |
| `functions_orchestration_composition.py` | The answer step continues when the answer is deliverable with its gaps |
| `functions_orchestration_execution.py` | The reply states the unmet requirements |

### Tests

`functional_tests/test_orchestration_reported_not_refused.py`, four tests.

## Validation

Covered by the tests above. Not run through the deployed application. The measure is the next
run of the same 40 cases: calculation steps that end on `relational_source_unused` (10 in the
third run) and turns that end `completeness_incomplete` or `completeness_unavailable` (4).

What to watch in that run: answers that say a table was not read when the question needed it.
The record `Calculation program accepted with datasets unread.` gives every case.
