# Inbound MCP Probe Failure Logging Fix

Fixed in version: **1.0.288**

## Issue

Admin Settings checks that App Service Authentication lets unauthenticated requests
reach the inbound MCP endpoints. It sends one request to each excluded path and
reports each result. When a request failed at the network level (a timeout, a name
that would not resolve, a refused connection), the check raised `NameError` instead
of reporting that endpoint as failed:

- the **Verify** button's check got an HTTP 500 instead of the list of endpoints;
- saving Admin Settings while turning inbound MCP on failed with the same error,
  instead of being refused with the message that names the excluded paths.

## Root Cause

`check_inbound_mcp_easy_auth_exclusions` in `functions_mcp_server_config.py` logs
each failed request with `log_event`, but the module never imported it. The
handler for `requests.RequestException` therefore raised `NameError` the first
time a request failed.

## Technical Details

### Files Modified

| File | Change |
|------|--------|
| `application/single_app/functions_mcp_server_config.py` | Imports `log_event` from `functions_appinsights`. |
| `functional_tests/test_inbound_mcp_probe_failure_logging.py` | New regression test. |
| `application/single_app/config.py` | Version `1.0.288`. |

### Code Change

```python
from functions_appinsights import log_event
```

Nothing else changes. Each failed request is now recorded as it was meant to be:
the endpoint's entry has no status code, is not successful, and says
"Endpoint probe failed before reaching SimpleChat.", and one warning is logged
with the path and the error type.

### Import Layering

`functions_appinsights` is in the `base` band and `functions_mcp_server_config` in
the `platform` band above it, so the new import points downward. It adds no cycle,
although `functions_settings` imports `functions_mcp_server_config`: the import
layering guard (`test_import_layering.py`) passes without any change to
`import_layers.json`, and no import had to be moved into a function.

## Validation

`test_inbound_mcp_probe_failure_logging.py` imports the real application in a fresh
process with external I/O blocked, in normal and optimized (`-O`) mode. For a
timeout and for a connection error raised by `requests.request` it checks:

- **The check:** one failed entry per excluded path, one warning per failure with
  the path and error type, no exception, and an overall result that is not
  successful.
- **The check route** (`POST /api/admin/settings/inbound-mcp/easy-auth-check`):
  HTTP 409 with the endpoint results.
- **The settings save** that turns inbound MCP on: refused with the existing
  message, returned to the settings page, logged once with the endpoint results,
  and nothing written.

| | Before | After |
|---|---|---|
| A probe request fails | `NameError` | Failed endpoint entry and one warning |
| Check route | HTTP 500 | HTTP 409 with the endpoint results |
| Save that turns inbound MCP on | Error page | Refused with the excluded-paths message |

Before the fix the test fails (the module has no `log_event`, and calling the check
with a failing request raises `NameError: name 'log_event' is not defined`); after
it, both modes pass.
