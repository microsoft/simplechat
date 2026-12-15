# Multi-file tabular calculations

Version: **1.0.176**

Implemented in version: **0.261.437**

Source-aware planning and failure diagnostics updated in version: **0.261.439**.

Planner-visible grammar, column rules, column preflight and content-free failure
locations added in version: **0.261.443**.

Namespace-separated derived rejoins, complete-row purpose contracts and richer
safe diagnostics were added in version: **0.261.444**.

Complete evidence preparation, bounded prepared program lowering and checked
allocation/cumulative operations were added in version: **0.261.446**.

Date measures, date differences and shifts, comparison of a date and time, and a
correction loop that follows the author's progress were added in version:
**0.261.500**.

A closer look at a finding given before, rule statements judged by what the author holds,
and figures kept across turns were added in version: **1.0.161**.

Long text values listed in the preparation, and a revised plan that keeps the calculation,
were added in version: **1.0.176**.

Application version tracking remains in `application/single_app/config.py`.

## Purpose

Use Orchestrate to match records from separate CSV or Excel files, calculate
derived values, identify unmatched records, and summarize complete datasets.
For example, match orders to a price list and calculate line amounts without
asking the answering model to count sampled rows or perform the arithmetic.

This complements document accessibility/layout inspection; it does not replace
it. Native properties, comments, formatting and layout use compatible document
readers. A request involving both native inspection and numerical analysis
prepares those results separately.

## Dependencies and availability

The existing `tabular_analyze` capability must be available to the conversation,
with authorized replayable workspace CSV, XLSX, XLSM or XLS sources. There is no
new setting or external service. Each source passes the existing ownership,
workspace, content-screening and source-revision checks.

Legacy trusted explicit specifications execute without calling an AI provider.
New multi-source plans first retain complete native preparation, then the
native owner calls its already bound model once, or once more for one closed
correction, to author a deterministic program. The calculation itself remains
tool-free and deterministic. A separate Render step delivers a file from the
retained result.

## Reading the complete selected data

Each dataset has an alias and an exact `document_id`; labels and filenames are
not authorization. Its columns are addressed as `alias.column`. Different
schemas stay separate until the plan explicitly relates their columns.

CSV identifiers and source values remain text, including leading zeros.
An optional `datasets[].columns` array asserts the **complete ordered native
header**, including unused fields such as exercise labels and evidence rules.
It is not a projection or the list of fields needed for a calculation. Copy the
whole inspected header or omit that optional assertion when it is unknown;
select fields with a `project` step or `output` expressions.

When a matching header is available in the source's bounded planning inspection,
the planner rejects an incorrect assertion before execution and receives a
specific correction. A different worksheet/header row or named-table/range
selection is not assumed to have that inspected header. The native execution
check still runs against the actual source; a mismatch returns
`source_schema_mismatch`, not a claim that named results were lost.

For workbooks with
multiple visible worksheets, select the intended `sheet` explicitly.

XLSX/XLSM datasets can additionally select a saved named `table_id`, or an
explicit `cell_range` with the actual worksheet `header_row`. These selectors
are mutually exclusive. Named tables exclude their declared totals row. Lineage
keeps the original worksheet row numbers, not row positions in a preview.
Each file contributes one selected dataset in this contract.

Formula cells require saved results in the selected XLSX/XLSM region. Missing
caches are errors, never zeros or empty successful results. The application does
not execute formulas, macros or external refreshes. Legacy XLS uses its saved
cell values; named-table and range selection require XLSX/XLSM.

## Executable relationship contract

New multi-source plans use `native_operation=prepare` for complete context and
then `native_operation=relate` with `calculation_mode=prepared-v1` and exactly
one named preparation input. The preparation contract retains complete
requested rule cells, headers, row counts, distinct values/provenance and key
profiles before program authoring. A newly authored prepared calculation omits
`relational_spec`; the native owner produces the internal v1 or v2 program.

