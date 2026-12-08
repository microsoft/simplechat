# Answer Naming a Saved Workflow Reads the Sources It Uses Fix - Version 1.0.113

## Issue and root cause

In run 20 (FAA-10) the person asked to turn an exercise performance review into a repeatable
daily briefing. A saved daily briefing workflow already did this, so the planner asked whether
to use it or create a new one, and the person chose the saved workflow. This happened in all
four runs of the batch:

- **Turn 1.** The planner wrote one compose step that named the workflow in `workflows` (from
  1.0.97). No step read any of the eight selected sources.
- **Turn 3.** A follow-up asked to keep the day's weather snapshot with each run. Its plan was
  shaped the same way.

Both answers described the workflow and ended with "This answer did not read any of the 8
selected sources". Turn 2 read the sources and delivered the CSV, Word and PowerPoint files.

The planner reasoned that "the user explicitly selected an existing saved workflow, so no new
workflow proposal or immediate run is needed". The source coverage check then told it once that
its plan read none of the selected sources. That check is an observation, not a refusal: a plan
returned unchanged is accepted. The planner returned the same plan, and it stood. Nothing on the
server knew which documents the saved workflow reads, so nothing could say that these were the
sources the answer was about.

The saved workflow names its documents in its shared reference inputs. Here those were exactly
the eight sources the person selected.

**Fixed in version: 1.0.113**, recorded in `application/single_app/config.py`.

## Technical details

### Files modified

- `functions_orchestration_workflow_context.py`
  - `_workflow_document_ids(workflow)` returns the ids of the documents a saved workflow reads,
    in order and once each. It reads them from the workflow's `reference_inputs` and from each
    task's `document_action` (`document_ids`, `right_document_ids`, `left_document_id`). It
    leaves out the File Sync placeholder and keeps at most `WORKFLOW_RECORD_MAX_DOCUMENTS` (100).
  - The workflow's server-side handle record is now `{'id', 'document_ids'}`. The
    planner-facing catalog entry is unchanged, so the planner never sees a workflow's document
    ids. The planner already knows the ids of the documents the person selected.
- `functions_orchestration_schema.py`
  - `named_workflow_unread_sources(plan, seeds, workflow_planning, result_documents)` returns one
    finding for each enabled compose step and each saved workflow it names whose documents
    include selected documents that are not read. A document counts as read when the step, or a
    step whose result it reads (directly or through other steps), reads it. That reading is the
    one `effective_plan_document_ids` gives, so a search with no document ids reads every
    selected source and an earlier result reads the documents it was made from.
  - `validate_plan_requirements` takes `workflow_planning`. With it, any such finding raises
    `PlanValidationError` with code `selected_requirements_missing` and rule
    `named_workflow_sources_unread`. The feedback lists the step, the workflow's position in
    `workflows` and the unread document ids, never the handle. The check runs before coverage,
    and `unused_sources_stand` does not excuse it: these sources are what the answer is about,
    not an optional extra read. A plan the person edits (`allow_changes`) is not checked.
- `functions_orchestration_planner.py`: the planner passes its `workflow_planning` to
  `validate_plan_requirements`. The finding goes back to the planner through the existing
  `selected_requirements` correction path. Its feedback asks the planner to read the listed
  documents with the source-reading steps the workflow's tasks need and bind their results to
  that compose step, without starting, creating or changing the workflow. A planner that returns
  the same plan again gets no plan, rather than an answer without the sources.

### What does not change

- Nothing starts, creates, changes, approves or schedules a workflow. The plan reads the sources
  with its own gather steps.
- When the person chooses "create new", the plan proposes a workflow and its answer names none,
  so it is checked exactly as before.
- A compose step that names no workflow, a workflow that reads none of the selected sources, a
  turn with nothing selected, and a plan the person edits are all checked as before.
- No planner prompt or capability schema changed. The workflow-off golden fixtures (runs,
  results, hand-off and run wait) were recaptured through pytest. Compared field by field, they
  differ only in the new `document_ids` of each stored workflow handle record and in the schema
  line numbers their recorded refusal sites name.

### Tests

- `functional_tests/test_orchestration_existing_workflow_selected_sources.py` (new)
  - The handle record keeps the workflow's documents, and the planner's projection does not show
    them.
  - An answer that names the workflow without reading its selected sources is refused with the
    typed finding, even when unused sources would otherwise stand.
  - A read the answer is given satisfies the check. A search with no document ids also does. A
    read the answer is not given does not.
  - "Create new", no selection, no planning context and a plan the person edits are checked as
    before.
  - Through the real planner: the finding reaches the planner, and its corrected plan reads the
    source and binds it to the answer. A planner that keeps the unread plan gets no plan.
- `test_orchestration_workflow_planning_context.py` and
  `test_orchestration_workflow_run_planning_context.py` assert the new handle record shape.
- The Cosmos response boundary inventory digests for `functions_orchestration_workflow_context.py`
  are refreshed.

## Validation

- **Before:** after the person chose the saved workflow, the plan was one compose step with no
  inputs, and the answer read none of the eight selected sources.
- **After:** that plan goes back to the planner with the unread source ids. The accepted plan
  reads them and gives their results to the answer, so it can give today's briefing from the data
  and confirm the workflow is saved.
