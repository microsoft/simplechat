# The Calculation Engine Ranks, Follows Supersession Chains, Allocates in Order and States a Missing Rule

Version: 1.0.55
Fixed in: 1.0.55

Run 17 tested build 1.0.51 on 80 cases. `calculation_program_invalid` was its main failure:
16 of the 23 failed runs. Six of the regression cases failed for one of two reasons. Either the
calculation grammar could not express what the question asked, or an output rule gave the
program's author nothing it could correct. This change adds the operations those cases need,
plus the ones a program author would reach for next. It also replaces three dead ends with
typed findings.

The changes are in the relational engine (`functions_tabular_relational.py`) and the
expression grammar (`functions_tabular_transformations.py`). The author and failure handling
are in `functions_orchestration_native_results.py`, `functions_orchestration_schema.py` and
`functions_orchestration_executor.py`. The result store's column limit is in
`functions_orchestration_result_contracts.py`, and the bound on names a schema finding lists
is in `functions_schema_diagnostics.py`.

## Issues

| Run 17 case | What failed | Root cause |
| --- | --- | --- |
| TRIB-04 (five steps), TRE-14 t5 | A document that supersedes another, which supersedes another, had to be resolved to the latest approved, in-scope and effective one | The grammar could not follow a chain of unknown depth: self-joins reach only as deep as the program writes them. |
| TRE-14 t1 | "The largest exceptions" per group | No sort, rank or top-N operation. |
| FEMA-05 t2 | An accepted quantity had to be given to repeated invoice lines in line order, each taking at most what it billed, with the rest carried forward | `allocate` splits an amount by weight. Nothing allocates in sequence up to a cap. |
| TRE-05 t4 | The case evidence needed more than 50 output fields | `output.fields` allowed at most 50 written fields. A wider output departed from the schema, and the finding named the limit but not what it protects. |
| TRE-10 t1 | An evidence row with no allocation had no value for `allocation_id`, which the program declared `nullable: false` | The first record without a value stopped evaluation with `non_nullable_deterministic_field_evaluated_to_null`, which named one field. It did not say the declaration was the program's own to change, which other fields broke it, or how to correct it. The step ended `calculation_program_invalid`. |
| TRIB-04, TRE-14 | The author said the sources did not define a rule the question needed (a valuation basis, a threshold) | No statement kind named a missing rule. The statement was refuted as a limit or as naming nothing, and the step ran out of calls as `calculation_program_invalid`. |

## What changed

### Nine new step operations

Every operation is in the schema the author reads, with a `description` and its parameters.
`relational_operation_contracts()` reads them from the schema, so a statement that an
operation is missing is answered with its contract. Each one:

- checks its columns and order values and returns a typed finding;
- evaluates deterministically, keeping exact decimals and lineage;
- calls the budget's `check()` for each row it reads, so the work limit, the 180-second time
  limit and a stop request all apply;
- adds its counts to the step's coverage.

| Operation | What it computes | Columns it adds | Findings |
| --- | --- | --- | --- |
| `sort` | Rows in `order_by` order. Keys are read as `number`, `date`, `datetime` or `text`; empty cells come last; ties keep input order | None | `relational_order_unreadable` (check `order_value`), counted by the kinds of cells not read; mixed time zone offsets |
| `rank` | `row_number`, `rank`, `dense_rank` or `ntile` (`buckets`) within `partition_by` | `stepid.name` | `rank_buckets` |
| `top_n` | The first `n` rows of each partition in order | None | As `sort` |
| `distinct` | One row for each combination of `columns`: the first or last, in `order_by` order or input order | None | As `sort` |
| `window` | `lag`, `lead` (`offset`), `sum`, `average` (`scale`), `min`, `max`, `count`, `first_value`, `last_value` over a frame: `preceding` and `following` rows, or `whole_partition` | `stepid.<name>` for each function | `window_function`, which lists each problem, such as "lag and lead take an offset, not a frame" |
| `unpivot` | One row for each listed column | `stepid.name_column`, `stepid.value_column` | `duplicate_output_name` |
| `pivot` | One row per `by` group and one column per declared value, holding `count`, `sum`, `min` or `max`. Number values match the number a cell writes | Only `stepid.<by and values names>` | `relational_pivot_value_undeclared` (or `undeclared_values: leave_out`, counted), `duplicate_output_name`, `measure_column_required` |
| `allocate_sequential` | Each left row's `amount` is given to its right rows in `detail_order`; each takes up to `capacity` and the rest carries on | `allocated_amount`, `remaining_after`, `event_remainder`, `allocation_status` (`complete`, `unknown_no_detail`, `unknown_missing_amount`, `unknown_capacity`) | `relational_identity_ambiguous` (check `allocate_sequential_event`) when a left key repeats |
| `resolve_chain` | Follows `supersedes` to any depth. The latest member is the deepest one for which `eligible` is true, so a draft or a member not yet effective does not replace the one before it | `chain_root`, `chain_depth`, `chain_path` (keys joined by ` > `), `chain_latest`, `is_latest`, `chain_status` (`complete`, `no_eligible_member`, `branched`, `cycle`) | `relational_identity_ambiguous` (check `chain_key`); `eligible` checked as an expression |

