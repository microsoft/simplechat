# Workflow proposal schedule questions and follow-ups

Implemented in version: **1.0.179**.

Application version tracking: `application\single_app\config.py`.

Builds on [Chat orchestration workflow proposals](CHAT_ORCHESTRATION_WORKFLOW_PROPOSALS.md)
and [Workflow calendar schedules](WORKFLOW_CALENDAR_SCHEDULES.md).

## Overview and dependencies

Three changes make a workflow proposal from chat ask its schedule once, always come
with an answer, and replace an open proposal instead of adding a second one:

1. **The schedule question is typed.** The planner says only that it needs the
   schedule and what the user already gave. The server writes the question's
   fields from the trigger schema, so every choice on the card is a schedule a
   workflow can run, and the answer becomes the trigger.
2. **A plan with a proposal selects an answer.** The proposal card is shown after
   the answer, so a plan with only a `workflow_propose` step left the turn without
   a reply. Such a plan is refused while planning, and the refusal goes back to
   the planner.
3. **A follow-up replaces an open proposal.** The planner knows this
   conversation's latest proposals and their states. A new proposal says how it
   relates to an open or accepted one; one that replaces an open proposal marks
   the older card **Replaced**.

These come from run 22. In two cases the planner wrote the schedule question as
free text, offered a choice no trigger can express ("first business day"), and
then asked a second form. In one, the first turn's plan had only the proposal
step, and the follow-up turn made a second proposal, so accepting both saved two
workflows.

Revising a workflow the user already accepted was not part of this change. From
1.0.326 a proposal can change a workflow this conversation created, until someone
edits it in the workflow editor; see
[Changing a workflow from chat](CHAT_WORKFLOW_REVISIONS.md). Any other saved
workflow is still changed in the workflow editor.

Dependencies: Chat Orchestration with **Propose Workflows From Chat**
(`enable_chat_orchestration_workflows`). Nothing changes while it's off.

## Technical specifications

### Architecture

```mermaid
flowchart TD
    A[Request for recurring work] --> B{Schedule complete?}
    B -- no --> C["Planner: elicitation with reason workflow_schedule and the known trigger fields"]
    C --> D[Server writes the fields from the trigger schema]
    D --> E[Card: frequency, then only the fields that choice needs]
    E --> F{Answer makes a real trigger?}
    F -- no --> E
    F -- yes --> G[Answered record carries the trigger]
    B -- yes --> H
    G --> H["Planner: compose answer + workflow_propose (+ relation)"]
    H --> I{Plan checks}
    I -- no answer selected --> R1[Refusal: workflow_proposal_answer_required] --> H
    I -- trigger is not the answer --> R2[Refusal: schedule_answer_mismatch] --> H
    I -- open proposal and no relation --> R3[Refusal: workflow_relation_required] --> H
    I -- pass --> J[Answer, then the proposal card]
    J --> K{relation replaces an open proposal?}
    K -- yes, and the new one is ready --> L[Older card marked Replaced]
```

### The schedule question

The planner asks with this reply, and writes no `requested_schema`:

```json
{"kind": "elicitation", "message": "When should the brief run?",
 "clarification_context": {"reason": "workflow_schedule", "document_ids": [],
                           "known": {"type": "calendar", "frequency": "monthly"}}}
```

`known` holds only the trigger fields the user gave: `type`, `frequency`,
`days_of_week`, `day_of_month`, `time_of_day`, `unit` and `value`. The server
(`functions_orchestration_workflow_schedule.workflow_schedule_question`):

- checks `known` against the trigger schema's values. `days_of_week` implies
  weekly and `day_of_month` monthly, and calendar and interval fields can't be
  mixed;
- writes only the fields still missing. A monthly schedule asks the day of the
  month (an integer from 1 to 31) and the time (a `time` field). An unknown
  schedule asks the frequency first: every day, every weekday, every week, every
  month, every few minutes or hours (when an interval meets the administrator's
  minimum) or only when started (not for File Sync);
