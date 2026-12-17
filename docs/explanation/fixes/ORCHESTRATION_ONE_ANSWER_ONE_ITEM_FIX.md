# One Answer, One Email or Invite Fix

## Issue

A plan can make several emails or invites, and the person can be asked who one of them is for. The
answer could also be used for another one. If the first email's recipient was given and the second
one's was not, the second could be sent to the first one's address. With an action that sends without
review, nobody would have seen it first.

**Version:** fixed in 1.0.269. It corrects 1.0.268, which introduced the form.

## Root cause

An answer was saved with the function, the field and an item number. Three places did not use which
item it was for, and a fourth took it as given for every item:

| Place | What it did |
| --- | --- |
| Checking and settling a plan (`recorded_answer`) | Compared the function and the field only. A second email that said "answer" got the first one's address, with or without a stated value |
| Holding a call to the plan (`PersonFieldGate.check`) | Accepted a call that matched any stated email. Two emails could swap addresses, and one planned email could be made twice |
| Filling in a call | New in 1.0.269 and corrected before release |
| Checking an address stated as given by the request (`PersonWords`) | Counted a form's answer as something the person wrote for any email. A second email that said "request" got the first one's address, also in the automatic modes. A changed plan carried it on as already checked |

The item number could not solve it. A turn that is planned again may number its emails differently, or
put them in two steps.

## What changed

An email or invite is identified by its exact subject, which the plan, the form, the saved answer and
the call all carry. A form's answer stands only for the item it was asked for, whichever origin the plan
states. What the person typed still counts for every item. The rules are in
[Which email or invite is meant](../features/ORCHESTRATION_STEP_FIELD_FORM.md#which-email-or-invite-is-meant).

| File | Change |
| --- | --- |
| `functions_orchestration_person_fields.py` | `subject` on each entry, `item_identities` across a plan's steps, answers held to their item under every origin, the finding `address_is_a_form_answer_not_given_for_this_item`, each call held to its own item, and an item made once where nobody reviews it |
| `functions_orchestration_schema.py` | The finding `person_items_not_told_apart`, and corrections that say whether nobody gave an address or a form gave it for another item |
| `functions_orchestration_planner.py` | Finished steps count when subjects are compared. Everything a plan leaves open about these fields is told once: a plan repeated unchanged now stands at once, where each further rule used to cost another planner call. A form's answer is no longer among the person's words for every item |
| `functions_orchestration_plan_editing.py` | A changed plan does not carry on an address that only a form gave |
| `functions_orchestration_field_requests.py` | Answers are returned with their subject |
| `functions_orchestration_call_requests.py` | A step that starts again knows its planned email by subject |

There is no new setting and no change to saved data. Plans saved by 1.0.268 have no subjects. Their
calls are matched by the stated values, and nothing is filled in where several items could be meant. A
plan that 1.0.268 accepted runs as it was accepted, also when it is retried or restored. Such an address
is found only when the plan is changed.

## Validation

| Case | 1.0.268 | 1.0.269 |
| --- | --- | --- |
| Planned again with two emails and one answer: same numbers, swapped numbers, or two steps | The second email gets the first one's address | The second email is asked for, or not made with the reason |
| The same, with the second email stating the first one's answer as given by the request | The second email gets the first one's address | The second email is asked for, or not made with the reason |
| The person also typed that address | Both emails may use it | Both emails may use it |
| Two planned emails given each other's addresses | Both accepted | Both refused, and the model is told each one's values |
| One planned email, then a second with another subject, sent without review | Both sent | One sent. The reply names the other |
| The same update to two people separately | Both sent | Both sent, once each |
| A saved plan with two emails and no subjects, run again | Both sent | Both sent, once each |

The tests are in `test_orchestration_person_fields.py`, `test_orchestration_field_request_at_call.py`
and `test_orchestration_step_field_form.py`. The first row's six tests fail on the 1.0.268 code.
The second row's twelve fail without the change to the check on `request`.
A turn planned again where two steps share the answered subject fills in neither.

An agent's step has no planned emails, so a second email with a changed subject is still possible there.
