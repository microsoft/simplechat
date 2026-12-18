# Import Layering: Orchestration Validator Fix

**Version: 1.0.295**

Fixed in version: **1.0.295**, recorded in `application/single_app/config.py`.

## Issue

The plan validator and the capability registry imported modules that import them. Six such links
were on the import layering guard's allow-list (`functional_tests/import_layers.json`):

| Importer | Imported |
|---|---|
| `functions_orchestration_schema` | `functions_orchestration_workflow_runs`, `functions_orchestration_workflow_results`, `functions_orchestration_workflows`, `functions_orchestration_workflow_handoffs` |
| `functions_orchestration_registry` | `functions_orchestration_workflow_context` |
| `functions_orchestration_workflow_run_wait` | `functions_orchestration_workflow_context` |

## Root cause

- `validate_dependency_plan` checks a workflow run, results, proposal or handoff step with that
  capability's preparer. Each preparer lives in the module that runs the step, and each of those
  modules imports the schema, so the validator imported them inside the function.
- The registry's four workflow capability gates called the planning context's availability checks,
  and the planning context imports the registry for the capability ids and settings keys.

## Technical details

This is the first part of stage 7 of the import layering plan.

### The validator receives its preparers

| New module | Holds |
|---|---|
| `functions_orchestration_step_preparers` | `WorkflowStepPreparers`, a frozen object with one required, callable field per preparer, and `require_workflow_step_preparers` |
| `functions_orchestration_workflow_step_preparers` | `build_workflow_step_preparers`, whose four loaders each import one preparer from its step module |

`validate_dependency_plan`, `validate_plan` and `normalize_plan` take a required keyword
`workflow_step_preparers` with no default. A call without it raises `TypeError`, and so does an
object of another type. The executor (`_execute_dependency_plan`), the planner (`_normalize`) and
the plan editor (`validate_edited_plan`) build it.

Each field is a loader: the validator calls it when a plan has that step and then calls the
returned preparer itself. A step module is still loaded only when a plan has that step, as when the
validator imported it, and the frames of a refusal are the same as before. The recorded error sites in the golden fixtures, such as
`functions_orchestration_workflows.py:prepare_workflow_proposal_arguments <
functions_orchestration_schema.py:validate_dependency_plan`, do not change.

### The availability checks move below the registry

| New module | Holds | From |
|---|---|---|
| `functions_orchestration_capability_allowlist` | the four workflow capability ids and settings keys, `RETIRED_CAPABILITY_ALIASES`, `CapabilityResolutionError`, `_allowed_ids`, `capability_allowlisted` | `functions_orchestration_registry` |
| `functions_orchestration_workflow_availability` | the workflow reason codes, the `*_configured`, `*_gate`, `*_settings_gate`, `*_ready` and `*_unavailable_reason` checks | `functions_orchestration_workflow_context` |

The registry's gates and the run waits read the checks from
`functions_orchestration_workflow_availability`. Every other module that imported a moved name
through the registry or the planning context now imports it from its new module (31 import
statements in 20 modules). The old modules keep no alias: each still imports only the moved names it
uses itself, 11 in the registry and 12 in the planning context.

Tests that replaced a moved check on the planning context would otherwise patch a copy the registry
no longer calls. The four such patches now patch the availability module, a test that recorded the allowlist's
log call on the registry records it on the allowlist module, and the 22 reads and 2
identity checks of moved names in tests use the new modules.

### Behaviour

Unchanged. Of 493 definitions in the three changed modules and the two new ones, 18 differ:

- `validate_dependency_plan`, `validate_plan` and `normalize_plan` take and pass the preparers; the
  validator calls them through the object.
- The registry's seven workflow gate helpers import from the availability module.
- Four settings and role gates import `capability_allowlisted` at the top of the new module instead
  of inside the function.
- The four `*_unavailable_reason` checks call `log_event` with the same fixed message, level and
  `extra` that `_log_context` built for them. `_log_context` stays in the planning context for its
  other callers.

### Guards

`test_orchestration_validator_layering.py` (new) checks that the six links stay off the allow-list,
that the schema does not import the step modules, that the registry and the run waits do not import
the planning context, that each moved definition has one copy, that the keyword is required with no
default, that each loader returns the step module's own function, and that building the object loads no
step module.

### Files modified

- New: the four modules above, and `functional_tests/test_support/workflow_step_preparers.py`, which
  tests use to build the object.
- `functions_orchestration_schema.py`, `functions_orchestration_executor.py`,
  `functions_orchestration_planner.py`, `functions_orchestration_plan_editing.py`,
  `functions_orchestration_registry.py`, `functions_orchestration_workflow_context.py`,
  `functions_orchestration_workflow_run_wait.py`.
- `functional_tests/import_layers.json`: four new modules, six links removed.
- 44 test files and test helpers pass `workflow_step_preparers()` in 88 calls to the validator. Five tests that
  read which module defines or imports a moved name were pointed at the new modules, and two shared
  test helpers that call the validator or rebuild the registry from source pass or load the new
  modules.

## Validation

- `test_import_layering.py`: 52 allow-listed links, none added.
- `test_orchestration_validator_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- The golden fixtures are unchanged.
