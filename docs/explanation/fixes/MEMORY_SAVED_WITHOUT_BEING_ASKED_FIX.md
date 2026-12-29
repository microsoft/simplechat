# Memory Saved Without Being Asked Fix

Fixed in version: **1.0.425** (`application/single_app/config.py`).

## Issue

After each answer in a private conversation, one model call suggests follow-up questions and
memory changes. Some ordinary task wording, such as an instruction about how to lay out one
report, was saved as a standing memory. Nobody had asked for it, and nothing was confirmed. Each
of these memories could then shape later answers.

The same step also suggested asking for "the rest" of answers that were complete, for files that
were already attached, and for approvals that a card under the answer already offered.

## Root cause

- **Memory.** Each memory change in the model's reply carried a `requested` flag, and a change
  with that flag was written to the memory store at once. So the model's own reading of what the
  person meant was enough to make a lasting change. In a 30-case test run the flag was set eight
  times, and it was right twice.
- **Suggestions.** The step was given the first 8,000 characters of the answer, and nothing said
  that the text had been shortened. It was not told about the answer's files or cards.
- **Two readings of one switch.** The step and the save read a person's **Suggest things to
  remember** switch in two different ways, so a stored empty value was off for one and on for the
  other.

## The rule

A lasting change that starts in chat is an offer, and the person's own action makes it.
Workflows created from chat already work this way: the plan proposes a workflow, and the button
on its card creates it. Memory changes from the after-answer step now follow the same rule.

## What changed

### Memory changes are offers

- The `requested` flag is gone from the reply schema, the checks, the saved entry and both
  interfaces. No field of a reply can save, change or remove a memory.
- The step reads the memory store and never writes to it. `decide_memory_change` makes the change,
  when the person chooses **Save**, **Forget** or **Undo**.
- "Please remember that..." and "forget that..." give an offer under the answer. One press
  accepts it.
- In V2 the offer is a card, like the cards for a proposed workflow. Its heading asks the question,
  the memory stands on its own line, and **Save** or **Forget** is the filled button. The card's
  frame, heading and row of actions are one shared component (`ChatCard.tsx`) that other cards can
  use later. The card of a group's memory says that the memory is saved, or removed, for the whole group.
- In V2 the line of a saved change keeps its tick beside the text on a narrow screen. The tick used
  to stand on a row of its own.
- A change saved before this version still shows its line and can still be undone.

### The switch covers every offer

With **Suggest Memories** off, for everyone or for one person, no memory change is offered under
answers, also when the message asks for one. Memories are then managed in the user's settings.
Follow-up questions can still draw on saved memories. With follow-up questions off as well, the
model call is not made.

One function now decides whether memory changes are offered to a person, and the step and the save
both use it. Only a stored `false` turns a person's switch off, as the settings page reads it.

In V2, **Don't suggest memories** on an offer turns the switch off for that person. Its notice
says that this includes asking the chat to remember something, and where to turn it back on. It
stays open for ten seconds, with **Undo**.

### The step is told what it is looking at

The input now carries typed facts. Each is read from the function that decides what the person
sees, so the step and the reply cannot disagree:

| Field | Meaning |
| --- | --- |
| `answer.text_is_excerpt`, `answer.total_chars` | Whether the text is shortened, and the length of the whole answer |
| `files` | Each file of the answer, with its name, format and state (`ready`, `being_prepared`, `not_made`, `unavailable`), by the rule that writes the reply's own line about it. A file the reply owed and could not make is listed as `not_made` |
| `files_are_excerpt`, `total_files` | Whether the list of files is shortened (20 are shown), and how many there are |
| `open_actions` | The cards on the answer that have a button now, by each card's own rule: `workflow_proposal`, `workflow_change`, `workflow_handoff`, `m365_approval`, `form`, `sign_in`. A card that has expired or been decided is not listed |

A normal chat reply can carry one of those cards, `m365_approval`. Workflow cards come from
orchestrated plans, and a form or a sign-in ends a chat turn before it has a reply. If a card
cannot be read, the step makes no suggestions for that answer.

In normal chat the step now runs after the reply's files are made, so it can be told about them.
It reads the answer as it was before a file or a job's status was added to the reply. The answer
has already been streamed by then. If a file cannot be made, the step still runs and the answer is
kept. In a streamed reply the step comes before the last check that the reply's sources may still
be used, because it waits for a model and nothing slow may come between that check and the save.

The step still reads at most 8,000 characters of an answer. A higher limit is not safe to set for
everyone: an administrator may deploy a model with any context size, some models in the catalog
state none, and the tokens in a character depend on the answer's language. So a longer answer is
still shortened, and the step is told so and told the whole length.

