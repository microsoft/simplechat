# Retries No Longer Wait Behind Repeated Ownership Reads Fix

## Header

- **Title:** A retry's hand-over and its reuse of saved steps waited behind thousands of reads of the same two records
- **Version:** 1.0.163
- **Issue:** In run 21, three held answers (OIG-11 t1, FAA-02 t1, TRE-14 t5) were delivered by a second attempt. Preparing and starting that attempt took 15.7 to 87.0 seconds, and its reuse of the first attempt's steps took 19.5 to 118.3 seconds, although a reused step does no new work. The planner's context build before a plan revision took 8.1 to 19.7 seconds. From 1.0.145 that build runs while the answer step waits, for every answer that states a gap.
- **Root cause:** Before nearly every read of its checkpoints and results, an attempt checked that its conversation was still the person's and that its run was still its own. Each check read the conversation and the run again, however recently the same check had read them.
  - `ExecutionLease.read` read both. It was called 400 to 900 times an attempt: by the checkpoint store before each document, by the result store before and after each item, by the cancellation probe, by `before_step`, `begin_step`, `commit` and the proofs of retained work.
  - A retained result's check (`OrchestrationResultAccess`) read its producer's run and the conversation again for every result it opened.
  - A proof of retained work (`validate_resume`) authorized the conversation once for each checkpoint document it read. A hand-over proved the same retained work three times: when the next attempt was prepared, when it was admitted and when it started.
  - In run 20, one instance made about 71,000 Cosmos calls in 137 seconds during a hand-over, about 520 a second: 26,000 reads of conversations, 22,000 of runs and 15,500 of result items. Their median was 5 to 6 ms each, but the instance spent its time making them, and the hand-over, the reused steps and the planner's context build all waited behind them. During run 21's three context builds, the instances made 120 to 300 Cosmos calls a second, 45% to 77% of them reads of conversations and runs.

## Technical details

### Files modified

- `application/single_app/functions_orchestration_confirmation.py` (new)
  - `CONFIRMATION_SECONDS = 1.0`: how long one read confirms a record for the checks that only read.
  - `Confirmation(read)`: a reader whose result is accepted by the next checks for `CONFIRMATION_SECONDS`. `now()` reads at once. A failed read is never kept.
  - `read_now(read)`: the check before a write, also for a reader that accepts a confirmation.
- `application/single_app/functions_orchestration_recovery.py`
  - `ExecutionLease.read()` still reads the run and the conversation now, and records what it read.
  - `ExecutionLease.confirmed()` and `authorized()` return the run and the conversation as the lease last confirmed them, when that was less than `CONFIRMATION_SECONDS` ago, and read now otherwise. The lease's own ownership (token, claim, expiry against the clock, latest attempt) is checked every time.
  - `ExecutionLease.update()` refreshes the confirmation with the record it saved. `cancel_requested()` uses `confirmed()`.
  - `ExecutionCheckpoints` reads its checkpoints with `lease.confirmed`, proves retained work with `lease.authorized`, and writes checkpoints with `lease.read`. `before_step`, `previous_terminal_result`, `begin_step` and `commit` check with `confirmed()`; the checkpoint write that follows `begin_step` and `commit` reads now.
  - `checkpoint_store(..., authorize_write=None)` passes the write check to the store.
  - `prepare_retry` fences the old attempt's checkpoints and checks the run before creating the next attempt with `read_now(authorize)`.
- `application/single_app/functions_orchestration_checkpoints.py`
  - `CheckpointStore(..., authorize_write=None)`: `initialize`, `adopt_claim`, `fence` and every `_write` check with `authorize_write`; reads check with `authorize`. Without `authorize_write`, both use `authorize`, as before.
- `application/single_app/functions_workflow_result_store.py`
  - `for_orchestration_execution` and `bind_orchestration_execution` take `confirm_execution`. A check that only reads uses it; a writable check reads now (`check_execution`).
- `application/single_app/functions_orchestration_results.py`
  - `OrchestrationResultAccess` keeps one `Confirmation` per conversation and producer run. A check that only reads accepts it; a check before a write reads now. Within one bounded read or single check each document is still read once.
  - `authorize_producer(..., current=False)`: `current=True` reads the conversation and the run now without requiring the producer's attempt to be running (`for_write` still requires it).
- `application/single_app/functions_orchestration_result_runtime.py`
  - A step's new result is admitted into the attempt's saved state on a read made now (`current=not reused`); a reused result's check only reads. Without this, a conversation deleted while a step ran was seen by the next read instead of at the step's own admission.
