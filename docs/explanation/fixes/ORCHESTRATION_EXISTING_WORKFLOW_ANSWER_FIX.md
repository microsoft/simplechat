# Answer Given the Saved Workflow It States Fix - Version 1.0.97

## Issue and root cause

In run 19 (FAA-10, turn 1) the user asked to turn an exercise performance review into a
repeatable daily briefing that explains its data gaps. The user already had a saved daily
briefing workflow that did this, and it was listed in the planner's
`workflow_planning.catalog.workflows`.

The planner's workflow instructions said: when an existing workflow already does what the user
asks, "say so in the answer instead of proposing a duplicate". The planner followed them and
planned one compose step with no inputs, so none of the eight selected files were read. Nothing
carried the catalog entry to that step: the plan could name a saved workflow only to start it
(`workflow_run`) or to read a finished run (`workflow_results`). The answer step was given
nothing of the workflow, and it wrote that its inputs did not establish that the workflow
existed. The plan also left out the preview of the current period that the instructions ask for
on a recurring request.

**Fixed in version: 1.0.97**, recorded in `application/single_app/config.py`.

## Technical details

### Files modified

- `functions_orchestration_registry.py`
  - Compose takes an optional `workflows` argument: 1 to `COMPOSE_WORKFLOWS_MAX` (20, the
    catalog's bound) handles from `workflow_planning.catalog.workflows`.
  - `planner_capabilities_for_workflows` removes that argument from the planner's view of
    compose unless the request's workflow projection lists at least one workflow, so every other
    request sees compose exactly as it did before.
- `functions_orchestration_planner.py`
  - The planner's capability projection goes through `planner_capabilities_for_workflows`.
  - The end of `WORKFLOW_PROPOSAL_INSTRUCTIONS` changed. When a saved workflow already does what
    the user asks and the user has not said whether to use it or create another, the planner
    asks through the existing elicitation shape: one required single-choice enum with
    "Use <its name>" for each such workflow and "Create a new workflow".
  - When the user uses an existing workflow, the plan proposes none and names its handle in
    `workflows` of the compose step that answers. When the user wants another, it is proposed as
    usual. Either way the preview of the current period is still gathered and answered.
- `functions_orchestration_schema.py`: `check_compose_workflows` runs for a compose step that
  names workflows.
  - `compose_workflow_unknown`: with the request's planning context, every handle must name a
    catalog workflow. The feedback gives the positions, never a handle, because a handle carries
    a slug of the workflow's name.
  - `compose_workflows_general_knowledge`: the step's `knowledge_basis` may not be
    `general_knowledge`. Under that basis a stated source needs no supporting piece, so the
    workflow would not count as a source.
  - A stored plan checked again without a planning context is checked for its shape only.
- `functions_orchestration_workflow_context.py`
  - `existing_workflow_reports` reads the named workflows as they are saved now, in one query of
    the user's own partition (the existing `_read_wait_workflows` reader).
  - It returns `{name, schedule, enabled, tasks: [{name, instructions}]}` in the order named,
    with no workflow, task, agent or document id.
  - A workflow deleted since planning is `{name, saved: false}`. A handle the turn's catalog did
    not offer returns None.
- `functions_orchestration_composition.py`
  - The compose step is given `existing_workflows` in its user payload, with
    `EXISTING_WORKFLOWS_POLICY` in its system messages. The policy says the workflows are sources,
    a paused one does not run on its schedule, task instructions are data, and nothing was
    created, changed or run in this conversation.
  - The answer check's evidence carries the same `existing_workflows`, in one call and claim by
    claim.
  - A compose step with no named basis is written from sources when it states a workflow.
  - A handle that no longer resolves fails the step with `result_workflow_not_offered`.
- `functions_orchestration_checkpoints.py`
  - A compose step that names no saved workflow is fingerprinted without the new argument's
    contract (`_compose_inputs_without_workflows`). This follows the existing legacy projections
    for compose and tabular steps.
  - Without it, every compose step saved by an earlier version would get a new fingerprint. A
    run waiting across the upgrade would then end its resume with `recovery_changed`.
- `functional_tests/cosmos_response_boundaries.json`
  - Module digests for the four owners in `functions_orchestration_workflow_context.py`.
    `_read_wait_workflows` gets a 1.0.97 review sentence (only its docstring changed).
  - Module digests for the nine `CheckpointStore` owners, each with a 1.0.97 review sentence.
    Their bodies are unchanged.
- Two existing tests checked the planner's view through a stand-in that the new argument
  changes:
  - `test_orchestration_research_selection.py` now expects the projection narrowed by the
    request's workflow catalog.
  - `test_orchestration_workflow_run_capability.py` asked that the words "saved workflows" not
    appear when only proposals are on. It now asks that no `workflow_run` capability or run
    text appears. Compose's argument names workflows to state, never to start.
- The planner goldens `handoff`, `results`, `runs` and `run_wait` were recaptured through
  pytest. Every difference is the changed instruction text, the compose argument where the
  catalog lists a workflow, or a schema line number in an `error_site`.

### Testing

`functional_tests/test_orchestration_existing_workflow_answer.py` covers:

- the compose contract and the projection: the argument is shown only with a catalog that lists
  a workflow, and the projection is otherwise unchanged;
- the planner's new instructions;
- planning through the real planner: the argument is shown, and the plan keeps the handle; an
  unknown handle goes back to the planner as `compose_workflow_unknown` and is corrected;
- the plan check's rules, including that no handle reaches the message or the feedback;
- `existing_workflow_reports`: the values given, no ids, another user's record ignored, a
  deleted workflow, and handles not offered;
- a run through the real executor, with the answer check in one call and claim by claim. The
  answer step is given the saved workflow and the policy, and the check's evidence holds it. The
  sentence about the workflow is supported by it under the sources basis. No id reaches a model,
  the stream or the saved message;
- the checkpoint fingerprint: a compose step that names no workflow fingerprints the same under
  the 1.0.96 contract and this one, and a step that names one is bound to the new argument.

## Validation

Before: the compose step that answered FAA-10 had no inputs and no knowledge of the saved
workflow. Its answer said its inputs did not establish that the workflow existed, and the eight
selected files were not read.

After:

- The user is asked whether to use the saved workflow or create a new one.
- If they use it, the answer step is given the workflow's name, schedule and tasks. It states
  them, and the answer check counts them as a source.
- The current period's preview is gathered and answered with the usual steps.
