# Streamed Answers Saved to Cosmos in the Background Fix

## Header

- **Title:** Without Redis, chat answers stream one word at a time
- **Version:** 1.0.104
- **Issue:** Reported on 1.0.72, run on a laptop against an Azure Government deployment without Redis: answers streamed about one word a second, where an older build streamed in larger chunks as fast as the model produced them. The same cost exists in Azure at a smaller scale, and in every deployment without Redis it grows with the number of users.
- **Root cause:** Without Redis, every streamed piece was saved to Cosmos before the browser received it.
  - The chat route publishes each piece through `ActiveConversationStreamSession.publish` and pushes it to the browser only after that call returns.
  - A chat model answer (the direct path) made one conditional Cosmos patch per piece, appending it to the stream's replay item. An agent answer made two writes per piece: that patch and an upsert of the stream metadata.
  - Each patch returns the whole replay item, which grows with the answer: 132 KB by the end of a 1,000-word answer. That answer moved about 85 MB from Cosmos back to the app.
  - Cosmos charges a patch by the size of the item it rewrites, so one answer's Cosmos cost grew with the square of its length.
  - From a laptop, every patch is a round trip to the cloud, so the browser received at most one piece per round trip. In Azure the same writes nearly fit between pieces for one user, but their request units (RU) exceed the settings container's default throughput once several long answers stream at once.

## Technical details

### Files modified

- `application/single_app/functions_stream_replay_writer.py` (new)
  - `StreamReplayWriter` saves waiting replay text in the background with one pool of 8 threads per worker process.
  - It runs a stream's save at most once every 0.5 seconds (`STREAM_REPLAY_FLUSH_SECONDS`), one save at a time per stream. A slow save for one stream does not hold up another stream's save.
  - It starts its threads on first use and starts them again in a forked worker. `STREAM_REPLAY_WRITER` is the process-wide instance.
