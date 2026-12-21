# An Empty Cell Is Null, an Engine That Stops Says How, and a Failure That Repeats Is Not Asked For Again

Version: 1.0.221
Fixed in: 1.0.221

Class 1 of run 24 (build 1.0.217): a failure with no stated cause. Ten of the run's failure
records (ARMY-10 turns 2 and 3, TRE-14 turn 2) were one engine defect, reported to the loop with
a code that described something else and no facts. The loop retried the plan unchanged, then
asked the planner twice, and both revisions asked for the same failed read again. One defect is
fixed where it is, and one design covers the class: an engine failure states its code and stage
where it is made, the bridge passes them on, and any failure that repeats in a turn is a fact for
the planner and a request the next plan may not make again.

## Issue

### The defect: one empty cell, and no table read ever completed

ARMY-10 turn 2 read five tables. Four completed on the first attempt. The fifth, a setup
sequence of four rows with one empty cell in a numeric column, failed on every attempt with the
row-read operation (`tabular_analyze`, operation `query`). TRE-14 turn 2 failed the same way on a
table of 2 rows and one of 20. All ten engine records say the same: every row processed, every
batch complete, then "Out of range float values are not JSON compliant: nan".

The path, as the code read at 1.0.218:

1. The CSV is read as text with empty cells kept empty, then each column the engine detects as
   numeric goes through `pandas.to_numeric`. The empty cell becomes NaN. The workbook replay does
   the same.
2. The row is staged with a lenient JSON encoder, which writes a bare `NaN`, and read back as a
   float.
3. Every batch and its checkpoint completes: those encoders are lenient too.
4. `_complete_native_computation` encodes each row with the strict encoder of the retained
   result (`native_compute_bytes`, `allow_nan=False`) and raises. This is the rejecting line the
   run 24 analysis could not pin. Any operation that retains rows (`query`, `transform`) commits
   through it.

### The class: the failure reached the loop with nothing to act on

- `_mark_run_failed` recorded a code read from the error text (`background_processing_failed`
  here) and no stage.
- `open_native_tabular_result` passed on only the storage code. The bridge's `_finish` raised a
  bare `native_execution_failed`, and `_failure` gave it the step code `result_invalid`: "The
  operation did not produce the complete named results declared by the plan." That is not what
  happened.
- `native_execution_failed` is in the codes that may pass, so attempt 2 was the same plan again.
- The planner's revision was shown the code and that sentence, with no observation.
- The successor check compared a revision with what failed only for a missing column
  (`failed_request_repeated`, 1.0.189). The server names every step that runs again
  `<id>_v<attempt>`, so attempts 3 and 4 asked for the same read as `…_v3` and `…_v3_v4`.

| Attempt | Failed step | Request | Decision before it |
|---|---|---|---|
| 1 | `step1` | query, table doc-10 | |
| 2 | `step1` | the same | retry, unchanged |
| 3 | `step1_v3` | the same | revise: the planner returned the step unchanged; the server renamed it |
| 4 | `step1_v3_v4` | the same | revise: the same again |
| | | | round limit, no files |

Two corrections to the run 24 plan, found when the design was checked against the code:

- **The server renamed the step, not the planner.** The planner returned the failed step under
  its own ID; `PlanRevision._new_id` renamed it. The check has to compare requests, not names.
- **The loop already matched the signatures.** All four attempts had the same
  `failure_signature`, and that is why attempt 3 was a revision. What was missing was the facts
  for the planner and a check on what it returned.

## Root Cause

1. A numeric column's empty cell was NaN in the staged row, which the retained result cannot
   hold.
2. An engine failure had no typed code or stage at its source, and the bridge had no code for a
   failed engine status but `result_invalid`.
3. A failure of a kind no rule covers was compared with the attempt before it only to decide the
   next attempt; nothing told the planner the request had failed the same way, and nothing
   refused the same request under a new name.

## Technical Details

### Files modified

