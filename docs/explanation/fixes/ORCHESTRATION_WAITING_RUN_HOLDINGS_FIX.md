# A change that takes nothing from a saved run no longer ends it

Fixed in version: **1.0.423**

## Issue

A saved orchestration run could be ended by a change to something it did not use. A person had a
plan waiting for a workflow, a file or a form answer. They saved a memory in another conversation,
or added an agent. The waiting run then stopped with "Saved step inputs changed. Previously
completed work will not be repeated." The same comparison refused the server's next attempt and
**Retry from failed step** after a run had failed, and it refused them every time.

The message said neither what had changed nor what to do.

## Root cause

A run saves one hash, `execution_binding`, when it starts. It is made again from the present at
every scheduler pass, continuation and retry, and any difference ended the run. The hash covered
everything around the run when it started:

- the text of the memories recalled for the request;
- every agent and every action the person could use;
- the run's own plan, request and model, and the settings it ran under.

So a run was bound to things it never used. The hash had been narrowed four times before, each time
for one named thing: the time of a memory read (0.261.468), settings that hold runtime state
(0.261.303), actions gated by an app role (0.261.476) and presentation settings (1.0.61).

## The rule

A saved run is bound to **what it is** and to **what it holds**. Everything else is read when a step
uses it.

| Kind | What | When it differs |
| --- | --- | --- |
| Identity | The plan, the request and the answer it selects | `recovery_changed` |
| Holding | The model, each agent and action an enabled step names, and the settings | The run ends with the code of that kind |
| Surroundings | Saved memories, and every agent and action no step names | Nothing. A later step reads them as they are |

A holding is a kind, a reference and a hash. When it differs, the finding is `replaced` (the same
name, defined differently) or `withdrawn` (no longer offered to this person). Something that is added
was never held, so an addition cannot end a run. No text is compared.

| Kind | Code | What the person reads |
| --- | --- | --- |
| Agent | `agent_changed` | This run stopped because one of its agents was changed or removed before it finished. Run it again to use the agent as it is now. |
| Action | `action_changed` | This run stopped because one of its actions was changed or removed before it finished. Run it again to use the action as it is now. |
| Settings | `settings_changed` | This run stopped because the app's settings were changed before it finished. Run it again to use the current settings. |
| Model | `model_changed` | This run stopped because its model was changed or is no longer available. Run it again to use the current model. |

Only this comparison gives a run one of these four codes. `model_routing_changed` is unchanged: earlier
checks of the model still give it, and a run that ended with it still offers a retry.

The model a run holds is its model, endpoint and provider, and the deployment it was resolved to. The
deployment used to count as part of the request, so a changed model was reported as a changed request.
If the settings describe the same deployment differently, the run ends with `settings_changed`.

### Memories

- A memory added, changed or removed while a run waits does not end it. Steps that run afterwards
  use the memories as they are then. A removed memory is not given to them.
- An answer that was already written stays as it was written.
- Access to memory is a separate check and is unchanged. A run still ends with `context_unavailable`
  when its conversation became shared, and with `memory_scope_unavailable` when its person left the
  group whose memory it reads.

The text of a memory can reach these saved comparisons and digests:

| Where | Is memory in it? |
| --- | --- |
| The run's binding, and the fingerprint of each step | No. Only for a run saved before 1.0.423 |
| The saved check of an answer | No, from 1.0.423. The check is given the memories as they are, and it is still tied to the answer, the instruction and the results the answer was written from. A run saved before keeps the earlier digest |
| The saved verdicts on the statements of an answer | Yes. A changed memory starts a new record, which keeps the verdicts on every other source. It never ends a run |
| The citations of a reply and the record that it was published | Yes, written from the reply being published. No later attempt is compared with them |

A started step's journal, the fingerprint a missing chart is drawn again by, the digests of saved
results and the preparation of files hold no memory. A test lists the modules that read a run's
memories and fails when another one does.

### What counts as a change to an agent or action

A catalog entry holds a definition and labels. The run holds the definition: the name, description,
instructions, type, scope, model, assigned actions and assigned knowledge of an agent, and the name,
description, type, scope and operations of an action. Display names, icons, tags and the labels of
other records are not part of it. The split is by field name, in one closed declaration in
`functions_orchestration_checkpoints.py`: `AGENT_DEFINITION_FIELDS` and `AGENT_LABEL_FIELDS`,
`ACTION_DEFINITION_FIELDS`, `ACTION_LABEL_FIELDS` and `ACTION_CALLER_FIELDS`. A test builds personal,
group and global agents and actions, Microsoft 365 actions included, through the real catalogs. It
fails when an entry has a field that no list names.

