# Native Read-On Report And Answer Size Fix

## Header

**Issue.** In run 18, case NASA-16 read a PDF's native inventory of 119 records in 13 pages, and its answer was lost:
- every page of the read-on carried the document's whole accessibility report again: the stored metadata, the style inventory, the issues and the document's audit facts;
- the published answer kept every tool citation in full inside the message, so it was larger than 2 MB;
- Cosmos DB refuses an item over 2 MB, so the guarded publication batch failed and the run ended with `message_not_saved`;
- the failure log did not record the Cosmos status code, the sub-status or the message's size, so the cause had to be inferred.

**Root cause.**
- `get_document_accessibility_payload` built the same report for a cursor call as for the first call, and `build_native_audit` added the document's facts (properties, catalog, tag tree, tables, graphics, sheet layout, styles, issues) to every page.
- The server's read-on repeated the first call's arguments, including `page_number`, `sheet_name` and `cell_range`. So each page also re-read the stored page text or saved cells that the first call had already returned.
- The chat route already stores large tool citations apart from the message, using the `functions_message_artifacts` helpers. Orchestration publication (`ExecutionLease.publish_message`) did not: it wrote the full citations into the message, inside a transactional batch that has the same 2 MB limit.

**Version.** 1.0.78

## Technical details

### Files modified

| File | Change |
|---|---|
| `functions_search_service.py` | A cursor call returns the page and that page's audit facts. It does not return `accessibility_metadata`, `style_inventory`, `issues` or stored page chunks. It returns `sections: []` and `report_on_first_page: true`. |
| `functions_native_audit.py` | `build_native_audit(..., document_facts=True)`. With `False`, only the page's own facts are built: its annotation and object records, the Excel inventory records and counts, and its coverage. |
| `functions_orchestration_actions.py` | A read-on keeps the first call's arguments except `native_cursor`, `page_number`, `sheet_name` and `cell_range`. |
| `functions_orchestration_recovery.py` | Publication stores tool citations apart from the message, keeps the publish atomic, cleans up after a failure and logs the store's status. |
| `functions_message_artifacts.py` | Artifact ids can carry a per-publication prefix. Adds `agent_citation_artifact_ids`, `read_message_artifact_documents` and `hydrate_stored_message_agent_citations`. |
| `functions_orchestration_execution.py` | The saved-memory citations carried from an earlier answer are rebuilt from their artifacts. |

### Pages after the first call

Each audit fact's id is a hash of the document id, the source bytes' SHA-256 and the fact's identity. So the facts of the first page and its continuations merge by id, in `native_audit_contract`, into the same set the pages held when each one repeated the document's facts. The answer step still sees the whole inventory and the report once. The paging, cursor and chain checks (`native_page_chain_state`) are unchanged.

### Citations stored apart from the message

`publish_message` now does this:

1. It builds the artifact records with `build_agent_citation_artifact_documents`. These are one `assistant_artifact` record per citation, plus `assistant_artifact_chunk` records of 180,000 characters for a large one. The message keeps compact citations that name them by `artifact_id`.
2. The artifact ids are `<message id>_artifact_<key>_<n>`. The key is a fingerprint of the citations, so:
   - the same citations published again name the same records, which already exist and are not written again;
   - different citations never name an earlier publication's records.
3. It writes the records **before** the guarded batch. The batch (the guard replace plus the message create or replace) stays as it was. Nothing points at the new records until the batch saves the message, so no saved message ever names a missing record.
4. If the publication fails, it removes the records it wrote unless the saved message names them. If the saved message cannot be read, they are kept: a record that no message names is never shown.
5. If it succeeds, it removes this message's earlier records that the saved message no longer names.

Every reader that returns orchestration messages or their citations already rebuilds compact citations from these records:
- `/api/get_messages`, which both the V2 and the classic chat read;
- the agent-citation endpoint, which both read for a citation's full payload;
- exports and chat history building;
- conversation fork, which copies the records and remaps their ids;
- message and conversation delete, which removes them by `parent_message_id`.

The one orchestration reader that needed the full citations, the saved-memory citations carried into a new answer, now rebuilds them too. The streamed `done` frame still carries the full citations, as before.

### Publication failure log

`[ORCHESTRATION_RUNS] The answer could not be published.` is logged at ERROR level with these fields. All are numbers or kept codes; the message and its sources are never logged.

| Field | Content |
|---|---|
| `exception_type` | The exception's class name |
| `failure_code` | The checkpoint code, or `answer_publication_failed` |
| `cosmos_status_code`, `cosmos_sub_status` | The store's status and sub-status |
| `batch_error_index`, `batch_operation_status_code`, `batch_operation_sub_status` | The failed batch operation and its status |
| `message_bytes`, `agent_citation_count` | The size of the message as it was sent, and its citation count |
| `artifact_record_count`, `artifact_bytes` | The artifact records and their total size |
| `publication_attempt` | Which try failed |

## Validation

### Tests

- `functional_tests/test_orchestration_native_read_on_message_size.py` (new):
  - A 119-record PDF inventory read in pages of 10 (12 calls) carries the report once. The cursor pages hold only their records' facts. Merged by id, the pages equal the facts of the old behavior, and the answer contract sees all 119 records.
  - An orchestrated answer with about 2.6 MB of citations publishes under a store double that refuses items over 2 MB. The stored message is under 64 KB, and the conversation readers, the run's own reader and the artifact map rebuild the citations whole.
  - A refused publication removes its records and logs status 413, the sub-status, the failed operation and the sizes.
  - A republished answer keeps only the records its saved message names.
- `functional_tests/test_orchestration_native_inventory_continuation.py`: a read-on does not repeat the first call's `page_number`, `sheet_name` or `cell_range`.
- `functional_tests/test_orchestration_document_action_end_to_end.py` and `functional_tests/test_orchestration_memory_context.py`: the test doubles read the report from the first call, and read citations back through their artifacts.

### Before and after

| | Before | After |
|---|---|---|
| A cursor page | Page plus the whole report and the document's facts | Page plus that page's facts |
| The 2.6 MB test answer | Refused with 413; the run failed with `message_not_saved` | Saved; the message is under 64 KB, and the citations read back whole |
| Failure log | Exception type only | Status, sub-status, failed operation, and message and artifact sizes |

With the citations kept in the message (the old publication path), the 2.6 MB test fails exactly as run 18 did: a 413 on the batch and `message_not_saved`.