Trusted legacy direct-spec calculations may still use `tabular-relate-v1`.
That compatibility syntax is not the planner path for a new multi-source plan.
Other native `query`, `transform` and `analysis` operations retain their
existing single-source contracts. Merely adding more IDs to an old operation is
invalid.

The new specification declares:

| Field | Meaning |
|---|---|
| `datasets` | Ordered aliases and source IDs, matching `document_ids`; optional sheet/table/range/header/schema selectors |
| `steps` | Up to 32 ordered operations, referring only to datasets or earlier steps |
| `result` | The table whose complete records will be returned; every bound dataset must contribute |
| `output` | A deterministic `tabular-transform-v2` projection with explicit output names, types and optional nullability |

Supported operations are:

| Operation | Behavior |
|---|---|
| `join` | Explicit left, inner, anti or full join with named key pairs and declared one-to-one, many-to-one, one-to-many or many-to-many cardinality |
| `filter` | A typed Boolean predicate using the precise transformation grammar |
| `derive` | Additional fields computed with deterministic precise expressions |
| `project` | A new table containing only the explicitly projected fields, preserving source row lineage |
| `aggregate` | Grouped count, distinct count, exact decimal sum, minimum or maximum. A minimum or maximum measure with `value_type` `date` or `datetime` reads its column as dates |
| `allocate` | V2 checked signed allocation over exact event/detail identities, absolute weights, stable detail-ID order and a conserved cent residual |
| `cumulative_sum` | V2 signed cumulative sum by partition and date, with same-date peers receiving the full date total |

Keys match exactly by default. `normalization="trim_casefold"` is an explicit
alternative for text keys; it is not fuzzy entity matching. Empty keys never
match each other. `unmatched="error"` refuses missing required matches; otherwise
the chosen join kind determines whether unmatched rows are retained or excluded,
and coverage reports both sides' unmatched counts.

A join can declare an `effective` lookup with the left date field, right start
and end fields, and explicit `end_inclusive`. Dates must be ISO dates. An empty
right end is open-ended. A unique lookup rejects overlapping date intervals or
duplicate matches rather than selecting the first rate.

Use precise decimal expressions and explicit rounding for division or currency
rules. Aggregated sum/minimum/maximum values are decimal strings, so they do not
silently lose precision through binary floating-point conversion. Group counts
are integers. Source values are not rewritten.

**Dates.** A date is ISO 8601 text: `YYYY-MM-DD`, or a date and time. A date
without a time is read as its midnight.

- A `min` or `max` measure declares `value_type` `date` (calendar days) or
  `datetime` (the date and time) to read a date column, and returns the earliest
  or latest value as ISO 8601 text. A measure without `value_type` reads numbers.
  Any other operation that declares dates is refused.
- `date_diff` (`start`, `end`, `unit`) is the number `end` minus `start`. Unit
  `days` counts calendar days and leaves the time of day out. Unit `seconds`
  reads the date and time. For hours, divide the seconds inside `round`.
- `date_add` (`value`, `amount`, `unit`) moves a date by a whole number of days
  or seconds.
- A comparison with `value_type` `date` orders calendar days. With `datetime` it
  orders the date and time.
- Arithmetic does not read a date. A type is never inferred from a column's
  cells: a date column read as numbers, an empty cell and text that is not an
  ISO date are each returned to the program's author with the kind that was
  found. A date with a time zone offset and one without are not ordered or
  subtracted.
- A field of type `date` holds the calendar day only. A date and time is held in
  a field of type `string`.

**Correction.** A program its checks or its data refuse is returned to its
author with what was wrong. The author is asked again while that finding is one
it has not been given before, up to 24 calls within the turn's call budget. From
1.0.161 a finding given before goes back once more with a closer look at the place
it names (see "What the author is told and held to" below). A reply cut at its
output limit is asked for again with twice the limit, up to the model's own.

## Example: match orders to prices

This abbreviated step shows the complete argument shape; the planner declares
`records`, `lineage` and `coverage` as named outputs.

