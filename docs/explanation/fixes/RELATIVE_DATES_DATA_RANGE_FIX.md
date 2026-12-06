# Relative Dates Are Read Against the Data's Own Date Range

Version: 1.0.58
Fixed in: 1.0.58

Case FAA-02 of run 17 (build 1.0.51, 2026-12-06). The case asks, over a synthetic flight
operations CSV, "Show where yesterday's exercise flight delays were concentrated". The CSV
holds 300 records, and all of them are dated 2026-11-15. The same failure has appeared since
at least run 14.

## Issue

All three turns of the conversation read "yesterday" as the day before the real date. The
run was on 2026-12-06, so the planner took it to mean 2026-12-05:

- **Turn 1.** The plan's first assumption was "'Yesterday' means Saturday, 2026-12-05 in
  America/New_York". Its calculation step was a native `analysis` (a model reading the
  rows), asked for "flights whose local_date is 2026-12-05". That model reported in prose
  that every row is dated 2026-11-15. The step completed, and the answer was about a day
  that holds no data.
- **Turns 2 and 3.** Each plan had a native `query` step with
  `query_expression: "local_date == '2026-12-05'"`. Each kept 0 of 300 rows and completed
  with the summary "Native computation retained all 0 records". In turn 3 the CSV exports
  were written from that empty result.

The run's App Insights records for 20:32 to 20:42 UTC agree. Each turn ran one native export
job (`TABULAR_GENERATED_OUTPUT`). None of them ran the relational engine. None wrote the
1.0.46 record "A calculation filter kept none of the rows it was given".

## Root cause

### Where 2026-12-05 came from

The date first appears in the **planner's** output: in its assumptions, in the calculation
step's question, and in the query step's `query_expression`. The request the resolver
saved carries no date. It holds the message, the selection and `time_zone`
(`America/New_York`). No search filter was involved.

The planner was given two kinds of facts:

- `request_calendar` (from 1.0.6): today's date, weekday and the weeks around it. The prompt
  said to use it "when interpreting relative dates".
- `selected_sources[].inspection`: each selected table's columns and three sample rows.

Nothing the planner was given said which days the data holds. With today's calendar as its
only reference, the planner did what it was told and read "yesterday" from that calendar.
The samples do show 2026-11-15, but samples are marked `content_complete: false` and are
discovery only, so they are not a statement about the whole table.

### Why the 1.0.46 filter observation did not catch it

1.0.46 added a typed observation, `filter_outside_data_range`, carrying
`outside_data_range_count` and each compared column's range. It missed FAA-02 for two
reasons.

1. **It belongs to one engine.** The observation is computed inside the relational engine's
   `filter` step (`functions_tabular_relational._filter_observation`). In run 16, FAA-02's
   calculation went through that engine. In run 17 the planner chose other operations: a
   hierarchical `analysis` in turn 1 and a native `query` with a pandas row expression in
   turns 2 and 3. Neither path has a filter step, so neither was observed.
2. **Nobody had to answer it.** Even where it fired, the observation was attached to a step
   that **completed**. It went to the answer step's input and to the step record. A plan
   revision reads the step record, but a plan revision runs only after an attempt
   **fails**. A completed empty result therefore reached only the answer, which read it as
   "nothing matched". No code outside `functions_orchestration_native_results.py` read the
   code. This is why the single record in run 17 (at 20:07, another case) changed nothing.

## The fix

The fix has three parts. None of them uses a list of words such as "yesterday"; each is a
typed fact or a typed finding.

### 1. The planner is told which days the data holds

`preview_tabular_source` (`functions_tabular_merge.py`) already reads each selected table's
bytes (up to 8 MiB) for planning. It now also reads every row and adds
`date_columns` to each table: every column whose filled cells all read as dates, with its
`earliest_day`, `latest_day` and `cells_read`. "Read as dates" is the calculation's own reading
(`tabular_value_kind` and `tabular_column_reading`). A column is therefore listed exactly when
a calculation would read it as dates. When the planning context exceeds its size limit,
`date_columns` is kept with the table structure and the samples are dropped first.

The planner's contract now describes the fact next to `request_calendar`. When the day a
relative date names is outside every `date_columns` range of the tables the request reads,
the planner either asks the person which day they mean (clarification reason `user_intent`)
or reads the relative date from the latest day the data holds and states that reading in
its assumptions. It never plans a step that selects only days no selected table holds
without saying so.

### 2. A native row expression is observed like a calculation filter

`tabular_csv_query_conditions` (`functions_tabular_csv_query.py`) reads a native `query` or
`transform` step's `query_expression` into the condition tree the relational filter
observation reads. Each leaf is a column compared with a value the expression writes (`==`,
`!=`, `<`, `<=`, `>`, `>=`, or `in`), and `and`/`or` become `all`/`any`. pandas reads `&`
and `|` as `and` and `or`, so they bind more loosely than a comparison, and the reader does
the same. A negation, two columns compared with each other, arithmetic, a string method or a
name that is not a column becomes a leaf that no range answers.

