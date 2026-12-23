# What Was Searched Is Recorded, and "Nothing Found" Needs a Search

Version: 1.0.425
Fixed in: 1.0.425

## Issue

Two saved workflow tasks of run 27 (2026-12-22) ended with an answer nobody could judge.

| Task | What happened | What the person was told |
|---|---|---|
| A weekday search for new notices (WF-09) | The web search returned no source | "No updates were found.", with nothing to say whether the search had worked |
| A weekly count of reports (WF-07) | The service answered both queries with HTTP 404 | "0" and "0", with nothing about how current the service's data is |

A search that worked and returned nothing, a search that failed and a search that was never made
could all reach the answer as the same empty result. The answer check then accepted "nothing was
found" in every case, because no piece of evidence said otherwise.

## Root cause

1. **No record of what a request came to.** Tool calls had a typed outcome from 1.0.316. Web
   searches, page reads, research steps and document searches had none: each kept its own list,
   status or sentence.
2. **An absence held by default.** The claim check asks whether a piece supports or contradicts a
   statement. For "it was not found", silence is the expected reply, so the statement held even
   when nothing had been searched.
3. **The reply said nothing about it.** Only a classic chat search that failed was noted, with
   "Web search returned no results", which is also what a search that worked can say.

## Fix

### One record for every request

`functions_call_outcomes.request_record` states one search, page read or call:

| Field | Meaning |
|---|---|
| `outcome` | `returned`, `not_found`, `not_asked` or `failed` |
| `returned_count` | How many items came back, or null when the result does not state it |
| `code`, `provider_signal`, `message` | Why it failed or was not made: closed codes, and the application's own sentence |
| `request`, `request_sha256` | What was asked, bounded, and the digest of all of it |
| `as_of` | How current the data is: `source_stated`, `retrieved_at` or `unknown` |

A read that returned a list with no items is `not_found`. `request_coverage` sums up a step's
records. It is `returned` when any request returned something, then `not_found`, then `failed`,
then `not_asked`.

| Producer | What it records |
|---|---|
| Web search | One record for each query, or for each result kind with Web IQ. No citation is `not_found` |
| Read links | One record for each address. No address is `not_asked` |
| Deep research | One record for each search, and one for the pages read |
| Workspace document search | One record, with the number of passages |
| Action and agent steps | One record for each tool call |
| Classic chat | The same records for its searches and reviewed pages |

The record is kept with the step's result (`request_coverage`), so it survives a checkpoint, a
retry and reuse. A gather step that failed or was skipped without stating one gets its record from
the executor. It stays on the server: `public_step_record` does not name it.

### The absence rule

The check is given what each result the answer was to use came to. When the answer says something was not found and
every one of those results is `not_asked` or `failed`, the statement is a finding,
`absence_not_checked`. The answer step gets it back with the inputs that were not checked.

- It is a finding, delivered with its note. It never fails a turn or starts an attempt by itself.
- One result that was read is enough for the rule not to apply. "The file has no such column" over
  a table that was read still holds, also when an optional search beside it failed.
- An absence that a piece states, or that only the person can fill, holds as before.
- The rule reads the labels and the typed records, never the words. No prompt names it to the model
  that checks, and the model's part is the same with or without it.

### What the reply says

The server writes the lines under the answer, with no model:

```text
What was checked for this answer:
- Searched: nothing returned. Web search "new notices". The source did not say how current its data is.
- Not checked. Web search "older notices". The web search service is busy right now.
- Read links "https://example.test/notice". The source dates its data 2026-12-20.
```

At most eight lines are written, and the last one counts the rest. A request that returned data
and states no date adds no line.

| Before | After |
|---|---|
| "Nothing found" on a tool call | "Searched: nothing returned" |
| "Web search returned no results for this reply." | "Not checked: the web search for this reply was not completed." |

A date is shown only when the source states it: a page's own published metadata, or the date Web IQ
gives. A date read from an address or from the page's text is not used.

### Saved workflow tasks

A task's work is done by a chat run of its own, by an agent or by a model. Before, the task's
check was given the tool calls alone, so it never saw that run's searches.

- `workflow_chat_result` hands over what the chat run's answer was to read and what each came to
  (`answer_inputs`). An agent task's calls and the links a task reads are recorded the same way.
- They are kept with the task's result, and `_check_workflow_completeness` applies the absence rule
  to them. Anything else the task was given counts as read: earlier tasks' results, reference
  sources and saved analyses.
- The lines are written with the task's other notes in the workflow's reply. The chat run of a task
  leaves them out, so the task's output stays the answer alone.
- A task's report names the gaps its answer states (`gap_kinds`), as a chat's does with Gather
  Again on. No setting is added, and nothing gathers again in a workflow because of it.
- A task's failed calls are counted from each call's recorded outcome, and a later answer of "not
  found" to the same request makes a failed call good, on every route.

## Files

| File | Change |
|---|---|
| `functions_call_outcomes.py` | The record, the summary, the inputs an answer reads, the lines |
| `functions_web_search_results.py`, `functions_chat_web_search.py`, `functions_provider_conditions.py`, `functions_source_review.py` | Records of searches and pages, provider signals, a page's stated date |
| `functions_orchestration_adapters.py`, `functions_orchestration_actions.py` | Each producer's record |
| `functions_orchestration_executor.py`, `functions_orchestration_result_runtime.py` | The record on the step and with the kept result |
| `functions_claim_check.py`, `functions_task_completeness.py`, `functions_orchestration_composition.py`, `functions_answer_gathering.py` | The absence rule |
| `functions_answer_delivery.py`, `functions_orchestration_execution.py`, `route_backend_chats.py` | The lines under the answer |
| `functions_workflow_chat_execution.py`, `functions_workflow_runner.py`, `functions_workflow_results.py`, `functions_workflow_validation.py`, `functions_workflow_answer_check.py` | The workflow side |
| `tool-call-outcome.js`, `toolCallOutcome.ts` | The label |

## Validation

`test_request_coverage_absence_rule.py` is built from the two saved tasks, with names and
identifiers replaced.

| Case | Before | After |
|---|---|---|
| WF-09, the search returned nothing | The answer held, no line | The answer holds. "Searched: nothing returned" |
| WF-09, the search failed or was off | The answer held, no line | `absence_not_checked`, delivered with its note |
| WF-07, two reads answered 404 | No line | Two lines: nothing returned, and no date stated |
| "The dataset schema does not include those fields" (two answers of the same run) | Held | Held, also beside a failed search |

`test_orchestration_action_not_found_result.py` runs the WF-07 plan through the real action, executor
and result store.

`test_workflow_request_coverage.py` puts the same two cases through a workflow task: its chat run's
result, its saved result, its check and the reply.

## Limits

- A chat run's other notes are still part of the reply its workflow task receives.
- An agent step's record counts every tool call. One that only read the clock counts as returned,
  so the absence rule does not apply to that step.
- Text the person pasted beside a failed search is not counted as a source that was read.
- When a service delays its data and does not say so, the line says only that no date was stated.
- A list with no items inside a larger object is not counted, so that call is `returned`.
- The check version is unchanged: the replies the check keeps mean what they did, and the rule is
  applied when they are read.
