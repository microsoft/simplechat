# Rate Limit Response Message

## Overview

SimpleChat returns HTTP 429 from several unrelated places. Before this feature each of those places carried its own hard-coded string, so a throttled user got a different, and usually unhelpful, explanation depending on which surface they happened to hit. In chat the situation was worse: an exhausted 429 never became a real 429 at all, and the user saw the generic streaming failure message instead.

This feature introduces a single admin-configurable, Markdown-capable message that is resolved from one place and used by every 429 the application returns.

**Version implemented:** 0.261.001

**Related issue:** [#1354](https://github.com/microsoft/simplechat/issues/1354)

**Dependencies:** none beyond what the application already ships. Markdown rendering reuses `markdown2` and `bleach` on the server, and the locally vendored `marked` and `DOMPurify` in the browser.

## Why it exists

The driver is deployments that front their model endpoints with Azure API Management. Throttling there is a deliberate capacity decision, not a fault. SimpleChat already retries 429s with backoff, which absorbs the transient cases, but retries eventually run out. At that point the user needs to be told that throttling is what happened, roughly how long to wait, and who to contact for more capacity. None of that is knowledge the application has; it belongs to the admin.

## Technical specifications

### Settings

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `enable_custom_rate_limit_message` | boolean | `False` | When off, the built-in default message is used. |
| `rate_limit_message` | string (Markdown) | Built-in default | The message shown to a throttled user. |

Both keys are non-sensitive and pass through `sanitize_settings_for_user()` unchanged.

### Resolution

`functions_rate_limit.py` is a leaf module with no imports, which lets any surface depend on it without risking a circular import.

| Function | Purpose |
| --- | --- |
| `normalize_rate_limit_message(value)` | Normalizes line endings, trims, bounds to 3000 characters, and substitutes the default when blank. |
| `build_rate_limit_message(settings)` | Returns the message to display, honoring the toggle. |
| `build_rate_limit_error_payload(settings, **extra)` | Returns the JSON body, including `rate_limited: true`. |
| `build_limit_stop_message(settings, code, stopped, *, extra='', markdown=True)` | From 1.0.278. The message, then a sentence on what stopped and which limit stopped it. `markdown=False` gives one plain line for a workflow run. |
| `plain_limit_text(message)` | From 1.0.278. A Markdown message as one plain line; a link keeps its address. |

`functions_settings.get_rate_limit_message(settings=None)` wraps the resolver and looks settings up when a caller does not already hold them.

The message is always returned as raw Markdown. Rendering is left to the caller because the surfaces differ: the chat client parses it with `marked`, while server-rendered pages use the existing Jinja `markdown` filter.

### Fallback behavior

A throttled user never receives an empty response. The built-in default is used when the toggle is off, when the stored message is blank or whitespace, and when settings cannot be read as a dictionary.

### Surfaces

| Surface | File | Behavior |
| --- | --- | --- |
| Chat streaming | `route_backend_chats.py` | An exhausted throttle is classified by `is_rate_limit_error()` and emitted as a stream error carrying `rate_limited: true` and `status_code: 429`. The persisted message metadata records `error: 'rate_limited'`. |
| Chat image generation | `route_backend_chats.py` | Returns 429 with the message and `rate_limited: true`. |
| Text to speech | `route_backend_tts.py` | Returns the shared payload once retries are exhausted. |
| Swagger specification | `swagger_wrapper.py` | `swagger.json` and `swagger.yaml` return the shared payload with `retry_after` set from the cache's rate-limit window. |
| Inbound MCP | `route_inbound_mcp.py` | JSON-RPC error `-32029` carries the message in the human-readable `message` field while `data` keeps the structured limit, window, and reset values so clients can still back off. |
| Anything else | `app.py` | An `@app.errorhandler(429)` covers `abort(429)` and any 429 raised inside the stack. |

### Content negotiation

The global handler returns JSON when the request path starts with `/api/` or `/external/`, when `X-Requested-With` is `XMLHttpRequest`, or when the client accepts JSON but not HTML. Otherwise it renders `templates/errors/429.html`, or `templates/modern/errors/429.html` in the modern interface (see [V2_MODERN_STANDALONE_PAGES.md](V2_MODERN_STANDALONE_PAGES.md); the modern page is inactive until the interface selector exists). If that render fails the handler falls back to the raw Markdown as `text/plain`, so the message still reaches the user. A `Retry-After` header is set when a retry window is known.

### Frontend

`chat-streaming.js` special-cases `rate_limited` in `appendStreamErrorBanner`. The banner switches to an hourglass icon and a "Rate limited:" heading, and the body is rendered with `DOMPurify.sanitize(marked.parse(...))`. Every other stream error keeps its existing `createTextNode` rendering, so this change cannot widen the blast radius of other error messages.

The accompanying toast uses `toPlainTextSummary()` to strip Markdown syntax down to a short single-line summary, because raw Markdown in a toast is unreadable.

### Limits that stop other work (from 1.0.278)

A used-up token quota (`provider_quota_exceeded`) and a request limit (`provider_rate_limited`) are read from the typed error a piece of work ended with, never from its text. `model_limit_failure` in `functions_orchestration_model_failures.py` follows the error's causes, so it finds the model's error under the planner's or a workflow task's own. Only a model's error counts as a request limit: a 429 from the database is not one.

| Surface | What it shows |
| --- | --- |
| Planning | Every model stage of the planner: understanding the request, matching sources and writing the plan. The planning stream sends the message with the code and `token_quota`. |
| Orchestrated run | A failed reply adds the message under its heading. The final event carries `token_quota`. |
| Workflow | The run's `error` is the plain message, the task it stopped at and the results it saved. `error_code` is the limit. A used-up quota is not tried again at once, and is not terminal, so a resumed run makes the request again. |
| Workflow chat delivery | The failed note names the limit and adds the message. |
| Chat stream | A used-up quota also sends `token_quota`, with `retry_after_seconds` when the gateway gave one. |

## Usage

1. Open **Admin Settings → Security → Rate Limiting**.
2. Turn on **Use a custom rate limit message**.
3. Write the message in the Markdown editor. Links are supported, so an internal runbook or capacity request form can be linked directly.
4. Save.

Leaving the toggle off, or saving an empty message, restores the built-in default.

## Testing and validation

`functional_tests/test_rate_limit_message_configuration.py` covers the default settings keys, the toggle and blank-message fallbacks, length bounding, payload shape, sanitization passthrough, admin persistence, tab and pane registration, and the frontend rendering path.

Documentation coverage is enforced by `functional_tests/test_docs_app_surface_coverage.py`, which requires the `{#rate-limiting}` anchor on `docs/admin/security.md` and a claim for `enable_custom_rate_limit_message` in `docs/_data/features.yml`.

### Known limitations

- Rate limits enforced at the edge, such as an Azure Front Door WAF rule or an API Management policy that rejects a request before it reaches the app, cannot be customized here. The request never arrives, so SimpleChat has no opportunity to render the message.
- The message is global. There is no per-workspace, per-group, or per-endpoint variant.
- A used-up API Management token quota returns 403. From **1.0.277** chat shows this message for it when the gateway adds the header described in the [token limit guide](../../guides/limit-tokens-per-user-with-apim.md).
- This feature changes only what a user is told when a limit is met. It does not add or configure any rate limit thresholds.
