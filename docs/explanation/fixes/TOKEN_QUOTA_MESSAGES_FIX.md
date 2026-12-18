# Token Quota Messages Everywhere Fix

## Header

- **Title:** Planning, orchestrated runs and workflows say when a token quota or request limit stopped them
- **Fixed/Implemented in version:** **1.0.278**, tracked in `application/single_app/config.py`
- **Issue:**
  - From 1.0.277 chat showed the administrator's rate limit message when an API Management (APIM) token quota was used up. Planning, an orchestrated run and a workflow still ended with a general error, so the user could not tell that a limit had stopped them.
  - A workflow task that met the quota was tried again at once, and its failure was saved as terminal, so resuming the run after the quota reset failed again without a request.
  - The new interface showed the Markdown rate limit message with raw asterisks.
- **Root cause:**
  - The planner, the orchestration routes and the workflow runner raise their own errors. The model's error was kept only as the cause, and nothing read it.
  - The workflow failure policy recorded every refused model request as `model_provider_request_failed`, and a 403 as terminal.
  - The new interface's error notice rendered its message as text.

## Technical details

### One reading of the limit

`model_limit_failure(error)` in `functions_orchestration_model_failures.py` follows `__cause__` and `__context__` (never a context raised `from None`) and returns the typed failure for:

- an error carrying the gateway's token quota mark, typed `provider_quota_exceeded`;
- a model's own 429 (`RateLimitError`, `SanitizedModelEndpointError`, `GenAIMilRequestError`), typed `provider_rate_limited`. A 429 from another service, such as the database, is not one.

It never reads error text. `model_limit_stop(error, settings, stopped)` adds the message.

### One message

`build_limit_stop_message` in `functions_rate_limit.py` joins the administrator's message and a sentence: `<what stopped> because the token quota is used up.` or `... because the request limit was reached.` Workflow screens show plain text, so a workflow run uses `markdown=False`, which keeps link addresses.

### Where it is used

- **Planning:** the plan stream's resolver, selection reference and plan stages, the server-run planning worker, and plan editing. The error event carries `code`, `rate_limited` and `token_quota`.
- **Orchestrated run:** `HarnessExecution._finalize` adds the message to a failed reply when a limit ended the turn and no later attempt follows. The final event carries `token_quota`.
- **Workflow:** `workflow_policy_failure` and `workflow_task_failure` type the limit with `terminal_failure: False`. The runner stops retrying a used-up quota at once and records the task and the finished tasks on the error. `workflow_run_error_text` writes the run's `error` and `last_run_error`. A resumed run clears the earlier `error_code`.
- **Document analysis:** a window that meets a used-up quota is not tried again, the windows after it are not sent, and an analysis with no window done raises the quota error instead of an empty result.
- **Chat delivery:** the failed note names the limit and adds the message. The status route reads the run's `error_code`.
- **Chat stream:** the limit event adds `token_quota`, with when the quota resets when the gateway's 403 carried `Retry-After`. `token_quota_retry_seconds_of` keeps up to a year; it is only shown, never waited.

### New interface

`tokenAllowanceStore.ts` keeps a used-up quota per model connection in memory, from the typed fields only. `ContextUsage.tsx` shows a **Token allowance** section and a red dot on the ring. The next successful reply on the connection or the reset time clears it. `ResponseError` renders its message with `PlainMarkdown`, without images.

### Files modified

- `functions_orchestration_model_failures.py`, `functions_model_endpoint_diagnostics.py`, `functions_rate_limit.py`
- `functions_orchestration_events.py`, `functions_orchestration_execution.py`, `route_backend_orchestration.py`, `route_backend_chats.py`
- `functions_workflow_policy_errors.py`, `functions_workflow_runner.py`, `functions_document_analysis.py`
- `functions_workflow_chat_delivery.py`, `functions_workflow_chat_delivery_status.py`, `functions_workflow_chat_delivery_worker.py`
- V2: `lib/tokenAllowance.ts`, `stores/tokenAllowanceStore.ts`, `components/chat/ContextUsage.tsx`, `components/chat/MessageList.tsx`, `components/chat/Composer.tsx`, `pages/ChatPage.tsx`, `stores/chatStore.ts`, `lib/orchestration.ts`, `lib/orchestrationController.ts`, `lib/contextUsage.ts`, `lib/workflowRunStatus.ts`

## Testing

- `functional_tests/test_orchestration_token_quota_messages.py`: each planner stage, an orchestrated reply, a suppressed cause, a database 429, the reset time, and an ordinary 403.
- `functional_tests/test_workflow_token_quota_message.py`: one request then a stop, resume after the reset for list and structured workflows, the run message, and an ordinary 403.
- `functional_tests/test_v2_token_allowance_logic.mjs`: typed reading, reset time and per-connection clearing.
- `functional_tests/test_workflow_chat_delivery_contract.py` pins the two new reasons.
- `functional_tests/test_workflow_chat_delivery_status_route.py`: the status card names a quota or request limit from the run's error code and never shows the run's error text.
- `functional_tests/test_document_analysis_token_quota.py`: one refused request, no later window, the quota named; an ordinary 403 is still retried.
- `ui_tests/test_v2_token_allowance.py`: in the browser, a refused chat retry shows the formatted message and the Token allowance section, and an ordinary error adds none.

## Not covered

- A task that may have made changes before the limit (for example, an agent that called a tool) waits for a recovery decision. Its gate shows the typed reason but not the administrator's message.
- Mixed-source **Analyze** and cross-format **Compare** end with their own error when no source could be prepared, so a quota that stopped every source is reported as that error.
- How many tokens are left is not shown. It needs APIM's remaining-quota headers and is planned separately.
- The sample APIM policies have not been run against a live APIM instance.
