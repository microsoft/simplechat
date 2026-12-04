# Findings of the Tenth Test Run

Version: 0.261.554
Fixed in: 0.261.554

## Issue

The tenth test run (4 December 2026, build 0.261.553) ran 120 cases: the 86 of the ninth run
and 34 more from the catalog. It was scored 96 passed, 20 partial and 4 failed. On the 86
repeated cases it was 65, 18 and 3, against 68, 15 and 3 the run before. It recorded 227
orchestration turns and 239 runs, of which 20 failed. It was read from Application Insights
and from the saved runs.

Most of the drop was files that were never delivered. The test session reported them as a
sign-in that had gone stale. They were not: the page's sign-in held for the whole run.

| Group | Evidence | Cause |
| --- | --- | --- |
| Database calls | 14.2 million database calls in four hours, about 1,000 a second (8.8 million in three hours the run before). One conversation document was read 702,839 times and one run document 427,014 times. The calls have no parent request, so they come from the runs' own workers | One check of a retained result authorized its producer, then every result in its lineage, and each of those read the conversation and its run again: four reads for every result. The rendering service made each check twice in a row. One small file read its run and conversation 128 times |
| Slow file renders | The median render attempt took 115 seconds (77 the run before). A 928-byte CSV took 104 seconds | The checks above, under the load of nine pages |
| "Transport unavailable" on a file | 7 file attempts; one deck was tried for two hours and cancelled at its deadline | A file's claim lasts 120 seconds. An attempt that outlived it was reported by the next worker as a timeout, which is classed as a transport fault. Nothing in the network failed |
| "Sign-in required" on a file | 4 turns lost every file (8 files); one more recovered on its next attempt | A result that names an action, the web or an agent is authorized against the signed-in session. The next attempt at a file after an interrupted one was only ever made by the scheduler, which has no session. The scheduler deferred a paused run that needs the session only when steps other than files remained |
| A new request refused | One request was refused with `turn_in_progress` seven minutes after the turn before it had failed, and no next attempt existed | The server had decided to follow the failed attempt. Preparing the next one failed once because the failed attempt's record had been written meanwhile. The decision was still read from the record, for ten minutes |
| The page left on Stop | Two pages showed Stop and "Thinking" after their run had failed, until a reload | The same decision is what tells the page that its turn goes on |
| A file step that ended before rendering | A PDF and a deck: `output_ownership_lost`, not retried | The file's record was written by someone else between the step's read and its write |
| A wrong answer | "No shelters qualify", where the run before found 25 usable beds | The program took the latest report time of each shelter and joined it back to the rows by exact text. The engine rewrote the time (`…Z` became `…+00:00`), so no row matched. The author reviewed a result in which every row had one status and accepted it |
| A calculation that could not be written | One turn failed three attempts in three minutes | The author answered every call that the program schema has no way to split a cell holding several values. The reply was read as a malformed program and returned to it until the step ended at 2 of 24 calls |
| A text-reading step given spreadsheets | One turn failed three attempts with "This operation could not complete" | A document analysis step took its sources from an earlier step's result, which held spreadsheets. The plan's check of source kinds reads only the documents a step names. The same plan was run again, and the revised plan repeated it |
| A document held back | Two Word files were not delivered | The answer check's own requirement to explain information limits was reported as conflicting with the person's instruction to leave working notes out. No rewrite could satisfy both |
| Message times | Every attempt of a turn, and the answer of a later attempt, carried the first failure's time | A next attempt inherited the time of the attempt before it |

## What changed

### Database calls

- One check of a result reads each document once. The conversation is read once and each run
  in the lineage once, whatever the number of results. Nothing is kept when the check ends,
  so the next check reads everything again: this removes repeats within a check, never a check.
- The rendering service no longer checks a result it has just opened and checked.
- A result stored in many sections is checked when its read starts, before its receipt is
  given, and between sections at most once in five seconds.
- One small file reads its run and conversation 40 times (128 before). A file whose result
  was prepared from 20 earlier results in 5 runs goes from about 2,700 reads to about 120.

### Files

- The run that owns a file step makes the next attempt at a file whose results need the
  session, with its own identity. The scheduler makes it for every other file, as before.
- The scheduler leaves a paused run that needs the session alone when only files remain,
  and does not attempt that run's files.
- An attempt whose worker stopped is reported as interrupted (`output_render_interrupted`),
  not as a transport fault. It is tried again as before.
- A file step whose file record was written meanwhile reads it again, three times at most.
  A file whose attempt another worker holds waits. A run that lost its own claim still stops.

### A turn the server stopped following

- Preparing the next attempt is tried again, three times at most, when the failed attempt
  was written meanwhile.
- When the server stops, that is recorded on the failed attempt. A new request is then
  admitted, and the page is no longer told that the turn goes on.

### Calculation engine