- marks fields that apply to one frequency with a typed `ui_hints.fields.<name>.applies_when`
  hint, `{"field": "frequency", "in": [...]}`. The card shows such a field only
  for those choices, and it's required only then;
- re-asks an interval below `limits.min_interval_seconds`, with the allowed units
  and values;
- replaces any fields the planner wrote itself. Refusing them would cost a
  correction round, and the question is the server's either way;
- stores a `workflow_schedule` spec on the question (`version`, `target`,
  `known`, `time_zone`).

A refused question goes back to the planner with a typed reason:

| Reason | When |
| --- | --- |
| `workflow_schedule_unavailable` | No workflow can be proposed for this request. |
| `workflow_schedule_known_invalid` | `known` has a value the trigger schema doesn't accept, or mixes kinds. |
| `workflow_schedule_complete` | Nothing is missing, or the workflow is manual. |
| `workflow_schedule_already_asked` | The schedule was already asked in this turn. |
| `workflow_schedule_interval_unavailable` | No interval meets the administrator's minimum. |

### The answer

The answer route validates the answer against the question (the `time` format,
`minimum` and `maximum`, and `applies_when`), then
`workflow_schedule_answer` builds the trigger and checks it with
`check_workflow_blueprint`, the same rules every proposed trigger meets,
including the minimum interval. A refused answer is a field error on the same
card (HTTP 400), so the question isn't asked again.

The answered record carries `workflow_schedule_question: true` and, when
accepted, `workflow_schedule: {"target", "value"}`, where `value` is the trigger
or, for File Sync, the schedule. The planner reads it in `clarifications`. The
route copies it into the turn's planning request as
`workflow_planning.schedule_answer`, for that request only: a later plan edit may
change the schedule.

`prepare_workflow_proposal_arguments` refuses a blueprint whose trigger isn't the
answered one with `workflow_blueprint_invalid` and rule
`schedule_answer_mismatch`, naming the trigger to use. Days of the week compare
in week order.

### A plan with a proposal selects an answer

`compile_deliverables` refuses, while planning, a plan that declares a workflow
and selects no `final_response`, with rule `workflow_proposal_answer_required`.
The refusal goes back to the planner like other deliverable refusals. Saved plans
revalidate unchanged.

### This conversation's proposals

Before planning, `_planning_with_turn_facts` in `route_backend_orchestration.py`
adds `conversation_proposals` to the turn's stored planning context, from
`conversation_proposal_facts` in `functions_orchestration_workflow_proposals.py`:

- the latest three proposals of earlier turns, newest first, verified and assessed
  as the card does. The current turn's runs are left out, so a retry is never
  asked about its own proposal, and a run whose response content review removed
  is skipped;
- each entry has a handle (`proposal-<name>-<digest>`), the name, the state, the
  turn, the trigger and the task count. The newest pending or accepted one also
  carries its blueprint, so a follow-up can change one part and keep the rest;
- a server-side `handles` map ties each handle to its run and proposal id. The
  planner never sees it.

The planner sees the entries in `workflow_planning.conversation_proposals`, only
when there are any.

### The relation

`workflow_propose` takes an optional `relation`:

| Value | Meaning |
| --- | --- |
| `{"kind": "replaces", "proposal": "<handle>"}` | This proposal takes the place of an open one. |
| `{"kind": "revises", "proposal": "<handle>"}` | Changes the workflow an accepted proposal created (from 1.0.326; see [Changing a workflow from chat](CHAT_WORKFLOW_REVISIONS.md)). |
| `{"kind": "new"}` | A separate workflow. |

While a listed proposal is `pending`, `created_enabled` or `created_paused`, the
relation is required (rule `workflow_relation_required`). `replaces` may name
only a `pending` proposal; anything else is `workflow_relation_invalid`. The
planner decides which relation applies; the server only holds it to a real, open
proposal.

