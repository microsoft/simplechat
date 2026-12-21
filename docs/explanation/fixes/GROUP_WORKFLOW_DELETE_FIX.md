# Group Workflow Delete Fix (v1.0.281)

## Issue

Deleting a group workflow always failed. The delete dialog stayed open and showed
"Unable to delete workflow right now.", and the workflow, its runs and their saved results
stayed in place. Personal workflows were not affected.

## Root cause

`delete_group_workflow` in `functions_group_workflows.py` marks the workflow as deleting with
`datetime.now(timezone.utc)`, but the module never imported `datetime` or `timezone`. Python
raised `NameError` on that line, before the first write. The route handles only the storage
errors that leave a deletion retryable, so the `NameError` became Flask's generic HTML 500, which
the page reports as "Unable to delete workflow right now." Nothing was written: the workflow
was not marked as deleting, no run was cancelled, and no deletion was logged.

The existing tests did not see it. The route tests ran the real route body with a mock in place
of `delete_group_workflow`, and the group parity test ran a stand-in copy of the function in a
namespace that already held `datetime` and `timezone`. No test ran the real function.

Fixed in version: **1.0.281**

## Technical details

### Files modified

- `application/single_app/functions_group_workflows.py`: imports `datetime` and `timezone`.
- `functional_tests/test_workflow_delete_real_function.py`: new.
- `application/single_app/config.py`: version 1.0.281.
- `functional_tests/cosmos_response_boundaries.json`: refreshed for the changed module.

### The rest of the function

`delete_group_workflow` had never run past its first write, so the new test runs all of it. It
needed no other change. In order, it:

1. marks the workflow `deleting`, so other requests can see a deletion is under way (a cancel
   request, for example, gets a conflict that says so);
2. for each of the workflow's runs: tombstones the run's runtime control, so a run waiting for an
   approval, an output, a recovery decision or a Microsoft 365 sign-in can't continue; deletes
   the run's saved results and journal rows; deletes its public run items; deletes the run;
3. deletes the workflow definition.

Each run's tombstone stays in the run items container, so a deleted run can never be resumed or
started again under the same id. This is the same sequence as `delete_personal_workflow`.

### Tests

`functional_tests/test_workflow_delete_real_function.py` imports the real application modules.
Only the Cosmos containers are doubled, keyed by partition and id, with ETag preconditions. The
runtime store and the result store are the real ones.

- **The real delete function, group and personal.** A workflow has two runs, each with a saved
  result and a public run item: one finished, and one waiting for an approval. A run of another
  workflow in the same workspace is stored too. After the delete:
  - the first write marks the workflow `deleting`, and the last deletes the definition;
  - each run's tombstone is written before any of its history is removed;
  - the waiting run's approval and a new claim are both refused;
  - only the two tombstones remain of the two runs;
  - the other workflow, its run, its run item and its saved result are untouched.
- **A missing workflow** returns `False` and writes nothing.
- **The real routes**, `DELETE /api/group/workflows/<id>` and `DELETE /api/user/workflows/<id>`,
  registered from `route_backend_workflows` with the real functions behind them: 200, and one
  `workflow_deletion` activity record with the right workspace. Group membership and account
  restrictions are admitted by the test, because their own tests cover them.

## Validation

| | Before | After |
|---|---|---|
| Delete a group workflow | `NameError`, HTML 500, "Unable to delete workflow right now." Nothing changed | 200; the workflow, its runs, run items and saved results are removed, and the deletion is logged |
| A group run waiting for an approval when its workflow is deleted | Kept waiting | Cancelled by its tombstone; an approval is refused |
| Delete a personal workflow | Worked | Works, now covered by a test of the real function |

Before the import was added, the group cases of the new test failed with
`NameError: name 'datetime' is not defined`, and the personal cases passed. With it, all pass.

## Related

- [Group Workflows](../features/GROUP_WORKFLOWS.md)
- [Workflow Save After Deletion Fix](WORKFLOW_SAVE_AFTER_DELETION_FIX.md)