- `application/single_app/route_backend_chats.py`, `ActiveConversationStreamSession`
  - **Pieces:** without Redis, once a stream's first piece is recorded, each plain answer piece is queued and `publish` returns at once, on the direct and agent paths alike. The reader receives the piece without waiting for Cosmos.
  - **Saves:** `_save_pending_replay` takes the queue and writes it as one replay element in one conditional patch. `_merge_replay_pieces` joins consecutive pieces with the same fields into one frame. The patch passes `progress_events`, the number of pieces it holds, so the shared counters still count pieces.
  - **Order:** any other event first saves the waiting text, under the save lock (`_flush_pending_replay`). This covers status events, the final `done` event, errors and stops. The saved replay therefore keeps the order the reader saw, and the final event is saved after all the answer text.
  - **Save failures:** a failed save of pieces that needed confirmation (the direct path's `require_shared`) is recorded. The next such piece raises `StreamReplayUnconfirmed`, which ends the stream with the existing unconfirmed-replay error, as a failed per-piece write did before. Final events still publish. A failed save of agent pieces is logged (`[STREAMING] Stream replay save failed.`) and the stream continues, as before.
  - **Stop and removal:** Stop saves the text the reader already has before it records the stop. A content-safety removal or an unconfirmed replay discards the waiting text instead of saving it.
  - **Reconnects:** the worker that writes a stream serves its own reconnecting readers from its local copy of the replay, which has every piece. Readers on other workers or instances read Cosmos, which is at most one save behind.
  - **Close:** `close()` saves waiting text before writing the final totals.
- `application/single_app/app_settings_cache.py`
  - `_append_stream_session_event_fallback` takes `progress_events`: how much one append adds to the piece counter.
  - New `get_local_stream_session_events` returns the replay this worker wrote from its own copy, or `None` when it has none.
- `application/single_app/config.py`: version 1.0.104.
- `scripts/benchmark_stream_replay.py` (new): the benchmark used for the validation below.
- `functional_tests/cosmos_response_boundaries.json`: refreshed module digests, a review note for `_append_stream_session_event_fallback`, and the renamed evidence test.

### Behavior changes

- There is no setting. The change applies to every deployment without Redis. Deployments with Redis are unchanged.
- The browser receives each piece as soon as the model produces it.
- The copy in Cosmos, which reconnects on other workers and instances read, trails the browser by about half a second. The benchmark measured at most 0.53 s in Azure and 0.71 s from a laptop. The final event is saved only after all the text.
- A stream's Cosmos writes go from one or two per piece to about two a second, and the replay item is about a seventh of its old size.
- These Cosmos calls stay on the answer path:
  - the once-a-second read of the attempt record that checks for Stop;
  - the first piece's two writes;
  - the final event's writes;
  - lease renewals about once a minute.
- If a worker process dies mid-answer, Cosmos may lack the last half second of text it streamed. That answer's attempt fails or is interrupted either way.

### Testing

- `functional_tests/test_chat_stream_replay_batching.py` (new, 13 tests):
  - the writer runs a stream's save once per interval, and a slow stream does not block another stream's save;
  - a reader receives 1,300 pieces while a save is blocked, saves never overlap, and the answer takes at most three saves;
  - agent pieces are batched without metadata writes, and the final event follows the pieces;
  - a failed save that needed confirmation stops the next piece but not the final events, and one that did not is only logged;
  - an unconfirmed replay and a removal drop waiting text, and Stop saves the text already shown and refuses later text;
  - a reconnect on the writing worker reads its local copy, and other workers read Cosmos and see the next save.
- `functional_tests/test_chat_content_streaming.py` and `functional_tests/test_cosmos_wave1_cache_fallback.py` expect batched saves: no Cosmos call per piece, one merged element per save, piece counters that count pieces, and an SDK wire test with batched counts.
- 33 test files that exercise the stream session, the cache layer and the routes that use them pass locally. `scripts/check_cosmos_response_boundaries.py` reports no review gaps. `scripts/select_tests.py` selects nearly the whole suite for this change, because the settings layer imports `app_settings_cache.py`; that run is left to CI.

## Validation

### Benchmark method

`python scripts/benchmark_stream_replay.py` runs the shipped stream session and cache code from two versions: the code before this change, read from git, and this version.

- **Storage:** in-memory Cosmos and Redis stand-ins. Every call waits for a network round trip plus the time to send, receive and parse its bytes.
- **The answer:** 1,000 words in 1,300 pieces at 50 pieces a second, so the model takes 26 seconds. Each piece is published the way the chat route publishes it, with the route's cancel check before each piece.
- **Two networks:**
  - **Azure:** the app, Cosmos DB and Redis in one region. A Cosmos round trip takes 10 ms (the per-write time measured on a test deployment in 1.0.38) and a Redis round trip 1 ms.
  - **Laptop:** the app on a laptop, with Cosmos DB and Redis in Azure Government over a VPN: a 100 ms round trip at 20 Mbit/s.
- **RU estimates:** RU are estimated from the size of the item each call reads or writes. The estimate interpolates Microsoft's published charges for items with indexing off: a write costs 5 RU at 1 KB and 50 RU at 100 KB, and a read 1 RU at 1 KB and 10 RU at 100 KB.

### One 1,000-word answer

Time until the last word reaches the browser, and words a second:

| Code | Path | Azure | Laptop |
|---|---|---|---|
| Nothing saved (lower bound) | | 26.0 s (38.5) | 26.0 s (38.5) |
| Redis (unchanged) | direct | 26.0 s (38.5) | 142.1 s (7.0) |
| Redis (unchanged) | agent | 26.0 s (38.5) | 834.6 s (1.2) |
| Cosmos, 1.0.72 | direct | 26.0 s (38.5) | 179.4 s (5.6) |
| Cosmos, 1.0.72 | agent | 27.3 s (36.6) | 320.8 s (3.1) |
| Cosmos, 1.0.98 (before) | direct | 26.0 s (38.5) | 182.6 s (5.5) |
| Cosmos, 1.0.98 (before) | agent | 28.3 s (35.4) | 324.1 s (3.1) |
| **Cosmos, 1.0.104 (after)** | direct | **26.0 s (38.5)** | **26.0 s (38.5)** |
| **Cosmos, 1.0.104 (after)** | agent | **26.0 s (38.5)** | **26.0 s (38.5)** |

The reported one word a second fits a slower link than this profile, about a third to half a second per Cosmos call. The remote time of the version before this change depends on the link; this version's does not, because nothing on the answer path waits for a save.

What one answer costs in storage, from the Azure runs (the laptop runs are within a few percent):

| Measure | 1.0.98, direct | 1.0.98, agent | 1.0.104, either path |
|---|---|---|---|
| Wait per piece in `publish` (mean) | 11.6 ms | 21.7 ms | 0.3 ms |
| Cosmos writes | 1,306, all on the answer path | 2,605, all on the answer path | 57 (8 on the answer path, 49 in the background) |
| Data Cosmos returns to the app | 84.5 MB | 86.0 MB | 0.35 MB |
| Replay item at the end | 132 KB | 132 KB | 18 KB |
| Estimated RU, settings container | 43,457 | 50,024 | 412 |

Both versions also read the attempt record about once a second (26 reads, about 26 RU, in the destination-control container).

A shorter answer gains less, because the old cost grows with the square of the answer's length. For 300 words (390 pieces, direct path), the Azure time is 7.8 s in both versions. From a laptop, it falls from 46.2 s to 7.8 s. Cosmos writes fall from 396 to 22, data returned from 7.8 MB to 0.05 MB, and estimated RU from 5,278 to 123.

### Many users

These figures are calculated from the Azure runs, direct path. Each user streams one 1,000-word answer. "At once" means every user's answer streams in the same 26 seconds; "a day" assumes 20 such answers per user. Default deployments give each container, including the settings container that holds stream replays, an autoscale maximum of 1,000 RU/s.

| Users | Cosmos writes a second, at once (before / after) | Estimated RU/s, at once (before / after) | Cosmos writes a day (before / after) | Estimated RU a day (before / after) |
|---|---|---|---|---|
| 1 | 50 / 2 | 1,673 / 16 | 26,120 / 1,140 | 0.87 M / 0.008 M |
| 10 | 503 / 22 | 16,727 / 158 | 261,200 / 11,400 | 8.7 M / 0.08 M |
| 100 | 5,027 / 219 | 167,272 / 1,585 | 2.6 M / 0.11 M | 87 M / 0.82 M |
| 1,000 | 50,269 / 2,194 | 1,672,720 / 15,847 | 26 M / 1.1 M | 869 M / 8.2 M |

By this estimate, before the fix one long answer alone needed more RU/s than the default container provides. After it, about 60 such answers can stream at once within 1,000 RU/s. On the agent path, the before figures double for writes and rise about 15% for RU. The after figures are the same on both paths.

Measured with the benchmark's throughput limit, which makes a call wait for spent RU as the Cosmos SDK does after a 429 response (Azure network, direct path, 1,000 RU/s container):

| Code | Answers at once | Last word reaches the browser (each) | Words a second (each) |
|---|---|---|---|
| 1.0.98 (before) | 1 | 45.0 s | 22.2 |
| 1.0.98 (before) | 10 | 432.6 s | 2.3 |
| 1.0.104 (after) | 1 | 26.0 s | 38.5 |
| 1.0.104 (after) | 10 | 26.0 s | 38.5 |
| 1.0.104 (after) | 100 | 26.0 s | 38.5 |

Before the fix, throttling slowed the answer itself, because each piece waited for its write. After it, a throttled save only lets the saved copy fall further behind: up to 1.8 s with 100 answers at once. The browser keeps the model's speed.

### Limitations

- **RU figures are estimates.** A patch costs at least as much as a write of the whole item, and replay text in an indexed field costs more, so the real before-fix figures are likely higher. To measure your own account, read the request charge on Cosmos responses or the container's metrics. The comparison holds as long as charges grow with item size.
- **The network profiles are simulated.** The Azure profile uses the per-write time measured in 1.0.38.
- **Scope of the timings:** the benchmark times publication only. It leaves out the model call, search and the user message write, which are the same in both versions.
- **Redis is unchanged.** From outside Azure it also waits one round trip per piece, and six on the agent path. In Azure a Redis round trip is about a millisecond.

### Running the benchmark

```powershell
python scripts/benchmark_stream_replay.py --out stream_replay_results.json
```

```powershell
python scripts/benchmark_stream_replay.py --base-ref <commit of 1.0.72> --only cosmos-before --concurrency
```

```powershell
python scripts/benchmark_stream_replay.py --quick
```

The first command runs every scenario and takes several minutes. The second compares an older release. `--quick` is a 100-word smoke run.
