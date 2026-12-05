# Workflow Proposal Answer Matches the Card Fix

Version: 1.0.10
Fixed in: 1.0.10

## Issue

In a turn that proposes a workflow, the answer and the proposal card after it could say
different things. In a beta test, "Every Monday, read my email and tell me what I should do
this week." was planned as this week's answer plus a workflow proposal. The proposed task
ran on the default model and needed email, and no agent offered to the user had the
Microsoft 365 Email action. The proposal step described the proposal as unavailable
(`no_suitable_agent`), and the card said "None of your agents can do everything this
workflow needs." The answer above the card said the workflow was ready for the user's
approval.

Since 0.261.557, a task on the default model can also read the Microsoft 365 sources the
organization turned on in Enterprise Connections. Where those serve email, the same plan's
proposal is ready. Where they do not, as in this conversation, it is unavailable for the same
reason. Either way the answer has to say what the card shows.

## Root cause

- The answer step was told about the proposal by guidance fixed when the plan was compiled
  ("A card after this answer proposes a workflow …"), from the plan's deliverables alone.
  What the proposal step found when it ran never reached the answer.
- The planner wrote the answer step's instruction before the proposal was checked, and the
  instruction expected the proposal to be ready.
- The check of the answer was given the same guidance and no evidence of what became of the
  proposal, so it accepted the claim as supported by the step's instruction.
- Nothing ordered the two steps, so an answer could also run before its proposal. In this
  conversation the proposal happened to run first.

## What changed

### The plan runs every proposal first

- `validate_dependency_plan` puts each `workflow_propose` step before every other step and
  keeps the other steps in their dependency order (`_workflow_proposals_first`). A proposal
  takes no dependencies or inputs, and no step or answer may read it, so every declared edge
  still holds.
- The executor validates a saved plan again before it runs it, so a plan saved before this
  version, such as one awaiting approval, also runs its proposal first.

### The outcome follows the card's readiness rule

- The card offers a proposal for approval when it is ready, dated, and was made for its
  step's blueprint (`_ready` and `_blueprint_matches` in
  `functions_orchestration_workflow_proposals.py`). The answer's outcome decides readiness by
  the same rule (`_proposal_ready` and `_proposal_blueprint_matches` in
  `functions_orchestration_workflows.py`). The functional test checks each outcome against
  the card's own assessment of the same proposal, so the two cannot drift apart unnoticed.
- The card module is unchanged. Making it call the shared functions would change a module
  that owns a Cosmos read, and the storage inventory would then need owner-runtime SDK
  evidence for that read (`scripts/check_cosmos_response_boundaries.py`).
- `workflow_proposal_outcome(step, status, result)` says what became of a proposal when its
  step ended, as closed values:
  - `ready`: the card offers it for approval;
  - `unavailable`: the card shows why it cannot be created, with the card's `reason`, the
    card's fixed text for that reason (`reason_text`, from `WORKFLOW_PROPOSAL_REASON_TEXT`, the
    same text as `WorkflowProposalCard.tsx`), and `missing_actions`, the actions a task needs
    that its runner does not have (the card's "Needs" line). A task's runner is its agent, or
    the default model with the sources Enterprise Connections serve it;
  - `not_prepared`: the step did not complete with a description, so no card follows.
- When a proposal step ends, the executor records its outcome by step id
  (`RunContext.workflow_proposal_outcomes`). The outcome is read from the sidecar the step
  record keeps, which is the one the card reads.

### The answer is told the outcome

- The final step's brief names the proposal step it reports (`step_id` on its
  `workflow_proposal` entry).
- `compose_deliverable_guidance(step, images, workflow_proposals)` writes the guidance from
  the outcome:
  - ready: the same guidance as before;
  - unavailable: the card shows the proposed workflow as one that cannot be created as
    planned, with the card's reason text and the missing actions. The answer is to say so,
    and why. The outcome holds where the step's instruction expected the proposal to be
    ready, and the answer must not say that it is ready for approval or will be created;
  - not prepared: the wording used for a workflow that could not be prepared. No card
    follows, and a delivery note is added after the answer.
- The answer-writing model also receives `proposed_workflows` in its inputs: each proposal's
  description and status, and for an unavailable proposal its reason, reason text and
  missing actions (`proposed_workflow_reports`). Every write of the answer carries it: the
  first write, a write from gathered statements, and a rewrite for missing items.
- The check of the answer reads `proposed_workflows` as evidence and the same guidance in its
  generation policy, so a claim about the proposal is checked against what the card shows.
  When the answer is checked claim by claim (`enable_chat_orchestration_claim_check`, off by
  default), `proposed_workflows` is one of the pieces of evidence each claim is asked about.