```json
{
  "question": "Calculate order line amounts from the selected orders and price list.",
  "native_operation": "relate",
  "document_ids": ["orders-id", "prices-id"],
  "relational_spec": {
    "version": "tabular-relate-v1",
    "datasets": [
      {"alias": "orders", "document_id": "orders-id"},
      {"alias": "prices", "document_id": "prices-id"}
    ],
    "steps": [
      {
        "id": "matched",
        "op": "join",
        "left": "orders",
        "right": "prices",
        "how": "left",
        "cardinality": "many_to_one",
        "unmatched": "error",
        "on": [{"left": "orders.code", "right": "prices.sku"}]
      },
      {
        "id": "calculated",
        "op": "derive",
        "input": "matched",
        "transform": {
          "version": "tabular-transform-v2",
          "fields": [{
            "name": "amount",
            "type": "string",
            "expression": {
              "op": "multiply",
              "left": {"source": "orders.quantity"},
              "right": {"source": "prices.unit_price"}
            }
          }]
        }
      }
    ],
    "result": "calculated",
    "output": {
      "version": "tabular-transform-v2",
      "fields": [
        {"name": "code", "type": "string", "expression": {"source": "orders.code"}},
        {"name": "amount", "type": "string", "expression": {"source": "calculated.amount"}}
      ]
    }
  }
}
```

Ask in ordinary language and select the intended files. For example:

> Match the selected order lines to the selected price list by product code.
> Preserve the original quantities and prices, calculate line amounts with
> two-decimal half-up rounding, and show missing or duplicate matches separately.

A genuinely ambiguous key, worksheet, date rule or match cardinality requires
clarification. The application does not supply business rules or expected totals
from an answer key.

## Planner-visible grammar, column rules and failure locations

Fixed/Implemented in version: **0.261.443**
(`application/single_app/config.py`).

The planner sees this contract as the `relational_spec` argument schema. Before
0.261.443 every expression and predicate was left open in that schema, so a
planner could not tell which expression shapes the calculation accepts or which
columns a step still has, and valid-looking plans were rejected or failed at
run time. The schema description now states both, and functional tests pin each
statement to the runtime.

**Columns by step.** Dataset columns are `alias.header`. A join outputs the left
columns followed by the right columns (`anti` outputs only the left) and its two
inputs must share no column name. `filter` keeps its input columns. `derive`
keeps them and adds `stepid.field`. `project` replaces every column with
`stepid.field`. `aggregate` outputs only `stepid.name`. A step can use only the
columns its input has, and `output` can use only the `result` step's columns, so
a column dropped by `project` or `aggregate` cannot be used later.

Two branches of one source can be rejoined only after `project` or `aggregate`
replaces their original columns with distinct `stepid` namespaces. The runtime
still rejects overlapping direct columns, duplicate keys, date ambiguity and
incompatible cardinality. The normalizer does not relax those checks; it now
recognizes the isolated shape the runtime can safely execute.

**Expressions.** A filter predicate, transform field or output field is a
literal, `{"source": "alias.header"}`, `{"field": "earlier_field"}`,
`{"value": literal}`, or an object with exactly the keys of one operation:
`copy`, `round` (`value`, `scale` 0-12, `mode` `half_up` or `half_even`), `case`
(`branches` of `when`/`then`, and `else`), `coalesce`, `all`, `any`, `not`,
`is_null`, `in`, the comparisons `eq`, `ne`, `lt`, `lte`, `gt` and `gte`, the
arithmetic operations `add`, `subtract`, `multiply` and `divide` (`values`, or
`left` and `right`), and the date operations `date_diff` (`start`, `end`, `unit`)
and `date_add` (`value`, `amount`, `unit`), whose unit is `days` or `seconds`.
Arithmetic on an empty or Boolean operand fails, so guard it
with `coalesce` or `case` and `is_null`. A division whose exact quotient does not
terminate must be the direct value of a `round` expression. A numeric output must
be exactly representable as a JSON number; otherwise round it or declare type
`string`.

