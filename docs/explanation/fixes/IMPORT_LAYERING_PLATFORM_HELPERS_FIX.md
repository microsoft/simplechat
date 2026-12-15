# Import Layering: Shared Helpers Fix

**Version: 1.0.236**

Fixed in version: **1.0.236**, recorded in `application/single_app/config.py`.

## Issue

Seven helper modules that many others build on imported the modules built on top of
them, mostly from inside functions. Twenty such links were on the import layering
guard's allow-list (`functional_tests/import_layers.json`):

| Link | What crossed |
|---|---|
| `content_screening.access` → `functions_documents` | where a document's file is stored, and its ordered chunks |
| `content_screening.access` → `functions_collaboration` | the check that a person takes part in a conversation |
| `content_screening.access` → `functions_document_provenance` | the origin checks and the coarse origin kind |
| `content_screening.access` → `functions_chat_content_review`, `functions_generated_artifact_sources` | the two steps that clean stored history |
| `functions_mixed_source_orchestration` → `functions_documents`, `functions_search_service` | where a document's file is stored; the document lookup |
| `functions_artifact_publication_readiness` → `functions_documents` | the search client for a document's scope |
| `functions_model_endpoint_urls` → `functions_model_endpoint_validation` | the endpoint error, and the rule that picks the inference API |
| `functions_export_visuals` → `functions_chart_export`, `functions_mermaid_export`, `functions_tex_export` | the three renderers |
| `functions_generated_file_exports` → `functions_simplechat_operations` | writing Markdown-like text into a Word document |
| `functions_orchestration_conversation_capabilities` → seven conversation, result, run and workflow modules | running a conversation step, and checking a send's approval |

## Root cause

Small shared rules lived in the modules that use them. Where a document is stored was
defined in the module that runs the whole document life cycle. The wrapper markup that
every chart, diagram and formula renderer uses was defined in the module that calls the
renderers. Each pair then needed the other, and the import inside a function hid the
cycle without removing it.

## Technical details

This is stage 3d of the import layering plan, the last part of stage 3.

### Move it down

Each new module holds definitions that moved as they were.

| New module | Holds | Band |
|---|---|---|
| `functions_document_locations` | the blob container and path of a document, and its search client | platform |
| `functions_document_origin` | the origin record's fields, its checks, the coarse kind, and the two response helpers | base |
| `functions_collaboration_participation` | reading a shared conversation, and who may view it or take part | services |
| `functions_chat_checked_history` | reading stored messages with their content check applied | services |
| `functions_analysis_source_contract` | the source scopes, the saved source identities, and `AnalysisResultUnavailable` with its message families | base |
| `functions_model_endpoint_inference` | `ModelEndpointValidationError` and the rules that pick an endpoint's inference API | base |
| `functions_export_visual_markup` | the wrapper markup, the asset checks and the PNG checks | base |
| `functions_docx_markdown` | headings, lists and paragraphs from Markdown-like text | base |
| `functions_conversation_send_contract` | the conversation reference and send inputs | base |
| `functions_conversation_send_approvals` | the check of a queued send against its saved approval | services |

`resolve_conversation_snapshot` moved to `functions_conversation_reference_runtime`, whose
reader it uses. `validate_private_workflow_conversations` moved to
`functions_workflow_definition_contract`.

Where other modules import a moved name from its old module, the old module still hands it
on and it is the same object.

`functions_mixed_source_orchestration` still imports `functions_search_service`. That link
now points down: the search service reached the mixed-source reader only through
`AnalysisResultUnavailable` and the saved source identities, which no longer live above it.

### Move the caller up

Two functions needed the higher modules themselves, so they left the lower one:

- `public_history_messages` and `refresh_workspace_attachment` are now in
  `content_screening.history`, above the access checks they call. Their callers, four
  routes and the support export, import them from there.
- `enqueue_workflow_conversation_send` is now in `functions_workflow_conversation_sends`.
  It calls the handoff queue, which checks approvals, which read workflows.

The plan listed some of these links as "pass it in". Moving the shared rule down, or the
one caller up, removes the link without a new argument. It is the approach approved for
the earlier parts of this stage.

### Bands and allow-list

- `functions_orchestration_conversation_capabilities` rises from base to services. No
  base or platform module imports it any more.