- `application/single_app/functions_orchestration_services.py`
  - `admitted_result_aliases` checks each stored alias's producer on a read made now (`authorize_producer(current=True)`, once per producer) before it opens the alias. Admission comes before a plan is validated, edited, restored or claimed, or a run starts, with those aliases; the open that follows accepts the confirmation it made.
- `application/single_app/functions_orchestration_execution.py` and `functions_orchestration_continuation.py`
  - Bind the result store with `confirm_execution=lease.confirmed`; the continuation's checkpoints and proofs use the same readers as `ExecutionCheckpoints`. The checks around external-source admission and configuration capture still read now.
  - `ContinuationExecutionLease` checks its own ownership rule (the saved v2 plan, the claimed continuation, the original attempt fields and the message identity) in `_require_owned` instead of in `read()`. A read made now and a confirmation both pass through `_require_owned`, so the lease never keeps a record its own rule refuses, and holds a kept one to that rule each time it is accepted.
- `application/single_app/route_backend_orchestration.py`
  - `_continue_failed_run` gives the hand-over one `Confirmation` of the conversation for its proofs.
  - `_validate_retry_context`, `_decide_gap` and `_revise_failed_plan` run under `_confirming_conversation_reads`: within the call, each authorization of the conversation accepts the call's confirmation of the last second.
  - `_decide_gap` and `_revise_failed_plan` log how long each part of the planner's context build took: `build_inputs_ms` (identity, conversation history, ledger, result facts), `build_plan_inputs_ms`, `build_memory_ms`, `build_sources_ms`, `build_catalogs_ms` and `build_planner_context_ms`. A part the build did not reach is logged as empty.
- `application/single_app/functions_orchestration_plan_editing.py`
  - `build_plan_edit_outcome(..., phase_seconds=None)` records the durations of its parts before the planner is called.
- `application/single_app/config.py`: version 1.0.163.

### The rule

A check that only reads accepts a confirmation made less than `CONFIRMATION_SECONDS` ago by the same reader. Every check before a write reads now, and every write keeps its own conditional write: the run's etag, the checkpoint lifecycle's token and claim, the result store's analysis guard and the publication guard. So:

- a cancellation, a deletion, a lost access or another owner is seen within one second by a check that only reads, and at once by a check before a write;
- the lease's expiry is checked against the clock every time;
- a failed read is never kept: the next check reads again;
- nothing is written on a confirmation.

### Testing

- `functional_tests/test_orchestration_handover_confirmations.py` (14 tests): checks that only read accept the confirmation of the last second and read again after it; a check before a write reads now; a cancellation is seen once the interval ends and at once by a read; a failed read is never kept; another owner and an expired lease are seen; a write refreshes the confirmation; a checkpoint write reads now while a checkpoint read does not; `read_now`; the result store's and the result access's checks; a step's new result is admitted on a read made now; a continuation lease never keeps a record its own rule refuses.
- `functional_tests/test_orchestration_dependency_runtime.py::test_failed_diagnostic_descriptors_require_current_trusted_producer[deleted]` deletes the conversation while a step runs and expects the step's result refused at admission. It failed while admission took the confirmation, which is why admission reads now.
- `functional_tests/test_orchestration_harness_execution.py::test_actual_preflight_pins_original_claim_across_store_view_rollover` (continuation cases) takes a continuation over while its old store view is still bound. It failed while the continuation lease's own rule ran only in `read()`: the read refused the new claim but had already kept it as a confirmation, so the old view's next check accepted it and the store refused at its analysis guard instead. `test_preparation_binds_result_claim_before_capability_discovery` now expects the binding's `confirm_execution`.
- `functional_tests/test_orchestration_v2_plan_backend.py`: `test_lost_conversation_rejects_edit_validation_and_claim` and `test_restore_refuses_unavailable_aliases_without_mutating_the_current_plan` delete the conversation right after a plan is saved and expect alias admission to refuse. They failed while admission took the confirmation, which is why admission reads now.
- `functional_tests/test_orchestration_render_resume.py::test_resumption_preserves_empty_source_free_files_and_catalog_aliases` arranges the run's plan in storage after the result access has confirmed the run. A running attempt's plan never changes (a revision makes a new run), so the test now dates its arrangement before the turn by moving the confirmation clock past the interval. A change to a run made within the interval is seen by the checks that only read once the interval ends, and at once by every check before a write.

## Validation

### What run 21 recorded

