# PDF and Image Uploads With Enhanced Citations Off

Version: 1.0.31
Fixed in: 1.0.31

## Issue

When Enhanced Citations was off, every PDF or image upload failed with "Blob service client not
available or not configured." This happened in personal, group and public workspaces. Other file
types, such as DOCX, TXT and MD, uploaded normally. The only workaround was to turn Enhanced
Citations on and configure a storage account.

## Root cause

- `process_di_document` (`functions_documents.py`) handles PDFs and images. With Enhanced Citations
  off, it still called `upload_to_blob(..., mark_enhanced_citations=False)` for them. This kept a
  copy of the source file.
- The copy only serves one purpose. It lets a PDF or image switch between Standard and Enhanced
  extraction later (`validate_document_reprocess_source`). That function already handles a
  document with no stored copy: it answers "Source file is unavailable. Re-upload this document
  before changing extraction."
- At startup, `_initialize_enhanced_citations_storage_client` (`config.py`) removes the Blob
  client when Enhanced Citations is off. `upload_to_blob` then reached `_get_blob_service_client`,
  which raised. The upload was marked as failed.
- So with Enhanced Citations off, the optional copy could never succeed, and its failure stopped
  every PDF and image upload.

## Technical details

### Files modified

- `application/single_app/functions_documents.py`
  - New `retain_pdf_image_source_without_enhanced_citations`. It is called from the Enhanced
    Citations off branch of `process_di_document`.
  - With no Blob client, the copy is skipped. An INFO `log_event` records the skip, with the
    document id and workspace scope, and the document status says the source file was not kept.
    Processing and indexing go on as normal.
  - With a Blob client available, or while content screening is capturing the extraction,
    `upload_to_blob(..., mark_enhanced_citations=False)` runs as before.
  - The Enhanced Citations on path is unchanged. Every file chunk is still uploaded to Blob, and a
    missing client still fails the upload, because Enhanced Citations needs storage.
- `application/single_app/config.py`: version 1.0.31.

### Why not create the Blob client whenever storage is configured

Many features read `CLIENTS["storage_account_office_docs_client"]` as the sign that Enhanced
Citations storage is ready. Creating the client while Enhanced Citations is off would change those
features too. Blob is not needed to index a PDF or image, so the upload should not depend on it.

### Impact

- With Enhanced Citations off, PDFs and images upload and index like other file types.
- Those documents have no stored source copy. Switching their extraction between Standard and
  Enhanced asks the user to re-upload, as it already did for any document without a stored copy.

## Validation

- `functional_tests/test_pdf_image_upload_without_enhanced_citations.py`
  - With no Blob client, for personal, group and public scopes: no upload and no error. The skip
    is logged once and the status is updated.
  - With a Blob client: the copy is uploaded with `mark_enhanced_citations=False` and the right
    workspace scope.
  - While content screening is capturing, the copy still goes through `upload_to_blob`.
  - In `process_di_document`, only the Enhanced Citations off branch calls the helper. The on
    branch keeps its direct `upload_to_blob` call.
- `functional_tests/test_document_intelligence_auto_reprocess_contract.py` and
  `functional_tests/test_document_intelligence_pdf_image_extraction_mode.py` were updated to match
  the new call form.

### Before and after

| Enhanced Citations | Blob client | Before | After |
|---|---|---|---|
| Off | Missing | PDF/image upload fails | Uploads; source copy skipped and logged |
| Off | Available | Uploads with source copy | Unchanged |
| On | Available | Uploads to Blob | Unchanged |
| On | Missing | Upload fails | Unchanged |
