# A Filter That Keeps No Rows Says What the Data Holds, and an Operation Statement Gets the Contracts Once

Version: 1.0.46
Fixed in: 1.0.46

Two findings of run 16, a 184-turn test of build 1.0.28 on 2026-12-06. Both are in the
calculation path: the relational engine (`functions_tabular_relational.py`) and the step that
writes and runs its programs (`functions_orchestration_native_results.py`).

## Issue 1: a filter that matched no rows said nothing about the data (case FAA-02)

The dataset's data dictionary says the data is one frozen day, 2026-11-15. The person asked
about "yesterday", which the plan resolved to 2026-12-05. The calculation's date filter kept
0 of its 300 rows, and the answer was told nothing about which dates the data holds. In
turn 3 the exports then failed. The calculation author said no program could compute the
step, and two `completeness_unavailable` results followed.

### Root cause

Since 0.261.546, a filter that kept none of its rows wrote `kept_no_rows` into its own entry
of the calculation's coverage. That note fell short in four ways:

- It had no code, so nothing could tell a filter on a day past the data from any other
  filter that matched nothing.
- It listed only typed comparisons (`value_type` date, datetime, number or integer). An
  untyped comparison, such as text equality on a date column, listed nothing.
- It gave the range of each compared column, but not the values the filter asked for.
- Only the author's own result review read it. The step record never carried it, and a plan
  revision lists a completed step's output names and kinds only.

## Issue 2: a statement that an operation does not exist stood unless it named one exactly

When a calculation's author returns `{"cannot_be_written": {"missing", "name", "reason"}}`,
`_judge_author_statement` checks the name. For `missing: "operation"`, the statement was
refuted only when the name exactly matched `relational_operation_names()`. Any other words
stood, and the run ended with `calculation_program_invalid` (`relational_not_expressible`).
In run 16, 18 of the 20 `calculation_program_invalid` runs ended on such a statement, among
them "no union or row stacking" and "no full outer join". Both exist: `stack` and `join` with
`how: "full"`.

## What changed

### A typed observation for a filter that keeps no rows

When a filter step is given rows and keeps none, the engine writes an `observation` into
that step's entry of `coverage.steps`. It replaces `kept_no_rows`.

| Field | What it holds |
| --- | --- |
| `code` | `filter_outside_data_range` or `filter_matched_no_rows` (`FILTER_OBSERVATION_CODES`) |
| `step`, `rows_given`, `rows_kept` | The filter step's id, the rows it was given, and 0 |
| `columns_compared` | One entry for each column the filter compares with values the program writes |

Each `columns_compared` entry holds:

- `column`: the compared column.
- `read_as`: how the column was read.
- `filter_asks`: each comparison, with its `operation`, its `value` (or `values` for `in`) and
  its `value_type` when declared. The operation is written as if the column were on the left.
- `outside_data_range`: on a comparison where it is known.
- `data_range`, `cells_read`, `empty_cells` and `cells_not_read`: for a column read as a date,
  a date and time, or a number. `data_range` holds `earliest` and `latest` for dates and
  times, and `lowest` and `highest` for numbers.

Which comparisons are described:

- `eq`, `ne`, `lt`, `lte`, `gt` and `gte` with a column on one side and a written value on the
  other, and `in` with a column and written values.
- Only those reached through `all` and `any`, which is what a kept row must meet. A
  comparison inside `not` or `case`, of two columns, or of a computed value is not described.

How a column is read:

- With an ordered `value_type`, the comparison's own reading is used: `date` orders calendar
  days, `datetime` orders instants, and `number` and `integer` order exact decimals. This is
  the reading the evaluator applied.
- Without one, the column's own reading (`tabular_column_reading`) is used: a column of
  numbers as numbers, and a column of dates as instants, so times are kept. A column of text,
  booleans or mixed cells is listed with its reading and no range.

When `outside_data_range` is known:

- For a typed comparison: `eq` is outside when its value is below `lowest` or above
  `highest`, `lt` when `lowest` is at or above the value, `lte` when `lowest` is above it, `gt`
  when `highest` is at or below it, and `gte` when `highest` is below it.