- A minimum or maximum with `value_type: datetime` is the cell that holds it, as the table
  writes it, so it equals that row's cell. A day (`value_type: date`) is still written one way.
- A join that pairs no row while both sides have rows says so to the author who reviews the
  result: the key columns, why the left rows had no match, and the kinds and text lengths of
  each side's key cells. No cell is repeated.

- A `split` step gives one row for each value of a cell that lists several, cut at the
  step's delimiter and trimmed. A row whose cell is empty is kept once with no value, so no
  row is dropped. The output keeps the input's columns and adds `stepid.name`. A table that
  keeps aliases, tags or codes in one cell can now be joined, filtered and counted value by
  value. It is an operation of the second program format.

### The calculation's author

- The author may reply `{"cannot_be_written": {"reason": …}}`. The reply is not handed back
  to it. It is kept as the step's last finding, which the planner is given when it revises
  the plan, and the same plan is not run again.

### A text-reading step

- A document analysis or comparison step that is given a spreadsheet, or a file it cannot
  read as text, fails with its own code and message (`narrative_sources_required`) and states
  that the same plan fails the same way, so the planner is asked for another plan and told why.

### The answer check

- The check's own requirement about how limits are described is set aside when the checker
  reports that it conflicts with the person's instruction. A claim without support and an
  obligation of the request still stop the content.

### Records

- A next attempt no longer inherits the time of the attempt before it.
- An answer that read none of the selected sources says so in one sentence. A turn that only
  confirmed something listed every selected file by name as a source it did not use.

### Logging

- A file render attempt states how many checks of its source result it made and how many a
  read in progress did not need (`result_checks`, `result_checks_paced`).
- The scheduler records each paused run it worked on, in which mode, and how the run stood
  afterwards. The request's record of continuing its own run says so (`continued_by`).
- A turn's record says whether the turn had ended when it was written (`turn_final`).

## Files modified

- `application/single_app/functions_orchestration_results.py`
- `application/single_app/functions_orchestration_rendering.py`
- `application/single_app/functions_orchestration_output_store.py`
- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_scheduler.py`
- `application/single_app/functions_orchestration_recovery.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_tabular_relational.py`
- `application/single_app/functions_tabular_transformations.py`
- `application/single_app/functions_orchestration_native_results.py`
- `application/single_app/functions_orchestration_adapters.py`
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_turn_ledger.py`
- `application/single_app/functions_appinsights.py`

## Testing

- New `functional_tests/test_orchestration_run14_findings.py` (3 tests): the reads one file
  render makes, a write conflict on a file, the scheduler's rule.
- New `functional_tests/test_orchestration_run14_turn_end.py` (4 tests).
- New `functional_tests/test_orchestration_run14_engine.py` (6 tests).
- New `functional_tests/test_orchestration_run14_answer_check.py` (2 tests).
- The planner golden fixtures were recaptured for the one changed sentence of the column rules.

## What the changes of 0.261.553 showed

- The engine's paced stop check: 139 calculation passes, median 1.6 seconds, none reached the
  time limit.
- Findings returned without detail: 3 (24 the run before).
- Plan revision: asked for 4 times and accepted 4 times. Two turns then completed. Two failed
  the same way again, for the two causes above (a calculation that could not be written, a
  text-reading step given spreadsheets).

## Not changed, and not established

- A text-reading step that is given spreadsheets is refused. Reading the documents it can
  read and reporting the others is not built.
- A data management backup started at 03:00 UTC during the run. One instance read and wrote
  its lock document about 80 times a second. That is not orchestration code and is unchanged.
- Whether the page stayed on Stop for the reason given above was not reproduced in a browser.
- One clarification form was raised on a follow-up that asked to restructure the answer
  before it. The resolver and the planner were both given that answer and both asked. Planner
  judgment; nothing was withheld from them.
- Server-started attempts are recorded with approval mode `manual`. A prepared retry has
  always been saved as the person's to start; the server starts it. Not changed.
- Four answers were read from their saved runs and nothing was changed for them:
  - An answer that would not conclude which handbook applies. The composer had both
    handbooks and the configuration record. One handbook says applicability is decided only
    by the configuration register, and the composer would not infer the mapping. The answer
    check accepted it. Model judgment.
  - A reply that held a chart and a deck and not the drain rate it was asked to work out. The
    plan declared one deliverable, the deck, and no answer in chat. The deck's content step
    passed its check on every slide. Planner judgment about what the request delivers.
  - A web answer that left out equipment and certificate requirements, and a chart built on
    projections for years that have ended. Each plan made one web search with one query and
    wrote from its three results; the second answer said itself that the results lacked
    final figures. Nothing sent a turn back to gather after its answer stated a gap. That
    is item 81 of the loop proposal. It is built in 0.261.555 behind a setting that is off
    by default: `docs/explanation/features/ORCHESTRATION_GATHER_AGAIN.md`.
- None of this is measured until the next run.
