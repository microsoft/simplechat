# Provider Throttling And Yamcs Qualified Names Fix

**Version:** 1.0.98
**Fixed in:** 1.0.98

## Issue Description

Run 19 of the 100-case test (build 1.0.93) met a model deployment that was over its request
quota for about seven minutes, with 29 HTTP 429 responses in a row. Two turns ended without
an answer, and one Yamcs turn answered without using the names it was given:

- **FAA-11, turn 4.** An orchestration step ran a personal Document Search action and got a 429.
  Recovery was eligible but needed the person's confirmation, so the server did not retry it
  and the turn had no answer.
- **WEB-01.** Classic chat (`/api/chat/stream`) met the same limit. The SDK's own retries last
  a few seconds, so the request failed and no assistant message was saved.
- **AGT-02.** The agent named a Yamcs parameter in words. The `parameter_name_not_qualified`
  refusal listed `/Exercise/Orbit-1/battery_voltage`, but the agent answered without calling
  again.

## Root Cause

- **FAA-11.** A failed action step runs again without the person's confirmation only when its
  stored type is on `READ_ONLY_ACTION_TYPES` in `functions_action_manifest.py`. That list held
  only `yamcs`, so a Document Search step counted as one that might have changed something.
- **WEB-01.** Classic chat's answer request relied only on the SDK's short retry. Orchestration
  already waits once for the provider's Retry-After, or a minute for a limit, and then makes
  the request again (`transient_retry_wait_seconds`, `call_after_provider_wait`). Classic chat
  did not.
- **AGT-02.** `get_parameter_values` described itself only as getting the latest values. Its
  `parameters` argument had no description. The rule that names must be qualified appeared
  only in a refusal, after the first call had already failed. The refusal said where the names
  were but did not say to make the call again.

## Technical Details

### Files Modified

- `application/single_app/functions_action_manifest.py`
- `application/single_app/functions_orchestration_model_failures.py`
- `application/single_app/route_backend_chats.py`
- `application/single_app/semantic_kernel_plugins/yamcs_plugin.py`
- `functional_tests/test_run19_provider_throttling.py` (new)
- `functional_tests/test_orchestration_run13_findings.py`
- `functional_tests/test_chat_reasoning_runtime.py` (the streamed branch now waits out a limit once; the wait is replaced in the test)
- `functional_tests/test_v2_agent_model_exclusivity.py` (source check reads the new call)
- `functional_tests/test_yamcs_tls_verify.py` (its source loader now provides `Annotated`)
- `functional_tests/cosmos_response_boundaries.json`
- `application/single_app/config.py`

### Code Changes

**Document Search counts as read-only (FAA-11).**

- `DocumentSearchPlugin` has four kernel functions. Each was read for this fix:
  - `search_documents` runs a search over the person's accessible documents.
  - `retrieve_document_chunks` reads a document's stored chunks.
  - `get_document_accessibility_report` reads stored metadata and the original file.
  - `summarize_document` reads chunks and calls a model over them.
- None of them saves, sends, changes or deletes a document, record or message. The only write
  any of them can cause is the accessibility report rebuilding a missing derived Excel
  inventory into the private content-screening container, from the workbook's own bytes. That
  is a cache: nothing the person sees reads any differently.
- `DOCUMENT_SEARCH_TYPE_ALIASES` now holds the aliases `is_document_search_action` already
  accepted: `documentsearch`, `documentsearchplugin` and `search`, compared with spaces,
  underscores and hyphens removed. `READ_ONLY_ACTION_TYPES` is `yamcs` plus those aliases.
  `action_type_is_read_only` compares types the same way.
- The list's comment records what was read and why.
- The new test reads the plugin's kernel functions from its source and fails if a function is
  added, until that function has been read and the list reviewed.

**Classic chat waits out a limit once (WEB-01).**

- `functions_orchestration_model_failures.py` gains two functions:
  - `provider_wait_failure` returns the typed failure for a limit or an outage, and `None` for
    anything else. `call_after_provider_wait` now uses it too.
  - `call_after_provider_wait_with_notice` is the same rule for a caller that streams to the
    page.
- `call_after_provider_wait_with_notice` is a generator used with `yield from`:
  - It logs the failure and yields one notice with the wait in seconds.
  - It waits in slices of at most a second, stopping if the person cancels.
  - It then makes the request once more.
  - A second failure, or any other failure, is raised as it came.
- In `route_backend_chats.py`, the classic answer request (persona fit, model call and the
  existing no-images fallback) is now `create_answer_stream`, called through that helper:
  - The notice is a `generation` thought: "The model service asked to wait; trying again in N
    seconds."
  - The stream bridge's 15-second keep-alive holds the connection during the wait.
  - A cancel during the wait ends the stream as a cancel does.
  - After a second limit, the existing handler gives the rate-limit message.
- A limit with images attached is no longer treated as a failure of the image payload, so the
  no-images fallback is not used for it.
- The wait is the one orchestration uses: the provider's Retry-After up to 300 seconds, a
  minute for a limit without one, and 1.5 seconds for an outage without one. The SDK's own
  retry comes first, so the two never retry back to back.

**The Yamcs qualified-name contract comes before the first call (AGT-02).**

- `YamcsPlugin.QUALIFIED_NAME_CONTRACT` states that each parameter is named by its qualified
  name (`/SPACE/SYSTEM/Name`) or an alias written `NAMESPACE/NAME`, never in words, and that
  `list_parameters` returns the qualified names.
- The contract is added to the descriptions of `get_parameter_values`, `describe_parameter`
  and `list_parameter_history`.
- Each function's name argument now has its own description saying the same.
- The refusal now ends with "Make this call again with the qualified names of the parameters
  you need." If the list could not be read, it says to make the call again with qualified
  names, which `list_parameters` returns.
- The plugin does not match or guess names. The agent's configuration is unchanged.

## Validation

### Test Results

- `functional_tests/test_run19_provider_throttling.py` (11 tests):
  - the Document Search kernel function set, every alias read-only, and a recorded read-only
    step that needs no confirmation;
  - classic chat's wait: the provider's Retry-After, a minute without one, one notice, a second
    limit raised, a refused request not waited on, and a cancel during the wait;
  - the route calling the shared rule;
  - the Yamcs descriptions as the kernel gives them to the model, and the refusal's wording.
- `test_orchestration_run13_findings.py` now expects the aliases on the read-only list.
- The existing Yamcs, action, orchestration and chat tests that read the changed modules were
  run, one file per process.

### Before And After

| Case | Before | After |
|---|---|---|
| FAA-11 t4 | A 429 on a Document Search step waited for the person's confirmation | The step runs again without confirmation, as a Yamcs step does |
| WEB-01 | A limit longer than the SDK's retry ended the reply with no answer | The page is told it is waiting, the request is made again after the wait, and only a second limit gives the rate-limit message |
| AGT-02 | The rule for qualified names appeared only in the refusal of a first call | The rule is in the function's description and its argument's description, and the refusal says to make the call again |
