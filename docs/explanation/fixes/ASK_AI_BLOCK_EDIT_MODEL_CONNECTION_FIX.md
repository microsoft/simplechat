# Ask AI on Diagrams and Charts Uses the Chat Model Fix

Version: 1.0.40
Fixed in: 1.0.40

## Issue

Ask AI works on images, but on a Mermaid diagram or a `simplechart` chart in a chat reply it
always failed. A chart showed "The chart could not be updated" and a diagram showed "The diagram
could not be updated". This happened in personal conversations and in shared conversations.

## Root cause

- `resolve_assist_client(settings)` in `functions_block_revision_assist.py` built its own client
  from the classic single chat model settings (`gpt_model`, the classic GPT endpoint and key, or
  the APIM deployment list). It did not use the model connections that chat uses. A deployment
  that relies only on model connections may have nothing there, and in other deployments the
  classic setting could name a different model from the one the conversation uses.
- `request_block_edit` always sent `max_tokens=4000` and `temperature=0.2`. Reasoning models
  refuse both (`max_tokens` is an unsupported parameter for them, and only the default
  temperature is accepted), so the provider rejected the request.
- The provider's error was replaced by a generic `BlockAssistError`, and both routes logged only
  `[BLOCK_REVISION] Assist failed: {ex}`. The log had the generic text and no HTTP status, no
  provider error code and no word on which kind of model was used, so the failure could not be
  diagnosed from telemetry.
- The V2 client's fallback message said "diagram" for charts too.

## Technical details

### Files modified

- `application/single_app/functions_block_revision_assist.py`
  - `resolve_assist_client` is removed from this module. `resolve_assist_model(settings, *,
    user_id, model_selection=None)` binds the model through chat's own resolver,
    `resolve_orchestration_model`, with the seeds a chat request gives it: the model fields of
    the request (`model_deployment`, `model_id`, `model_endpoint_id`, `model_provider`,
    `model_scope_type`, `model_scope_id`), or no model so the resolver binds its default. A
    group model connection is authorized for that group (`active_group_ids`). The resolver
    checks that the user may use the selected model and never swaps in another one.
  - `assist_completion_parameters(capabilities)` reads only the bound model's declared
    `reasoning` capability (the catalog profile, with any administrator override already
    applied):

    | Declared `reasoning` | Parameters sent |
    |---|---|
    | `True` | `max_completion_tokens=16000` |
    | `False` | `max_tokens=4000`, `temperature=0.2` |
    | not declared | neither, so the request carries only the model and the messages |

    No deployment or model name is examined, and a refused request is not retried with other
    parameters. A reasoning model gets a larger budget because its reasoning counts against
    the same limit as the reply. `reasoning_effort` is not sent.
  - `BlockAssistError(message, code, details)` carries one of five closed codes:
    `invalid_request` and `model_unavailable` (HTTP 400), `provider_failed`,
    `reply_truncated` and `reply_unusable` (HTTP 502). `log_fields()` returns the code and the
    details for the log.
  - When the provider refuses the request, `describe_provider_failure` keeps the HTTP status,
    the provider's error code, error type and parameter name (each kept only when it is a plain
    lowercase token) and the exception's class name. The provider's message text is not kept.
    `describe_model_connection` adds the model connection's provider (for example `aoai`,
    `custom`), whether the request, the default or the classic settings chose it, and its
    declared `reasoning`. No endpoint, key, deployment name or identifier is logged.
  - A reply that stopped at the length limit (`finish_reason == "length"`) is reported as
    `reply_truncated`, instead of being parsed as a broken diagram or chart.
  - The bound model is closed after the request, as chat closes it.
- `application/single_app/route_backend_chats.py` and
  `application/single_app/route_backend_collaboration.py`
  - Both Ask AI routes pass the requesting user's id and the request's model fields to
    `request_block_edit`. In a shared conversation the model is the asking participant's own.
  - On failure each route logs a WARNING with the message id, user id, conversation id and
    `log_fields()`, and returns `{"error": <generic message>, "code": <code>}` with the code's
    HTTP status. The reader sees only the generic message, for example "The chart could not be
    updated" or "The selected model is unavailable. Choose an enabled model you can access."
