# Stack-Trace Exposure: Public Error Messages Fix (1.0.312)

**Issue:** CodeQL reported 40 `py/stack-trace-exposure` alerts on the Development to Staging pull request (microsoft/simplechat#2329). These were the ones left after 1.0.311, which fixed the two admin connection tests.

- 37 route handlers catch `ValueError`, `LookupError` or `PermissionError` and return `str(exc)` to the browser.
- Three alerts are the per-document error lists of the extraction change routes (personal, group and public documents).

**Root cause:**

- A handler that returns the exception's text cannot tell a message written for the person from one raised by a library or a deep module. Library text can carry internal detail such as paths, account names or request data.
- The handlers relied on the domain modules raising the built-in types with readable messages. Many other errors of the same types reach the same handlers through deeper calls. Tracing the calls from the flagged handlers reaches 326 raise sites:
  - about 110 are messages written for the person, in the collaboration, participation, group, SimpleChat operations, artifact publication, Review center and route modules;
  - the rest come from deeper modules, for example 79 in the tabular transformations, reached only through the two workflow resume handlers.
- The extraction change routes show the message from `validate_document_reprocess_source`. When the storage check failed, that message included the storage error's text.

**Fixed in version: 1.0.312**

## Technical details

### Files modified

- `application/single_app/public_errors.py` (new, base band in `functional_tests/import_layers.json`)
- **Domain modules, now raising the public classes:** `collaboration_models.py`, `functions_artifact_publication.py`, `functions_collaboration.py`, `functions_collaboration_participation.py`, `functions_group.py`, `functions_simplechat_operations.py`, `functions_review_center.py`, `route_backend_collaboration.py`, `route_backend_feedback.py`, `route_backend_workflows.py`, `route_frontend_chats.py`
- **Handlers:** `route_backend_collaboration.py`, `route_backend_group_documents.py`, `route_backend_public_documents.py`, `route_backend_workflows.py`, `route_backend_feedback.py`, `route_backend_groups.py`, `route_frontend_chats.py`
- `application/single_app/functions_documents.py` (`validate_document_reprocess_source`)
- `functional_tests/test_stack_trace_public_errors.py` (new)
- `functional_tests/test_support/public_error_names.py` (new) and the tests that run application functions from source in a namespace they build. They now add the public error names before running the source; the shared `run_definitions` and `execute_functions` helpers are among them.
- Four tests that read the source text of a raise (`test_broken_access_control_findings_fix.py`, `test_shared_conversation_file_approval_fix.py`, `test_workflow_alert_agent_signal.py`) or stand in for the real participation check (`test_document_provenance_versions_and_guards.py`) now name the public class.
- `functional_tests/cosmos_response_boundaries.json` (review sentences for the 46 storage owners whose body changed)
- `application/single_app/config.py` (version)

### Code changes

- **`public_errors.py`:**
  - `PublicError` keeps its message in `public_message`.
  - `PublicValueError`, `PublicLookupError` and `PublicPermissionError` subclass both `PublicError` and the built-in type, so every existing `except ValueError` (and the others) still catches them.
  - `public_error_message(error, fallback, context=...)` returns the public message. For any other error it returns `fallback` and sends the error's type and text to `log_event`.
- **Domain modules:**
  - Every `raise ValueError(...)`, `raise PermissionError(...)` and `raise LookupError(...)` in the 11 domain modules now raises the public class of the same type: 331 sites. The messages are unchanged.
  - `ReviewRequestError` becomes a `PublicError`.
- **Handlers:**
  - The 37 flagged handlers, every other handler for these types in `route_backend_collaboration.py`, and the sibling handlers in the flagged route functions return `public_error_message(exc, '<fixed sentence>', context='<route function>')`. That is 69 handlers.
  - The status codes are unchanged.
  - The fixed sentences name the action where there is one (for example "This generated file could not be approved."), and otherwise use one sentence per status code.
- **Extraction change check:** when the storage check fails, the error is logged and the person sees "Unable to validate the stored source file. Try again, or re-upload this document."

### What the person sees

- A message raised by the domain modules reads exactly as before.
- An error raised deeper, which used to show its own text, now shows the fixed sentence. One example is a tabular transformation specification error that reaches a workflow resume. The detail is in the application log under `[PUBLIC_ERRORS]`, with the route function as `context`.

## Validation

- `test_stack_trace_public_errors.py` checks:
  - the public classes keep their message and built-in type;
  - other errors get the fixed sentence and are logged;
  - no collaboration handler and no flagged handler returns exception text;
  - the domain modules raise only the public classes;
  - the extraction change check no longer returns the storage error;
  - the helper that supplies the names to test namespaces loads first in a fresh normal or optimized process, before anything puts the application on the path.
- The import layering tests and `test_module_all_exports.py` pass. The Cosmos boundary inventory reports 0 gaps: each of the 46 changed owners differs from 1.0.311 only by these edits, checked by comparing their source with the class names and handler text normalized.
- Every functional test file that names a changed module was run, one process per file, and so was every functional test file that reaches a changed test helper through its imports or its probe code.
