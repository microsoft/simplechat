# Module All Exports Fix

**Version:** 1.0.206

## Issue

1.0.198 gave `config.py` an explicit `__all__` and cleared its `py/polluting-import` notes. CodeQL still reported the same note for the 100 star imports of four other modules, each of which had no `__all__`:

| Module | Star imports |
|---|---|
| `functions_authentication` | 47 |
| `functions_settings` | 40 |
| `functions_documents` | 8 |
| `functions_logging` | 5 |

```
Import pollutes the enclosing namespace, as the imported module functions_settings does not define '__all__'.
```

## Root Cause

Without `__all__`, `from X import *` copies every public name `X` binds: its own functions and constants, everything it imports for itself, and everything it received through its own star imports. These four modules star-import `config` and each other, so one star import passed on hundreds of names. `from functions_documents import *` copied 1,124 names, of which `functions_documents.py` defines 188.

A static scan of every application module found which of those names other modules really use:

- 151 are the four modules' own definitions: 25 in `functions_authentication`, 87 in `functions_settings`, 36 in `functions_documents` and 3 in `functions_logging`.
- 53 uses in 23 modules relied on a name that only passed through one of the four: a standard-library module (`logging` in 10 modules, `os` in 7, `json` in 5, `base64`, `re`, `threading`, `time`), `log_event` and `debug_print`, `get_settings` and `enabled_required` (from `functions_settings`, reaching `functions_documents` and five `route_*` modules through `from functions_authentication import *`), and a few document-access, content-screening, rate-limit and admin-settings helpers.

## Technical Details

### Files Modified

- `application/single_app/functions_authentication.py`, `functions_settings.py`, `functions_documents.py`, `functions_logging.py`: `__all__`. `functions_authentication.py` and `functions_documents.py` also import names they used through a star import.
- 21 more application modules, imports only: `functions_content.py`, `route_backend_agents.py`, `route_backend_collaboration.py`, `route_backend_documents.py`, `route_backend_group_documents.py`, `route_backend_groups.py`, `route_backend_plugins.py`, `route_backend_public_documents.py`, `route_backend_public_workspaces.py`, `route_backend_retention_policy.py`, `route_backend_settings.py`, `route_backend_tts.py`, `route_backend_user_agreement.py`, `route_backend_users.py`, `route_external_public_documents.py`, `route_frontend_admin_settings.py`, `route_frontend_agents.py`, `route_frontend_chats.py`, `route_frontend_profile.py`, `route_frontend_workspace.py`, `swagger_wrapper.py`.
- `application/single_app/config.py`: version, and the `__all__` comment names the renamed guard test.
- `functional_tests/test_config_all_exports.py` renamed to `functional_tests/test_module_all_exports.py` and extended.
- `functional_tests/cosmos_response_boundaries.json`: module fingerprints.
- `functional_tests/test_support/app_stubs.py`: the stub `functions_settings` has `enabled_required`.
- `functional_tests/test_model_endpoint_capacity_save_validation.py`: drops a patch of a name the admin settings route no longer has.

### `__all__`

Each of the four modules defines `__all__` as a sorted literal list right after its imports. It lists exactly the module's own definitions that another module takes through a star import, `from X import NAME` or `X.NAME`. Imports are never listed.

Each of the 23 modules that used a name that only passed through one of the four now imports it directly, on the line above its first star import. That keeps the order rule from 1.0.198: a test that installs a fake module without `__all__` still overrides the real name, as before. Apart from import lines and the `__all__` lists, no code changed.

### Import order

A star import below a module's own import replaces that name when it provides it. `functions_documents.py` star-imports `functions_settings` and then `functions_search`, which has no `__all__` and passes on `functions_content`'s own `get_settings`, a wrapper that calls `functions_settings.get_settings`. Before this change `functions_authentication`, star-imported later still, passed on the real `get_settings` and won. So `functions_documents.py` imports `get_settings` from `functions_settings` after its last star import, which keeps the binding it had. CodeQL reports that line as a cyclic import; it is the same `functions_documents` and `functions_settings` cycle that the module's existing star import of `functions_settings` already carries.

The direct imports in the other modules sit above their first star import, as in 1.0.198, so a test fake still wins. Where a later star import passes on the same name, it is the same module or function, which the guard checks.

### Star-import chains

`__all__` also stops a module from passing on names it received through its own star imports. `functions_authentication` star-imports `functions_settings`, so `route_backend_agents.py` used to get `enabled_required` through `from functions_authentication import *`. Now `functions_authentication` passes on only its 25 names, so `route_backend_agents.py` imports `enabled_required` from `functions_settings` itself. The guard checks every such chain.

