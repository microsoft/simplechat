# A Refuted Rule Statement No Longer Stands When Made Again, and the Author Sees Text Values and Usable Prefixes

Version: 1.0.88
Fixed in: 1.0.88

Finding 6 of run 18. Three calculation attempts ended `calculation_rule_undefined`: TRIB-04
attempts 1 and 2, and TRE-14 attempt 1. Each recovered on a later attempt, but each cost an
attempt. `calculation_program_invalid`, which ended 16 attempts in run 17, did not occur in
run 18, and this fix keeps it that way.

The changes are in the preparation (`functions_tabular_merge.py`), the relational engine
(`functions_tabular_relational.py`) and the step that writes and runs calculation programs
(`functions_orchestration_native_results.py`).

## Issue 1: a refuted rule statement stood when it was made again (TRIB-04 attempt 1)

The author stated a rule no source defines, "invoice USD valuation basis". The server
answered that the rule was declarable: compute the rest, leave the fields that depend on the
rule without a value, and state the rule in `rules_not_defined`. The author's next program
did that, but its `rules_not_defined` named three fields the output did not write, so
`rule_fields` refused it. The author then stated the same rule again, and the step ended
`calculation_rule_undefined`.

### Root cause

`_judge_author_statement` refuted a rule statement only until the rule contract had been
given. After that, any rule statement stood, including the one the server had just refuted.
The refusal even said so: `statement_stands_when_made_again: true`. The author was never
shown what its own last program lacked to state the rule.

## Issue 2: a rule named as a prepared column stood, and the column's values were never shown (TRE-14 attempt 1)

The author stated the rule "source_rule". That is the name of a text column in the prepared
data. The preparation gave only profile counts for the column, never its values.

### Root cause

- A rule statement was checked only against whether the rule contract had been given, not
  against the prepared columns.
- `_column_values` listed distinct values only for columns that mix numbers and text. A
  column of text alone was profiled but not listed.

## Issue 3: column findings for step-id prefixes did not say which prefixes the input holds (TRIB-04 attempt 2)

The program read `sep_posted.program`, `in_scope_adjustments.adjustment_id` and eight more
such names. `sep_posted` and `in_scope_adjustments` were filter steps joined together. A
filter keeps its input's column names, so the joined columns were `ledger.*` and
`adjustments.*`. Each of the ten `column_missing` findings (`prefix_not_in_input`) listed the
input's columns, but nothing said why the step's own id was not a prefix there. After five
calls the author stated a rule, which stood.

### Root cause

The relational engine names columns `alias.header`. Filter, sort, top_n, distinct and join keep
their inputs' names, and a step id prefixes only the columns that step adds. The finding
gave the available columns but not:

- the prefixes the input holds;
- what the prefix the author used names (a dataset or a step, and which columns it names);
- the input's columns with the same header.

The `category` of a finding described only its first missing name.

## Issue 4: the failure texts named finance, and asked for a rule on attempts the server retried (run 18A)

Run 18A repeated run 18 on the same build (1.0.64), with gather-again on.

- `calculation_program_invalid` said "No financial result was published." FAA-04, the case
  where this happened, is a gate turnaround-time calculation.
- `calculation_rule_undefined` ended with "Say which rule to use and ask again." That text
  showed on attempts the server then retried by itself.

### Root cause

- The `calculation_program_invalid` text was written for the financial cases that first met it.
- Each failure has one message (`FAILURE_MESSAGES`). That message is the step's own summary,
  error and failure, which the step list shows as soon as the step fails. The server decides
  whether another attempt follows only after the attempt ends. A message that tells the
  person what to do is shown before it is known whether the person needs to do anything.

### FAA-04: why its programs were invalid on the first try (recorded, not changed)

FAA-04 failed `calculation_program_invalid` on four attempts in run 18A and on none in run 18.
The build and the case were the same, so this was a difference in the model's programs, not in
the code. The run's logs show:

- Turn 1, attempt 1. The first program had an invalid expression in a `project` step. The
  next four programs each failed the program's JSON schema (`relational_spec_invalid`, check
  `schema`). The second, third and fourth of those were the same finding again, so the repeat
  rule ended the attempt after 5 of its 24 calls.
- Turn 1, attempt 2. It was given the same schema finding, met it twice more, and ended on the
  repeat after 2 calls.
- Turn 2, attempt 1. The author stated that an operation does not exist. It was refuted with
  the operation contracts, then made the statement again, which stands. That ends the step
  `relational_not_expressible`, a `calculation_program_invalid` that is not retried as is.
  The next attempt completed.
