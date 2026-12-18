# Workflow run view

Implemented in version: **1.0.299**

Application version tracking: `application/single_app/config.py`.

## Overview

A workflow run is drawn on the workflow that ran, the way the task builder draws it, and each box says
what its step did. Beside the drawing the same steps are told in order in plain words. The view is the
top of a workflow's **Runs** tab, for the latest run or any recent run picked below it, and the task
builder's **Last run** switch shows it beside the canvas.

It replaces the run row's expander as the way to read a run. The row's old panel (the run's task
results, its execution list and **Show Flow for this run**) is now **Technical details for this run**,
collapsed under the view, and each step has its own **Technical details**.

Dependencies: the task builder's layout (`lib/workflowBuilder.ts`) and canvas
(`WorkflowTaskBuilder.tsx`), the run journal of structured runs, and the task items of plain runs. It
adds one read-only API, no setting, no stored data and no package.

## Technical specifications

### What each box says

| State | Box and account say | From |
| --- | --- | --- |
| Done | **Done**, or **Done for 7 of 9** inside a loop | the step's executions or task item |
| Decision | **Took Yes** / **Took No**, or **Yes for 2 · No for 7** | `decision.choice` of each pass |
| Skip ahead | **Skipped ahead**, or **Went on without skipping** | `decision.target` of each pass |
| Running | **Running**, or **On item 3 of 9** for a For each | execution state and the runtime's `loop_progress` |
| Waiting | **Waiting for your approval**, or the recovery, pause or output wait | the runtime's `gate`, else the step's own state (`gate_kind`) |
| Points to confirm | **Delivered with points to confirm** | `task_completeness.delivered_with_gaps` (1.0.287) |
| Skipped | **Skipped: the decision took the other path**, **Skipped by a Skip ahead**, and so on | `reason_code` |
| Stopped | **Stopped here**, with the step's error | the safe failure summary; a step that ended `invalid`, `incomplete` or `cancelled` without a message says which |
| Not recognized | **Status not recognized** | a state the view does not name (never shown as running) |
| Not reached | **Not reached** (**Not reached yet** while the run goes on) | no record for the step |

Every state the runtime contract defines (`ALL_STATES` in `functions_workflow_runtime_contract.py`) is
named in `STEP_STATE_BY_RAW`, with the task-item word `succeeded`. A test fails when the contract gains a
state the view does not name.

Start says when the run started; Finish says when it finished, or that it was not reached. The headline
names what the run is doing or where it stopped, for example **Waiting for your approval** at a step,
**Stopped at "Summarize evidence"**, or **Finished, with points to confirm**.

### Which workflow is drawn

The version that ran. A structured run is drawn from its frozen snapshot (`run_definition()`), so a step
added or removed since does not change it. A plain run is drawn from its task items, in the order they
ran, by task id, followed in list order by the workflow's tasks it never reached, so a run that stopped
at its second task draws the rest as not reached. When the workflow's revision differs from the run's, the view says **The workflow has
changed since this run. It is drawn as it was when it ran.**

### API

`GET /api/user/workflows/<workflow_id>/runs/<run_id>/steps` and
`GET /api/group/workflows/<workflow_id>/runs/<run_id>/steps` (with `group_id`). Both carry
`@swagger_route(security=get_auth_security())` and the same login, workspace and feature checks as the
run's other routes, and are sent with `Cache-Control: no-store, private`.

```json
{
  "workflow_id": "...", "run_id": "...", "structured": true, "partial": false, "changed_since": false,
  "run": { "id": "...", "status": "running", "started_at": "...", "completed_at": null, "trigger_source": "manual" },
  "definition": { "definition_version": 3, "tasks": [{ "id": "...", "type": "instructions", "name": "...", "order": 1 }], "flow": { } },
  "steps": [{
    "id": "node-id", "state": "done", "total": 9, "done": 7, "failed": 0, "skipped": 2, "running": 0, "waiting": 0,
    "points_to_confirm": 1, "yes": 0, "no": 0, "skipped_ahead": 0, "skip_reason": "unselected_branch",
    "started_at": "...", "completed_at": "...", "error": null,
    "executions": [{ "execution_id": "...", "iteration_path": [], "state": "done", "attempt": 1 }]
  }],
  "runtime": { "state": "waiting_approval", "version": 12, "gate": { "kind": "approval", "node_id": "..." }, "loop_progress": { } }
}
```

- A structured run is read through `workflow_execution_summary_entries`: one control read, one snapshot
  read, one journal query (`journal_rows`) and one lineage authorization for the whole read. Every
  execution record passes `authorize_execution_payload`, the same proof the run's execution list
  applies, from the row the query returned. The frozen snapshot is read only after
  `_assert_workflow_flow_reader_scope` confirms the run belongs to the reader, as for the run's Flow.
- A record is proven once per version for each reader: journal records are replaced only with their
  ETag matched, so a changed record is proven again. Proofs are kept in the worker for 10 minutes, at
  most 50,000. A read whose proofs checked a publication for the reader keeps none, because that access
  can change while the record does not.
