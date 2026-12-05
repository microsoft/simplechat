# Calculations: Stacking Tables, Declared Date Formats and a Column's Reading

Version: 1.0.11
Implemented in: 1.0.11

## Overview

Three pieces of the calculation engine that the orchestration loop design deferred
([ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md), section 7.7
and items 5 and 66 of section 5.1):

1. **Stacking same-shaped tables.** A `stack` step appends tables that hold the same columns
   into one dataset and keeps which input each row came from. Tables whose columns differ are
   a finding returned to the program's author, naming the tables and the columns each one
   lacks or reads differently.
2. **Declared date formats.** Only ISO 8601 dates were read. A program may now declare the
   format of a column that writes dates another way, built from a closed set of format
   elements. The engine reads that column under its format everywhere a date is read. The
   preparation reports which formats read every cell of a column, as it reports the decimal
   mark. The program declares the format; nothing guesses.
3. **A column's reading enforced.** The preparation establishes how a column is read (its kind
   and its decimal mark) and shows it to the author. A reading the program declares that
   contradicts it is now a finding with the column, the established reading and the declared
   one. A column that reads correctly either way stays the program's to declare.

Every new fault is a typed finding with a closed code, returned once to the model that wrote
the program, for a bounded correction. None of the three adds a setting, a prompt word list or
a fallback path.

Dependencies: multi-file tabular calculations
([MULTI_FILE_TABULAR_CALCULATIONS.md](MULTI_FILE_TABULAR_CALCULATIONS.md)) and the calculation
correction loop (`functions_orchestration_native_results.py`).

## Technical specifications

### Stacking same-shaped tables

The step:

```json
{"id": "quarters", "op": "stack", "inputs": ["q1", "q2"], "name": "quarter"}
```

- `inputs` are 2 to 100 dataset aliases or earlier step ids, each once.
- Each input's columns are matched by their name after the first dot, so `q1.amount` and
  `q2.amount` are one column whatever each dataset was called.
- The output columns are `quarters.<name>` for each column, in the first input's order, then
  `quarters.quarter`, which holds the input (`q1` or `q2`) each row came from: the program's
  own name for it, never a document's. Rows are appended in input order, and each keeps its
  lineage to its source row.
- The step's result profile reports `rows_from_each_input`.
- A program that uses `stack` is a `tabular-relate-v2` program, as `allocate`,
  `cumulative_sum` and `split` are.

The inputs must hold the same names, each once, none named like the step's source column, and
no two inputs may read one column as different ones of number, date and boolean. A text,
empty or mixed column stacks with any reading: a code written with digits in one table and
with letters in another is one column. Names are checked before anything runs; readings are
checked when the rows are known.

### Declared date formats

A dataset declares the format of each column that writes dates other than as ISO 8601:

```json
{"alias": "orders", "document_id": "...", "date_formats": [
    {"column": "ordered", "format": "MM/DD/YYYY"},
    {"column": "updated", "format": "D MMM YYYY h:mm A"}
]}
```

A format is built from these elements and nothing else:

| Element | Writes |
| --- | --- |
| `YYYY` | The year, four digits |
| `MM`, `M` | The month number: two digits, or one or two |
| `MMM`, `MMMM` | The English month name: its three-letter abbreviation, or its full name (any case) |
| `DD`, `D` | The day: two digits, or one or two |
| `HH`, `H` | The hour of a 24-hour clock: two digits, or one or two |
| `hh`, `h` | The hour of a 12-hour clock, written with `A`: two digits, or one or two |
| `mm` | Minutes, two digits |
| `ss` | Seconds, two digits |
| `A` | AM or PM (any case) |

with `-` `/` `.` `,` `:` space or `T` between them. A format is 1 to 64 characters, writes a
year, a month and a day, writes each part once, writes a time as hours then minutes then
(optionally) seconds, writes `A` exactly when the hour is `hh` or `h`, and writes two elements
with nothing between them only when both have a fixed width. Two-digit years, fractions of a
second and time zones are not elements: ISO 8601 text, which needs no format, writes the last
two.

When the table is loaded, every filled cell of a declared column is read under its format and
held as ISO 8601 text (`YYYY-MM-DD`, or `YYYY-MM-DDTHH:MM:SS` when the format writes a time).
So every place a program reads a date reads that column the same way: effective-date joins,
comparisons, `date_diff`, `date_add`, minimum and maximum measures, and cumulative ordering.
A result shows the column's dates in ISO 8601.

**What the preparation reports.** For each column that does not already read as ISO dates,
`column_values[].date_formats` lists the formats of a closed list that read every filled cell.
The list holds numeric dates in year-month-day, month-day-year and day-month-year order with
`-`, `/` or `.`, the eight-digit forms `YYYYMMDD`, `MMDDYYYY` and `DDMMYYYY`, and dates with a
month name, each with no time or with `H:mm`, `H:mm:ss`, `h:mm A` or `h:mm:ss A`. Each format
is reported in its narrowest form (`MM` where every month has two digits, `MMM` where every
month name is an abbreviation), at most 8 per column. When two formats both read every cell
(`01/02/2026`), both are reported and the program declares which one the table uses.

### A column's reading enforced

These are the readings a program declares:

- `comma_decimal_columns`: the column is read with a decimal comma;
- a measure's `value_type` for `sum`, `min` and `max`, or its default, `number`;
- a comparison's `value_type` (`number`, `integer`, `date` or `datetime`) on a column read as
  it is (`{"source": ...}` or a `copy`), in a filter, a derive or project field, the output
  transform, or a cumulative step's `include_when`.

