# Microsoft Graph Throttle Retry Fix (v1.0.292)

## Issue

A Microsoft Graph read that came back throttled (HTTP 429) or temporarily unavailable (HTTP 503)
failed at once. A chat tool call, a file retrieval or an orchestration step that read mail,
calendar, OneDrive or SharePoint returned `throttled` or `service_unavailable` on the first such
response, even when Microsoft asked for a wait of a second or two.

This matters most in large tenants. Per-user and per-mailbox limits grow with users, but
SharePoint and OneDrive share one resource-unit budget per app per tenant (for example 3,750
resource units a minute for a tenant with 5,001 to 15,000 licenses). When it runs out, Graph
answers 429 with a `Retry-After` header. Microsoft's guidance is to wait the `Retry-After`
interval, back off exponentially when there is none, and never retry at once.

Throttled responses were not logged either, so App Insights could not count them by source.

## Root cause

`M365Transport._response_error` in `functions_m365_transport.py` mapped 429 to
`M365ProviderError("throttled", retry_after_seconds=...)` and 503 to `service_unavailable`, and
nothing retried them. Only pending deliveries (sends) treated 429 as retryable. The retry loops in
`functions_m365_runtime.py` and `functions_m365_file_runtime.py` are Cosmos ETag retries.

## Fix

### Files modified

| File | Change |
|---|---|
| `application/single_app/functions_m365_transport.py` | `_send_read` waits out short throttling on reads; `is_m365_read_request`; `log_m365_throttled_response`; injectable `sleep` |
| `functional_tests/test_m365_graph_throttle_retry.py` | New tests |
| `functional_tests/test_m365_provider_core.py` | A throttled read search is now retried; the Graph fixture's waits are stubbed |
| `application/single_app/config.py` | Version 1.0.292 |

### Behavior

`request_json` and `download_file` (the Graph request and the pre-authenticated download link)
send through `_send_read`. When the response is 429 or 503:

| Case | What happens |
|---|---|
| Read with `Retry-After` up to 10 seconds | Waits that long (at least 1 second, even for `Retry-After: 0`), then sends again |
| Read with no `Retry-After` | Waits an exponential backoff with jitter: 0.5–1 s, 1–2 s, 2–4 s, capped at 8 s |
| Read with `Retry-After` over 10 seconds | Returns the response; the caller gets `throttled` with `retry_after_seconds`, unchanged |
| Read past 3 retries or 20 seconds of waiting | Returns the last response, unchanged |
| Write or send (POST, PATCH, PUT, DELETE) | Never sent again; returned at once, as before |

A read is a GET or HEAD, or one of the POSTs Graph documents as read-only queries:
`/search/query` (Microsoft Search) and `/copilot/retrieval`. Every other POST is a write.

| Setting | Value |
|---|---|
| `M365_THROTTLE_MAX_RETRY_AFTER_SECONDS` | 10 |
| `M365_THROTTLE_MAX_RETRIES` | 3 |
| `M365_THROTTLE_TOTAL_WAIT_SECONDS` | 20 |
| `M365_THROTTLE_BACKOFF_BASE_SECONDS` / `_MAX_SECONDS` | 1 / 8 |

### Bounded time and progress

The wait sleeps in one-second slices and calls the transport's `on_progress` callback before each,
so a retrieval's worker lease keeps renewing and the wait does not look like a hang. Each resend
goes through `_send`, which calls `before_request` first, so a canceled run or an expired lease
stops the retry. The download's 180-second bound counts the wait.

### Telemetry

Each 429 or 503 is logged once with `log_event` at warning level, message
`[MS_GRAPH_PLUGIN] Microsoft Graph throttled a request.`, with these properties:

| Property | Value |
|---|---|
| `resource` | The source: `email`, `calendar`, `onedrive` or `spo` |
| `operation` | The Microsoft 365 operation, when one is set |
| `status_code` | 429 or 503 |
| `failure_code` | `throttled` or `service_unavailable` |
| `outcome` / `retried` | `retried` and `true`, or `returned` and `false` |
| `wait_seconds` | The wait before the resend, 0 when not retried |
| `retry_after_seconds` | The `Retry-After` value, when present |
| `attempt` | 1 for the first send |
| `reason` | `x-ms-throttle-scope` without its tenant and app ids, e.g. `tenant_application_readwrite` |

No content, URL, header value with ids, or token is logged. A query to count throttling by source:

```kusto
traces
| where message has "Microsoft Graph throttled a request"
| summarize throttled = count(), retried = countif(tostring(customDimensions.outcome) == "retried")
    by source = tostring(customDimensions.resource), status = tostring(customDimensions.status_code),
       scope = tostring(customDimensions.reason), bin(timestamp, 1h)
```

## Validation

`functional_tests/test_m365_graph_throttle_retry.py`, with stubbed Graph responses and waits:

- A 429 with `Retry-After: 3` waits 3 seconds in slices, reports progress, then succeeds.
- A 429 with `Retry-After: 41` returns `throttled` with `retry_after_seconds` 41 and no wait.
- Sends, drafts, updates and deletes are sent once.
- `/search/query` is retried; `/copilot/retrieval` counts as a read; `/me/sendMail` does not.
- A 503 with no header backs off three times within each step's ceiling, then returns
  `service_unavailable`.
- `Retry-After: 0` still waits.
- A throttled file download is retried.
- The log keeps codes and numbers only.

Existing M365 suites pass: provider core, mail and calendar search, pending delivery, pending
review, pending authorization, file runtime, file analysis, catalog budget, source citations and
orchestration file actions.

### Before and after

| Response | Before | After |
|---|---|---|
| GET, 429, `Retry-After: 2` | `throttled` | Succeeds after 2 seconds |
| `/search/query`, 503, no header | `service_unavailable` | Succeeds after the backoff, or `service_unavailable` after 3 retries |
| GET, 429, `Retry-After: 60` | `throttled` | `throttled` (unchanged) |
| POST `/me/sendMail`, 429 | `throttled` | `throttled` (unchanged, not resent) |
| Any 429 or 503 | Not logged | Logged with source, wait and throttle scope |
