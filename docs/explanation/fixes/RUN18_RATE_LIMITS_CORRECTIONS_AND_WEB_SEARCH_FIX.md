# Run 18: Model Rate Limits, Repeated Answer Corrections, and Web Searches That Stay Unavailable

**Version:** 1.0.89
**Fixed in:** 1.0.89

## Issue Description

Three problems from test run 18 (findings 2, 3 and 5):

1. **A rate limit on a model call ended the turn.**
   - In FDA-11 t2, the answer step's model call got a 429. It became `model_failed` (rule `request_failed`), and the step was left `running`. Recovery then read `result_commit_unconfirmed`, and no automatic retry was offered.
   - In FDA-11 t3 and OIG-04 t2, the planner's own model call got a 429. Planning stopped with `model_request_failed`, and no run was made.
   - The 60-second wait for rate limits existed, but only for read-only steps whose failure was typed `provider_rate_limited`. A 429 on a model call never got that code.
2. **A repeated answer correction was checked again unchanged.** In USFS-03, ARMY-10, FDA-10 and TRE-10, the answer check ended on `completeness_correction_repeated`: its correction had already been given, and the answer still had the same finding. The automatic continuation retried the attempt with `retry_scope: "check"`. That checked the same answer again and returned the same findings, and the turn stopped.
3. **A web search failed with no recorded cause, and the turn ended without an answer (OWEB-02).**
   - Six web-search invocations failed as `unexpected_error`, with no HTTP status, no provider run code, no timeout and no connection error. Nothing recorded said why.
   - The search failed on all three attempts of the turn. The turn ended at the round limit with no answer, although the documents the answer was to read had been analyzed.

## Root Cause

1. `invoke_prompt` turned every SDK error into `HarnessExecutionError("model_failed")`. That is an invocation control error, so `_run_dependency_step` passed it on instead of settling the step, and the step stayed `running`. Nothing typed the failure as a rate limit, so no wait applied. The planner's two call sites had no wait at all.
2. `automatic_continuation` treated `completeness_correction_repeated` like any other answer-check failure: it retried in place. The check itself said the same answer gives the same finding, but nothing read that as "repeats on retry".
3. `describe_web_search_exception` read only the provider's code from a failed run's `last_error`. The Foundry runtime attached nothing when the latest run had no error, when no run was found, or when reading it failed. Neither server-written continuation plan covered a failed web search: both require every step that did not complete to be a compose or file step.

## Technical Details

### Files Modified

| File | Change |
|------|--------|
| `functions_orchestration_model_failures.py` (new) | `model_provider_failure(error)` types a model request's provider failure from its types and status only: `provider_rate_limited` (429), `provider_http_error` (5xx), `provider_timeout` or `connection_failed`, each with the provider's Retry-After in whole seconds when it gave one. `ModelProviderUnavailableError` carries that failure. `call_after_provider_wait(call, stage=..., sleep=None)` makes a call and, after a limit or an outage, waits once and calls again. |
| `functions_model_endpoint_diagnostics.py` | `retry_after_seconds_from_headers` reads `retry-after-ms`, then `retry-after` as seconds or an HTTP date, the way the OpenAI SDK does. It keeps a wait above 0 and up to 300 seconds. `retry_after_seconds_of` walks the cause chain. `SanitizedModelEndpointError` keeps `retry_after_seconds`. |
| `model_endpoint_clients.py` | `is_transient_model_error` also reads a `GenAIMilRequestError`'s status. |
| `functions_orchestration_schema.py` | `build_failure` keeps a transient failure's `retry_after_seconds`, and `safe_failure` passes it on. `transient_retry_wait_seconds` waits the provider's Retry-After first, then 60 seconds for a limit, then the default. `unavailable_gather_answer_plan` is described below. |
| `functions_orchestration_execution.py` | `invoke_prompt` raises `ModelProviderUnavailableError` for a provider condition that passes. Any other SDK error is still `model_failed`. The completeness check's own transient path is unchanged. |
| `functions_orchestration_executor.py` | `_run_dependency_step` settles a `ModelProviderUnavailableError` as a failed step with its typed failure. `_should_retry_transient` also admits a step whose own model request failed this way, unless its capability has external effects or an approval floor. The retry in place waits `transient_retry_wait_seconds`. |
| `functions_orchestration_planner.py` | Both planner calls (request resolution and planning) go through `call_after_provider_wait`. A second failure ends planning as before. |
| `functions_orchestration_progress.py` | `correction_repeated(step)` reads the check's own `reason_code`. `automatic_continuation` treats it like `repeats_on_retry`, so the next plan is the server's or the planner's, not the same check again. `repeated_correction_finding(step)` gives the planner the requirements the answer did not meet. A step that failed transiently on two attempts in a row, where the server has a plan that answers from what is available, continues with that plan instead of a third try. |
| `route_backend_orchestration.py` | `_step_findings` adds `repeated_correction_finding` to the failed step's finding. |
| `foundry_agent_runtime.py` | A failed invocation records `provider_run_read`: `run`, `no_run`, `not_started` or `unknown`. |
| `functions_web_search_results.py` | `describe_web_search_exception` also returns `provider_run_status`, `provider_incomplete_reason`, `provider_run_read` and `cause_types`. |
| `route_backend_chats.py` (web search record only) | `record_web_search_run` logs and stores the four new facts. |
| `functions_orchestration_registry.py` | The web search descriptor has `answer_without_when_unavailable: True`. `answer_without_when_unavailable_capability_ids()` reads it. |
| `functions_orchestration_recovery.py` | `_unavailable_gather_continuation_plan(record)` is chained into `_available_information_continuation_plan` and `recovery_projection`. This is a minimal change in a file another run 18 session owns. |
| `config.py` | Version 1.0.89. |