- An answer step whose brief reports a proposal without an outcome breaks the plan's
  contract and raises `result_workflow_proposal_outcome_missing`. This cannot happen while
  proposals run first.

## Files modified

| File | Change |
| --- | --- |
| `application/single_app/functions_orchestration_schema.py` | `_workflow_proposals_first`, applied to every compiled dependency plan |
| `application/single_app/functions_orchestration_workflows.py` | `WORKFLOW_PROPOSAL_REASON_TEXT`, the card's readiness rule, `workflow_proposal_outcome` |
| `application/single_app/functions_orchestration_executor.py` | Records each proposal's outcome when its step ends |
| `application/single_app/functions_orchestration_deliverables.py` | `PROPOSAL_OUTCOME_*`, the brief's `step_id`, guidance by outcome, `proposed_workflow_reports` |
| `application/single_app/functions_orchestration_composition.py` | Gives the outcomes to the guidance, to the answer's inputs and to the check's evidence |
| `application/single_app/config.py` | Version 1.0.10 |

## Testing

New: `functional_tests/test_orchestration_workflow_proposal_answer_outcome.py`

- A compiled plan runs its proposal first and keeps its other steps in their order.
- Each outcome matches the card's own assessment of the same proposal: ready,
  `no_suitable_agent` with the missing action, `quota_reached`, `model_unavailable` for a task
  on the default model that Enterprise Connections serve email (nothing is missing), a sidecar
  made for another blueprint, and an undated sidecar. A reason outside the closed list is given
  the general reason, and a step that did not complete with a description is `not_prepared`.
- The reason texts match `WorkflowProposalCard.tsx`.
- The guidance and `proposed_workflows` for each outcome. A ready proposal keeps its earlier
  guidance word for word. A reported proposal without an outcome raises the contract error,
  and a turned-off proposal is not reported.
- End to end, for four cases:
  - the incident: Enterprise Connections turn no source on, and no agent has the Email action;
  - a ready proposal whose task runs on an agent with the Email action;
  - the incident's plan where Enterprise Connections serve email to the default model;
  - the incident again, with the answer checked claim by claim.

  The real planner runs on a scripted reply, the real executor and draft dry run run the plan,
  and the answer check is on. The answer-writing model's guidance and inputs, the check's
  evidence and the requester's proposal route all agree: `unavailable` with `no_suitable_agent`
  and the missing `email` action, or `pending` for both ready proposals. A check made claim by
  claim asks about the answer's sentence on the workflow with `proposed_workflows` among its
  pieces of evidence. Neither the models nor the stream receive the proposal's server-only
  description.

Updated:

- `test_orchestration_workflow_deliverable.py`: the brief names the proposal step, and the
  answer is given its outcome.
- `test_orchestration_workflow_week_preview.py`, `test_orchestration_workflow_proposal_done_when.py`
  and `test_orchestration_workflow_propose_capability.py`: a compiled plan now lists the
  proposal first.
- `test_orchestration_workflow_handoff_off_golden.py`: the fixture is recaptured. Every
  difference is a line number in a planner log site (`error_site`), because the schema and
  workflows modules gained lines above those sites.

## Impact

- Ready proposals: the guidance is unchanged. The answer and its check now also receive
  `proposed_workflows` with status `ready`.
- A proposal step that failed: the answer was told a card follows. It is now told the
  workflow could not be prepared, which matches the delivery note after it.
- Plans without a workflow proposal are compiled and run as before.
- A plan that proposes a workflow lists the proposal first, and its answer step's brief
  names the proposal step. The answer step's saved-progress identity includes that brief.
  So an answer saved before this version, in a run that was in flight during the deployment,
  does not match it.

## The earlier attempt still awaiting approval

The conversation of the incident has two attempts at the same turn. The first was a plan that
needed approval. It was never approved and never started, and the user then retried. A retry
creates a new attempt and leaves an idle source run awaiting approval as it is: regeneration
does not touch it, and the user can switch back to that attempt and approve it there. So a
first attempt that stays awaiting approval is expected; it is not a run that was left behind.
Plans awaiting approval do not expire. If that attempt is approved after this version, its
plan is validated again and runs its proposal first, so its answer is told the outcome too.

## Validation

Before: the answer said the workflow was ready for approval while the card showed it as
unavailable (`no_suitable_agent`), and the check of the answer accepted the claim.

After: the answer-writing model is told, in its guidance and in `proposed_workflows`, that the
card shows the workflow as one that cannot be created as planned, with the card's reason and
the missing `email` action. The check reads the same outcome as evidence. The answer decides
readiness by the card's rule, checked against the card's own assessment. A ready proposal gets
the guidance it had before.
