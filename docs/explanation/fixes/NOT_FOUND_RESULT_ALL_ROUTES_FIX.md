# A Read Answered "Not Found" Is an Answer in Every Route

Version: 1.0.316
Fixed in: 1.0.316

## Issue

A user asked for device adverse event reports for a product code that has none. The plan gave
the work to an agent (an **Ask an agent** step), and the agent searched the report service twice.
The service answered both searches with HTTP 404, which is how it says a search matched nothing.

The answer said both searches "failed to complete" and gave no trend. The right answer was that no
reports were found.

| What the answer step was given | Before |
|---|---|
| The two tool calls | Marked failed, with the text "This operation could not complete." and no result |
| A note of what the service answered | None |

1.0.249 fixed the same answer for an **action** step. The same request planned as an **agent**
step never reached that fix.

## Root cause

What a call came to was decided by a rule that only the action step used.

1. **The plugin reported a "not found" as a failed call.** The OpenAPI plugin returned any
   status other than 2xx as an error and reported the call as failed. Blob Storage, Bitbucket and
   Log Analytics returned their "not found" as an error too, though they did not report it as failed.
2. **Every other route read the failed flag.** The tool-call record of an agent step drops the
   result of a failed call and puts the fixed failure text in its place. A chat agent shows the
   call as failed. A saved workflow's task is failed when any of its tool calls failed, so a
   scheduled search with nothing to report would have been a failed run.
3. **Only the action step read the error back as "not found".** `_function_result_outcome`
   (1.0.249) read three spellings of it from error results. An agent step had no such rule and
   wrote no note of its calls.

## Fix

### The plugin states it, as a result

`functions_call_outcomes.py` is new and imports nothing of the application.
`not_found_result(message, **typed_parts)` builds the result of a read that the service answered
"not there":

```python
{"outcome": "not_found", "reads_only": True, "message": "...", "status_code": 404, "method": "GET", ...}
```

It has no `error` key: nothing failed. The plugin that made the call is the one that knows it was a
read, so only a read builds it. A write whose target is not there was not done, and stays an error.

| Plugin | Builds it when |
|---|---|
| OpenAPI | HTTP 404 or 410 to a GET or HEAD. The service's reply is passed on as it came, unread. The call is no longer reported as failed, and is logged at INFO. |
| Blob Storage | A list or read whose container or file is not there. An upload stays an error. |
| Bitbucket | The service's `not_found` (every Bitbucket operation is a GET). |
| Log Analytics | A query that ran and matched no rows. |

Microsoft 365 keeps its closed `error` code `not_found`. Its own write functions read that code
from the Graph reads they make before writing, so it can't stop being an error. Microsoft 365 never
reported those calls as failed, so chat and workflows already treated them as results.

### One rule reads it

- `call_outcome(result, reported_failure=...)` reads what a call came to from its invocation
  record: failed when the plugin reported it failed, `not_found` when the plugin typed it so,
  otherwise returned.
- The action step's `_function_result_outcome` reads the same typed field. It still checks that
  the call only read, from the action's definition. The old spellings are no longer read, and no
  plugin builds them. The Microsoft 365 closed code is read for Microsoft 365 actions only.
- `CALL_RETURNED`, `CALL_NOT_FOUND` and `CALL_FAILED` live in `functions_call_outcomes.py`, and
  `functions_orchestration_failures.py` imports them.

No message and no reply text is read anywhere.

### Every route follows

- **Ask an agent step.** The tool-call records keep the typed result (`success: true`). The step
  builds the same `action_call_outcomes` observation an action step keeps, writes the same server
  note beside the agent's reply, and records `action_call_not_found` in the turn's ledger for
  each call. A call the plugin reported failed is listed with its status and method. A failed call
  that the agent made again with the same arguments and got an answer for is not listed.
- **Chat agent mode and saved workflows.** The record says the call succeeded and keeps its
  result, so the call is not shown as failed and a workflow task is not failed for it.
- **Operation journal.** A read answered "not found" did nothing. It is not saved as the call's
  answer, so a confirmed retry reads again, as it did when the answer was an HTTP 404 error.

## Files modified

- `functions_call_outcomes.py` (new)
- `semantic_kernel_plugins/`: `openapi_plugin.py`, `blob_storage_plugin.py`, `bitbucket_plugin.py`,
  `log_analytics_plugin.py`
- `functions_orchestration_actions.py`, `functions_orchestration_adapters.py`,
  `functions_orchestration_failures.py`, `functions_orchestration_operations.py`
- `functional_tests/import_layers.json` (the new module's band)

## Validation

### The saved case

The saved turn, scrubbed, was run through the real OpenAPI plugin, plugin logger and agent step
records. Its two saved calls were made with their own arguments, and the HTTP reply was a stubbed
404. The same script was run on the code before this change and after it.

| | Before | After |
|---|---|---|
| Tool-call records | `success: false`, "This operation could not complete.", no result | `success: true`, no error, the typed result kept |
| Failed calls a workflow task would count | 2 | 0 |
| Server note given to the answer | None | Both calls, GET, with their arguments: "the service answered that what was asked for was not found (HTTP 404)" |

The records on the code before match the two records saved in the run.

### Tests

- `test_not_found_result_all_routes.py` (new): the typed result and its guards, the rule, the saved
  calls through the real plugin and logger for 404 and 410, the control (the saved records are what
  a failed call still makes), a write answered 404, the agent step's observation, note and ledger
  entries, a failed call and one the agent made good, the saved agent step through the real
  adapter, the action step's rule and the operation journal.
- `test_orchestration_action_call_outcomes.py`, `test_orchestration_action_not_found_result.py`,
  `test_plugin_error_results_typed.py`: updated to the one typed result.

## Limitations

- A 404 can also mean a wrong address. The status can't tell the two apart, so the note says only
  what the service answered to which call, as it has since 1.0.249.
- The wording of a final answer is not tested here. It is checked in the next run through the app.
- An error result that a plugin returned without reporting the call as failed was still a
  returned call in every route but the action step. From 1.0.329 every plugin types its errors
  as failed calls (`PLUGIN_ERROR_RESULT_ONE_RULE_FIX.md`).
- From 1.0.330 the tool-call list in chat shows a "not found" call as **Nothing found**, from 1.0.397
  **Searched: nothing returned**
  (`TOOL_CALL_NOTHING_FOUND_STATE.md`). Before, it showed the call as succeeded.
