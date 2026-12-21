# A Read Answered "Not Found" Is a Result, and a Read-Only OpenAPI Action Can Be Tried Again

Version: 1.0.249
Fixed in: 1.0.249

## Issue

In run 25 (OAGT-05) a plan read a public report service through an OpenAPI action whose one
operation is a GET. The service answered HTTP 404, its way of saying that the search matched
nothing. The turn then ended like this:

| Step | What happened |
|---|---|
| The action step | Failed with `action_results_missing` |
| The answer step | Skipped, because the step it reads had failed |
| The next attempt | None: the turn waited for a confirmation |
| The reply | Told the person to ask an admin to check the action |

The right reply was that nothing was found.

## Root cause

1. **The status was not a typed field anyone read.** The OpenAPI plugin returned
   `{"error": "HTTP 404", "status_code": 404, ...}` with no `error_type`. The action step counted
   any `error` as a failed call, and a step whose every call failed is a failed step.
2. **The failure said nothing.** The step's record held a code and a fixed message. A plan
   revision could not read which call it was or what the service replied.
3. **A GET was treated as able to act.** An action was read-only only when its type was on a
   short list (Yamcs and Document Search). An OpenAPI action never was, so its failed step
   counted as one that may have changed something, and no attempt could follow unasked.

## Fix

### Errors are typed where they are made

- An HTTP error from the OpenAPI plugin has `error_type: http_status` beside its `status_code`
  and `method`. Its other errors are `response_not_json`, `request_failed`, `operation_failed`
  and `destination_blocked`. A write whose answer was lost keeps the type 1.0.240 gave it,
  `outcome_unknown`, and the answer is told that it may or may not have been carried out.
- The Bitbucket, Cosmos DB query, SQL query, SQL schema, Log Analytics and RocksDB plugins type
  their errors too. A Log Analytics query that ran and matched no rows is `not_found`.

### One rule reads what a call came to

`_function_result_outcome` in `functions_orchestration_actions.py` answers `returned`,
`not_found` or `failed`. `not_found` is read from typed parts only, in the three ways plugins
state it:

> Since 1.0.316 the plugins state it once, as a typed result that is not an error
> (`outcome: not_found`), and every route reads that, agent steps, chat agents and saved workflows
> included. Microsoft 365 keeps its closed code. See
> [the fix for every route](NOT_FOUND_RESULT_ALL_ROUTES_FIX.md).

| Stated as | By |
|---|---|
| `error_type: http_status` with status 404 or 410 | OpenAPI |
| `error_type: not_found` | Blob Storage, Bitbucket, Log Analytics |
| `error: not_found` | Microsoft 365, whose `error` value is a closed code |

It applies to reads only. A write whose target is not there was not done, so it is a failed call
whatever the status, and the steps that depend on it do not run. Whether a call only read is
itself a typed fact:

| Stated by | For |
|---|---|
| The HTTP `method`: GET or HEAD | OpenAPI |
| `reads_only: true`, written where the plugin's read found nothing | Blob Storage (list and read), Bitbucket, Log Analytics |
| The functions Microsoft 365 names as writes (`M365_WRITE_FUNCTIONS`) | Microsoft 365 |

A call that states nothing is taken as able to write. That covers every SimpleChat function, a Blob
Storage upload, and Microsoft Decision, where a 404 means the configured address is wrong.

Any other error is a failed call. No message and no reply text is read. Microsoft 365 steps
already completed when an item was not there; they keep their own rule for refusals.

- A step whose calls returned no data fails, unless a read found nothing and no write failed. That one
  completes.
- The completed step carries a typed observation, `action_call_outcomes`: each call that returned
  no data, with its function, arguments, status and method. The answer step is given the same
  facts as a note the server writes beside the action's findings.
- A failed step keeps the same observation, so a plan revision reads the status and the call.
- When no call returned data, no chart is asked for.

### Read-only comes from the action's definition

`action_is_read_only` in `functions_action_manifest.py` reads the action's stored record. The
listed types are read-only as before. An OpenAPI action is read-only when every operation in its
stored specification is GET or HEAD. An operation the action does not enable still counts, and a
specification that is missing, empty or stored elsewhere says nothing, so the action is treated as
able to act.

It is decided in `invoke_action`, from the record the plugin is loaded from. The action catalog
does not hold the specification, and it was left as it is: the catalog is part of what a saved run
is bound to, so a new field would have stopped waiting runs from resuming after an upgrade.

## Files modified

- `functions_orchestration_actions.py`, `functions_orchestration_adapters.py`,
  `functions_orchestration_executor.py`, `functions_orchestration_failures.py`
- `functions_action_manifest.py`
- `semantic_kernel_plugins/`: `openapi_plugin.py`, `bitbucket_plugin.py`, `cosmos_query_plugin.py`,
  `sql_query_plugin.py`, `sql_schema_plugin.py`, `log_analytics_plugin.py`, `rocksdb_plugin.py`

## Validation

`test_orchestration_action_not_found_result.py` runs the saved turn's plan, scrubbed, through the
real plugin, action loop, adapter, executor, result retention, composition and recovery. Only the
HTTP reply and the models' replies are stand-ins.

| Service replies | Before | After |
|---|---|---|
| 404 or 410 to a read | Step failed, answer skipped, confirmation asked | Step completes, the answer is told nothing was found |
| 404 or 410 to a write | Step failed with no detail | Step fails with the status and method in its observation; the answer step does not run |
| 400, 429, 500, 503 | Step failed with no detail, confirmation asked | Step fails with the status in its observation; the next attempt follows without confirmation |
| 500, from an action that also has a POST | Confirmation asked | Confirmation asked |

- `test_orchestration_action_call_outcomes.py`: the rule, the observation's bounds, and read-only
  by definition.
- `test_plugin_error_results_typed.py`: reads every plugin module as code and fails on an error
  result with no type.

## Limitations

- A 404 can also mean a wrong address. The status cannot tell the two apart, so the note says only
  what the service answered to which call.
- GET and HEAD are taken to read, as HTTP defines them. A service that changes something on a GET
  would be called again without confirmation.
- A step that stops before its action's record is read is not marked read-only. No function ran.

- A step that has data from one call and a failed write beside it still completes, as it did before.
- A Microsoft 365 step completes when its calls returned errors, as it did before. A write that Graph
  itself answered with an error stops the step through the operation journal.

## Follow-ups

- **Modules whose errors are not yet typed this way**, named in the test with the reason:
  `msgraph_plugin.py` (its `error` value is itself the closed code), `document_search_plugin.py`
  and `tabular_processing_plugin.py` (both typed by `error_code`).
- **Wrapped results.** The SQL, Cosmos DB and RocksDB plugins return their result inside an object,
  which the action step does not look into. An error there is typed but still counts as returned
  data, as before this change. Reading it would make such steps fail, which needs its own decision.
- **The failure text.** `action_results_missing` tells the person to ask an admin, also when the
  service stated a status. A failure that states the service's status should not say that.