- Turn 3, attempt 1. A schema finding, then `tabular_transformation_case_branch_is_invalid`
  in a `derive` step twice. It ended on the repeat after 3 calls. The next attempt completed.

The logs name the finding's category and check, but not which schema field the program
broke, so this record cannot say what the author kept getting wrong. Each of these attempts
ended on the existing repeat rule, well inside its call budget: the author was given the same
finding and returned the same fault.

## Technical details

### Files modified

- `application/single_app/functions_orchestration_native_results.py`
- `application/single_app/functions_tabular_relational.py`
- `application/single_app/functions_tabular_merge.py`
- `application/single_app/functions_orchestration_schema.py` (the two failure texts and
  `FAILURE_NEXT_STEPS`)
- `application/single_app/config.py` (version)
- `functional_tests/test_orchestration_run18_calculation_rules.py` (new)
- `functional_tests/test_orchestration_relational_results.py`
- `functional_tests/test_tabular_relational_operations.py`
- `functional_tests/test_tabular_formatted_numbers_and_column_profile.py`

### Refuted rule statements (`functions_orchestration_native_results.py`)

- `_rules_refuted_as_declarable(told)` returns the rules this step's author has been told
  were declarable.
- In `_judge_author_statement`, a rule statement is refuted (`statement_rule_declarable`)
  when any of these holds:
  - the rule contract has not been given yet (as before);
  - the same rule was refuted before (`statement_made_again: true`);
  - a prepared dataset holds a column of that name (`datasets_holding_a_column_of_this_name`).
- The refusal now says `statement_stands_when_made_again: false`. It carries `last_program`:
  what the author's last program states about rules, from the new
  `relational_rule_fields_gap(program)`.
- `calculation_rule_undefined` stays the outcome only for a statement the server cannot
  refute: a different rule, stated after the author was given the rule contract.
- The loop stays bounded. Each refusal costs a call. A finding identical to one already
  given ends the step, and the step's call budget caps the rest.
- The log line "Calculation author's statement was checked and returned." adds
  `statement_made_again`. The author's words are not logged.

### The rule gap of a program (`functions_tabular_relational.py`)

`relational_rule_fields_gap(program)` reads a program as written, without normalizing it,
so a program that fails another check still reports this. It returns:

- `written: false` when there is no program;
- otherwise `rules_not_defined`, `fields_the_output_writes` and `rule_fields_gap`, one entry
  per rule whose named fields the output does not write or declares never empty;
- when there is a gap, `expression_for_no_value` (`{"value": null}`) and `rule_broken`, said
  once rather than for each rule.

The `rule_fields` finding itself now also gives `fields_the_output_writes` and
`expression_for_no_value`.

### Usable prefixes, every missing name at once (`functions_tabular_relational.py`)

`_missing_columns_error` now describes every missing name, not only the first.

- `missing_column_categories` is added when the names fall into more than one category.
- `prefixes_in_input` is added when any name has an unknown prefix or a prefix not in the
  input.
- For each name whose prefix is the program's own but not in the input:
  - `prefixes_not_in_input` gives what that prefix names. A dataset is
    `{"is": "dataset"}`. A step gives its `op`, the prefixes its output columns carry
    (`its_output_columns_are_named`) and the columns it names itself. If the step's output
    is not known at that point of the program, it says `output_known: false`.
  - `same_name_in_input` lists the input's columns with the same header.
- The run checks the program the same way (`_Budget.steps`, `_Budget.tables`) as the
  preflight check `check_relational_columns`.
- The logged `detail` is unchanged: the first name's category and the count.

The relational schema text is unchanged, so the planner goldens did not move.

### Text column values (`functions_tabular_merge.py`, `functions_orchestration_native_results.py`)

- `_column_values` lists the distinct values of every column with text cells, with how often
  each occurs. The limits are unchanged: 50 values, 120 characters each, 24 KiB per table.
  The table's budget goes first to columns that mix numbers and text, then to columns of text
  alone, each in column order.
- A list that was cut says why, in `text_values_not_listed`:
  - `more_distinct_values_than_listed`: the column has more than 50 distinct values.
  - `table_limit`: the table's 24 KiB budget ran out.
  - `preparation_limit`: the preparation's size limit withdrew it.
  `text_longer_than_listed` counts values longer than 120 characters.
- `withdraw_text_column_listings` keeps a preparation within its 96 KiB limit
  (`TABULAR_CALCULATION_CONTEXT_MAX_BYTES`). It withdraws text-only lists from the last one
  first, and only while the preparation is over the limit. It runs both for each table's
  result and, in `_execute_preparation`, before `profile_sha256` is computed, so the digest
  covers what the author is shown.

### Failure texts (`functions_orchestration_schema.py`)

