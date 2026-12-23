# A Step Failure Is a Typed Finding for Its Author, and the Same Failure Is Never Run Twice

Version: 1.0.189
Fixed in: 1.0.189

Class C of run 23 (build 1.0.187). Ten of the run's 23 failure records were attempts that
could not pass: the server ran the same plan again, or asked the planner without the facts
it needed, until the round limit. One design covers every case: each failure states, where it
is made, whether the same inputs fail again; the facts of the refusal go to whoever wrote the
failing input; attempts are compared by what failed, not by what the steps are called; and a
deliverable is its step's to make or to state.

## Issue

### NASA-09 turn 2: a column that does not exist, asked for four times

The plan's preparation step asked the traverses table for `quality_status`. The table's
column is `quality` (turns 1 and 3 of the same conversation asked for `quality` and
prepared). The engine refused with `column_not_found` and gave no column, document or header.
The native bridge had no case for that code, so the step failed `result_invalid` with no mark
of its kind.

| Attempt | What happened | Decision (round limit 3) |
|---|---|---|
| 1 | prepare failed `result_invalid`, 0 model calls | same plan again (`continue_attempt` 1/3) |
| 2 | the same | planner asked (`revise_plan` 2/3); it was shown only the code and its generic sentence, and wrote the same three datasets with the same columns under new step names |
| 3 | the same, under new names | the stall test compared `(step_id, code)`; the names differed, so the same plan ran again (`continue_attempt` 3/3) |
| 4 | the same | round limit; no answer |

### NASA-09 turn 3: a chart the answer step had already answered for

Every step completed. The calculation matched no rows, so the answer step wrote a chart with
no values. It was told so in place, answered without the chart, and said why. Its answer
check accepted that as a stated gap. Finalization then failed the attempt
`visual_not_delivered` and listed the answer step to be drawn again. No step had failed, so
the stall test could never match and no revision could be asked for: the same plan ran four
times (930 seconds), each ending the same way.

### TRE-14 turns 1 and 5: a statement of no kind

The calculation's author answered "cannot be written" with a sentence where one of the five
kinds belongs. It was told the kinds, wrote the same again, and the step ended
`calculation_program_invalid` marked revisable, so the same plan ran first. In turn 5 that
retry repeated the same two calls and the same refusal; the planner's revision is what moved
the turn.

### Root cause

- **The kind of a failure was decided by its readers, not where it was made.** Six sites set
  `repeats_on_retry`. Every other failure fell through to "run the same plan again".
- **The facts of a refusal were dropped.** The engine knew which column was missing and
  which existed; the planner was told `result_invalid`.
- **Attempts were compared by step name.** A revision renames every step it writes, so a
  revision that repeated the fault looked like new work.
- **An attempt-level deliverable finding had no author.** It failed the attempt after the
  step that owned the deliverable had answered for it.

## Technical details

### The kind is set at the source

`repeats_on_retry: true` means the same inputs fail the same way. The field keeps its stored
name. It stops only the attempt the server starts itself (`automatic_continuation`), which
then asks the planner, or ends the turn where no plan can follow; a retry the person asks for
stays available. A failure with no mark may pass, as before.

Native bridge (`functions_orchestration_native_results._failure`), by native code:

