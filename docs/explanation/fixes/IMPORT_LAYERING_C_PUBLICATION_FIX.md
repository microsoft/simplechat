# Import Layering: Screening Publication Fix

**Version: 1.0.403**

Fixed in version: **1.0.403**, recorded in `application/single_app/config.py`.

## Issue

`content_screening.publication` imported `functions_documents`, which imports it. The link
`content_screening.publication -> functions_documents` was on the import layering guard's allow-list
(`functional_tests/import_layers.json`).

## Root cause

Publication projects screened content into blob storage and the search index with the document
module's helpers: the search and blob clients, the blob container rules, the embedding limits and
`generate_embedding`, the tabular schema summary, chunk deletion and the archived-scope and search-write
helpers. It reached them through `_document_helpers()`, which imported `functions_documents` inside the
function. `functions_documents` is publication's only caller: `_publish_screened_document`,
`_get_screening_source_bytes` and `_get_screening_existing_chunks` import it inside the function.

## Technical details

This is the second change of part C of stage 7 of the import layering plan.

- `publish_document`, `source_bytes` and `existing_chunks` take a required keyword
  `document_helpers` with no default. A call without it raises `TypeError`.
- `functions_documents`' three wrappers pass `sys.modules[__name__]`, the document module itself.
  Publication reads each helper from it when it is called, as it did from the module it imported, so a
  test that replaces a helper on `functions_documents` still reaches publication.
- `_project_blob` and `_remove_previous_raw_projection` receive the same object from
  `publish_document`. `_document_helpers` is removed.

### Behaviour

Unchanged. Publication reads the same module object, attribute by attribute, at the same points.

### Guards

`test_screening_publication_layering.py` (new) checks that the link stays off the allow-list, that
publication does not import `functions_documents`, that the three entry points require the helpers
with no default, and that each wrapper in `functions_documents` passes the document module.

### Files modified

- `content_screening/publication.py`, `functions_documents.py`.
- `functional_tests/import_layers.json`: one link removed.
- `test_content_screening_pipeline.py` binds the helpers it builds when it wires publication in, as
  `functions_documents` does. `test_document_transform_sources.py` passes its helpers to
  `publish_document` instead of replacing `_document_helpers`.

## Validation

- `test_import_layering.py`: one link fewer, none added.
- `test_screening_publication_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- The golden fixtures are unchanged.