**Correction before approval.** When the planner knows a source's complete
inspected header, it applies the same column rules before the plan is approved.
An unavailable join key, effective-date field, aggregate column, expression
reference or output reference is returned to the planner once, with the step, the
reference role and why the column is unavailable, instead of failing after
approval. A source whose header is not known exactly (a different worksheet or
header row, a named table or cell range, a limited inspection, or a header the
calculation reader spells differently from the planning preview, such as one with
repeated spaces) is never guessed. The run checks the same references against the
real table.

**Failure locations.** Planning rejections and run failures now identify which
check failed, the step operation and position, the reference role, and why a
column was unavailable (`unqualified_name`, `unknown_prefix`,
`name_not_in_prefix` or `prefix_not_in_input`). A transformation failure carries a
stable code such as `numeric_value_is_empty_or_boolean` or
`division_by_zero_is_not_allowed`. Schema rejections name the innermost failed
keyword and the schema-defined property path, which previously appeared only as
`oneof`. When a step names its operation, the failure is located in that
operation's own schema even if the step has several faults, so the correction
never offers another operation's fields. No column name, source value or
model-supplied text is recorded; see the
[logging reference](../../reference/logging-tags.md). These additions do not
change what a valid plan can calculate, and no limit is raised.

## What the author is told and held to

Fixed/Implemented in version: **1.0.161**. See
[RUN21_CALCULATION_CLOSER_LOOK_RULES_AND_FIGURES_FIX.md](../fixes/RUN21_CALCULATION_CLOSER_LOOK_RULES_AND_FIGURES_FIX.md).

**A field with no value.** Every field of a program is computed by its expression. A field
written with a null expression, like one written `{"value": null}`, holds no value.

**A closer look.** A finding the author has been given before, or one that holds nothing to
act on, goes back with `feedback.closer_look`. It includes:

- the part of the program the finding names, as written;
- what the schema allows there;
- for a row the data refused, how each column the field reads is read;
- for a finding given before, whether that part changed since.

The same closer look coming back ends the step. Only which part was shown is kept with the
step.

**A rule the sources do not define** is stated in the program's `rules_not_defined`, and
everything else is calculated. Whether a statement that no program can be written stands
depends on what the author holds:

| The author holds | A rule statement |
| --- | --- |
| A program that ran, which states the rule | Keeps that result |
| A program that ran, which does not state the rule | Is refused with how to keep the result or state the rule with it |
| A program returned for a finding | Is refused with that finding and what the program lacks to state the rule |
| No program, after being told what a program can do | Stands: `calculation_rule_undefined` |

A statement that stands, of any kind, is the step's observation (from 1.0.222): the kind,
the name the server checked, what its check established, and the reason marked as the
author's own words. The planner's revision reads it there.

**Columns no record holds a value in.** From **1.0.229** (see
[RUN24_EMPTY_RESULT_COLUMNS_FIX.md](../fixes/RUN24_EMPTY_RESULT_COLUMNS_FIX.md)), a result with
records and one or more output columns that hold no value in any record (null or empty text)
says so wherever it is read:

| Reader | What it is given |
| --- | --- |
| The author, reviewing its result | `output_fields_without_a_value_in_any_record` |
| The answer | `columns_without_a_value` in the calculation's coverage |
| The step record | `columns_without_a_value` in its observation, or the observation `calculation_columns_without_a_value` when it has no other. Where the author kept the result by stating its rule, `statement_at_review`, with the author's reason marked as its own words |
| The step summary | "4 of 9 columns hold no value in any record." |
| A later turn's planner | `rows_with_a_value` for each column of the retained records |

The step still completes: a column can rightly hold nothing, for example the fields of a rule
the sources do not define.

**Figures kept across turns.** A figure is a number field that holds one value in every
record of a result. When an earlier question of the conversation was calculated over these
sources, the author is given that program with the figures it publishes on today's data.
A result that writes one of those field names with another value is returned as
`relational_established_figure_changed`. The finding gives both values and each step that
both programs define differently. A different figure takes another field name.

