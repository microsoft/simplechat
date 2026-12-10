# An Attempt's End Is in the Turn Ledger Before Its Lease Is Released Fix

## Header

- **Title:** A reader that saw a run finished could read its turn's ledger without the attempt's end
- **Version:** 1.0.167
- **Issue:** `test_a_failed_attempt_and_the_one_that_follows_it_are_one_turn_in_the_ledger` failed in CI on PR 2168: the turn's ledger ended with the second attempt `started`, not `ended`. The test waits until both attempts have a final status and no lease, then reads the ledger. The same race was on Development: adding 0.6 seconds after the attempt's close made the test fail on a clean Development checkout too.
- **Root cause:** `HarnessExecution._finalize` saved the run's final status, published the answer, then released the attempt's lease (`lease.close(release=True)`). After that it logged the outcome and settled the question, and only then did `execute()`'s `finally` record the attempt's end in the turn's ledger (`_record_attempt_ended`). Between the release and that entry, anyone who read the run saw it finished with no lease, and anyone who then read the ledger saw the attempt still started: the test, the owner's ledger export, or a server process waiting for the attempt to end.

## Technical details

### Files modified

- `application/single_app/functions_orchestration_execution.py`
  - `HarnessExecution` keeps the turn's ledger while it executes (`_turn_ledger`) and whether the attempt's end is in it (`_attempt_end_recorded`).
  - `_finalize` records the attempt's end with the run as the close saved it, before `lease.close(release=True)`.
  - `_record_attempt_ended(result, saved=None)` records once. `execute()`'s `finally` still calls it: when the close did not release the lease (the close failed and `_finish` saved the run as failed), the lease is released after this by `close()`, so the end is still recorded first.
  - The entry is the same as before: the attempt's status as saved and the failure it closed with.
- `functional_tests/test_orchestration_turn_ledger_recording.py`
  - New: `test_an_attempt_is_ended_in_the_ledger_before_its_lease_is_released`. It wraps `ExecutionLease.close` so that each release is followed at once, in the attempt's own thread, by a read of the saved ledger. A failed attempt and the one that follows it must each have their end in the ledger when they release. No timing is involved: the read happens at the release.
  - `test_a_failed_attempt_and_the_one_that_follows_it_are_one_turn_in_the_ledger` is unchanged.
- `docs/explanation/features/ORCHESTRATION_TURN_LEDGER.md`: the attempt's end is recorded before its lease is released.
- `application/single_app/config.py`: version 1.0.167.

### The rule

An attempt's end is in its turn's ledger before its lease is released. The lease is released in one of two places:

| Where the lease is released | When the end is recorded |
| --- | --- |
| `_finalize`, once the answer is published and the run saved | Just before the release, with the run as saved |
| `close()`, after `execute()` returns, when the close did not release it | In `execute()`'s `finally`, which runs before `close()` |

Recording the end costs what it did: one write of the ledger. It now happens while the attempt still holds its lease.

### Testing

| Test | Before (Development 1.0.166) | After |
| --- | --- | --- |
| `test_an_attempt_is_ended_in_the_ledger_before_its_lease_is_released` | Fails: at each release the ledger held no end for that attempt (`[('run-1', []), (<second>, [])]`) | Passes: `failed` for the first attempt, `completed` for the second |
| `test_a_failed_attempt_and_the_one_that_follows_it_are_one_turn_in_the_ledger`, with 0.6 s added after the question is settled | Fails: the ledger ends with the second attempt `started` | Passes |
| The same test, unchanged and with no added delay | Passes locally; failed once in CI | Passes |

Also run, one pytest process per file: every functional test file that reads the turn ledger, the server continuation, harness execution and harness routes files, and the off-goldens.

### Impact

- The owner's ledger export, and any process that waits for an attempt to end, read the attempt's end as soon as they see the run released.
- Nothing about what is recorded changes, and no other order changes. The question is settled, the outcome logged and a retried question's attempt state saved after the release, as before.

## Validation

- Before: an attempt released its lease, then logged its outcome and settled its question, then recorded its end. A reader in that gap read a finished run whose attempt the ledger still showed as started.
- After: the end is in the ledger when the lease is released. The new test reads the ledger at each release and finds the end every time.
