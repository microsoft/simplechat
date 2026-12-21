# A Form for What Only You Can Give, Before a Step or at a Call

## Overview

"Prepare the review meeting and the summary email for my approval" asks for two things that go to
other people, and may name nobody and no time. Before this version the plan left the email and the
invite out, and the reply held placeholders such as "Date: to be confirmed". A step that did run
could have its model fill a recipient or a time nobody had given.

A plan now states where each such value comes from. What nobody gave is asked for in one form,
shown beside the prepared content, before the step runs. The email or invite is then made with
those values and no others.

From **1.0.269** a step that is already running can stop at a call and ask the same way. See
[A form at a call](#a-form-at-a-call).

From **1.0.325** the same check covers every route that sends: a local agent's step states its
emails and invites as an action step does, an invite that goes to other people without a card has
its times confirmed and its group's members chosen in the form, and a remote agent's step says that
what it did was not checked. See [One check for every route](#one-check-for-every-route).

Implemented in version: **1.0.268**, the form at a call in **1.0.269**, and one check for every
route in **1.0.325** (`VERSION` in `application/single_app/config.py`).

Dependencies: V2 chat, orchestration with the dependency executor, and a Microsoft 365 email or
calendar action that can send mail or create invites.

Related:
[Items for approval](ORCHESTRATION_DELIVERABLES.md#items-for-approval),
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
    G --> H{Does the call match its own email or invite?}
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
   | `left_out` | Written by the server: a person the plan named whose address nobody gave. |

   `found` is accepted only when the action holds the item on an approval card (`draft_manual`),
   because only there does the person see the address before anything goes out. With `auto_send` or
   `draft_delayed`, the address must come from the request or from a form, and the server checks
   that it does (see [Items nobody reviews](#items-nobody-reviews)).

3. **A plan that leaves a field out is told once.** The planner gets every missing field in one
   finding. If its next plan still leaves one out, the plan stands, and the field is asked for.
   These rules never end a turn.

4. **The server writes the form.** No model writes it. The run raises one form at its first asking
   step, for every asking step of the plan. Asking steps run after the steps that do not ask, so
   the content exists by then. The form lists the finished results the items are to carry, and each
   opens through the route that serves a reply's completed results, with the same access and content
   checks.

5. **The write is held to what was stated for its own item.** Before each call that sends or creates,
   the typed arguments are compared with the values stated for that email or invite (see
   [Which email or invite is meant](#which-email-or-invite-is-meant)). An address from the directory or a named input is
   accepted only if that source returned it in this run as a typed value. No text is searched for
   something that may be an address. A refused call is returned to the step's model with the
   field and the reason.

## Which email or invite is meant

From 1.0.269 an email or invite is known by its **exact subject**. Each entry in `person_fields`
carries it, and so do the form, the saved answer and the call that sends. Subjects are compared
whole, after outer spaces are removed. Upper and lower case count, and similar is not the same. The
item's number only tells items apart inside one plan, because a new plan may number or split them
differently.

```mermaid
flowchart TD
    A[A call to send or create] --> B{How many items of this function does the step have?}
    B -- One --> F{Was it already made?}
    B -- Several --> C{Does exactly one have the call's subject?}
    C -- Yes --> F
    C -- "No: the subject is shared, or the plan has none" --> D{Is there exactly one unmade item with the call's values?}
    D -- Yes --> E
    D -- No --> X[The call is refused and told the items]
    F -- "Yes, and nobody reviews it" --> Y[The extra one is refused, and the reply says so]
    F -- "No, or it waits on a card" --> E{Are the values this item's own?}
    E -- Yes --> G[The item is made]
    E -- No --> X2[The call is refused and told the values]
```

**When the plan states where a value comes from:**

- `answer` stands only for the item with the subject the answer was given for. For another item it
  goes back to the planner. If it stays, that field is asked for if a form is still allowed. Otherwise
  the item is not made, and the reply says why.
- `request` does not change that. An address the person gave only in a form stands for the item that
  form asked about, whichever origin the plan states. For another item it goes back to the planner as
  `address_is_a_form_answer_not_given_for_this_item`. With `draft_manual` the address stays, marked as
  one only the card shows.
- An address the person also typed, in a message or the plan editor, can be used for every item. So can
  an answer to one of the planner's own questions, which names no item. The server never fills it in.
- An answer saved without a subject is used only if its form asked about one item of the function and
  the plan has only one.

**When two items share a subject.** The same update to two people, sent separately, is fine: each call
is matched by its stated recipient. But if one of them has a value that is asked for, answered or
looked up, the server has to know which one it belongs to. The planner is then told once to give them
different subjects. If it does not, nothing is filled in for either. Plans saved by 1.0.268 have no
subjects and follow the same rule.

**One planned item is made once.** With `auto_send` and `draft_delayed`, a second, different call is
refused, whatever its subject, and the reply names the extra one that was not made. With
`draft_manual` it is allowed, because the person sees its card. The same call made again is answered
from the step's record and sends nothing. A call that failed before anything was sent does not count.

## Items nobody reviews

With `auto_send` and `draft_delayed` the item goes out without a card, so nobody sees a wrong
address in time. There, an address the plan states as `request` stands only if it appears in
something the person wrote, or in a form's answer for that same item:

| Counts as the person's words | Does not count |
| --- | --- |
| This turn's message, as it was typed | The request as the resolver rewrote it |
| Their earlier messages that the planner was given | An assistant's reply, or a message a workflow, an action or a conversation handoff saved |
| Their answers to the planner's questions in this turn | Documents, memory, web pages and tool results |
| Their answer in a form, for the item it asked about | That answer, for any other item |
| What they typed in the plan editor | The planner's replies there |
| For a workflow's run, the task's saved instructions | An earlier task's output, or any line the server added |

```mermaid
flowchart TD
    A[The plan states an address as given by the request] --> B{Does the action show a card?}
    B -- "Yes, draft_manual" --> C[It stands. The person sees it on the card]
    B -- "No, auto_send or draft_delayed" --> D{Did the person write that address, or give it in a form for this item?}
    D -- Yes --> E[It stands]
    D -- No --> F[The planner is told once]
    F --> G{Which field?}
    G -- The recipient --> H[It is asked for in the form]
    G -- "Copied, blind-copied or invited" --> I[That person is left out, and the reply says so]
```

The whole address is compared, without regard to case. `ann@x.com` is not found in `joann@x.com` or
in `ann@x.com.au`. Where it cannot be told, the address does not stand. `self`, the signed-in
person, always stands.

The note about a person who was left out is written by the server from the plan that ran. It is in
the reply whether the planner kept naming the person or dropped them after it was told, and also
when the step failed after its call. A changed plan keeps the note of the plan it was made from.

**Changing a plan.** What the person types in the editor is their own text and counts. The planner's
changes are held to the same rule. Turning a step on or off cannot add an address. An address the
plan being changed already held as given was compared when that plan was made. One that a form gave is
not carried over this way: it still stands only for its own item.

**A changed delivery setting.** An address that was accepted only because a card would show it is
marked. If the action no longer shows a card when the plan runs, the item is not made, and the reply
says why. From **1.0.270** the same holds for every email and invite the plan promised for approval,
whoever gave the address: the user asked to see it first.

## A form at a call

A plan cannot foresee everything. A step may look somebody up and find three people, or reach a call
that needs something nobody stated. From **1.0.269** the step stops at that call, the same form is
shown, and the step goes on from the same call with the answer. The step does not start again, and
its model does not retype the answer.

```mermaid
flowchart TD
    A[A running step makes a call] --> B{Does it lack something only the person can give?}
    B -- No --> M[The call is made]
    B -- Yes --> C{Has the step made a call that can write?}
    C -- "Yes, or it cannot be told" --> N[The item is not made, and the reply says why]
    C -- No --> D{Can somebody answer, and is the turn within its limit?}
    D -- No --> N
    D -- Yes --> E[The form is shown and the step waits at its call]
    E -- Answered --> F[The answer is put into a copy of that call] --> M
    E -- "Continue without, or 24 hours pass" --> N
    E -- Stop --> S[The run is stopped and the form withdrawn]
```

**What raises it**

| What happens at the call | What the step does |
| --- | --- |
| An email or invite lacks a needed field, or uses a value nobody gave | Asks for that field |
| The directory returned several people who may be the one meant | Asks which one, and lists them. It never chooses |
| A required argument is missing for the first time | Tells the model, as before |
| The same argument is missing from the same function again, and it is a needed field of an email or invite | Asks for it |
| The same argument is missing again, and it is anything else | Tells the model which argument, and which function it can ask with. Nobody is asked for an internal id the model dropped |
| The model asks, naming a function and its parameter | Asks for that parameter, using its own definition |

The model asks by naming a function, a parameter, and in a few words which email, invite or action it
is for. The server writes the form. An email's or invite's optional fields, and any parameter defined as a password, are not
asked for.

**One answer, one item.** The form says which email, invite or action it is for, by its subject or by
the name the model gave it. The answer is put into that one call and into no other. A step may go on
to write a second email. It must carry its own recipient.

| The second email | What happens |
| --- | --- |
| Has no recipient, or one nobody gave | It is not made, and the reply names it and says why. The first address is not offered for it |
| Is written to the address the person gave | With a card, it is made. From 1.0.325, in `auto_send` and `draft_delayed` it is an email of its own: it is asked for, or after a change not made |
| Comes in the same model reply as the first | The same as above |

The call that was asked about is known by its place in the step's conversation with its model. If the
step has to start again, there is no such place. Then it is the call with the planned item's own
subject. Where the plan had no such item, it is only a call written exactly as that one was, argument
for argument. Either takes the answer once. Any other call is left as it is.

When the model asked for a value itself, it is given the answer with the name it used, and writes it
into its own call.

If a step has two planned emails, the call's subject says which one is meant. Two without subjects
that each look somebody up are told apart by whose search returned the address. If that cannot be
told, the call is refused and nothing is asked.

**Choosing a person.** The form lists up to 25 people the directory returned, with their job titles
where it gives them, and takes another address instead. Nothing is selected in advance. If the step
searched for only part of the name, it first searches again for the whole name.

**With `auto_send` and `draft_delayed`** the rule in [Items nobody reviews](#items-nobody-reviews)
holds at a call too. A person found in the directory is used only after they are picked or entered
in the form, even when the directory returned one match.

**An agent that works as a step.** From 1.0.325 a local agent's step is held exactly as an action
step is: its plan states the emails and invites the agent is to make, and each call must be one of
them. An email or invite the plan did not state is asked for at its call. The form offers the people
the call named and lets the person choose or enter others; nobody the call named is used unless they
are chosen. See [One check for every route](#one-check-for-every-route).

From 1.0.269 to 1.0.325 an agent's step was held to the person's words instead: an address had to be
one the person wrote, and a copied person nobody gave was left off.

**What is kept while the form waits.** The step's conversation with its model is kept under the same
protection as one that waits for a sign-in. With it are kept which calls were made and whether each
can write, which addresses the directory returned, and which arguments were missing. If that record
is missing or cannot be read when the step goes on, the step is treated as one that may have written,
and raises no further form.

**Where the check sits.** The call is checked after it is recorded as the one to go on from, and
before the operation journal claims it. A call that waits therefore leaves no claim behind. The
answer is not part of the step's plan or its fingerprint.

## Outcomes

| Outcome | When | What the person gets |
| --- | --- | --- |
| Answered | The form is submitted | The email or invite, made with those values |
| Continued without | **Continue without** is chosen, or a field was left out | The content in the reply, no card, and the reason |
| Expired | Nobody answered within 24 hours | The same as continued without, with that reason |
| Nobody to ask | A workflow's run, or a page that cannot show a form | The same, at once. No form is raised |
| After a change | The step had made a call that can write, or one that does not say (from 1.0.269) | The same, at once. What was already made stays made |

Once the form is answered or continued without, and its run is being worked on again, the form's
card leaves the screen and the run's card shows the step running (from 1.0.314,
[fix](../fixes/ANSWERED_FORM_RUN_STATE_FIX.md)).

Approval is unchanged. In `draft_manual` the prepared item waits on its card, and answering the form
sends nothing. In the two automatic modes the form says that submitting it lets the item go out
without a card.

**Expiry.** One function settles and completes an expired form, whoever calls it. When nothing
that is left needs the person's session, the scheduler calls it. Otherwise the run stays waiting,
does not time out, and is completed when the person next opens the conversation. The run's existing
claim lets only one of them do it. What was asked is kept on the run, so this works after the
question record is deleted. A step that waits at a call needs the person's session to go on, so its
expired form is settled when the person next opens the conversation.

**When the scheduler looks again.** The pause saves it in `scheduler_not_before`, and the scheduler's
query skips the run until then: the form's end, or never when what is left needs the session. From
1.0.324 a run that also waits on an agent's own question or on credentials is skipped until its
deadline, because a form's end does not free it
([ORCHESTRATION_SCHEDULER_PERSON_WAITS_FIX.md](../fixes/ORCHESTRATION_SCHEDULER_PERSON_WAITS_FIX.md)).

**While the form waits** the run holds no worker, lease or concurrency slot. A new message starts a
new turn as usual. The form can still be answered, and its reply is added when it completes. **Stop**
ends the run and withdraws the form.

## Limits on asking

- One form for each step, and two server-written forms in a turn, counted in the turn's ledger.
- A field that was asked for is not asked for again in the turn, answered or not.
- A plan raises one form. The second of the turn can only carry a need that could not have been known
  at the first, such as one found at a call. The two count together.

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
| `functions_orchestration_call_requests.py` | One running step's side of a form at a call: when it may ask, missing arguments, what is kept (1.0.269) |
| `functions_orchestration_step_kernel.py` | Puts the answer into a copy of the paused call (1.0.269) |
| `semantic_kernel_plugins/person_request_plugin.py` | The function an action step's model asks with (1.0.269) |
| `functions_action_credential_continuation.py`, `agent_delegation_runtime.py` | The saved thread, and the order of the filters (1.0.269) |
| `semantic_kernel_plugins/openapi_plugin.py`, `mcp_plugin.py` | Which parameters a saved definition requires (1.0.269) |
| `functions_orchestration_adapters.py`, `functions_orchestration_m365.py` | A local agent's step built on the plan's items and its actions' real modes; a remote agent's step marked not checked (1.0.325) |
| `functions_orchestration_registry.py`, `functions_orchestration_schema.py`, `functions_orchestration_planner.py` | `may_send` on agents the planner sees, and `person_fields` on agent steps (1.0.325) |
| `semantic_kernel_plugins/msgraph_plugin.py` | `group_member_choices`: a group's members, after the same access check an invite makes (1.0.325) |
| `action_credential_deadline.py`, `functions_orchestration_scheduler.py` | No time limit while a form waits, and when the scheduler looks again |
| `functions_person_wait.py` | The third choice, `continue_without` |
| `UserInputCards.tsx`, `ElicitationCard.tsx`, `CompletedResults.tsx` | The form, its date and time fields, and the drafts |

The question record gains `form: step_fields`, `about` (the drafts) and `choices`. An agent's own
question has none of them and behaves as before. The routes are the existing ones.

## One check for every route

From **1.0.325** one rule holds wherever an email or invite goes out without a card: it is made only
for an item the person's own facts cover, and each item is made once.

| Route | How it is checked |
| --- | --- |
| Action step | The plan states each email and invite. Each call is held to one of them (from 1.0.268) |
| Local agent step | The same. The planner sees which agents can send (`may_send`) and states their items. An email or invite it did not state is asked for at its call |
| Remote agent step (Foundry) | Its tools run on its own service, where this app sees nothing. Its step and the reply say that what it sent or changed was not checked |
| Workflow | It runs as an orchestration run, so the rows above apply. Nobody can answer a form, so an item that needs one is not made |
| Plain chat, outside orchestration | Not covered here; see the limits below |

```mermaid
flowchart TD
    A[A step is to send an email or create an invite] --> B{Which kind of step?}
    B -- "Remote agent (Foundry)" --> R[It acts on its own service. The reply says it was not checked]
    B -- "Action step, or local agent step" --> C{Does a card show it first?}
    C -- "Yes, draft_manual" --> K[The card shows it. Nothing else is asked]
    C -- "No, auto_send or draft_delayed" --> D{Is it an item the plan stated, not yet made?}
    D -- No --> F[It is an item of its own: asked for, or after a change not made]
    D -- Yes --> E{Does it invite others, or a group?}
    E -- "Yes" --> G[The form confirms its times and lists the group's members to choose from]
    E -- No --> H[It is made with the stated values]
    G --> H
```

**A second email is an email of its own.** In `auto_send` and `draft_delayed` an email that was made
does not cover another one, even to the same person: a second email with a new subject is asked for
by itself. Once the step has made a change it cannot ask, so the second email is not made and the
reply says so. With `draft_manual` the card shows it, and nothing changes.

**An invite's dates and times.** Where an invite goes to other people without a card, a start or end
the plan read from the request is asked for, filled in with what the plan read. The person checks it
and sends the form. An invite on the person's own calendar only, and any invite with a card, keeps
the plan's times.

**A group's members.** An invite that adds a group's members without a card no longer adds them
unseen. The form lists the group's members (up to 40) and the person chooses who the invite goes
to; the invite is then made with those people and without the group. If the members cannot be read
for the person, or there are more than one form can list, the invite is not made and the reply says
why. With a card nothing changes: the card shows the attendees.

**An agent's actions decide its modes.** An agent may load several actions. At plan time an agent
that loads actions is treated as one whose items go out without a card. When the step runs, the
modes its actions really have are read; where one function is offered in several modes, the one
without a card is the one used.

## What it does not cover

- **With an approval card, an address the plan says the request gave is not checked against the
  person's words.** The card shows it before anything is sent.
- **Without a card, the time zone is used as the plan states it.** From 1.0.325 the start and end of
  an invite to other people are confirmed in the form and a group's members are chosen there; the
  time zone is not asked for. An invite's group is the one the plan states, else the action's own,
  the workflow's or the active group. The person must be a member of it.
- **Pasted text counts as written.** An address inside an email or a page the person pasted into
  their message is in their message. So is one in a workflow's saved instructions, whoever wrote them.
- **A saved prompt does not count**, unless its text is in the message. Its addresses are asked for.
- **Only the two functions above.** Another action's made-up value cannot be told from one it worked
  out, so general actions are not held.
- **No form after a change.** Once a step has made a call that can write, it cannot stop to ask. What
  it then lacks is not made, and the reply says so. A second email in the same step is an example.
- **A plan accepted by 1.0.268 runs as it was accepted**, also when it is retried or restored in the
  editor. An address that version took from another email's answer is found when the plan is changed.
- **A plan made before 1.0.325** states no emails for its agent steps. Each email or invite such a
  step makes is asked for at its call, as one the plan did not foresee.
- **Two emails with the same subject and the same stated values** in one step cannot be told apart, so
  neither is made.
- **An action other than an email or invite is not tied to its answer.** Its model writes the value into
  the call. If one ticket's value was given and another's was not, the app cannot tell when the model
  uses the first value for the second ticket.
- **Two emails with the same subject and text.** If one is refused and the model then sends the same
  text to somebody else, that is taken as the corrected email, and the refusal is not reported.
- **Actions that do not list what only reads.** Their calls count as able to write, so a step that
  uses one can ask only before its first call. See
  [What states that a call only reads](CHAT_ORCHESTRATION_ACTIONS.md#what-a-continued-or-retried-step-may-call).
- **Remote agents, such as Foundry agents.** Their own emails and invites are made outside this app.
  They cannot be seen, checked or held here, and no form is raised for them. From 1.0.325 the step
  and the reply say so.
- **Plain chat outside orchestration.** An action used directly in chat, with `auto_send` or
  `draft_delayed`, is not checked against what the person gave.
- **A group of more than 40 members** cannot be listed in one form, so an invite to it without a card
  is not made.
- **Microsoft 365 sources read before a step waited at a call** are used in its result, but are not
  cited again.
- **A step none of whose items can be made does none of its other work**, and says what was not made.
- **More than twelve missing fields.** The form takes whole emails and invites up to twelve fields.
  The rest are not made, and the reply says so.
- **The drafts beside the form** are the results its steps read directly.
- **A removed run.** If the conversation, or its run, is deleted before the form is answered, there
  is nothing left to complete.

## Testing and validation

| Test | What it covers |
| --- | --- |
| `functional_tests/test_orchestration_person_fields.py` | The plan rules through the production planning loop, on the shape of two saved turns. From 1.0.269, each answer stays with its own email when a new plan keeps, swaps or splits the items, or states the answer as given by the request. From 1.0.325, an invite's times confirmed where it goes to others without a card, and agent steps' items |
| `functional_tests/test_orchestration_person_words.py` | Addresses in items nobody reviews: each source that counts or does not, whole addresses, people left out, the same cases with a card |
| `functional_tests/test_orchestration_step_field_form.py` | Raising, answering, continuing without, expiry, the claim race, Stop, a new message, a workflow's run, plans saved earlier, a retry |
| `functional_tests/test_orchestration_operation_runtime.py` | The check before a write in the three delivery modes |
| `functional_tests/test_orchestration_field_request_at_call.py` | A form at a call for an action step and a local agent: asking, going on, several matches, the automatic modes, after a write, an unreadable record, missing arguments, two emails, invites or tickets in one step, planned emails given each other's addresses, an extra email, a step that starts again, and the order of the filters (1.0.269). From 1.0.325: a local agent held to its plan's items, a second email to the same person, a group invite's members chosen in the form, an unreadable or too large group |
| `functional_tests/test_orchestration_catalog_auto_execution.py` | A remote agent's operate step says it was not checked; a local agent's step is told its planned items (1.0.325) |
| `functional_tests/test_guided_user_input_routes.py` | A refused value explained in the server's words |
| `ui_tests/test_v2_orchestration_step_field_form.py` | The form and its drafts render while the page polls, with no reload, and the answer posts. From 1.0.269, the people found are offered and only the one picked is sent. From 1.0.314, the answered form's card is not shown while its run is worked on |
| `functional_tests/test_v2_user_input_card_run_state.mjs` | What an answered form's card shows, from its run's state (1.0.314) |

The two saved turns ended as one writing step, with no email or invite planned. They show that a
plan naming an item without its fields is told of all of them, and that a plan stating `ask`
stands. Saved data cannot show a form being raised and answered, or the planner choosing to plan
the items and state `ask`. Those need a new run with a model, and so does how often a step's model asks
at a call.
