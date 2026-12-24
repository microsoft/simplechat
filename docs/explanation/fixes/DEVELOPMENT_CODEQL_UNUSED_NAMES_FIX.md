# Development CodeQL Unused Names Fix

**Issue:** CodeQL reported seven note-level alerts on the `Development` branch that are not on `Staging`: six `py/unused-import` and one `py/unused-local-variable`. They would appear on the next Development to Staging pull request, where the rule is zero open alerts.

**Root cause:** Two application modules imported a name they do not use themselves. One of the two names was still imported from there by another module. One functional test assigned a module to a local variable and never read it. Four browser tests imported a pytest fixture that is requested only by name, so nothing in the file referenced the imported name.

**Fixed in version: 1.0.412**, with the follow-up in **1.0.415**

## Technical details

### Files modified

| File | Rule | Change |
|---|---|---|
| `application/single_app/functions_workflow_runner.py` | `py/unused-import` | Removed `WorkflowSuspended` from the `functions_workflow_execution` import. |
| `application/single_app/functions_orchestration_workflow_context.py` | `py/unused-import` | Removed `WORKFLOW_WEB_TASK_KINDS` from the `functions_orchestration_registry` import. |
| `application/single_app/functions_orchestration_workflows.py` | | Imports `WORKFLOW_WEB_TASK_KINDS` from `functions_orchestration_registry`, which defines it, instead of through the workflow context module. |
| `functional_tests/test_orchestration_existing_workflow_answer.py` | `py/unused-local-variable` | Removed the unread `context` module import. The registry assertion beside it is unchanged. |
| `ui_tests/test_m365_pending_action_cards.py` | `py/unused-import` | Kept `m365_browser`, which the imported `ui` fixture takes by name, and listed it in `IMPORTED_FIXTURES`. |
| `ui_tests/test_m365_pending_action_cards.py` (1.0.415) | `py/unused-import` | Listed `ui` in `IMPORTED_FIXTURES` too. The alert named `ui`, which tests take only as a parameter, so it stayed open after 1.0.412. |
| `ui_tests/test_content_screening_classic.py` | `py/unused-import` | Kept `connect_options` and listed it in `IMPORTED_FIXTURES`. |
| `ui_tests/test_admin_shared_ai_connections_classic.py` | `py/unused-import` | Kept `connect_options` and listed it in `IMPORTED_FIXTURES`. |
| `ui_tests/test_v2_group_document_collaboration.py` | `py/unused-import` | Kept `connect_options` and listed it in `IMPORTED_FIXTURES`. |
| `functional_tests/cosmos_response_boundaries.json` | | New module digest and a review sentence for the 18 storage owners in the two application modules. Their bodies are unchanged. |
| `functional_tests/test_orchestration_agent_document_type_fix.py`, `functional_tests/test_orchestration_seeded_agent_preference_fix.py` | | Not a CodeQL alert. Each asserted a "Before 0.261.x" troubleshooting row in `docs/admin/orchestration.md` that the documentation removed on purpose, so both failed on `Development`. Those assertions are gone; the fix document assertions stay. |
| `application/single_app/config.py` | | Version. |

### Code changes

- `WorkflowSuspended` had no importer through the workflow runner. `WORKFLOW_WEB_TASK_KINDS` had one through the workflow context module, `functions_orchestration_workflows.py`, which now takes it from the registry. The registry and both modules are in the same import band, and the workflow context module already loads the registry, so no new cycle is possible.
- `connect_options` is the fixture pytest-playwright's browser fixture takes by name, so the import has to stay. `IMPORTED_FIXTURES = (connect_options,)` is the form other browser tests already use to reference such a fixture.
- No behavior changes.

## Validation

- The five changed test files, and the 27 functional test files that load the workflow proposal module and failed in the first CI run, were run one process per file.
- The repository-wide checks were run: names before assignment, fixed `log_event` messages, import layering, the known-failures list, and the Cosmos document boundary inventory.
- Before: seven alerts open on `Development` and not on `Staging`. After 1.0.412: one, for `ui`, which 1.0.415 addresses.
