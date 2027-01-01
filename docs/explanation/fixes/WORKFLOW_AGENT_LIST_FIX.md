# Workflows offer the same agents as chat's rule, and say why a list is empty

Fixed in version: **1.0.426**

Issue: [microsoft/simplechat#2465](https://github.com/microsoft/simplechat/issues/2465)

## Issue

A person could pick a global agent in chat but not in a workflow. The workflow editor showed an
empty agent list with nothing to explain it, and creating an agent in the group was the only way to
get anything to appear. Where the editor did give a reason, it printed an internal code such as
`no_accessible_agents`.

## Root cause

- **The rule was written three times.** Chat's resolver offered global agents while Workspace Mode
  was off, or on together with **Add Global Agents and Actions to Workspaces**. Personal workflows,
  group workflows and the workflows chat drafts each had a copy that needed both settings on.
- **The settings for people's own agents emptied the whole list.** With **Allow Personal Agents** or
  **Allow Group Agents** off, the editor offered nothing, not even the agents an administrator had
  published. Those settings are hidden in Admin Settings while Workspace Mode is off.
- **A global agent could not run either.** The agent loader added global agents only when the merge
  setting was on, so a fix to the list alone would have offered agents that failed at the first run
  with "The selected agent could not be loaded for workflow execution."
- **Workflows skipped chat's access check.** Governance policies on agents applied to chat's list
  and not to workflows.

## The rule

| Workspace Mode | Add Global Agents and Actions to Workspaces | Global agents in workflows |
| --- | --- | --- |
| Off | Any | Offered |
| On | On | Offered |
| On | Off | Not offered |

- **Allow Personal Agents** and **Allow Group Agents** decide about a person's or a group's own
  agents only.
- Governance policies apply to every agent in the list, for the person editing the workflow.
- The list, the save, a task's own agent and the run all follow the same rule. The run checks the
  governance policies again for the person it runs for, so access that was removed after a save
  stops the workflow's next run.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `functions_agent_scope.py` | Holds the rule (`are_global_agents_available`) and the access filter (`filter_agents_by_governance`) |
| `functions_chat_agent_selection.py`, `functions_agent_catalog.py` | Use the shared rule and the shared governance mapping; chat behaves as before |
| `functions_personal_workflows.py`, `functions_group_workflows.py` | The list, the save and the task runner use one set of agents |
| `functions_orchestration_workflow_context.py` | A workflow drafted from chat is offered the same agents |
| `functions_workflow_editor.py` | An empty list carries `agents_unavailable_reason` |
| `functions_workflow_runner.py` | Checks the workflow's agent for the person it runs for |
| `semantic_kernel_loader.py` | Loads a global agent a workflow chose while Workspace Mode is off |
| `workflowUnavailable.ts`, `WorkflowTaskFields.tsx`, `WorkflowChatExecutionFields.tsx` | The sentences, and the greyed-out list |

### What the editor says

| Code | When | Sentence |
| --- | --- | --- |
| `agents_disabled` | Agents are off | Agents are turned off. An administrator can turn them on in Admin Settings. |
| `no_workspace_agents` | The person may create agents and has none | You don't have any agents yet. Create one in your workspace and it will show up here. |
| `no_workspace_agents`, in a group | The group may have agents and has none | This group doesn't have any agents yet. Once someone adds one to the group, it will show up here. |
| `no_published_agents` | Only an administrator can add one | There aren't any agents you can use here yet. Ask an administrator to publish one. |

An unavailable capability also gets a sentence in place of `no_accessible_agents`,
`caller_access_required` or `feature_disabled`, and a code added later shows a general sentence
until it has its own.

### Behavior to know about

- A workflow saved earlier with a global agent that the rule hides can't be saved again until
  another agent or a model is chosen. Its runs already failed before this fix.
- With Workspace Mode on and the merge setting off, chat's own list still shows global agents.
  [microsoft/simplechat#2475](https://github.com/microsoft/simplechat/issues/2475) tracks that,
  together with text in Admin Settings that explains the combinations.

## Validation

- `functional_tests/test_workflow_agent_list_rule.py` runs the real functions over every combination
  of the settings, for personal and group workflows, and checks that the list, the save, the task
  runner and the loader agree. It also covers the governance policies and the reason codes.
- `functional_tests/test_agent_delegation_workflow_actor.py` checks that a run stops when the person
  it runs for may not use the agent.
- `functional_tests/test_v2_workflow_unavailable_text.mjs` checks that no code reaches the screen.
- `ui_tests/test_v2_workflow_empty_agent_list.py` opens the real editor with no agents, on a wide
  and a narrow screen.
- `functional_tests/fixtures/workflow_save_parity_golden.json` was recaptured. The stored workflows
  are unchanged; only the agent reads and one refusal message differ.
