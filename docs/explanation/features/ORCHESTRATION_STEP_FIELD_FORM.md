# A Form Before a Step That Needs Something Only You Can Give

## Overview

"Prepare the review meeting and the summary email for my approval" asks for two things that go to
other people, and may name nobody and no time. Before this version the plan left the email and the
invite out, and the reply held placeholders such as "Date: to be confirmed". A step that did run
could have its model fill a recipient or a time nobody had given.

A plan now states where each such value comes from. What nobody gave is asked for in one form,
shown beside the prepared content, before the step runs. The email or invite is then made with
those values and no others.

Implemented in version: **1.0.268** (`VERSION` in `application/single_app/config.py`).

Dependencies: V2 chat, orchestration with the dependency executor, and a Microsoft 365 email or
calendar action that can send mail or create invites.

Related:
[Guided user input](GUIDED_USER_INPUT.md),
[Actions in plans](CHAT_ORCHESTRATION_ACTIONS.md),
[The wait on a person](../fixes/WAITING_ON_PERSON_STATE_FIX.md).

## What happens

```mermaid
flowchart TD
    A[The plan states each field's origin] --> B{Does a step state ask?}
    B -- No --> G
    B -- Yes --> C[The steps that prepare the content run first]
    C --> D{Can somebody answer this run?}
    D -- "No: a workflow run, or a page that shows no form" --> N
    D -- Yes --> E[One form for every missing field, beside the drafts]
    E -- Answered --> G[The step runs with the stated values]
    E -- Continue without --> N[The email or invite is not made]
    E -- "Not answered within 24 hours" --> N
    E -- Stop --> S[The run is stopped and the form withdrawn]
    G --> H{Does the call match what was stated?}
    H -- No --> I[The call is refused and told why] --> G
    H -- Yes --> J[The item is made under the action's own delivery mode]
    J --> R[The reply]
    N --> R2[The reply holds the content and says why nothing was made]
```

1. **The fields are named once.** `PERSON_FIELDS` in `functions_orchestration_person_fields.py`
   lists them for the two functions that reach other people.

   | Function | Needed, may be asked for | Only when the request states it, never asked for |
   | --- | --- | --- |
   | `send_mail` | `to_recipients` | `cc_recipients`, `bcc_recipients` |
   | `create_calendar_invite` | `start_datetime`, `end_datetime` | `timezone`, `attendee_emails`, `include_group_members`, `group_id` |

2. **A plan step states each field's origin** in `person_fields`.

   | Origin | Meaning |
   | --- | --- |
   | `request` | The person's message gives the value. |
   | `answer` | An earlier answer in this turn gives it. |
   | `found` | This step takes it from the directory, or from the records of an input it names. |
   | `ask` | Nobody has given it. |

   `found` is accepted only when the action holds the item on an approval card (`draft_manual`),
   because only there does the person see the address before anything goes out. With `auto_send` or
   `draft_delayed`, the address must come from the request or from a form.

3. **A plan that leaves a field out is told once.** The planner gets every missing field in one
   finding. If its next plan still leaves one out, the plan stands, and the field is asked for.
   These rules never end a turn.

4. **The server writes the form.** No model writes it. The run raises one form at its first asking
   step, for every asking step of the plan. Asking steps run after the steps that do not ask, so
   the content exists by then. The form lists the finished results the items are to carry, and each
   opens through the route that serves a reply's completed results, with the same access and content
   checks.

5. **The write is held to what was stated.** Before each call that sends or creates, the typed
   arguments are compared with the stated values. An address from the directory or a named input is
   accepted only if that source returned it in this run as a typed value. No text is searched for
   something that looks like an address. A refused call is returned to the step's model with the
   field and the reason.

## Outcomes

| Outcome | When | What the person gets |
| --- | --- | --- |
| Answered | The form is submitted | The email or invite, made with those values |
| Continued without | **Continue without** is chosen, or a field was left out | The content in the reply, no card, and the reason |
| Expired | Nobody answered within 24 hours | The same as continued without, with that reason |
| Nobody to ask | A workflow's run, or a page that cannot show a form | The same, at once. No form is raised |

