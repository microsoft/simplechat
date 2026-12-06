# Chat Stream Source Re-check Slowdown Fix

## Header

- **Title:** Chat answers stream at about one word per second
- **Version:** 1.0.38
- **Issue:** After upgrading from 0.261.053 to 1.0.x, chat answers streamed far slower. Measured on a test deployment without Redis:

  | Version | Time per streamed piece | Time to first answer text | ~350-word answer |
  |---|---|---|---|
  | 0.261.053 | ~6 ms | 2.2–3.4 s | ~2.8 s |
  | 1.0.23 | 62–66 ms (1 source), 174–197 ms (4 sources) | 4.8–14 s | 36.9 s |

- **Root cause:** The chat stream loops called `assert_current_request_sources_available()` on every model chunk.
  - That function re-reads each source document used in the request from Cosmos, plus its group or public workspace record (and the scan record for screened documents).
  - The cost therefore grew with the number of sources. In the long answer above, the model's own time was 0.2 s; about 29 s went to these re-reads.
  - Semantic Kernel streams paid the same cost per streamed item through `guard_chat_service`.
  - The re-reads ran even with content screening turned off, which is the default.

## Technical details

### Files modified

- `application/single_app/route_backend_chats.py`
  - Removed the per-chunk source check from the direct model stream loop and the agent stream loop. The check before the agent stream starts and the checks before and after saving the answer (`_persist_screened_assistant`) remain.
  - A `ScreeningError` that ends a stream now sends `replace_content`, empty `content`/`full_content` and `message_persisted: false`, so text already streamed is cleared from the page.
  - The stream worker puts the producer timing on `flask.g`; the first published answer text is marked for timing.
- `application/single_app/content_screening/access.py`
  - `guard_chat_service` checks sources when a stream starts and when it ends, not per streamed item.
  - `assert_current_request_sources_available` still raises a failure already recorded in the request (no I/O). It re-reads sources only while `enable_content_screening` is on. The toggle is read once per request and kept on `flask.g`, because without Redis every settings read is a Cosmos read.
  - Each call is timed as the `source_recheck` phase when stream timing is active.
- `application/single_app/functions_stream_timing.py`: the producer record gains `first_content_ms`.
- `application/single_app/config.py`: version 1.0.38.

### Behavior changes

- **Content screening off:** sources are authorized when they are read (search filtering and document reads, unchanged). The request does not re-read them again before the model call or before saving. 0.261.053 behaved the same way.
- **Content screening on:** a source held or revoked while an answer streams is caught when the stream ends (agent streams) or before or after saving. The answer is not saved, an answer just written is deleted, and the streamed text is cleared. The stream itself is no longer stopped mid-way.
- Replay writes are unchanged: one atomic write per streamed event.
- Content screening is withheld from 1.0 (`CONTENT_SCREENING_AVAILABLE = False`) and cannot be turned on. On 1.0, the request-source fence therefore never re-reads sources; it only raises failures already recorded. The screening code stays in place for its return after 1.0.

### Removing content screening (not done here)

This fix keeps the package. Removing it would be a separate change covering:
- the 17 modules in `content_screening/`;
- about 157 application files (339 including tests) that reference it, including the document authorization layer in `access.py`;
- documents that already carry a screening marker or are on hold;
- the `/content-review` surface.

### Testing

- `functional_tests/test_chat_stream_source_recheck_cost.py` (new) covers:
  - no source check inside either stream loop;
  - two checks per guarded stream however many items it yields;
  - zero source reads while screening is off, while a recorded failure still raises;
  - one settings read per request;
  - with screening on, a hold during the stream prevents the save, and a hold seen after the write deletes the saved answer;
  - the `source_recheck` phase and `first_content_ms` are recorded.
- `functional_tests/test_content_screening_read_boundaries.py`: the guarded stream test now expects the hold to fail at the end of the stream.
- `functional_tests/test_content_screening_access.py`: the response re-check test turns screening on.

## Validation

- **Before:** per-chunk Cosmos reads of every source. In the 36 s answer, there were about one document read and one workspace read per streamed piece, about 24 ms each.
- **After:** no source reads while streaming. The remaining per-piece cost without Redis is the replay write (about 11 ms per event, measured as `replay_append`).
- Measured on the same test deployment (no Redis), the same six-case replay run twice per version:

  | Measure | 1.0.23 | 1.0.38 |
  |---|---|---|
  | Time per streamed piece | 62–197 ms | 12–17 ms |
  | ~350-word answer, server time | 36.1–37.9 s | 10.6–12.8 s |
  | Source re-checks per turn | one per streamed piece, ~24 ms each | 5 per turn, ~29 ms in total (one settings read) |
  | Answers with the expected facts | 12 of 12 | 12 of 12 |

- Time to the first answer text is unchanged by this fix: 3.1–6.5 s on warm runs, and up to 12.5 s on the first run after a restart. It is spent before the model is called (search, the mixed-source tabular step, and the user message write).
- Stream timing (`SIMPLECHAT_STREAM_TIMING=1` plus the `X-SimpleChat-Stream-Timing: 1` request header) now reports `source_recheck_*` and `first_content_ms` in the producer record.
