# Follow-Up Source Re-Read Fix

## Header

- **Title:** Every follow-up re-read every earlier source
- **Version:** 1.0.323
- **Issue:** A follow-up question with no new selection searched every earlier narrative source again and ran the table step on every earlier spreadsheet again, on every turn, even when the earlier answer already held what the question asked. On a test deployment, 117 of 118 conversations with saved sources were set to re-read on their next follow-up, and all 29 saved follow-ups with a continuity decision did re-read.
- **Root cause:** Two things with the same name were joined.
  - `coverage.evidence_envelope_truncated` is set when a size bound of the **evidence envelope** is applied: the bounded hand-off packet built for one turn's answer. A string over 1,024 bytes, an item over 1,536 bytes or more than 10 items sets it. The envelope contract (`MIXED_SOURCE_MANIFEST_AND_EVIDENCE_CONTRACTS.md`) says exhaustive output belongs to artifacts or checkpoints, not the packet.
  - The continuity decision (`_build_reauthorized_continuity_decision`) counted a prior source as incomplete when that flag was set, beside not-completed, partial and failed, and an incomplete source forced a re-read whatever the history check said.
  - A search excerpt is longer than 1,024 bytes by design and a table tool result is longer than 1,536 bytes, so the flag was set for 329 of 363 completed sources saved on the test deployment. The packet is never kept, the answering model reads full excerpts from the retrieval block (not from the packet), and a re-read is bounded the same way, so the flag said nothing about what a follow-up needs.

## Technical details

### Files modified

- `application/single_app/functions_mixed_source_orchestration.py`
  - The bounding helpers count what they do. A bounded envelope's coverage gains `envelope_bounds`: `values_shortened` (strings, keys or values clipped or replaced by a preview) and `items_omitted` (collection members left out, including items removed to fit the 65,536-byte envelope). A rebuilt envelope (serialization) keeps the first build's counts and adds its own.
  - `evidence_envelope_truncated` is unchanged; orchestration gather and the workflow runner still read it.
  - Continuity telemetry may carry `history_envelope_bounded_source_count`.
- `application/single_app/route_backend_chats.py`
  - `_build_mixed_source_continuity_refs`: the saved ref's coverage gains typed read facts from the envelope: `result_count`, `tool_call_count` and `envelope_bounds` (counts only, no text or ids).
  - `_build_reauthorized_continuity_decision`: a prior source is incomplete when its status is not completed, or it is partial or failed. A source whose packet was bounded is counted in `envelope_bounded_source_count` and no longer forces a re-read. Unavailable and version-changed sources still do. Saved refs need no migration.
  - `build_prior_source_read_facts` and `build_history_only_assessment_messages`: the history check receives one typed system block, `<Prior source read facts>`. For each earlier source: kind, what the read was (`search_excerpts`, `computed_tool_results`, `schema_summary_excerpts`, `document_analysis`), status, partial coverage, citation, result and tool call counts, and `envelope_bounds`. For the history: earlier answers are kept, document text is not, at most 5 citation labels and 4 tool results per turn within 5,200 characters, and per recent assistant turn the counts made vs. kept and whether the context was clipped, plus how many older turns are outside the window and whether a summary covers them. The check's instruction says what the block is. There are no phrase rules or thresholds: the model weighs the retained content against the question.
  - `assistant_history_citation_retention` gives those per-turn counts; `build_conversation_history_segments` returns them as `citation_retention`. The citation context sent to the model is unchanged.
  - Both chat paths (non-streaming and streaming) call the same helpers.
- `functional_tests/test_follow_up_source_reread_decision.py` (new), `functional_tests/fixtures/follow_up_source_reread_saved_refs.json` (new, scrubbed), `functional_tests/test_chat_history_grounded_follow_up_fix.py`, `functional_tests/test_analyze_backend_saved_integration.py`.
- Docs: `MIXED_SOURCE_CONVERSATION_CONTINUITY.md`, `MIXED_SOURCE_HARDENING_EXTRACTION_AND_ROLLOUT.md`, `MIXED_SOURCE_MANIFEST_AND_EVIDENCE_CONTRACTS.md`, `docs/admin/chat.md`.
- `application/single_app/config.py`: version 1.0.323.

