# Telemetry Identifier Privacy Fix

**Version:** 1.0.196

## Issue

Records that SimpleChat sends to Application Insights carried raw identifiers in their message text. Test run 23 (build 1.0.187) showed them in records that are not `[debug]` rows, for example:

- `[SK_LOADER] Settings check - per_user_semantic_kernel: True, user_id: <user id>`
- `[SK_LOADER] Using agent from request: {'id': '<agent id>', 'name': '<agent name>', ...}`
- `[SK_LOADER] Found 11 agents for user '<user id>'.`
- `[WorkflowActivity] Workflow created: <workflow name> by user <user id>`
- `Chat activity: user_message for user <user id>`

The orchestration records already used hashed fields (`sc_conversation_id_hash`, `sc_turn_id_hash`) for the same values.

## Root Cause

`log_event` already protected its structured properties. A string under an ordinary `extra` key (`user_id`, `agent_name`, `email`) leaves only as its length, and the request's user and conversation also leave as SHA-256 hashes. Three channels bypassed that:

1. **Message text.** `sc_message` is sent whole (up to 8,192 characters) with only secret patterns removed. Call sites built messages with f-strings that named users, conversations, agents, documents, workflows, emails and user-written names. 836 non-debug `log_event` calls built their message this way.
2. **Kept-text keys.** 22 diagnostic keys (`error`, `reason`, `resource`, `operation`, `status` and others) keep their text. An exception message from Cosmos DB, Search or Graph routinely names a document id, a partition key (a user id) or a file.
3. **Direct `logging` calls.** `logger.info(...)`, `logging.exception(...)` and `current_app.logger.error(...)` reach the exporter with their text as written. Three of them also passed `extra=` with request parameters and user context, which the exporter sends as custom dimensions untouched.

## Technical Details

### The rule

A record's message is a fixed string. Every variable value goes in `extra`, where the logger decides what leaves:

| What a call passes | What reaches Application Insights |
|---|---|
| `extra` key ending in `_id` (`user_id`, `agent_id`, `workflow_id`, `run_id`, `document_id`, `group_id`, `message_id`...) | Its length and `sc_<key>_hash`, the full SHA-256 of the value |
| `extra` name, email or any other string | Its length only |
| An id in text that leaves (the message, a kept-text value, a direct logger call, an exception's text and its causes' text), written with dashes, without them, or cut short | `id:<first 12 hex of its SHA-256>` |
| An email address in text that leaves | `[email]` |
| `[debug]` rows | Unchanged: an administrator turns debug logging on deliberately, for a limited time, to see the values |

Every identifier this application issues or receives is a GUID or contains one: Entra object ids and conversation, message, agent, document, group, workflow and run ids. The token is a prefix of the same hash the `_hash` fields carry, so a record found by token joins the records found by hash.

One rule recognizes an id however it is written: **a run of hex digits and dashes, not part of a longer word, with at least 8 hex digits, including both a digit and a letter.** That covers a GUID with dashes, the same GUID without them (32 hex), and a GUID cut short (the first 8 or 13 characters). It needs no list of formats. A run with no letter is a number, a date or a timestamp (`2026-12-12`, `1734000000000`), and a run with no digit is a word (`decade`, `cafe`); both stay as written. A run glued to a letter (`x0a1b...`) is part of a word and stays too; an id after `_`, `-` or `:` is recognized. A token this scrub already wrote is not scrubbed again. The token hashes the text as written, so `sc_<key>_hash` of the same value starts with it.

The rule ignores one id in about three million: a GUID made only of decimal digits (no `a` to `f` anywhere in its 32 hex digits). Matching runs without a letter would replace every date and long number in the logs.

Plugin, action, operation, agent, workflow, template and file names are treated as names: admin-defined and user-written ones cannot be told apart at the call site. A record logs the id (hashed) and the type instead.

### Logger changes (`functions_appinsights.py`)