- For untyped `eq` and `in`: when every value reads in the column's reading and lies past the
  range. A cell equal to a written value reads as the same date or number, so a value past
  the range is in no row.
- An untyped ordering comparison and `ne` get no flag.

The code is `filter_outside_data_range` when what the filter asks cannot be met by the ranges
alone: under `all`, any part that cannot be met; under `any`, every part. Otherwise it is
`filter_matched_no_rows`. Either way the ranges and the values asked for are stated.

The range takes one pass over the filter's input rows, and only for a filter that kept none.
The table's row limit bounds it. It does not check the evaluation's time budget, so a range
never fails a calculation that would otherwise have completed.

The FAA-02 filter now gives:

```json
{
  "code": "filter_outside_data_range", "step": "yesterday", "rows_given": 300, "rows_kept": 0,
  "columns_compared": [{
    "column": "flights.flight_date", "read_as": "date",
    "filter_asks": [{"operation": "eq", "value": "2026-12-05", "value_type": "date", "outside_data_range": true}],
    "data_range": {"earliest": "2026-11-15", "latest": "2026-11-15"},
    "cells_read": 300, "empty_cells": 0, "cells_not_read": 0
  }]
}
```

### Where the observation goes

- **The answer step**: in `coverage.steps`. A calculation answer reads the calculation's
  records, lineage and coverage whole, so it can say which dates the data holds instead of
  building empty exports. No prompt wording changed.
- **The author's result review**: `_result_profile` lists `rows_after_each_step` from the same
  coverage, so the author reads it too.
- **The step result and its record**: the calculation step's result carries one `observation`:
  `{code, records_returned, filters}`.
  - `code` is `filter_outside_data_range` when any filter has that code.
  - `filters` lists each filter's observation from the coverage.
  - The record holds at most 6,000 characters (`CALCULATION_OBSERVATION_MAX_CHARS`). Past
    that, the record keeps each column's range and drops the values asked for
    (`values_asked_not_kept`). Past that again, it keeps codes and counts (`detail_not_kept`).
  - `_step_record` keeps an observation whose code is a calculation filter code, as it has
    kept a research step's failed searches since 1.0.19. `public_step_record` lists allowed
    fields, so the observation stays server-only.
- **A plan revision**: `PlanRevision.context()` shows the saved observation of each step in
  `completed_steps`, `failed_steps` or `steps_not_run`. It is limited like a failed step's
  finding (`FINDING_DETAIL_MAX_CHARS`). The planner sees "this calculation's filter asked for
  2026-12-05; the data holds 2026-11-15" without reading the coverage. A research step's
  saved observation is shown there as well.
- **Log and turn ledger**: one record, "A calculation filter kept none of the rows it was
  given.", with `observation_code`, `filter_count`, `record_count` and `observation_complete`.
  One ledger entry: `step` / `server` / `observation` with the code and the filter count.
  Neither holds a column name, a value or a range.

### An operation statement is answered with the grammar's contracts, once

`relational_operation_contracts()` reads every step operation from `relational_spec_schema()`.
For each operation it gives:

- its parameters, with their type, `enum`, `const`, item and size bounds, and description
  (text patterns and lengths are left out);
- which parameters are required.

So `join` lists `how: left | inner | anti | full`, and `stack` lists `inputs` (2 to 100 names)
and `name`. All nine contracts are about 4.8 KB.

`_judge_author_statement` for `missing: "operation"` now works this way:

| The statement names | Before | Now |
| --- | --- | --- |
| An operation of the schema, exactly | Refuted with the operation names (`statement_operation_exists`) | Refuted with the operation names and that operation's `contract` |
| Anything else, the first time | Stood | Refuted (`statement_operation_unknown`) with `operation_contracts`, every operation's contract, and `statement_stands_when_made_again: true` |
| Anything else, after that finding | Stood | Stands, as before |

Notes on the new behavior:

- Whether the author was given the contracts is read from the findings this step's author
  has been told (`told`, kept in the step's checkpoint and carried into a next attempt). So
  the catalog is given once per step, whatever words the next statement uses.
- No list maps words to operations. Every operation is returned, so the ones the author could
  mean are among them.
- The column, dataset and limit statements are unchanged.
- The statement log gains `after_operation_contracts`. The author's words and the contracts
  are not logged.

The statement is already structured: it names one kind (`missing`) and one `name`. An exact
operation name gets that operation's contract. A second, closed form that names an
operation from the schema's list was considered and not added: it would be a second statement
form beside the first, it needs the author's instructions to change, and the words outside
the list are exactly the case that needs the catalog.

## Files modified

- `application/single_app/functions_tabular_relational.py`:
  - `FILTER_OUTSIDE_DATA_RANGE`, `FILTER_MATCHED_NO_ROWS` and `FILTER_OBSERVATION_CODES`.
  - `_filter_observation`, with `_filter_conditions`, `_excluded` and `_outside_range`. These
    replace `_kept_no_rows`.
  - `relational_operation_contracts()`.
- `application/single_app/functions_tabular_transformations.py`:
  `read_tabular_comparison_value()` and `tabular_comparison_value_text()`. The range is read by
  the comparison's own reader, so a range and a comparison order values alike.
- `application/single_app/functions_orchestration_native_results.py`:
  - `_calculation_observation`, `_with_calculation_observation` and
    `CALCULATION_OBSERVATION_MAX_CHARS`. Both calculation paths, prepared and legacy `relate`,
    return the observation.
  - `_operation_contracts_were_given`.
  - The new statement checks in `_judge_author_statement`.
  - The statement log flag.
- `application/single_app/functions_orchestration_executor.py`: `_step_record` keeps the
  calculation observation codes (`_recorded_observation_codes`).
- `application/single_app/functions_orchestration_plan_successor.py`:
  `PlanRevision.context()` shows a step's saved observation.
- `application/single_app/config.py`: version 1.0.46.

No prompt text, plan schema or relational grammar text changed.

## Testing

- New `functional_tests/test_orchestration_calculation_filter_range_statements.py` (15 tests):
  - A day past the data gives `filter_outside_data_range` with earliest and latest 2026-11-15.
  - A `datetime` range keeps times (00:05 to 23:55), and each of its bounds is listed.
  - An untyped comparison is ranged in its column's reading, including a number column on
    the right.
  - The code follows `all`, `any`, `in` and `not`.
  - Text is listed without a range, and a filter that keeps a row says nothing.
  - End to end through the executor: the answer step's input holds the observation in its
    coverage, the step record carries it, and `PlanRevision.context()` shows it for a kept
    step and for one that runs again. It is not in `public_step_record`, and the log and
    ledger hold codes and counts only.
  - The step record's two reduced forms, and the executor keeping no other code.
  - The contracts match the schema.
  - "union / row stacking" and "full outer join" get every contract once, and a repeat
    stands, also in other words.
  - An exact operation name is refuted with its contract, and the other statement kinds are
    unchanged.
- `functional_tests/test_orchestration_relational_results.py`:
  - `statement_stands` now takes two calls: the contracts, then the statement stands.
  - New `statement_paraphrased`: "union (row stacking)" gets the contracts, then "full outer
    join" stands, and neither phrase is logged.
  - `statement_refuted` checks the `join` contract.
- `functional_tests/test_orchestration_run11_findings.py`: the 0.261.546 test now reads
  `observation`.
- `functional_tests/test_orchestration_run15_findings.py`: a "pivot" statement first gets
  every operation's contract, and stands once they were given.

## Validation

| | Before | After |
| --- | --- | --- |
| Date filter on a day the data does not hold | `kept_no_rows` in the filter's coverage entry, no code, read by the author's review only | `filter_outside_data_range` with the day asked for and the days held, in the coverage the answer reads, the step record and the plan revision |
| Untyped comparison on a date column | Nothing listed | Ranged in the column's reading (instants) |
| "No union / no full outer join" statement | Stood; the run ended `calculation_program_invalid` | Refuted once with every operation's contract; the next statement stands |
| `"name": "join"` statement | Refuted with the operation names | Refuted with the names and the `join` contract |

### Limits

- A comparison of a computed value is not ranged, such as `date_add` on a column, or
  `date_diff`.
- A text column is listed without a range.
- Not yet measured by a test run in the deployed app.