| File | Change |
|---|---|
| `functions_tabular_generated_exports.py` | Empty cell as null in row staging; strict staging writes; `TabularRunFailure` with closed code, stage and column; the failure stage tracked through the run; one code-to-message table; commit failures marked as such |
| `functions_native_analysis_results.py` | A failed run's code, stage and column are passed on |
| `functions_orchestration_native_results.py` | `EngineFaultError` and the native code `native_engine_fault`; the step code `engine_fault` with its observation; an exception nothing names is an engine fault, not `result_invalid` |
| `functions_orchestration_failures.py` | Step code `engine_fault`; `engine_fault_observation`; `counted_failure_signature`; the answer-check codes shared with the loop |
| `functions_orchestration_executor.py` | The step record keeps the `engine_fault` observation |
| `functions_orchestration_plan_successor.py` | `step_request`; the turn's repeat rule in the planner's context (`failed_the_same_way`) and in the successor check (`failed_request_repeated`, `steps_that_repeat_a_failed_request`) |
| `functions_orchestration_progress.py` | Reads the shared answer-check codes (no change of decision) |
| `route_backend_orchestration.py` | `_earlier_attempts`, and one argument on the `PlanRevision` call |
| `config.py` | 1.0.221 |

### 1. The defect

`_prepare_tabular_source_rows`, which every operation and both source formats stage their rows
through, turns NaN into null at any depth of the row (`_empty_cell_as_null`). Only NaN is an
empty cell: zero, text and infinity are kept. Staged input rows are written with the strict
encoder (`_upload_json_blob(..., strict=True)`), so a staged row can no longer hold a value the
result cannot hold. A value that still cannot be held, such as an infinity read from the text
`inf`, fails where it is met with the closed code `output_value_not_json`, its stage and its
column, never with the encoder's message.

`prepare` and `relate` read tables through their own reader, which already tests for numbers
that are not finite; they are unchanged.

**Behaviour change:** a CSV or workbook exported from a table with an empty numeric cell used to
hold the text `NaN` in that cell; it now holds an empty value. The chat and workflow exports
stage their rows through the same function.

### 2. The engine's failure record

- `_mark_run_failed(run, error, stage)` is the one place a run becomes failed, and its stage is
  required: `staging`, `generation` or `commit`. The run function tracks the stage it is in;
  `_complete_run` and `_complete_native_computation` mark any failure inside them as `commit`,
  whichever path reached them.
- A `TabularRunFailure` states its own code, stage and column where it is raised; the run keeps
  `failure_code`, `failure_stage`, `failure_column` and `failure_stated`. The status page shows
  the stated code's sentence.
- `TABULAR_RUN_FAILURE_MESSAGES` holds every code a failed run can record with its sentence.

### 3. The bridge

- A failed status raises `EngineFaultError` with the engine's code, stage and column; the native
  code is `native_engine_fault` (may pass: one unchanged retry) and the step code `engine_fault`:
  "The engine that runs this step stopped before it produced a result, so no result was
  published."
- The step's observation:

  ```json
  {"code": "engine_fault", "engine_code": "output_value_not_json", "stage": "commit",
   "operation": "query", "document_ids": ["doc-10"], "column": "<the column>"}
  ```

  A stop that states no code has `engine_code` `engine_fault_unstated` and its stage
  `unstated`. `subject_sha256` is the observation's digest, so two tables are two signatures.
  `output_value_not_json` is decided by the rows, so it is marked `repeats_on_retry`.
- An exception the bridge has no case for was `native_execution_failed` and `result_invalid`; it
  is now `native_engine_fault` and `engine_fault`, with the bridge's stage. `result_invalid`
  stays for the bridge's own checks of a returned result, where its sentence is true.
- The log has codes and counts only; the column, the source's own text, is never logged.

### 4. One rule for a failure that repeats in a turn

- `counted_failure_signature` gives each failed step its `failure_signature` (capability, code,
  calculation cause, the engine's code, the subject), and leaves out what other rules decide: a
  step that only waited on a failed one, a provider's passing condition, an answer's check
  (compared on the step since 1.0.189) and a calculation's program (authored again each
  attempt). No step ID, run, time or message is part of it.
- The route reads the turn's earlier attempts by following each attempt to the one it followed,
  no further back than the turn's rounds; one that cannot be read ends the history.
