# Config All Exports Fix

**Version:** 1.0.198

## Issue

After 1.0.186 removed `config.py`'s unused imports, CodeQL reported 54 `py/polluting-import` notes on the Development to Staging pull request (#2184), one for each `from config import *`:

```
Import pollutes the enclosing namespace, as the imported module config does not define '__all__'.
```

They were accepted for the 1.0.187 release and left for this follow-up.

## Root Cause

`config.py` had no `__all__`, so `from config import *` copied every public name it bound into the importing module: its own settings, clients and Cosmos containers, and also everything `config.py` imported for itself.

A static scan of every module that star-imports `config` (55 top-level application modules, `semantic_kernel_plugins/log_analytics_plugin.py` and `functional_tests/test_public_workspace_statistics.py`) found 117 distinct names taken this way:

- 103 are `config.py`'s own definitions (95 values and containers, 8 functions).
- 14 are `config.py`'s own imports leaking through: `tempfile`, `time`, `re`, `base64`, `logging`, `mimetypes`, `BytesIO`, `Image`, `exceptions` (from `azure.cosmos`), `DefaultAzureCredential`, `AzureKeyCredential`, `ContentSafetyClient`, `DocumentIntelligenceClient` and `log_event`. 23 modules used them. 1.0.186 could not see these, because `config.py` still uses each one itself, so none was an unused import.

## Technical Details

### Files Modified

- `application/single_app/config.py`: `__all__` and version.
- 23 application modules, imports only: `app.py`, `functions_authentication.py`, `functions_collaboration.py`, `functions_content.py`, `functions_documents.py`, `functions_group.py`, `functions_public_workspaces.py`, `functions_settings.py`, `functions_workspace_branding.py`, `route_backend_conversation_export.py`, `route_backend_documents.py`, `route_backend_feedback.py`, `route_backend_group_documents.py`, `route_backend_groups.py`, `route_backend_public_documents.py`, `route_backend_public_workspaces.py`, `route_backend_safety.py`, `route_backend_search.py`, `route_backend_settings.py`, `route_backend_users.py`, `route_external_public_documents.py`, `route_frontend_authentication.py`, `route_frontend_chats.py`.
- `functional_tests/test_config_all_exports.py` (new).
- `functional_tests/test_action_app_identity_endpoint_hardening.py`: its config stub skips dunder names.
- `functional_tests/cosmos_response_boundaries.json`: module fingerprints.

### `__all__`

`config.py` now defines `__all__` as a literal list of the 103 names, grouped by area (version and Flask settings, file types, sign-in, cloud endpoints, clients and storage, Cosmos containers). It sits right after the imports.

The 14 leaked imports are not in `__all__`. Each of the 23 modules that used one now imports it directly, on the line above its `from config import *`. Listing them in `__all__` would have cleared the CodeQL notes while keeping the pollution they describe, and the next change to `config.py`'s own imports would have broken those modules again.

The new import goes above the star import on purpose. Many tests install a fake `config` module without `__all__`, and some put their own `exceptions` or credential classes on it. With the real import first, the fake still wins in those tests, as before. In the application, `config` no longer exports these names, so nothing replaces the module's own import.

Nothing else changed. `ffmpeg_bin.init()` still runs when `config.py` is imported. Star imports stay star imports, so no `py/import-of-mutable-attribute` alert is added.

### Startup safety

With `__all__`, `from config import *` raises `AttributeError` if a listed name is not bound. Every one of the 103 names is bound on every path through `config.py`. The only name bound in one branch only, `base_authority`, is not exported. The guard test checks this.

### Guard test

`functional_tests/test_config_all_exports.py` reads the source with `ast` and `symtable` and never imports `config.py`, so it runs offline. It fails when:

- `__all__` is missing, is not a literal list of strings, or lists a name twice;
- a listed name is not bound on every path through `config.py`;
- a listed name is one `config.py` binds by import (the message says to import it in the module that uses it);
- a module that star-imports `config`, directly or through another module's star import, uses a `config` name that is not listed;
- a listed name has no user.

A use is a free global name, `from <module> import NAME` or `<module>.NAME` where that module gets the name from `config`, or a literal `globals().get('NAME')` / `globals()['NAME']`. A second test runs the resolver on small inline sources, so a bug in the resolver cannot make the guard pass by mistake.

### Tests

The one config stub that copies every name it finds in `config.py`'s source (`test_action_app_identity_endpoint_hardening.py`) would have set `__all__` to a `MagicMock`. Iterating a `MagicMock` yields nothing, so a star import from that stub would have imported no names. The stub now skips dunder names.

### Cosmos boundaries

The 23 modules hold 161 Cosmos storage owners. Each owner's boundary (points, queries and batches) is unchanged; only `module_sha256` moved. Their reviews are kept with a 1.0.198 note, and the 19 source-reviewed owners among them have their `source_review_baseline` digest updated.

## Validation

- Full functional suite on Windows, one pytest process per file (16 at a time): 2,139 of 2,177 files passed. The 38 that failed were run again three at a time: 26 passed. The 12 left are the known local-only failures (`test_dependency_upgrade_compatibility.py` needs `redis_entraid`, `test_appinsights_streaming_context.py` fails its telemetry cleanup) and files that time out on this machine (subprocess import probes, long orchestration, workflow and group document files). Each was also run on the commit before this change. Five fail there the same way (the two above, `test_group_document_collaboration.py`, `test_workflow_flow_inspection.py`, `test_workflow_repeat_execution.py`). The other seven pass on this branch when run alone or two at a time with a longer file limit.

- `test_config_all_exports.py`:
  - on the unchanged tree it fails with "config.py has no `__all__`", 103 names to add and the 14 leaked imports;
  - with only `__all__` added, it fails on the 14 leaked imports across the 23 modules;
  - after the import changes it passes.
- `check_cosmos_response_boundaries.py`: 0 review gaps (1,157 owners, 456 doubles).

| | Before | After |
|---|---|---|
| `config.py` `__all__` | none | 103 names |
| Names a star import copies | every public name `config.py` binds (302) | the 103 |
| `config.py` imports reaching other modules | 14, used by 23 modules | none |
| CodeQL `py/polluting-import` notes | 54 | 0 expected |
