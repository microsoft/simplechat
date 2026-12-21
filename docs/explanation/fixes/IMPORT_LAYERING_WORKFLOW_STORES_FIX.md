# Import Layering: Workflow Stores Fix

**Version: 1.0.235**

Fixed in version: **1.0.235**, recorded in `application/single_app/config.py`.

## Issue

Five workflow modules that hold definitions and stored state imported the modules
built on top of them, from inside functions. Ten such links were on the import
layering guard's allow-list (`functional_tests/import_layers.json`):

| Link | What crossed |
|---|---|
| `functions_workflow_journal` → `functions_workflow_execution` | `WorkflowSuspended` |
| `functions_workflow_journal` → `functions_workflow_runtime_store` | the conflict error, the state sets, the decision table, the id, size and gate checks |
| `functions_workflow_journal` → `functions_workflow_repeat_state` | `prepare_repeat_grant`, `repeat_summary`, `log_repeat_event` |
| `functions_workflow_result_store` → `functions_workflow_execution` | `current_workflow_execution` |
| `functions_workflow_runtime_store` → `functions_workflow_repeat_state` | `validate_repeat_gate_summary` |
| `functions_workflow_runtime_store` → `functions_workflow_result_store` | the two readers of a run's saved definition |
| `functions_workflow_definitions` → `functions_workflow_flow` | `compile_workflow_flow` |
| `functions_workflow_definitions` → `functions_workflow_deliverables` | `normalize_workflow_file_output`, `WORKFLOW_FILE_DOCUMENT_PROFILES` |
| `functions_workflow_document_selection` → `functions_document_actions` | `MERGE_KIND_EXTENSIONS` |
| `functions_workflow_document_selection` → `functions_workflow_loop_inputs` | `iter_workflow_loop_documents` |

## Root cause

Small shared pieces lived in the wrong file. The conflict error every store raises
was defined in one of the stores; the signal that suspends a run was defined in the
engine that runs on those stores; the field checks the flow compiler uses were
defined in the module that calls the compiler. Each pair then needed the other, and
the import inside a function hid the cycle without removing it.

## Technical details

This is stage 3c of the import layering plan. It uses the two mechanisms the plan
allows for these modules.

### Move it down

| New module | Holds | Band |
|---|---|---|
| `functions_workflow_execution_context` | the context variable for the current durable execution, `current_workflow_execution`, `workflow_execution_scope`, `WorkflowSuspended` | base |
| `functions_workflow_runtime_contract` | the runtime state sets, gate rules, decision table and size bounds, `WorkflowRuntimeConflict`, the id, JSON and gate checks, and the Repeat summary, its gate check and its log event | services |
| `functions_artifact_publication_status` | `public_publication_status` and its field list | base |
| `functions_workflow_definition_contract` | `WorkflowDefinitionError`, the closed output and publication vocabularies, the field checks, and the output schema and output contract rules | base |

Two constants moved into modules that already existed. `MERGE_KIND_EXTENSIONS` and
the five merge kinds are now in `functions_document_action_defaults`.
`WORKFLOW_FILE_DOCUMENT_PROFILES` is now in `functions_generated_export_registry`,
next to the two profiles it lists, so the definitions still load the registry only
for a contract that names a file.

The code moved as it was. The old modules import every moved name back, so existing
imports keep working and return the same objects. The exception is
`public_publication_status`: its four importers now import it from its new home. It left
`functions_artifact_publication_readiness` because that module leads to content screening
and, through a link a later stage removes, back to the result store. Importing it from
there would have put the runtime contract in that cycle.

Three links needed no more than that. The result store takes its conflict error from
the contract, so it no longer imports the runtime store and the runtime store's read
of it points down. The flow compiler and the file-task rules take their helpers from
the definition contract, so the definitions' calls to both point down.

### Pass it in

Two functions need code that needs them back, so the caller supplies it:

- `WorkflowRuntimeStore.decide` and `journal_decide` take `prepare_repeat_grant`.
  Authorizing a manual Repeat continuation reads this same journal, through the Repeat
  state and the node results. `functions_workflow_runtime.decide_workflow_runtime`, the
  only application caller, passes `functions_workflow_repeat_state.prepare_repeat_grant`.
