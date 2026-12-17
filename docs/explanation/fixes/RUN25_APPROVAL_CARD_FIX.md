# Run 25: An Email or Meeting Asked For Approval Gets Its Card Fix

## Issue

Two requests of run 25 asked for a review meeting and a summary email "for my approval" (TRE-15 turn 4
and OIG-10 turn 4). Both replies held the text of the email and the meeting, and neither made a card
the user could approve. Nothing in the plan or the reply said that something asked for was missing.

**Version:** fixed in 1.0.270.

## Root cause

A plan lists what the user asked to receive, and the server checks that list. The list had kinds for an
answer, a file, an image, a chart, a diagram and a workflow, and none for an email or invite that waits
for approval. So a plan could write the text in the answer, declare that answer, and be complete.

The same turns also had no recipient or time. Asking for those was added in 1.0.268 and 1.0.269
([a form for what only you can give](../features/ORCHESTRATION_STEP_FIELD_FORM.md)). This change uses
that form and adds no other way to ask.

## What changed

There is a new kind of deliverable, `approval_item`, with `item` `email` or `meeting`. The contract is in
[Items for approval](../features/ORCHESTRATION_DELIVERABLES.md#items-for-approval).

| File | Change |
| --- | --- |
| `functions_orchestration_approval_items.py` | New. The two items, which actions hold them, what a step's receipts show was made, and the delivery state with its reasons |
| `functions_action_catalog.py` | The planner is shown which function makes which item |
| `functions_orchestration_deliverables.py` | The kind, its availability, the rule for the step that makes it, the draft in the answer where it is unavailable, and the notes |
| `functions_orchestration_planner.py` | The kind in the plan contract, and the actions behind its availability |
| `functions_orchestration_execution.py`, `functions_orchestration_context.py` | The state of each item is worked out from receipts at the end of the run, also one that was stopped or ended with an error, saved, and given to the next turn |
| `functions_orchestration_operations.py`, `functions_orchestration_actions.py` | Each call is saved with the number of the plan's item it is, and a step that continues or is retried also reports the cards it made before |
| `functions_orchestration_composition.py`, `functions_claim_check.py` | The answer's check knows that this run made a card and did not send the item |
| `functions_orchestration_person_fields.py`, `functions_orchestration_adapters.py`, `functions_orchestration_executor.py` | An item promised for approval is not made by an action that stopped holding it |
| `orchestration.ts`, `orchestrationPlan.ts` | The rows in the plan panel and on the approval card |

There is no new setting. The step's private record of a call gains the number of its item. Plans saved before 1.0.270 run as they did. A plan
made by 1.0.270 that declares an approval item is refused by an older server, so a server must not be
rolled back while such a plan waits.

## Validation

| Case | Before | 1.0.270 |
| --- | --- | --- |
| Both saved requests, planned with the items declared | The kind is refused | Accepted, each item on the step whose action holds it |
| The form is answered | Cards made, nothing in the plan says they were asked for | Both read as prepared for approval |
| **Continue without** | The turn completes with the reason | The same: completed, the draft in the answer, no card, the reason said once, and the item listed as not delivered |
| One card made of two | Not reported by the plan | Neither reads as delivered. "Only 1 of the 2 planned emails are on approval cards. No card was made for "For Carol"." |
| One email made twice, the other never | Not reported | The same. Two cards for one item are one item |
| The other never made, and a further call for the first refused | Only the refused call is mentioned | The same, beside the note on the refused call, which now starts "A further email" because the first one has its card |
| Two emails with one subject | Not reported | Told apart by their recipients, and counted under the subject if one is missing |
| The step waited or was retried after making a card | Not reported | The card counts, for the same item |
| The run is stopped, or ends with an error, after the step finished | Not reported | The row says whether the card was made. If that could not be read, it says the run ended and a card already made is still the user's |
| A planned meeting ends as an email | Not reported | Not delivered: no approval card was made for it |
| An agent step is to make the card | Not reported | Returned to the planner |
| Every action sends at once or after a delay | Not reported | Unavailable: the full draft in the answer, and the reason |
| The action stops holding items after the plan was made, and the user wrote the address | Sent | Not made, with the reason |
| A request to send now | Sent under the action's own setting | The same |

The tests are in `test_orchestration_run25_approval_item.py`, on scrubbed copies of both saved requests
(`run25_person_fields.json`). `test_orchestration_operation_runtime.py` reads the items from what the
real email and calendar plugins return in each delivery mode. The rows are covered by
`test_v2_orchestration_deliverables.mjs` and `test_v2_orchestration_dependency_plans.py`.

The model is doubled in these tests. They show that a plan which declares the items is accepted, run and
reported correctly. Only a run against the deployed app shows how often the planner declares them.

Where the item is unavailable, "plan no step that sends it" is stated in the plan contract and is not a
server rule, because the same request may also ask to send another email now.
