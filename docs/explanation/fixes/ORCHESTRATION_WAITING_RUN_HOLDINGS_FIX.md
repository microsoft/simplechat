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
| Model | `model_routing_changed` | As before: The approved model or its capabilities changed. Review a new plan before running. |

### Memories

- A memory added, changed or removed while a run waits does not end it. Steps that run afterwards
  use the memories as they are then. A removed memory is not given to them.
- An answer that was already written stays as it was written.
- Access to memory is a separate check and is unchanged. A run still ends when its conversation
  became shared (`memory_audience_changed`) or its person left the group whose memory it reads
  (`memory_scope_unavailable`).

### What counts as a change to an agent or action

A catalog entry holds a definition and labels. The run holds the definition: the name, description,
instructions, type, scope, model, assigned actions and assigned knowledge of an agent, and the name,
description, type, scope and operations of an action. Display names, icons, tags and the labels of
other records are not part of it. The split is by field name, in one closed declaration in
`functions_orchestration_checkpoints.py`: `AGENT_DEFINITION_FIELDS` and `AGENT_LABEL_FIELDS`,
`ACTION_DEFINITION_FIELDS` and `ACTION_LABEL_FIELDS`. A test builds entries through the real catalogs
and fails when one has a field that neither list names.

An unchanged entry gives the same hash on every read. A test reads each twice through the real
catalog builders, also after a save that changed only storage metadata.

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
calls it: the scheduler, a request that continues its own run, a form or credentials answer, a
workflow's chat task, the server's next attempt and a retry.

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

A retry holds the same things, so it could not work after one of them changed.

- A run ended by one of these codes, or by `model_routing_changed`, no longer offers
  **Retry from failed step**, **Use available information** or a revised plan.
- When a retry is refused because the saved attempt cannot be retried, the page shows the server's
  reason. It used to say "Check the saved status and try again."
- An attempt the server prepared and could not start for one of these codes is ended, and is not
  left waiting for the person.

A workflow task is different: trying the task again plans it again, so it takes the agent or
settings as they are.

## Runs saved before the upgrade

A run saved by an earlier version recorded one hash and no list of what it held, so nothing can say
what changed. It keeps the comparison it was saved with, and so do the attempts that follow it. Its
hash is pinned in a test to the value 1.0.419 computes.

## Files modified

- `application/single_app/functions_orchestration_checkpoints.py`: the contract, the holdings and
  the comparison. Step fingerprints of a new run leave memory out, and hold the definition of the
  agent or action the step names.
- `application/single_app/functions_orchestration_recovery.py`,
  `functions_orchestration_continuation.py`, `functions_orchestration_execution.py`: call it.
- `application/single_app/functions_orchestration_failures.py`: the three new codes.
- `application/single_app/functions_orchestration_attempt_follow.py`: an attempt refused for one of
  them ends.
- `application/single_app/functions_orchestration_executor.py`: `RunContext` carries the contract its
  run is bound by.
- `application/v2_ui/src/lib/orchestrationController.ts`,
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
| An agent no step names is added, edited or removed | The run ends | It goes on |
| An agent a step names is edited | Ends, "Saved step inputs changed" | Ends, and says an agent changed |
| An agent a step names is removed | Ends, "The original context or access changed" | Ends, and says an agent changed |
| A policy setting is saved | Ends, "Saved step inputs changed" | Ends, and says the settings changed |

The scenarios above were run on 1.0.419 and on this version. On 1.0.419 every one of them failed.

Tests:

- `functional_tests/test_orchestration_waiting_run_holdings.py`: the rule, both registry checks,
  scheduler passes, retries, refusals and the upgrade.
- `functional_tests/test_v2_orchestration_refused_retry_reason.mjs`: what the page shows.
- `test_orchestration_server_continuation.py`, `test_orchestration_settings_runtime_state_binding.py`,
  `test_orchestration_handoff_file_fingerprints.py` and `test_orchestration_relational_results.py`
  hold the earlier contract to its recorded values.