Run 21's telemetry records each Cosmos and Blob call, sampled; it records no model, search or memory call. During the three held answers' planner context builds (OIG-11 18.6 s, FAA-02 8.1 s, TRE-14 19.7 s), the instances serving them made 120 to 300 Cosmos calls a second, 45% to 77% of them point reads of conversations and runs, at a median of 4 to 17 ms each. In run 20, one instance made about 71,000 Cosmos calls in 137 seconds during a hand-over, two thirds of them reads of conversations and runs. The calls are the same few documents read again, and the time an attempt spends making them in turn is the time the hand-over and the reused steps waited.

### How it was measured

`scripts/benchmark_orchestration_handover.py` runs each configuration on the code before this change (the tables: Development at 1.0.162, `--base-ref origin/Development`, checked out into a temporary worktree) and on this change merged with it, through the functional tests' real HTTP harness (`scripts/benchmark_orchestration_handover_driver.py`). The route, recovery, executor, checkpoint store and result store are the shipped ones.

Assumptions:

- **Storage** is in memory, and every Cosmos call waits a simulated 6 ms round trip before it returns: run 21's median on an instance with little else running. On the instance that ran OIG-11's context build the median was 18 ms. Call counts do not depend on it; seconds scale with it.
- **The model** is scripted, so no figure includes model time. Gather steps are compose steps returning 30 KB of text each (`--result-bytes`), standing in for the cases' searches and analyses.
- **Seconds** were measured on a shared development machine running other test suites, so they vary by up to a third between runs. Call counts vary by a few calls (see Repeatability).
- **Request units** are estimated from the bytes each call returns: a point read is 1 RU per KB (at least 1), a query 2.5 RU plus 1 RU per KB, a write 5 RU plus 1 RU per KB.
- **Users** are people whose turns each go through one hand-over in the same minute, spread evenly over it. Only this path's Cosmos calls are counted.

Configurations:

| Configuration | What runs |
| --- | --- |
| `hand_over_0` | An answer step alone. Its check finds a requirement unmet, the first attempt holds its answer, and the server's next attempt delivers it from the saved check: run 21's hand-over. |
| `hand_over_2` | Two gather steps and the answer step. The first attempt completes the gathers and its answer's model call fails; the next attempt reuses both gathers and answers again (FAA-02 had 2 gather steps). |
| `hand_over_3` | The same with three gather steps (OIG-11 and TRE-14 had 3). This is also the hand-over after the planner decides to gather again (from 1.0.145). |
| `context_build_3` | The planner's gap decision (`_decide_gap`) after `hand_over_3`, up to its first model call. |

The hand-over's phases: **prepare** is from the failed attempt's end to the next attempt's admission (`prepare_retry`, the proofs), **admission** is `run_plan` admitting it, and **attempt** is the next attempt from its start to its answer (restoring retained results, reusing the steps, checking and publishing the answer).

### Results

#### `hand_over_0`: the held answer delivered from its saved check

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 1,300 | 639 | -51% |
| calls in prepare / admission / attempt | 214 / 95 / 991 | 86 / 66 / 487 | |
| reads of conversations | 572 | 218 | -62% |
| reads of runs | 512 | 205 | -60% |
| result item calls | 113 | 113 | 0 |
| seconds, prepare + admission | 1.07 | 0.75 | -30% |
| seconds, attempt | 6.75 | 3.39 | -50% |
| MB returned | 5.23 | 2.01 | -62% |
| estimated RU | 5,915 | 2,460 | -58% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: |
| 1 | 22 / 11 | 99 / 41 |
| 10 | 217 / 106 | 986 / 410 |
| 100 | 2,167 / 1,065 | 9,858 / 4,101 |
| 1,000 | 21,667 / 10,650 | 98,577 / 41,008 |

#### `hand_over_2`: the next attempt reuses two gather steps

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 3,586 | 1,041 | -71% |
| calls in prepare / admission / attempt | 472 / 184 / 2,930 | 155 / 132 / 754 | |
| reads of conversations | 1,465 | 164 | -89% |
| reads of runs | 1,410 | 166 | -88% |
| result item calls | 623 | 623 | 0 |
| seconds, prepare + admission | 2.11 | 1.44 | -31% |
| seconds, attempt | 19.84 | 5.14 | -74% |
| MB returned | 27.00 | 3.41 | -87% |
| estimated RU | 28,084 | 3,900 | -86% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: |
| 1 | 60 / 17 | 468 / 65 |
| 10 | 598 / 174 | 4,681 / 650 |
| 100 | 5,977 / 1,735 | 46,806 / 6,499 |
| 1,000 | 59,767 / 17,350 | 468,064 / 64,994 |