## Long text values and a retry that keeps the calculation

Fixed/Implemented in version: **1.0.176**. See
[RUN22_RETRY_KEEPS_CALCULATION_FIX.md](../fixes/RUN22_RETRY_KEEPS_CALCULATION_FIX.md).

**Long text values are listed.** The preparation lists each column's distinct text values
(`column_values[].text_values`) when they are at most 120 characters. A longer value is now
listed too, apart, under `long_text_values`, with how often it occurs:

- within the same count (50 distinct values) and the table's 24 KB budget, after every list of
  shorter values, a column whole or not at all;
- a column whose long values are not listed keeps the count (`text_longer_than_listed`) and
  says why in `long_text_values_not_listed`, with the same closed reasons as `text_values`;
- a context column lists none: its cells are given whole in `context_columns`;
- the preparation's 96 KB limit withdraws long lists first, so a preparation that fit before
  keeps everything it had.

In run 22 (TRE-10) a rule written in one 535 to 814 character cell of each of nine files
reached the calculation's author only as "1 value too long to list".

**A revised plan keeps the calculation.** When an attempt fails, the plan that follows it
must still require a calculation (`calculation` or `calculation_answer`) for every document
the approved plan did. A plan that answers from the prepared rows instead is refused
`calculation_requirement_dropped`, and the planner is told the documents
(`plan_revision.calculation_required_for`). A calculation that keeps failing ends the turn
failed at the round limit.

## Resource bounds (from 1.0.208)

A calculation is bounded by what it uses, not by how many tables it reads:

| Bound | Limit | Reported as |
|---|---|---|
| One table's retained context values | 96 KB | `table_context_values_bytes` |
| One prepared table | 96 KB | `table_preparation_bytes` |
| The whole preparation, after value lists give way | 96 KB | `preparation_bytes` |
| Rows read across all tables | the administrator's chat Merge row limit | a finding for the program's author |
| Memory, work and program time | 100 MB, rows x 64 x 3, 180 s | a finding for the program's author |
| Program datasets | 100 (program schema) | a schema finding |

A preparation over its bound fails with `calculation_bound_passed`, and the step's
record keeps a typed observation the planner's revision is given: the bound, its
limit, the measure, the table count, and for up to 20 of the largest tables their
bytes, rows and parts (context column bytes, column value bytes, key profile bytes).
With it the planner can ask for fewer context columns, or give the tables to more
than one calculation in the same plan: `tabular_analyze` has no per-plan step limit
from 1.0.208 (one calculation is two steps, so the earlier limit of two allowed one
calculation per plan), and is bounded by the plan's step budget and run time. A
calculation still reads original tables only; a calculation that reads another
calculation's kept records is a later change.

The Merge document action, `tabular_merge` and `tabular_inspect` keep the
administrator's chat Merge document limit.

### Measurements (run 23 data)