### Startup safety

With `__all__`, `from X import *` raises `AttributeError` if a listed name is not bound. Every listed name is bound on every path through its module. The guard test checks this.

### Guard test

`functional_tests/test_module_all_exports.py` (was `test_config_all_exports.py`) now checks `config` and the four modules. It still reads the source with `ast` and `symtable` and never imports a module, so it runs offline. For each checked module it fails when:

- `__all__` is missing, is not a literal list of strings, or lists a name twice;
- a listed name is not bound on every path, or is one the module binds by import;
- another module uses one of the module's own names through a star import, `from X import NAME` or `X.NAME` and it is not listed;
- a listed name has no user.

It also fails when any module loses a name it used to reach through a chain of star imports: it resolves every use twice, once as if the checked modules had no `__all__` and once with every `__all__`. Each resolution follows the import order, as Python does (the last module-level binding of a name wins, so a star import below a module's own import replaces it), and follows `from X import NAME` and `import X` lines to the module that defines the name, or to the outside package for names like `logging`. A use that resolves to a different definition, or to none, is reported with the module that has to import it.

The inline self-tests cover the 1.0.198 cases and a two-module chain: a name defined in `module_a` that reached `module_c` through `module_b`'s star import is reported once `module_b` has an `__all__`, and passes once `module_c` imports it.

### Tests

Two tests relied on a name reaching a module through a star-import chain:

- `test_support/app_stubs.py` installs a stub `functions_settings` with six functions. Route modules imported under it still got `enabled_required` through the real `functions_authentication`, which had been imported earlier with the real `functions_settings`. Now `functions_authentication` passes on only its own names, so `route_backend_documents.py` failed to register its routes in `test_orchestration_attachment_native_evidence.py`. The stub now has `enabled_required`, the same gate as the real one, reading the stub's own settings.
- `test_model_endpoint_capacity_save_validation.py` patched `route_frontend_admin_settings.get_audio_runtime_capabilities`. The route stopped calling it when the admin page's runtime probe became non-blocking; the name only reached it through `from functions_documents import *`. The patch had no effect and is removed.

### Cosmos boundaries

The changed modules hold 110 Cosmos storage owners. Each owner's boundary (points, queries and batches) is unchanged; only `module_sha256` moved. Their reviews are kept with a 1.0.206 note, and the 9 source-reviewed owners among them have their `source_review_baseline` digest updated.

## Validation

- `test_module_all_exports.py`:
  - on the unchanged tree it fails with 155 problems: no `__all__` in the four modules and 151 names to list;
  - with only the four `__all__` lists added, it fails with 43 lost names across the other 21 modules;
  - after the import changes it passes (config 103, functions_authentication 25, functions_settings 87, functions_documents 36, functions_logging 3).
- `check_cosmos_response_boundaries.py`: 0 review gaps (1,160 owners, 458 doubles).
- Full functional suite on Windows, one pytest process per file (12 at a time): 2,174 of 2,185 files passed. Of the 11 that failed:
  - five are known local-only failures that also failed without the 1.0.198 change (`test_appinsights_streaming_context.py`, `test_dependency_upgrade_compatibility.py`, `test_group_document_collaboration.py`, `test_workflow_flow_inspection.py`, `test_workflow_repeat_execution.py`);
  - four pass when run two at a time with a longer file limit (`test_m365_runtime_imports.py`, `test_orchestration_document_loader_reliability.py`, `test_orchestration_harness_execution.py`, `test_orchestration_workflow_handoff_imports.py`);
  - two were the test fixes above (`test_model_endpoint_capacity_save_validation.py`, `test_orchestration_attachment_native_evidence.py`), which pass after them.
- The only missing-name errors in the full run were those two.

| | Before | After |
|---|---|---|
| Names `from functions_authentication import *` copies | 691 | 25 |
| Names `from functions_settings import *` copies | 625 | 87 |
| Names `from functions_documents import *` copies | 1,124 | 36 |
| Names `from functions_logging import *` copies | 13 | 3 |
| Modules relying on a name passed through one of the four | 23 | 0 |
| CodeQL `py/polluting-import` notes for these modules | 100 star imports | 0 expected |

About 77 star imports of other modules without `__all__` remain (mostly `functions_content`, `functions_prompts`, `functions_public_workspaces`, `functions_group`, `functions_search`, `functions_activity_logging`, and the `route_*` modules `app.py` star-imports). The same treatment and the same guard would clear them.