- A structured run's response carries a `marker` (the run's status and the runtime control row's
  version, which every journal commit advances). Sent back as `?since=`, an unchanged run is answered
  `{"run": ..., "unchanged": true, "marker": ...}` from the control row alone. Only each task's id, type, name, order and result contract are returned, never instructions.
- A plain run is read from its task items through `sanitize_workflow_analysis_history`, as the run's
  item list is.
- The runtime projection is read first on every request, so a run waiting on a publication checks the
  reader's access to it even when the run is unchanged.
- At most 5,000 executions are summed; past that `partial` is true and the view says so. Each step lists
  at most 20 of its executions for **Technical details**.
- A step with no record has no row: the view shows it as not reached.
- A structured run that is queued but has not started has no runtime yet. It is drawn from the saved
  workflow with no step reached; any other runtime conflict is returned as an error.

### Live runs

While the run is going, the view reads `/steps` again 2.5 seconds after each read settles, or 30
seconds while the run waits on a person (an approval, a sign-in, a pause), sending its marker so an
unchanged run costs one control read. A read that takes longer than that is never cancelled by the next.
A hidden page is not read; it is read again as soon as it is shown or focused. A change in the run
list's statuses, or an approval or resume in the run's controls, reads it again at once.

#### Cost of a read

A run of a 100-item For each with five steps in its body (503 executions), counted on the closed
fixture's Cosmos double:

| Read | Point reads | Queries |
| --- | --- | --- |
| Before (1.0.299 first draft): every read | 15,392 | 6 |
| First read | 9,827 | 1 |
| A run that changed, records already proven | 6 | 1 |
| An unchanged run (`since` = marker) | 3 | 0 |

The first read's point reads are the lineage proofs of the records' results and inputs.

### Files

| File | Purpose |
| --- | --- |
| `application/single_app/functions_workflow_run_steps.py` | Sums a run up per step; no Flask, no storage of its own |
| `application/single_app/route_backend_workflows.py` | The two `/steps` routes and `_workflow_run_steps_response` |
| `application/v2_ui/src/lib/workflowRunSteps.ts` | The response, the definition to draw, and every box's words and tone |
| `application/v2_ui/src/components/workflows/WorkflowRunView.tsx` | The view: headline, drawing, account, per-step technical details, polling |
| `application/v2_ui/src/components/workflows/WorkflowTaskBuilder.tsx`, `.css` | `WorkflowRunDrawing`, a box's run line and tone, and the **Last run** switch |
| `application/v2_ui/src/components/workflows/WorkflowRunHistory.tsx` | The picked run's view and controls, **Technical details for this run**, and the run list |
| `application/v2_ui/src/components/workflows/WorkflowEditorDialog.tsx` | Reads the latest run when the builder opens |

## Usage

- **Runs tab.** Select a workflow and open **Runs**. The latest run is drawn; pick another in **Recent
  runs**. A link to a run (from a document's origin, an alert or chat) draws that run.
- **A step.** Select its box to find it in the list. **Technical details** under it shows the exact
  execution (structured runs, with a choice of item or round) or task item (plain runs).
- **The whole run.** **Technical details for this run** holds the run's full record: the task results of
  a plain run, or the execution list and **Show Flow for this run** of a structured one.
- **Task builder.** Once a saved workflow has run, **Last run** beside **Edit** shows its latest run.
  Escape, or **Edit**, returns to the canvas.

Approvals, recovery choices and Resume stay in the run's controls under the view.

If a read for the run is refused with 403 or 404 (access removed, or the run is gone), the drawing,
the account, the controls and the technical details are all removed and replaced with a message.
Picking the run again in **Recent runs** checks access again.

## Testing and validation

- `functional_tests/test_workflow_run_steps.py` runs a real structured workflow through the runner (both
  decision paths, and a run stopped midway) and sums its journal through the run history's own reader;
  it also covers loops, waits, failures, skip reasons, points to confirm, a plain run and its tasks not
  reached, every runtime state, the 5,000 bound, the marker, proofs kept per record version and reader
  (and none after a publication check), the reads of a poll on a five-step For each, and the route
  decorators. It runs `test_workflow_run_steps_logic.mjs`.
- `functional_tests/test_workflow_run_steps_logic.mjs` runs `lib/workflowRunSteps.ts` on the flow
  authoring fixture, which has every kind of step: box ids match the builder's, every state has its
  words, and a running run is read again sooner than one waiting on a person.
- `ui_tests/test_v2_workflow_run_view.py` draws the latest and an earlier run, opens a step's and the
  run's technical details, shows a run that is gone, and uses the builder's **Last run** switch.
- The browser suites that opened a run's panel now pick the run and open **Technical details for this
  run**.

### Limitations

- A Repeat until box says whether it is done or running, not which round it is on.
- **Last run** shows the latest run only.
- A run from before structured runs kept a journal (classic, non-durable) is drawn from its task items.
