# Import Layering: Screening Scan Pipeline Fix

**Version: 1.0.309**

Fixed in version: **1.0.309**, recorded in `application/single_app/config.py`.

## Issue

Four links among the Content Screening modules were on the import layering guard's allow-list
(`functional_tests/import_layers.json`):

- `content_screening.jobs -> content_screening.service`
- `content_screening.repository -> content_screening.jobs`
- `content_screening.service -> content_screening.reviews`
- `content_screening.service -> functions_documents`

## Root cause

Each module held code from two layers.

- The job runner (`jobs`) started scans through the service, and the service called back into the
  jobs for the job lease fence (`assert_scan_job_active`, `checkpoint_scan_job_item`) while a scan ran.
- The repository fences a document's release write with the same lease checks, so it imported the jobs,
  which import the repository.
- The service's upload, inspection and publication pipeline started review records and scan jobs, so it
  imported the reviews and the jobs. The reviews' decisions called back into the service to rescan,
  publish and delete.
- The service's upload gate read document metadata and ran document processing from
  `functions_documents`, which imports the service for the screening markers it writes.

## Technical details

This is the third change of part C of stage 7 of the import layering plan.

- **Moved down: `content_screening.job_fence`.** The job lease fence and the helpers it needs moved out
  of `jobs` unchanged, below the repository. The repository and the service import the fence, not the
  jobs. `assert_scan_job_active`, `checkpoint_scan_job_item` and `_assert_authority` take `repository`
  as a required keyword with no default. Before, an omitted repository fell back to the configured one;
  every caller in the application and the tests already passed it, so a call without it now raises
  `TypeError` instead.
- **Moved up: `content_screening.document_scans`.** The composer holds the scan pipeline from the service,
  the job runner from the jobs and the review decisions from the reviews. It sits above the service, the
  jobs, the reviews and the fence, and imports what it calls from them by name. It reaches document
  processing through the function-local imports the service code already had, so it loads without the
  application configuration.
- **Moved up: `functions_document_intake`.** The four entry points that take a document into processing
  moved out of `functions_documents`, above it and the composer: they call both.
- **Moved up: `content_screening.approval_review`.** The fence imports the permission checks, and
  `permissions.can_review_approval` read the repository, so the cycle fence, permissions, repository came
  back. `can_review_approval` moved to its own module above the repository; `functions_approvals` imports
  it from there.
- The service imports `_now` and `_timestamp` from the fence instead of defining them again. The two were
  the same code, and the composer calls both modules' code, so a test clock now reaches all of it.
- No alias stays at an old home. Callers import from the new modules: the four document routes, the group
  and public document management modules, file sync, the chat upload route, the background task loop, the
  content screening route, `functions_approvals` and `functions_simplechat_operations`. The last is part
  B's module; its one import line changed, agreed with part B.

### Functions that left their files

| From | To | Functions |
|------|----|-----------|
| `content_screening/jobs.py` | `content_screening/job_fence.py` | `RUNNER_ADMISSION_ID`, `PROCESSOR_CONTEXT`, `ScreeningJobStopped`, `_now`, `_timestamp`, `_expired`, `_authorize_scope`, `_authorize_selection`, `_assert_policy_snapshot`, `_assert_migration_open`, `_job`, `_replace`, `_item_id`, `_source_fingerprint`, `_job_administrator`, `_assert_authority`, `assert_scan_job_active`, `checkpoint_scan_job_item`, `_assert_admission` |
| `content_screening/jobs.py` | `content_screening/document_scans.py` | `_configuration_snapshot`, `_screening_enabled`, `create_scan_job`, `request_scan_job_action`, `_resumable_publication`, `_finalize_publishing_scan`, `_hold_document`, `_default_processor`, `_process_item`, `_reconcile_scan_completion`, `_reconcile_finished_scan`, `_finalize_pending_publications_once`, `_reconcile_pending_scans_once`, `_process_pending_items`, `run_scan_job`, `check_due_scan_jobs_once` |
| `content_screening/service.py` | `content_screening/document_scans.py` | `prepare_document_upload`, `_document_for_upload`, `process_screened_upload`, `_extract_and_inspect`, `inspect_scan`, `publish_scan`, `create_candidate_scan`, `scan_existing_document`, `reprocess_document`, `delete_screened_document`, `_after_publication`, `reconcile_scan_completion` |
| `content_screening/reviews.py` | `content_screening/document_scans.py` | `remediate_review`, `decide_review` |
| `content_screening/permissions.py` | `content_screening/approval_review.py` | `can_review_approval` |
| `functions_documents.py` | `functions_document_intake.py` | `process_document_upload_background`, `process_document_reprocess_extraction_background`, `queue_personal_workspace_upload_from_temp_file`, `queue_group_workspace_upload_from_temp_file` |
| `content_screening/service.py` | removed, imported from `job_fence` | `_now`, `_timestamp` (same code as the fence's) |

### Code changes inside moved functions

The moved functions are unchanged except where they reached a name that moved with them:

- A function-local import of a name that now lives in the composer is gone; the function calls the
  composer's own name (`process_screened_upload`, `reprocess_document`). A call through `service.` or an
  `importlib` lookup of the service now calls the composer's name (`_default_processor`,
  `_reconcile_scan_completion`, `remediate_review`, `decide_review`).
