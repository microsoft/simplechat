# Opening a Retained Result No Longer Rereads Records That Cannot Change Fix

## Header

- **Title:** Each time an Orchestrate attempt opened a retained result, it read the same result records from Cosmos again
- **Version:** 1.0.166
- **Issue:** A hand-over whose next attempt reuses three gather steps made 952 result item calls, and about 3,840 reads of the conversation and the run, at a 6 ms round trip in the hand-over benchmark. Its attempt took 30.4 seconds there, although a reused step does no new work. The attempt opens the same few retained results about a hundred times: to compose, to check its inputs, for citations, at finalization and in each proof of retained work.
- **Root cause:** Every open read all of a retained result's records again, whatever the record was:
  - the **analysis guard** (the result's lifecycle row) about three times: before the commit row, after it, and after the manifest record. Each guard read made two checks of the bound execution, which read the run and the conversation now;
  - the **commit row** (or the **receipt**), the **manifest record** and the **descriptor** the commit addresses, once each.

  Only the guard can change while a result is retained: its token, its claim, a stop and a deletion are written to it. The commit row and the receipt are created once and never replaced. The manifest record of a fenced result is created once. The descriptor is named by its SHA-256 and is at most 128 KB. All of them are removed only after the guard is tombstoned.

## Technical details

### Files modified

- `application/single_app/functions_workflow_result_store.py`
  - `WorkflowResultStore` keeps the opens of committed results it verified (`_verified_opens`), by their commit or receipt row. The execution views copied from it share them. A store lives for one attempt or one request (`build_orchestration_services`).
  - `_verified_open(identity, row_id)`: when this store verified the result before, reads the guard now through `_analysis_guard`, which checks the bound execution now and refuses another attempt's guard as before. If the guard is present and not deleted, the open answers from what the store verified. Otherwise it returns nothing, and the caller reads everything again, as a first open does, so it is refused with the same error.
  - `_keep_verified_open`: keeps an open only after every check of the first open passed, and only for a fenced descriptor of at most `MAX_DESCRIPTOR_BYTES`. What it keeps is copied in and out.
  - `load_committed_orchestration_result` and `load_orchestration_result_receipt` use them. A commit or receipt not found is never kept, so a later commit is seen at once.
  - `_load` is split into `_read_manifest` and `_read_payload` (the same reads), so an open can keep the fenced manifest it read.
  - Nothing else changes: the write paths, the compare-and-swap loops, `_analysis_guard`, `_analysis_control`, `_read_manifest`, the data sections and every other read are as before.
- `scripts/benchmark_orchestration_handover_driver.py` and `scripts/benchmark_orchestration_handover.py`
  - Result item calls are counted by the record they touch (guard, commit row, manifest, receipt). Blob calls are counted apart from the Cosmos totals and wait the same round trip. The report shows the calls that raised, and the users table adds result item calls a second.
- `application/single_app/config.py`: version 1.0.166.

### The rule

| Record | Can change | Read at a later open by the store that verified it |
| --- | --- | --- |
| Analysis guard | Yes: token, claim, stop, deletion | Now, at every open. The read checks the bound execution (the run and the conversation) now. Every write path and compare-and-swap loop reads it now, as before. |
| Commit row, receipt | No: created once, never replaced, removed only after the guard is tombstoned | Not again. One not found is read again each time. |
| Manifest record of a fenced descriptor | No: the same | Not again. |
| Descriptor (at most 128 KB) | No: addressed by its SHA-256 | Not again. |
| Data sections and their manifest records | No | Each time, as before. |

Each open is still a check made now, under the bounded-read rule of 0.261.380: the result access reads the producer's run and the conversation, and the guard read checks the bound execution. So:

- a deleted result is refused at its next open, by the store that deleted it and by any other;
- a revoked conversation, a disabled producer, another attempt or a reclaimed guard is refused at the next open, in any thread or copied context;
- a missing or deleted guard sends the open through every read again, so the refusal is the first open's;
- a digest that was never committed is read again each time;
- a new store (the next request, the next attempt) reads everything again;
- nothing is written on what a store verified, and nothing about the guard is kept.

### Testing

- `functional_tests/test_orchestration_result_open_reads.py` (13 tests):
  - 41 later opens each read the guard now and never the commit row or the descriptor's manifest record again; the data sections are downloaded each time;
  - every open checks the bound execution now;
  - a new store reads its records again;
  - a deleted result is refused at its next open, whether another store or the same one deleted it;
  - a fenced result is refused with the error a first open gives;
  - a revoked conversation, a disabled producer, another attempt and a reclaimed guard are refused at the next open;
  - an uncommitted digest is read again each time, and a verified open is returned as a copy;
  - prepare, save, cancel and fence read the guard now after an open, and a compare-and-swap loop replaces a guard another process changed with its current ETag on its first try.
  - With the store's keeping turned off, the first test fails and the others pass: they hold for both versions.
- `functional_tests/test_orchestration_output_lifecycle.py`: two cases delete a commit row or a manifest record without deleting its guard, which the application never does, and then list outputs through the same service. Those two cases now list through a new request (`lifecycle.restart()`), as the application would. The case that deletes the guard and every other case are unchanged.
- Run locally, one pytest process per file, on this change merged with #2168's rework: 26 files, among them `test_orchestration_result_read_amplification.py`, `test_orchestration_results.py`, `test_orchestration_export_sources.py`, `test_orchestration_output_lifecycle.py`, `test_orchestration_relational_results.py`, `test_orchestration_analysis_compare_citations.py`, `test_orchestration_operation_inputs.py`, `test_orchestration_file_outcome_projection.py`, `test_orchestration_output_history_routes.py`, `test_orchestration_internal_analysis.py`, `test_orchestration_native_results.py`, `test_orchestration_handover_confirmations.py`, `test_orchestration_harness_execution.py` and the result store suites. All pass. The full suite runs in CI.

## Validation

### How it was measured

`scripts/benchmark_orchestration_handover.py` runs each configuration on the code before this change (1.0.165, the retry hand-over change merged with Development at 1.0.164, `--base-ref`) and on this change, through the functional tests' real HTTP harness (`scripts/benchmark_orchestration_handover_driver.py`). The route, recovery, executor, result access and result store are the shipped ones, and the same driver counts both versions.

Assumptions:

- **Storage** is in memory, and every Cosmos and Blob call waits a simulated 6 ms round trip before it returns: run 21's median on an instance with little else running. Call counts do not depend on it; seconds scale with it.
- **The model** is scripted, so no figure includes model time. Gather steps are compose steps returning 30 KB of text each, standing in for the cases' searches and analyses.
- **Seconds** were measured on a shared development machine, so they vary by up to a third between runs. Call counts vary by a few calls.
- **Request units** are estimated from the bytes each Cosmos call returns: a point read is 1 RU per KB (at least 1), a query 2.5 RU plus 1 RU per KB, a write 5 RU plus 1 RU per KB. Blob calls are not in the RU or MB figures.
- **Users** are people whose turns each go through one hand-over in the same minute, spread evenly over it. Only this path's calls are counted.

Configurations:

| Configuration | What runs |
| --- | --- |
| `hand_over_0` | An answer step alone. Its check finds a requirement unmet, the first attempt holds its answer, and the server's next attempt delivers it from the saved check: run 21's hand-over. |
| `hand_over_2` | Two gather steps and the answer step. The first attempt completes the gathers and its answer's model call fails; the next attempt reuses both gathers and answers again (FAA-02 had 2 gather steps). |
| `hand_over_3` | The same with three gather steps (OIG-11 and TRE-14 had 3). This is also the hand-over after the planner decides to gather again. |
| `context_build_3` | The planner's gap decision after `hand_over_3`, up to its first model call. It opens no retained result, so it is a control: 9 Cosmos calls and 107 estimated RU before and after. |

The hand-over's phases: **prepare** is from the failed attempt's end to the next attempt's admission, **admission** is `run_plan` admitting it, and **attempt** is the next attempt from its start to its answer.

### Results

#### `hand_over_0`: the held answer delivered from its saved check

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 1,063 | 810 | -24% |
| calls in prepare / admission / attempt | 186 / 75 / 802 | 117 / 75 / 618 | |
| result item calls | 120 | 65 | -46% |
| of which guard / commit row / manifest | 80 / 12 / 18 | 47 / 1 / 7 | |
| of which writes / reads of a missing receipt | 5 / 5 | 5 / 5 | |
| reads of conversations / runs | 426 / 404 | 327 / 305 | -24% |
| Blob calls | 37 | 15 | -59% |
| seconds, prepare + admission | 0.79 | 0.79 | 0 |
| seconds, attempt | 5.70 | 4.36 | -24% |
| MB returned | 4.28 | 3.03 | -29% |
| estimated RU | 4,873 | 3,550 | -27% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: | ---: |
| 1 | 18 / 14 | 2.0 / 1.1 | 81 / 59 |
| 10 | 177 / 135 | 20 / 11 | 812 / 592 |
| 100 | 1,772 / 1,350 | 200 / 108 | 8,121 / 5,916 |
| 1,000 | 17,717 / 13,500 | 2,000 / 1,083 | 81,215 / 59,161 |

#### `hand_over_2`: the next attempt reuses two gather steps

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 3,399 | 1,414 | -58% |
| calls in prepare / admission / attempt | 432 / 163 / 2,804 | 207 / 151 / 1,056 | |
| result item calls | 633 | 184 | -71% |
| of which guard / commit row / manifest | 412 / 100 / 110 | 149 / 7 / 17 | |
| of which writes / reads of a missing receipt | 7 / 4 | 7 / 4 | |
| reads of conversations / runs | 1,334 / 1,333 | 567 / 564 | -58% |
| Blob calls | 221 | 35 | -84% |
| seconds, prepare + admission | 1.90 | 1.66 | -13% |
| seconds, attempt | 20.44 | 7.53 | -63% |
| MB returned | 25.69 | 10.78 | -58% |
| estimated RU | 26,709 | 11,329 | -58% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: | ---: |
| 1 | 57 / 24 | 11 / 3.1 | 445 / 189 |
| 10 | 566 / 236 | 106 / 31 | 4,452 / 1,888 |
| 100 | 5,665 / 2,357 | 1,055 / 307 | 44,516 / 18,882 |
| 1,000 | 56,650 / 23,567 | 10,550 / 3,067 | 445,156 / 188,822 |

#### `hand_over_3`: the next attempt reuses three gather steps

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 4,913 | 1,909 | -61% |
| calls in prepare / admission / attempt | 575 / 230 / 4,108 | 266 / 203 / 1,440 | |
| result item calls | 952 | 258 | -73% |
| of which guard / commit row / manifest | 616 / 156 / 168 | 214 / 10 / 22 | |
| of which writes / reads of a missing receipt | 8 / 4 | 8 / 4 | |
| reads of conversations / runs | 1,922 / 1,919 | 768 / 763 | -60% |
| Blob calls | 337 | 45 | -87% |
| seconds, prepare + admission | 2.87 | 2.24 | -22% |
| seconds, attempt | 30.42 | 10.32 | -66% |
| MB returned | 47.20 | 18.85 | -60% |
| estimated RU | 48,368 | 19,448 | -60% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: | ---: |
| 1 | 82 / 32 | 16 / 4.3 | 806 / 324 |
| 10 | 819 / 318 | 159 / 43 | 8,061 / 3,241 |
| 100 | 8,188 / 3,182 | 1,587 / 430 | 80,613 / 32,414 |
| 1,000 | 81,883 / 31,817 | 15,867 / 4,300 | 806,127 / 324,139 |

### Repeatability

The same change measured on Development at 1.0.162, without the retry hand-over change, gave the same result item calls with three reused steps (952 before, 258 after), 5,162 and 2,158 Cosmos calls, and an attempt of 30.88 s before and 11.25 s after. Reads of conversations and runs differ between the two bases by the checks of the attempt's own progress, which 1.0.165 confirms once a second.

### Before and after, in short

- The more results a hand-over reuses, the more the change saves: result item calls fall from 120 to 65 with no gather step and from 952 to 258 with three, and Blob calls from 337 to 45 with three, because the descriptor was downloaded at every open.
- Reads of the conversation and the run fall with them, from 3,841 to 1,531 with three reused steps: each guard read the change removes also made two checks of the bound execution, and each of those read both.
- With three reused steps the hand-over makes 3,004 fewer Cosmos calls and 292 fewer Blob calls, and at a 6 ms round trip it is 20.7 seconds shorter (33.3 s to 12.6 s over prepare, admission and attempt): about the 3,296 round trips removed. At run 21's loaded 18 ms those round trips would be about 59 seconds.

### Running the benchmark

```powershell
python scripts/benchmark_orchestration_handover.py --base-ref <ref before the change> --out handover_results.json
```

`--quick` runs three gather steps only, `--gathers`, `--round-trips` and `--result-bytes` choose other configurations, and `--report handover_results.json` prints the tables again from a saved run.

## What remains

- **Checks of the conversation and the run** are now most of a hand-over's Cosmos calls: 1,531 of 1,909 with three reused steps. Under the bounded-read rule each open of a result reads them now: once through the result access, and twice through the guard read's checks of the bound execution. Making fewer of those checks per open, or sharing them across more of an attempt's reads, is a change to that rule and its own decision.
- **The result item calls left** with three reused steps: 214 guard reads (one an open, and those of the write paths), 10 commit rows and 22 manifest records (the stores for prepare, admission and the attempt each read every reused result's once, and committing a new result reads its manifest now), 8 writes and 4 reads of a receipt not yet committed.
- **A result's content** (its data sections) is read from storage each time it is read. Its bytes are immutable once committed, but they can be large, so keeping them is a memory question for another change.
