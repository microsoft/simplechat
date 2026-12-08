# Code Scanning Medium-Severity Alerts Fix

**Version:** 1.0.105

## Issue

CodeQL code scanning on `main` reported 382 open medium-severity alerts:

- 359 `py/stack-trace-exposure`: exception text flowing into an HTTP response.
- 11 `js/client-side-request-forgery`: a conversation ID placed in a fetch URL without encoding.
- 9 `actions/missing-workflow-permissions`: workflows that did not set their token permissions.
- 2 `js/prototype-pollution-utility`: a path-based object setter, and the same pattern in the vendored SimpleMDE editor.
- 1 `py/overly-large-range`: a character range in a regular expression.

A review of each alert against the code found about 140 worth fixing. This change fixes them. The rest were dismissed in GitHub with a reason on each alert.

## Root Cause

- **Unexpected exception text in responses.** Many routes ended with `except Exception as e: return jsonify({'error': str(e)}), 500` or a message like `f'Error deleting document: {str(e)}'`. An unexpected exception can carry a Cosmos DB or Azure SDK error body, container and resource names, endpoint URLs or file paths, and that text went to any signed-in user who triggered the failure. Bulk document actions did the same per document, in the `errors` list of their response.
- **Conversation IDs in fetch URLs.** `chat-conversations.js` and `chat-collaboration.js` built URLs like `` `/api/conversations/${conversationId}/metadata` `` without `encodeURIComponent`. The IDs are server-issued GUIDs, but an ID with `/` or `?` would change which endpoint the request reaches.
- **Path setter.** `setPath` in `rebaseDraft.ts` walked a dotted path without refusing `__proto__`, `constructor` or `prototype`. The paths come from the editors' own field lists, so this was not reachable from user input.
- **Workflow permissions.** Nine workflows ran with the repository's default token permissions.

## Technical Details

### Files Modified

- `application/single_app/functions_route_errors.py` (new): `log_route_exception(context, exc, extra=None)` logs the exception, its type and its traceback through `log_event` at error level.
- Routes that now log the unexpected error and return a fixed message:
    - `route_backend_documents.py`, `route_backend_group_documents.py`, `route_backend_public_documents.py`, `route_external_public_documents.py`: document listing, file content, delete, share, tag, legacy upgrade and generated-artifact routes, and the per-document messages for upload, metadata extraction, reprocessing, bulk tagging and bulk delete.
    - `route_enhanced_citations.py`: the citation metadata, image, video, audio, PDF, tabular, Visio and download routes.
    - `route_frontend_chats.py`: chat file upload and PDF view.
    - `route_backend_feedback.py`, `route_backend_groups.py`, `route_backend_public_workspaces.py`, `route_backend_conversation_export.py`, `route_backend_user_agreement.py`, `route_backend_safety.py`, `route_backend_retention_policy.py`, `route_backend_v2.py`, `functions_documents.py`.
    - `route_backend_control_center.py`: group activity, admin document delete, bulk public workspace actions, and the ownership, transfer and delete results that the approval routes return.
    - `route_backend_agents.py`: the default-model agent migration's per-agent failures.
    - `route_backend_workspace_identities.py`: the fallback for an unexpected error.
    - `functions_retention_policy.py`: the error a failed retention run reports.
    - `functions_authentication.py`: bearer token validation's unexpected-error message.
- `static/js/chat/chat-conversations.js`, `static/js/chat/chat-collaboration.js`: every `/api/...` URL built from a conversation or group ID uses `encodeURIComponent`.
- `v2_ui/src/lib/rebaseDraft.ts`: `setPath` throws on a `__proto__`, `constructor` or `prototype` segment.
- `.github/workflows/`: `xss-sink-check.yml`, `swagger-route-check.yml`, `python-syntax-check.yml`, `enforce-branch-flow.yml`, `docker_image_publish.yml`, `docker_image_publish_nadoyle.yml`, `broken-access-control-full-scan.yml` and `broken-access-control-check.yml` set `contents: read`. `release-notes-check.yml` also sets `pull-requests: write`, because it comments on the pull request.

### What Was Kept

- **Messages the code writes on purpose.** Handlers for `ValueError`, `PermissionError`, `LookupError`, `FileNotFoundError` and the application's own error types return messages such as "Group not found" that the code raises for the user. They are unchanged.
- **Admin diagnostics.** The Admin Settings connection tests (GPT, Vision, Redis, Safety, AI Search, Content Understanding, Enhanced Citations storage), plugin instantiation and health checks, Cosmos DB throughput status, app maintenance, the data management migration review and the V2 admin connection tests still return the service's own error. An administrator needs it to see why a connection or check failed.
- **The user's own connection tests and files.** Action connection tests and OpenAPI spec validation report what is wrong with the endpoint or spec file the user supplied.

### Dismissed Alerts

- **False positive.** Handlers that return a message the code raised on purpose; responses whose only exception-derived value is a choice among fixed messages (the model and chat routes); CI session roles taken from a validated token; the conversation export file; the character range in `functions_structured_file_renderers.py`, which intentionally excludes the surrogate range.
- **Won't fix.** The admin diagnostics and user connection tests listed above, and the vendored SimpleMDE editor.
- **Used in tests.** One alert in a functional test.

## Validation

- `functional_tests/test_route_exception_text_not_returned.py`:
    - Parses every fixed route module and fails if a broad `except` handler outside the admin connection tests returns its exception through `jsonify`.
    - Checks that the bulk, Control Center, migration, retention and token validation messages no longer include exception text.
    - Checks that `log_route_exception` logs at error level with the exception type and traceback.
    - Checks the encoded fetch URLs, the `setPath` guard and the workflow permissions.
- Existing tests updated for the encoded URLs and passing: `test_chat_completion_notifications.py`, `test_collaboration_invite_access_and_actions_fix.py`, `test_collaboration_shared_conversation_management_fix.py`.

### Before And After

| Case | Before | After |
|---|---|---|
| Cosmos DB read fails while listing documents | `Error fetching documents: (ServiceUnavailable) ... ActivityId ...` | `Error fetching documents.` and the full error in Application Insights |
| One document fails in a metadata batch | That document's exception text | `Metadata extraction could not be queued for this document.` |
| Admin tests a Redis connection that fails | The Redis error | The Redis error (unchanged) |