- `resolve_document_selection` takes `iter_documents`, the authorized document reader.
  The workflow runner and the selection preview route, its two callers, pass
  `functions_workflow_loop_inputs.iter_workflow_loop_documents`.

Both arguments are required. A caller that leaves one out gets a `TypeError`; nothing
falls back to importing the function.

### Bands and allow-list

- `functions_workflow_definitions` rises from base to services, with the base modules
  that import it: `functions_workflow_activity`, `functions_workflow_alert_authoring`,
  `functions_workflow_alerts`, `functions_workflow_definition_store` and
  `functions_workflow_schedules`. No platform module imports any of them.
- `allowed_links` goes from 144 to 134.

### Behaviour

Unchanged. The same functions run with the same arguments in the same order, and the
same errors are raised. Stored records, gates, decisions and log events keep their
shape.

### Files modified

- New: `functions_artifact_publication_status.py`, `functions_workflow_execution_context.py`,
  `functions_workflow_runtime_contract.py`, `functions_workflow_definition_contract.py`.
- `functions_workflow_execution.py`, `functions_workflow_runtime_store.py`,
  `functions_workflow_repeat_state.py`, `functions_workflow_definitions.py`,
  `functions_document_actions.py`: the moved definitions are replaced by imports, and
  an `__all__` lists the public names, including those now defined below.
- `functions_workflow_journal.py`, `functions_workflow_result_store.py`,
  `functions_workflow_document_selection.py`: local imports become imports at the top
  of the file, or an argument.
- `functions_artifact_publication_readiness.py`, `functions_artifact_publication.py`,
  `functions_workflow_results.py`: the publication status comes from its new module.
- `functions_workflow_flow.py`, `functions_workflow_loop_schema.py`,
  `functions_workflow_deliverables.py`: import the definition contract.
- `functions_document_action_defaults.py`, `functions_generated_export_registry.py`:
  hold the moved constants.
- `functions_workflow_runtime.py`, `functions_workflow_runner.py`,
  `route_backend_workflows.py`: pass the two arguments.
- `functional_tests/import_layers.json`: three new modules, six modules raised, ten
  links removed.
- `functional_tests/cosmos_response_boundaries.json`: four journal functions
  re-reviewed (local imports became module imports, and `journal_decide` takes the
  grant function; their Cosmos reads, writes and response use are unchanged), and the
  module or import fingerprints refreshed for the other owners and doubles in the
  modified files.
- `functional_tests/test_workflow_store_layering.py` (new): the old modules hand out
  the same objects as the contracts; the two passed-in arguments have no default; none
  of the five modules has an allowed link; the two base contracts load no other
  application module.
- Eleven workflow tests that record decisions pass `prepare_repeat_grant`.
  `test_workflow_runtime_store.py`, whose runs have no Repeat, passes a function that
  fails if it is called. `test_workflow_document_selection.py` passes `iter_documents`.
- `test_workflow_cancellation.py` and `test_workflow_delete_recovery_routes.py` read
  `WorkflowRuntimeConflict` from the runtime contract's source, and
  `test_v2_workflow_run_action_clients.mjs` reads `RESUMABLE_STATES` there.
- `functional_tests/test_support/log_event_built_messages_held.json`: the entry for the
  one built message in `log_repeat_event` follows it to `functions_workflow_runtime_contract.py`.
  The total is unchanged.
- `functional_tests/known_failures.txt`: one entry removed.
  `test_the_builder_imports_nothing_from_flask_azure_or_settings` passes again, because
  the hand-off builder reaches the definition contract through the loop schema and no
  longer loads the definitions with their Flask and Cosmos imports.

## Validation

- `test_import_layering.py`: 6 passed; 134 allow-listed links, none added.
- `test_workflow_store_layering.py`: 7 passed.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- The definitions of every modified module were compared with the previous version by
  syntax tree: none is missing, and only the functions named above differ.
