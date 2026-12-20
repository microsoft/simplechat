# Import Layering: Small Links Fix

**Version: 1.0.394**

Fixed in version: **1.0.394**, recorded in `application/single_app/config.py`.

## Issue

Seven links on the import layering guard's allow-list (`functional_tests/import_layers.json`) each
closed a cycle through one or two small pieces of code:

| Importer | Imported | Cycle |
|---|---|---|
| `functions_native_tabular_compute` | `functions_native_analysis_results`, `functions_tabular_generated_exports` | both import the compute contract |
| `functions_group_document_collaboration` | `functions_group_document_publication` | the publication adapter decides a request through collaboration |
| `functions_public_document_collaboration` | `functions_public_document_publication` | the same, for public workspaces |
| `runtime_usage` | `functions_activity_logging` | the activity logger builds its records from `runtime_usage` |
| `functions_legacy_action_management` | `semantic_kernel_plugins.plugin_health_checker` | the health checker reached the legacy action module through the SimpleChat operations |
| `conversation_memory_runtime` | `functions_m365_runtime` | the Microsoft 365 runtime reaches conversation memory through its file runtime |

## Root cause

- `build_native_tabular_compute_callback` sat in the import-safe compute contract, but it reads
  and writes through the tabular export engine and opens its result with the native results reader.
- The collaboration modules show a publication request with a view that lived in the publication
  adapters, which import collaboration.
- `emit_usage` and `usage_attempt` write through the activity logger, but sat in the bootstrap-free
  usage contract the logger imports.
- The plugin health checker took `SIMPLECHAT_DEFAULT_ENDPOINT` from the SimpleChat operations,
  which reach the workflow runner, the global actions and the legacy action module.
- Conversation memory checked a Microsoft 365 workflow's destination with checks that lived in the
  Microsoft 365 runtime, and read its blob client from the module the runtime imports.

## Technical details

This is part D of stage 7 of the import layering plan. Every piece moved whole, with no change to
its code.

| New module | Holds | From | Direction |
|---|---|---|---|
| `functions_native_tabular_compute_callback` | `build_native_tabular_compute_callback`, `_prepare_native_source` | `functions_native_tabular_compute` | up, above the engine and the results reader |
| `functions_group_document_publication_view` | `group_publication_view`, `_approval_available`, `_has_publication`, `_text_or_none` | `functions_group_document_publication` | down, below collaboration |
| `functions_public_document_publication_view` | `public_publication_view`, `_approval_available`, `_has_publication`, `_text_or_none` | `functions_public_document_publication` | down, below collaboration |
| `runtime_usage_recording` | `emit_usage`, `usage_attempt` | `runtime_usage` | up, above the activity logger |
| `functions_simplechat_endpoint` | `SIMPLECHAT_DEFAULT_ENDPOINT` | `functions_simplechat_operations` | down, to the base band |
| `functions_chat_memory_blob` | `get_chat_memory_blob_client` | `conversation_memory_runtime` | down |
| `functions_m365_workflow_access` | `_conversation_access`, `workflow_destination_access`, `load_current_workflow` | `functions_m365_runtime` | down, below the runtime and conversation memory |
| `functions_generated_artifact_address` | `generated_chat_artifact_address` | `functions_generated_artifact_sources` | down, to the base band |

`generated_chat_artifact_address` moved so the workflow artifacts no longer import the generated
artifact sources for it. The link from the sources to the workflow artifacts still closes through
the SimpleChat operations, which part B of stage 7 handles.

Every module that imported a moved name through its old module now imports it from the new one:
13 import statements in 13 modules. The old modules keep no alias. Each still imports only the moved
names it uses itself: the publication adapters `_approval_available`, the SimpleChat operations
`SIMPLECHAT_DEFAULT_ENDPOINT`, conversation memory `get_chat_memory_blob_client`, and the
Microsoft 365 runtime its three workflow access checks.

`emit_usage` still imports `log_runtime_usage` inside the function, so `action_usage`, which imports
the recorder at startup, still loads no part of the app's bootstrap.

### Test patches

A patch of a moved name on its old module would no longer reach a caller that reads the new module.
Twenty-five patches, stubs, calls and reads were pointed at the new modules:

- 8 patches of `build_native_tabular_compute_callback` and one of `_pin_native_source`, through the
  shared native compute fixtures, which now also hold the callback module.
- 7 calls of `_prepare_native_source` and `build_native_tabular_compute_callback`.
- 2 patches of `emit_usage`.
- 4 stubs that gave the Microsoft 365 routes `_conversation_access`.
- 3 reads of `generated_chat_artifact_address`.

Two fixtures that load the document modules fresh also load the publication view first, and one sets
its `publication` the way it already set the adapter's. The single-source check for the public
publication predicate reads the view module.

### Behaviour

Unchanged.

### Guards

`test_import_layering_small_links.py` (new) checks that the seven links stay off the allow-list,
that the separated modules do not import each other, that each moved definition has one copy, that no
module imports a moved name through its old module, and that the usage recorder loads the activity
logger only when it records.

### Files modified

- New: the eight modules above and `functional_tests/test_import_layering_small_links.py`.
- `functions_native_tabular_compute.py`, `functions_generated_artifact_sources.py`,
  `functions_group_document_publication.py`, `functions_public_document_publication.py`,
  `runtime_usage.py`, `functions_simplechat_operations.py`, `conversation_memory_runtime.py`,
  `functions_m365_runtime.py`.
- Importers of the moved names: `functions_tabular_analysis.py`,
  `functions_orchestration_native_results.py`, `functions_workflow_artifacts.py`,
  `functions_workflow_runner.py`, `functions_group_document_collaboration.py`,
  `functions_public_document_collaboration.py`, `action_usage.py`, `route_backend_plugins.py`,
  `semantic_kernel_plugins/plugin_health_checker.py`, `background_tasks.py`,
  `route_backend_m365.py`.
- `functional_tests/import_layers.json`: eight new modules, seven links removed.

## Validation

- `test_import_layering.py`: 16 allow-listed links, none added (23 on Development before it).
- `test_import_layering_small_links.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- The golden fixtures are unchanged.
