# A File Is Not Failed While Its Run Is Working

Version: 1.0.42
Fixed in: 1.0.42

## Issue

Since 1.0.19 a file that nothing works on is failed with `output_wait_limit`. The limit is two of
the file's leases, 240 seconds. This is item 70 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](../features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md);
[ORCHESTRATION_WAITING_RUNS_AND_THEIR_RECORDS.md](../features/ORCHESTRATION_WAITING_RUNS_AND_THEIR_RECORDS.md)
describes it.

In the sixteenth test run a Word file was failed this way while its run was still working:

| Time | What happened |
| --- | --- |
| 06:24:34 | The run's content check was accepted. |
| About 06:26:42 | The file's record was made. |
| Until about 06:30:47 | The run checked the answer of a parallel compose step, holding its execution lease. |
| 06:31:02 | A poll of the run's page read the file and failed it: due for 259 seconds against the 240-second limit, `claim_holder=none`. |
| 06:35:08 | The file step failed with `output_wait_limit`. |

Nothing could have made an attempt at the file in that time.

## Root Cause

`output_due_since` read only the file's record. A live lease on the file, or a retry still to
come, stopped the clock. The run's execution lease was not read.

But both makers of a file's attempt work under the file's run:

- The run makes its own attempt under its execution lease: the first in `execute_render_file`,
  and later ones in `resume_render_file` when the run is continued.
- The scheduler claims the run (mode `outputs`) before it makes an attempt. While the run is
  held, it defers (`owned_or_not_due`).

So while the run holds its lease, the run is working and nothing else can claim the attempt. The
file's clock ran through time in which no attempt could be made.

## What Changed

### The rule (`functions_orchestration_output_wait.py`)

- `output_due_since(record, now, *, run)` and `output_wait_limit_reached(record, now, *, run,
  lease_seconds)` take the file's run.
- A live execution lease on the run stops the clock, as a live lease on the file does. A lease
  whose expiry cannot be read is taken as live, as the run's own lease reader takes it.
- Otherwise the file is due from the latest of:
  - its last write,
  - the end of its lease,
  - its retry time,
  - the end of its run's last lease.
- How the end of the run's last lease is read:
  - A lease still named on the run ended at its expiry. A holder that was lost with its lease
    live (an expired lease with no successor) is still caught: the clock starts at that expiry.
  - A released lease is gone from the run. It ended no later than the run's last write
    (`updated_at`), which is the moment taken.
- A run that is unknown (`None`) never makes a file due, since whether it holds the file cannot
  be said.
- `file_wait_limit_reached(record, now, *, lease_seconds)` is the file's part alone. The run can
  only stop the clock or start it later, never earlier. So a file within the limit by its own
  record is within it, and its run need not be read.

### Where a file is failed (`functions_orchestration_rendering.py`, `functions_orchestration_output_store.py`)

- `_read_record_state` checks `file_wait_limit_reached`. It is reached from `read` and
  `list_public_outputs`: the page's poll, the executor's progress, `_file_state`,
  `reconcile_run_outputs` and output history. A file within its limit is read without its run,
  as before.
- A file past it goes to `_fail_unattended`, which decides inside the failure's write:
  - `OrchestrationOutputStore.fail` takes `admit(record, run)`. `_mutate` asks it with the file
    and its run as that write reads them. `False` writes nothing.
  - The write is conditional on the etags of both. A claim of the file or of the run made after
    the question was asked fails the write, and the next try reads it and asks again.
- The failure's record (`output_wait_limit_reached`) is written once, by the read whose write
  failed the file, with the facts the decision was made on.

### The run's own attempts (`resume_render_file`)

- The scheduler defers every file of a run whose continuation needs the person's sign-in
  (`continuation_requires_session`, deferred as `session_required`). It leaves them to the run.
- But the run made the attempt only at a file whose own results named an external source (an
  action, the web or an agent). A file in such a run whose results named none was never tried
  again after an interrupted attempt.