- `identifier_hash()` and `scrub_identifiers()`: the hash every `_hash` field uses, and the id and email replacement. Runs are found with one character class (`[0-9A-Fa-f-]+`) and checked by hand, so the scan is linear.
- `clean_exception()`: a copy of an exception and its causes (`__cause__`, `__context__`, up to 16 deep, cycles followed once) whose text has had `scrub_identifiers` applied. Each copy keeps the original's class name, module and traceback, so Application Insights still shows the exception type, the stack frames and the chain; only the text changes. The original exception is not modified.
- Email addresses are found from their `@`: the domain is one character class and the local part is read backwards by hand, so the scrub is linear on any input. A pattern that starts with the local part is quadratic on a long run of local-part characters with no `@` (CodeQL `py/polynomial-redos` on the first PR analysis). Over 300,000 random inputs it matches exactly what that pattern matched.
- `_diagnostic_hashes()`: every `extra` key matching `*_id` with a string value of 1 to 128 characters now also leaves as `sc_<key>_hash`. Credential-named keys are never hashed. The request's own user and conversation still win over a caller's value.
- `_build_logger_extra(..., scrub=True)`: applies `scrub_identifiers` to `sc_message` and to kept-text values. Only `_emit_appinsights_debug_trace` passes `scrub=False`.
- Kept-text keys that hold a service's own correlation reference (`correlation_id`, `diagnostic_run_id`, `http_attempt_id`, `job_id`, `provider_request_id`) keep their ids, so a support ticket can quote them; so does `endpoint_fingerprint`, the application's own short hash of a model endpoint. Emails in them are still replaced. `correlation_id` was added to the kept-text keys so the custom model endpoint reference shown to users stays readable.
- `activity_type` and `message_type` join the application code keys, so the activity records keep the code their message text used to name.
- `IdentifierScrubFilter` now also cleans exceptions: any record that carries one, including `log_event` records with `exceptionTraceback=True`, reaches the exporter with `clean_exception` of it, so the exception message and the last line of its stack follow the same rule. The filter returns a cleaned copy of the record (Python 3.12 filters can replace a record), so console and other handlers still see the original.
- `IdentifierScrubFilter` and `attach_identifier_scrub_filter()`: `setup_appinsights_logging` adds the filter to the OpenTelemetry export handler `configure_azure_monitor` attaches to the root logger. A record that did not come through `log_event` (a direct call, or a third-party logger when global logging is on) is rendered once, scrubbed, and sent without its arguments. Records `log_event` built pass through unchanged.

### Call sites

386 statements in 61 modules were converted to a fixed message with their values in `extra`: 266 `log_event` messages that named an id, an email or a user-written name, 77 direct logger calls that did, and the kept-text values that carried user-written names. Each edit is confined to the log statement; no control flow changed. The largest modules:

| Module | Statements |
|---|---|
| `semantic_kernel_loader.py` | 60 |
| `route_backend_collaboration.py` | 33 |
| `semantic_kernel_plugins/openapi_plugin.py` | 31 (direct calls, now `log_event`) |
| `functions_activity_logging.py` | 25 |
| `functions_keyvault.py` | 22 |
| `route_backend_chats.py` | 18 |
| `functions_documents.py`, `semantic_kernel_plugins/logged_plugin_loader.py` | 14 each |
| `utils_cache.py` | 11 (direct calls, now `log_event`) |

Notable cases:

- `logged_plugin_loader.py` sent OpenAPI call parameters and user context as `extra` on a direct logger call. Both calls now go through `log_event` with the plugin name, operation name, duration and status only.
- `utils_cache.py` logged a 25-character prefix of the cache partition key, which a GUID pattern cannot recognize. That record now logs only the scope.
- The Cosmos query action's container name (`cosmos_container_name`) is action configuration, possibly personal, so it now leaves as a length.

The other 488 built messages in 95 modules (mostly exception text and counts) are held behind the logger scrub, as are 150 direct logger calls in 24 modules. `functional_tests/test_support/log_event_built_messages_held.json` holds the count per module; a module may not go above it.

### What did not change

- **Stored activity logs.** `functions_activity_logging.py` writes the audit record to the `activity_logs` container in Cosmos DB and then calls `log_event`. Only that `log_event` message changed. Stored records keep their user ids, names and emails; Control Center and the activity pages read Cosmos DB and see no difference.
- **Tags.** Every bracketed tag is unchanged.
- **Debug rows** and the console mirror of `log_event` when debug logging is on.

### Who reads these records