Real tables read through the document download route and run through the
preparation and engine locally (TRIB-10's 17 tables are 52 KB and 169 rows):

| Tables | Before 1.0.208 | Preparation, keys only | Preparation, every column as context | Engine |
|---|---|---|---|---|
| 10 | ran | 48% of 96 KB | 93% | 0.02 s |
| 15 | refused (count) | 53% | 99.9% | 0.02 s |
| 17 | refused (count) | 59% | 112%, fits at 99% after 70 value lists give way | 0.02 s |
| 20 | refused (count) | 73% | over the bound | 0.02 s |
| 27 | refused (count) | fits after 12 lists give way | over the bound | 0.03 s |
| 41 | refused (count) | fits after 163 lists give way | over the bound | 0.04 s |

With every row of the 17 tables repeated, the engine took 0.14 s at 1,690 rows,
1.3 s at 16,900 and 6.6 s at 84,500; at 253,500 rows (76 MB) it stopped on its
memory bound. Table count costs the engine nothing; the first real bound is the
preparation's size, which depends on what the plan asks to see of each table.

## Retention, exports and limits

The Reason step retains three outputs atomically:

- `records`: the complete computed table, with its exact output schema.
- `lineage`: each output record's contributing dataset/document, sheet and original
  row ranges, including all contributors to an aggregate.
- `coverage`: per-source counts and schema hashes, operation counts, matching
  diagnostics, total input/output counts and the operation contract.

Source access and revisions are checked before reading and again before
retention; producer/attempt ownership fences the final commit. Existing retained
result access, citation authority and recovery contracts remain in effect.

Compose explains the computed records rather than manufacturing them. Bind
`records` directly to an exact-tabular CSV/XLSX renderer for a download. Append
or union requests still use `tabular_merge`; a union is not a keyed calculation.

Compose declares `tabular_requirement` with `overview`, `complete_records`, or
`calculation` and the relevant selected document IDs. Complete-row work cannot
use Search previews or `tabular_inspect` schema evidence. A calculation requires
the one native `relate` producer's records, lineage and coverage. At runtime the
retained evidence is rechecked before composition; old saved plans without this
optional argument keep their existing contract.

From 1.0.177 the plan rules read the requirement's sources the way the run time
does. A result an earlier turn kept counts as a source: an earlier calculation's
records, lineage and coverage, an earlier preparation and earlier complete
records satisfy the requirement, so a follow-up can export what was already
calculated without calculating it again. A composed earlier answer is still its
text, not the tables behind it. A refusal lists the earlier results that hold
each named document (`earlier_results_holding_named_documents`). See
`docs/explanation/fixes/EARLIER_RESULTS_AS_SOURCES_FIX.md`.

From 1.0.239 the run time follows what each input was made from, as the plan rules do. A
table read by a step that feeds an agent or action step reaches the answer that reads the
agent's or action's result. Before, the plan had to declare that table and the run refused
the answer step. The modes that need complete records or a calculation still read direct
inputs only. See `docs/explanation/fixes/RUN25_TABLE_REACH_FIX.md`.

The requirement is admitted from the server-resolved source kind, not only from
the producer capability ID. A `document_search` step that reads selected CSV or
Excel sources must therefore declare the purpose too. `overview` can prepare
narrative content from bounded excerpts, but it cannot emit records or structured
datasets, and it cannot stand in for an explicitly selected complete native
tabular operation.

The operation uses the administrator's chat Merge **row** limit. Until
**1.0.208** it also reused the chat Merge **document** limit (10 by default) as a
count of the tables one calculation may read; that count protected nothing and is
gone (see [Resource bounds](#resource-bounds-from-1-0-192)). The contract's own
structural bound is 100 distinct source bindings. The reader also enforces
source, workbook, column and cell limits. Graph work and cumulative
materialized values are bounded. Oversized work fails explicitly; it is not
silently shortened or automatically queued/replayed. This is a synchronous,
bounded extension, not unrestricted code execution or an unlimited database
engine. It does not admit narrative files or multiple dataset aliases for the
same document.

## Testing and validation

`functional_tests/test_tabular_relational_calculations.py` covers differing
schemas, one through ten sources, exact arithmetic, joins/unmatched records,
date-effective rates, duplicate/overlap refusal, grouped lineage, named
tables/ranges, missing formula caches and limits.

`functional_tests/test_orchestration_relational_results.py` exercises real
authorization, retained outputs, source changes/revocation, attempt fencing,
cancellation, storage failures, the compiler/executor and exact CSV rendering.

`functional_tests/test_orchestration_run21_calculations.py` replays the saved programs and
findings of two run 21 cases (TRE-14 and TRE-09) for the closer look, rule statements and
figures kept across turns.
`functional_tests/test_orchestration_run22_retry_keeps_calculation.py` runs TRE-10's saved
plans and its ten source files for long text values and a revised plan that keeps the
calculation.
Existing merge and precise-transformation suites remain compatibility controls.
These are offline regressions, not evidence of deployment or live acceptance.
