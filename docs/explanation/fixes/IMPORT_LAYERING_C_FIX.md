# Import Layering: Document Search, Source Discovery and Provenance Fix

**Version: 1.0.393**

Fixed in version: **1.0.393**, recorded in `application/single_app/config.py`.

## Issue

Search, document source discovery and document provenance imported `functions_documents`, which
imports each of them. Eight such links were on the import layering guard's allow-list
(`functional_tests/import_layers.json`):

| Importer | Imported |
|---|---|
| `functions_search` | `functions_documents` |
| `functions_document_source_discovery` | `functions_documents` |
| `functions_document_provenance` | `functions_documents`, `functions_collaboration`, `functions_group_document_access`, `functions_group_workflows`, `functions_personal_workflows`, `functions_public_document_access` |

## Root cause

- `hybrid_search` and `build_tags_filter` used two small pieces of `functions_documents`: the
  repair of a document's revision family and the tag filter's sanitizer. `functions_documents` imports
  `hybrid_search` for metadata extraction.
- Source discovery read `select_current_documents` from `functions_documents`, which imports the
  modules that import discovery.
- `functions_documents` imported provenance for two things: `apply_document_provenance`, which stamps
  an origin on new metadata, and `remember_document_origin_summary`, which `get_document` called
  when a read asked for a summary. Provenance reads documents, collaboration and workflows to build
  that summary, so every one of its imports closed a cycle through `functions_documents`.

## Technical details

This is part C of stage 7 of the import layering plan. The five content screening links of part C
are left for a later change.

### The revision and tag filter helpers move down

| New module | Holds | From |
|---|---|---|
| `functions_document_revisions` | `select_current_documents`, `normalize_document_revision_families`, `set_document_chunk_visibility`, `DocumentMutationPropagationError`, `ARCHIVED_SCOPE_PREFIX` and the twelve private helpers they call (current-revision choice, family keys, the access-index upsert, the search write fence) | `functions_documents` |
| `functions_document_tag_filters` | `normalize_tag`, `sanitize_tags_for_filter` | `functions_documents` |

Search and source discovery read them from the new modules. `functions_documents` imports back the
names it uses itself. Every other application module that imported a moved name through
`functions_documents` now imports it from its new module: 38 import statements in 18 modules.

`functions_workflow_runner` still imports `select_current_documents` through `functions_documents`.
Another part of the import layering plan edits that module at the same time, so it is left for that
part; the name is the same object either way.

### Provenance is no longer imported by `functions_documents`

- `apply_document_provenance` and its tag pattern move to `functions_document_origin`, which already
  held the origin fields and their validation. Provenance and `functions_documents` both read it there.
- `get_document` takes `origin_summary_reader` in place of the `include_origin_summary` flag. The
  personal document route passes provenance's `remember_document_origin_summary` when the read asks
  for a summary, and `None` otherwise. `get_document` calls the reader under the same condition the flag
  set before, with the same arguments. It was the only caller of `get_document` that asked for a
  summary; the group and public reads have their own functions and are unchanged.

### Behaviour

Unchanged. Of 1,108 top-level definitions in the 24 changed and new application modules, 21 moved
unchanged and 1,081 are unchanged in place. The rest:

- `get_document` takes the reader in place of the flag, and the personal route passes it.
- `hybrid_search`, `build_tags_filter`, `_load_source_documents`, `begin_scan` and the group and public
  document route registrations differ only in a function-local import that names the new module.
- `__all__` of `functions_documents` no longer lists two names it now imports, and `__all__` of
  `config` no longer lists a container no star importer uses.

### Guards

`test_document_layering.py` (new) checks that the eight links stay off the allow-list, that search
and source discovery do not import `functions_documents`, that `functions_documents` does not import
provenance, that each moved definition has one copy, that no module imports a moved name through its
old module (except the workflow runner, above), that `get_document`'s reader defaults to `None`, and that
the moved tag filter sanitizes as before.

### Files modified

- New: `functions_document_revisions.py`, `functions_document_tag_filters.py`, and
  `functional_tests/test_support/document_owners.py`, which runs a document function from whichever
  module defines it.
- `functions_documents.py`, `functions_document_provenance.py`, `functions_document_origin.py`,
  `functions_search.py`, `functions_document_source_discovery.py`, `route_backend_documents.py`,
  `config.py`, and the 18 modules whose imports were repointed.
- `functional_tests/import_layers.json`: two new modules, eight links removed.
- 38 test files and test helpers (two of them new) read the moved definitions from their new modules,
  and the patches and stubs of moved names (14), and six patches of the personal documents container,
  now also replace them on the module that defines or reads them, so a patch reaches
  every caller.
- `functional_tests/cosmos_response_boundaries.json`: the access-index upsert keeps its entry under
  its new path; owners whose modules changed only in imports were re-reviewed.

## Validation

- `test_import_layering.py`: 44 allow-listed links, none added (52 before).
- `test_document_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- The golden fixtures are unchanged.
