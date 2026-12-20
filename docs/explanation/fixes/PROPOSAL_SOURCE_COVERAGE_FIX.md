# Workflow Proposal Source Coverage Fix

Version: 1.0.306
Fixed in: 1.0.306

## Issue

When a chat turn proposed a workflow whose tasks read the selected documents, the reply ended
with "This answer did not read any of the N selected sources." The proposal was built to read
them, so the line read as a warning about something that was not wrong. The plan card said the
same thing for review ("The plan does not read these selected sources: ..."), and before the plan
was accepted the planner was told once that its plan left the sources unread, which cost one
extra planning call.

In the test run on 1.0.300, three proposal turns did this: two whose workflow reads both selected
sources, and one whose workflow reads two of the eight selected sources and was told it read none
of the eight.

## Root cause

Selected-source coverage (`validate_plan_requirements` in `functions_orchestration_schema.py`)
counted a selected source as used only when a step read it in this turn: a step's
`document_ids` and the other document arguments, or an earlier result made from it. A
`workflow_propose` step does not read its documents now. It names them as document handles in
its blueprint tasks' `inputs`, which resolve to document ids through the request's server-side
handle records. Coverage ignored those handles, so every source the proposed workflow reads was
reported as unused. A `workflow_run` step that starts a saved workflow reading the selected
sources had the same gap.

## Fix

A selected source a step gives a workflow to read is accounted for.

- New `workflow_input_document_ids(plan, workflow_planning)` in
  `functions_orchestration_schema.py`: the documents named by each enabled `workflow_propose`
  step's task `inputs`, and by the stored record of the saved workflow each enabled
  `workflow_run` step starts. Only the server-side handle records are read; a handle the
  request did not offer names nothing.
- `validate_plan_requirements` subtracts them before it decides whether the plan leaves a
  selected source unread. A proposal that names every selected source gets no observation, no
  review line and no reply line.
- `source_coverage` records them in a new list, `workflow_inputs`, beside `unused`. The reply
  line and the plan card read `unused` only, so a proposal that reads some of the selected
  sources names only the ones nothing uses.
- The coverage record is now kept for every accepted plan that has one, so an earlier turn's
  outcome still says its answer read none of the sources it handed to a workflow
  (`_outcome_sources` in `functions_orchestration_context.py` counts neither list as read).

Nothing new is said in the reply about workflow inputs: the proposal card already lists each
task's documents by name.

### Files modified

| File | Change |
| --- | --- |
| `application/single_app/functions_orchestration_schema.py` | `workflow_input_document_ids`; coverage subtracts workflow inputs |
| `application/single_app/functions_orchestration_source_names.py` | `source_coverage` takes `workflow_input_ids` and records `workflow_inputs` |
| `application/single_app/functions_orchestration_context.py` | An earlier turn's `sources.read` does not count workflow inputs |
| `application/single_app/functions_orchestration_plan_editing.py` | An edited plan is given the planning context, so it states the same coverage |
| `application/single_app/config.py` | Version 1.0.306 |
| `functional_tests/test_orchestration_proposal_source_coverage.py` | New |
| `functional_tests/test_support/orchestration_run26_proposal_source_coverage_case.json` | The three saved plans, ids and text replaced |

## Validation

`functional_tests/test_orchestration_proposal_source_coverage.py` runs the three saved plans
through `validate_plan_requirements` with their document handle records:

| Case | Before | After |
| --- | --- | --- |
| Proposal reading both of 2 selected sources (two cases) | 2 unused; reply "did not read any of the 2 selected sources" | 0 unused, 2 workflow inputs; no reply line, no review line |
| Proposal reading 2 of 8 selected sources | 8 unused; reply "did not read any of the 8 selected sources" | 6 unused, 2 workflow inputs; reply names the 6 |

It also checks that an invented handle or a raw document id names nothing, that a started saved
workflow's stored documents count, that a plan edit states the same coverage, that an earlier
turn's outcome counts the handed-over sources as not read, and, through the real planner, that a
proposal whose task reads the selected document is accepted on the first planner call with no
coverage observation. Each new test fails without the fix.

Re-run: `test_orchestration_source_names.py`, `test_orchestration_sources_by_name.py`,
`test_orchestration_existing_workflow_catalog_sources.py`, `test_orchestration_earlier_turn_facts.py`,
`test_orchestration_workflow_propose_capability.py`.

Not changed: workflow hand-off steps, which carry their own handle map; selected sources a
hand-off reads are counted as before.
