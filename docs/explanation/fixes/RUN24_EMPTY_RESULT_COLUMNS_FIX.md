# Empty Result Columns Are Stated Fix

## Header

- **Title:** A completed result that holds nothing in a column says so
- **Version:** 1.0.229
- **Issue:** A calculation could complete with every requested column empty in every record,
  and every reader after it saw a full result. In run 24 (build 1.0.217), TRE-14 turn 1's
  calculation step reported "Calculated and retained 152 prepared records". All 152 records
  held no value in four of their nine columns (`exception_category`,
  `monetary_magnitude_usd`, `priority`, `disposition`). The answer could only say that no
  ranked list could be produced. Turn 2's planner was offered "records, 152 items, 9 columns"
  and asked the person to name the items.
- **Root cause:** The four columns were declared empty, not missed.
  1. The calculation's author stated that a rule the sources do not define (a materiality and
     priority-ranking rule) blocked the calculation.
  2. The server answered, as designed since 1.0.55, that a program can compute what does not
     depend on the rule, leave the rule's fields without a value, and state the rule in
     `rules_not_defined`.
  3. The author wrote that program: the ten tables' 152 rows stacked, with the four fields
     set to the literal null.
  4. It ran. Its author was shown the result review: 152 of 152 records without a value in
     each of the four fields.
  5. The author answered the review by stating the same rule again. Since 1.0.161 such a reply
     keeps the result, because the program already states the rule.

  So what was missing was not a check; it was the fact. A result's descriptor held its columns
  and an item count, nothing per column. The step's observation named the rule but not that
  its fields hold nothing. The summary counted the records. The author's statement at review
  was logged as an outcome and dropped.

## Technical details

### One fact: per-column value counts on every retained table

- `persist_task_result` is the one place every retained collection is written, record by
  record. While it writes a `records-v1` output it now counts, per declared column, the
  records that hold a value. The manifest keeps the counts as `column_value_counts` on the
  output.
- `ResultRef` has an optional member, `column_value_counts`: one integer per column, in column
  order, each at most `item_count`. `column_values()` returns them by column name.
- "Holds a value" is one rule, `holds_value` in `functions_orchestration_result_contracts.py`:
  anything but null and the empty string. Zero and false are values. The calculation's result
  review uses the same rule.
- **Results written before 1.0.229 are unchanged.** Their stored manifests have no such member
  and are read as before. Their reference has `column_value_counts` None, and `to_dict()`
  leaves the member out, so the descriptor, and its canonical digest, is byte for byte what it
  was. Aliases, lineage, receipts and the shown-answer link all key on that digest.
- Every producer gets the counts with no change of its own: calculations, table reads,
  document findings, merges and the answer step's records.

### Used by the calculation

| Reader | What it is given |
|---|---|
| The author, reading its result | The review gains `output_fields_without_a_value_in_any_record` beside the per-field profile it already had. No new call and no new instruction. |
| The answer | The calculation's coverage gains `columns_without_a_value: {columns, records}`, beside `rules_not_defined`, which is where it already reads the rule. |
| The step record and the next attempt's planner | The observation it already has (a filter's, or `calculation_rules_not_defined`) gains the same member. A step with neither gets its own observation, `calculation_columns_without_a_value`. Where the author kept the result with a statement at review, the observation carries `statement_at_review`: the kind, the name the server checked, `server_check: rule_already_stated_by_the_kept_program`, and the author's reason marked as the author's own words. This uses the same keys as the standing statement of 1.0.222. |
| The step's summary | "Calculated and retained 152 prepared records. 4 of 9 columns hold no value in any record." |
| A later turn's planner | Each column of an earlier result in `retained_result_details` gains `rows_with_a_value`. The planner contract's sentence about those results says what it means. |

- Both calculation paths state it: the prepared calculation (`relate`, `prepared-v1`) and the
  direct one.
- The statement made at review is kept in the step's lowering checkpoint
  (`statement_at_review`: kind, name, reason, each bounded), so a resumed step still has it.
  The checkpoint validator admits the key with those bounds. A later reply that returns a
  different program removes it.
