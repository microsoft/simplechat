# Changing a workflow from chat

Implemented in version: **1.0.326**.

Application version tracking: `application\single_app\config.py`.

Builds on [Chat orchestration workflow proposals](CHAT_ORCHESTRATION_WORKFLOW_PROPOSALS.md)
and [Workflow proposal schedule questions and follow-ups](WORKFLOW_PROPOSAL_FOLLOW_UPS.md).

## Overview and dependencies

A conversation that created a workflow can now change it. Ask in the same
conversation, for example "add a first step that reads the current readings", and
the plan proposes a **revision**: the whole workflow as it would be, on a
**Proposed changes** card that marks what's new or changed. The card's heading is
the saved workflow's current name, and a change of name is shown as **New name**
(from 1.0.423). Nothing changes until
the user chooses **Apply changes**.

Before this change, a proposal could only create a workflow. Once the user had
accepted it, a follow-up asking for a change was answered with "edit it in the
workflow editor", and the turn answered something else instead.

Scope:

- Chat changes only a workflow **this conversation created** and **nobody has
  edited since** in the workflow editor. The store already marks a workflow's
  first material editor edit (`origin.edited`); that mark ends chat revisions.
- Every other saved workflow keeps the editor pointer: workflows made in the
  editor, in another conversation, or edited after chat made them.
- Applying keeps the workflow on or paused as it was, and keeps the ids of the
  tasks it doesn't change, so run history, task-scoped alert rules and retries
  stay with those tasks.

Dependencies: Chat Orchestration with **Propose Workflows From Chat**
(`enable_chat_orchestration_workflows`) and personal workflows. Nothing changes
while either is off.

## Technical specifications

### Architecture

```mermaid
flowchart TD
    A[Turn 1: proposal accepted] --> B[Workflow saved, origin.proposal_id = P1]
    B --> C[Turn 2: 'add a first step...']
    C --> D["conversation_proposals: P1 entry, revisable: true, blueprint"]
    D --> E["Planner: compose + workflow_propose, relation revises P1, whole blueprint"]
    E --> F{Relation check}
    F -- entry not revisable / no entry --> R[Refusal: workflow_relation_invalid, names the workflow editor] --> E
    F -- pass --> G["Proposal P2: kind revision, tasks marked changed"]
    G --> H[Card: Proposed changes]
    H -- Apply changes --> I{Workflow still at P2's definition revision, not edited, not running?}
    I -- yes --> J["Saved: tasks replaced, kept task ids kept, origin.revision_proposal_id = P2"]
    I -- edited or changed --> K[409 workflow_changed]
    I -- running --> L[409 workflow_definition_conflict]
    I -- deleted --> M[409 workflow_gone]
    H -- Deny --> N[Workflow unchanged]
```

### The revision relation

`workflow_propose` takes a third relation kind:

| Value | Meaning |
| --- | --- |
| `{"kind": "revises", "proposal": "<handle>"}` | Change the workflow the named accepted proposal (or its latest applied revision) created. |

`revises` is accepted only when the named entry in
`workflow_planning.conversation_proposals` has `"revisable": true`. Anything else
is `workflow_relation_invalid`, and the refusal tells the planner that the change
is made in the workflow editor. `replaces` still names only a pending proposal; a
pending revision is replaced by a newer revision of the same workflow, never by a
new workflow.

### Facts the planner sees

`conversation_proposal_facts` adds, per entry:

- `kind: "revision"` for a revision;
- `revisable: true|false` for an accepted proposal (`created_enabled`,
  `created_paused`) or an applied revision. It's true only for the proposal whose
  blueprint the workflow currently is, while the workflow exists, isn't deleted
  and has no editor edit;
- every revisable entry carries its blueprint, so a revision changes one part and
  keeps the rest.

The server-side `handles` map adds, for a revisable entry, `revision_target`:
the workflow id, the root and base proposal ids, the workflow's definition
revision, a key per saved task, the trigger key and the links its tasks already
read. The planner never sees it.

A task that reads linked pages may name only links the user gave this turn. A
revision may also keep the links the workflow's own link-reading tasks already
name, or a change to it still waiting on its card names, so changing another
part doesn't need the links pasted again. A proposal that `replaces` a pending
one may keep that one's links the same way.

### The proposal step

When the relation is `revises`, `build_workflow_proposal`:

- skips the per-user cap on workflows created from chat (nothing new is created)
  and lists no similar workflows. From 1.0.423 a user at the cap is offered the
  change in the first place; before, the capability was unavailable at the cap,
  so a change was never planned;
- marks each task `changed` against the saved tasks' keys (title, instructions,
  runner, merge, input documents, and the web and Microsoft 365 sources it
  reads), and adds `summary.revision: {trigger_changed, removed_tasks}`;
- stores `revises: {workflow_id, root_proposal_id, base_proposal_id,
  definition_revision}` on the step's proposal.

### States and actions

