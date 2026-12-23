# Import Layering: Orchestration Step Contracts Fix

**Version: 1.0.306**

Fixed in version: **1.0.306**, recorded in `application/single_app/config.py`.

## Issue

Eight links on the import layering guard's allow-list (`functional_tests/import_layers.json`) were
orchestration modules that imported a module which imports them back:

| Importer | Imported | What it took |
|---|---|---|
| `functions_orchestration_adapters` | `functions_orchestration_composition` | `adapter_compose` |
| `functions_orchestration_adapters` | `functions_orchestration_document_transform` | `adapter_document_inspect`, `adapter_document_transform` |
| `functions_orchestration_composition` | `functions_orchestration_document_transform` | the transformation preparation |
| `functions_orchestration_registry` | `functions_orchestration_images` | `image_generation_readiness` |
| `functions_orchestration_registry` | `functions_orchestration_native_results` | the native argument schema and output specs |
| `functions_orchestration_schema` | `functions_orchestration_native_results` | the native argument validator and its error |
| `functions_orchestration_workflow_run_wait` | `functions_orchestration_schema` | `workflow_run_catalog_entry` |
| `functions_orchestration_workflow_runs` | `functions_orchestration_workflow_results` | the results reader's outcome |

## Root cause

Each of these pieces lived in a module that also imports the caller:

- The compose step and the document transformation steps imported the adapters module back for
  `resolve_context_source_manifest`, and the compose step imported the document transformation
  module for the preparation of a transformation.
- The image readiness check and the native computation contract lived in the step modules, which
  import the checkpoint store, which imports the registry.
- The saved workflow catalog lookup lived in the plan checks, which import the run waits.
- The workflow results module imported the workflow runs module back for the wait outcomes and their
  text.

## Technical details

This is part A of stages 7 to 9 of the import layering plan. Every link moved down: the pieces each
caller took from the module that imports it back moved into a new module below both. No function was
passed in and no hook was added.

### What moved

| New module | Holds | From | Band |
|---|---|---|---|
| `functions_orchestration_source_manifest` | `resolve_context_source_manifest` and the context readers it uses (`_ctx`, `_text`, `_string_list`, `_public_workspace_ids`, `_document_scope`, `_selection_mode`) | `functions_orchestration_adapters` | services |
| `functions_orchestration_transform_preparation` | `TRANSFORM_MODES`, `TRANSFORM_POLICY`, `transform_preparation_context`, `validate_transform_preparation` | `functions_orchestration_document_transform` | base |
| `functions_orchestration_native_results_contracts` | `NativeOrchestrationBridgeError`, its messages, `native_orchestration_arguments_schema`, `native_orchestration_output_specs`, `validate_native_orchestration_arguments` | `functions_orchestration_native_results` | base |
| `functions_orchestration_image_readiness` | `image_generation_readiness` | `functions_orchestration_images` | services |
| `functions_orchestration_workflow_run_catalog` | `workflow_run_catalog_entry` | `functions_orchestration_schema` | base |
| `functions_orchestration_workflow_run_outcomes` | the run step statuses, the wait outcomes and `workflow_run_wait_text` | `functions_orchestration_workflow_runs` | base |
| `functions_image_edit_capability` | `resolve_image_edit_capability`, the edit modes, `image_api_version_supports_edit`, `ImageEditError`, `_open_image` and the image size limits | `functions_image_edit` | base |

The image edit capability module is the same one part B of the plan adds (PR 2312), taken unchanged so
the two pull requests agree. The readiness check reads the edit capability from it instead of from
`functions_image_edit`, which reaches the operations layer and, through it, the registry and the
planning context. The other readers of the moved names (`functions_chat_image_references`,
`functions_image_generation`, `functions_image_instruction_options`, `functions_orchestration_images`,
`functions_orchestration_schema` and `route_backend_v2`) read them from the new module too.

With the source manifest below them, the compose and transformation steps no longer import the
adapters, so the adapters' on-demand loading of those steps (`get_adapter`) points down.

The old modules keep no alias: each imports back only the moved names it uses itself. Every other
application module that imported a moved name now imports it from its new module:
`functions_orchestration_execution`, `functions_orchestration_executor`,
`functions_orchestration_context` and `functions_orchestration_workflow_context`. One importer is left
for the part that owns it: `functions_orchestration_bootstrap` still imports
`validate_native_orchestration_arguments` from `functions_orchestration_native_results`, which binds the
same function.

Imports that ran inside a function still do, now from the new module. The two in
`functions_orchestration_workflow_results` that read the wait outcomes moved to the top of the file,
because the new module imports nothing.

`NativeOrchestrationBridgeError` has three subclasses in `functions_orchestration_native_results`
(`EngineFaultError`, `FilterOutsideDataRangeError`, `CalculationBoundError`). They stay there and
subclass the one class; none of them assigns an attribute the base class sets.

### Behaviour

Unchanged. A syntax-tree comparison of the 1,350 definitions in the 20 changed and new modules
against Development finds 14 that differ:

- 12 functions differ only in the module an import inside them names, or in an import that moved to
  the top of the file.
- `workflow_run_catalog_entry`'s docstring now says where it lives and why.
- `functions_orchestration_workflow_runs.__all__` no longer lists the nine moved constants.

No `log_event` message, level or `extra` changed; the two image readiness messages moved with their
function. The golden fixtures are unchanged.

### Guards

`test_orchestration_contracts_layering.py` (new) checks that the eight links stay off the
allow-list, that the compose and transformation steps do not import the adapters, that the registry
and the schema do not import the step modules, that each moved definition has one copy, that no
application module imports a moved name through its old module (apart from the one importer above),
and that the bridge error's subclasses share the one base class.

### Files modified

- New: the six modules above and `functional_tests/test_orchestration_contracts_layering.py`.
- `functions_orchestration_adapters.py`, `functions_orchestration_composition.py`,
  `functions_orchestration_document_transform.py`, `functions_orchestration_native_results.py`,
  `functions_orchestration_images.py`, `functions_orchestration_registry.py`,
  `functions_orchestration_schema.py`, `functions_orchestration_workflow_run_wait.py`,
  `functions_orchestration_workflow_runs.py`, `functions_orchestration_workflow_results.py`,
  `functions_orchestration_context.py`, `functions_orchestration_workflow_context.py`,
  `functions_orchestration_execution.py`, `functions_orchestration_executor.py`.
- `functional_tests/import_layers.json`: seven new modules; ten links removed (the eight above,
  `functions_image_generation` -> `functions_simplechat_operations` and `functions_image_edit` ->
  `functions_image_instruction_options`, which no longer close a cycle).
- `functional_tests/cosmos_response_boundaries.json`: 19 owners in five edited modules and two inline
  test doubles were re-reviewed; only their module or import fingerprints changed.
- Tests: four patches of `image_generation_readiness` now patch the readiness module, and two tests
  that imported a moved function import it from its new module. The research test support loads the
  catalog lookup for the schema it rebuilds from source. The image tests that patch or read the edit
capability and the image size limits use the capability module.
- Docs: `IMPORT_LAYERING_GUARD.md`, `CHAT_ORCHESTRATION_WORKFLOWS_ROADMAP.md` and `V2_INLINE_IMAGE_EDITING.md`.

## Validation

- `test_import_layering.py`: 23 allow-listed links (33 before), none added.
- `test_orchestration_contracts_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- `scripts/check_names_before_assignment.py`: no unbound name.
- The golden fixtures are unchanged.