- **Support export** (admin) selects telemetry by `sc_user_id_hash` and `sc_conversation_id_hash`. Selection is unchanged. Exported message text now shows fixed wording and `id:` tokens instead of ids and names.
- **Saved queries** stop matching if they searched message text, exception messages or stacks for a raw id (with dashes, without, or cut short), or matched old wording such as `Workflow created: ... by user ...`. Filter on the hash field instead:

```kusto
let agentHash = hash_sha256("<agent id>");
traces
| where tostring(customDimensions.sc_agent_id_hash) == agentHash
```

### Files Modified

- `application/single_app/functions_appinsights.py`
- 61 application modules (log statements, and the `log_event`/`logging` imports four of them now need)
- `application/single_app/config.py` (version)
- `functional_tests/test_log_event_identifier_privacy.py` (new)
- `functional_tests/test_log_event_fixed_messages.py` (new)
- `functional_tests/test_support/log_event_built_messages_held.json` (new)
- `functional_tests/test_log_injection_codeql_alerts_fix.py`, `test_group_membership_legacy_responses.py`, `test_group_settings_legacy_writers.py`, `test_collaboration_conversation_summary_export_fix.py`, `test_tabular_analysis_rejects_discovery_only.py`, `test_simplechat_agent_group_output.py`, `test_custom_model_endpoint_diagnostics.py` (expected log wording)
- `functional_tests/cosmos_response_boundaries.json` (digests; a review sentence on the 74 storage functions whose body holds a changed log line)
- `docs/reference/logging-tags.md`, `docs/troubleshooting/troubleshooting.md`, `docs/guides/export-support-logs.md`

## Validation

### Tests

- `test_log_event_identifier_privacy.py`: a GUID and an email in a message, a kept-text value and exception text leave as tokens; every `*_id` key leaves as its full hash; the request identity wins; service references keep their GUIDs; debug traces keep their values; a direct logger call is scrubbed by the export handler filter; records `log_event` built pass the filter unchanged.
- `test_log_event_identifier_privacy.py` checks one rule over ids written every way: with dashes, without, the first 8 or 13 characters, after `_` and `-`, and a token already written. Dates, timestamps, counts, versions and plain words stay as written. A chained exception logged through `logger.exception` reaches the exporter with its type, module, traceback and frames kept, and its text and its cause's text scrubbed. A `log_event` exception record gets a cleaned copy while the original stays intact.
- It also checks email edge cases (trailing full stop, a hyphen after the last label, no dot, an empty label) and that five crafted 200,000-character inputs each scrub in under a second.
- `test_log_event_fixed_messages.py`: scans every module under `application/single_app`. A non-debug `log_event` message must be a literal, a constant name, or an f-string made only of constant names; no module may add a direct logger call; no direct logger call may pass `extra=`. Built messages and direct calls that predate the rule are held per module.
- Each converted module imports and resolves `log_event` and `logging` in the test environment.
- Full local functional run, one process per file: every failure was rerun alone. The files that still fail need the V2 UI packages (`npm ci` in `application/v2_ui`), the `redis_entraid` module, or are `test_appinsights_streaming_context.py`, which loads no application module (Flask and OpenTelemetry only). None touches the changed code.

### Before and after

| Record | Before | After |
|---|---|---|
| Loader settings check | message names the user id | `[SK_LOADER] Settings check`, `sc_user_id_hash` |
| Agent from request | message holds the agent record | `[SK_LOADER] Using agent from request`, `sc_agent_id_hash`, `is_global`, `is_group` |
| Workflow created | message names the workflow and the user id | `[WorkflowActivity] Workflow created`, `sc_user_id_hash`, `sc_activity_type` |
| Collaboration failure | message names the conversation id and exception text | fixed message, `sc_conversation_id_hash`, scrubbed `sc_error` |
| OpenAPI call | root-logger text with operation and parameter names | `log_event` with name lengths only |

### Known limits

- A GUID with no letter `a` to `f` in it (about one in three million) is read as a number and stays as written.
- An exception's copy is a plain `Exception` subclass with the original's name, module and text. Extra attributes of the original, such as an HTTP status on an Azure SDK error, are not sent, and the sub-exceptions of an `ExceptionGroup` are not listed.