`resolve_chain` keeps every row. Its coverage counts the chains, the longest depth, branched
chains, chains with no eligible member, members in cycles, and members naming a predecessor
that is absent. A cycle or a branch never picks a latest member by guessing.

`allocate_sequential` follows FEMA-05's rule:

- Lines are taken in numeric order (2, 4, 10, not 10, 2, 4).
- Each line takes `min(capacity, what remains)`.
- A line with an empty or negative capacity makes it, and every later line of the event,
  `unknown_capacity`, because what reaches those lines depends on it.
- Amounts are exact decimals throughout.

### Joins and aggregate measures

- `join` adds `how: "semi"`: each left row with a match, once, with the left columns only.
  An anti or semi join may read a branch of its own left input ("the rows of A whose key a
  filtered A holds"). A semi join that matches nothing at all is reported, as an inner
  join's is.
- `join` and `resolve_chain` add `normalization: "alphanumeric_casefold"`, which compares a
  key's letters and digits only, ignoring case. `INV-001` and `inv 001` match. It is a stated
  normalization the program chooses, not a fuzzy match.
- `aggregate` adds these measures:
  - `average` and `stddev` (sample), each with `scale`;
  - `median`;
  - `percentile` (nearest-rank, a value the column holds);
  - `list` (the group's different values in first-seen order, with `separator`).

  Any measure may take a `where` condition, so "the count of approved items" and "the total of
  late lines" are one aggregate. A list longer than a cell may hold (32,767 characters) is
  `relational_list_too_long`, never a shortened list.

### Expression functions and date units

These are added to the tabular-transform-v2 grammar. They apply to filters, derive and project
steps, outputs, measure conditions and `eligible`:

- `date_trunc` (day, week from Monday, month, quarter, year) gives the period's first day.
- `date_part` (year, quarter, month, day, iso_week, weekday) gives a number.
- `date_add` and `date_diff` take `months` and `weekdays`:
  - A month on from the 31st is the month's last day.
  - A month in `date_diff` is complete when the end's day reaches the start's.
  - `weekdays` counts Monday to Friday. A weekend start counts from the Friday before.
- Text functions: `lower`, `upper`, `trim`, `length`, `concat`, and `substring` (from 1).
- Text tests: `contains`, `starts_with` and `ends_with`, each with `case_sensitive`.
- Number functions: `abs`, `least` and `greatest`.

Any operand with no value gives no value, as arithmetic does. A text test with no value is
false, as a typed comparison is. The grammar text the planner reads states each function, and
the existing tests that pin that text to the runtime cover it.

### Output: carried columns, one field limit and an empty value counted (TRE-05, TRE-10)

- **`output.carry`** names dataset aliases or step ids. The output carries those inputs'
  columns in the result table whole, as text, named by their whole column names. A carried
  column costs the author no reply text, and it is counted in the record's columns.
- **The field limit.** Written fields are at most 200, the expression grammar's own bound.
  Written fields and carried columns together are at most 500
  (`RELATIONAL_OUTPUT_FIELDS_MAX`). Past 500, `relational_output_too_wide` states the count
  written, the count carried for each input, the limit and the constraint (see the analysis
  below).
- **Carry findings.**
  - A carried name the result does not hold is `relational_column_missing` (check
    `output_carry`).
  - A written field named like a carried column is `duplicate_output_name`.
  - Both are found from the headers before any file is read.
- **The result store.** A records result held at most 256 columns (`MAX_COLUMNS` in
  `functions_orchestration_result_contracts.py`). An output of 257 to 500 fields would have
  been computed and then refused when it was kept, with nothing its author could act on. It
  now holds 500. The name and type of every field are saved in the descriptor of the step's
  result, and again in the descriptor of every step that reads it. Each descriptor is at most
  128 KB, so before any file is read:
  - A field list longer than 48 KB is `relational_output_too_wide` (check
    `output_field_list`). It states the list's bytes, the limit, the counts written and
    carried, the five longest names and the constraint. 500 fields fit when their names
    average up to about 46 characters.
  - A field name longer than 256 bytes of UTF-8, a result column's own limit, is
    `relational_spec_invalid` (check `output_field_name`). This can happen when a long
    non-Latin header is carried with its dataset's name before it.
- **Wider tables.** One table may now hold 500 columns. A join of several evidence files
  could pass the merge default of 256.
- **Every operation in a schema finding.** A schema finding listed at most 12 allowed names
  (`MAX_REPORTED_NAMES` in `functions_schema_diagnostics.py`). With 18 operations, an author
  who misnamed one was never shown `distinct`, `window`, `unpivot`, `pivot`,
  `allocate_sequential` or `resolve_chain`. `schema_error_location` now takes a caller's
  bound. The calculation program passes 32 (`RELATIONAL_SCHEMA_REPORTED_NAMES`), and so does
  the planner's check of a step's arguments (`PLAN_ARGUMENT_REPORTED_NAMES` in
  `functions_orchestration_schema.py`), which validates the same program inside a
  `tabular_analyze` step. Other callers keep 12.
- **Wide inputs to expressions.** An expression over a table of more than 200 columns was
  refused before it was read ("source field list is too large"). The grammar bounded the
  columns a transform may read with the bound on the fields it writes. The bound on columns
  read is now a worksheet's width (`TABULAR_TRANSFORMATION_MAX_SOURCE_FIELDS`). The tests
  found this when a 500-column output was evaluated.
- **A field declared never empty (TRE-10).** Nullability comes from the program's own
  `output.fields[].nullable`; the planner does not set it. A field declared `false` is now
  evaluated as one that may be empty, and every record without a value is counted. The
  finding is `relational_output_null` (check `output_nullable`). It lists each field, its
  records without a value, the records in all, and the columns the field reads. It says the
  declaration is the program's own, and gives the three corrections: declare it nullable,
  give it a value with `coalesce`, or leave those rows out first. It goes back to the author
  as a correction, so the step does not end on the first row.

### A business rule the sources do not define

There are two ways to state a missing rule. Both are typed and neither is a failed program:

1. **Stated as a gap.** A program may hold `rules_not_defined`: up to 16 items, each
   `{name, reason, fields}`. The program computes everything else. Each listed field must be
   one the output writes and may leave empty (check `rule_fields`). The rules reach:
   - the result (`rules_not_defined`) and its coverage, which the answer reads, so the answer
     states the gap;
   - the author's result review (`_result_profile`);
   - the step's observation, code `calculation_rules_not_defined`. The step record keeps it
     (`CALCULATION_OBSERVATION_CODES`), so a plan revision sees it.
2. **Stated by the author.** `cannot_be_written.missing` accepts `rule`.
   - The first such statement is answered with the `rules_not_defined` contract (check
     `statement_rule_declarable`). Most of the question can usually still be computed.
   - Made again, the statement stands. The step ends with `calculation_rule_undefined`, whose
     message asks the person which rule to use.
   - The finding is not returned to the author as a correction, so it is not
     `calculation_revisable`. `failure_repeats_on_retry` is then true, and no automatic
     attempt repeats it. The next attempt is a plan revision, which sees the cause.

`CALCULATION_CAUSES` in `functions_orchestration_schema.py` now holds the four calculation
causes, which `build_failure`, `safe_failure` and `failure_repeats_on_retry` used to list
separately.

### The format version follows the program

Every part added here (the nine operations, `semi`, `alphanumeric_casefold` on a join, the
five measures, `where`, `carry` and `rules_not_defined`) makes a program `tabular-relate-v2`.
`with_operation_version` derives the version, as it did for the earlier v2 operations.

## The output field limit: analysis

The request was 500 fields. This is what an output field costs, by where it goes:

| Constraint | Cost of one field | At 500 written fields |
| --- | --- | --- |
| The program the author writes, checked at 64 KB | About 100 to 110 bytes per written field | About 50 to 55 KB for the output alone, before any step |
| The author's reply | About 30 to 35 tokens per written field | About 15,000 to 17,500 tokens, about twice the 8,192-token reply floor for reasoning models (`REASONING_COMPLETION_BUDGET`) |
| The expression grammar | `TABULAR_TRANSFORMATION_MAX_FIELDS` is 200 | Not writable |
| One record in the result store | A record is one JSON object in a 128 KB page, or up to 8 MB alone | 500 short values are about 25 KB. Cosmos DB's 2 MB item limit does not apply: records are paged into the result store, not the step record |
| The result's descriptor | About 52 bytes plus the name, per field, in the step's descriptor and in each reader's (128 KB each) | 500 fields with 30-character names take about 40 KB. One output's list may take 48 KB, so a step that reads two outputs this wide still holds its own. The planner is shown 40 columns of an earlier result and a count of the rest, so its prompt does not grow |
| The steps that read the result | Each reads rows × fields | The real cost. A 500-field record is read whole by every later step, beside the question and the other results |

So 500 written fields is not safe: the reply and the program size bind first. 500 fields in
a record is safe when most of them are carried. Hence the design:

- at most 200 written fields;
- carried columns cost no reply text;
- 500 in all, which the result store now holds;
- a field list of at most 48 KB in the result's descriptor;
- a typed finding that names the real constraint.

Nothing is shortened or spilled silently.

**An admin setting** (50 to 5,000) is not added:

- **Above 500**, the limits are the reply budget, the program size and what the later steps
  can read. None of them is the admin's to raise, and a larger setting would turn a clear
  finding into a cut-off reply.
- **Below 500**, nothing is protected.

A bounded setting (50 to 500) could be added later if a deployment needs a lower ceiling. It
would be one value read in `_output_shape_error`.

## How many operations: about 20, not 50

The engine now has 18 step operations. With the measures and expression functions, it covers
these families:

- ordering and ranking;
- windows and running values;
- reshaping (pivot, unpivot, split, stack);
- matching (joins of five kinds, effective-dated joins, normalized keys);
- grouping with conditional measures and order statistics;
- proportional and sequential allocation;
- supersession chains;
- date periods and working days;
- text keys.

The evidence for stopping near 20:

- **The schema is read on every authoring call, and it grows by operation.** At 9
  operations it was 16,973 characters. At 18 it is 34,217, about 8,500 tokens. Fifty
  operations would be about 95,000 characters, about 24,000 tokens, read on each of up to
  several calls per step.
- **The failures were missing shapes, not missing names.** In run 16, 18 of the 20
  `calculation_program_invalid` runs ended on an author's statement that an operation did not
  exist. The two named in that fix, row stacking and a full outer join, both existed (`stack`,
  `join` with `how: "full"`). The larger the contract, the more of it an author must find. Run 17's
  failures each needed one specific shape (a chain, a rank, a sequential cap), now added.
- **Operations compose.**
  - An as-of join is `window` `lead` (the next effective date) followed by an effective-dated
    join.
  - A holiday-aware deadline is a join to a holiday table plus `weekdays`.
  - A share of a total is `window` `sum` with `whole_partition`.

  Each operation added must do something composition cannot.

Each new operation should come with:

- a contract;
- typed findings;
- deterministic evaluation;
- budget and stop checks;
- tests, from a failure that composition cannot express.

## Left out, and why

| Not added | Why |
| --- | --- |
| A calendar or date spine (rows for days with no data) | Its rows have no source lineage, and every record now carries lineage. That needs a contract change, not an operation. |
| Fuzzy matching | It is a heuristic. `alphanumeric_casefold` is the stated normalization that covers keys written two ways. |
| Regular expressions | Untrusted patterns can run for a very long time (ReDoS), and their errors give the author little to act on. `substring`, `contains`, `starts_with` and `ends_with` cover the cases seen. |
| An as-of join without an end column | It composes from `window` `lead` and the effective-dated join. |
| Holiday-aware working days | It composes from a holiday table and `weekdays`. |
| An admin setting for the field limit | See the analysis above. |
| Returning `relational_column_limit` to the author | It is a `_limit` code, which only `PROGRAM_SIZE_LIMIT_CODES` with feedback returns. At 500 columns a table is a plan problem first. Left as a follow-up. |
| Population standard deviation | `stddev` is the sample one, which is the usual analysis default. A `population` flag can be added on request. |
| A step that reads three or more of the widest outputs | Each output's field list is bounded at 48 KB, so a reader holds two of them beside its own outputs. A third could pass the reader's 128 KB descriptor, which refuses it as before (`result_descriptor_too_large`). That needs three outputs of about 500 fields with long names in one step. |
| A higher limit on a compose step's own records | A compose step that writes records declares at most 256 columns in the plan (`functions_orchestration_schema.py`). It is a separate contract, and this change leaves it as it is. |

## Files changed

| File | Change |
| --- | --- |
| `application/single_app/functions_tabular_relational.py` | Nine operations, semi join, key normalization, measures, `carry`, the output limits, `relational_output_null`, `rules_not_defined`, the derived version, 500-column tables |
| `application/single_app/functions_tabular_transformations.py` | Date period functions, `months` and `weekdays`, text and number functions, the bound on columns a transform reads |
| `application/single_app/functions_orchestration_native_results.py` | The `rule` statement, `calculation_rule_undefined`, the rules observation, `rules_not_defined` in the result review |
| `application/single_app/functions_orchestration_schema.py` | The `calculation_rule_undefined` message and `CALCULATION_CAUSES`; a step's argument problems list up to 32 names |
| `application/single_app/functions_orchestration_executor.py` | The step record keeps the rules observation |
| `application/single_app/functions_orchestration_result_contracts.py` | `MAX_COLUMNS` 256 to 500 |
| `application/single_app/functions_schema_diagnostics.py` | `schema_error_location` takes the caller's bound on listed names |
| `functional_tests/test_tabular_relational_operations.py` | New: 114 cases |
| `functional_tests/test_tabular_relational_calculations.py`, `functional_tests/test_orchestration_calculation_filter_range_statements.py`, `functional_tests/test_orchestration_relational_results.py`, `functional_tests/test_orchestration_run9_findings.py`, `functional_tests/test_orchestration_run12_findings.py`, `functional_tests/test_orchestration_run14_engine.py`, `functional_tests/test_orchestration_run15_findings.py` | The output null finding; the grammar examples, contract enums, operation list and statement wording. A statement test names `fuzzy match` where it named `pivot`, which now exists. The status values of the two new operations are checked from evaluated rows rather than source lines |
| `functional_tests/test_support/orchestration_workflow_*_off_golden.json` and their five tests | Recaptured: the calculation program in the capability contracts |

## Validation

- `functional_tests/test_tabular_relational_operations.py` covers:
  - each operation's results, with hand-computed expectations;
  - each operation's findings;
  - each operation's determinism, stop check and work limit;
  - the expression functions, including a day-by-day comparison of `weekdays`;
  - carry, the 500-field limit (a 500-field record runs; a 501-field record is a finding
    before any file is read), the output null finding, and both missing-rule paths;
  - that the result store keeps a 500-field output, and the field list and field name
    findings;
  - that a misnamed operation is told all 18;
  - that each new finding goes back to the author as a correction.
- 56 existing test files, each in its own process, covered the calculation, transformation,
  native results, result store, plan revision and golden tests. They found three faults in
  this change before it was committed, all fixed:
  - A date operation caught every `ValueError` as a date out of range. The operand finding
    is one, so a non-date operand lost its code and where it was read.
  - A field declared `nullable: false` that failed for another reason was reported as
    declared nullable, because the output is evaluated as one that may be empty.
  - Schema findings listed 12 of the 18 operations (see above).
- CI after the PR was opened found the same cut in the planner's correction of a
  `tabular_analyze` step's arguments (`test_orchestration_planner_contract_recovery.py`). That
  path now lists all 18 too.

Before, on the run 17 shapes:

- a chain, a rank, a capped sequential allocation and a 51st field could not be written;
- a field declared non-null ended the step on its first empty row;
- a missing rule was refuted until the step's calls ran out.

After:

- each is one operation or one output property;
- the null field is a counted correction;
- a missing rule is a stated gap or its own outcome, not repeated automatically.