- Before 1.0.42 the wait limit failed that file after 240 seconds. With the run's lease counted,
  the run's continuations would keep restarting the clock and hold the file to the run's
  deadline. The request that started the run continues it, and so does its page after 60 quiet
  seconds.
- From 1.0.42 the run makes the attempt, when one is due, at every file of a run that needs the
  person's sign-in, as well as at a file whose results name an external source. The scheduler
  still makes it for every other file. So whenever the run holds its lease, the run is what
  makes the file's attempt or what keeps the scheduler from making it.

### Records

`[ORCHESTRATION_OUTPUT] A run is waiting on a file.` and `[ORCHESTRATION_OUTPUT] A file nothing
worked on reached its wait limit.` gain two fields:

| Field | Meaning |
| --- | --- |
| `run_lease_live` | Whether the file's run holds a live execution lease. Empty when the run could not be read. |
| `run_lease_ended_seconds` | How long ago the run's last lease ended. Empty while one is live. |

`due_seconds` now counts from the later of the moment the file became due and the end of its
run's last lease. Codes, booleans and durations only: no name, content or identifier.

### Files Modified

| File | Change |
| --- | --- |
| `functions_orchestration_output_wait.py` | The run's part of the rule, `file_wait_limit_reached`, the two record fields |
| `functions_orchestration_output_store.py` | `fail(..., admit=)`, asked inside `_mutate` with the file and its run as the write reads them |
| `functions_orchestration_rendering.py` | `_read_record_state` and `_fail_unattended` decide at the failure's write; `resume_render_file` makes the attempt in a run that needs the person's sign-in |
| `functional_tests/cosmos_response_boundaries.json` | The module digest of the output store's five owners. Their boundaries are unchanged. |

## Known Limits

- The run's detail read (`public_outputs_and_artifacts`) and `resume_render_file` check only
  the run's deadline, not the wait limit, as before. The page's poll and the executor's progress
  apply the wait limit.
- A run that needs the person's sign-in is continued only by the request that started it or by
  its page. With neither, nothing reads its files to fail them, and they wait for the run's
  deadline, which the scheduler enforces. This is unchanged.
- Any write to the run after its lease was released moves the clock's start with it. The
  failure can then come later than 240 seconds after the lease ended, never earlier.

## Validation

| Test | What it covers |
| --- | --- |
| `test_orchestration_output_wait_run_lease.py` (new) | The sixteenth run replayed: a file whose run holds a live lease is not failed at 259 seconds, nor 600 seconds later, through `read` and `list_public_outputs`, and nothing is written or logged. Once the run's lease is released, or expires, and nothing claims the file, it is waiting at 240 seconds and failed at 241, with the facts it was decided on and their telemetry. A live claim on the file still keeps it. A claim of the run made while the failure is written keeps the file. The record of a wait says the run holds its lease. The run's part of the rule as a table, and that the full rule implies the file's part. A run that needs the person's sign-in makes the next attempt at a file whose results name no external source, and a run that does not leaves it to the scheduler. |
| `test_orchestration_output_wait_limit.py` | Updated: the run is passed to the rule, and the record carries the two new fields |
| `scripts/check_cosmos_response_boundaries.py` | No review gaps |

| | Before | After |
| --- | --- | --- |
| A file due for 259 seconds while its run checks a parallel step's answer | Failed with `output_wait_limit` | Waits. Its clock starts when the run's lease ends. |
| A run's lease expires with no successor, and nothing claims the file | Failed 240 seconds after the file was due | Failed 240 seconds after the later of the file being due and the lease's expiry |
| The run is claimed while the failure is being written | Failed: only a claim of the file kept it | The write conflicts, the rule is asked again, and the file is kept |
| A file in a run that needs the person's sign-in, whose results name no external source, after an interrupted attempt | Never tried again; failed after 240 seconds | Tried again by the run's next continuation |

Not measured: none of this has run in the deployed application.
