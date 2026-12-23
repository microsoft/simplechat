# Orchestration Typed Form Answers Fix

## Issue

In test run 24, four cases asked the person "use your saved workflow, or create a new one?" and the person answered "Use <their saved workflow>" each time. Three plans kept the answer. One did not:

- **ARMY-10 turn 1 overrode the answer.** The plan proposed a new workflow (`workflow_propose`, relation `new`), stated its delivery as `later_or_unattended`, named no workflow in its answer step and read none of the ten selected sources. One of its assumptions said the person's request to create a separate review "overrides the earlier accepted workflow-choice value". The plan was admitted.
- **FAA-10, TRIB-10 and TRE-15 kept it.** Each read every selected source, named the saved workflow in its answer step, delivered now and proposed or started nothing. TRE-15 made four attempts, all alike.

**Version:** fixed in 1.0.231.

**Decided behaviour (2026-12-14):** choosing "use the existing workflow" in a chat turn does the request now, in chat, from the saved workflow's definition (its steps and sources). It does not start a run of the saved workflow, and no new workflow is proposed.

## Root cause

1. **The options were labels, not values.** The planner wrote the question itself from a prompt paragraph: a string enum of "Use <its name>" for each workflow and "Create a new workflow". The answer was the label text.
2. **The answer reached the planner as text.** It was in `clarifications`, and it was appended to the request as "Accepted clarification answers (supplemental to the original request ...)". An assumption could set it aside.
3. **Nothing held the plan to it.** The existing contract for an answer that names a saved workflow (the compose step's `workflows` argument, the workflow's tasks and schedule, and the rule `named_workflow_sources_unread`) applied only when the plan chose to name it.

The same gap was in every question whose options name an object or a course of action:

| Question | Options written by | Value before | Plan held to it before | This fix |
|---|---|---|---|---|
| Use a saved workflow or create a new one | Planner | Label text | No | Typed and held |
| Merge layout ("All rows on one sheet" / "Each file on its own sheet") | Planner | Label text | No | Typed and held |
| Which selected source (`source_selection`) | Server | Document ids | No | Typed and held |
| Which item (`conversation_target`) | Server and planner | Document ids and free text | No | Follow-up |
| Which worksheet (`worksheet_selection`) | Planner | Sheet name | No | Follow-up: the offered names are not checked against the workbook yet |
| Workflow schedule (`workflow_schedule`) | Server | Trigger fields | Yes (`schedule_answer_mismatch`) | Unchanged |

## Technical details

### Files modified

| File | Change |
|---|---|
| `application/single_app/elicitation_typed_choices.py` (new) | `TYPED_CHOICES`: one row per reason whose options the server types, with the builder of its field and a plan check for each kind of value. The builders (`workflow_choice_question`, `merge_layout_question`, `source_selection_spec`), the answer to typed values (`accepted_choices`) and the findings (`accepted_choice_findings`). |
| `application/single_app/elicitation_shapes.py` | New column `typed_options`: true for the four closed string choice controls (`one_of_text`, `one_suggested`, `several_of_text`, `several_suggested`). A typed spec is stored only on a field whose row allows it. |
| `application/single_app/functions_orchestration_source_context.py` | Two reasons: `workflow_choice` and `merge_layout`. |
| `application/single_app/functions_orchestration_planner.py` | The question branch writes the workflow choice and merge layout questions; a which-source question whose choices the server wrote is typed by document id. The stored question keeps the spec as `typed_choice`. The plan check is given the turn's accepted choices. The prompt describes both questions and `accepted_choices`. |
| `application/single_app/functions_orchestration_deliverables.py` | `MERGE_LAYOUT_FACT` describes the typed question; the two labels come from the typed table. |
| `application/single_app/functions_orchestration_schema.py` | `validate_plan_requirements` takes `accepted_choices` and applies the rule `accepted_choice_contradicted`. Sources the person did not choose are not required reading. |
| `application/single_app/functions_orchestration_context.py` | The planner context gains `accepted_choices` when there are any. A typed answer is left out of the supplemental request text. |
| `application/single_app/route_backend_orchestration.py` | `_typed_choice_answer_fields`: an accepted answer to a typed question adds `accepted_choices` to the answered record; a value that is not an offered option is a field error on the same card. |
| `application/single_app/config.py` | Version 1.0.231. |

The V2 page needs no change: a choice's `value` and `label` were already separate, and the page submits the value.

### 1. The question is written by the server

The planner states the reason and what only it can judge. The server writes the field and its options. A `requested_schema` the planner writes for these reasons is not used.

| Reason | The planner states | Field the server writes | Typed value of each option |
|---|---|---|---|
| `workflow_choice` | `clarification_context.workflows`: the catalog handles of the saved workflows that already do this | `workflow_choice`, one required choice: "Use <stored name>" for each, and "Create a new workflow" | `{kind: saved_workflow, workflow: <handle>}`, `{kind: create_workflow}` |
| `merge_layout` | Nothing | `merge_layout`, one required choice of the two layouts | `{kind: merge_layout, layout: one_sheet or sheet_per_file}` |
| `source_selection` | As before: the field, and the server writes its choices from the sources the request may mean | As before | `{kind: selected_source, document_id}` |

