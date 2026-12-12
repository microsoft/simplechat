# Workflow Catalog Reads the Sources Each Saved Workflow Uses Fix - Version 1.0.156

## Issue and root cause

Version 1.0.133 added a check for the case where a person chooses a saved workflow instead of
creating a new one. An answer that names a saved workflow must read the selected sources that
workflow uses (`named_workflow_sources_unread`). In run 21 (FAA-10, build 1.0.139) the check
never fired, in turn 1 or turn 3.

- **Turn 1.** The person chose their saved daily briefing on the planner's form. The plan was
  one compose step, `confirm_existing_workflow`. It named the workflow in `workflows` and had no
  inputs and no documents.
- **Turn 3.** A follow-up was planned the same way, as one compose step,
  `explain_workflow_update_limit`.
- **Both turns.** The planner got the ordinary coverage observation (`selected_sources_unused`),
  not the 1.0.133 finding. It returned the same plan, and the plan stood with all eight sources
  unused. Each answer said it had not read any of the 8 selected sources.

The saved workflow was fetched read-only from the app. Its eight shared reference inputs are
exactly the eight sources the person selected. Its one task's document action is `none`.

The check reads a workflow's documents from the catalog's server-side handle record. The record
took them from the saved workflow's `reference_inputs` and `tasks`. The catalog's Cosmos query,
`_read_workflows`, selected neither field. So every handle record in the app held
`document_ids: []`, and the check had nothing to compare.

The 1.0.133 tests passed because they gave the catalog whole saved workflows through a reader
override. The real query never returns those fields. The other causes in the brief were ruled
out:

- `workflow_planning` was passed on the form's path. The check ran on both turns and returned
  nothing.
- The check is keyed to a compose step that names a workflow, which is the shape these plans have.

Replaying FAA-10's real saved workflow and plans through 1.0.142 gives:

| | Before (1.0.142) |
|---|---|
| Handle record | `{'id': 'workflow-1', 'document_ids': []}` |
| `named_workflow_unread_sources`, t1 and t3 | `[]` |
| First requirement check | `selected_documents_missing` (the coverage observation) |
| After the observation | accepted, 8 sources unused |

**Fixed in version: 1.0.156**, recorded in `application/single_app/config.py`.

## Technical details

### Why this fix, and not giving the planner the workflow's sources

The 1.0.133 design was right, but its input never arrived, so this fix delivers the input. The
planner already has the selected sources' ids. Showing it the workflow's document ids as well
would only tell the model something, and nothing would hold it to that. The typed refusal does:
it returns the plan to the planner, and a plan that keeps leaving the sources unread gets no
plan.

### Files modified

- `application/single_app/functions_orchestration_workflow_context.py`
  - `WORKFLOW_CATALOG_COLUMNS` names each column the workflows catalog reads and the Cosmos
    expression that selects it. `WORKFLOW_CATALOG_QUERY` is written from that list. Two columns
    are new:
    - `reference_document_ids`: `ARRAY(SELECT VALUE r.document_id FROM r IN c.reference_inputs)`
    - `task_document_actions`: `ARRAY(SELECT VALUE t.document_action FROM t IN c.tasks)`

    Only these narrow projections are read, because up to 500 workflows are scanned and a task's
    instructions can be 12,000 characters long.
  - `_workflow_catalog_row` keeps only the catalog columns of each row, so the catalog is built
    from exactly what the query selects, whoever supplies the rows. A reader that returns whole
    saved workflows now names no documents, just as it did in the app. A test can no longer pass
    on fields the query does not return.
  - `_workflow_document_ids` reads the two new columns. The order is unchanged: reference inputs
    first, then each task's document action, each id once, without the File Sync placeholder.
  - Both "planning context built" log lines carry `workflows_reading_documents`, a count of the
    catalog workflows whose records name documents. Run telemetry can show whether the catalog
    knows what its workflows read without logging any id.
- `application/single_app/config.py`: version 1.0.156.

Nothing else changes. The check, its finding, the planner's correction path, the planner prompt
and the capability schemas are as they were in 1.0.133. The planner-facing catalog entry is
unchanged, so the planner never sees a workflow's document ids.

### Tests

- `functional_tests/test_orchestration_existing_workflow_catalog_sources.py` (new). It uses
  FAA-10's real saved workflow and the stored plans of turns 1 and 3, with ids, names and free
  text replaced, from `functional_tests/test_support/orchestration_faa10_existing_workflow_case.json`.
  The real reader reads the workflow from an in-memory container that returns what Cosmos returns
  for the catalog query. The tests check that:
  - the query is the modeled one, passes the Cosmos query guard and returns only catalog columns;
  - the real workflow's handle record keeps its eight sources, and the planner's projection
    shows none of them;
  - turn 1's and turn 3's stored plans are refused with `named_workflow_sources_unread`, which
    lists all eight sources, even when unused sources would otherwise stand;
  - a reader that returns whole saved workflows names no documents, and an extra column changes
    nothing;
  - odd shapes work: a workflow with no references or tasks, references without a document, a
    task without an action, and the File Sync placeholder;
  - through the real planner, turn 1's plan goes back with the finding instead of the coverage
    observation, and the corrected plan reads the sources and binds them to the answer;
  - the context log counts the workflows that read documents and logs no document id.
- `functional_tests/test_support/workflow_catalog_query.py` (new) models the catalog query's
  rows. `SavedWorkflowsContainer` answers that query and the read of whole workflows by id, and
  refuses any other query, so a change to the application's query fails until the model is
  reviewed.
- `functional_tests/test_orchestration_existing_workflow_selected_sources.py` gives its reader
  the query's rows instead of whole saved workflows.
- `functional_tests/test_v2_public_source_owner_sdk.py` binds the two new module constants the
  reader uses.
- `functional_tests/cosmos_response_boundaries.json`: the digests for the four
  `functions_orchestration_workflow_context.py` owners are refreshed, and `_read_workflows` has a
  1.0.156 review sentence. The checker reports 0 review gaps.

## Validation

FAA-10's real saved data, before and after:

| | Before (1.0.142) | After (1.0.156) |
|---|---|---|
| Handle record's `document_ids` | `[]` | the workflow's 8 reference documents |
| `named_workflow_unread_sources`, t1 and t3 | `[]` | one finding: the compose step, position 0, 8 documents |
| First requirement check | `selected_documents_missing` (observation) | `named_workflow_sources_unread` (refusal) |
| After the observation | plan accepted, 8 sources unused | still refused, as unused sources standing does not excuse it |
| Planner's second call | coverage observation | the finding with the 8 document ids |

Run 22 can confirm the fix without reading a plan. The "Workflow planning context built" record
for the FAA-10 turn shows `workflows_reading_documents` of at least 1, and the planner's ledger
holds a `named_workflow_sources_unread` finding if the first plan leaves the sources unread.

### Limitations

- The check covers documents that a workflow names by id. A workflow that reads documents
  through File Sync, or through a workspace scope with no ids, names none, so the check asks for
  none. That is unchanged from 1.0.133.
- The saved workflow, agent configurations and every other app setting were read only, never
  changed.
