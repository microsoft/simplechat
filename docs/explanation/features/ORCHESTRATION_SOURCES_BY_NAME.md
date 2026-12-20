# Orchestration Sources by Name

Version: 1.0.306
Implemented in: 0.261.502
Workflow inputs accounted for from: 1.0.306

## Overview

A plan names the documents each step reads. Until this version the planning model was shown
each document's ID, a long opaque string, and had to copy it into every step. It also had to
list every selected document somewhere in the plan, or the plan was refused.

In the test run on 0.261.495, 118 of 218 plans were sent back to the planner for correction.
78 of the 140 corrections were "the plan does not use all selected documents", and 6 of the
10 requests that could not be planned ended on a rule about a step's documents. Nothing
about those requests was wrong.

This version changes how a model refers to a source, and what happens when a plan leaves a
selected source unread. It is the second of three builds described in section 7 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md).

Dependencies: Chat Orchestration (`enable_chat_orchestration`). The turn ledger
([ORCHESTRATION_TURN_LEDGER.md](ORCHESTRATION_TURN_LEDGER.md)) records the observation
described below.

## Technical Specifications

### Labels at the model boundary

A **label** is a short name for one document of one request: `doc:1`, `doc:2`, and so on, in
the order the documents were selected.

- Before a model is called, every document ID in what it is sent is replaced by its label:
  in the request's context, in a finding about a refused plan, and in a plan the model wrote
  earlier.
- After the model's reply is parsed, a label that stands where an ID belongs is replaced by
  that ID. The plan the server checks, keeps and runs holds IDs, as before.
- A label inside longer text the model wrote, such as a step's instruction, is replaced by
  the document's file name in quotes. A person reading the plan, and the step that later
  reads the instruction, see a name.

The mapping is exact. An ID is replaced only where it is a whole token, and a label only
where it is a whole value or a whole key. Nothing else in a reply is changed. To the model a
label is the document's ID, so the planner's instructions did not change.

A label the request does not have is left as the model wrote it. The plan's own check then
refuses it as a document that is not available, with the code it already had
(`source_unavailable`, rule `document_authorization_required`), and the planner is told which.

The same boundary is used in three places:

| Model | What it reads and writes |
| --- | --- |
| Request resolution | The selected sources, and a question about them |
| Planner | The request's documents, and each step's documents |
| Calculation program author | The prepared tables, and each dataset's document |

### Actions by name (from 0.261.553)

With the same setting, the planner reads and writes `act:1`, `act:2`, ... in place of each
action reference of the request, in the order the actions are offered. An action reference is
a long opaque string, and two references of one person's actions are the same for most of
their length; one plan carried the reference of a different action from the one its step
described. The server puts the reference back before any check. A label the request does
not have is left as written and refused by the plan's own check, which names the actions
there are. `ActionNames` and `BoundaryNames` in `functions_orchestration_source_names.py`
hold the mapping; `BoundaryNames` applies it together with the document labels wherever
the planner is sent a message or replies.

### A step that names no documents

A step that reads documents and names none is connected to the selected sources it can
read. This was already done when exactly one source was selected. It now holds for any
number:

| Step | Connected to |
| --- | --- |
| Analyze documents | Every selected source that is a narrative document |
| An action that searches documents | Every selected source |
| Search documents | Left as written. Search already reads every selected source when it names none |

A step that names documents, reads another step's result, or depends on another step is
left as written. If any selected source is unavailable, nothing is connected and the planner
is told as before. The plan lists each connection for review.

### A selected source the plan does not read

This was a refusal (`selected_requirements_missing`, rule `selected_documents_missing`). It
is now an **observation**: something the server tells the planner that does not refuse its
reply.

1. The planner is told once which selected sources no step reads, and that the plan is
   accepted if it is returned unchanged.
2. The planner returns the same plan, or a plan that reads them. Either is accepted.
3. A plan accepted with a selected source unread carries `source_coverage` (how many sources
   were selected, and which are not read). It says so for review: "The plan does not read
   these selected sources: ...".
