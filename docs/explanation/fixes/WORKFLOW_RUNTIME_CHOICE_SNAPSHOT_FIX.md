# Workflow Runtime Choice Snapshot Fix

## Header

- **Title:** A workflow that is not durable can choose its document action at run time again
- **Fixed in version:** **1.0.286**, tracked in `application/single_app/config.py`
- **Issue:** A workflow run that is not durable, with a task whose document action is **Choose at run time**, failed the task the first time it captured its documents or its decision. The run never reached the choice. Durable runs were not affected.
- **Root cause:** `_resolve_workflow_runtime_choice` in `functions_workflow_runner.py` saves a copy of the capture's inputs with `copy.deepcopy`. The module imports only `from copy import deepcopy`, so the name `copy` did not exist and Python raised `NameError`. Durable runs keep their capture through the durable execution and never reach those two lines.
- **Why tests missed it:** `test_workflow_goal_first_authoring.py` lifts the function out of the module and runs it in a namespace the test fills in. That namespace supplied `copy`, the name the module lacked.

## Technical details

### Files modified

- `application/single_app/functions_workflow_runner.py`: the two snapshot writes call `deepcopy`, which the module imports.
- `functional_tests/test_workflow_goal_first_authoring.py`: the namespace supplies `deepcopy`, the name the module has, and no longer `copy`.
- `functional_tests/test_workflow_runner_choice_snapshot.py`: new.
- `application/single_app/config.py`: version 1.0.286.

### Code change

```python
snapshots[key] = {'inputs': deepcopy(inputs), 'selection': None}
...
snapshots[key] = {'inputs': deepcopy(inputs), 'selection': operation()}
```

The snapshot is still a full copy, so a later change to the caller's action or source list does not change what the run saved.

### Impact

Only the run path without a durable execution changes. The saved choice, its reuse on a second call and the refusal when the task's inputs change work as the feature describes. Nothing stored changes.

## Validation

`functional_tests/test_workflow_runner_choice_snapshot.py` imports the real runner module over the offline application and runs a non-durable **Choose at run time** task through `_resolve_workflow_runtime_choice`, for recent-document criteria and for selected files, so both snapshot writes run. It checks that:

- the documents and the decision are captured once, and a second call reuses them without another model call;
- changing the caller's action and source list afterwards does not change the saved inputs.

### Before and after

| | Before | After |
|---|---|---|
| Recent-document criteria | `NameError` at the decision snapshot | Captured once, reused |
| Selected files | `NameError` at the source snapshot | Captured once, reused |
| `test_workflow_goal_first_authoring.py` | 70 passed, because it supplied `copy` | 70 passed, supplying only `deepcopy` |
