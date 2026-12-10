# Opening a Retained Result No Longer Rereads Records That Cannot Change Fix

## Header

- **Title:** Each time an Orchestrate attempt opened a retained result, it read the same result records from Cosmos again
- **Version:** 1.0.165
- **Issue:** After 1.0.163, a hand-over whose next attempt reuses three gather steps still made 940 result item calls, two thirds of its Cosmos calls. The attempt opens the same few retained results about a hundred times: to compose, to check its inputs, for citations, at finalization and in each proof of retained work. Every open read the result's analysis guard, its commit row and its manifest record again, and checked the guard before and after the commit row.
- **Root cause:** The result store read every record of a retained result now, on every open, whatever the record was. The records are not alike:
  - The **analysis guard** (the result's lifecycle row) changes: its token, its claim, a stop and a deletion are written to it. The store's write paths (claim and rollover, fence, cancel, a fenced result write, a parent link) read it before their compare-and-swap loops, so those reads must be made now. The checks an open makes only read.
  - The **commit row** and a **receipt** are created once, never replaced, and removed only after the guard is tombstoned.
  - A fenced result's **manifest record** is created once and removed only after the guard is tombstoned.
  - The **descriptor** a commit addresses is named by its SHA-256 and is at most 128 KB.

  Only the guard can change while a result is open. Yet each open read all four, and the guard two or three times.

## Technical details

### Files modified

- `application/single_app/functions_workflow_result_store.py`
  - `WorkflowResultStore` keeps one `Confirmation` per analysis guard (`_guard_confirmation`) and the create-once records it has read and verified (`_remembered`, `_remember`), shared by the execution views copied from it. A store lives for one attempt or one request (`build_orchestration_services`).
  - `_analysis_guard(..., confirmed=False)`: every read of a guard goes through its confirmation. Only a check with `confirmed` that is not writable accepts the guard as read less than `CONFIRMATION_SECONDS` ago; every other caller reads now (`Confirmation.now`). The record is deep-copied before any caller sees it, and the guard's checks against the bound execution run on every call.
  - `_writing_guard(item_id)`: every write to a guard (the rollover's replace, a fenced result write's batch, the lifecycle create, replace and fence batch, a parent link, `fence_analysis_attempt` and `cancel_analysis_attempt`) runs inside it, and the guard's confirmation is dropped when the write ends, written or not. The same process sees its own write at once.
  - `_analysis_control(..., confirmed=False)`: with `confirmed`, a `final` row (a commit or a receipt) is read once a store and kept after the same field check. A row not found is never kept, so a later commit is seen at once.
  - `_read_manifest(..., confirmed=False)`: with `confirmed`, a manifest record marked `analysis_fenced` is read once a store and kept after the same field, chunk-size and reference checks. Each use still verifies it against the reference and checks the guard.
  - `_load(..., confirmed=False, descriptor=False)`: with both, a fenced descriptor of at most `MAX_DESCRIPTOR_BYTES` is kept after it is read and verified. Each use still checks the bound execution. A result's data sections are read each time.
  - `load_committed_orchestration_result`, `load_orchestration_result_receipt` and `load_orchestration` (the read paths of an open) pass `confirmed=True`. No other caller does: chat analysis checkpoints, saved analysis and workflows read as before.
  - In `fence_analysis_attempt`, an already deleted guard now returns before the write instead of inside it (same outcome).
- `application/single_app/functions_orchestration_confirmation.py`
  - `Confirmation.forget()`: drops what was confirmed, after a write to the record.
- `application/single_app/functions_orchestration_results.py`
  - Docstrings only: `single_check` and `_load_manifest` say what answers their reads.
- `scripts/benchmark_orchestration_handover_driver.py` and `scripts/benchmark_orchestration_handover.py`
  - Result item calls are counted by the record they touch (guard, commit row, manifest, receipt). Reads of a missing item are counted (the driver did not count a read that raised before). Blob calls are counted apart from the Cosmos totals, and the users table adds result item calls a second.
- `application/single_app/config.py`: version 1.0.165.

### The rule

The rule of 1.0.163, applied to the result's own records:

| Record | Can change | Read |
| --- | --- | --- |
| Analysis guard | Yes: token, claim, stop, deletion | A check that only reads, made while a result is opened, accepts the guard as read less than `CONFIRMATION_SECONDS` (1 second) ago. Every write path and every compare-and-swap loop reads it now. A guard write drops the confirmation. |
| Commit row, receipt | No: created once, never replaced | Once a store. One not found is read again each time. |
| Fenced manifest record | No: created once, removed only after the guard is tombstoned | Once a store. Each use verifies it against the reference and checks the guard. |
| Descriptor (at most 128 KB) | No: addressed by its SHA-256 | Once a store. |
| Data sections | No | Each time a result's content is read. |

So:

- a deleted result is refused by its guard, which every open still checks: at once in the process that deleted it, within one second elsewhere. The records a store kept are never served once their guard is tombstoned, because the guard is checked first;
- a revoked conversation or a changed producer run is refused by the result access, which this change does not touch (1.0.163's rule);
- a digest that was never committed is read again each time, never served from memory;
- a new store (the next request, the next attempt) reads everything again;
- nothing is written on a confirmation or on a kept record.

### Testing

- `functional_tests/test_orchestration_result_open_reads.py` (10 tests):
  - the first open reads one guard, one commit row and the manifests, and 41 more opens within the interval make no container read, while the data sections are still downloaded each time; the guard is read again after the interval;
  - a new store reads its records again;
  - a result deleted by another process is refused once the interval ends; one fenced in the same process is refused at once;
  - a revoked conversation and a changed producer run are still refused;
  - an uncommitted digest is read again each time;
  - prepare, save, cancel and fence each read the guard now after an open;
  - a compare-and-swap loop reads a guard another process changed and replaces it with the current ETag on its first try;
  - a guard reclaimed by another attempt is refused at once by a write and by an open after the interval;
  - a forgotten confirmation reads now.
- `functional_tests/test_orchestration_output_lifecycle.py`: two tests delete stored rows out of band and then read through the same service, which in the application would be a new request. They now start a new request (`lifecycle.restart()`) after the out-of-band change, as the application does.
- Run locally, one pytest process per file: 237 test files that use the result store, the result access or the Orchestrate runtime, among them the result store, claim fencing, attempt fences, live write fences, result recovery, hand-over confirmations, dependency commit recovery and document analysis recovery suites and the new file. The full suite runs in CI.

## Validation

### How it was measured

`scripts/benchmark_orchestration_handover.py` runs each configuration on the code before this change and on this change. The code before is 1.0.163 (the retry hand-over change merged with Development at 1.0.162), checked out into a temporary worktree with `--base-ref`. Both run through the functional tests' real HTTP harness (`scripts/benchmark_orchestration_handover_driver.py`) with the shipped route, recovery, executor, result access and result store. The same driver counts both versions.

Assumptions:

- **Storage** is in memory, and every Cosmos and Blob call waits a simulated 6 ms round trip before it returns: run 21's median on an instance with little else running. Call counts do not depend on it; seconds scale with it.
- **The model** is scripted, so no figure includes model time. Gather steps are compose steps returning 30 KB of text each, standing in for the cases' searches and analyses.
- **Seconds** were measured on a shared development machine after its other test runs had finished. They vary by up to a third between runs; call counts vary by a few calls (see Repeatability).
- **Request units** are estimated from the bytes each Cosmos call returns: a point read is 1 RU per KB (at least 1), a query 2.5 RU plus 1 RU per KB, a write 5 RU plus 1 RU per KB. Blob calls are not in the RU or MB figures.
- **Users** are people whose turns each go through one hand-over in the same minute, spread evenly over it. Only this path's calls are counted.
- **Not comparable with the 1.0.163 tables.** From 1.0.165 the driver also counts reads of a missing item (a guard or receipt not yet written: 19 to 26 a hand-over), which it missed before, and Blob calls, which now also wait the round trip. So the "before" here is not the 1.0.163 doc's "after": with three reused steps, 1,449 Cosmos calls here against 1,417 there, and an attempt of 8.89 s here against 7.06 s there.

Configurations (as in the 1.0.163 fix):

| Configuration | What runs |
| --- | --- |
| `hand_over_0` | An answer step alone. Its check finds a requirement unmet, the first attempt holds its answer, and the server's next attempt delivers it from the saved check: run 21's hand-over. |
| `hand_over_2` | Two gather steps and the answer step. The first attempt completes the gathers and its answer's model call fails; the next attempt reuses both gathers and answers again (FAA-02 had 2 gather steps). |
| `hand_over_3` | The same with three gather steps (OIG-11 and TRE-14 had 3). This is also the hand-over after the planner decides to gather again. |
| `context_build_3` | The planner's gap decision after `hand_over_3`, up to its first model call. It opens no retained result, so it is a control: 9 Cosmos calls, 107 estimated RU and 0.22 s before and after. |

The hand-over's phases: **prepare** is from the failed attempt's end to the next attempt's admission, **admission** is `run_plan` admitting it, and **attempt** is the next attempt from its start to its answer.

### Results

#### `hand_over_0`: the held answer delivered from its saved check

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 660 | 572 | -13% |
| calls in prepare / admission / attempt | 96 / 71 / 493 | 71 / 70 / 431 | |
| result item calls | 120 | 34 | -72% |
| of which guard / commit row / manifest | 80 / 12 / 18 | 18 / 1 / 5 | |
| of which writes / reads of a missing receipt | 5 / 5 | 5 / 5 | |
| Blob calls | 37 | 15 | -59% |
| seconds, prepare + admission | 0.76 | 0.75 | |
| seconds, attempt | 3.59 | 3.11 | -13% |
| MB returned | 2.03 | 1.95 | -4% |
| estimated RU | 2,495 | 2,393 | -4% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: | ---: |
| 1 | 11 / 10 | 2.0 / 0.6 | 42 / 40 |
| 10 | 110 / 95 | 20 / 5.7 | 416 / 399 |
| 100 | 1,100 / 953 | 200 / 57 | 4,158 / 3,989 |
| 1,000 | 11,000 / 9,533 | 2,000 / 567 | 41,580 / 39,892 |

#### `hand_over_2`: the next attempt reuses two gather steps

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 1,068 | 488 | -54% |
| calls in prepare / admission / attempt | 165 / 141 / 762 | 85 / 122 / 281 | |
| result item calls | 633 | 64 | -90% |
| of which guard / commit row / manifest | 412 / 100 / 110 | 31 / 7 / 15 | |
| of which writes / reads of a missing receipt | 7 / 4 | 7 / 4 | |
| Blob calls | 221 | 35 | -84% |
| seconds, prepare + admission | 1.61 | 1.29 | -20% |
| seconds, attempt | 6.33 | 2.28 | -64% |
| MB returned | 3.45 | 2.91 | -16% |
| estimated RU | 3,970 | 3,250 | -18% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: | ---: |
| 1 | 18 / 8 | 11 / 1.1 | 66 / 54 |
| 10 | 178 / 81 | 106 / 11 | 662 / 542 |
| 100 | 1,780 / 813 | 1,055 / 107 | 6,616 / 5,417 |
| 1,000 | 17,800 / 8,133 | 10,550 / 1,067 | 66,164 / 54,168 |

#### `hand_over_3`: the next attempt reuses three gather steps

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 1,449 | 559 | -61% |
| calls in prepare / admission / attempt | 212 / 190 / 1,047 | 92 / 150 / 317 | |
| result item calls | 952 | 80 | -92% |
| of which guard / commit row / manifest | 616 / 156 / 168 | 38 / 10 / 20 | |
| of which writes / reads of a missing receipt | 8 / 4 | 8 / 4 | |
| Blob calls | 337 | 45 | -87% |
| seconds, prepare + admission | 2.32 | 1.57 | -32% |
| seconds, attempt | 8.89 | 2.59 | -71% |
| MB returned | 4.99 | 4.05 | -19% |
| estimated RU | 5,634 | 4,418 | -22% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: | ---: |
| 1 | 24 / 9 | 16 / 1.3 | 94 / 74 |
| 10 | 242 / 93 | 159 / 13 | 939 / 736 |
| 100 | 2,415 / 932 | 1,587 / 133 | 9,390 / 7,363 |
| 1,000 | 24,150 / 9,317 | 15,867 / 1,333 | 93,900 / 73,627 |

### Repeatability

An earlier run of `hand_over_3` on the same two versions gave 1,443 and 559 Cosmos calls, 952 and 80 result item calls, and an attempt of 7.16 s before and 2.62 s after. Result item calls were the same in both runs. Reads of conversations and runs move by a few calls between runs, because how often their one-second confirmation expires depends on how long each part takes. That is also why they fall slightly after this change (186 to 180 conversations and 189 to 177 runs with three reused steps): the attempt is shorter.

### Before and after, in short

- The more results a hand-over reuses, the more the change saves: result item calls fall from 120 to 34 with no gather step and from 952 to 80 with three. Before the change each open read the guard several times and the commit row and manifest once; now one store reads each guard about once a second and each create-once record once.
- Blob calls fall with them (337 to 45 with three reused steps), because the descriptor a commit addresses was downloaded on every open and is now kept once read and verified.
- With three reused steps, the hand-over makes 890 fewer Cosmos calls and 292 fewer Blob calls, and at a 6 ms round trip it is 7.05 seconds shorter (11.21 s to 4.16 s over prepare, admission and attempt): about the 1,182 round trips removed. At run 21's loaded 18 ms those round trips would be about 21 seconds.
- Request units fall less than calls (22% with three reused steps), because the reads removed are small point reads of about 1 RU each; the bytes of the results themselves are still read each time a result's content is read.
- What a hand-over with three reused steps still makes: conversations (180) and runs (177), which 1.0.163 already confirms once a second, steps (95), result items (80) and messages (27).

### Running the benchmark

```powershell
python scripts/benchmark_orchestration_handover.py --base-ref <ref before the change> --out handover_results.json
```

`--quick` runs three gather steps only, `--gathers`, `--round-trips` and `--result-bytes` choose other configurations, and `--report handover_results.json` prints the tables again from a saved run.

## What remains

- **The result item calls left** with three reused steps are by design: 38 guard reads (the write paths' reads before their compare-and-swap, made now, and about one a second per store), 10 commit rows and 20 manifest reads (the stores for prepare, admission and the attempt each read every reused result's once, and committing a new result reads its manifest now), 8 writes and 4 reads of a receipt not yet committed.
- **Conversations and runs** are now most of a hand-over's Cosmos calls (357 of 559 with three reused steps). Each is one document, confirmed once a second since 1.0.163, but by several readers (the attempt's lease and the result access among them), each with its own confirmation.
- **A result's content** (its data sections) is read from storage each time it is read. Its bytes are immutable once committed, but they can be large, so keeping them is a memory question for another change.