4. After the answer, the reply says which selected sources it did not use. The server writes
   this line. It is not left to a model.

A selected operation the plan does not use is still a refusal.

A model cannot write `source_coverage`. The server removes it from a reply and states it
again each time the plan is checked, including after a plan edit.

### A selected source the plan gives a workflow to read (from 1.0.306)

A selected source a step hands to a workflow is accounted for, not unused:

- a `workflow_propose` step names it as a document handle in a blueprint task's `inputs`;
- a `workflow_run` step starts a saved workflow whose stored record lists it.

Both resolve through the request's server-side handle records
(`workflow_input_document_ids` in `functions_orchestration_schema.py`), never through what
the plan wrote. The planner is not told such a source is unread, the plan card does not list
it, and the reply does not end with "This answer did not read any of the N selected sources".
The proposal card already lists each task's documents by name.

The plan still records it, in `source_coverage.workflow_inputs`, beside `unused`. It is not
counted as read: an earlier turn's outcome (`sources.read`) counts neither list, because
that turn's answer read neither.

| Plan | `unused` | `workflow_inputs` | Reply line |
| --- | --- | --- | --- |
| Proposal whose tasks read both selected sources | none | both | none |
| Proposal whose task reads 2 of 8 selected sources | 6 | 2 | "Selected sources this answer did not use:" and the 6 names |
| Answer that reads 1 of 2 selected sources | 1 | none | the 1 name, as before |

### Configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `enable_chat_orchestration_sources_by_name` | On (from 0.261.506) | Labels at the model boundary, sources connected to a step that names none, and coverage as an observation |

Admin Settings, Chat Orchestration, "Refer to sources by short names".

With the setting off the same code runs with a mapping that changes nothing, a plan that
leaves a selected source unread is refused as before, and only a single selected source is
connected to a step that names none.

### Files

| File | Purpose |
| --- | --- |
| `application/single_app/functions_orchestration_source_names.py` | The label mapping, and the coverage a plan carries and states |
| `application/single_app/functions_orchestration_planner.py` | The boundary for request resolution and the planner, the connection of selected sources, and the observation |
| `application/single_app/functions_orchestration_schema.py` | `validate_plan_requirements` accepts a plan whose planner was told, and records its coverage |
| `application/single_app/functions_orchestration_plan_editing.py` | A plan edit states its coverage the same way |
| `application/single_app/functions_orchestration_native_results.py` | The boundary for the calculation program's author |
| `application/single_app/functions_orchestration_execution.py` | The line after the answer |

## Usage Instructions

1. In Admin Settings, open Chat Orchestration and turn on "Refer to sources by short names".
2. Select two or more documents and ask a question that needs only one of them.
3. The plan card lists the source the plan does not read. The answer ends with
   "Selected sources this answer did not use: ...".

With "Keep a record of each turn" on, the turn's record shows the observation as an entry of
kind `observation` with code `selected_sources_unused`.

From 1.0.200, a turn that stated no sources and read the chat's latest stated ones
(`source_scope.origin: continued`) is not told about the sources its plan leaves unread, and
its answer does not list them. The plan's coverage still records them, with `scope: continued`.
See [ORCHESTRATION_EARLIER_TURN_FACTS.md](ORCHESTRATION_EARLIER_TURN_FACTS.md).

## Testing and Validation

| Test file | Covers |
| --- | --- |
| `functional_tests/test_orchestration_source_names.py` | The mapping in both directions, whole tokens only, a label inside text, an unknown label, the setting, and the coverage statements |
| `functional_tests/test_orchestration_sources_by_name.py` | The planner is sent labels and the plan keeps IDs, an unknown label is corrected, selected sources are connected, the observation is told once and the plan stands, a model cannot write its own coverage, the reply's line, and each behaviour with the setting off |

Limitations in this version:

- An action's own model and an agent still receive document IDs.
- A document ID from an earlier turn that this request cannot read is not given a label. It
  cannot be used in a plan either way.
- Stacking same-shaped tables and dates written in other formats are not part of this build.
