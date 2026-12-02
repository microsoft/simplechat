# Findings of the Seventh Test Run

Version: 0.261.545
Fixed in: 0.261.545

## Issue

The seventh test run (2 December 2026, build 0.261.540) repeated the 86 cases of the sixth.
It recorded 169 orchestration turns: 157 completed, 6 failed, 3 ended waiting and 2 asked a
question. 62 findings went back to calculation authors (90 in the sixth run, 345 in the
fifth), and 6 calculation steps ended without a program (18, then 30). It was read from
Application Insights and from the saved runs.

| Group | Evidence | Cause |
| --- | --- | --- |
| A failed run that never stopped | One run was picked up by the scheduler every 30 to 40 seconds for more than an hour after it failed: 1,405 "source was refused" records in 40 minutes, and 99 copies of one failure on its record | Two of its files were left in the `rendering` state. Their inputs could only be authorized with the user's sign-in, which the scheduler does not have. The scheduler's reconcile step raised that refusal before it could close the file, so the file stayed `rendering` and was selected again on every tick. Each tick also added the same failure to the run |
| Files abandoned by the signed-in request | The two files' own attempts, in the request that had the sign-in, ended as `OutputConflictError` after 299 and 142 seconds | The attempt lost its claim. The log did not say whether the file's claim or the run's claim was lost, or whether it expired or was replaced |
| A slow run-status read | `GET /api/v2/orchestration/runs/<id>` took 20 to 39 seconds on 18 sampled requests (median 0.2 s). The page waits 20 seconds, so it did not see two runs finish | Not established: the read logged nothing about where its time went |
| A calculation that ran for 26 minutes | After a join finding, an author's next program ran in the engine from 18:06 to 18:32, until the step's own time limit cancelled it. The next attempt reached the memory limit | A program that multiplies rows can stay inside every size limit for a long time. A limit, when reached, ended the step: its author was not told |
| A join finding with nothing to act on | One step ended on `left_reuse` given twice. 10 such findings were returned in the run | The finding carried a step number only |
| An action that read an unselected document | `step_failed`, rule `read_document_unselected` | The first such call ended the step. The action was not told which documents it could read |
| A refused read request | `document_action_read_failed` after `native_cursor_source_changed` | The reader refused the request and read nothing; the refusal ended the step instead of going back to the action |
| Deep research | `result_external_configuration_unavailable` on both attempts | Not established: that code is raised from many checks and the log did not say which |
| A relative date read as today | "Yesterday" and "tonight" were read as the day of the run, and the test data is older: one export had 0 rows, and one answer called every report stale | That reading is right for live data. Nothing showed a calculation's author that the table's dates lay elsewhere, and a filter that kept no rows gave a row count of zero and no reason |
| The same answer twice | Two follow-up turns returned the earlier answer character for character | The plan was one compose step that republished an earlier answer. The planner is told what each earlier result is, but not that the user was already shown it |

## What changed

### Scheduler and files

- A file left `rendering` whose inputs can no longer be authorized, for a reason that will
  not pass, is closed as failed with that reason. A fault that may pass is still raised and
  tried again.
- A delivery that is refreshed again records a failure once.
- `OutputConflictError` carries which ownership check failed (`file_claim_expired`,
  `file_claim_replaced`, `run_claim_expired`, `run_claim_replaced`), and a file attempt logs
  it as `ownership_reason`.
- The scheduler's log keeps the scope of an item it could not confirm.

### Run-status read

- A read that takes two seconds or longer logs the time of each phase (read, authorize,
  reconcile, project, continuation) with the run's status and its counts of files,
  failures and steps.

### Calculation engine

- A join whose matches contradict its declared cardinality is one finding for the whole
  join: the declared cardinality, the key columns, how many rows break it and the most
  matches one row has. The rows are counted to the end, and no row is built once the join
  will be refused.
- One program may run on the complete tables for 180 seconds. The time starts with its
  first step, after the tables are read.
- A program that reaches a row, memory, work or time limit in its own steps is told so,
  with the rows read from each dataset, the rows after each finished step, and the rows in
  the inputs of the step that was running. A limit on the sources themselves is still the
  plan's and is not sent to the author.

### Dates in a table

- The preparation says, for every column with date cells, the earliest and latest date
  they write (`earliest_date`, `latest_date`).
- A filter that keeps none of its rows says so (`kept_no_rows`) with, for each column its
  predicate compares as a date or a number, the range that column holds among the rows it
  was given. The author reads it in the result it reviews, and it is part of the
  calculation's coverage.

### Actions

- An action that asks for a document outside its step's selection is told once which
  documents it may read. A second such request ends the step, as before.
- A read request the reader refused, having read nothing, stays as that call's result and
  the action may ask again once.
- A step that returns failed logs where the failure was raised (file, function and line).

### Earlier answers

- An earlier result that its turn showed the user as the answer says so in its
  description to the planner (`shown_to_the_user_as_an_answer`).
- A compose step whose prepared text is identical to one of its inputs logs that.

## Files modified

- `application/single_app/functions_orchestration_rendering.py`
- `application/single_app/functions_orchestration_output_store.py`
- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_tabular_relational.py`
- `application/single_app/functions_orchestration_native_results.py`
- `application/single_app/functions_orchestration_actions.py`
- `application/single_app/functions_orchestration_adapters.py`
- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_services.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_appinsights.py`

## Testing

- New `functional_tests/test_orchestration_run11_findings.py` (11 tests).

## Not changed, and not established

- Why a signed-in file attempt lost its claim. The reason is logged now.
- What the run-status read spends its time on. The phases are logged now.
- Which check refuses deep research's configuration. The place is logged now.
- A plan may still republish an earlier answer unchanged. Whether the planner does so
  less often once it is told the user has seen that answer is for the next run to show.
- A relative date is still read as today's date. The two test cases that say "yesterday"
  and "tonight" pass only on the day their data was written for.
- A map label planned with no input, image rate limits, classic chat web search and the
  agent cases.
- None of this is measured until the next run.