A declaration contradicts a column when the column reads as number, date, boolean or text
(`column_values[].reads_as`), the declaration is of another kind (number and integer are one
kind, date and datetime another), and the declared reading does not read every filled cell.
A column that reads correctly either way is the program's to declare: `20260315` read as a
`date` is not a contradiction. A mixed or empty column is not compared; the findings that
already exist for a cell that does not read still apply. Arithmetic and date operations
(`date_diff`, `date_add`) imply a reading rather than declare one, and are not compared.

### The findings

| Code | Check | Role | Category | Raised |
| --- | --- | --- | --- | --- |
| `relational_columns_differ` | `stack_columns` | `stack_input` | `lacks_columns`, `names_repeat`, `source_name_taken` or `reads_differently` | Column check (names) or evaluation (readings) |
| `relational_spec_invalid` | `date_format`, `date_format_column_repeated` or `date_format_comma_decimal` | | the format's broken rule | Program check |
| `relational_column_missing` | | `date_format_column` | | Table load |
| `relational_date_format_unread` | `date_format` | `date_format_column` | `declared_date_format` | Table load |
| `relational_reading_contradicted` | `declared_reading` | `comma_decimal_column`, `aggregate_measure`, `filter_predicate`, `derive_expression`, `project_expression`, `output_expression` or `cumulative_include` | the established reading | Table load or evaluation |

What each returns to the author, beside the rule it broke:

- `relational_columns_differ`: the step, each input that differs with the columns it lacks,
  holds twice, or reads differently (with its reading), the inputs that do not differ, and the
  columns every input has.
- `relational_spec_invalid` for a format: the dataset, the column, the format, the broken
  rule, and the grammar (`a_date_format_is`, the elements and the separators).
- `relational_date_format_unread`: the dataset and, for each column, its format, the number of
  rows, filled cells, cells not read and empty cells, the kinds of the cells not read, how the
  column reads, and the formats that do read every cell. Counts only: no cell value.
- `relational_reading_contradicted`: for each declaration, the column, the declared reading
  and where it is declared, the established reading with its cells counted by kind, the filled
  cells and the cells the declared reading reads; for a date declared over text, the formats
  that read every cell and where to declare one.

The detail carries closed tokens and counts (`missing_count`, `value_count`,
`unreadable_value_count`, `value_index`, `measure_index`, `field_index`, `expected_type`).

### Logging

No log field is new. Each finding is logged by its code, as the existing ones are: the program
correction (`correction_category`, `correction_check`), the failure (`execution_code`,
`native_relational_invalid`, cause `calculation_program_invalid`) and the detail as `native_*`
values. Each is returned with feedback, so the turn ledger counts it as a finding with detail
(`finding_has_detail`). Nothing logged holds a cell value, a column name or a format the author
wrote.

### Decisions taken

- **The format is read once, at load.** Rewriting a declared column's cells as ISO 8601 makes
  every date reader read it without a second path.
- **A declared format is a finding, never a fallback.** A cell the format does not read stops
  the calculation with counts and the formats that do read every cell.
- **Only definite readings stop a stack.** Number, date and boolean conflict with one another;
  text, empty and mixed columns stack with any.
- **Only a stated reading is a declaration.** A measure's value type (or its default), a
  comparison's value type on a column read as it is, and a decimal comma. What an operation
  implies is left to the findings that already exist for it.

### Configuration

No setting. Each piece is either a new operation a program chooses to use, a declaration a
program chooses to make, or a fault that was already wrong and is now named.

### Files

| File | Change |
| --- | --- |
| `functions_tabular_date_formats.py` | New: the format grammar, the reader, and the preparation's candidate formats |
| `functions_tabular_relational.py` | The `stack` step, `date_formats` on a dataset, the reading check, the findings, the schema and the contract text |
| `functions_tabular_merge.py` | The preparation reports `date_formats` for a column |
| `functions_tabular_transformations.py` | `tabular_value_reads_as`, whether one cell reads under a value type |

## Usage

Stack two quarters of one export and total each quarter:

```json
{"steps": [
    {"id": "all", "op": "stack", "inputs": ["q1", "q2"], "name": "quarter"},
    {"id": "totals", "op": "aggregate", "input": "all",
     "by": [{"name": "quarter", "column": "all.quarter"}],
     "measures": [{"name": "amount", "operation": "sum", "column": "all.amount"}]}
]}
```

Read a column written `03/15/2026` as a date, after the preparation reported
`"date_formats": ["MM/DD/YYYY"]` for it:

```json
{"alias": "orders", "document_id": "...", "date_formats": [{"column": "ordered", "format": "MM/DD/YYYY"}]}
```

## Testing and validation

- `functional_tests/test_orchestration_calculation_stack_dates_readings.py`: stacking (records,
  lineage, coverage, version, schema, contract text), each stack finding, the format grammar
  and its rules, the preparation's candidates, a declared format read in a join, a comparison,
  `date_diff`, `date_add`, a measure and a cumulative order (compared with the same program over
  ISO dates), the unread finding, each contradiction and the cases that are not one, every
  finding returned with detail, and each logged value.
- `functional_tests/test_tabular_relational_calculations.py` and
  `functional_tests/test_tabular_formatted_numbers_and_column_profile.py`: the existing measures
  and decimal-comma cases now expect the contradiction finding where a declaration contradicts
  the column.
- The five planner goldens were recaptured: every difference is the stack step, a dataset's
  `date_formats` and the contract text.

Limitations:

- Not measured in a test run through the application: how often authors declare a format, use
  `stack`, or correct a contradiction.
- Month names are English. A format has no two-digit year, fraction of a second or time zone.
- A stack checks the readings of the columns it receives; a column declared with a format in
  one input and written as ISO in another reads as a date in both.
