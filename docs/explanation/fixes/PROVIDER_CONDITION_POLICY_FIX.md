# One Provider-Condition Policy For Every Outside Call Fix

## Header

- **Title:** One provider-condition policy for every outside call
- **Version:** 1.0.162
- **Issue:** In beta run 21 (2026-12-09, 14:38–14:41 UTC) the web search provider was over its request limit for about three minutes. Four classic chat web searches (W-02, W-03, W-08 t2, W-10) met it, and each failed:
  - Each search logged `AgentInvokeException` with no provider status, no provider code and `provider_run_read: unknown`.
  - Each tried again after a fixed 3 seconds and then 10 seconds (`WEB_SEARCH_RETRY_WAIT_SECONDS`), so all three tries fell inside the limit.
  - The reply model was given the provider's own error text and asked to say that "the web search encountered an error". The person was never told the service was busy.
  - In the same minutes, the orchestrated searches of another conversation read `provider_code: rate_limit_exceeded` from the same provider and waited a minute for it.
- **Root cause:**
  - `foundry_agent_runtime.py` kept a thread for an invocation only under delegation, capture or execution control. A search classic chat made directly had none, so `_read_latest_run(runs, None)` could not read the run that failed, and `_run_error_codes` never attached the provider's code. The Semantic Kernel SDK made a thread of its own for the search, which was never deleted.
  - Each path read and waited out a provider condition its own way:
    - classic web search: a fixed 3 s and 10 s;
    - Web IQ: one retry when the provider asked for at most 2 s, otherwise none;
    - orchestration steps: a minute for a limit;
    - model calls: the 1.0.128 wait budget;
    - an agent's own model request: no wait at all;
    - a non-streamed classic answer: no wait at all.
  - A stream that ended on a limit was recognized by searching the error text for "rate limit", "throttl" or "429".

## Technical Details

### The policy module

`functions_provider_conditions.py` is the one place that decides, from typed facts only:

1. **What the condition is.**
   - `provider_facts` keeps each fact only in its closed form: an HTTP status from 400 to 599, the provider run's own short code, the wait the provider asked for in whole seconds, and whether the call timed out or never connected.
   - `provider_facts_of(error)` reads them from an error's types and structured attributes, along its cause chain. Code that raises its own error for a provider's answer (Web IQ) states them in `provider_condition_facts`.
   - `provider_condition(facts)` returns one application-owned failure (`build_failure`):
     - a 429 or the provider's `rate_limit_exceeded` → `provider_rate_limited`;
     - any other status → `provider_http_error` with the status;
     - then `provider_timeout`, `connection_failed` and `provider_request_refused` (`invalid_prompt`);
     - anything else → `provider_failed`.
   - No error text is read, ever.
2. **Whether to wait, and how long** (`ProviderWaitBudget`):

   | Condition | Wait | How often |
   |---|---|---|
   | Request limit (429, `rate_limit_exceeded`) | The provider's Retry-After, otherwise 60 s | While the waits fit in 180 s |
   | Outage (5xx, 408) that named a wait | The provider's Retry-After | While the waits fit in 180 s |
   | Outage that named no wait | 2 s, doubling each time, up to 60 s | While the waits fit in 180 s |
   | Timeout, lost connection, unexplained failure | 1.5 s | Once |
   | Refused request (4xx other than 408/429, `invalid_prompt`) | none | never |

   A wait is never started when it would outlast the budget, or the time its caller has left (`available`).
3. **What the person is told when it gives up.** `provider_cause(service, failure)` returns this application's sentence for the service and the condition's code, for example:

   | Code | Web search |
   |---|---|
   | `provider_rate_limited` | The web search service is busy right now. Try again in a minute. |
   | `provider_outage` | The web search service is not available right now. Try again in a few minutes. |
   | `provider_timeout` | The web search service did not answer in time. Try again in a minute. |
   | `connection_failed` | The web search service could not be reached. Try again in a minute. |
   | `provider_request_refused` | The web search service would not run this request. |
   | `provider_not_configured` | The web search service is not set up for this deployment. |
   | `provider_http_error` | The web search service refused the request (HTTP 403). |
   | `provider_failed` | The web search service failed without a cause this application can name. |