| Native code | Engine codes | Kind | Why |
|---|---|---|---|
| `native_source_request_mismatch` (new; failure `source_request_mismatch`) | `column_not_found`, `sheet_not_found`, `table_not_found` | fails again | the request names something the table does not hold |
| `native_source_table_invalid` (new) | `sheet_required`, `ambiguous_headers`, `duplicate_columns`, `header_too_long`, `too_many_columns`, `empty_source`, `row_has_extra_values`, `invalid_options`, `invalid_source`, `unsupported_format`, `unreadable_csv`, `unreadable_workbook`, `count_mismatch` | fails again | the table, or how the step asked to read it; the engine reads the same bytes the same way |
| `native_relational_limit` | `too_many_sources`, `row_limit_exceeded`, `cell_too_large`, `source_too_large`, `workbook_too_large`, `too_many_sheets`, `calculation_context_too_large`, `calculation_context_work_limit`; the bridge's own source and size limits | fails again | the same sources exceed the same limit |
| `native_relational_limit` | `relational_*_limit` | the calculation's own rule | a program's limit is its author's; `relational_time_limit` and `relational_memory_limit` are not marked |
| `native_query_name_unknown`, `native_filter_outside_data_range` | | fails again (unchanged) | the expression or values are the plan's |
| `native_source_schema_mismatch`, `native_source_changed`, `native_formula_value_unavailable` | | fails again | the plan's header assertion, the planned source revision, or a workbook with no saved value |
| `native_selection_unsupported`, `native_inputs_unsupported`, `native_outputs_invalid`, `native_request_invalid`, `native_arguments_invalid`, `native_query_unsupported` | | fails again | the step's arguments are the plan's |
| `native_relational_ambiguous`, `native_relational_invalid` | `relational_*` | the calculation's own rule (unchanged) | the program is written again on each attempt; it fails again unless its author was still being given a finding (`calculation_revisable`) |
| `native_access_unavailable`, `native_guard_unavailable`, `native_cancelled` | | decided by recovery (unchanged) | changed access, lost ownership, cancellation |
| `native_execution_failed`, `native_storage_unavailable`, `native_retention_failed`, `native_model_unavailable`, `native_wait_invalid` | | may pass | an execution the engine did not explain, storage, model availability, a wait |
| `native_result_invalid`, `native_binding_required`, `native_runtime_invalid` | | may pass | each raise site is the bridge's check of what the native service returned or how it was bound; no author of the plan wrote it. Tried once more, then stopped as stalled |

Merge, inspect, document merge and reference inspection (`_tabular_step_failure`,
`functions_orchestration_document_transform`):

| Failure code | Kind |
|---|---|
| `merge_schema_mismatch`, `merge_nothing_to_merge`, `merge_columns_invalid`, `merge_columns_not_found`, `merge_rows_invalid`, `merge_sheet_not_found`, `merge_sources_invalid`, `merge_options_invalid`, `merge_mapping_invalid`, `merge_limit_exceeded` | fails again |
| `merge_source_unreadable` | fails again for `unreadable_csv`, `unreadable_workbook`, `encrypted_workbook`; may pass for `source_unavailable` |
| `inspect_sources_invalid`, `inspect_limit_exceeded` | fails again |
| `document_merge_sources_invalid`, `document_merge_active_content`, `document_merge_limit_exceeded`, `merge_sheet_not_found`, `merge_options_invalid` | fails again |
| `document_merge_source_unreadable` | fails again, except `source_unavailable` |
| `document_merge_failed` | may pass |
| `document_transform_unsafe`, `document_transform_limit`, `document_transform_invalid` | fails again |
| `document_transform_unavailable` | may pass |

Already classified and unchanged: the `result_invalid` codes `result_output_missing`,
`result_tabular_sources_incomplete`, `result_tabular_records_incomplete`,
`result_tabular_calculation_incomplete` and `result_gather_call_limit`;
`calculation_inputs_not_single`; `narrative_sources_required`; `provider_request_refused`;
file renders refused for their content; `REQUEST_REFUSAL_FAILURE_CODES`. Left unmarked on
purpose: every provider condition that passes, time limits, `execution_interrupted`,
`step_failed`, `model_failed`, the answer check's codes (their own recheck) and
`answer_states_gap` (gather-again is unchanged).

### The facts go to the author

- The engine's not-found errors carry `names_not_found` and `names_that_exist`
  (`functions_tabular_merge`), and the preparation adds the dataset's document and alias.
- The failure keeps the engine's closed `execution_code` and a digest of what was refused
  (`subject_sha256`); `safe_failure` keeps both.
- The step's record keeps the observation `request_names_not_found`: the kind (column, sheet
  or table), the names asked for that do not exist, the names that do, the document and the
  dataset. The plan revision already shows a failed step's observation to the planner.
- Telemetry carries counts and closed codes only, never the names.

### A revision may not ask again for what was refused

`PlanRevision.check` refuses a plan whose new preparation asks a document, read the same way
(sheet, header row, range, named table), for a column a failed preparation of the attempt was
told the table does not have: rule `failed_request_repeated`, with each dataset's missing and
existing columns. It is a finding inside the planner's correction allowance, beside
`refused_content_rendered_again`. The same rule, `preparation_columns_not_found`, runs at
planning time from the selection's inspection (`validate_plan_native_source_schemas`), where
the header is known exactly.

### Attempts are compared by what failed

`failure_signature` is the capability, the failure code, the calculation cause, the engine's
code and the subject digest, without the step's name. The stall test compares the sets of
signatures of two attempts; an attempt that failed with no failed step counts its own
failure. An answer check's failures are still compared on their step, so the answer's
recheck and gather-again are unchanged. A stalled attempt is followed by another plan where
there is one, as before; the same plan does not run a third time.

