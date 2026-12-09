# One Provider Wait Budget For Every Model Call Fix

## Header

- **Title:** One provider wait budget for every model call
- **Version:** 1.0.128
- **Issue:** In beta run 20, one burst of provider rate limits (HTTP 429) over about two minutes lost work in three ways:
  - A turn was never planned. The planner's model call met a 429, waited the provider's Retry-After once, met a second 429 and ended planning as `model_request_failed`. No run was created, so nothing tried again, and the turn had no answer.
  - An answer check ended as unavailable. A claim check call (`completeness_claim_labels`) met a 429 and the check stopped as `completeness_unavailable` at once.
  - An automatic next attempt showed "This operation could not complete." (see "The `step_failed` in the same burst" below).
- **Root cause:** Every model call waited for the provider at most once. `call_after_provider_wait` and `call_after_provider_wait_with_notice` waited once and made the call once more. A step's retry in place ran once. The answer check's model calls did not wait at all. A limit that outlasted one wait was lost wherever it happened.

## Technical Details

### The policy

`ProviderWaitBudget` in `functions_orchestration_model_failures.py` is the one wait policy for every model call:

- The failure is typed as before: from the error's types and structured status only (`is_transient_model_error`, `model_provider_failure`), never from its text.
- Where the provider said to come back later (a limit or an outage, `PROVIDER_WAIT_CODES`), the call waits what the provider asked (Retry-After), or a minute for a limit without one. It then makes the call again, as often as the waits fit in the budget.
- A wait that would not fit in the budget is not started, and the failure is the caller's as it came. A wait longer than the time a step has left is not started either. The budget reports that the time left ended it (`outlasts_available`), and the executor ends the step at once with the deadline that left no room: `step_timeout` or `run_timeout`, as before 1.0.128, when the step sat out the time it had left.
- A timeout or a lost connection is made again at most once, after the short wait. The SDK's own retry already made that request again at once. The two helpers raise it at once, as before.
- A failure the provider judged, such as a 400, a refusal or an authorization failure, is never made again.
- `provider_wait_failure` also reads a failure already typed as `ModelProviderUnavailableError`, and the cause of an error a caller raised from it. The answer check sees its model errors that way.

### The budget: 180 seconds per call site

`PROVIDER_WAIT_BUDGET_SECONDS = 180`:

- Azure OpenAI counts request and token limits per minute, so three minutes outlasts three of its windows. That is three waits of the minute a limit asks without a Retry-After, or more of the shorter waits a Retry-After names.
- Run 20's burst lasted about two minutes (17:22–17:24 UTC), so every call that met it would have finished within the budget.
- A longer budget would leave the person looking at a waiting notice for longer than a limit usually lasts, and would use most of a step's own time budget.

Each call site has its own budget: a planner call, a step, one model call of the answer check, and classic chat's answer request.

### Where it applies

| Call site | How it waits | Waiting notice | Cancellation |
|---|---|---|---|
| Planning: request resolution and the planner call | `call_after_provider_wait` with `notice` and `cancel_requested` | A planning thought in the plan stream: "The model service asked to wait; trying again in N seconds." | The planning fence (`_require_planning_owner`), read at most every 5 seconds during a wait. A cancelled attempt ends planning as `planning_cancelled`. |
| A step's own model request, and a read-only step's transient failure | The executor's retry in place, looped under `ProviderWaitBudget`, bounded by `execution_control.remaining_seconds()` | The step's running summary "Retrying after a temporary service error." | The step's own probe (`step_cancel`): a cancel, the step's time budget or the run's deadline. |
| The answer check and its corrections (`check_and_correct`) | `call_after_provider_wait` around each model call | none of its own; the step stays running | The step's `cancel_requested`, given by both executor check sites. A stop raises `ProviderWaitStopped`, an `OrchestrationExecutionStopped` the executor settles with its own reason. |
| Classic chat's answer | `call_after_provider_wait_with_notice` | A generation thought, as before | The stream's cancel, as before |

### Planning a throttled turn: wait inside the plan stream

There were two designs for a planning failure caused by a provider condition:

- give the turn the automatic next attempt a failed run gets; or
- retry planning inside the plan stream, within the budget, with the waiting notice.

This fix takes the second, for three reasons:

- A planning failure creates no run, so there is no attempt for the automatic continuation to follow. Adding one would make a second path for the same condition.
- The plan stream is already open, and its worker already owns the planning claim, its heartbeat and the cancellation fence. Waiting there keeps the turn's saved question, its ledger and its claim exactly as they are.
- The person sees why the turn is slow, and a cancel stops it at once.

`_stream_planning` puts `provider_wait_notice` and `provider_wait_cancelled` on the planning holder. The plan route passes both to `resolve_conversation_request` and `plan_request`. Callers that plan outside the stream use the same budget without a notice: plan editing, and planning for a saved workflow.

### The `step_failed` in the same burst (OWEB-09, a2)

The task asked why the failed step was reported as generic `step_failed` instead of a provider code. Telemetry shows the failure was not a provider condition:

- The `document_analyze` step failed at 17:21:51 with `AnalysisWorkUnitConflictError` (`analysis_work_missing`). `prepare_analysis_attempt` → `_link_analysis_parent` → `_analysis_guard` found no lifecycle record for the earlier attempt this attempt resumed from.
- The 429 at 17:22:07 belonged to the `web_search` step. That step was typed `provider_rate_limited`, waited 60 seconds, retried, and completed at 17:23:24.

So the provider failure was already reported as one. The generic message came from the analysis attempt's lineage, which is a separate defect, left for a follow-up.

### Files modified

- `application/single_app/functions_orchestration_model_failures.py`: `ProviderWaitBudget`, `PROVIDER_WAIT_BUDGET_SECONDS`, `ProviderWaitStopped`. Both helpers now loop under the budget, and `provider_wait_failure` reads typed failures and causes.
- `application/single_app/functions_orchestration_executor.py`: the retry in place loops under `ProviderWaitBudget`, bounded by the time the step has left, and logs which wait of the budget it is.
- `application/single_app/functions_orchestration_planner.py`: `plan_request` and `resolve_conversation_request` take `provider_wait_notice` and `provider_wait_cancelled`.
- `application/single_app/route_backend_orchestration.py`: the plan stream gives planning its waiting notice and the planning fence as its cancellation.
- `application/single_app/functions_task_completeness.py`: every check and correction model call waits under the policy, and `cancel_requested` stops the wait.
- `application/single_app/functions_orchestration_composition.py`: both check sites pass the step's cancellation.
- `application/single_app/route_backend_chats.py`: comment only.
- `application/single_app/config.py`: version 1.0.128.

### Telemetry

The `[ORCHESTRATION_MODEL] A model request met a provider condition that passes.` record and the executor's `Retrying a read-only step after a transient failure.` record carry these fields:

- `wait_seconds`: empty when no further wait fits
- `wait_number`
- `wait_spent_seconds`
- `wait_budget_seconds`

## Validation

- `functional_tests/test_orchestration_run20_provider_wait_budget.py` (new):
  - The budget holds three waits of a minute, or the waits the provider asked.
  - A limit twice, then success, returns, with a notice before each wait.
  - The budget is honoured, and the last failure is raised as it came.
  - A 400 and a timeout are not waited on.
  - A cancellation during a wait stops it: through `ProviderWaitStopped`, through a probe's own stop, and through the streamed sentinel.
  - Planning that met a limit twice still plans and tells each wait. Planning stops when the planning fence says the person cancelled.
  - A step's model request waits under the budget, and a cancelled step wait makes no further request.
  - The answer check's calls wait under the budget, and a check that met two limits completes.
  - A step wait the time left cannot hold is not started, and the step ends with `step_timeout`.
- `functional_tests/test_orchestration_run18_transient_waits.py`, `functional_tests/test_run19_provider_throttling.py` and `functional_tests/test_orchestration_conversation_context.py`: updated from "waits once" to "waits while the budget holds".
- `functional_tests/test_task_completeness_runtime.py`: a context-only check that meets a limit now waits. A limit that outlasts the budget still skips the check and delivers the retained draft. A limit that clears lets the check run.
- `functional_tests/test_foundry_orchestration_polling_budget.py`: unchanged. A retry whose wait would outlive the step or the run still ends with `step_timeout` or `run_timeout`.
- **Before:** one 429 after the provider's one wait ended planning with no run. A 429 on a claim check call ended the check as unavailable.
- **After:** both wait the provider's Retry-After, again and again for up to three minutes, then continue.