## Not changed

- **The agent memory tool.** An agent that has the Fact Memory action can still save, change and
  remove memories as one of its tools, without a confirmation. So "saved only when you choose
  Save" describes the offers under answers, not every way a memory can be saved.
- **What the model chooses to offer.** The facts above let a suggestion fit the answer. They do
  not guarantee it. An offer or question that does not fit can be ignored.
- **What a Save applies to.** A Save applies to the memory as it is at that moment, not as it was
  when the offer was made. A change made in between is overwritten without a notice, and adding a
  value that is already saved makes a second copy. If the message itself changed in between, the
  route returns `409 message_changed` and the memory change stays.
- **Defaults.** Follow-up questions and memory suggestions are still on by default.

## Files modified

- `application/single_app/functions_turn_follow_through.py`
- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/functions_orchestration_workflow_proposals.py`,
  `functions_orchestration_workflow_handoff_decisions.py`
- `application/single_app/functions_m365_action_cards.py`, `functions_m365_runtime.py`,
  `functions_msgraph_pending_actions.py`
- `application/single_app/route_backend_chats.py`
- `application/single_app/route_backend_follow_through.py`
- `application/single_app/admin_settings_fields.py`
- `application/single_app/templates/admin/_panes/chat-experience.html`, `templates/profile.html`,
  `support_menu_config.py` (text only)
- `application/single_app/static/js/chat/chat-messages.js`
- `application/v2_ui/src/components/chat/MemoryChangeLines.tsx`, `ChatCard.tsx` (new), `MessageList.tsx`,
  `FollowUpPills.tsx`
- `application/v2_ui/src/components/settings/PreferencesTab.tsx`
- `application/v2_ui/src/lib/followThrough.ts`, `suggestionPreferences.ts`
- `application/v2_ui/src/stores/toastStore.ts`

## Validation

The test run's saved results were put through the after-answer step of 1.0.419 and of this version,
with an in-memory store. The saved memory change stands in for the model's reply, so no model was
called.

| Saved result | 1.0.419 | 1.0.425 |
| --- | --- | --- |
| Six changes nobody asked for | Six memories saved | Six offers, nothing saved |
| "Please remember..." and "forget that" | One memory saved, one removed | Two offers. One press each saves it and removes it |
| Three changes that were only offered | Three offers | Three offers |
| Six complete answers, 8,669 to 21,479 characters, that a follow-up called cut off | First 8,000 characters read, with nothing to say so | First 8,000 characters read, marked as an excerpt, with the whole length |

This shows what the step does with those replies. It does not show what a model will offer or
suggest next time.

- `functional_tests/test_memory_offer_saved_cases.py`: the same cases, with ids, names and text
  replaced.
- `functional_tests/test_turn_follow_through.py`: the step runs against a store that counts every
  write attempt, and there is none; a reply that still carries `requested` gives an offer; both
  switches, and the values a person's switch can hold; the excerpt, files and open actions as the
  model receives them; undo of a change saved before this version.
- `functional_tests/test_orchestration_follow_through_once.py`: for every state a file can have,
  the step is told what the reply's line says.
- `functional_tests/test_orchestration_workflow_proposal_routes.py`,
  `test_workflow_revise_from_chat.py`, `test_orchestration_workflow_handoff_routes.py` and
  `test_m365_action_card_api.py`: for each state of a card, the step is told of it exactly while
  the card's own route gives it a button.
- `functional_tests/test_chat_follow_through_after_files.py`: the real chat routes, streamed and
  not. The whole answer reaches the person before the step's model call may start, and a file that
  fails, a reply with no file and a step that fails each keep the answer. Memory changes marked as
  requested are offers, and the step attempts no write. The file states and the Microsoft 365 card
  match what the reply shows.
- `functional_tests/test_agent_table_answer_kept.py`: the order of the answer, its files, the step,
  the last check of the sources and the save.
- `functional_tests/test_v2_memory_offer.py`: the rendered card for each kind of offer, and the
  notice and its ten seconds.
- `ui_tests/test_v2_memory_offer_card.py`: the card in a browser, with each press, Edit, a group's memory, a
  refusal and the saved line on a narrow screen.
- `functional_tests/test_orchestration_request_memory_resolution.py`: after an orchestrated answer,
  three changes marked as requested are offers, and the step attempts no write.

| | Before | After |
| --- | --- | --- |
| A task instruction the model reads as a request | Saved at once | At most an offer |
| "Please remember..." | Saved at once | Offered; saved with one press |
| Suggest Memories off | Some changes still saved | No offers and no changes from this step |
| An answer over the limit | Shortened, not said | Shortened, and marked as an excerpt |