### A deliverable is its step's

A chart or diagram an answer step owed but did not show, once that step finished
(`not_in_answer`, `chart_without_values`), no longer fails the attempt and is not drawn again:
the step was told in place what it owed and answered. The answer is delivered with the app's
note of what it does not show, as contradictions and gaps are, with a WARNING record and a
turn-ledger observation (`visual_not_delivered`, `delivered_with_note`). A visual whose step
did not finish, or a chart a gather step did not create, still fails the attempt as before.
Each saved deliverable state now carries its `reason`.

### A statement of no kind is answered once

The first `statement_names_nothing` answer gives what a name of each kind is checked against:
the operations, the dataset aliases, each dataset's header, the program limits, and that a
rule is stated in `rules_not_defined`. Made again, it is the author's standing statement
(`relational_not_expressible`, kind `not_named`, with its reason): the step ends not
revisable and the planner is asked at once, with the reason as the step's finding.

### Bookkeeping

When the planner is asked to revise, each failed step is entered in the turn ledger as a
finding given to the planner, so `failed_step_without_correction_count` no longer counts a
failure whose facts reached its author.

### Fit with the loop

- **Round limit:** unchanged. A marked failure asks the planner at round 1 instead of after a
  wasted retry at round 2.
- **Gather-again:** unchanged. `answer_states_gap` is not marked and is compared on its step.
- **Successor check:** `check_successor_plan` is unchanged; the new refusal sits in the
  revision's check. A revision still keeps a required calculation (1.0.176).

### Files

`functions_orchestration_failures.py`, `functions_tabular_merge.py`,
`functions_orchestration_native_results.py`, `functions_orchestration_adapters.py`,
`functions_orchestration_merge.py`, `functions_orchestration_document_merge.py`,
`functions_orchestration_document_transform.py`, `functions_orchestration_executor.py`,
`functions_orchestration_progress.py`, `functions_orchestration_schema.py`,
`functions_orchestration_plan_successor.py`, `functions_orchestration_deliverables.py`,
`functions_orchestration_execution.py`, `route_backend_orchestration.py`.

## Validation

### Before and after, on run 23's saved runs

The saved attempts of each turn (plans, step rows and turn ledgers, read from the beta) were
replayed through the decision on Development 1.0.187, which reproduced the ledger exactly,
and through this build.

| Turn | 1.0.187 (as saved) | 1.0.189 |
|---|---|---|
| NASA-09 t2 | retry, revise (shown only `result_invalid`), retry, round limit: 4 attempts, no answer | attempt 1 is marked; the planner is asked at round 1 and shown `quality_status` not found with the table's eight columns; the saved revision (same columns, new names) is refused `failed_request_repeated`; a plan asking for `quality` passes |
| NASA-09 t3 | retry ×3, round limit: 4 attempts, 930 s | attempt 1 completes; the answer and both files are delivered with the note that the chart held no values |
| TRE-14 t5 | retry (same two calls, same refusal), revise: 3 attempts | the statement made again stands; the planner is asked at round 1 with the author's reason: 2 attempts |
| TRE-14 t1 | retry: 2 attempts | the planner is asked at round 1: 2 attempts |

Next-attempt decisions over the ten days before the fix: `visual_not_delivered` was followed
by the same plan 5 times in 2 turns; `result_invalid` was retried 5 times before a revision;
`calculation_program_invalid` was retried 26 times at round 1. Revisable calculation failures
other than an unnamed statement keep their one same-plan attempt.

### Tests

- `functional_tests/test_orchestration_run23_failure_kinds.py`: the engine's facts; the
  bridge's mark, codes and observation; every native, merge, inspect and document-merge code
  has a kind; the revision shows the columns and refuses the same request; planning refuses
  it from the inspection; renamed steps that fail the same way are the same failure; a
  finished answer's missing chart is reported, not redrawn; an unnamed statement is answered
  once and then stands; NASA-09 t2 and TRE-14 t5 go to the planner at round 1.
- Updated for the deliverable change: `test_orchestration_chart_without_values.py`,
  `test_orchestration_action_chart_delivery.py`, `test_orchestration_compose_output_retry.py`.

### Not covered

- A run on the beta: NASA-09 and TRE-14, twice each, after merge.
- NASA-09 t2 had no source selection (class A), so its inspection was not available at
  planning time; the run-time refusal and the revision's check are what stop it.