- `application/single_app/functions_appinsights.py`: `modelprovider`, `modelsource`,
  `providererrortype` and `providerparam` join `LOGGER_WORKFLOW_CODE_KEYS`, so those short code
  values reach the log record. Their values are lowercase tokens and nothing else passes.
- `application/single_app/functions_image_instruction_options.py`: the classic client moved here
  as `resolve_instruction_client`, because the image rendering-options reader still uses it.
  Moving that reader to model connections needs a declared structured-output capability first,
  so it is left as it was.
- V2 client (`application/v2_ui/src/`)
  - `components/chat/Composer.tsx` and `lib/contextUsage.ts`: the composer publishes its model
    picker selection key with the selected model. Nothing is published while an agent is
    selected, as before.
  - `stores/chatStore.ts`: Ask AI on a diagram or chart sends the composer's model fields
    (`modelIdentityForSelection`), so the edit uses the model the next message would. With no
    selection the request names no model and the server uses the default. The fallback message
    now says "chart" for charts.
  - `lib/endpoints.ts` and `lib/collaboration.ts`: the request body types include the model
    fields.
- `functional_tests/cosmos_response_boundaries.json`: module digests of the owners in the two
  route modules. No owner's own code changed.
- `application/single_app/config.py`: version 1.0.40.

### What chat does differently, and why it is not copied

Chat's own completion path still chooses `max_completion_tokens` by deployment name prefixes
(`OPENAI_REASONING_MODEL_PREFIXES` and `ModelEndpointBehavior.is_openai_reasoning_model`) and
retries some refused requests with other parameters (`create_completion_with_reasoning`). Ask AI
does neither. It reads the declared capability, makes one request, and logs a refusal with the
provider's code. A model whose `reasoning` is not declared gets the minimal request, which every
supported client accepts (the Anthropic client then uses its own default output limit).

### Impact

- Ask AI edits diagrams and charts with the same model as the conversation, for reasoning and
  non-reasoning models, in personal and shared conversations.
- A model the user may not use is refused with HTTP 400 and the same message chat gives.
- A provider refusal can be diagnosed from the log record: its HTTP status, error code, error
  type, parameter and the kind of model connection.
- The catalog declares no `reasoning` for some older OpenAI models (for example gpt-4o, gpt-4.1
  and the o-series). For those, Ask AI sends no length limit and no temperature.

## Validation

- `functional_tests/test_block_assist_model_connection.py` (new)
  - A model that declares reasoning gets `max_completion_tokens` and no `max_tokens`,
    `temperature` or `reasoning_effort`, even when its deployment name looks like an older
    model. A model that declares no reasoning gets `max_tokens` and `temperature`, even when its
    name looks like a reasoning model. An undeclared capability sends neither.
  - The resolver receives the user id, the request's model fields, the group for a group
    connection and no model for the default. A model that cannot be bound is
    `model_unavailable` with HTTP 400.
  - Through both routes, a real `openai` `BadRequestError` (personal, chart) and `NotFoundError`
    (shared, diagram) reach the log record with the HTTP status, provider code, error type,
    parameter, exception type and the model connection's provider, source and reasoning. The
    response carries only the generic message and the code. The provider's message text, the
    endpoint host and the raw user id are not in the record.
  - A reply cut off at the length limit is `reply_truncated`.
- Updated: `test_block_revision_assist.py`, `test_assist_thread_submission_id.py` and
  `test_image_instruction_rendering_options.py` (the classic client's new home and its errors).
- Also run: `test_v2_chart_editor.py`, `test_v2_diagram_editor.py`, `test_v2_assist_thread.py`,
  `test_orchestration_failure_telemetry.py`, `test_message_block_revisions.py`,
  `test_context_usage_display_setting.py`, `test_orchestration_plan_reply_context_fill.py`,
  `test_chat_stream_stop_control.py`, the V2 type check and
  `scripts/check_cosmos_response_boundaries.py`.

### Before and after

| Model behind the conversation | Before | After |
|---|---|---|
| Model connection, reasoning model | Refused, "could not be updated" | Edited with `max_completion_tokens` |
| Model connection, non-reasoning model | Used the classic setting's model, or failed | Edited with `max_tokens` and `temperature` |
| Selected model the user may not use | Selection ignored; the classic setting's model was used | HTTP 400, "The selected model is unavailable..." |
| Provider refusal | Log said "Assist failed" with no detail | Log has status, code, type, parameter and connection kind |
