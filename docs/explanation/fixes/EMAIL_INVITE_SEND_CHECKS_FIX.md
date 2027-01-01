# One Check for Every Route That Sends Email or Invites Fix

## Issue

An email or invite that goes out without a card (`auto_send` or `draft_delayed`) must match what the
person gave. Three routes did not hold to that:

- **A second email with a new subject.** A step could send another email to a person the user had
  given for the first one, by changing the subject. Action steps with planned emails refused it from
  1.0.268; agent steps, and emails no plan foresaw, did not.
- **Agent steps.** A local agent's step was held only to the person's words, not to planned items,
  and its invites' times and group members were not checked at all.
- **Automatic invites.** Dates and times were used as the plan read them from the request, and an
  invite to a group's members added every member inside the plugin, where nothing saw them.
- **Remote agents.** A Foundry agent's emails and invites are made on its own service. Nothing said so.

**Version:** fixed in 1.0.325.

## Root cause

| Gap | Where |
| --- | --- |
| Agent steps had their own gate (`WrittenAddressGate`): people fields only, an address counted for any number of emails, and no record of what was made | `functions_orchestration_person_fields.py`, `functions_orchestration_adapters.py` |
| An unplanned email that was made still covered a later, different call with the same recipient | `PersonFieldGate.check` and `open_points` |
| A start and end stated as `request` were checked for their type only | `settle_person_fields` |
| `include_group_members` was held to the plan's flag, and the members were added after the check | `msgraph_plugin.py` `_resolve_group_attendees` |
| A remote agent step's result carried nothing about its effects | `run_agent_invoke` |

## What changed

One rule for every route: an email or invite that goes out without a card is made only for an item
the person's own facts cover, and each item is made once. The behaviour is described in
[One check for every route](../features/ORCHESTRATION_STEP_FIELD_FORM.md#one-check-for-every-route).

| File | Change |
| --- | --- |
| `functions_orchestration_person_fields.py` | `WrittenAddressGate` removed. `PersonFieldGate` holds agent steps too. A made item, planned or not, covers no second call in automatic modes. Invite times to others are asked for with the plan's reading filled in (`proposed`). A group's members are a form point (`_group_point`) and the call is made with the chosen people (`call_parameters`). New reasons `group_members_unreadable` and `group_too_large`. `agent_may_send`, `agent_send_entry`, `step_functions` for agent steps. An empty optional people field answered is nobody. The remote statement and its reply note |
| `functions_orchestration_call_requests.py` | One path in `check_person_fields`; the group reader and the changed call; the plugin's own mode wins over a card mode |
| `functions_orchestration_adapters.py` | A local agent's operate step builds `PersonFieldGate` from its plan's items and its actions' real modes, and is told its items. A remote agent's operate step carries `effects_not_checked` |
| `functions_orchestration_m365.py` | `agent_operation_capabilities`: an agent's Microsoft 365 operations and modes, as its operate step would load them |
| `functions_orchestration_registry.py` | `may_send` on local agents that load actions, in the planner's projection |
| `functions_orchestration_schema.py`, `functions_orchestration_planner.py` | `person_fields` on `agent_invoke` steps; the instructions for them |
| `functions_orchestration_operations.py`, `functions_m365_operations.py` | The journal makes the call the gate changed |
| `functions_orchestration_executor.py`, `functions_orchestration_execution.py` | The statement kept on the step record and said in the reply; the person's-words plumbing removed |
| `functions_orchestration_field_requests.py` | `run_person_words` removed |
| `semantic_kernel_plugins/msgraph_plugin.py` | `group_member_choices`: the same group and access check as the invite, as a list to choose from |

Agent catalog records, whose digest a waiting run is held to, are not changed: `may_send` is added only
to what the planner is shown, and an agent's modes are read when its step runs. An agent step's
operation fingerprint does not include its items, so runs waiting across the upgrade continue.

## Validation

| Test | What it shows |
| --- | --- |
| `functional_tests/test_orchestration_field_request_at_call.py` | A local agent held to its plan's items; a second email to the same person in both automatic modes, on action and agent steps; a card unchanged; a group invite's members chosen; an unreadable or too large group |
| `functional_tests/test_orchestration_person_fields.py` | Times confirmed only where an invite goes to others without a card; the form's filled-in value; a planner cannot write it; agent steps' items and modes |
| `functional_tests/test_orchestration_catalog_auto_execution.py` | A remote agent's operate step says it was not checked; a local agent's step is told its items |
| The planner golden fixtures | Recaptured: the person-field instructions where agent steps are offered |

**Before and after, on run 25's second-email case.** The scrubbed shape of the saved case (a form gives
Bob for "For Bob", then the step writes "Also for Bob" to Bob) was run on the code before and after:

| Step | Mode | Before | After |
| --- | --- | --- | --- |
| Local agent | `auto_send`, `draft_delayed` | Both emails sent | "For Bob" sent; "Also for Bob" not made, and the reply says why |
| Action, no planned item | `auto_send`, `draft_delayed` | Both emails sent | "For Bob" sent; "Also for Bob" not made, and the reply says why |

No real email or invite was sent: every test uses the harness's stub transport.

## Limits

- A remote agent's sends cannot be checked here; the reply says so.
- Plain chat outside orchestration is not covered (tracked separately).
- A group of more than 40 members cannot be listed in one form, so such an invite is not made without
  a card.
