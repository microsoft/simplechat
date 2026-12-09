# Classic Chat Requested Reply Length Fix

**Version:** 1.0.135

## Issue

In the beta test's classic chat case K-01, the user asks for an essay of about 1,000 words. The user accepts 20–30% either way. The replies kept getting longer:

| Run | Build | Words |
|---|---|---|
| 17 | — | 1,141 |
| 18 | — | 1,251 |
| 18A | — | 1,171 |
| 19 | — | 1,204 |
| 20 | 1.0.105 | 1,388 |

Run 20's 1,388 words is 39% over the target. K-10 (an orchestration case, 683 words for "around 600") is in range.

## Root Cause

- Classic chat never turns "about 1,000 words" into a fact. The only place the length appears is the user's own message, which the reply model may or may not follow closely.
- Nothing counts the reply. A reply of any length is saved and shown as written.
- Classic chat has no request-understanding call that runs on every turn. Its request-intent check (`functions_request_intent.py`) calls a model only when a file export or a background run is nominated.

## Technical Details

### Files Modified

| File | Change |
|---|---|
| `application/single_app/functions_requested_length.py` | New. The schema, the read, the count, the system message and the revision. |
| `application/single_app/route_backend_chats.py` | Starts the read in both chat routes, adds the target to the reply model's messages at the three places that already add the request intent, and fits the reply before it is saved. |
| `application/single_app/config.py` | Version 1.0.135. |
| `functional_tests/test_chat_requested_length_revision.py` | New functional test. |
| `functional_tests/cosmos_response_boundaries.json` | Refreshed digests and review sentences for the chat route's owners. |

### 1. Typed requested length

`read_requested_length` makes one strict-schema call (`response_format: json_schema`, `strict: true`) with only the user's message:

```json
{"length_requested": true, "unit": "words", "value": 1000, "bound": "about"}
```

- `unit` is `words`, `characters` or `other`. `other` is for pages, paragraphs, sentences or minutes. These have no deterministic count, so they produce no target and no revision.
- `bound` is `about` (±20%), `at_most` (a limit) or `at_least` (a minimum).
- The model is told that a number describing something else, such as a source's length, part of the reply or a count of items, is not a reply length.
- Nothing reads the prompt with a regex or a word list.

The typed value is `{contract_version, unit, value, bound}`, or `None` when no countable length is set or the call fails. A failure is logged as `[REQUESTED_LENGTH]` and the turn goes on as before.

### 2. Writing to the target

The read starts in a background thread as soon as the model client is ready (`start_chat_turn_requested_length_read`), next to the request-intent resolution. It runs while the turn loads the conversation, searches and builds its context, and is collected (`RequestedLengthRead.result()`, 12 s limit) just before the reply model is called.

When a length was read, `maybe_append_requested_length_system_message` adds a system message stating the target, the range the server accepts and that the server will count. For example: about 1,000 words, between 800 and 1,200. The message goes at the same three places as the request-intent message: the non-streaming agent path, the non-streaming model path and the streaming path (model and agent).

### 3. Count and revise

`count_reply_units` is deterministic:

- **Words:** whitespace-separated tokens containing at least one letter or digit. Markdown marks on their own (`#`, `-`, `|`, `**`) are not words.
- **Characters:** prose characters, with each run of whitespace counted as one.
- Fenced code blocks (code, Mermaid, inline charts) are left out of both counts.

`fit_reply_to_requested_length` runs once per reply, before file outputs, the cited-source subsets and the save:

- **In range:** returns the reply unchanged with no model call. The `in_range` record is stored.
- **Out of range:** makes one revision call. The call is given the request, the reply, the count, the target and the range as JSON. The target is the value for `about`, 90% of it for `at_most` and 110% of it for `at_least`.
- **After the revision:** the server counts again. It keeps the revised reply only if that count is nearer the range than the original's. The status is `revised`, or `revision_out_of_range` when neither version is in range.
- **Failed revision:** keeps the original, with status `revision_failed`.

The revision is bounded by a 90 s timeout and runs through `guard_model_callable`, like other model steps. Its tokens are added to the message's `token_usage`.

The record is saved on the message as `metadata.requested_length`:

```json
{"contract_version": "requested-length-v1", "unit": "words", "value": 1000, "bound": "about",
 "accepted_range": [800, 1200], "original_count": 1390, "revised_count": 1012,
 "final_count": 1012, "revised": true, "status": "revised"}
```

