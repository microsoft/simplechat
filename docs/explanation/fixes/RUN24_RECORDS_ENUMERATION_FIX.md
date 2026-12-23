# Records Outputs State What They Enumerate Fix

## Header

- **Title:** A register the answer step writes states what it lists, and the server counts it
- **Version:** 1.0.232
- **Issue:** In run 24 (build 1.0.217), four registers rendered from an answer step's records
  changed row count against run 23:

  | Case | Run 23 rows | Run 24 rows |
  |---|---|---|
  | OIG-10 turn 3, evidence register | 27 | 13 |
  | FAA-10 turn 2, summary CSV | 16 | 2 |
  | NASA-11 turn 3, evidence CSV | 2 | 4 |
  | ARMY-10 turn 3, outstanding items | 17 | 10 |

  Nothing stated what any of these registers had to cover, so any count passed.
- **Root cause:** A `records-v1` output of a compose step declared its columns and nothing
  about its rows. The server could check each row's shape but could not count the rows
  against anything. The saved plans show three different situations, and none was visible:
  - **OIG-10 run 24:** the register step read two earlier *answers* (text). The turn-1 tables
    (42 findings; 3, 6 and 5 reconciled records) were not bound. Its 13 rows were written from
    prose.
  - **OIG-10 run 23:** the register step read the 17 reconciled records and the evidence
    findings, and wrote 27 rows.
  - **FAA-10 run 24:** the register step read turn 1's calculation, which had retained exactly
    2 records, and wrote 2 rows. The register restated the calculation; the count changed
    because the calculation did.

## Technical details

### The declaration

A `records-v1` output of a compose step states what its rows are, in `enumerates`:

| Form | Meaning | Counted |
|---|---|---|
| `{"inputs": ["rows"], "rows": "all"}` | One row for each item of the named records inputs | Rows out must equal the inputs' items together |
| `{"inputs": ["rows"], "rows": "selected", "condition": "Open items only."}` | The items of those inputs a stated condition selects. The condition (at most 300 characters) is recorded | Rows out may not exceed the inputs' items |
| `{"rows": "authored"}` | No input of the step holds its items; the step lists them | Not counted |

- A declaration names one to eight inputs. A register can list the rows of more than one table,
  as run 23's OIG-10 register did.
- **Required for new plans** (`require_records_enumerations`, called by `normalize_plan`, which
  every planner output and revision passes through). The server's own `native_evidence` output
  and Word comment provenance rows are bound by their own rules and are not asked.
- **Plans saved before** keep running: `validate_plan` checks a declaration where one is
  present and never requires one. An output without it is read as not stated, and nothing
  counts its rows.

### Plan rules (typed findings to the planner)

| Rule | When |
|---|---|
| `records_enumeration_required` | A new plan's records output states nothing |
| `records_enumeration_invalid` | The declaration is not one of the three forms |
| `records_enumeration_input_unknown` | It names an input the step does not have |
| `records_enumeration_not_records` | A non-records output declares it |
| `records_enumeration_input_not_records` | A named input does not hold rows (for example an earlier answer) |
| `records_render_restates_its_input` | A records output lists every row of one table, in columns that table holds, and a csv or xlsx file renders it. The file renders that table instead: the finding gives the binding and the profile (`exact_tabular_records_v1` / `exact_tabular_workbook_v1` for all its columns, or `tabular_records_v1` / `tabular_workbook_v1` with `options.columns` for some) |

Each finding carries the step, the output, the step's inputs and the three forms. The last rule
applies only when the table's columns are known at plan time: an earlier result, or a step that
declares its columns.

### At run time (the answer step)

- **Counting.** Items in are the sum of the named inputs' item counts, read from their result
  references; nothing is read again. Rows out are the records written.
