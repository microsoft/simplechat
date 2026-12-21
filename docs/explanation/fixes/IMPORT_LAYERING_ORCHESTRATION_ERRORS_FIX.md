# Import Layering: Orchestration Error Contracts Fix

**Version: 1.0.307**

Fixed in version: **1.0.307**, recorded in `application/single_app/config.py`.

## Issue

Five links on the import layering guard's allow-list (`functional_tests/import_layers.json`) were
modules that imported a module which, through others, imports them back:

| Importer | Imported | What it took |
|---|---|---|
| `functions_orchestration_models` | `functions_orchestration_planner` | `resolve_planner_client` |
| `functions_orchestration_artifacts` | `functions_orchestration_checkpoints` | `CheckpointError` |
| `functions_orchestration_artifacts` | `functions_orchestration_external_identity` | the directory service and cancelled errors |
| `functions_orchestration_artifacts` | `functions_orchestration_external_configuration` | the configuration service and cancelled errors |
| `functions_source_review` | `functions_orchestration_external_configuration` | `EXTERNAL_ACQUISITION_VERSION` |

## Root cause

Each of these pieces lived in a module that sits above its caller:

- The legacy planner client and the planner's base error lived in the planner, which imports the
  registry, which reaches the orchestration model resolver.
- The checkpoint error lived in the checkpoint store, which imports the plan checks and the registry.
  The output storage checks in the artifacts module imported it inside a function, after first
  comparing the error's module name, to avoid loading the store.
- The external directory and configuration errors, and the external acquisition version, lived in the
  modules that read the directory and the configuration, which need the application's owners.

## Technical details

This is the second half of part A of stages 7 to 9 of the import layering plan. Every link moved down:
the pieces each caller took moved into a new module below both. No function was passed in and no hook
was added.

### What moved

| New module | Holds | From | Band |
|---|---|---|---|
| `functions_orchestration_planner_client` | `PlannerError`, `resolve_planner_client` | `functions_orchestration_planner` | services |
| `functions_orchestration_checkpoint_errors` | `CheckpointError` | `functions_orchestration_checkpoints` | base |
| `functions_orchestration_external_identity_errors` | `ExternalIdentityServiceError`, `ExternalIdentityCancelledError` and their codes | `functions_orchestration_external_identity` | base |
| `functions_orchestration_external_configuration_contracts` | `EXTERNAL_ACQUISITION_VERSION`, `ExternalConfigurationServiceError`, `ExternalConfigurationCancelledError` and their codes | `functions_orchestration_external_configuration` | base |

The old modules keep no alias: each imports back only the moved names it uses itself. Every other
application module that imported a moved name now imports it from its new module:
`functions_orchestration_models`, `functions_prompt_variables`, `route_backend_orchestration`,
`route_backend_conversations`, `functions_orchestration_native_results`,
`functions_orchestration_scheduler`, `functions_workflow_plan_replay`,
`functions_orchestration_continuation`, `functions_orchestration_execution`,
`functions_orchestration_executor`, `functions_orchestration_external_metadata`,
`functions_source_review` and `foundry_agent_runtime`. One importer is left for the part that owns it:
`functions_orchestration_recovery` still imports `CheckpointError` from
`functions_orchestration_checkpoints`, which binds the same class.

Imports that ran inside a function still do, now from the new module. In
`functions_orchestration_artifacts` the error classes are imported at the top of the file, because the
new modules sit below it. Its two output checks (`_external_authority_failure` and
`output_storage_failure`) used to compare each error's module name before importing the class; they
now test the class directly. An error of these classes was recognised before and still is; any other
error was not recognised before and still is not.

`PlannerError` has two subclasses in the planner (`PlannerResponseError`,
`ConversationResolutionError`). They stay there and subclass the one class. Each used to assign its
own `reason` after the base class had set it, which code scanning reports once the base class lives in
another module. They now pass `reason` to the base class with `reason_is_code=False`, so `reason` is
set once and `code` stays unset for them, as before: a subclass's reason (a refusal, a cut reply, a
resolution failure) is never sent to the client as an error code. Every other `PlannerError` still
falls back to its reason for its code.

### Behaviour

Unchanged. A syntax-tree comparison of the 1,594 definitions in the 23 changed and new modules
against Development finds 21 that differ, apart from `VERSION`:

- 12 functions or classes differ only in the module an import inside them names.
- `PlannerError`, its two subclasses and their three `__init__` methods: the base class takes `reason_is_code`, and the subclasses pass `reason` to it instead of
  assigning it; each error's `reason`, `code` and message are the same as before.
- `_external_authority_failure` and `output_storage_failure` test the error classes directly, as
  described above, and `external_authority_failure`'s docstring no longer mentions owner imports.

Plans are made, checked, run and stored as before; no `log_event` message, level or `extra` changed,
and the golden fixtures are unchanged.

### Guards

`test_orchestration_error_contracts_layering.py` (new) checks that the five links stay off the
allow-list, that the model resolver and the artifacts module do not import the modules they used to,
that each moved definition has one copy, that no application module imports a moved name through its
old module (apart from the one importer above), that the output checks still recognise each error,
that the planner's errors share the one base class, and that its subclasses set their reason through the
base class without making it their code.

### Files modified

- New: the four modules above and `functional_tests/test_orchestration_error_contracts_layering.py`.
- The three old modules, `functions_orchestration_planner.py`, and the importers listed above.
- `functional_tests/import_layers.json`: four new modules; five links removed.
- `functional_tests/cosmos_response_boundaries.json`: 73 owners in ten edited modules were re-reviewed;
  only their module fingerprints changed.
- Tests: one test reads the code tables from the new modules; patches of the planner's `AzureOpenAI` now patch the planner client module, and stubs of
  `resolve_planner_client` stand in for the planner client module. The research test support seeds
  `PlannerError` for the planner it rebuilds from source.
- Docs: `IMPORT_LAYERING_GUARD.md`.

## Validation

- `test_import_layering.py`: 18 allow-listed links (23 before), none added.
- `test_orchestration_error_contracts_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- `scripts/check_names_before_assignment.py`: no unbound name.
- The golden fixtures are unchanged.
