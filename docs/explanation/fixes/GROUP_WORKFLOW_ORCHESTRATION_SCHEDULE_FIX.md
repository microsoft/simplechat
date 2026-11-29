# Group Workflow Orchestration Schedule Fix

Fixed in version: **0.261.498**

## Issue

Saving a group workflow that a chat created (a workflow with an orchestration origin) failed
when the workflow ran on an interval or file-sync schedule:

```
TypeError: _normalize_schedule() got an unexpected keyword argument 'orchestration'
```

This applied both when chat created the workflow and on any later save of it: a material edit,
a pause, or a save that keeps the server's origin. Personal workflows were not affected.

## Root cause

`functions_group_workflows.build_group_workflow_document`, which builds every group workflow save, normalizes the schedule with the personal
helper `functions_personal_workflows._normalize_schedule`. Since the V2 merge (commit
`864bfe8eb`, 2026-11-16), it passed `orchestration=True` to that helper when the
workflow had an origin. The helper has never accepted that argument, so every such save
raised before anything was stored.

The personal save path calls the same helper without the argument, so the minimum-interval
rule already applies the same way to workflows created in chat and workflows created by hand.

The tests that cover this, the group cases of `test_workflow_origin_provenance.py` and
`test_workflow_handoff_origin.py`, were on the known-failures list with this TypeError as
their reason.

## Technical details

### Files modified

- `application/single_app/functions_group_workflows.py`: the schedule is normalized with the
  same arguments as the personal save path.
- `functional_tests/cosmos_response_boundaries.json`: the module fingerprint of the twelve
  unchanged Cosmos owners in `functions_group_workflows.py` is re-recorded.
- `functional_tests/known_failures.txt`: the 18 entries for the group cases are removed.

### Code change

```python
schedule = _normalize_schedule(
    workflow_data.get('schedule'),
    existing_workflow=existing_workflow,
    settings=settings,
)
```

## Validation

- `test_workflow_origin_provenance.py` and `test_workflow_handoff_origin.py`: 101 passed, with
  the known-failures list switched off. Before the fix, the 18 listed group cases failed with the
  TypeError above.
- Cosmos boundary review: 0 review gaps.