### Model Rate Limits

A model request that meets a rate limit, an outage, a timeout or a lost connection is not a judgment of the request. The same request may succeed a minute later. Which errors count is the endpoint's existing rule, `is_transient_model_error`. The type is chosen from the error's types and HTTP status only, never from its text.

In a step, the failure settles the step as failed with that code. The step is never left `running`, so recovery reads the attempt normally. The step then gets its one retry in place:

- It waits the provider's Retry-After, or 60 seconds for a limit, or 1.5 seconds otherwise.
- A step that acts outside the conversation, or needs the person to start it, is not run again by the server.

If the retry fails too, the attempt fails with a transient failure, and automatic continuation follows it as before.

The planner waits the same way and makes its call once more, but only where the provider said to come back later: a limit or an outage (`PROVIDER_WAIT_CODES`). A second failure ends planning as `model_request_failed`, as before. A timeout or a lost connection on a planner call still ends planning at once. The SDK's own retry already made that request again, and a planner call that timed out has used its whole time budget.

**The SDK's own retry.** OpenAI SDK 1.109.1 retries 429, 408, 409 and 5xx `model_call_max_retries` times (default 1). It honors `retry-after-ms` and `retry-after` when the wait is above 0 and at most 60 seconds; otherwise it backs off from 0.5 seconds up to 8 seconds. The server's wait comes only after the SDK's retry has failed too, so the two never retry back to back.

### Repeated Answer Corrections

The answer check reports `completeness_correction_repeated` when it returns a finding whose correction was already given. The prepared answer is unchanged, so checking it again returns the same finding. `automatic_continuation` now treats that like any step that says it repeats on retry. Where the server has a plan of its own (an answer from what is available), that follows. Otherwise the planner is asked for a revision (when plan revision is on), and is given each unmet requirement with its status and what the check found. With neither, the turn ends with `repeats`, as for other repeating steps.

Contradictions get no special case here. How a contradiction is delivered is a separate change.

### Web Search Failures

`describe_web_search_exception` now records:

- `provider_run_status`: the latest run's status;
- `provider_incomplete_reason`: its `incomplete_details.reason`;
- `provider_run_read`: whether a run was read (`run`, `no_run`, `not_started`, `unknown`);
- `cause_types`: the type names along the error's cause chain, up to six.

Each is a closed name: an identifier-shaped string, or one of a fixed set. Any other value is recorded as None. No provider text is recorded.

