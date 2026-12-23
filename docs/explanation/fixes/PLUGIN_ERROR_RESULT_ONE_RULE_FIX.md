# An Error a Plugin Returns Is a Failed Call in Every Route

Version: 1.0.329
Fixed in: 1.0.329

## Issue

When an action returned an error without reporting the call as failed, SimpleChat read the same
call two ways. A Blob Storage upload error, a Log Analytics query error and a Microsoft 365
permission error are examples.

| Route | What it read | Such an error was |
|---|---|---|
| Orchestration **action** step | The result's shape: `success: false` or an `error` key | A failed call |
| Orchestration **agent** step | The invocation record's `success` flag | A call that returned |
| Chat agent | The invocation record's `success` flag | A call that returned, shown as completed |
| Saved workflow task | The invocation record's `success` flag | A call that returned, so the task succeeded |

Only the OpenAPI and MCP actions reported their failures to the invocation logger, so only their
calls were failed in all four routes. Every other action returned its errors unreported. That
includes Blob Storage, Log Analytics, Microsoft 365, SQL, Cosmos, Databricks, Snowflake, Tableau,
Yamcs, RocksDB, Bitbucket, Microsoft Decision, charts, maps, Control Center, SimpleChat, document
search, the tabular engine and every argument refusal.

The action step's shape read also ran on a service's own data. An OpenAPI action passes a 2xx
JSON body through as the API sent it, so a body with a top-level `error` field made a call that
had answered into a failed one.

A probe through the real invocation logger, workflow count and action-step rule showed it, with
one function returning each shape:

| Result returned | Record `success` | Workflow failed calls | Action step |
|---|---|---|---|
| Blob upload error (`success: false`, `error`, `error_type`) | true | 0 | failed |
| Log Analytics `query_failed` (`error`, `error_type`) | true | 0 | failed |
| Microsoft 365 closed code (`error` only) | true | 0 | failed |
| Document search (`error`, `error_code`) | true | 0 | failed |

No saved call in runs 25 or 26 showed this case. It was found by reading the code for the
not-found fix (`NOT_FOUND_RESULT_ALL_ROUTES_FIX.md`).

## Root cause

There were two rules. The invocation logger set a record's `success` from one thing only: whether
the plugin called `report_plugin_invocation_failure` or the function raised. It never read the
result. The action step read the result's shape and ignored the record. Every other route reads
the record.

## Fix

### The plugin states it

`functions_call_outcomes.failed_result(result)` takes a plugin's error result in its own shape
and returns it typed `outcome: "failed"`. Every other field stays as it was: `error`,
`error_type`, `error_code`, `success: false` and the rest. The model and the plugins' own readers
see one more field and nothing else. It refuses a result that names no error in `error`,
`error_type` or `error_code`, and an `error` may be an object with a `code`, as Microsoft 365
file results state it.