Two fields were added to the entries for this:

- `model_deployment`: the deployment an agent runs on when it is saved with its own and not with a
  model from the list. Before, only the entry's label changed with it. It is a deployment name. An
  entry never holds an endpoint address, a key or other configuration.
- `operations_digest`: a hash of the operations a Microsoft 365 action has in this organization. The
  operations themselves, `operation_capabilities`, are those the reader may use. With the M365User
  requirement on, a person without the role and the scheduler are given different ones, so that field
  is not part of what a run holds. Who may use an operation is still decided when the step runs.

An unchanged entry gives the same hash on every read, whoever reads it. A test reads each kind twice
through the real catalog builders, with new storage metadata on the second read. Another reads them in
a person's request and as the scheduler, with the requirement on.

If two agents have the name a step uses, the step cannot tell which one was meant, so the run ends
with `agent_changed`.

### Every way a step uses an agent or action

Two capabilities name one: `agent_invoke` (`agent_name`) and `action_invoke` (`action_ref`). This is
checked, not assumed:

- a test reads every capability in the registry and fails if one takes either argument, or needs
  either catalog to be offered, without being declared in `HOLDING_ARGUMENTS`;
- a second test lists the modules that read a run's catalogs and fails when another one does.

The workflow capabilities do not run an agent inside the run. A proposal is a card the person
accepts, and a started workflow reads its own agents when it runs.

**An action that a named agent uses is not a holding of the run.** The plan names the agent. The list
of actions assigned to that agent is part of its definition, so adding or removing one in the agent
ends the run with `agent_changed`. A change to the action itself does not: the agent's actions are
loaded, and access to them is checked, when its step runs, exactly as in a chat that starts then. An
assigned action that is gone or no longer allowed is not loaded, and the agent is told that it is
unavailable.

### Settings

The settings stay one holding, so saving a policy setting still ends saved runs. What changed is that
the run says so. Presentation settings, runtime state and storage metadata stay outside, as before.

## One comparison

`check_run_binding` in `functions_orchestration_checkpoints.py` is the only comparison. Every path
calls it: the scheduler, a request that continues its own run, a form or credentials answer, the
server's next attempt and a retry. The scheduler leaves the chat run of a workflow's task alone: the
workflow continues that run in its own pass, and makes the same comparison there.

**Order.** Execution validates a plan against the agents and actions offered now, and it did so before
the saved run was compared. A plan that named a removed agent failed that validation and ended with
the general `context_unavailable`. `HarnessExecution.execute` now makes the comparison first, for every
run that already has a binding, so the run ends with `agent_changed` or `action_changed`.