The relational observation itself is now `filter_conditions_observation(condition, rows,
step_id)` in `functions_tabular_relational.py`. The relational filter and the native query
both call it, so a date written in a row expression is compared with its column in exactly
the same way as a date in a calculation filter.

A native query step whose records output holds no row reads its table once more, through the
calculation's own access boundary, and gets that observation. A query that keeps rows is not
read again. If the calculation reader cannot read a file the native query read (for example
an `.xls` workbook), the reason is logged as "A row expression that kept no row could not be
observed" and the result stays as it was.

### 3. A step that kept no row because of it fails, and the planner must answer

A step that kept no row because what it asks lies outside the data is no longer published as
an empty result. This applies to a relational calculation, a prepared calculation, a native
query and a native transform. Before anything is persisted, the step raises
`FilterOutsideDataRangeError` and fails with:

- failure code `filter_outside_data_range`, with the message "The step selected values
  outside the range its data holds, so no row was kept. No empty result was published.";
- `repeats_on_retry: true`, because the same plan selects the same values again; the server
  does not rerun the same plan by itself, but a person may still ask for it;
- the observation (`filter_outside_data_range`, each compared column, the values asked for
  and the column's `data_range`) on the step record.

The executor rebuilds a failed step's result from its public failure. It now keeps an
observation with a recorded code (`_recorded_observation_codes`) on that rebuilt result.
Through the step record, the observation reaches the plan revision's `failed_steps`. From
there the planner rewrites the plan with an in-range day stated in its assumptions, or
writes an answer that says the data holds no row for that day. A step that keeps no row while
what it asks lies inside the data ("no flight was delayed that long") is a real answer. It
still completes with its 1.0.46 observation.

The log and the ledger still carry codes and counts only: never a column name, a value or a
range.

## Files modified

| File | Change |
| --- | --- |
| `functions_tabular_merge.py` | `preview_tabular_source` measures each date column's extent over every row (`date_columns`). |
| `functions_orchestration_planner.py` | The planner prompt describes `date_columns` beside `request_calendar` and how a relative date outside them is answered. |
| `functions_tabular_csv_query.py` | `tabular_csv_query_conditions`; `_replace_backtick_column_references` can report the labels it replaced. |
| `functions_tabular_relational.py` | `filter_conditions_observation`, shared by the relational filter and the native query. |
| `functions_orchestration_native_results.py` | `FilterOutsideDataRangeError`, `_refuse_outside_data_range` before persisting (relational, prepared, query, transform), `_zero_rows_observer`, `_with_step_observation`, and the failure mapping. |
| `functions_orchestration_schema.py` | Failure code `filter_outside_data_range`. |
| `functions_orchestration_executor.py` | A failed step keeps an observation with a recorded code. |
| `config.py` | Version 1.0.58. |

## Testing

`functional_tests/test_orchestration_relative_dates_data_range.py` reproduces FAA-02's
shape: 300 flights, all on 2026-11-15, asked for 2026-12-05.

- `date_columns` is measured over every row (not the samples). A column with one non-date
  cell is not listed, and the extent survives when the samples are dropped for size.
- The planner prompt states the fact and the two answers beside `request_calendar`.
- Row expressions read as typed conditions, including backtick names, reversed operands,
  `in`, chained comparisons, the precedence of `|` and a `|` inside a string.
- The FAA-02 expression is `filter_outside_data_range` with a data range of 2026-11-15 to
  2026-11-15. A day the data holds, with a value no row has, is `filter_matched_no_rows`.
- The failure carries its observation to the step record and the plan revision. It logs no
  value.
- A relational calculation for 2026-12-05 fails before publishing, and the answer model is
  never called.
- End to end through the real native engine (headless harness), the turn 2 query fails with
  the observation. An in-range query that matches nothing completes with
  `filter_matched_no_rows`. A query that keeps rows is not read again.

`test_orchestration_calculation_filter_range_statements.py` (1.0.46): the end-to-end case
now uses a filter whose values lie inside the data, which still completes with its
observation. The outside-range case moved to the new test file, where it fails.

The five planner goldens (`test_orchestration_workflow_*_off_golden.py`) were recaptured
through pytest. The only difference is the new prompt paragraph.

## Limits

- A failed step with `repeats_on_retry` goes through the existing recovery choice. Where the
  attempt has other completed steps and the server can answer from them, it may write that
  answer instead of asking the planner for a revision. That answer states the failure's
  message. It is not silent, but it does not name the range.
- A plan revision cannot ask the person a question. The question, where the choice is
  real, belongs to the first plan, which now has the fact.
- A hierarchical `analysis` step has no row expression, so it is not observed. The first
  plan's `date_columns` fact is what covers it.