- The observation keeps its 6,000-character bound. Past it, the author's reason is dropped
  first, then the column list becomes a count.
- Log and ledger record codes and counts only (`columns_without_a_value_count`,
  `statement_at_review`), never a column name, a value or the reason.

### Not changed

- Whether the step completes. A result with empty columns stays a completed result; a column
  can rightly hold nothing. The planner of a later attempt, the answer and the next turn now
  read it as a fact. Making a statement at review end the attempt, so the planner revises (run
  23's path for this request), would reverse part of 1.0.161. That is a separate decision.
- The planner's revision and successor rules.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_result_contracts.py` | `holds_value`; `ResultRef.column_value_counts`, its checks, `column_values()`, the descriptor without it for an older result |
| `functions_orchestration_results.py` | Counting while records are written; the stored output's optional member |
| `functions_orchestration_native_results.py` | Review member; coverage member; observation member or code; `statement_at_review`; summary; both calculation paths |
| `functions_orchestration_checkpoints.py` | Lowering state admits `statement_at_review` |
| `functions_tabular_relational.py` | `COLUMNS_WITHOUT_A_VALUE_OBSERVATION` in `CALCULATION_OBSERVATION_CODES`, which the executor keeps on the step record |
| `functions_orchestration_services.py` | `rows_with_a_value` on each column of an earlier result |
| `functions_orchestration_planner.py` | One sentence on `rows_with_a_value` in the retained results contract |
| `config.py` | 1.0.229 |

## Testing

- `test_orchestration_run24_column_value_counts.py`: the rule for a cell that holds a value.
  Counts through the real store for each kind of cell, empty results and other kinds. The
  round trip and a restart. A descriptor and a manifest saved before keep their shape and
  digest. Counts that cannot be true are refused.
- `test_orchestration_run24_empty_columns_observation.py`: the review, the coverage, the
  observation (as a member and as its own code), the statement at review, the bound, the
  summary, the retained counts, the earlier-result fact for a result with and without counts,
  and the checkpoint key. It also holds the TRE-14 replay below.
- `test_orchestration_relational_results.py`: the existing case in which an author keeps its
  result by restating the rule (`rule_restated_at_review`) now also checks the saved
  checkpoint's statement, the observation and the summary. It runs through the real authoring
  loop.
- Planner contract goldens recaptured through pytest; the Cosmos boundary digests refreshed.

## Validation: proof on saved data

- **Read:** TRE-14 turn 1's saved program, from the run's turn ledger, read-only. Fixture
  `functional_tests/fixtures/orchestration_run24_tre14_t1_saved_program.json`: document ids,
  the author's literal text values and its reason are replaced; nothing else changed.
- **Replayed:** that program through the real engine (`calculate_relational_sources`) over
  synthetic tables with the columns it reads, 152 rows in all. The saved result's rows are
  not readable by any route, so the tables are synthetic; the program decides the empty
  columns, because each of its ten `project` steps writes the four fields as the literal null.

| | 1.0.217 (saved) | 1.0.229 (replay) |
|---|---|---|
| Records | 152 | 152 |
| Summary | "Calculated and retained 152 prepared records." | "... 4 of 9 columns hold no value in any record." |
| Observation | `calculation_rules_not_defined`, the rule and its four fields | The same, plus `columns_without_a_value` (four columns, 152 records) and the statement at review |
| Retained records | columns, item count 152 | plus `exception_category 0, monetary_magnitude_usd 0, program 61, source_record_id 152, calculation_basis 152, source_rule_context 152, priority 0, disposition 0, population_origin 152` (`program` is read from 4 of the 10 tables) |
| Turn 2's planner | records, 152 items, 9 columns | each column with `rows_with_a_value`; four are 0 |

- **What this does not prove:** that the answer or turn 2's planner acts differently once
  told. Turn 1's answer already stated the gap. The next run measures it: whether TRE-14
  turn 2 asks the person to name items when the earlier result's columns say they hold
  nothing to name.
