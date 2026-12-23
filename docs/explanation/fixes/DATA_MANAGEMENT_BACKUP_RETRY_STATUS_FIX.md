# Data Management Backup Retry Fix

**Fixed in version: 1.0.287**

## Issue Description

Retrying a backup job in **Backup & Recovery > Jobs** failed for any backup that had started.
The admin saw "Data Management job retry could not be queued." and the job stayed failed or
canceled. Nothing was saved. Only a backup canceled before it started could be retried.

## Root Cause

`retry_data_management_backup_job` in `functions_data_management.py` sets the checkpoint state
back to `BACKUP_RESOURCE_STATUS_PENDING` before requeueing the job. The name is defined in
`functions_data_management_backup_state.py`, and the module imported three of its sibling
statuses from there but not this one. Every retry of a backup with checkpoint state raised
`NameError` at that line. The retry route catches any exception and returns HTTP 400 with the
generic message above.

A backup canceled before it started has no checkpoint state, skips that line, and was
retried normally. That is why the failure did not show in the existing tests, none of which
called the real retry function for a backup. It has been present since durable backups were
added in 0.250.073.

## Technical Details

### Files Modified

- `application/single_app/functions_data_management.py`: `BACKUP_RESOURCE_STATUS_PENDING`
  added to the existing import from `functions_data_management_backup_state`.
- `application/single_app/config.py`: version 1.0.287.
- `functional_tests/test_data_management_backup_retry.py`: new.

### Code Change

```python
from functions_data_management_backup_state import (
    BACKUP_RESOURCE_STATUS_CANCELED,
    BACKUP_RESOURCE_STATUS_COMPLETED,
    BACKUP_RESOURCE_STATUS_FAILED,
    BACKUP_RESOURCE_STATUS_PENDING,
    ...
)
```

"pending" is the status a new backup state starts with, so a retried backup's state reads the
same as one that was queued for the first time.

### The Rest of the Retry

The lines after the failing one had never run for a backup with checkpoints, so the tests run
the whole path, from the retry to a worker picking the job up:

1. The job is saved as queued with its result, error, lease and source lock cleared. A
   cancellation is cleared from the job and its state and kept as `last_cancellation`.
2. The checkpoint state is saved as pending in the queued phase, keeping each resource as it
   was: completed resources keep their artifacts, failed ones stay failed.
3. The route hands the job to the app's executor and returns 202.
4. A worker claims the job and takes the backup source lock, then opens the saved state the
   way the backup run does. The plan fingerprint, source scope and cutoff still match, the
   attempt history records a second attempt, the completed resource is skipped as done, and
   the failed one resumes as its second attempt.

No other change was needed.

## Validation

`functional_tests/test_data_management_backup_retry.py` loads the real module over an
in-memory job store and calls the real retry function:

| Test | Before | After |
|---|---|---|
| Failed backup with checkpoint state | `NameError` | Queued, state pending, worker resumes it |
| Canceled backup with checkpoint state | `NameError` | Queued, cancellation cleared and kept as history, worker resumes it |
| Backup canceled before it started | Passed | Passed |
| Admin retry route with the real function | 400 "could not be queued" | 202, job submitted, admin action logged |

## Impact

Admins can retry a failed, canceled or stale backup again, and it continues from the
resources it already wrote instead of starting over.