Approval is unchanged. In `draft_manual` the prepared item waits on its card, and answering the form
sends nothing. In the two automatic modes the form says that submitting it lets the item go out
without a card.

**Expiry.** One function settles and completes an expired form, whoever calls it. When nothing
that is left needs the person's session, the scheduler calls it. Otherwise the run stays waiting,
does not time out, and is completed when the person next opens the conversation. The run's existing
claim lets only one of them do it. What was asked is kept on the run, so this works after the
question record is deleted.

**While the form waits** the run holds no worker, lease or concurrency slot. A new message starts a
new turn as usual. The form can still be answered, and its reply is added when it completes. **Stop**
ends the run and withdraws the form.

## Limits on asking

- One form for each step, and two server-written forms in a turn, counted in the turn's ledger.
- A field that was asked for is not asked for again in the turn, answered or not.
- A second form can only carry a need that could not have been known at the first. Everything a plan
  states could have been, so it is refused there, and the reply says why the item was not made.

## Configuration

There is no new setting. Plans saved before 1.0.268, and workflows that replay them, carry no
`person_fields_version` and run as they did. Every plan made from 1.0.268 on carries it.

## File structure

| File | Part |
| --- | --- |
| `functions_orchestration_person_fields.py` | The fields, the plan rules, the form's text, the typed comparison and the reasons |
| `functions_orchestration_field_requests.py` | The run's forms: raising, settling, limits, expiry |
| `functions_user_input.py`, `route_backend_user_input.py` | The question record, and answers checked by field type |
| `functions_orchestration_executor.py`, `functions_orchestration_adapters.py` | Asking steps last, the wait, the gate, the result of an item not made |
| `functions_orchestration_operations.py`, `functions_orchestration_actions.py` | The check before each write |
| `action_credential_deadline.py`, `functions_orchestration_scheduler.py` | No time limit while a form waits, and when the scheduler looks again |
| `functions_person_wait.py` | The third choice, `continue_without` |
| `UserInputCards.tsx`, `ElicitationCard.tsx`, `CompletedResults.tsx` | The form, its date and time fields, and the drafts |

The question record gains `form: step_fields`, `about` (the drafts) and `choices`. An agent's own
question has none of them and behaves as before. The routes are the existing ones.

## What it does not cover

- **A value the plan says the request gave is not checked against the message.** The plan shows
  it, and an approval card shows it again.
- **Only the two functions above.** Another action's made-up value cannot be told from one it worked
  out, so general actions are not held.
- **An agent that works as a step and writes its own email or invite is not held.**
- **Several people found.** When a directory search returns several people, the card shows who was
  chosen. The person is not asked which one.
- **A need found during a step.** A step cannot raise this form once it is running.
- **A step none of whose items can be made does none of its other work**, and says what was not made.
- **More than twelve missing fields.** The form takes whole emails and invites up to twelve fields.
  The rest are not made, and the reply says so.
- **The drafts beside the form** are the results its steps read directly.
- **A removed run.** If the conversation, or its run, is deleted before the form is answered, there
  is nothing left to complete.

## Testing and validation

| Test | What it covers |
| --- | --- |
| `functional_tests/test_orchestration_person_fields.py` | The plan rules through the production planning loop, on the shape of two saved turns |
| `functional_tests/test_orchestration_step_field_form.py` | Raising, answering, continuing without, expiry, the claim race, Stop, a new message, a workflow's run, plans saved earlier, a retry |
| `functional_tests/test_orchestration_operation_runtime.py` | The check before a write in the three delivery modes |
| `functional_tests/test_guided_user_input_routes.py` | A refused value explained in the server's words |
| `ui_tests/test_v2_orchestration_step_field_form.py` | The form and its drafts render while the page polls, with no reload, and the answer posts |

The two saved turns ended as one writing step, with no email or invite planned. They show that a
plan naming an item without its fields is told of all of them, and that a plan stating `ask`
stands. Saved data cannot show a form being raised and answered, or the planner choosing to plan
the items and state `ask`. Those need a new run with a model.