A provider `rate_limit_exceeded` already maps to `provider_rate_limited` in `functions_orchestration_adapters.py` (`PROVIDER_RATE_LIMIT_CODES`), so the 60-second wait applies. That was checked and not changed.

### Answering Without a Web Search That Stayed Unavailable

`unavailable_gather_answer_plan(plan, retained=..., unavailable=...)` derives a plan from the approved one alone:

- Every completed step stays exactly as it ran.
- The unavailable steps are left out.
- Each compose step that read them reads its other inputs only, with the available-information policy. Its instruction says which planned steps were not available, by their capabilities' labels, so the answer says so.

It returns None unless:

- every left-out step is of a capability marked `answer_without_when_unavailable` (web search only);
- every other step that did not complete is a compose or file step; and
- each affected compose step still reads something.

It adds no capability and no source, and it passes the same successor check as every other plan that follows a failed attempt.

The recovery hook offers this plan for a failed attempt whose unavailable steps each failed on a transient code. `automatic_continuation` takes it when the same steps failed transiently on two attempts in a row. The first failure is still retried, since the provider may answer the next time.

## Testing

`functional_tests/test_orchestration_run18_transient_waits.py` (11 tests):

- Retry-After is read as the SDK reads it, and the SDK's own retry waits the same header.
- A model request's provider failure is typed from its status: 429, 5xx, timeout. A 400 is not one.
- Through the real harness:
  - A 429 with a Retry-After of 20 on an answer step waits 20 seconds and completes on the retry.
  - A 429 that stays settles the step as failed with `provider_rate_limited`. It waits 60 seconds first. The step is not left running, and recovery is eligible.
  - The wait is injected, so no test sleeps.
- The planner waits out a 429 or a 503 once and calls again. A second 429 ends planning. A 400 and a timeout are not waited on.
- A repeated correction continues as a plan revision, or as the server's plan where there is one. The planner finding lists the unmet requirements.
- A web search failure records the run status, the incomplete reason, whether a run was read and the cause types. Values outside the closed names are dropped. `rate_limit_exceeded` maps to `provider_rate_limited`.
- The derived plan leaves the web search out, keeps the completed step unchanged, and names the left-out step. It is the same every time and passes the successor check. `recovery_projection` offers it.
- A web search unavailable on two attempts continues with the answer without it. The first failure is retried, and the round limit still applies. From 1.0.408 this also holds when the search was all the answer read, if the plan started a saved workflow (`RUN_NOW_ANSWER_WITHOUT_SEARCH_FIX.md`).

`test_orchestration_conversation_context.py` now expects a 429 on request resolution to be waited out once (two calls, the wait injected); a 401 and a 400 still make one call. `test_orchestration_document_planning_recovery.py` and `test_orchestration_planner_failure_diagnostics.py` are unchanged: a planner timeout still ends planning after one call. `test_orchestration_single_contract_parity.py` expects the four new keys from `describe_web_search_exception`. `functional_tests/test_support/orchestration_research.py` seeds the planner's new `call_after_provider_wait` import as a single call.

39 related files still pass, one pytest process per file. They cover the run 7, 8, 12, 13, 14 and 15 findings, automatic continuation, available information, completed-work answers, plan revision, the dependency runtime and recovery, model endpoints, deep research, web search providers, the answer check and the harness execution (729 tests). The five workflow-off goldens and the research selection harness pass too.

The workflow hand-off golden was recaptured through pytest. Every difference is an `error_site` line number. The Cosmos boundary inventory refreshed `module_sha256` for 65 owners in the changed modules. No owner's own boundary changed.

## Validation

| | Before | After |
|---|---|---|
| 429 on an answer step | `model_failed`; the step stays running; no retry | Failed `provider_rate_limited`; retried after Retry-After or 60 seconds |
| 429 on the planner's call | Planning stops | One wait, then one more call |
| `completeness_correction_repeated` | The same answer is checked again | A plan revision that carries the findings |
| Web search failure record | Error type and provider code only | Also the run status, incomplete reason, run read and cause types |
| Web search unavailable on every attempt | No answer at the round limit | After two attempts, the answer is written without it and says so |

Not yet measured by a test run in the deployed app.