#### `hand_over_3`: the next attempt reuses three gather steps

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 5,138 | 1,417 | -72% |
| calls in prepare / admission / attempt | 621 / 254 / 4,263 | 203 / 179 / 1,035 | |
| reads of conversations | 2,080 | 184 | -91% |
| reads of runs | 2,010 | 185 | -91% |
| result item calls | 940 | 940 | 0 |
| seconds, prepare + admission | 2.94 | 1.97 | -33% |
| seconds, attempt | 29.03 | 7.06 | -76% |
| MB returned | 49.19 | 4.87 | -90% |
| estimated RU | 50,423 | 5,486 | -89% |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: |
| 1 | 86 / 24 | 840 / 91 |
| 10 | 856 / 236 | 8,404 / 914 |
| 100 | 8,563 / 2,362 | 84,039 / 9,143 |
| 1,000 | 85,633 / 23,617 | 840,388 / 91,431 |

#### `context_build_3`: the planner's gap decision up to its model call

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Cosmos calls | 12 | 9 | -25% |
| reads of conversations | 7 | 4 | -43% |
| reads of runs | 2 | 2 | 0 |
| seconds | 0.20 | 0.16 | |
| MB returned | 0.10 | 0.10 | 0 |
| estimated RU | 110 | 107 | -3% |

| Users, one decision each in the same minute | Cosmos calls a second (before / after) | Estimated RU/s (before / after) |
| ---: | ---: | ---: |
| 1 | 0.20 / 0.15 | 1.8 / 1.8 |
| 10 | 2.0 / 1.5 | 18 / 18 |
| 100 | 20 / 15 | 183 / 178 |
| 1,000 | 200 / 150 | 1,835 / 1,785 |

The decision logged its build's parts in the benchmark (after): inputs 30 ms, plan inputs 0 ms, memory 0 ms, sources 16 ms, catalogs 0 ms, planner context 15 ms. In the benchmark the build is short because its own Cosmos calls are few and nothing else competes for the instance. In run 21 the same build took 8 to 20 seconds on instances busy with the reads this change removes, and its model and search calls are not in the telemetry. The new log fields measure it in the next test run.

### Repeatability

The tables are from the run against Development at 1.0.162, after this change was merged with it. The same configurations measured against Development at 1.0.145 gave the same call counts to within 3 calls (5,138 and 1,417 with three reused steps; 1,042 instead of 1,041 after with two) and an attempt that reuses three steps of 30.96 s before and 7.75 s after on a busier machine. A run before the alias-admission check measured that attempt at 43.07 s before and 8.50 s after, and 5,142 and 1,423 calls. Between runs the call counts moved by at most 6 calls in either version: lease renewals and the one-second interval depend on how long each part takes.

### Before and after, in short

- The more steps a hand-over reuses, the more the change saves: reads of conversations and runs fall from 1,084 to 423 with no gather step and from 4,090 to 369 with three, because before the change every reused step's checkpoints and results were checked with fresh reads.
- An attempt that reuses three steps spends 7.06 seconds instead of 29.03 at a 6 ms round trip. At run 21's loaded 18 ms the 3,721 calls removed would alone be about 67 seconds of waiting.
- What the hand-over's remaining calls are, with three reused steps: result items (940), then conversations and runs (369), steps and messages.

### Running the benchmark

```powershell
python scripts/benchmark_orchestration_handover.py --out handover_results.json
```

`--quick` runs three gather steps only, `--gathers`, `--round-trips` and `--result-bytes` choose other configurations, `--base-ref` compares against another git ref, and `--report handover_results.json` prints the tables again from a saved run.

## What remains

- **Opening a retained result.** Each open reads the result's analysis guard, its commit row, its manifest and its controls: about six item reads. One attempt opens the same few results about 100 times (composition, input checks, citations, finalization and the proofs), so after this change a hand-over still makes 113 result item calls with no reused step, 623 with two and 940 with three: two thirds of what remains. The store's write paths read the same guard before their compare-and-swap loops, so those reads cannot take a confirmation as they stand. That is a separate class, proposed as its own change.
- **The planner's context build.** Its own Cosmos calls are few: 12 before this change and 9 after, in the benchmark. Run 21's telemetry records Cosmos and Blob calls only, not the model endpoint, search or the planner's memory retrieval, so the rest of its 8 to 20 seconds cannot be divided from the saved runs. From this version the gap decision's and the plan revision's logs carry the duration of each part of the build, and the next test run measures it.