`call_after_provider_wait` runs that rule around a call, with a `notice` before each wait and a `cancel_requested` probe during it. `call_after_provider_wait_with_notice` does the same for a caller that streams, and `call_after_provider_wait_async` for a caller on an event loop.

### Every outside call path

| Path | Before | Now |
|---|---|---|
| Classic chat web search (Foundry), made directly | Fixed 3 s and 10 s. No thread, so no provider code. The model was told the error text and "encountered an error". | The invocation keeps its thread, so the failed run's code is read. It waits by the policy. The searches of one turn share one budget (`TurnProviderWait`). The page is told before each wait, and a cancel ends the wait. On giving up, the reply model gets a typed `[WEB_SEARCH_UNAVAILABLE]` fact and the server appends the cause to the reply. |
| Classic chat web search (Web IQ) | One retry when the provider asked for at most 2 s | Same as Foundry. `WebIQError` states its typed facts, including Retry-After. |
| Orchestrated web search and research searches | Typed by its own copy of the rule; a 429 was `provider_http_error` | Typed by `provider_condition_of_run`; a 429 is `provider_rate_limited`, and the Retry-After reaches the step's retry |
| A step's exception from a failed provider run | `failure_from_exception`, which reads no run code | The provider run's own code types it first (`provider_run_condition_of`) |
| Step retry in place | `ProviderWaitBudget` (1.0.128) | The same class, now from the policy module |
| Planning, answer checks, streamed classic answer | `call_after_provider_wait` (1.0.128) | Unchanged callers; the loop is the policy's |
| Non-streamed classic answer | No wait; "Sorry, I encountered an error" | Waits by the policy and records each wait as a thought. A limit that outlasts it gives the administrator's rate-limit message; any other condition gives its typed cause |
| An agent's own model request (`model_tool_chat_completion`) | No wait | Waits by the policy around the request, before any output exists, so tools are never run twice. A cancel during the wait ends the turn as a cancelled agent turn |
| Foundry Responses and workflow HTTP failures | Status only inside the message | `FoundryAgentInvocationError` carries `status_code` and `retry_after_seconds` |
| Stream error: was it a limit? | Searched the error text for "rate limit", "throttl", "429" | `is_rate_limit_condition(provider_condition_of(exc))`. A model outage that outlasted the wait gives its typed cause |

### Removed

- `WEB_SEARCH_RETRY_WAIT_SECONDS` and its loop in `perform_web_search`.
- Web IQ's inner retry and `time.sleep`.
- The text checks in `is_rate_limit_error`.
- The adapter's own copy of the search failure rule (`PROVIDER_RATE_LIMIT_CODES` now lives in the policy module).
- The "inform the user that the web search encountered an error" instructions, which also passed the provider's text to the model.

### Files Modified

| File | Change |
|---|---|
| `functions_provider_conditions.py` | New: facts, condition, wait budget, wait loops, causes, `TurnProviderWait` |
| `functions_orchestration_model_failures.py` | Types a model error through the policy; its loops wrap the policy's; adds the async loop |
| `foundry_agent_runtime.py` | Every invocation keeps its own thread; typed HTTP failures (`_foundry_http_error`) |
| `route_backend_chats.py` | `perform_web_search` on the policy; turn wait budget; typed cause in the reply; non-streamed answer wait; typed limit check |
| `functions_web_search_results.py` | `web_search_unavailable_message`, `web_search_unavailable_note`, `note_web_search_unavailable` (from 1.0.414, `note_web_searches` replaces the last two) |
| `functions_web_iq.py` | No inner retry; `WebIQError` states typed facts and Retry-After |
| `model_tool_chat_completion.py` | An agent's model request waits by the policy |
| `functions_orchestration_adapters.py`, `functions_orchestration_executor.py` | Search and step failures typed by the policy |

### Testing

