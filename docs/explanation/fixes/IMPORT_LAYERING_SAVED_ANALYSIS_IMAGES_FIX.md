# Import Layering: Saved Analyze and Images Fix

**Version: 1.0.402**

Fixed in version: **1.0.402**, recorded in `application/single_app/config.py`.

## Issue

Saved Analyze, the chat operations, image generation and image editing imported modules that import
them. Eight such links were on the import layering guard's allow-list
(`functional_tests/import_layers.json`):

| Importer | Imported |
|---|---|
| `functions_saved_analysis` | `functions_simplechat_operations`, `functions_workflow_reporting`, `functions_workflow_runner` |
| `functions_simplechat_operations` | `functions_workflow_runner` |
| `functions_image_edit` | `functions_image_generation`, `functions_image_instruction_options`, `functions_simplechat_operations` |
| `functions_image_generation` | `functions_simplechat_operations` |

The same change also removes the operations path that kept
`functions_generated_artifact_sources` → `functions_workflow_artifacts` needed. The other path, an
import of `generated_chat_artifact_address`, moves to its own module in a separate change. Whichever
of the two lands second drops that link from the list.

## Root cause

- Saved Analyze imported the workflow task run item id from the workflow runner, which imports saved
  Analyze.
- Workflow reporting imported the report checks (`_report_json`, `_report_ref_key`,
  `_report_numbers_supported`) from saved Analyze, and saved Analyze imports reporting to explain a
  workflow's records.
- `format_saved_analysis` imported the generated analysis uploader and the chat artifact deletion
  from the chat operations when its caller passed none. The operations reach saved Analyze.
- The chat operations imported the alert signal scope from the workflow runner, which imports the
  operations.
- Image generation and image editing imported the chat image upload from the operations, which
  reach both through the image tools.
- Image generation and image instruction options imported the edit capability and the shared image
  size limits from `functions_image_edit`, which imports both of them.
- The workflow artifact exports imported the generated file uploader from the operations when their
  caller passed none. The operations import the generated artifact sources, which import the
  artifact exports.

## Technical details

This is the second group of part B of stages 7 and 8 of the import layering plan.

### What moved

| New module | Holds | From | Band |
|---|---|---|---|
| `functions_workflow_task_run_items` | `_workflow_task_run_item_id` | `functions_workflow_runner` | base |
| `functions_saved_report_checks` | `_report_json`, `_report_ref_key`, `_report_numbers_supported` | `functions_saved_analysis` | services |
| `functions_workflow_alert_signals` | the alert signal context, `workflow_alert_signal_scope`, `is_workflow_alert_signal_scope_active`, `record_workflow_alert_signal`, `get_workflow_alert_signals` | `functions_workflow_runner` | services |
| `functions_chat_image_uploads` | `upload_chat_image_bytes_for_user`, `_normalize_chat_image_file_name` | `functions_simplechat_operations` | services |
| `functions_image_edit_capability` | `resolve_image_edit_capability`, `image_api_version_supports_edit`, `ImageEditError`, `_open_image`, the `IMAGE_EDIT_MODE_*` constants, `MIN_IMAGE_EDIT_API_VERSION`, `MAX_SOURCE_IMAGE_BYTES`, `MAX_IMAGE_PIXELS` | `functions_image_edit` | base |

Each definition moved unchanged, with one exception. `functions_chat_image_uploads` reads the clients
and the chat container name as `config.<name>`, so it does not repeat the mutable-attribute import that
code scanning flags in the operations module. These are the same objects at every call. The runner,
the operations and the image editor import back the names they use themselves. No alias is kept:
every other importer names the new module. That includes the function-local imports in
`functions_orchestration_schema` and `functions_orchestration_images`.

### Passed in

Each argument below is required and keyword-only, with no default. Every application caller passes it:

| Function | Argument | Callers |
|---|---|---|
| `functions_saved_analysis.format_saved_analysis` | `upload_artifact`, `delete_artifact` | `functions_workflow_runner` (saved Analyze format task) and `route_backend_chats` (saved Analyze chat format request). Both pass `upload_generated_analysis_artifact_for_current_user` and `delete_generated_chat_artifact_for_current_user` from the operations, the two functions saved Analyze used to import. |
| `functions_workflow_artifacts.materialize_workflow_saved_output` | `upload` | `functions_workflow_runner` (saved-output publication) |
| `functions_workflow_artifacts.materialize_workflow_file_output` | `upload` | `functions_workflow_runner` (file task) |
| `functions_workflow_artifacts.materialize_workflow_merged_file` | `upload` | `functions_workflow_runner` (Merge task) |

The workflow runner passes `upload_generated_file_artifact_stream_for_user` from the operations, the
uploader the export functions used to import.

### Behaviour

Unchanged. Saved Analyze exports, workflow reports, alert signals, chat images, image edits and
workflow files are produced by the same code, in the same order and with the same arguments.

### Guards

`test_saved_analysis_image_layering.py` (new) checks:

- the eight links stay off the list;
- the modules above are not imported in any function;
- each moved definition has one copy, and no module imports a moved name through its old module;
- the passed-in arguments are keyword-only with no default;
- every application call passes them.

### Files modified

- New: the five modules above.
- Application: `functions_workflow_runner.py`, `functions_saved_analysis.py`,
  `functions_workflow_reporting.py`, `functions_simplechat_operations.py`, `functions_image_edit.py`,
  `functions_image_generation.py`, `functions_image_instruction_options.py`,
  `functions_chat_image_references.py`, `functions_orchestration_images.py`,
  `functions_orchestration_schema.py`, `functions_workflow_artifacts.py`, `route_backend_chats.py`,
  `route_frontend_chats.py`, `route_backend_v2.py` and `route_backend_workflows.py`.
- `functional_tests/import_layers.json`: five new modules, eight links removed (34 to 26).
- `functional_tests/cosmos_response_boundaries.json`: two owners re-reviewed for the changes above,
  and module digests refreshed.
- Existing tests:
  - Tests that patch, stub, import or extract a moved definition use its new module. Harnesses that
    build the runner or a route from its source receive the names those modules now import.
  - Tests that call `format_saved_analysis` or a workflow artifact export pass the new arguments. The
    export tests pass the operations uploader looked up at call time, as the removed default did, so
    fixtures that replace it still reach it.

## Validation

- `test_import_layering.py`: 34 allow-listed links, none added.
- `test_saved_analysis_image_layering.py` and `test_orchestration_collaboration_layering.py` pass.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