Telemetry logs counts, unit, bound, status and timing only, with no text.

### 4. Streaming: how a revised reply replaces the streamed one

**The decision:** the reply streams as it is written. When it finishes outside the range, the server revises it, then sends one `replace_content` event carrying the revised text. The page swaps the streamed text for the revised text. Everything after that is built from the revised text.

Why stream first and replace after, rather than hold the stream:

- Most replies set no length or land in range. They stream exactly as before.
- Holding every reply that has a length would make the user wait for the whole reply on every such turn, even the in-range ones.
- The page already handles `replace_content`. Content checks and errors use it, so no JavaScript change is needed.

What stays consistent:

- **The page:** the streaming handler (`chat-streaming.js`, `processStreamData`) replaces the accumulated text when it gets `replace_content: true` with `full_content`. The final `done` event's `full_content` is the saved text, and `finalizeStreamingMessage` renders from it. The stream also gets a thought line, "Revised the reply to the requested length (1,390 to 1,012 words; asked for 1,000)", so the user can see why the text changed.
- **The saved message:** `assistant_doc.content` is built from the revised text, and content screening checks the revised text.
- **The citations:** the citation lists (`hybrid_citations`, `web_search_citations`, `agent_citations`) are the sources the turn retrieved, and they do not change. The cited-source subsets (`build_cited_source_subsets`) are computed after the revision, from the revised text. A source the revision dropped is therefore not marked as cited. The revision is told to keep citation markers.
- **File exports:** generated file outputs are made after the revision, so a file made from the reply holds the revised text. When the reply's stream is suppressed because it is a file payload, no `replace_content` event is sent.
- **Stopped or interrupted streams:** these are saved by their own paths and are not revised.

The non-streaming route revises in the same place before its save, and returns the revised text.

### 5. Replies that ask for no length

- The reply is unchanged. `fit_chat_reply_to_requested_length` returns at once, makes no revision call, and adds no system message or metadata.
- **The new call's cost:** classic chat had no every-turn understanding call to reuse, so every classic chat turn now makes one small strict-schema call:
  - **Tokens:** about 250 instruction tokens plus the user's message (capped at 12,000 characters) in; 200 output tokens at most, about 20 in practice.
  - **Latency:** it runs in the background alongside the turn's conversation load, search and context build, so a turn only waits for it if it takes longer than all of those. Its limit is 12 s.
  - **Model:** it uses the turn's own chat model and endpoint.

  An image turn answers with an image, so it skips the read; streaming already refuses image turns. A blocked input stops before the read starts.
- Turns with a countable length that land in range make no further call. Only out-of-range replies pay for the revision: one call of about the reply's size in and out.

## Testing

`functional_tests/test_chat_requested_length_revision.py` (14 tests):

- **K-01 shape:** a 1,390-word reply for "about 1,000 words" gets one revision. The call is given the count, the target 1,000 and the range 800–1,200, and the revised 1,012-word reply is kept with status `revised`.
- **K-10 shape:** a 683-word reply for "around 600" (range 480–720) is returned unchanged with no model call.
- **No length:** no record, no revision call and no system message.
- **The read:** uses `json_schema` with `strict: true`. `other` units, a zero value and a failed call give no target.
- **Counting:** fenced code and bare markdown marks are left out.
- **Ranges:** accepted ranges for `about`, `at_most` and `at_least`.
- **Bad or failed revision:** a revision farther from the range, or a failed revision, keeps the original.
- **Routes:** the chat routes start the read in both paths, inject the target at all three sites, fit both replies, send `replace_content` with `full_content` and save `metadata.requested_length`.

## Validation

| | Before | After |
|---|---|---|
| "About 1,000 words" | Saved as written (1,388 words in run 20) | Counted. Out of range, so revised once with the count and the target, and the revised text is saved and shown |
| "Around 600 words", 683 written | Saved as written | Counted, in range, saved as written, no extra call |
| No length asked | One reply call | One reply call plus one small background read; the reply is unchanged |

Limits:

- **One revision:** a revision that still misses the range is kept only if it is nearer, and the status says so.
- **Countable units:** only words and characters. Pages, paragraphs and sentences are read but not enforced.
- **Earlier turns:** a length set in an earlier turn is not carried forward. Each turn reads only its own message.
- **Orchestration:** not changed. K-10's orchestration path already lands in range.
