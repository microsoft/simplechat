# OpenAPI Success Status Fix (v1.0.245)

Fixed/Implemented in version: **1.0.245**

Related configuration update: `VERSION = "1.0.245"` in `application/single_app/config.py`.

## Issue

A chat request that created a record through an OpenAPI action was reported as failed although
the record existed. The plan step ended with `action_results_missing`, and chat offered **Retry
from failed step**. Retrying could create the record a second time.

## Root cause

`OpenApiPlugin._call_api_operation` treated only HTTP 200 as a success. APIs normally answer a
create with 201, queued work with 202, and a delete or update with 204. Each of those became an
`HTTP <status>` error result and was reported with `report_plugin_invocation_failure`. A 200 with an
empty body failed too, because there was no JSON to parse.

A second gap made an uncertain write look finished. When a request timed out after it was sent, the
action returned the error as its result. The journal that stops a retried operation step from
repeating a call saved that result as a completed call, so the step's failure did not say that the
write might have been done.

## Technical details

### Files modified

- `application/single_app/semantic_kernel_plugins/openapi_plugin.py`
- `application/single_app/semantic_kernel_plugins/smart_http_plugin.py`
- `application/single_app/functions_orchestration_operations.py`
- `application/single_app/config.py`

### OpenAPI answers

| Answer | Result |
|---|---|
| 2xx with JSON, except 202 | The JSON, as the API sent it. |
| 202 | `status: "accepted"`, a message that the work is not finished, and the body in `response`. |
| 2xx with no body | `status: "completed"` and a message that there was no content. |
| 2xx with text, for POST, PUT, PATCH or DELETE | `status: "completed"` and the redacted text in `response`. |
| 2xx with text, for a read | A `JSON parse error` failure, as before. |
| Any other status | An `HTTP <status>` failure, as before. |

Every success goes through the same size limit and citation tracking.

### Writes whose answer was lost

A POST, PUT, PATCH or DELETE is reported with `error_type: "outcome_unknown"` when the request may
have reached the API and its answer did not arrive: a read timeout, a dropped connection, or a
gateway's 502 or 504. It stays a failure. The message says the operation may have been done and must
not be repeated. A request that never connected is an ordinary failure.

In an orchestration step that performs an operation, the action also tells the step's journal. The
call stays claimed, and the step ends with `operation_recovery_required`, which asks the person to
check the external service. The same plan is then not offered for retry.

### Other HTTP actions and connection tests

- **Smart HTTP** read pages only on 200 and accepted a POST only on 200, 201 or 202. It now accepts
  every 2xx status, states an empty answer, and says that a 202 is not finished.
- **Databricks, Microsoft Decision, Yamcs and Microsoft 365** already accept every 2xx status.
- **Bitbucket** only reads, and its reads answer 200.
- **Connection tests** only read. The OpenAPI test fails only on 401 and 403. The Databricks test
  needs the warehouse a 200 returns, and the Azure Maps test needs the tile.

## Validation

`functional_tests/test_openapi_success_status_outcomes.py` covers 200, 201, 202, 203, 204, 205, 207,
empty and text bodies, 4xx, the size limit, redaction, citation tracking, lost answers, a retried
operation step, and the Smart HTTP action.

| | Before | After |
|---|---|---|
| Create answered with 201 | Step fails and offers a retry | Step completes with the created record |
| Delete answered with 204 | Step fails | Step completes and says there was no content |
| Request accepted with 202 | Step fails | Step completes and says the work is not finished |
| Write times out after it was sent, in an operation step | Step fails with no results | Step says the operation may have run, and it is not repeated |

## Limitations

A plan step marked as gathering information has no journal. If an action writes during such a step
and its answer is lost, the result says that the outcome is unknown, but a retry the person confirms
can send the write again.