- New: `functional_tests/test_run21_provider_condition_policy.py`, 15 tests. It runs the real web search adapter, the shared Foundry wrapper and the pinned Semantic Kernel SDK against fake Azure operations and a virtual clock.
- Updated for the one policy: `test_web_iq_provider.py`, `test_orchestration_run12_findings.py`, `test_orchestration_single_contract_parity.py`, `test_orchestration_deep_research.py`, `test_foundry_orchestration_polling_budget.py`, `test_chat_reasoning_runtime.py`, `test_web_search_failure_handling.py`, plus the wait patches in the run 18 and run 20 wait tests, `test_orchestration_conversation_context.py` and `test_task_completeness_runtime.py`.
- The Cosmos boundary inventory digests for `route_backend_chats.py` and `foundry_agent_runtime.py` were refreshed. `chat_api`, `chat_stream_api` and `generate` changed bodies but not their SDK operations, and got a 1.0.162 review sentence. After Development (1.0.161) was merged in, these three owners also carry a merge review: the 1.0.159 and 1.0.160 changes in the same bodies add no Cosmos call either.

### Impact

- During a provider's limit, a classic chat turn with web search can now wait up to three minutes in all. The page shows a thought before each wait.
- A turn's follow-up searches share that budget, so a turn never waits more than three minutes for the search provider.
- Every Foundry invocation now creates one thread up front and deletes it at the end. Before, a direct search's SDK-made thread was left behind.

## Validation

### Run 21 replayed

The failure shape comes from the run's telemetry: the `[WEB_SEARCH] A web search failed and is being made again.` and `A web search did not return results.` records with their `sc_` fields, 14:38:31 to 14:41:13 UTC. The replay makes the provider fail every run as it did then (`status: failed`, `last_error.code: rate_limit_exceeded`, about 6 s per attempt). The same replay ran on unchanged Development (1.0.142) and on this change.

| | Before (Development 1.0.142) | After (1.0.162) |
|---|---|---|
| Error | `AgentInvokeException` | `AgentInvokeException` |
| `provider_run_error` attached | no | `{code: rate_limit_exceeded, status: failed}` |
| `provider_run_read` | `unknown`, as in telemetry | `run` |
| Runs list read | never | once, by the search's own thread |
| Threads the invocations made that were deleted | none | every one |
| Waits | 3 s, 10 s | 60 s, 60 s, 60 s |
| A limit lasting as long as run 21's (162 s) | three tries inside it, no results | returns results after the third wait |
| A limit that outlasts 180 s | — | gives up as `provider_rate_limited`: 4 attempts, 180 s waited |
| What the reply model is told | The provider's text, with "inform the user that the web search encountered an error" | `[WEB_SEARCH_UNAVAILABLE] {"cause": "provider_rate_limited", "attempts": 4, "waited_seconds": 180}` and "The web search service is busy right now. Try again in a minute." |
| What the reply carries | Whatever the model wrote | The model's reply, then: **Web search returned no results for this reply.** (from 1.0.414, a **Not checked** line under **What was checked for this answer**) The web search service is busy right now. Try again in a minute. |

The orchestrated search in the same replay reads `rate_limit_exceeded` and fails its step as `provider_rate_limited`, as it did in the run. It does not wait in place, and the step's retry waits 60 s by the same budget.

### Other paths keep their behavior

- The five planner goldens pass unchanged.
- The run 18, run 19 and run 20 wait tests pass with their waits unchanged, except one: an outage that named no wait now waits 2 s first instead of 1.5 s.
- A step that met a provider HTTP 429 is now typed `provider_rate_limited` instead of `provider_http_error` with status 429. Both were transient and both waited 60 s; the new code also keeps a Retry-After.

### Limitations

- A failure the provider ends with no code and no status is still `provider_failed`. A direct search makes it again once, after 1.5 s; before, it was made again twice, after 3 s and 10 s.
- The waits change no deployment settings. `model_call_max_retries` still sets the SDK's own retry, which runs before the policy's waits.
- Ingestion-side waits (embeddings, Document Intelligence and Video Indexer polling, text to speech) and MCP action retries are not chat or agent outside calls and keep their own loops.