- `calculation_program_invalid` now reads: "The complete calculation could not be expressed by
  a valid deterministic program, so no calculated result was published."
- `calculation_rule_undefined` states only what happened: "The selected sources don't define
  a rule this calculation needs, such as how to value an item or which threshold applies, so
  no result was published."
- The new `FAILURE_NEXT_STEPS` holds what the person can do, by failure code. For
  `calculation_rule_undefined` that is "Say which rule to use and ask again."
  `failure_causes` adds it to the attempt's reply, and only there. When the server goes on
  to another attempt, the page holds that reply back (`turn_continues`, which was already in
  place). So the ask is no longer in the step list, the step's error or the step's failure,
  which are shown before the next attempt is decided.

## Testing

`functional_tests/test_orchestration_run18_calculation_rules.py` reproduces each case:

- **TRIB-04 attempt 1:** a rule refuted, a program that misses its fields, and the same rule
  again. It is refused again with the program's gap, the finding is new to the author, and
  the fixed program runs.
- **TRIB-04 attempt 2:** the shape of the program with two filter steps joined and read by
  the steps' ids. One pass reports every missing name with the input's prefixes, what each
  step prefix names and the same-named input columns. The run and the preflight check give
  the same finding.
- **TRE-14 attempt 1:** a rule named as a prepared column is refused. A column of text alone
  lists its values, and a filter on a listed value works.
- The cut reasons, the budget order, and withdrawal under the preparation's limit, including
  an end-to-end preparation.
- Only a statement that stands maps to `calculation_rule_undefined`.
- **Run 18A:** the `calculation_program_invalid` text names no domain. A step that ends
  `calculation_rule_undefined` has a summary, error and failure that state only what happened.
  Its reply adds "Say which rule to use and ask again.", and no other failure gains text.

`test_orchestration_relational_results.py` drives the whole step:

- `rule_stated_again`: the rule, a program that misses its field, the rule again, then a
  program that writes it. The step completes in four calls.
- `rule_stands`: a different rule after the contract stands and ends
  `calculation_rule_undefined`.
- `rule_repeated_unchanged`: the same statement on every call. The step ends after three
  calls on a repeated finding, as a revisable program fault, not as
  `calculation_rule_undefined`.

### Impact

- The author is no longer able to end a step by repeating a statement the server already
  refuted.
- A rule that names a prepared column is refused with the datasets that hold it.
- A column of text alone shows its values to the author.
- A degenerate author that repeats the same refuted statement with nothing new ends on the
  repeated finding as `calculation_program_invalid` (revisable), the same as any other
  repeated finding.

## Validation

Targeted test files, one pytest process each, all passing:

| Test file | Tests |
|---|---|
| `test_orchestration_run18_calculation_rules.py` | 13 |
| `test_orchestration_relational_results.py` | 56 |
| `test_orchestration_native_results.py` | 84 |
| `test_tabular_relational_operations.py` | 114 |
| `test_tabular_relational_calculations.py` | 130 |
| `test_tabular_formatted_numbers_and_column_profile.py` | 49 |
| `test_orchestration_calculation_filter_range_statements.py` | 15 |
| `test_orchestration_calculation_stack_dates_readings.py` | 17 |
| `test_orchestration_correction_rule.py` | 6 |
| `test_orchestration_run15_findings.py` | 7 |
| `test_orchestration_run8_findings.py` | 10 |
| `test_orchestration_run12_findings.py` | 17 |
| `test_orchestration_progress_ledger.py` | 10 |
| `test_orchestration_automatic_continuation.py` | 19 |
| `test_orchestration_plan_revision.py` | 11 |
| `test_orchestration_run13_findings.py` | 24 |
| `test_orchestration_run14_engine.py` | 6 |
| Planner `*_off_golden` tests | unchanged, passing |

### Before and after

| Case | Before | After |
|---|---|---|
| A rule refuted as declarable, stated again | Stands: `calculation_rule_undefined` | Refused again with `statement_made_again` and the last program's rule gap |
| A rule named as a prepared column | Stands | Refused with `datasets_holding_a_column_of_this_name` |
| A column of text alone | Profile counts only | Distinct values with counts, or a typed reason it is not listed |
| A step-id prefix not in the input | Available columns only, first name's category | Input prefixes, what each prefix names, same-named input columns, and each name's category |
| A different rule after the contract | Stands | Stands (unchanged) |
| `calculation_program_invalid` text | "No financial result was published." | "…so no calculated result was published." |
| "Say which rule to use and ask again." | In the step list, the step's error and the reply | In the attempt's reply only, which the page holds back when the server goes on |

Not verified: a run through the deployed application.