When the step's proposal is ready, `_replace_earlier_proposal` marks the named
proposal's decision `replaced` (`replaced_by`, `replaced_at`) through the same
compare-and-swap loop as other decisions. Nothing is written when the user
accepted, denied or replaced it meanwhile, or when its workflow exists: the
user's own decision always stands. A proposal that can't be created as planned
replaces nothing.

### The replaced state

| State | Meaning | Card actions |
| --- | --- | --- |
| `replaced` | A newer proposal in this conversation took its place. Nothing was created from it. | none |

Accept and deny answer 409 `proposal_replaced`.

### Files

| File | Change |
| --- | --- |
| `functions_orchestration_workflow_schedule.py` | New: the schedule question, its answer and the mismatch rule. |
| `functions_orchestration_schema.py` | `time` format, `minimum` and `maximum`, and `applies_when` in questions and answers. |
| `functions_orchestration_source_context.py` | `workflow_schedule` clarification reason. |
| `functions_orchestration_planner.py` | Writes the schedule question; prompt text for the schedule question, the answer and the relation. |
| `functions_orchestration_deliverables.py` | `workflow_proposal_answer_required`. |
| `functions_orchestration_workflows.py` | Relation and schedule-answer rules; marking the replaced proposal. |
| `functions_orchestration_workflow_proposals.py` | `replaced` state and `conversation_proposal_facts`. |
| `functions_orchestration_workflow_proposal_decisions.py` | New: the decision states, the stale-claim rule, the proposal's workflow read and `replace_conversation_proposal`, shared by the proposal step and the card so the step never imports the decisions module (no import cycle). |
| `functions_orchestration_workflow_context.py` | `proposal` handles; the planner projection of `conversation_proposals`. |
| `functions_orchestration_registry.py` | `relation` input on `workflow_propose`. |
| `route_backend_orchestration.py` | Schedule answers into triggers; the turn's facts for planning. |
| `v2_ui/src/lib/elicitationAnswers.ts`, `components/chat/ElicitationCard.tsx`, `lib/orchestration.ts` | Time input, number bounds and fields that apply to one choice. |
| `v2_ui/src/lib/workflowProposals.ts`, `components/chat/WorkflowProposalCard.tsx` | The **Replaced** state. |

## Usage

Nothing to configure: the change applies whenever **Propose Workflows From Chat**
is on.

- Ask for recurring work without a time, for example "Send me a brief of the
  open items every month." The card asks which day of the month and what time,
  once. A choice the trigger can't express isn't offered.
- Ask again in the same conversation to change an open proposal, for example
  "Make it the 15th instead." The new card replaces the old one, which reads
  **Replaced**.
- Ask for a separate workflow, and both cards stay open.

## Testing and validation

| Test | What it covers |
| --- | --- |
| `functional_tests/test_workflow_schedule_question.py` | The written fields for each known shape (the run 22 monthly case included), refusals, once a turn, conditional fields, bad answers as field errors, the minimum interval, File Sync, and the mismatch rule. |
| `functional_tests/test_workflow_proposal_answer_required.py` | The proposal-only plan from run 22 refused while planning; plans with an answer, and saved plans, unchanged. |
| `functional_tests/test_workflow_proposal_follow_ups.py` | The conversation fact, the planner projection, the relation rules, replacing and its limits, the replaced card and its 409s, and the route adding the facts only while proposals are on. |
| `functional_tests/test_v2_workflow_schedule_question.py` | The V2 card: visible fields per choice, required conditional fields, time and bounds checks, and parsing the replaced state. |

Performance: the conversation fact reuses the run list the turn already reads,
newest first, and stops at three proposals; only runs with a proposal step cost
reads (the step record when the run doesn't carry it, and the workflow's point
read). It's built with each planning request's workflow planning context and
stored with it, so the proposal step reads the same handles. The schedule
question adds no model call.

Known limitations:

- A proposal can revise only a workflow this conversation created and nobody has
  edited since (from 1.0.326). Other saved workflows are changed in the workflow
  editor.
- The conversation fact covers the latest three proposals of the 50 retained runs.
