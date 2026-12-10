# Content Screening Does Nothing While It Is Withheld (1.0.164)

## Issue

Content Screening was withheld from the 1.0 release (0.261.513) by forcing its setting off with `CONTENT_SCREENING_AVAILABLE` in `content_screening/contracts.py`. The withholding left screening's checks running and every old hold in place:

- `content_screening/access.py` still enforced holds on every document read, search-result filter (`filter_available_results`), evidence check (`assert_evidence_available`, `guard_model_callable`, `guard_chat_service`) and request-source recheck.
- Holds made before the release stayed on the document records, the scan scheduler kept reading screening's container, and `config.py` kept creating it.

On the beta, a classic chat turn with a document held from before the release in scope failed with `DocumentHeldError` ("This document is unavailable until content screening and review are complete."), logged as `[STREAMING] Unhandled stream error`.

### Root cause

Withholding turned off the switch but not the capability. Almost every screening branch keys on the screening marker stored on a document (`content_screening` on the record). A record held before the release kept its marker, so every path that read it still treated the document as held, whatever the switch said.

### Decision

While Content Screening is off it does nothing at all: no enforcement, scanning, enrollment, filtering, lookups or checks; every held document is released; the screening queue is emptied; screening's own containers are not created, and existing ones are emptied once by a cleanup that records its completion and is never repeated.

**Version implemented:** 1.0.164 (`application/single_app/config.py`)

## Technical details

### Inventory

95 application modules outside the package reference `content_screening` (102 files mention it). By what they use:

| What they use | Modules | While withheld |
|---|---|---|
| `contracts` only: error types (`ScreeningError`, `DocumentHeldError`), the field name, `subject_from_document` | about 40 (orchestration, workflows, chat, collaboration, exports) | Inert. They catch errors that are no longer raised for holds. |
| `access` (document authorization plus screening checks) | 53, including `route_backend_chats.py`, `functions_search.py`, `functions_search_service.py`, `semantic_kernel_loader.py`, the document routes and plugins | Authorization runs unchanged; every screening check is behind the gate (below). |
| `service` (upload enrollment, deletion, reprocessing) | 10 upload and document paths | `prepare_document_upload`, `document_requires_screening`, `initial_document_marker` return "not screened"; deletion of a marked record takes the ordinary path. |
| `jobs` (scan scheduler) | `background_tasks.py`, the screening API | The scheduler loop is replaced by the one-time cleanup loop. |
| `repository` (screening's Cosmos container) | chat checks, data management, chat content review, the screening API | `ScreeningRepository` refuses to open its container (`ScreeningUnavailableError`). Chat checks never select the screening scanner. |
| `storage` (`content-screening` blob container) | `functions_documents.py`, `functions_search_service.py`, `functions_data_management.py` | Shared: the Excel native inventory stores its artifacts there through `ScreeningStorage`. That use is not screening and continues. |
| `engine`, `policies`, `deterministic`, `model` | chat checks, support export redaction | Library code with no storage; support export redaction keeps using the detectors. |
| `extraction`, `publication` | document processing | `current_extraction()` is `None` without a screening capture, so processing indexes normally. |
| `permissions`, `reviews` | approvals, workspace context, the screening API | Review approvals are removed by the cleanup; the API is disabled. |

What screening owns:

- **Document fields:** `content_screening` (the marker: state, scan, review, fingerprints, `active_blob`), and the `status` and `percentage_complete` values it wrote while a document was held ("Content screening pending", "Content review required", and so on). `screening_exemption` marks generated documents; it holds nothing and is kept.
- **Cosmos:** the `content_screening` container (policies, scans, jobs, work items, checkpoints, findings, events, audits, reviews, model windows).
- **Approvals and notifications:** `content_screening_review` requests in the approvals container and their `approval_request_pending` notifications.
- **Blob:** per-scan artifacts under `screening/v1/<subject>/<scan>/` in the `content-screening` container (original uploads, canonical units, results). The container is shared with the Excel native inventory, so only scan artifacts belong to screening.
- **Search index:** no screening field. A hold kept its document's chunks out of results at read time, and kept share grants and metadata edits from being projected onto the chunks.

### The gate

`screening_active()` in `content_screening/contracts.py` is the one screening-enabled fact (`CONTENT_SCREENING_AVAILABLE is True`). Every screening branch reads it at call time; tests patch the one constant.

- `contracts.document_is_available` and `public_screening_summary` treat a marker as absent.
- `access.py` separates its two layers. Authorization (`_authorize_document`, scope checks, shares, group roles, public workspaces) is unchanged. Every screening check goes through `_screened(document)`, which is False while withheld: release proofs (the screening container read), active canonical units (the private storage read), held-field projection, active-blob pinning, cached-evidence generations and the request-source recheck. Provenance saved before the release still matches: the screening generation is ignored while withheld.
- `_upsert_document_and_sync_access_index` never writes back a marker the cleanup removed (a stale read written later).
- Restores and migrations (`preserve_screening_on_transfer`) drop a marker instead of re-holding the record; backup, restore and migration leave screening's container out.
- `config.py` does not create `content_screening` and sets `cosmos_content_screening_container = None`.
- `/api/content-screening/*` answers 404 `content_screening_unavailable`, and `/content-review` answers 404 "Content review is not available in this release.", before reading any setting or storage.

### The one-time cleanup

`content_screening/release_cleanup.py`, started by the background task that ran the scan scheduler. It runs when screening is withheld and the settings have no `screening_release_cleanup_completed_at`.

1. Takes the deployment-wide lock `content_screening_release_cleanup` (the background task lease), and checks the settings again.
2. For personal, group and public document containers, reads records with a marker in pages of 100 and, for each:
   - removes the marker with a conditional write (re-read and retried on a conflict);
   - if the file has no copy in its workspace container (a held upload kept only in private storage), copies the original from the scan's `source_ref` to `<scope>/<document>/released/<file>` in the workspace container;
   - for a record that was held, replaces screening's status: "Processing complete" with the indexed chunk count when chunks exist, otherwise "Error: this upload was held by Content Screening, which is not part of this release. Upload the file again to search it.";
   - removes Excel accessibility metadata that does not describe the file being served (a sanitized release kept the original's metadata, which can hold text the clean copy no longer has) and marks the record `requires_active_source_inspection`;
   - refreshes the document access index and projects the access list and metadata to the chunks again.
3. Deletes `content_screening_review` approvals and their notifications.
4. Deletes each scan's private artifacts, then every record in the `content_screening` container (opened by name, never created).
5. Logs the counts with `log_event` (`[CONTENT_SCREENING_RELEASE]`) and records `screening_release_cleanup_completed_at` in the app settings.

It never deletes a document record, a workspace file or a search chunk. Running it again finds nothing to do. After it is recorded, nothing reads screening's storage, not even to check that it exists.

Records in a "rejected", "deleting" or "deleted" state are released too: the user decided every held document is released. Their owners can delete them with the ordinary delete.

### Bringing screening back after 1.0

The release removed past holds for good. Screening returns clean: no document carries a marker, its container is empty or absent, and `config.py` creates it again once `CONTENT_SCREENING_AVAILABLE` is True. The capability tests run with the gate on (`functional_tests/test_support/screening_gate.py`).

### Files modified

- `content_screening/contracts.py`, `access.py`, `service.py`, `repository.py`; new `content_screening/release_cleanup.py`
- `config.py`, `background_tasks.py`, `functions_documents.py`, `functions_data_management.py`, `functions_group_document_access.py`, `functions_public_document_access.py`, `functions_artifact_publication.py`, `functions_artifact_publication_readiness.py`, `functions_chat_content_checks.py`, `semantic_kernel_plugins/tabular_processing_plugin.py`
- `route_backend_content_screening.py`, `route_frontend_content_screening.py`
- `deployers/`: unchanged. The Bicep and Terraform templates still declare the empty `content_screening` container; the application neither creates nor reads it while withheld, and keeping it avoids a destructive template change for a capability planned to return.

## Validation

`functional_tests/test_content_screening_withheld_does_nothing.py`:

- **The failing turn:** a personal upload held for review is in scope. With screening active the turn fails with `DocumentHeldError` (the beta failure). While withheld, a turn (read, search filter, evidence with pre-release provenance, request-source fence, guarded model call, payload) completes before the cleanup, and again after it removes the marker and restores the file.
- **The cleanup:** fake containers in pages of two release five records across three scopes, retry a conflicted write, restore one private-only upload, re-project four, empty the queue and container, keep an unrelated approval, delete no document, and record completion once under the lock. A second run changes nothing; after completion it touches nothing, not even the lock.
- **Nothing touches screening while withheld:** screening's container, storage, settings, jobs and clients are tripwires through chat, search, blob reads, upload, deletion, restore, chat checks and startup.
- **Container creation:** the `config.py` statements create nothing while withheld and create the container when active.
- **Routes:** the screening API and `/content-review` answer "not available" without reading settings or storage.
- **Sanitized Excel releases:** the original's accessibility metadata stays hidden before the cleanup (the rule reads only the record, so it holds while withheld) and is removed by it; metadata that matches the served file is kept.

Authorization tests are unchanged. The screening capability tests (`test_content_screening_*.py`) run with the gate on, and so do 35 other test modules that describe holds (chat, documents, orchestration, workflows, M365 review, publication). Four harnesses that execute application functions in their own namespace receive `screening_active`.

The full functional suite was run once locally. Every failure this change caused was fixed. The remaining failures also fail on a clean Development checkout, or need local tools this machine lacks (TypeScript checks with an incomplete `node_modules`, a Redis server).

### Before and after

| | Before | After |
|---|---|---|
| Chat with a document held before 1.0 | `DocumentHeldError`, turn fails | Turn completes |
| Held record | Marker kept, filtered from search | Marker removed once, chunks searchable, file restored |
| Screening container | Created at startup, scheduler read it every 30 s | Not created; emptied once; never read again |
| Content review | Available | 404 "not available" |