- `allowed_links` goes from 134 to 112. Besides the twenty links above, two that started
  in other modules are gone because their cycles are: `functions_conversation_handoff_generation`
  → `functions_workflow_context`, and `functions_workflow_conversation_references` →
  `functions_personal_workflows`.

### Behaviour

Unchanged. The same checks run with the same arguments in the same order, and the same
errors are raised. Stored records, responses and log events keep their shape.

### Files modified

- New: the ten modules in the table above, `content_screening/history.py` and
  `functions_workflow_conversation_sends.py`.
- The modules the definitions came from: the definitions are replaced by imports.
  `functions_analysis_access.py`, `functions_chat_content_review.py`,
  `functions_collaboration.py` and `functions_export_visuals.py` gain an `__all__`,
  because they hand on names they don't use themselves.
- `content_screening/access.py`, `functions_mixed_source_orchestration.py`,
  `functions_artifact_publication_readiness.py`, `functions_generated_file_exports.py`,
  `functions_model_endpoint_urls.py`, `functions_conversation_handoff_runtime.py`,
  `functions_orchestration_schema.py`, `functions_workflow_definitions.py`,
  `functions_document_analysis_results.py`, the three renderers and the two document
  read modules: import the new modules.
- `route_backend_chats.py`, `route_backend_collaboration.py`, `route_backend_conversations.py`,
  `route_backend_conversation_export.py`, `functions_support_exports.py`: import
  `content_screening.history`.
- `functional_tests/import_layers.json`: twelve new modules, one module raised, 22 links
  removed.
- `functional_tests/cosmos_response_boundaries.json`: the entries of the moved functions
  follow them to their new files, and the module and import fingerprints are refreshed.
  No Cosmos read, query, write or response use changed.
- `functional_tests/test_platform_helper_layering.py` (new): each moved definition has
  one copy, the old modules hand out the same objects, none of the seven modules or the
  new ones has an allowed link, and the base modules load only base modules.
- 37 existing tests load, patch or read the moved definitions from their new files.
  Their assertions are unchanged: `test_analysis_answer_and_export_data.py`,
  `test_analysis_artifact_publication.py`, `test_analyze_backend_saved_integration.py`,
  `test_chat_content_review.py`, `test_code_scanning_regex_hardening.py`,
  `test_collaboration_message_delete_fix.py`, `test_content_screening_access.py`,
  `test_content_screening_history.py`, `test_content_screening_pipeline.py`,
  `test_content_screening_read_boundaries.py`,
  `test_content_screening_withheld_does_nothing.py`, `test_document_provenance_origin.py`,
  `test_document_provenance_versions_and_guards.py`,
  `test_document_revision_current_version_fix.py`,
  `test_group_collaboration_source_storage_fix.py`, `test_group_document_management.py`,
  `test_group_document_publication.py`, `test_group_document_read_apis.py`,
  `test_native_audit_answer_delivery.py`, `test_native_tabular_compute_service.py`,
  `test_orchestration_conversation_sends.py`,
  `test_orchestration_cosmos_response_contract.py`,
  `test_orchestration_external_root_runtime.py`, `test_orchestration_harness_routes.py`,
  `test_orchestration_server_continuation_approval.py`,
  `test_orchestration_shared_conversations.py`,
  `test_public_chat_document_list_pending_artifacts.py`,
  `test_public_document_management.py`, `test_public_document_publication.py`,
  `test_public_document_read_apis.py`,
  `test_saved_results_container_access_chat_orchestration.py`,
  `test_security_authorization_hardening.py`,
  `test_shared_conversation_file_approval_fix.py`, `test_v2_conversation_export.py`,
  `test_workflow_loop_inputs.py`, `test_workflow_results_delivery.py`,
  `test_workflow_saved_output_artifacts.py`.
  `ui_tests/fixtures/chat_stop_runtime.py` also sets its stores on
  `functions_collaboration_participation`.

## Validation

- `test_import_layering.py`: 6 passed; 112 allow-listed links, none added.
- `test_platform_helper_layering.py`: 18 passed.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- The definitions of every modified module were compared with the previous version by
  syntax tree: none is missing, and apart from the imports inside them only
  `_send_matches` of the workflow check changed, to the name `_workflow_send_matches`.
