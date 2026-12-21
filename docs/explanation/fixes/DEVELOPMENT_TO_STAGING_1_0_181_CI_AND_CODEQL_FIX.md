# Development to Staging CI and CodeQL Fix (1.0.181)

**Issue:** The Development to Staging pull request for the next release (microsoft/simplechat#2184) could not merge. The `python (shard 8 of 8)` functional test job failed one test, and CodeQL reported 32 alerts that are open on the pull request and not on Staging.

**Root causes:**

- `test_chat_error_response_sanitization.py::test_stream_partial_content_keeps_sanitized_error_metadata` reads the chat route's source and looked for the stream failure message as a two-way choice: the rate-limit message, or the generic stream message. From 1.0.162 the message has a third branch. A model provider outage that outlasted the wait is stated with `provider_cause(SERVICE_MODEL, ...)['message']`. That is one of the policy's eight fixed sentences, built only from a fixed service name and an integer HTTP status. The change was intentional and nothing unsanitized reaches the browser. The test's expected text was stale.
- **Eleven `py/cyclic-import` alerts.** CodeQL counts imports made inside functions as well as module-level ones, so importing at the point of use does not end a cycle. The application has one large import cycle (257 of 787 modules, including `route_backend_chats`, `functions_orchestration_schema` and `functions_settings`), and an import is flagged when both of its ends are inside it.
  - `functions_provider_conditions`, `functions_orchestration_model_failures` and `functions_task_completeness` were inside the cycle through one import: the failure vocabulary (`build_failure`, `failure_is_transient`, `transient_retry_wait_seconds` and their constants) in `functions_orchestration_schema`. That accounts for nine alerts.
  - `functions_orchestration_results` imported `shared_execution_checks` from `functions_workflow_result_store` (1.0.168), which reaches back to the results module through the workflow runtime store and the workflow definitions.
  - `route_backend_chats.py:19` → `agent_delegation_runtime` (alert 5839) is not a new cycle. Staging has the same alert on the same line (5295). The line gained one imported name (`reply_end_facts`), so CodeQL gave it a new number. See [Left as is](#left-as-is).
- **`py/import-and-import-from`:** `functions_orchestration_model_failures` imported `functions_provider_conditions` both as a module and with `from ... import`.
- **`py/unused-import` in `config.py`:** `jwt` and `pandas` are not used in `config.py`. Three modules used them only through `from config import *`: `functions_authentication` (`jwt`), `functions_content` and `functions_documents` (`pandas`). The alerts were renumbered because an import was added below these lines.
- **Test findings:**
  - Three tests declare an `__all__` that omits `setUpModule` and `tearDownModule`, the screening gate hooks that unittest and pytest look up by name.
  - Two tripwire doubles raised `AssertionError` from `__getattr__`.
  - One test read a file without closing it.
  - There were unused imports (`jsonify`, `ChatHistory`, `AGENT_SETTINGS`) and unused locals (`failures`, `env`).
- **`js/syntax-error` in `functional_tests/unicode_table_conversion_test.html`:**
  - The page is generated output. `test_unicode_table_conversion.py` writes it on every run and serialized its test cases with `str(test_cases).replace("'", '"')`, so the case that holds double quotes produced invalid JavaScript.
  - The page was committed by accident in a 1.0 test change.

**Fixed in version: 1.0.181**

## Technical details

### Files modified

- `application/single_app/functions_orchestration_failures.py` (new)
- `application/single_app/functions_execution_check_scope.py` (new)
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/functions_provider_conditions.py`
- `application/single_app/functions_orchestration_model_failures.py`
- `application/single_app/functions_workflow_result_store.py`
- `application/single_app/functions_orchestration_results.py`
- `application/single_app/config.py`
- `application/single_app/functions_authentication.py`
- `application/single_app/functions_content.py`
- `application/single_app/functions_documents.py`
- `functional_tests/test_orchestration_failure_vocabulary_leaf.py` (new)
- `functional_tests/test_chat_error_response_sanitization.py`
- `functional_tests/test_unicode_table_conversion.py`
- `functional_tests/unicode_table_conversion_test.html` (deleted; listed in `.gitignore`)
- `.gitignore`
- `functional_tests/test_content_screening_withheld_does_nothing.py`
- `functional_tests/test_chat_response_tracking_stored_user_message.py`
- `functional_tests/test_orchestration_selected_source_sdk.py`
- `functional_tests/test_orchestration_document_loader_reliability.py`
- `functional_tests/test_orchestration_attachment_native_evidence.py`
- `functional_tests/test_orchestration_continuation_labels.py`
- `functional_tests/test_orchestration_existing_workflow_selected_sources.py`
- `functional_tests/test_orchestration_run18_transient_waits.py`
- `functional_tests/test_orchestration_run20_provider_wait_budget.py`
- `functional_tests/test_run21_agent_sources.py`
- `functional_tests/test_support/orchestration_research.py`
- `functional_tests/test_orchestration_workflow_handoff_off_golden.py` and `functional_tests/test_support/orchestration_workflow_handoff_off_golden.json`
- `functional_tests/cosmos_response_boundaries.json`
- `docs/explanation/features/ORCHESTRATION_CHECKPOINT_RECOVERY.md` and `docs/explanation/features/ORCHESTRATION_WAITING_RUNS_AND_THEIR_RECORDS.md` (where the moved names now live)

### Code changes

**The failure vocabulary is a leaf module.**

- `FAILURE_MESSAGES` and the other step failure constants, the legacy plan sentence and code, `build_failure`, `safe_failure`, `failure_is_transient`, `transient_retry_wait_seconds` and the transient and rate-limit constants moved unchanged into `functions_orchestration_failures.py`. The constants include the failure codes, the Microsoft 365 step codes, the exception codes, the integration capabilities and the calculation causes.
- The new module imports only `blob_container_readiness` (the storage failure code) and `functions_m365_operations` (the Microsoft 365 source names). Neither is in the cycle.
- `functions_orchestration_schema` binds each of these names from the new module (`build_failure = orchestration_failures.build_failure`, and so on). Its readers, and the tests that read `schema.FAILURE_MESSAGES` or `schema.failure_is_transient`, see the same objects and are unchanged.
- These are plain module globals, not `from ... import` names. A name re-exported by `from ... import` and unused in the schema module is itself a CodeQL unused-import alert (as the approval names were in 1.0.43), and the schema module has no `__all__`.
- `failure_from_exception` and `access_failure` stay in the schema module. They read the delegation, model catalog and connection error types.
- `functions_provider_conditions` and `functions_orchestration_model_failures` import the vocabulary from the new module. `functions_task_completeness` reached the cycle only through the model-failure helpers, so it is out too.

**The execution-check scope is a leaf module.**

- `shared_execution_checks`, the scope's class and its context variable moved to `functions_execution_check_scope.py`, which uses only the standard library.
- The result store reads the open scope through `current_execution_checks()`.
- `functions_orchestration_results` opens a bounded read from the new module and no longer imports the store.

**The model-failure helpers import the policy one way.** The policy's three `call_after_provider_wait*` loops are imported as `policy_call_after_provider_wait*`, because this module defines wrappers of the same names. `TRANSIENT_RETRY_WAIT_SECONDS` is imported by name.

**`config.py` drops `jwt` and `pandas`.** The three modules that used them import them directly. A scan of every application module and test found no other reader of either name through `config`.

**Tests:**

- **Sanitization test.** It expects the three-way message. A new behavioural test, `test_stream_outage_message_is_application_text`, gives `provider_cause` failures that carry raw text, an unknown code and a non-integer status, and checks that none of it reaches the message.
- **Tripwire doubles.**
  - The screening tripwire and the reply-tracking Cosmos double record every attribute read and raise an `AttributeError` (for the screening tripwire, `TouchedScreeningAttribute`, which is also a `TouchedScreening` assertion).
  - An autouse fixture fails the test if anything was recorded. A lookup that swallows the `AttributeError` (`hasattr`, `getattr` with a default) therefore still fails the test, where before it would have counted as a pass.
  - Calling the screening tripwire still raises `TouchedScreening`.
- **Screening gate hooks.** The three tests list `setUpModule` and `tearDownModule` in their `__all__`.
- **Unicode table page.** The generator writes its cases with `json.dumps` (`</` escaped), checks that the page's cases read back as JSON equal to the cases, and still writes the page beside itself, where `test_browser_assets.py` requires generators to write. `.gitignore` now lists the page, and the committed copy is deleted.
- **Smaller cleanups.** The unused imports and locals are removed. Where a removed local's call loaded a module before a patch, the call stays without the assignment. The continuation labels test reads its source file in a `with` block.
- **New regression test.** `test_orchestration_failure_vocabulary_leaf.py` checks that:
  - the two leaves import nothing of the orchestration modules;
  - the policy, model-failure and results modules no longer import the schema or the store;
  - the policy loads in a fresh process without loading the schema;
  - the moved functions behave as before;
  - the schema module binds exactly the moved names from the leaf.

**Source-built schema harness and golden.** The research harness builds the schema module from its source without its imports. It now also loads `functions_orchestration_failures.py` from source and seeds it, both as the module the schema binds names from and as its names, which the harness's prompt-instruction test and research tests use. The planner hand-off golden is recaptured through pytest: every difference is a line number in an `error_site` of the plan schema.

**Cosmos boundary inventory.** The module fingerprints of `functions_documents.py` and `functions_workflow_result_store.py`, and the import fingerprint of the screening test, changed. Every affected boundary's own AST is unchanged, so the 65 reviews are kept, each with a 1.0.181 re-review sentence. The checker reports 0 review gaps.

### Left as is

**Alert 5839** (`route_backend_chats.py:19` → `agent_delegation_runtime`) replaces Staging's alert 5295 on the same import. When the pull request merges, 5295 closes and 5839 stays: no net change.

`agent_delegation_runtime` is in the large cycle through ten imports, among them the kernel loader, settings, the Foundry runtime, source review, the workflow loop runners and `route_backend_chats` itself. Taking it out is a restructuring of the agent runtime, not a release fix. It belongs with the roughly 1,000 alerts already open on Staging. A suppression comment would be wrong, because the finding is true.

## Validation

- An import graph built from every application module, counting function-level imports as CodeQL does, shows each of the ten new cycle edges out of the cycle after the change. Only the edge behind alert 5839 is left.
- `test_chat_error_response_sanitization.py`: 5 passed (4 before the change, with 1 failing).
- `test_orchestration_failure_vocabulary_leaf.py`: 6 passed.
- `test_unicode_table_conversion.py` passes, and `node --check` parses the generated page's script.
- **Targeted functional tests.** 347 test files that read or import the changed modules, use the research harness or pin goldens ran one process per file, six at a time.
  - Everything passes except files that fail the same way on the unchanged branch or only in this local checkout:
    - `test_foundry_orchestration_polling_budget.py`, `test_orchestration_document_merge_capability.py`, `test_orchestration_external_configuration_capture.py` and `test_run21_provider_condition_policy.py` fail identically on the unchanged branch.
    - `test_document_processing_status.py`, `test_orchestration_planner_step_shape_value.py` and `test_v2_group_workspace_context.py` need `application/v2_ui/node_modules`, which this checkout does not have.
  - `test_group_document_collaboration.py`, `test_orchestration_harness_execution.py` and `test_orchestration_dependency_native_failure.py` failed only under parallel load (a timeout, a shared fixture and a shared temporary folder) and pass alone.
  - `test_orchestration_prompt_instruction.py` failed until the research harness seeded the failure module, and the hand-off golden until it was recaptured; both pass now.
- `scripts/check_cosmos_response_boundaries.py`: 1157 owners, 456 doubles, 0 review gaps.
