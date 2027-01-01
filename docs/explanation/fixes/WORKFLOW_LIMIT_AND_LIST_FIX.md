# Workflow Limit and Saved-Workflow List Fix

Fixed in version: **1.0.377**

## Issue

Three evaluation turns failed for one reason: chat was told that nothing could be
done, or that nothing existed, when neither was so.

- **A change was refused at the limit.** A person at the limit on workflows
  created from chat asked to change the workflow they had just created. A change
  creates nothing, but proposals were switched off as a whole at the limit, so
  the change was never planned.
- **A form was asked for a workflow that couldn't be created.** Another person
  reached the limit while the turn was being planned. They answered two questions,
  and the card then said only that it could not be created as planned.
- **A saved workflow "did not exist".** The planner was shown the 20 most
  recently updated workflows and wasn't told there were more. The person had 29,
  and the one they named in other words was 27th.

## Root cause

- One switch, `quota_reached`, stood for every workflow operation. At the limit
  the planning context was left empty, so nothing could tell a change from a new
  workflow.
- The count was read before the planner's call and next checked when the step
  ran.
- The list was cut to 20 without saying so. Its order used `updated_at`, which
  every run writes, so a workflow that had never run fell out first.

## Fix

- `workflow_operation_findings` decides the limit per operation. It refuses
  `create` with one typed finding that has the count, the limit and what to do,
  and never refuses a change, a run, a read or a hand-off.
- At the limit the planning context is complete and proposals stay available, so
  a change is planned, or answered with the pointer to the workflow editor, the
  same way as below the limit. A planned new workflow is refused with the finding.
- When this conversation has a workflow to change, a proposal says whether it is a
  change or a new workflow before the limit is applied. One that was planned as
  new and refused isn't accepted later in the same request as a change, because
  applying it would overwrite the saved workflow. The card names the workflow it
  changes, and nothing changes until the person applies it.
- The count is read again after the planner's reply when the reply is a question
  about a workflow or a plan with a proposal, before a person sees either. A
  count that can't be read changes nothing; creating still checks again and
  fails closed. The new count is stored with the plan, so a later edit or an
  automatic recovery is checked against it.
- A limit reached only when the step runs gives a card with the finding and its
  numbers. The plan isn't revised for it.
- Every saved workflow is listed, newest created first, with
  `workflow_counts: {listed, total}`. The list has its own character budget, which
  alone decides what loses its description or is left out, so it no longer takes
  room from agents, documents and sources. When some aren't listed, the server
  states how many are.
- The first 20 listed workflows, and every other one that keeps its description,
  are checked for whether chat can wait for their result. See
  [What the wait check reads](#what-the-wait-check-reads).
- The card of a change shows the new name when the change renames the workflow.
  Its heading keeps the saved workflow's name.

### What the wait check reads

With **Wait For Quick Workflows In Chat** on, each planning pass reads the whole
saved definitions of the workflows it checks, in one query. The read is limited to
the first 20 entries of the list and the entries that keep a description within the
list's 24,000 characters. Workflows without durable execution and one-time
hand-off workflows are left out. A workflow the request names is first in the
list, so it is always checked.

**One pass can read at most 210 definitions.** That takes 210 workflows with
one-character names and no descriptions.

| Saved workflows | Listed | Keep a description | Definitions read | Definitions read before 1.0.377 | Size read |
| --- | --- | --- | --- | --- | --- |
| 20 | 20 | 20 | 20 | 20 at most | 44 KB |
| 29 | 29 | 29 | 27 | 20 at most | 68 KB |
| 60 | 60 | 60 | 56 | 20 at most | 144 KB |
| 80 | 80 | 48 | 46 | 20 at most | 108 KB |
| 100 | 100 | 22 | 20 | 20 at most | 54 KB |
| 500 | 118 | 0 | 18 | 20 at most | 52 KB |
| 210, shortest possible | 210 | 210 | 210 | 20 at most | about 450 KB |

The rows repeat the names, descriptions, schedules and task counts of the 29
workflows in the saved case, with the instruction lengths of the saved proposals.
Longer instructions raise the size read, not the number of definitions. The check
itself added under 1 ms to building the context in each row. The Azure Cosmos DB
request units and network time weren't measured: these figures come from an
offline test.

Past the first 20, a workflow that loses its description is listed and can be
started, but chat doesn't wait for its result.

### Files modified

| File | Change |
| --- | --- |
| `functions_orchestration_workflow_availability.py` | The operations, the finding and its sentence |
| `functions_orchestration_workflow_context.py` | The complete context at the limit, the recount, the full list, its budget and counts |
| `functions_orchestration_planner.py` | The recount after a reply, the limit's own drop reason, the names of the new fields |
| `route_backend_orchestration.py`, `functions_orchestration_plan_editing.py`, `functions_orchestration_plan_revisions.py` | Storing the new count with the plan |
| `functions_orchestration_composition.py` | The server's line, for the answer, when some workflows aren't listed |
| `functions_orchestration_workflows.py` | Refusing a planned new workflow; the finding on the proposal and its outcome |
| `functions_orchestration_deliverables.py` | The finding on an unavailable workflow, in the note and in the report |
| `functions_orchestration_workflow_schedule.py`, `elicitation_typed_choices.py` | No question about a workflow that can't be created |
| `functions_workflow_drafts.py`, `functions_workflow_plan_replay.py` | The count and the limit in a refused save |
| `functions_orchestration_workflow_proposals.py`, `WorkflowProposalCard.tsx`, `workflowProposals.ts`, `workflowPlanReplay.ts` | The proposal card and the repeat-a-plan card show the server's sentence; the card of a change shows a new name |

## Validation

`functional_tests/test_workflow_operation_limit_and_catalog.py` builds the three
cases from what the application saved, with ids, names and text replaced
(`test_support/orchestration_run27_workflow_limit_and_list_case.json`). The model's
replies are scripted, so the tests show what the server offers, refuses, stores and
says. "Before" is the saved outcome.

| Case | Before | After |
| --- | --- | --- |
| Change at the limit | Proposals unavailable; no change planned | The change is planned and shown as a card |
| Limit reached during planning | Two questions, then a card that can't be used | No question; the answer states "20 of 20 used" and what to do |
| 29 saved workflows, the one meant 27th | 20 listed; "there is no such workflow" | 29 listed with their descriptions, `{"listed": 29, "total": 29}` |

### Limits that remain

- Whether chat can wait for a workflow is worked out from its whole definition on
  each planning pass, so the number checked is limited.
- The scan stops at 500 workflows. At that size the total is marked as a minimum.
- Two saves at the same moment can both pass the count, as before.
