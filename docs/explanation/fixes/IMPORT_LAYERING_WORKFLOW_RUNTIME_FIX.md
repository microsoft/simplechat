# Import Layering: Workflow Runtime Fix

**Version: 1.0.283**

Fixed in version: **1.0.283**, recorded in `application/single_app/config.py`.

## Issue

The modules that start, continue and execute a workflow run imported each other in a ring. Thirteen
such links were on the import layering guard's allow-list (`functional_tests/import_layers.json`):

| Importer | Imported |
|---|---|
| `functions_workflow_runtime` | `functions_group_workflows`, `functions_personal_workflows`, `functions_m365_runtime`, `functions_workflow_runner` |
| `functions_workflow_readiness` | `functions_artifact_publication`, `functions_tabular_generated_exports` |
| `functions_workflow_plan_replay` | `functions_orchestration_execution`, `functions_personal_workflows`, `functions_workflow_drafts` |
| `functions_workflow_chat_execution` | `functions_orchestration_bootstrap`, `functions_orchestration_execution`, `functions_orchestration_planner`, `functions_workflow_runtime` |

## Root cause

- `functions_workflow_runtime` held both the submission of a run, which orchestration and the MCP tools
  use, and its background continuation, which starts the runner. The runner can execute a task that
  queues another run, so the two halves belong on different sides of it.
- Plan replay and chat execution imported the runtime for one access check.
- The workflow stores imported plan replay for the saved form of its task.
- The runtime imported chat execution to cancel the chat runs a workflow run started.

## Technical details

This is the second part of stage 6 of the import layering plan.

| New module | Holds | From |
|---|---|---|
| `functions_workflow_runtime_worker` | `continue_durable_workflow_run`, `resume_m365_durable_workflow_run`, `check_durable_workflows_once` and the worker pool | `functions_workflow_runtime` |
| `functions_workflow_execution_access` | `_authorize_execution` | `functions_workflow_runtime` |
| `functions_workflow_plan_replay_contract` | the replay task's type and name, `REFUSAL_MESSAGES`, `PlanReplaySaveError`, `attach_plan_replay`, `stored_plan_replay_task`, `normalize_plan_replay_update` and its helpers | `functions_workflow_plan_replay` |
| `functions_workflow_chat_cancellation` | `cancel_workflow_chat_executions`, `WorkflowChatExecutionError` | `functions_workflow_chat_execution` |

The worker sits above the runtime and the runner. The other three sit below the modules that share
them. Five more links left the list with these cycles:

- `functions_native_analysis_results` to `functions_saved_analysis` and
  `functions_tabular_generated_exports`
- `functions_orchestration_scheduler` to `functions_orchestration_bootstrap` and
  `functions_orchestration_execution`
- `functions_orchestration_workflow_context` to `functions_personal_workflows`

### Behaviour

Unchanged. Runs are submitted, continued, resumed, cancelled and replayed by the same code. Four
definitions differ only in where they import from. `_authorize_execution` reads the group roles from
`functions_group_workflow_policy`, where they are defined. `continue_durable_workflow_run` no longer
assigns its first read of the run's control state, because the next call replaces it; the read itself
stays.

### Guards

`test_workflow_execution_layering.py` (new) checks that each moved definition has one copy, that the
runtime does not import its worker, the runner, plan replay or chat execution, that plan replay and
chat execution do not import the runtime, and that the four modules have no allowed link.

### Files modified

- New: the four modules above.
- `functions_workflow_runtime.py`, `functions_workflow_plan_replay.py`,
  `functions_workflow_chat_execution.py`: the definitions are replaced by imports of those still used
  there.
- `background_tasks.py`, `functions_workflow_runner.py`, `functions_personal_workflows.py`,
  `functions_group_workflows.py`: import the moved definitions from their new place.
- `route_backend_orchestration.py`: imports `WorkflowPublicValidationError` from
  `functions_workflow_definitions` instead of reading it through the replay module.
- `functional_tests/import_layers.json`: four new modules, eighteen links removed.
- Existing tests that load or patch the moved definitions use their new place. Assertions about
  behaviour are unchanged.

## Validation

- `test_import_layering.py`: 58 allow-listed links, none added.
- `test_workflow_execution_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- All 120 definitions of the three split modules were compared with the previous version by syntax
  tree. The five that differ are the ones described above.
