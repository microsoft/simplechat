# Import Layering: Workflow Result Readers Fix

**Version: 1.0.274**

Fixed in version: **1.0.274**, recorded in `application/single_app/config.py`.

## Issue

The modules that read a workflow's saved results imported each other in a ring. Fourteen such links
were on the import layering guard's allow-list (`functional_tests/import_layers.json`):

| Importer | Imported | What closed the cycle |
|---|---|---|
| `functions_workflow_results` | `functions_workflow_node_results`, `functions_workflow_execution_history`, `functions_saved_analysis` | all three read result sections through functions defined in `functions_workflow_results` |
| `functions_workflow_node_results` | `functions_workflow_iterations`, `functions_workflow_repeat_state`, `functions_artifact_publication` | the lineage check needs the proofs of a loop item, a Repeat until state and a publication, and the modules that held those proofs use the lineage check |
| `functions_workflow_result_reader` | `functions_saved_analysis` | saved analysis opens a workflow result through the reader |
| `functions_workflow_repeat_state` | `functions_workflow_collect` | Collect reads the Repeat until state |
| `functions_workflow_conversation_references` | `functions_workflow_bindings` | bindings resolve conversation references, which raise the bindings' error |
| `functions_workflow_deliverables` | `functions_document_actions`, `functions_orchestration_deliverables`, `functions_orchestration_registry`, `functions_workflow_merge` | the workflow definition checks a file task with rules held in the module that reports what a run delivered |
| `functions_workflow_runtime` | `functions_artifact_publication` | the runtime status checks access to a publication, and publication resumes a run |

## Root cause

In each case a small piece that both sides need lived in the upper module.

## Technical details

This is the first part of stage 6 of the import layering plan. Every link is removed by moving that
piece down.

| New module | Holds | Band |
|---|---|---|
| `functions_workflow_result_sections` | writing, paged reading and completeness of a result's saved sections | services |
| `functions_workflow_repeat_proofs` | saved Repeat until heads, admissions and states, checked against the journal | services |
| `functions_workflow_loop_proofs` | frozen loop membership and the proof of an iteration path | services |
| `functions_artifact_publication_access` | `authorize_publication_status_read` | services |
| `functions_saved_analysis_input` | `SavedAnalysisInput`, one authorized saved analysis read in bounded pages | services |
| `functions_workflow_file_card` | the public card of a file a run published | services |
| `functions_workflow_file_output` | the checks of a file task's `file_output`, and its render request | base |
| `functions_workflow_collection_contract` | the check of a collection against its declared contract | base |

`WorkflowInputError` moved from `functions_workflow_bindings` to the existing
`functions_workflow_definition_contract`, beside the error it derives from. It also gained a `code` argument. `WorkflowActionChoiceError` and
`PlanReplayRefused` pass their code through it instead of assigning `code` after the superclass did,
which clears two CodeQL notes. The errors carry the same values, and `failure_code` stays empty on both.

### Behaviour

Unchanged. Loops, Repeat until, Collect, saved analysis, file tasks, Merge and publication run the
same checks, in the same order, with the same errors.

### Guards

`test_workflow_result_layering.py` (new) checks that each moved definition has one copy, that a new
module does not import the module its code came from, and that the six readers have no allowed link.

### Files modified

- New: the eight modules above.
- `functions_workflow_results.py`, `functions_workflow_repeat_state.py`,
  `functions_workflow_iterations.py`, `functions_artifact_publication.py`,
  `functions_saved_analysis.py`, `functions_workflow_deliverables.py`,
  `functions_workflow_collect.py`, `functions_workflow_bindings.py`: the definitions are replaced by
  imports of those still used there.
- `functions_workflow_definition_contract.py`: gains `WorkflowInputError`.
- `functions_workflow_action_choice.py`, `functions_workflow_plan_replay.py`: pass their error code to
  the superclass.
- The modules that use a moved definition import it from its new place.
- `functional_tests/import_layers.json`: eight new modules, fourteen links removed.
- Existing tests that load or patch the moved definitions use their new place. Assertions about
  behaviour are unchanged.

## Validation

- `test_import_layering.py`: 76 allow-listed links, none added.
- `test_workflow_result_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- Every moved definition was compared with the previous version by syntax tree and is the same,
  except `WorkflowInputError`, which gained the `code` argument.