**The only agent or action.** One check still comes earlier: whether the capabilities the plan needs
are available at all. If the person's only agent was removed, no agent can be asked, and the run ends
with `context_unavailable` ("The original context or access changed. Review the request and create a new
plan."), as before. The same holds for the only action. No retry is offered in either case.

The run record holds two new fields, saved with `execution_binding`: `binding_contract` (2) and
`execution_holdings`. They hold references and hashes, no content, and are not returned to the
browser.

## Retry

A retry holds what the saved run held.

- A run that ended with one of the four codes does not offer **Retry from failed step**, **Use
  available information** or a revised plan.
- A run that failed for another cause still offers its retry. If something it holds was changed since,
  the retry is refused when it is clicked, and the page shows the reason.
- A refusal that can pass later says so in `recovery.can_pass_later`: the attempt is still running or
  waiting, or its storage could not be read. The page then still says to check the saved status and
  try again.
- A changed memory does not refuse **Retry check** either. The answer that was written is checked, with
  the memories as they are.
- An attempt the server prepared and could not start for one of these codes is ended, and is not
  left waiting for the person.

A workflow's task ends with the same code and sentence, and the workflow run shows them. Trying the
task again plans it again, so it takes the agent, action, model or settings as they are.

## Runs saved before the upgrade

A run saved by an earlier version recorded one hash and no list of what it held, so nothing can say
what changed. It keeps the comparison it was saved with, and so do the attempts that follow it. Its
hash is pinned in a test to the value 1.0.419 computes.

**If you deploy this version, or go back from it:** an earlier version cannot continue a run that this
one saved. It compares the run in the earlier way, finds a difference and ends it with "Saved step
inputs changed." That happens after a rollback, and also while an instance of the earlier version is
still running next to the new one. Deploy when few runs are waiting, and stop the earlier instances
soon after the new ones start. A run that ends this way has to be asked for again. Other runs and
finished answers are not affected.

## Known limits

- Retry stays unavailable after one of the four codes, also when the change is undone later. Ask again
  instead. A new run uses everything as it is.
- A retry of a run that failed for another cause is offered until it is clicked, even if something the
  run holds has changed.
- Saving any policy setting ends the runs that are waiting, whether or not they use it.

## Files modified

- `application/single_app/functions_orchestration_checkpoints.py`: the contract, the holdings and
  the comparison. Step fingerprints of a new run leave memory out, and hold the definition of the
  agent or action the step names.
- `application/single_app/functions_orchestration_recovery.py`,
  `functions_orchestration_continuation.py`, `functions_orchestration_execution.py`: call it.
- `application/single_app/functions_orchestration_failures.py`: the four new codes.
- `application/single_app/functions_task_completeness.py`, `functions_orchestration_composition.py`: the
  saved check of an answer leaves out what is read when it is used.
- `application/single_app/functions_agent_catalog.py`, `functions_action_catalog.py`,
  `functions_m365_enterprise.py`: the two new entry fields, and the organization's Microsoft 365 policy
  apart from what a caller may use. Who is admitted to Microsoft 365 is unchanged.
- `application/single_app/functions_orchestration_attempt_follow.py`: an attempt refused for one of
  them ends.
- `application/single_app/functions_orchestration_executor.py`: `RunContext` carries the contract its
  run is bound by.
- `application/v2_ui/src/lib/orchestrationController.ts`, `application/v2_ui/src/lib/orchestration.ts`,
  `application/v2_ui/src/components/chat/OrchestrationRecoveryNotice.tsx`: the refused retry, and one
  reason shown once.

## Telemetry

`[ORCHESTRATION_RUNS] Execution binding parts.` still records a short hash of each part when a run is
saved and when it is refused, memories and whole catalogs included, so a change that did not end the
run can be seen. A refusal adds `validation_issue_codes`, for example `agent_replaced`.

## Validation

| Situation | Before | After |
| --- | --- | --- |
| A memory is saved, changed or removed while a run waits | The run ends | It goes on, and the answer uses the memories as they are |
| The same, before a retry or the server's next attempt | Refused every time | Prepared, and finished steps are reused |
| The same, before **Retry check** or before a held answer is delivered | Refused every time | The answer is checked or delivered on the first attempt |
| An agent no step names is added, edited or removed | The run ends | It goes on |
| An agent a step names is edited | Ends, "Saved step inputs changed" | Ends, and says an agent changed |
| An agent a step names is removed | Ends, "The original context or access changed" | Ends, and says an agent changed |
| The model is changed | Ends, "Saved step inputs changed" | Ends, and says the model changed |
| A policy setting is saved | Ends, "Saved step inputs changed" | Ends, and says the settings changed |

The memory scenarios were run on 1.0.419 and on this version. On 1.0.419 every one of them failed. So
did six runs a deployment had saved, brought back to the plan and step states it stored: five that
waited for a workflow or a form answer, and one that the server followed with a next attempt. All six
finish on this version. In that test the plans, inputs, leases, checkpoints, retained results, file
rendering and the comparison are real. Storage transport, the model and what the workflow or action
returns are not.

Tests:

- `functional_tests/test_orchestration_waiting_run_holdings.py`: the rule, both registry checks,
  scheduler passes, retries, refusals and the upgrade.
- `functional_tests/test_orchestration_saved_check_memory_change.py`: the saved check of an answer, the
  delivery of a held answer, and the modules that read a run's memories.
- `functional_tests/test_orchestration_saved_runs_memory_change.py`: the six saved runs.
- `functional_tests/test_orchestration_run17_settings_binding.py`: a next attempt refused for one of
  the codes ends.
- `functional_tests/test_v2_orchestration_refused_retry_reason.mjs`,
  `ui_tests/test_v2_orchestration_recovery.py`: what the page shows.
- `test_orchestration_server_continuation.py`, `test_orchestration_settings_runtime_state_binding.py`,
  `test_orchestration_handoff_file_fingerprints.py` and `test_orchestration_relational_results.py`
  hold the earlier contract to its recorded values.
