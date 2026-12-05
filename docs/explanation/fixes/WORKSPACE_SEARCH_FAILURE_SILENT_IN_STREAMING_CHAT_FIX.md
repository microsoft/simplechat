# Workspace Search Failure Silent in Streaming Chat Fix

## Header

**Issue:** In the V2 chat page, a user picked a group workspace, or a single document in it, and asked a question. The reply said no documents from that workspace had been retrieved, or that the selected document "did not return any readable excerpts", and then answered from general knowledge. The reply's sources listed only Conversation History and Conversation Context. No error was shown, and nothing was written to the application logs.

**Root cause:** The streaming chat route (`/api/chat/stream`), the only chat route the V2 page uses, caught every exception from workspace search and carried on as if the search had found nothing. Its handler called `debug_print` and nothing else, so the model was asked to answer without the documents the user had chosen, and the failure was visible only with debug logging switched on. The non-streaming route has always stopped at the same point with an error. A second silent step sat inside search itself: `filter_available_results` (`content_screening/access.py`) removes any result whose document it cannot read, authorize, or verify, and it removed them without a log. A search whose chunks were all removed there looked the same as a search that found nothing.

The scope itself is not lost. Traced through the real route offline, the V2 request's `document_source_selection` for a group workspace or a group document is admitted, projected to `doc_scope="group"` and the group id, passed to `hybrid_search`, filtered on the group index by `group_id` (and approved `shared_group_ids`) and, for a document, `document_id`, and the chunk reaches the model. What made search fail or come back empty in the reporting deployment cannot be read from the code. Before this change it was not logged; after this change it is.

**Version:** 1.0.1

## Technical Details

### Files modified

- `application/single_app/route_backend_chats.py`
  - `WORKSPACE_SEARCH_FAILED_MESSAGE` and `_log_workspace_search_failure` (module level).
  - Streaming route: when workspace search raises, the failure is logged and the turn stops with a `Workspace search failed.` thought and an error event. The model is not called. A mixed-source turn that still has table evidence continues as before, with a thought saying narrative search was unavailable.
  - Non-streaming route: the same log entry, and the error text no longer blames the embedding configuration, which was a guess.
- `application/single_app/content_screening/access.py`
  - `filter_available_results` logs one `[CONTENT_SCREENING] Search results removed by the availability filter.` entry per call that removes anything. It records the input, kept and removed counts, removals by scope (personal, group, public), and the reasons, counted once per document. A reason is the exception type (for example `PermissionError`, `LookupError`, `DocumentHeldError`), the source-authority reason when there is one, or `screened_content_unavailable`. The entry is a warning when nothing was kept and information otherwise.
- `application/single_app/config.py`: version 1.0.1.

### What the log entries record

`[CHAT_SEARCH] Workspace search failed; the turn was stopped instead of answering without documents.` records the route (`streaming` or `non_streaming`), the conversation and user ids, the document scope, how many groups, public workspaces and documents were in scope, whether a V2 source selection was used, and the error type, code, HTTP status and first 500 characters of its message. It never records the question.

### Testing

`functional_tests/test_chat_stream_workspace_search_failure.py` boots the real application offline and posts the exact fields the V2 composer sends to `/api/chat/stream`:

- For a personal, group and public workspace, and for a selected document in each, the selection reaches search with its scope (`doc_scope`, the group id or public workspace id, and the document id), and the chunk reaches the model.
- When search raises, in each of those six cases, the stream ends with an error that names the search, the model is not called, no answer text is streamed, and the failure is logged with its type and scope. Before the fix these cases streamed an answer with no error, which is what the report showed.
- `filter_available_results` logs removed results with counts, scopes and per-document reasons, and logs nothing when it removes nothing.

### Impact

- Personal and public workspaces go through the same handler and the same filter, so a failing search in any scope now stops the turn and is logged, where before it was answered without documents.
- No index, schema, or data change. No reindex is needed for this fix.

## Validation

- Before: the new test failed with "A failed ... search produced no error", for the group cases and for the personal cases. The stream emitted "Searching group workspace documents…", then an answer.
- After: the new test passes, along with the existing source-selection, content-screening and stream tests that cover these paths.

### Finding the cause in an affected deployment

After updating, ask the same question with the same selection, then look in Application Insights, or the console when running locally, for either entry:

- `[CHAT_SEARCH] Workspace search failed`: its `error_type` and `error_message` say what Azure AI Search, the embedding call, or source admission rejected. One example is a field the index does not have.
- `[CONTENT_SCREENING] Search results removed by the availability filter`: search found chunks, but the documents behind them could not be read or verified. `reasons` says why, for example `PermissionError` for a membership check that failed, `LookupError` for a document record that is missing, or `DocumentHeldError` and `screened_content_unavailable` for content screening.

If neither entry appears and the reply still has no documents, search ran and the index returned no chunks for the group. Then check the group index directly: the document's chunks should exist with the group's `group_id` and the document's `document_id`.