- The second failure of one signature in the turn is a repeating failure. The planner's revision
  shows it on the failed step:

  ```json
  "failed_the_same_way": {"times": 2, "attempts": [1, 2], "step_ids": ["step1", "step1"],
    "capability_id": "tabular_analyze", "code": "engine_fault",
    "execution_code": "output_value_not_json", "same_request_fails_the_same_way": true}
  ```

### 5. The successor check

A revision is refused (`failed_request_repeated`) when a step that is to run asks for exactly
what a step of the turn asked for and failed with twice the same way. The request is the step's
capability, arguments and inputs (`step_request`), with each step it reads compared by what that
step asks, not by its ID. The feedback names the step, the earlier step IDs, the capability, the
code, the engine's code and the number of times. The 1.0.189 column rule stays beside it. The
refusal goes back to the planner within its correction allowance: it may change the operation,
the table read or the arguments, or state the deliverables the step serves as not delivered.

### 6. The class closed by a test, not a list

`test_engine_failed_status_has_code.py` reads the engine's source: the failed status is set in
`_mark_run_failed` only, every call states the tracked stage, every code the classifier or a
typed failure produces is in the message table, the native result passes the code and stage
on, and every native status maps to a native code with a message. A new place that fails a run
without a stage, or a new code without a sentence, fails it.

### Not in this change

- **The engine still classifies untyped failures by their text.** `_build_safe_tabular_run_failure`
  matches 16 patterns of the error text (for example "timeout", "permission", "schema") to choose
  one of ten codes. The new stage and the typed `output_value_not_json` do not depend on it, and
  a stated code wins over it. Each of its cases should become a typed raise; that is a follow-up.
- **A repeating failure of an earlier turn.** ARMY-10 turn 3 planned the read that failed four
  times in turn 2. The rule here counts within a turn. With the defect fixed that read completes;
  carrying a repeating failure into the next turn's plan belongs with the earlier-turn facts.
- The mixed-source ledger's own reason `native_execution_failed` (`_get_terminal_reason`) is a
  different path and is unchanged.

## Testing

| Test | What it covers |
|---|---|
| `test_native_tabular_empty_cell_null.py` | Real query and transformation over tables of the saved shapes (4, 2 and 20 rows, one empty numeric cell) complete with the cell null; staged rows are strict JSON; with the defect put back the run records `output_value_not_json`, `commit` and the column, and the bridge reports `engine_fault` with the operation and table; an infinity is refused by name at staging |
| `test_engine_failed_status_has_code.py` | Section 6 |
| `test_orchestration_run24_repeated_failure.py` | The repeat rule, the check, renamed upstream steps, signature stability, the excluded kinds, the route's history, and the replay below |
| `test_orchestration_run23_failure_kinds.py` | Updated: an unexplained execution is `engine_fault` / `engine_fault_unstated`, still not marked |
| `test_native_tabular_compute_service.py` | Its fixture takes a table of a given shape |

## Validation

### Proof on the real cases' saved data

ARMY-10 turn 2's four attempts and TRE-14 turn 2's four, read read-only from the saved runs and
scrubbed (`fixtures/orchestration_run24_repeated_failure_saved_attempts.json`: document, step and
run IDs replaced, every other text a token).

| Case | Before (1.0.218) | After (1.0.221) |
|---|---|---|
| ARMY-10 t2, attempt 2's revision | Planner shown `result_invalid` and its sentence | Shown `engine_fault`, the observation (query, doc-10, commit, `output_value_not_json`, the column) and `failed_the_same_way` × 2 |
| ARMY-10 t2, attempt 3's saved plan | Admitted and run | Refused `failed_request_repeated`: `step1_v3` is the request of `step1` (also on the rows as saved by 1.0.217) |
| ARMY-10 t2, attempt 4's saved plan | Admitted and run | Refused, after three failures |
| TRE-14 t2, attempt 2's revision | `result_invalid`, no facts | The same facts as ARMY-10, for doc-11 |
| TRE-14 t2, attempt 3's saved plan | Admitted | Admitted: it read the same table with another row expression, which is another request. On the defect it failed again; the next revision is shown × 3 |
| A table of either shape, read by `query` | Fails at the commit after every batch | Completes on attempt 1, the empty cell null |

What this does not prove: what the planner writes once it is told and refused. The next run
measures it: no turn with two attempts of one signature, and no `result_invalid` for an engine
that stopped.
