# A Result Store's Checks of Its Attempt Are Shared Within One Bounded Read Fix

## Header

- **Title:** One check of a retained result read the attempt's run and conversation again for each part of the result it read
- **Version:** 1.0.168
- **Issue:** After 1.0.165 and 1.0.166, most of an Orchestrate attempt's remaining Cosmos calls were reads of its conversation and its run. With three reused steps, the attempt made 1,187 such reads; 726 came from the result store bound to the attempt, and 512 of those were inside a bounded read (a single check or a read operation) that already shared the result access's reads of the same records.
- **Root cause:** A result store bound to an attempt (`for_orchestration_execution`) checks the attempt (`_OrchestrationResultExecution.check`, the lease's `read`: the run and the conversation) before and after each guard and control read of a result. The bounded reads of 0.261.380 (`OrchestrationResults.read_operation()` and `single_check()`) shared the result access's reads of the producer's run and the conversation among their parts, but not the store's checks of the attempt, so one check of a result read the same two records several times.

## Technical details

### Files modified

- `application/single_app/functions_workflow_result_store.py`
  - `shared_execution_checks()` (new): a bounded read's checks of attempts. A `ContextVar` holds them, with the thread that opened them and whether they are still open.
  - `_OrchestrationResultExecution.check`: a check that only reads, within open shared checks in the same thread, reuses the bounded read's first read of the attempt. A check before a write (`writable=True`) reads now. Every field the check validates is validated on each use.
  - `_SharedExecutionChecks.close()` stops the sharing; `recheck()` checks each attempt the bounded read checked once more, now.
- `application/single_app/functions_orchestration_results.py`
  - `read_operation()` opens shared checks. Before its final validation it closes them, so the final validation reads live with no reuse, as it does for the result access, then it checks each attempt the read checked once more, now.
  - `single_check()` opens shared checks: one check of a result reads the attempt once.
- `functional_tests/test_orchestration_result_store_shared_checks.py` (new): the gate below.
- `functional_tests/cosmos_response_boundaries.json`: 17 owners in the store changed module fingerprint only; re-reviewed. 0 review gaps.
- `docs/explanation/features/ORCHESTRATION_CHECKPOINT_RECOVERY.md`, `docs/admin/orchestration.md`, `application/single_app/config.py` (1.0.168).

### The rule

| Check of the attempt | Reads |
| --- | --- |
| Outside a bounded read | Now, every time (as before) |
| Within a single check | Now, once; the others in the same check reuse it |
| Within a read operation | Now, once; the others reuse it until its final validation, which reads now with no reuse and then checks each attempt once more, now |
| Before a write, within a bounded read or not | Now, every time |
| From another thread, an independent context, or a context copied from a bounded read that has ended | Now |
| A bounded read entered inside another | Its own reads: nothing is shared between them |

A bounded read spans no write, wait or provider call. A conversation deleted, an owner changed, an attempt replaced, checkpoints deleted, a step disabled, a claim replaced or a run superseded is refused by the next check of a result, and within a read operation before it returns.

### Testing

The gate, in `test_orchestration_result_store_shared_checks.py` (13 tests):

| Test | Development 1.0.167 | 1.0.168 |
| --- | --- | --- |
| A revocation mid-turn is refused by the next check of a result: a reader's recheck, a new open, a new read operation (7 kinds: conversation, owner, attempt, checkpoints, disabled step, claim, superseded run) | Passes | Passes |
| A read operation checks its attempt live before it returns (claim replaced, run superseded during it) | Passes | Passes |
| One check of a result reads its attempt once, and the next check reads it again | Fails (more than one read) | Passes |
| A check before a write reads now within a bounded read | Fails (sharing did not exist) | Passes |
| Another thread, an independent context, and a context copied from an ended bounded read read now | Passes | Passes |
| One bounded read inside another shares nothing with it | Fails | Passes |

Unchanged and passing: `test_orchestration_analysis_compare_citations.py` (its revocation tests), `test_orchestration_operation_inputs.py`, `test_orchestration_result_read_amplification.py` (revocation during a scope and during its final manifest reads, independent and copied contexts, nested scopes), `test_orchestration_result_open_reads.py`, `test_orchestration_handover_confirmations.py`.

Locally, one pytest process per file: 153 files before merging Development 1.0.167 (every file that reads retained results, binds a result store or checks citations, the checkpoint and continuation files, and the off-goldens), then 54 on the merged code (every file that reads the turn ledger, plus the gate and the result-reading suites). All pass except failures that happen the same way on Development on this machine: `test_foundry_orchestration_polling_budget.py` (34), `test_orchestration_external_configuration_capture.py` (18), `test_orchestration_document_merge_capability.py` (4), `test_run21_provider_condition_policy.py` (6), and one browser test in `test_orchestration_planner_step_shape_value.py` (no `v2_ui/node_modules` in this worktree).

### Benchmarks

`scripts/benchmark_orchestration_handover.py --base-ref origin/Development`: Development 1.0.167 (checked out into a temporary worktree) against this change merged with it, through the functional tests' real HTTP harness: in-memory Cosmos, a simulated 6 ms round trip per call, scripted model replies. RU are estimates from returned bytes. The per-user tables assume each user's hand-over runs in the same minute.

### The held answer delivered from its saved check (no reused step)
| Measure | Development 1.0.167 (before) | 1.0.168 (after) |
|---|---|---|
| Cosmos calls | 810 | 756 |
| calls, admission | 75 | 75 |
| calls, attempt | 618 | 586 |
| calls, prepare | 117 | 95 |
| calls, conversations | 327 | 300 |
| calls, messages | 27 | 27 |
| calls, results | 65 | 65 |
| calls, runs | 305 | 278 |
| calls, steps | 86 | 86 |
| result item calls, commit row | 1 | 1 |
| result item calls, create_item | 1 | 1 |
| result item calls, execute_item_batch | 4 | 4 |
| result item calls, final (missing) | 5 | 5 |
| result item calls, guard | 47 | 47 |
| result item calls, manifest | 7 | 7 |
| Blob calls (not in the Cosmos totals) | 15 | 15 |
| calls that raised (counted above) | 19 | 19 |
| seconds, prepare | 0.25 | 0.24 |
| seconds, admission | 0.54 | 0.54 |
| seconds, attempt | 4.33 | 4.08 |
| MB returned | 3.03 | 2.72 |
| estimated RU | 3,550 | 3,223 |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
|---|---|---|---|
| 1 | 14 / 13 | 1.1 / 1.1 | 59 / 54 |
| 10 | 135 / 126 | 10.8 / 10.8 | 592 / 537 |
| 100 | 1,350 / 1,260 | 108.3 / 108.3 | 5,916 / 5,371 |
| 1,000 | 13,500 / 12,600 | 1,083.3 / 1,083.3 | 59,161 / 53,710 |

### The next attempt reuses two gather steps
| Measure | Development 1.0.167 (before) | 1.0.168 (after) |
|---|---|---|
| Cosmos calls | 1,414 | 1,128 |
| calls, admission | 151 | 151 |
| calls, attempt | 1,056 | 808 |
| calls, prepare | 207 | 169 |
| calls, conversations | 567 | 424 |
| calls, messages | 24 | 24 |
| calls, results | 184 | 184 |
| calls, runs | 564 | 421 |
| calls, steps | 75 | 75 |
| result item calls, commit row | 7 | 7 |
| result item calls, create_item | 3 | 3 |
| result item calls, execute_item_batch | 4 | 4 |
| result item calls, final (missing) | 4 | 4 |
| result item calls, guard | 149 | 149 |
| result item calls, manifest | 17 | 17 |
| Blob calls (not in the Cosmos totals) | 35 | 35 |
| calls that raised (counted above) | 23 | 23 |
| seconds, prepare | 0.53 | 0.53 |
| seconds, admission | 1.11 | 1.08 |
| seconds, attempt | 7.49 | 5.69 |
| MB returned | 10.78 | 8.14 |
| estimated RU | 11,329 | 8,624 |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
|---|---|---|---|
| 1 | 24 / 19 | 3.1 / 3.1 | 189 / 144 |
| 10 | 236 / 188 | 30.7 / 30.7 | 1,888 / 1,437 |
| 100 | 2,357 / 1,880 | 306.7 / 306.7 | 18,881 / 14,373 |
| 1,000 | 23,567 / 18,800 | 3,066.7 / 3,066.7 | 188,811 / 143,734 |

### The next attempt reuses three gather steps
| Measure | Development 1.0.167 (before) | 1.0.168 (after) |
|---|---|---|
| Cosmos calls | 1,909 | 1,490 |
| calls, admission | 203 | 203 |
| calls, attempt | 1,440 | 1,070 |
| calls, prepare | 266 | 217 |
| calls, conversations | 768 | 559 |
| calls, messages | 26 | 26 |
| calls, results | 258 | 258 |
| calls, runs | 763 | 553 |
| calls, steps | 94 | 94 |
| result item calls, commit row | 10 | 10 |
| result item calls, create_item | 4 | 4 |
| result item calls, execute_item_batch | 4 | 4 |
| result item calls, final (missing) | 4 | 4 |
| result item calls, guard | 214 | 214 |
| result item calls, manifest | 22 | 22 |
| Blob calls (not in the Cosmos totals) | 45 | 45 |
| calls that raised (counted above) | 26 | 26 |
| seconds, prepare | 0.76 | 0.76 |
| seconds, admission | 1.46 | 1.47 |
| seconds, attempt | 10.28 | 7.62 |
| MB returned | 18.85 | 13.93 |
| estimated RU | 19,448 | 14,457 |

| Users, one hand-over each in the same minute | Cosmos calls a second (before / after) | Result item calls a second (before / after) | Estimated RU/s (before / after) |
|---|---|---|---|
| 1 | 32 / 25 | 4.3 / 4.3 | 324 / 241 |
| 10 | 318 / 248 | 43.0 / 43.0 | 3,241 / 2,409 |
| 100 | 3,182 / 2,483 | 430.0 / 430.0 | 32,414 / 24,095 |
| 1,000 | 31,817 / 24,833 | 4,300.0 / 4,300.0 | 324,139 / 240,950 |

### The planner's gap decision, up to its model call
| Measure | Development 1.0.167 (before) | 1.0.168 (after) |
|---|---|---|
| Cosmos calls | 9 | 9 |
| calls, context_build | 9 | 9 |
| calls, conversations | 4 | 4 |
| calls, messages | 3 | 3 |
| calls, runs | 2 | 2 |
| Blob calls (not in the Cosmos totals) | 0 | 0 |
| seconds, context_build | 0.21 | 0.16 |
| MB returned | 0.10 | 0.10 |
| estimated RU | 107 | 107 |

The build's parts as the decision logs them (working tree): {'build_inputs_ms': 47, 'build_plan_inputs_ms': 0, 'build_memory_ms': 0, 'build_sources_ms': 15, 'build_catalogs_ms': 0, 'build_planner_context_ms': 16}

### Before and after, in short

- With three reused steps the hand-over makes 1,490 Cosmos calls instead of 1,909 (22% fewer), about 26% fewer RU (14,457 instead of 19,448), and its attempt takes 7.6 seconds instead of 10.3. Reads of conversations and runs fall from 1,531 to 1,112.
- With two reused steps: 1,128 calls instead of 1,414, attempt 5.7 s instead of 7.5.
- The held answer delivered from its saved check (no reused step): 756 calls instead of 810.
- The planner's gap decision is unchanged in calls (9); it opens no retained result.
- At 1,000 users each handing over three reused steps in the same minute: about 24,800 Cosmos calls a second instead of 31,800, and about 241,000 RU/s instead of 324,000.

### What remains

With three reused steps the attempt still reads conversations and runs about 790 times. About 400 of those are checks outside any bounded read: the result access's checks before a write (persisting a step's result), which must read now, and the store's checks around result opens made outside a single check. Bringing more of those synchronous opens inside a bounded read is a separate change.

## Validation

- Before: one check of a retained result read the attempt's run and conversation before and after each guard and control read of the result.
- After: one check reads them once; a read operation reads them once and once more, now, before it returns; every check before a write, and every check outside a bounded read, reads now. Every revocation test passes unchanged.
