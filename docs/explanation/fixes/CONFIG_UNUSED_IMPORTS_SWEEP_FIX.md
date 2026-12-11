# Config Unused Imports Sweep Fix

**Version:** 1.0.186

## Issue

The Development to Staging pull request (#2184) kept raising new CodeQL `py/unused-import` alerts in `config.py`, a few at a time:

- `jwt` and `pandas` (fixed in 1.0.181)
- `ffmpeg_py` and `glob` (fixed in 1.0.185)
- `subprocess`, `traceback` and `xlrd` (alerts 5865, 5866 and 5867)

Each fix changed `config.py`, and CodeQL then reported the next few. This fix clears every remaining import in `config.py` that config itself does not use, in one change.

## Root Cause

`config.py` imported 64 names that it never used. Over time it had become a shared import list: other modules ran `from config import *` and used `request`, `jsonify`, `datetime`, `uuid`, `CosmosResourceNotFoundError` and the rest without importing them. CodeQL does not count a use through a star import, so in `config.py` every one of those imports reads as unused.

## Technical Details

### How the Sweep Was Done

1. **Unused names.** Every import binding in `config.py` that no expression in `config.py` uses. There were 64.
2. **Who reads them.** Every module in `application/single_app` that sees `config`'s names through a star import, directly or through another module's star import (59 modules). For each one, Python's `symtable` lists the names a scope reads from module globals and the module does not bind itself. This is scope-aware, so a name imported locally inside one function does not count.
3. **No clashes.** For each module and name, every star source it reads was checked to bind that name to the same object `config` did. None bound a different object, so a direct import resolves to exactly what the module saw before, wherever it is placed.
4. **Move.** Each module that read a name now imports it from its real source, directly after its `from config import *` line, or after its first star import if it has no `config` one. 53 application modules and `test_public_workspace_statistics.py` changed. `route_backend_thoughts.py` and `route_backend_workflows.py` imported `CosmosResourceNotFoundError` by name from `config`, and now import it from `azure.cosmos.exceptions`. `route_backend_workflows.py` also imported `cosmos_conversations_container` by value from `config`, which CodeQL flags as an import of a mutable attribute. It now uses `import config` and reads `config.cosmos_conversations_container` at call time, like the other modules that read containers without a star import.
5. **Drop.** 15 names had no reader and are removed outright: `AzureError`, `DocumentAnalysisClient`, `IndexDocumentsBatch`, `LROPoller`, `RateLimitError`, `SearchFieldDataType`, `SearchIndex`, `ServiceRequestError`, `Session`, `TextCategory`, `Thread`, `openpyxl`, `subprocess`, `uuid4` and `xlrd`.
6. **Use before binding.** The `symtable` check counts a name as bound if the module binds it anywhere. `app.py` called `Session(app)` at import, 40 lines before its own `from flask_session import Session`, so that call relied on `config`. A second pass compared every name used at import time with where the module first binds it, and this was the only such case. `app.py` now imports `Session` in its top import block, and the later repeated import is removed.

### Behavior Kept

- `config.py` still imports `ffmpeg_binaries as ffmpeg_bin` and runs `ffmpeg_bin.init()`, along with every import it uses itself (`os`, `json`, `logging`, `mimetypes`, the Azure clients it builds, and so on).
- No application code changed apart from import lines.

### Files Modified

- `application/single_app/config.py`: 64 imported names removed; version 1.0.186.
- 53 modules in `application/single_app` (`app.py`, `functions_*.py`, `route_*.py`) import the names they use directly.
- `functional_tests/test_public_workspace_statistics.py` uses names it took from `from config import *`, and now imports them directly.
- Two tests set fakes on a stub `config` that the module now imports from its real source. Each sets the fake on the loaded module instead:
  - `test_user_profile_idor_authorization.py`: `request`, `session` and `jsonify`.
  - `test_personal_prompt_helper_user_id_fix.py`: `CosmosResourceNotFoundError`.
- `functional_tests/test_support/workflow_result_offline_app.py` patched `route_backend_chats.AzureOpenAI` with a guard that fails if a workflow-result question reaches the normal chat model. The route only had that name through `from config import *` and never called it, so the guard could never fire. The guard now patches `functions_model_endpoint_runtime.AzureOpenAI`, where the chat route builds its normal client, and every test that uses the harness passes with it active.
- `test_workflow_loop_inputs.py` stubs `azure.core` and gave `functions_search.py` a `VectorizedQuery` stand-in on its stub `config`. `functions_search.py` now imports `VectorizedQuery` from `azure.search.documents.models`, so the stand-in is placed on a stub of that module. The import stays at the top of the module that uses it. `test_workflow_document_selection.py` runs the same setup as a fixture, and its failure had left the stubbed `azure.core` in place for later tests.
- `test_workflow_authoring_sdk_boundaries.py` patches the conversations container on `config` instead of on `route_backend_workflows`.
- `functional_tests/test_retention_policy_notfound_handling.py` checked that `config` exported `CosmosResourceNotFoundError`. It now checks that the retention policy module imports it from `azure.cosmos.exceptions`.
- `functional_tests/cosmos_response_boundaries.json`:
  - 320 owners in 30 modules have a new `module_sha256`. Each owner's own boundary digest, points, queries and batches are unchanged, so its review is kept with a 1.0.186 re-review note.
  - 41 of those owners are source-reviewed. Each had a `source_review_baseline` digest equal to its old boundary, and that digest is updated to the new boundary.
  - The harness's `Container` double changed only in `imports_sha256`, and its review is kept with a note.
  - The two `route_backend_workflows.py` conversation loaders now read through `config.cosmos_conversations_container`. Their `read_item` call and response handling are unchanged, and their owner-runtime evidence test passes, so their reviews are kept with a note that says so.

## Validation

- **Re-analysis after the change:**
  - `config.py` has no unused import bindings left.
  - No module in the star-import chain reads a moved name that it, or one of its star sources, does not bind.
  - No module imports a moved name from `config` by name.
- **pyflakes:** "imported but unused" in `config.py` went from 64 to 0, and no other changed file gained one.
- **Cosmos boundaries:** `check_cosmos_response_boundaries.py` reports 0 review gaps (1,157 owners, 456 doubles).
- **Tests, one process per file:**
  - Every functional test that puts a stub `config` module in place, or uses a harness that does (321 files).
  - Every test that patches a name an application module stopped exposing.
  - The Cosmos boundary contract run.
  - Every test that uses `workflow_result_offline_app.py`.
  - After the fixes above, they pass except three files that fail the same way on unchanged Development in this environment: `test_ai_connection_embedding_runtime.py`, `test_image_generation_sdk_http.py` and `test_run21_provider_condition_policy.py`.

| | Before | After |
|---|---|---|
| Unused imports in `config.py` | 64 (CodeQL reports them a few at a time) | 0 |
| Where modules get `request`, `jsonify`, `datetime` and the rest | `from config import *` | their own imports |
| `ffmpeg_bin.init()` at `config` import | runs | runs |