- **The author is told once.** A difference is a typed finding to the answer step:
  `records_outputs_that_differ: [{output, inputs, rows, items_in, rows_out}]`. With the answer
  check on, it is one of the check's findings for a candidate. With the check off, it is the
  step's one corrective call. The output's shape sentence also states its declaration ("Its
  rows: one for each item of input "rows".").
- **A difference that stands is delivered with a note**, never a failed turn. The step's
  observation is `records_enumeration_differs`, a member of any observation the step already
  has. The executor keeps it on the step record. The reply gets a deterministic "Record notes"
  line, for example: `"register" has 2 rows. Its plan declares one row for each of the 3 items
  of "rows".`
- **Telemetry:** counts only, never a name or a condition:
  - one record per answer step with records outputs, counting `all`, `selected`, `authored` and
    not stated;
  - one warning per standing difference;
  - a `step / server / observation` ledger entry.

### What a later plan is given

`retained_result_details[alias].enumerates` (planner only, never saved with the turn) holds:

- `rows`;
- `inputs`;
- for `selected`, the condition;
- where the inputs' results can be read back from the run, their aliases (`results`) and
  `items_in`.

A 13-row register then reads as "13 selected from 27 by this condition", or as authored. It
sits beside 1.0.224's `read_by_shown_answers` and 1.0.229's `rows_with_a_value`, in the same
flat record.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_schema.py` | The declaration, its forms and checks, the plan rules, the requirement in `normalize_plan` |
| `functions_orchestration_composition.py` | The count, the finding (both paths), the shape sentence, the observation, telemetry |
| `functions_orchestration_failures.py` | `RECORDS_ENUMERATION_DIFFERS` |
| `functions_orchestration_executor.py` | The observation is kept on the step record |
| `functions_orchestration_deliverables.py` | `records_enumeration_note`; the CSV/XLSX recipe |
| `functions_orchestration_execution.py` | The note on the reply |
| `functions_orchestration_services.py` | `enumerates` in an earlier result's detail |
| `functions_orchestration_planner.py` | The contract field, in the compose records sentence |
| `config.py` | 1.0.232 |

## Testing

- `test_orchestration_run24_records_enumeration.py`:
  - each form is admitted, and each malformed form is refused with its rule and forms;
  - the requirement, and what it does not ask;
  - an input that holds no rows is refused;
  - the restating render, for a plan step and for an earlier result, and six registers that
    add to their table and are admitted;
  - the count for each form and for two inputs, the finding and the shape sentence;
  - the note, the executor's recorded codes, and the earlier-result fact (by step, by alias,
    unreadable, authored, not stated);
  - two runs through the executor: a register told once whose difference stands (observation
    and note), and a corrected register with neither.
- `test_orchestration_run24_register_replays.py`: the saved plans (below).
- Existing tests that plan a compose records output were given a declaration, on purpose: a
  records output with none is now refused, so these plans were written before the rule. Each
  one's rows are the model's own (`{"rows": "authored"}`), and what each test checks is
  unchanged. The tests are `test_orchestration_deliverables.py`,
  `test_orchestration_dependency_runtime.py`, `test_orchestration_export_catalog_admission.py`,
  `test_orchestration_single_contract_parity.py`, `test_orchestration_answer_after_files.py`
  and `test_orchestration_harness_execution.py`. The planner
  goldens are recaptured through pytest; the Cosmos boundary digests are refreshed.

## Also carried: a fixed planner log message

The planner's log of a question refused by its typed reason (added in 1.0.224) chose its
message with a conditional expression. the log_event policy needs fixed
strings, and `functional_tests/test_log_event_fixed_messages.py` failed on Development 1.0.231
with "Over the held count: {'functions_orchestration_planner.py': '2 (held 1)'}". The call
now logs one fixed message, "Refused a question by its typed reason.", and the rule stays in
`extra` as `validation_rule`. The held count in `log_event_built_messages_held.json` is
unchanged, and the older held call is untouched. The Development test selection does not
pick this test for a planner change, so it was run locally:

| | `test_log_event_fixed_messages.py` |
| --- | --- |
| Before (Development 1.0.231, and this branch before the fix) | 1 failed, 3 passed |
| After | 4 passed |

`test_orchestration_question_reason_once.py` matched the old message; it now matches the
fixed one and still checks the rule and reason in `extra` (6 passed).

## Validation: proof on saved data

Fixture `functional_tests/fixtures/orchestration_run24_register_plans.json` holds the four
register steps, as saved, read-only from the beta:

- the inputs each bound;
- the earlier results by the step summaries that state their counts (task results are not
  exposed by any route, so an input is matched to its earlier step by name, and the fixture
  says so);
- the rows each file got.

| Case | What its plan bound | Declaration it could make | Server's count |
|---|---|---|---|
| OIG-10 run 24 | two earlier answers (text) | only `authored`: naming either input is refused (`records_enumeration_input_not_records`) | not counted; a later plan reads "authored" |
| OIG-10 run 23 | 36 findings + 17 reconciled records (+ lineage, coverage) | `all` of findings and records: 53 items | 27 rows: a difference, told once, then noted |
| OIG-10 run 23 | the same | `selected` from both, with its condition | 27 ≤ 53: admitted, condition recorded |
| FAA-10 run 24 | the calculation's 2 records | `all` of them | 2 = 2. If its 28 columns are the calculation's, the CSV is refused at plan time and rendered from the calculation |
| FAA-10 run 23 | this turn's calculation and findings | `all` or `selected` | this turn's counts were not captured |

What the saved data cannot decide: whether OIG-10's 13 or 27 rows was the right register. The
change makes each run state which it is, so the next run's two numbers can be compared on what
each declared. The next run measures how often each form is used and how many differences
stand.