| Where | How |
|---|---|
| Blob Storage, Databricks, Snowflake, Tableau, Yamcs, Microsoft Decision, RocksDB | The plugin's one error helper |
| `argument_refusal` (shared by SQL, MCP, Databricks, Snowflake, Tableau, Yamcs) | The constructor itself |
| OpenAPI, MCP, Log Analytics, SQL query and schema, Cosmos query, Bitbucket, charts, maps, Control Center, SimpleChat | Each error the function returns |
| Document search, the tabular engine | Each error result and error builder (the tabular engine's answers are JSON text) |
| An MCP tool's own failure (`success: false`) | `McpPlugin._report_tool_outcome`, typed `tool_failed` unless the tool gave a type |
| Microsoft 365 mail, calendar, directory and file functions | Once, as the result leaves the function (`m365_typed_result`) |
| An email or invitation held for a person field nobody gave | `functions_orchestration_person_fields` |

Microsoft 365 is typed at one boundary because every `error` it returns is one of its closed
codes, which its own functions read from the Graph reads they make inside a write. Two codes are
handled differently:

- `not_found` is left as it is. A read the service answered "not there" is an answer, and the
  action step reads that code for a read (tracker item 69 keeps it on the closed code).
- `invalid_parameters` is also given `error_type: validation`, as other plugins type a call
  refused for what it asked.

### One rule reads it

- `call_outcome(value, reported_failure=...)` is the whole rule. A call is failed when it was
  reported or typed `failed`, `not_found` when typed so, and otherwise returned. A result paired
  with server metadata (SQL, Cosmos and RocksDB return an object holding `data` and `metadata`)
  is read by its `data`.
- **The invocation logger** sets each record's `success` from it. A typed failed result is logged
  as a failure, counted as a failed action use, and gets an error message: the plugin's own
  `error`, `error_type` or `error_code`.
- **The action step** calls the same rule and keeps only what it alone knows. A "not found" is an
  answer only for a call known to have only read, and the Microsoft 365 closed codes are read for
  Microsoft 365 actions. It no longer reads `success` or `error` from a result no plugin typed,
  so a service's own data is never read as a failure.

Chat agents, saved workflows and the agent step read the record, so they follow with no rule of
their own.

### One rule for a call made good

`made_good(records, position)` decides when a later call makes good a failed one:

- The same function with the same arguments returned, or
- The same function at all returned (from 1.0.425 the same operation, for a function that runs any
  operation of its action), when the failed call was refused for what it asked
  (`invalid_argument`, `validation`, or HTTP 400 or 422). The later call is the corrected
  request.
- A write whose answer was lost (`outcome_unknown`) is never made good, because it may have
  been carried out.

Before, the action step had this rule, the agent step had only the first part, and the workflow
count had a third version: the latest result of the same function with the same arguments. The
workflow task count and the agent step now call the shared rule. This matters because many more
calls are now failed. Without it, a workflow whose agent corrected a refused query would turn
into a failed task. The constants for refused and lost calls (`REFUSED_REQUEST_ERROR_TYPES`,
`REFUSED_REQUEST_HTTP_STATUSES`, `OUTCOME_UNKNOWN_ERROR_TYPE`) moved to
`functions_call_outcomes.py`.

### The log

A typed failed result logs `[PLUGIN_FUNCTION_LOGGER] Function failed with error` and
`[PLUGIN] Plugin function failed` as a reported failure does. It logs at ERROR, or at WARNING for
a call refused for what it asked.

No message, reply text or word list is read anywhere.

## What changes for users

- **Saved workflows:** a task whose tool call returned an error that no later call made good is
  now `failed` (before, it succeeded). Workflows that have been passing with a failing tool call
  will show failed.
- **Chat:** such a call shows as **Tool call failed** in Sources and in the reasoning activity.
- **Agent step:** the call is listed in the server's note to the answer as failed, with its type
  and status.
- **Action step:** unchanged for plugin errors. A 2xx body that holds an `error` field is no
  longer a failed call.
- **Usage and logs:** action failure counts and failure log lines now include these calls.

## Files modified

- `functions_call_outcomes.py`: `failed_result`, `is_failed_result`, `call_outcome`, `made_good`,
  `is_refused_result`, the refused and lost-call constants, and `result_object` reading paired
  results
- `semantic_kernel_plugins/plugin_invocation_logger.py`: the record's flag, error text, log level
  and usage from the rule
- `functions_orchestration_actions.py`: `_function_result_outcome` and `_mark_corrected_calls`
  on the shared rule
- `functions_orchestration_adapters.py`: `_agent_calls_observation` on the shared made-good rule
- `functions_workflow_validation.py`: `failed_workflow_tool_citation_count` on the shared
  made-good rule
- `functions_argument_refusal.py`, `functions_m365_operations.py` (`m365_typed_result`),
  `functions_m365_retrieval.py`, `functions_orchestration_person_fields.py`
- `semantic_kernel_plugins/`: `azure_maps_openlayers_plugin.py`, `bitbucket_plugin.py`,
  `blob_storage_plugin.py`, `chart_plugin.py`, `control_center_plugin.py`,
  `cosmos_query_plugin.py`, `databricks_plugin.py`, `document_search_plugin.py`,
  `log_analytics_plugin.py`, `mcp_plugin.py`, `microsoft_decision_plugin.py`,
  `openapi_plugin.py`, `rocksdb_plugin.py`, `simplechat_plugin.py`, `snowflake_plugin.py`,
  `sql_query_plugin.py`, `sql_schema_plugin.py`, `tableau_plugin.py`,
  `tabular_processing_plugin.py`, `yamcs_plugin.py`
- `functional_tests/cosmos_response_boundaries.json`: the Cosmos query owner's digests, reviewed
  (its error results are now built through `failed_result`; the Cosmos calls are unchanged)

## Validation

### Before and after

The probe above, run after the change, with each shape built by the plugin's own code:

| Result returned | Record `success` | Workflow failed calls | Agent step note | Action step |
|---|---|---|---|---|
| Blob Storage, Databricks, Microsoft Decision helper | false | 1 | failed | failed |
| Argument refusal | false | 1 | failed | failed |
| Microsoft 365 closed code, mail and file | false | 1 | failed | failed |
| Tabular engine (JSON text) | false | 1 | failed | failed |
| A service's own data with `error` and `success: false` | true | 0 | none | returned (was failed) |
| A read answered not found | true | 0 | not found | not found |

### Tests

- `test_plugin_error_result_one_rule.py` (new) covers:
  - the constructor and its guards, and the rule for each shape and for paired results
  - each plugin's own error builder through the real logger, then the workflow count, the agent
    step's observation and the action step
  - a service's own data with error-like fields, and a not-found read
  - Microsoft 365 typing, and an MCP tool's own failure
  - made-good for the workflow count, the agent step and the action step
  - log levels and failed action use
- `test_plugin_error_results_typed.py`: a new code-read guard. Every error result a plugin module,
  the argument refusal or the person-field gate builds is built inside `failed_result`.
  `msgraph_plugin.py` is listed as typed at its function boundary.
- `test_not_found_result_all_routes.py`, `test_orchestration_action_call_outcomes.py`,
  `test_orchestration_run13_findings.py`: updated. An error a plugin types is failed, and a
  result no plugin typed is the service's data.
- Tests that compare a plugin's exact error result now expect `outcome: failed`:
  `test_action_argument_refusals.py`, `test_document_search_action_scope_enforcement.py`,
  `test_simplechat_agent_group_output.py`, `test_tabular_csv_selector_contract.py` and
  `test_v2_control_center_action.py`. The refusal correction an agent is given leaves
  `outcome` out (`test_agent_argument_refusal_round.py`). Two tests that run extracted plugin
  code are given the real constructor (`test_tabular_csv_selector_contract.py`,
  `test_yamcs_tls_verify.py`).
- The 208 test files that reference a changed module were run one process each before
  Development was merged in. The files above were updated for what that run found.

## Limitations

- A service whose own 2xx JSON has a top-level `outcome: "failed"` is read as a failed call,
  because the OpenAPI action passes bodies through as sent. The same holds for
  `outcome: "not_found"` with `reads_only: true`, as it has since the not-found fix.
- Smart HTTP returns prose strings, not typed results. It is read as returned in every route,
  as before.
- Findings an agent tool returns as data to ask its model again (agent scope, named action
  results, user input) are not errors and are not typed as failed.
- The tabular engine's "no grouped results were produced" answers are typed as failed calls, as
  the engine's own reader already treated them. Whether an empty aggregation should be a
  "not found" answer is left open.
- Bitbucket `branch_not_found` is an error, so it is now a failed call in every route (tracker
  item 71 decides whether a missing branch is an answer).
- The wording of a final answer is not tested here. It is checked in the next run through the app.
