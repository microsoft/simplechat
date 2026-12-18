# Workflow task builder

Implemented in version: **1.0.275**

Updated in version: **1.0.284** (the only way to edit a workflow's steps; decisions in plain words)

Updated in version: **1.0.299** (**Last run** shows the latest run on the canvas; see [Workflow run view](WORKFLOW_RUN_VIEW.md))

Application version tracking: `application/single_app/config.py`.

## Overview

The task builder shows a workflow's steps as boxes joined by lines, in a canvas that fills the
window, and lets an author build the workflow by dragging. It opens from **Open task builder** or **Add
task** in the **Tasks** card of the V2 workflow editor, for personal and group workflows.

The card itself shows a workflow with one task as that task's fields, and any other workflow as a
drawing of its steps. From 1.0.284 this replaces List authoring, Flow authoring and **Enable
structured control flow**, which were removed with their components (`WorkflowStructuredList.tsx`,
`WorkflowFlowAuthoring.tsx`).

It is another way to edit the same unsaved draft. It adds no saved format, no setting, no API and no
dependency: the canvas uses the `@xyflow/react` version the Flow views already use.

## How a drawing maps to a saved workflow

A saved structured workflow is a nested outline. Each region (the workflow, a loop's steps, a
decision's two branches) holds an ordered list of steps, and that order is what runs. There is no field
for a line or a position, and the server rejects fields it does not know.

So the builder stores neither. `layoutWorkflowBuilder` works out every box and line from the outline
each time, and every gesture becomes an edit to the outline:

| Gesture | Edit |
| --- | --- |
| Drop a box or new step on a line | Moves or adds it at that place in the region |
| Drop it anywhere in a loop | The loop's nearest line takes it |
| Draw a line from A to B | B moves to run right after A |
| Draw a line from Yes, No, or a loop's first tab | The step becomes that path's first step |
| Draw a line from a skip | Chooses where the skip goes |
| **Run earlier**, **Run later**, **Remove** | Moves or removes the step |

A drawing the engine cannot run therefore cannot be made. What can still be missing is a step's own
settings, and those are listed on the box.

### Steps

| Box | Saved as |
| --- | --- |
| Task | `task` |
| Decision | `if`, whose paths meet at its join |
| For each | `for_each` |
| Repeat until | `repeat_until` |
| Gather results | `collect` |
| Skip ahead | `route` |

### Plain lists

A workflow with definition version 1 or 2 is drawn as one chain and edited as a list. It is converted
to version 3 only when the author adds a step the list cannot hold, after a confirmation, with the
conversion the editor already had. A list that cannot be converted safely, such as a
continue-on-error list whose tasks read the previous one implicitly, is left as it is with the reason.

### Inputs that follow the line

In a structured workflow each task says what it reads. A step added in the builder starts with the
result before it, as an input named `previous`; the first task in a For each starts with the current
item. After an add, move or remove, an input is moved to the new step before it only when all of these
hold:

- it is named `previous` and reads a step's whole result;
- before the edit, it read the step just before it;
- the new step before it always runs.

After a decision, `previous` reads the decision's own output of that name, which hands on the last
result of the path that ran. Every other input keeps the author's choice. When an edit would leave one
with nothing to read, the builder shows what is affected and asks first.

### Decisions

`workflowDecision.ts` reads and writes a decision or skip in plain terms: the step whose result it
looks at, one answer in that result, and what makes it Yes. When that result has no answer to compare,
the author asks a question about it, and `withAnswerCheck` puts a check task just before the decision.
The check reads the step's whole result and returns only the answer, as a `json` output whose schema
requires that one field, so the server validates it on every run. The step being checked is not
changed: a task has one authoritative output, and turning its text into JSON would change what every
later step, the chat post and any email built from it receive. The cost is one more model call per
run, or per item inside a loop. The check runs on the workflow's runner (`runner: inherit`, so the
workflow's model or agent), with no shared documents, no document action and chat capabilities off: it
sees only the bound result and its instructions. An agent runner still brings its own instructions. A condition that is not a single comparison with a fixed value shows
the full inputs and condition editor instead.

### When the steps can't be edited

| Workflow | What the card shows |
| --- | --- |
| Read-only (running, or no permission) | The drawing. The builder opens to look, with its settings locked |
| Steps this editor does not support | The same, with the reason at the top of the page |
| Steps this editor cannot read at all | The names of the tasks, with the reason; no drawing |
| A server without definition version 3 | The builder, offering **Task** only |

## Files

| File | Purpose |
| --- | --- |
| `application/v2_ui/src/lib/workflowBuilder.ts` | Layout, lines, drop places, box wording, problems and edits. No React. |
| `application/v2_ui/src/components/workflows/WorkflowTaskBuilder.tsx`, `.css` | The canvas, step list, settings panel and header |
| `application/v2_ui/src/lib/workflowDecision.ts` | A decision in plain terms, and adding an answer to a task |
| `application/v2_ui/src/components/workflows/WorkflowDecisionForm.tsx` | The decision and skip settings |
| `application/v2_ui/src/components/workflows/WorkflowEditorDialog.tsx` | Opens the builder and gives it the draft, history, settings fields and Ask AI |
| `application/v2_ui/src/components/workflows/useWorkflowAuthoring.ts` | Runs the builder's edits through the shared confirm and undo steps |
| `application/v2_ui/src/lib/workflowFlow.ts` | `analyzeWorkflowFlow` also reports which step each problem is on |
| `application/v2_ui/src/components/ui/Modal.tsx` | The `screen` size, which fills the window |

## Using it

- The settings beside the canvas are the same task and step fields the editor already has. Select
  **Finish** to choose what the workflow returns.
- **Ask AI** at the top works on the whole workflow; on a task it works on that task. The microphone is
  shown when speech input is enabled. **Jump to** in an answer opens the box it changed. Since
  **1.0.293**, Ask AI also adds, moves, removes and sets up steps with the builder's own edits, and
  asks before turning a plain list into steps
  (see [AI workflow assistant](WORKFLOW_AI_ASSISTANT.md#steps)).
- **Undo** and **Redo** are offered for structured workflows, as in the rest of the editor.
- Escape closes the menu, then the panel, then the builder. Delete removes the focused step.
- The choice of left to right or top to bottom is remembered in the browser.
- **Last run**, shown once a saved workflow has run, draws its latest run beside the canvas with what
  each step did. **Edit** or Escape returns to editing. See [Workflow run view](WORKFLOW_RUN_VIEW.md).

## Testing

- `functional_tests/test_workflow_task_builder_logic.mjs` runs the production model: layout in both
  directions, every drop place, edits to lists and structured workflows, following inputs, and problems.
- `functional_tests/test_workflow_task_builder.py` compiles what the builder produces with the server's
  compiler, and checks that an opened workflow keeps its meaning and revision.
- `ui_tests/test_v2_workflow_task_builder.py` drags, draws and saves in the built application against
  the real compiler, including keyboard use and a phone-sized window.

## Known limitations

- A hand-made arrangement cannot be kept, because positions are not saved.
- The inputs of a task, For each and Repeat until still use the full technical fields.
- A step after a loop does not start with the loop's results. Add **Gather results** to use them.
- **Last run** shows the latest run only. Earlier runs are picked in the workflow's **Runs** tab.
