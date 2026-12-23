# Action Connection Test Named Settings Fix

**Fixed in version: 1.0.247**

Version reference: `application/single_app/config.py`, `VERSION = "1.0.247"`.

## Issue

**Test Connection** checks an action's settings before it connects. When a setting was wrong or
missing, the answer was only "Invalid action connection test configuration." The log record did not
name the setting either. Snowflake showed this with an account URL as the endpoint and with no
warehouse.

## Root cause

The manifest validator returned plain text messages. Some of them can repeat what the author
entered, so `_run_action_connection_test` rightly kept them out of the response and the log. Nothing
in the result said which setting a message was about, so that was lost too.

## Fix

- Each validation message now carries the path of its setting in a typed field
  (`SettingError.settings`). It is still a string, so saving and validating an action show the same
  messages as before.
- A refused connection test raises `ActionSettingValidation`, which holds those paths.
- The response and the log use only the paths. They never use the message or a value.

```json
{
  "success": false,
  "error": "The Snowflake connection was not tested. Correct these settings first: endpoint, warehouse.",
  "error_type": "invalid_configuration",
  "details": {
    "stage": "request_preparation",
    "settings": ["endpoint", "additionalFields.warehouse"]
  }
}
```

The `[ACTION_TEST] Configuration rejected` log record gains `sc_reason`, with the same paths as text.

This covers every action type that uses the shared connection test: OpenAPI, Azure Maps, Blob
Storage, Databricks, Log Analytics, MCP, Microsoft Decision, Snowflake and Tableau. A stored
credential that cannot be read again is named as well. When a message is about several settings, only
the missing ones are named.

A refusal that no single setting explains keeps the general message. SQL, Cosmos DB, Yamcs and
RocksDB have their own test routes and are unchanged.

## Files

| File | Change |
| --- | --- |
| `application/single_app/functions_action_manifest.py` | `SettingError` and `ActionSettingValidation`. |
| `application/single_app/semantic_kernel_plugins/plugin_health_checker.py` | Each message of the tested types carries its setting. |
| `application/single_app/functions_microsoft_decision_operations.py` | The same for Microsoft Decision. |
| `application/single_app/route_backend_plugins.py` | Names the settings in the response and the log. |
| `functional_tests/test_action_connection_test_named_settings.py` | New. |

## Validation

`test_action_connection_test_named_settings.py` runs the real routes and validator. It covers a wrong
endpoint, a missing warehouse, several wrong settings at once, missing and unreadable credentials,
and an unsupported authentication type for Snowflake, then one case each for Azure Maps, Blob
Storage, Databricks, Log Analytics, Microsoft Decision and Tableau. Every refused case checks that the
entered values are in neither the response nor the log, and that nothing connects. A valid
configuration is still tested.

All 13 refused cases failed before the fix and pass after it.