| State | Meaning | Card actions |
| --- | --- | --- |
| `pending` | Waits for a decision. | Apply changes, Edit in workflow editor, Deny |
| `applying` | Apply is in progress. | none (the card checks back) |
| `applied` | The changes were saved to the workflow. | Open workflow |
| `denied` | Declined; the workflow is unchanged. | none |
| `replaced` | A newer revision of the same workflow took its place. | none |
| `unavailable` with `workflow_changed` | The workflow was edited, or changed by another route, after the revision was proposed. | Edit in workflow editor, Deny |
| `unavailable` with `workflow_gone` | The workflow was deleted. | Deny |
| `expired` | 14 days passed. | Edit in workflow editor |

The status response adds `kind: "create" | "revision"` to each proposal.

### Applying

`POST .../workflow-proposals/<id>/accept` with only `conversation_id` applies a
revision. A `mode` or `workflow` body is `invalid_request` for a revision. The
route:

1. Refuses a decided revision, one whose workflow is gone, edited, or not at the
   definition revision the proposal saw, and an expired one.
2. Claims the decision with compare-and-swap, as Create does.
3. Calls `revise_personal_workflow_from_blueprint`, which re-checks the blueprint
   against the user's current agents and sources (without the cap), keeps the
   saved task ids for matching tasks (`keep_revised_task_ids`: by title and
   instructions, then by title), gives new tasks fresh ids, remaps task-scoped
   alert rules, and saves through `save_workflow_definition_record` with the
   expected definition revision. The save refuses a stale revision, a deleted
   workflow and a workflow with an active run. URL Access authorization is worked
   out again from the applying user's roles; a stored one is never carried over.
4. On success records `applied` and logs a workflow update activity. On failure
   releases the claim and returns the error; nothing is saved.

Applying again returns 200 with `applied: false`. Deny after apply is
`proposal_accepted`.

The saved workflow's `origin` keeps its source, `proposal_id` and `edited`, and
gains `revision_proposal_id` and `revised_at`. An applied revision is not an
editor edit, so a later chat revision is still allowed.

### Why task ids stay

Task ids are joined against the current definition by the run step view, by
task-scoped alert rules and by the resume-failed retry. A shifted id would show a
past run's steps against the wrong tasks, stop an alert rule matching, and drop a
retried task's documents. Durable resume is guarded by the definition revision and
is unaffected.

### Files

| File | Change |
| --- | --- |
| `functions_orchestration_workflow_proposal_decisions.py` | `applied` decision; `workflow_revision_holder`, `workflow_revisable_from_chat`. |
| `functions_orchestration_workflow_proposals.py` | Revision assessment, states and reasons, actions, apply, facts and handle targets. |
| `functions_orchestration_workflows.py` | `revises` relation, revision target, task keys and change marks, replacing a pending revision. |
| `functions_workflow_drafts.py` | `revise_personal_workflow_from_blueprint`, `keep_revised_task_ids`. |
| `functions_personal_workflows.py` | `revise_personal_workflow`. |
| `functions_workflow_definitions.py` | `apply_workflow_revision_origin` and the origin's revision fields. |
| `functions_orchestration_planner.py` | Prompt text for revisable entries and the revision card. |
| `functions_orchestration_registry.py` | `revises` in the relation enum. |
| `route_backend_orchestration.py` | Update activity for an applied revision. |
| `v2_ui/src/lib/workflowProposals.ts`, `components/chat/WorkflowProposalCard.tsx` | Kind, states, change marks and **Apply changes**. |

## Usage

Nothing to configure. In a conversation where you created a workflow from a
proposal, ask for a change. The card shows the changed workflow; choose **Apply
changes**. If you've edited that workflow in the workflow editor since, or it was
made elsewhere, chat points you to the editor.

## Testing and validation

| Test | What it covers |
| --- | --- |
| `functional_tests/test_workflow_revise_from_chat.py` | Revisable facts, the relation rules, editor edits ending revisions, change marks, apply keeping state and task ids, idempotent apply, refusals for a changed, running or deleted workflow, replacing a pending revision, tasks that read the web (change marks, kept links and URL Access from the applying user's roles), and the planner text. |
| `functional_tests/test_workflow_linked_pages_grant.py` | The URL Access grant on accept, apply and editor save: kept for a role holder, refused without the role, and never taken from the client. |
| `functional_tests/test_workflow_revise_saved_turns.py` | Two saved cases, scrubbed: one's second turn revises the workflow its first turn created; the other's long-standing workflow can't be revised and keeps the editor pointer. |
| `functional_tests/test_v2_workflow_revision_card.mjs` | The V2 parser: kind, applied and applying, change marks, fail-closed shapes, and older responses without a kind. |
| `functional_tests/test_workflow_proposal_follow_ups.py` | The relation enum includes `revises`. |
| `functional_tests/test_orchestration_workflow_{runs,results,handoff}_off_golden.py` | Recaptured for the prompt, the enum and the status `kind`. |

Performance: facts add no reads (the workflow read was already made); apply makes
one workflow read and one write, as an editor save does.

Known limitations:

- Workflows this conversation didn't create, and workflows edited in the editor
  after chat created them, are changed only in the workflow editor.
- A revision applies the whole proposed workflow; it doesn't merge with changes
  made between proposing and applying. Those make it `workflow_changed`.
