# Development to Staging CI and CodeQL Fix (1.0.310)

**Issue:** The Development (1.0.310) to Staging pull request (microsoft/simplechat#2329) reported CodeQL alerts on changed code, and one functional test file timed out in the full test run.

- CodeQL listed 101 alerts on the changed code: 3 high, 42 medium, 1 error, 4 warnings and 51 notes.
- `functional_tests/test_orchestration_workflow_handoff_imports.py` was stopped after the runner's 900-second per-file limit in the `--all` run. Every other file in its shard passed.

**Root causes:**

- **Clear-text logging (3 high, `py/clear-text-logging-sensitive-data`).** The agent plugin loader printed the plugin manifest values and the plugin's error text to standard output. The same facts already went to `log_event` on the next line.
- **Stack-trace exposure (42 medium, `py/stack-trace-exposure`).** Route handlers return `str(exc)` to the browser. Two of them are the admin GPT and Content Safety connection tests, where the text comes from the service SDK. The other 40 are not fixed here; see [Left for a decision](#left-for-a-decision).
- **Undefined export (1 error, `py/undefined-export`).** `functions_orchestration_workflow_runs.__all__` still listed `workflow_run_wait_text`, which moved to another module.
- **Warnings.**
  - `conversation_memory_runtime.py` bound two Cosmos DB containers from `config` at import (`py/import-of-mutable-attribute`). The containers can be replaced after import, for example by tests or a reinitialization.
  - Three tests assigned a turn result and never read it, and one test opened a file without closing it.
- **Notes (51).** These were unused imports and variables. Several modules imported a name from a module that only re-exports it:
  - the legacy action validators, through `json_schema_validation`;
  - the admin secret placeholder, through `functions_settings`;
  - the generated export catalog, through `functions_generated_file_exports`.
- **Timeout.** The hand-off import test is not stuck.
  - It starts 30 fresh interpreters one after another: 15 import orders, each run normally and with `-O`.
  - Each interpreter imports about 4,500 modules.
  - The file took 571 to 737 seconds on recent pull requests. Under the load of the full run, it went past 900 seconds.

**Fixed in version: 1.0.XXX**

## Technical details

### Files modified

- **Application:**
  - `semantic_kernel_loader.py`, `route_backend_settings.py`, `functions_orchestration_workflow_runs.py`, `conversation_memory_runtime.py`
  - `json_schema_validation.py`, `route_backend_plugins.py`, `functions_global_actions.py`, `functions_group_actions.py`, `functions_personal_actions.py`, `functions_m365_data_lifecycle.py`
  - `functions_settings.py`, `admin_settings_fields.py`, `route_backend_v2.py`
  - `functions_chat_content_checks.py`, `functions_document_analysis.py`, `functions_documents.py`, `functions_generated_file_exports.py`, `functions_orchestration_execution.py`, `functions_tabular_analysis.py`, `route_backend_feedback.py`, `route_backend_workflows.py`, `semantic_kernel_plugins/openapi_plugin.py`
  - `config.py` (version)
- **Scripts:** `scripts/check_turn_ends.py`
- **Tests:**
  - New: `functional_tests/test_development_to_staging_1_0_310_codeql_fixes.py`, `functional_tests/test_orchestration_workflow_handoff_imports_optimized.py`, `functional_tests/test_support/handoff_import_probe.py`
  - Changed: `functional_tests/test_orchestration_workflow_handoff_imports.py`, plus the functional and UI tests that imported the removed names or held the unused imports and bindings.
- **Records:** `functional_tests/cosmos_response_boundaries.json`
- **Docs:** `docs/explanation/features/CHAT_ORCHESTRATION_WORKFLOW_HANDOFF.md` (test table), `docs/explanation/release_notes.md`

### Code changes

- **Plugin loader.** The three `print()` calls in `_load_agent_plugins_original_method` are removed. The `log_event` calls next to them are unchanged, so the application log still records each plugin that loads, each plugin with no matching class and each load failure.
- **Admin connection tests.** When the GPT or Content Safety connection test fails:
  - the browser gets a fixed message that says what to check;
  - the service's error goes to `log_event` at warning level, with its type and traceback.
- **Workflow runs exports.** `workflow_run_wait_text` is removed from `__all__`.
- **Conversation memory.** The module imports `config` and reads `config.cosmos_conversations_container` and `config.cosmos_messages_container` when each function runs. The three boundary owners in the Cosmos inventory have a review sentence for this. Their calls and the use of each response are unchanged.
- **Re-exported names.**
  - Importers of `LEGACY_ACTION_CREATION_MESSAGE`, `LegacyActionCreationError`, `ACTION_MIGRATION_ID_PREFIX`, `validate_legacy_action_update` and `validate_legacy_plugin_settings_update` import them from `legacy_action_validation`. `json_schema_validation` keeps only `is_legacy_msgraph_type`, which it uses.
  - `functions_settings` no longer re-exports the four `ADMIN_SETTINGS_*` secret names; every user imports them from `admin_settings_secret_utils`.
  - Tests that ran route code in a namespace built from `json_schema_validation` now add `legacy_action_validation` to that namespace.
  - Tests that run application source in a hand-built namespace now name what that source imports. `test_yamcs_tls_verify.py` passes `ADAPTERS`, `credential_slots` and `validate_credential_requirements` to the plugin explicitly.
  - `test_v2_admin_settings_secret_redaction.py` looked for the removed import as its evidence that the PATCH response is redacted. It now checks for the call that does it, `_redact_admin_settings_for_v2(normalized)`.
  - `test_log_injection_codeql_alerts_fix.py` no longer expects `route_backend_workflows` to hold `sanitize_log_message`, which it never called. Its cold-load orders still run.
- **Tests.**
  - The three turn results are now checked: each turn must return 200 with no error event.
  - Pytest fixtures imported by name (`connect_options`, `runtime`, `world`) are listed in an `IMPORTED_FIXTURES` tuple, so the import is visibly used.
- **Timeout split.**
  - The probe, the 15 import orders and `run_probe(order, optimized)` live in `test_support/handoff_import_probe.py`.
  - `test_orchestration_workflow_handoff_imports.py` runs the 15 orders in normal interpreters, plus its two static checks.
  - `test_orchestration_workflow_handoff_imports_optimized.py` runs the same orders with `-O`.
  - All 31 tests and the runner's 900-second limit are unchanged.

## Left for a decision

- **Stack-trace alerts behind the domain errors (40).** The handlers return the text of `ValueError`, `PermissionError` and `LookupError` raised in the modules they call. The plan was to raise a public error class at each site whose message is written for the person, and to return a fixed sentence for every other error.
  - The plan's checkpoint was about 120 raise sites. Tracing the calls from the 40 handlers reaches 326, so the work stopped for a decision on scope.
  - About 110 are domain messages in the route, collaboration, participation, group, operations and review-center modules. The rest are deeper, for example 79 in the tabular transformations reached only from the two workflow resume handlers.
- **Tracked for later:**
  - the four small alerts outside the new list;
  - the 66 unused-global notes in `config.py`;
  - the other `print()` calls in `semantic_kernel_loader.py`;
  - the three alerts already open on Staging.

## Validation

- `test_development_to_staging_1_0_310_codeql_fixes.py` (5 tests) checks four things:
  - the loader no longer prints the three messages and still logs them;
  - both connection tests return no exception text and log the error;
  - every `__all__` name in the workflow runs module is defined;
  - conversation memory reads its containers through `config`.
- Hand-off import test after the split, each file run on its own: the normal file had 17 passed in 308 s and the optimized file had 14 passed in 364 s. Before the split, the single file took 571 to 737 s in CI.
- `test_module_all_exports.py`, `test_import_layering.py` and `test_import_layering_small_links.py` pass. `scripts/check_cosmos_response_boundaries.py` reports 0 review gaps.
- The functional tests that cover the changed modules, and every test that loads their source, were run one process per file: about 600 files.
  - Ten files fail locally with the same counts on an unchanged Development checkout: the V2 Node tests that need `npm ci`, a model SDK field, and the provider-condition and orchestration capture files. None of them is affected by this change.
  - The version placeholder `1.0.XXX` does not parse as a version, so the run used 1.0.310 in `config.py`.