- `_after_publication` imports `PROCESSOR_CONTEXT` from the fence instead of the jobs.
- The service's moved functions log through `_service_log`, the service's `_log` imported under that
  name, because the jobs' `_log` takes other fields (`publish_scan`, `_after_publication`).
- The three fence entry points use the repository they are given instead of resolving the configured one.
- Outside the moved code: the repository reads the fence names from `job_fence`, `functions_documents`
  drops the four names from `__all__`, and the screening route imports the job and review calls from the
  composer.
- CodeQL reported the moved code's existing warnings at its new path, so they are fixed there. Five
  assignments that were overwritten before anyone read them are now plain calls (`scan` in
  `publish_scan` and `reconcile_scan_completion`, `document` in `_after_publication`, and `job` twice in
  `run_scan_job`). The reprocess wrapper in `functions_document_intake` calls the extraction worker and
  then returns `None`, instead of returning the result of a call that always returns `None`. A test also
  drops one overwritten `rescan` assignment, and the empty-policy test's stand-in for the extraction
  worker now returns `None`, as the real worker does. Each call still runs, so nothing else changes.

The AST compare against the base branch finds 1,350 definitions identical, 43 moved unchanged, one with
imports only, and the changed definitions listed above.

### Behaviour

Unchanged. Every scan, job, review and upload path runs the same code in the same order. The one
difference is a call to a fence entry point without a repository, which no caller makes.

### Guards

`test_screening_scan_layering.py` (new) checks:

- the four links stay off the allow-list;
- the modules below the composer import neither it, the intake module nor `functions_documents`;
- the fence imports none of the jobs, the repository or the service;
- the fence entry points require the repository;
- the composer loads without the application configuration;
- each moved name is defined only at its new home and not exported by its old one.

### Tests

Tests that patched a name on the service, the jobs or the reviews now also replace the composer's binding
of it. They do this through `test_support/screening_bindings.py` (new), which follows the bindings by
identity: `patch_bound` and `patch_bound_object`. Tests that read the moved functions' source read their
new files. The file source harnesses and the group and public document environments stub
`content_screening.document_scans` and `functions_document_intake` instead of the old homes.

### Files modified

- New: `content_screening/job_fence.py`, `content_screening/document_scans.py`,
  `content_screening/approval_review.py`, `functions_document_intake.py`.
- `content_screening/jobs.py`, `service.py`, `reviews.py`, `permissions.py`, `repository.py`,
  `functions_documents.py`, `functions_approvals.py`, and the callers listed above.
- `functional_tests/import_layers.json`: four links removed, four modules given bands (services).
- `functional_tests/cosmos_response_boundaries.json`: two owners moved to `functions_document_intake`,
  one owner (the repository's release write) re-reviewed for the fence import, and the owners in changed
  modules re-stamped with their AST unchanged.

## Validation

- `test_import_layering.py`: four links fewer, none added (12 to 8).
- `test_screening_scan_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- The golden fixtures are unchanged: no recorded error site runs through a moved function.