- A workflow choice is refused back to the planner when no workflow may be proposed for this request (`workflow_choice_unavailable`), or when its handles are missing, repeated or not in the catalog (`workflow_choice_workflows_invalid`).
- A merge layout question is refused when neither both chat merges nor a workflow proposal is available (`merge_layout_unavailable`).
- The handle is a catalog handle. No workflow record id is written to the question, the answer or the plan.

### 2. The answer is a fact of the plan

- The answer route turns an accepted answer into `accepted_choices` on the answered record: the typed values chosen, and those offered and not chosen. A declined answer has none.
- The planner is given them as `accepted_choices`, a member of its context, and the prompt says they are facts the plan is checked against. The typed answer is no longer appended to the request as supplemental text.
- One question of a reason is asked once a turn (from 1.0.224), so the workflow choice is not asked again.

### 3. The rule `accepted_choice_contradicted`

In `validate_plan_requirements`, before `named_workflow_sources_unread`, with code `selected_requirements_missing`:

| Accepted | The plan is refused when it |
|---|---|
| `saved_workflow` | has a step that runs work later or without the person (`workflow_propose`, `workflow_run`, `workflow_handoff`); states `intent.delivery` `later_or_unattended`; or has no compose step naming that handle in `workflows` (held while the workflow is still in the catalog) |
| `create_workflow` | has no `workflow_propose` step |
| `merge_layout` | merges the other way: `one_sheet` refuses `document_merge` kind `workbook`, `sheet_per_file` refuses `tabular_merge`, and a proposed workflow's merge task of the other kind |
| `selected_source` | does not read a chosen source, or reads an offered source that was not chosen |

- Each finding carries the accepted value, the question field and its question id, the condition, the step ids at fault, and a correction for that condition. It goes back to the planner in the normal correction round.
- With a saved workflow chosen, the existing rule then makes the plan read the selected sources that workflow reads. So "use this saved workflow" is one behaviour: the request is planned now, in chat, from the workflow's definition.
- A plan the person edited (`allow_changes`) is not held: the edit is their later instruction.
- Assumption text is not read. Matching its words would be a heuristic; the rule holds what runs (the steps and the stated delivery) to the answer, so an assumption that claims otherwise changes nothing.

### 4. Every reason is classified

`test_orchestration_typed_choices.py` fails when a clarification reason is not placed in one of: typed (a row of `TYPED_CHOICES`), held by its own spec (`workflow_schedule`), a free answer, or not yet typed (`conversation_target`). It also fails when a typed kind has no plan check or a condition has no correction.

## Testing

### Functional tests

- `functional_tests/test_orchestration_typed_choices.py` (new): each question is written by the server with typed options and no record id; invalid and unavailable questions go back to the planner; an accepted answer gives typed values and a declined one none; the route records them or returns a field error; the planner gets `accepted_choices` and not supplemental text; each row of the rule refuses and admits; an edited plan is not held; every reason is classified. Through the real planner: the question comes back server-written, and a plan that proposes a new workflow after "Use" was chosen is returned with the finding, then admitted once it names the workflow.
- `functional_tests/test_orchestration_typed_choice_saved_plans.py` (new): the proof on run 24's saved plans, below.
- Updated: `test_orchestration_merge_layout_question.py` (the fact and the proposal paragraph describe the typed question; the server writes it), `test_orchestration_existing_workflow_answer.py` (the workflow paragraph).

### Proof on the saved runs

The saved plans were read from the beta, read-only, and scrubbed: the capability of each step, the workflow it names, its stated delivery and how many selected sources it reads. Documents are `doc-1..n` and the handle is renamed.

| Case | Before this fix | After this fix |
|---|---|---|
| ARMY-10 turn 1 | Admitted (selected sources left unread, after the coverage observation) | **Refused**: `work_run_later_or_unattended` (step `propose`), `delivery_later_or_unattended`, `chosen_workflow_not_named`, each with the accepted value |
| FAA-10 turn 1 | Admitted | Admitted unchanged |
| TRIB-10 turn 1 | Admitted | Admitted unchanged |
| TRE-15 turn 1 (four attempts) | Admitted | Each admitted unchanged |

The saved answers hold only the label text, which is the defect. The typed value in the fixture is the one the answer route now makes for that option.

### Limitations

- `conversation_target` and `worksheet_selection` are not typed yet (follow-ups). A worksheet's offered names would first have to be checked against the workbook.
- A saved workflow deleted between the answer and the plan cannot be named; the other conditions still hold.
- Not verified: what the planner was shown when it wrote ARMY-10's assumption (the prompt is not saved), and whether ARMY-10's saved workflow reads its ten selected sources. If it reads none, the corrected plan still names it, and the other coverage rules decide the sources.
- Questions saved before 1.0.231 have no `typed_choice` spec, and their answers give no fact.
