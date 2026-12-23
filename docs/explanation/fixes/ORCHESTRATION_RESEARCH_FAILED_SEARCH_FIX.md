# A Research Step Keeps What Its Other Searches Returned

Version: 1.0.23
Fixed in: 1.0.19
Known limit removed in: 1.0.23

## Issue

This is item 92 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](../features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md).

A research step runs several web searches. When one of them failed, the whole step ended, and
the other searches' results were lost. In the eleventh test run (0.261.555), one research step
ended this way twice, each time on one failed search among several.

Version 1.0.2 made the step report what the provider said about the failed search. Two things
were still missing:

- keeping what the other searches returned;
- reporting the failed search by its position.

## Root Cause

`perform_research_web_searches` (in `route_backend_chats.py`) called
`invocation_capture.refuse()` after any failed search. That call raises, so the first failed
search ended the step, whatever the other searches had returned.

## What Changed

### The search loop

- A failed search calls `invocation_capture.require_valid()` instead. A denial or a
  cancellation that the capture recorded still ends the step.
- The one refusal left comes before any search runs, and it is unchanged: when the Web IQ
  discovery types exceed the configured search budget (`query_budget_too_small`), nothing is
  searched and the capture is refused.
- A failed search's result carries what the provider reported for that search's own run, as
  codes only: `status`, `provider_status`, `provider_code`, `provider_timeout`,
  `provider_connection` and `error_type`. It never carries the provider's text. Before, the
  failure was given the latest run, which could be an earlier search's.

### The research step (`run_deep_research`)

Each failed search is classified as before (`_web_search_failure`). Then:

- **Some searches returned notes or citations.** The step goes on to source review with what
  they returned. Its result carries:
  - an observation, `research_search_failed`, with each failed search's position, its code
    (such as `provider_rate_limited`), the provider's code and the provider's HTTP status;
  - one note per failed search: "Research search N of M returned no results: ... What that
    search would have found is missing from this research." The text after the colon is the
    server's own message for the failure's code. The answer and its check read this note.
- **No search returned anything usable.** The step fails, as before. Its summary says how many
  searches completed. Its failure is chosen as follows:
  - If any failed search's failure is transient, the one that waits longest is chosen. A rate
    limit waits 60 seconds, so the step is tried again after the limit has passed.
  - Otherwise, the first failed search's failure is chosen.

### Records

- `functions_orchestration_executor._step_record` saves the observation on the saved step. It
  stays on the server: `public_step_record` does not name it.
- `[ORCHESTRATION_ADAPTERS] A research search was not completed.` ("returned no results" before 1.0.405) is logged as a warning,
  once per failed search. Its fields are `search_position`, `search_count`, `failure_code`,
  `provider_code`, `provider_status` and `step_kept_results`.
- Where the turn ledger is on, one observation is added to it: `research_search_failed`, with
  the first failed search's code, the number of failed searches, and whether the step kept the
  other searches' results.

No query, provider text or result content is logged. A provider code that is not a code is
dropped.

### Files Modified

| File | Change |
| --- | --- |
| `functions_orchestration_adapters.py` | Keeps the results; the observation, notes, records and choice of failure |
| `route_backend_chats.py` | `perform_research_web_searches` no longer ends the step on one failed search, and carries the failed search's own run codes |
| `functions_orchestration_executor.py` | Saves the observation on the step |

## Known Limit (Removed in 1.0.23)

In 1.0.19, the last search a step started could fail after the agent's definition was read but
before its run was created, for example a 429 or a timeout while creating the thread, the
message or the run. The step's web configuration was then left unattested, and the results the
step kept were refused when they were committed (`result_unavailable`, with
`external_configuration_capture_required`). Before 1.0.19, the same case ended the step with a
transient failure, and the step was tried again.

What now happens (1.0.23, see
[ORCHESTRATION_RESEARCH_INVOCATION_CLOSE_FIX.md](ORCHESTRATION_RESEARCH_INVOCATION_CLOSE_FIX.md)):

- Each search the step starts opens an invocation with its definition record, and one record
  closes it: its run, or `not_started` where the provider's state proves that no run exists.
  A definition no longer withdraws what the step's earlier runs verified.
- A search whose thread or message failed sent no create, so it closes as `not_started`.
- A search whose create failed reads its own thread's latest run:
  - A run found there closes the invocation and is cancelled.
  - With no run, `not_started` closes it only when the service answered every attempt of the
    create.
- When every invocation is closed, the results the step kept are committed, with the failed
  search as an observation.
- An invocation that nothing closed, because the create was never answered or the thread could
  not be read, refuses the commit with `external_configuration_invocation_unresolved`. The
  step then fails as `provider_outcome_unknown`, which is transient, and is tried again once.

How to find it in a test run:

- `[FOUNDRY_AGENT] A failed invocation was checked for a run.`, with `outcome` `run`,
  `not_started`, `open` or `refused`.
- For an open one, `A dependency-bound step could not complete.` follows for the same step, with
  `failure_code=provider_outcome_unknown` and
  `authority_reason=external_configuration_invocation_unresolved`.

## Validation

| Test | What it covers |
| --- | --- |
| `test_orchestration_deep_research.py` | A failed search keeps the other searches' results and is reported by position, with the ledger observation and the log fields. When every search failed, the step fails as before. A limit is preferred so the step is tried again after it. A 429 and refused requests are classified. No private text appears. |
| `test_orchestration_research_search_failures.py` | The log fields reach telemetry as values. A provider code that is not a code is dropped. |
| `test_orchestration_run15_findings.py` | The search loop's source: `require_valid` on a failed search, and the run codes it carries |

| | Before | After |
| --- | --- | --- |
| One of three searches fails | The step fails; the two good searches are lost | The step goes on with the two, and reports search N of 3 by its code |
| All three fail on a rate limit | The step fails on the first search's failure | The step fails on the failure with the longest wait (60 seconds) |
| The last search fails before its run exists | The step fails on a transient failure and is tried again | 1.0.19: the step's results are refused when committed. 1.0.23: the search closes with a record, and the results commit; if nothing proves what became of the search, the step is tried again (above) |

Not measured: none of this has run in the deployed application.