### Behavior changes

- A follow-up whose earlier sources were read completely goes to the history check. If the conversation already answers the question, no search, table step or evidence hand-off runs for that turn. If it does not, the earlier sources are searched and analyzed again, with the query the history check wrote, as before.
- A follow-up whose earlier source failed, was partial, was not completed (including a skipped table step or a search with no hits), was revoked or changed is re-read as before.
- Saved refs from before this version carry only the boolean; they are decided by the same rule, and the history check sees the facts they have.

## Validation

### Tests

- `test_follow_up_source_reread_decision.py`: envelope bound counts (long strings, omitted items, an oversized item, a rebuilt envelope, an unbounded envelope); each gate reason alone; the saved refs before and after; the saved ref's read facts; the history check's typed block; per-turn retention counts and clipping.
- Updated: `test_chat_history_grounded_follow_up_fix.py`, `test_analyze_backend_saved_integration.py` (new helper names). Existing continuity, hardening and evidence contract tests pass unchanged.

### Proof on saved data

Scrubbed shapes of every conversation with saved sources on a test deployment (kind, engine, status and the three coverage booleans; no ids, names or text), run through the old and new decision:

| | Before | After |
|---|---|---|
| Conversations whose next follow-up is forced to re-read | 117 of 118 | 18 of 118 |
| Of those, with a failed source | 18 | 18 |
| A saved three-source agent-mode case (2 documents, 1 table) | 3 incomplete, re-read | 0 incomplete, 3 bounded, history check decides |

### Benchmarks

**Before** (measured through the application: the 29 saved follow-ups with a continuity decision on a test deployment, 2026-11-03 to 2026-12-19; all 29 re-read their sources). Wall time is the user message's save time to the answer's save time. Answer tokens are the saved `token_usage` of the answer call; the history check and the table step's model calls are not in it.

| Configuration | Follow-ups | Wall time median / p90 | Answer prompt tokens (median) | Answer completion tokens (median) | Table tool calls (median) | Model calls per follow-up |
|---|---|---|---|---|---|---|
| Agent mode, documents + spreadsheet | 19 | 42.8 s / 61.2 s | 24,077 | 918 | 2 | history check + table step (at least 2 per spreadsheet) + answer |
| Agent mode, documents only | 9 | 49.7 s / 60.6 s | 20,529 | 738 | 0 | history check + answer |
| Chat, documents only | 1 | 13.0 s | 5,560 | 665 | 0 | history check + answer |

Totals before, if each user sends one follow-up of that kind (wall time is per user, so the totals are model and service time, not a queue):

| Users | Agent, documents + spreadsheet | Agent, documents only | Chat, documents only |
|---|---|---|---|
| 1 | 42.8 s, 25.0k answer tokens | 49.7 s, 21.3k | 13.0 s, 6.2k |
| 10 | 7.1 min, 250k | 8.3 min, 213k | 2.2 min, 62k |
| 100 | 71 min, 2.50M | 83 min, 2.13M | 22 min, 0.62M |
| 1,000 | 11.9 h, 25.0M | 13.8 h, 21.3M | 3.6 h, 6.2M |

**After:** measured on the test deployment after this version is deployed, through the application, for the same four configurations (chat narrative only; chat narrative + spreadsheet; agent mode with a saved three-source case; chat spreadsheet only). Each: a first turn with sources selected, then two follow-ups with search off: one the earlier answer covers (reword, narrow, reformat) and one that needs data not yet read, 5 runs per cell. Per follow-up: wall time, model calls and tokens (traces; requests are sampled), and whether the turn reused history. The second kind is the guard against a regression and should not change. The share of real follow-ups the earlier answers cover is not known before this version, because the history check's verdict was discarded; the after-run reports it.

### Limitations

- What the history check decides for a given question is shown only by runs through the application.
- The history check's own model call is not recorded in the turn's saved token usage (tracked separately).
- Orchestration gather still marks a document-search gather partial when this flag is set (tracked separately).
