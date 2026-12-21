# An Answer Step's Empty Cells Stay Empty, and Authored Rows Over Records Are Questioned Once

Version: **1.0.254**
Fixed in version: **1.0.254**

## Issue

Two tables written by answer steps in run 25 held something their inputs did not, or said
nothing about what they covered.

- **FEMA-02 turn 3.** The plan declared two integer columns `nullable: false`. The step's input
  held no figure for one shelter in either column. The step wrote 0 in both cells and said in its
  reply that it did so only because the columns required a value. The exported CSV shows 0, and
  the retained counts read 4 of 4.
- **OIG-10 turn 3.** An answer step read ten record results holding 82 items and declared its
  register's rows `authored`, which says no input holds them. The server counts nothing for
  `authored`, so a register of 51 rows was delivered with nothing to compare it with.

## Root Cause

- The plan's `nullable: false` was enforced on every cell an answer step wrote. A null sent the
  reply back as not matching its columns, so the only reply that passed held an invented value.
- The planner contract says what `authored` is for, and nothing compared that with the step's
  inputs.

## Version

Fixed in **1.0.254**.

## Technical Details

### Files modified

| File | Change |
| --- | --- |
| `functions_orchestration_composition.py` | Cells may be null; `records_columns_not_filled`; one message for both records findings; saved columns; the step's observation, log and ledger entry |
| `functions_orchestration_failures.py` | `RECORDS_COLUMNS_NOT_FILLED` |
| `functions_orchestration_executor.py` | The step's record keeps the observation |
| `functions_orchestration_deliverables.py` | The "Record notes" line; names in those notes keep their underscores |
| `functions_orchestration_schema.py` | `authored_records_over_records` and its observation; a declaration may name 32 inputs |
| `functions_orchestration_planner.py` | The planner is told once; contract text |
| `functions_orchestration_services.py` | `expected_in_every_row`, `records_inputs` and `items_in` for a later plan |
| `config.py` | 1.0.254 |

### 1. A cell with no value stays empty

**The rule.** On records an answer step writes, `nullable: false` stays in the plan as a
statement that the plan expects a value in every row. The server never refuses an empty cell for
it, and reports on it.

It stays because the planner has something to say and the server can count it. It is not enforced
because an author with no value can only satisfy it by inventing one.

- **Validation.** Any cell may be null. A value that is written must still have its column's
  type, and each row must still have exactly the declared keys.
- **What the author reads.** Every key is described as "(type or null)", with the rule that a
  cell is null where the supplied inputs hold no value for it.
- **What is saved.** A column is saved nullable when the plan declared it so or a written cell is
  null. The saved contract is true of the saved rows, so `RecordColumn` and `validate_record` are
  unchanged, and so is every producer and reader that relies on them.
- **What is counted.** `records_columns_not_filled`: the output, its rows and, for each column the
  plan expected filled, the rows that hold a value. Null and the empty string hold none, which is
  the rule the retained per-column counts use.

Three readers get that one observation:

| Reader | What it gets |
| --- | --- |
| The step's author, once, while it writes | The counts, and the rule: write a value an input holds, and leave the cell null where none does. A reply that still has the empty cells stands. An unexpected row count goes back in the same message. |
| The person, in the reply | `Record notes:` `"planning_records": 3 of 4 rows have a value in "gross_beds".` |
| The planner | In the same turn, the step's observation. In a later turn, `rows_with_a_value` with `expected_in_every_row: true` on the column |

CSV and XLSX files already wrote null as a blank cell. The turn's status does not change.

### 2. `authored` over records inputs is questioned once

When a step declares a records output `authored` and one or more of its own inputs are records,
the planner is told once, as an observation and not a refusal. The message names each such
output, its step and the records inputs, with their item counts where they are already known.

- The planner may return the plan with `all` or `selected`, naming the inputs. The server then
  counts the rows against them.
- It may return the same plan. The plan stands, and the turn ledger and a log record say so.
- When no planner call is left, the plan stands.

Only the step's own inputs are read. A composed answer made from records holds no rows, so
FEMA-02 turn 3's `authored` was correct and is not questioned.

The check runs in the planner's loop, beside the one for selected sources a plan does not read,
so a saved plan, or an earlier version a person restores, is never refused by it. A declaration
could name at most 8 inputs, so OIG-10's ten could not have been declared at all; it may now name
32, as many as a step may have.

### 3. Other producers of typed records

| Producer | Who declares `nullable` | Can it force a value? |
| --- | --- | --- |
| Answer step, records | The planner | Yes. Fixed here |
| Answer step, records bound to Word comments | The planner, plus the server's own columns | The planner's columns, fixed here. The server's columns keep their check |
| Calculation | The program's author | Not forced. A null in a field declared `nullable: false` is returned with three choices: declare it nullable, give it a value, or leave the rows out. Not changed |
| Calculation lineage and native evidence | The server | No |
| File merge | The server, from the merged rows | No |
| Document analysis | The server | No |
| Answer step, `structured-v1` with an inline JSON schema | The planner | Possible: a property typed without null has the same shape, and nothing counts it. Not seen in run 25. Not changed |
| Generated tabular export (outside orchestration) | Its own generation plan | Refuses null for such a field. Not changed |
| Tabular transformation | The transformation's author | No model writes the cell |

### Cost

At most one more call to the answer step's author for each step with a records finding, and at
most one more planner call for each planning exchange.

## Testing

- `functional_tests/test_orchestration_run25_empty_cells.py`
- `functional_tests/test_orchestration_run25_authored_records.py`
- `functional_tests/run25_records_cells.json`: the two saved steps with ids, names and text
  replaced. Record values are not kept with the saved run, so FEMA-02's four rows are rebuilt
  from its reply's figures and its saved per-column counts.

## Validation

| Case | Before | After |
| --- | --- | --- |
| FEMA-02 t3, the two cells empty | Refused: does not match its columns | Accepted |
| FEMA-02 t3, counts for the two columns | 4 of 4 and 4 of 4, two of them 0 | 3 of 4 and 3 of 4, stated in the reply |
| FEMA-02 t3, the CSV | `0` in both cells | Blank in both cells |
| OIG-10 t3, the plan | Accepted with nothing said | The planner is told once, with the ten inputs named |
| OIG-10 t3, declared `selected` over the ten | Refused: more than 8 inputs | Accepted, and counted against 82 items |

OIG-10's saved plan is checked by the rule itself. The exchange with the planner is proved
through the real planning loop on a plan of the same shape with three tables.

Whether an author told of its empty cells leaves them empty, and what a planner answers about
`authored`, is for the next test run.
