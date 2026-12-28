# Memory Saved Without Being Asked Fix

Fixed in version: **1.0.421** (`application/single_app/config.py`).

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

## The rule

A lasting change that starts in chat is an offer, and the person's own action makes it.
Workflows created from chat already work this way: the plan proposes a workflow, and the button
on its card creates it. Memory changes from the after-answer step now follow the same rule.

## What changed

### Memory changes are offers

- The `requested` flag is gone from the reply schema, the checks, the saved entry and the V2
  interface. No field of a reply can save, change or remove a memory.
- The step reads the memory store and never writes to it. `decide_memory_change` makes the change,
  when the person chooses **Save**, **Forget** or **Undo**.
- "Please remember that..." and "forget that..." give an offer under the answer. One press
  accepts it.
- In V2 the **Save** or **Forget** of an offer is a filled button.
- A change saved before this version still shows its line and can still be undone.

### The switch covers every offer

With **Suggest Memories** off, for everyone or for one person, no memory change is offered under
answers, also when the message asks for one. Memories are then managed in the user's settings.
With follow-up questions off as well, the model call is not made.

In V2, **Don't suggest memories** beside an offer turns the switch off for that person. Its notice
says that this includes asking the chat to remember something, and where to turn it back on. It
stays open for ten seconds, with **Undo**.

### The step is told what it is looking at

The input now carries typed facts:

| Field | Meaning |
| --- | --- |
| `answer.text_is_excerpt`, `answer.total_chars` | Whether the text is shortened, and the length of the whole answer |
| `files` | Each file of the answer, with its name, format and state (`ready`, `being_prepared`, `not_made`) |
| `open_actions` | The cards on the answer with their own buttons: `workflow_proposal`, `workflow_change`, `workflow_handoff`, `m365_approval`, `form`, `sign_in` |

In normal chat the step now runs after the reply's files are made, so it can be told about them.
It reads the answer as it was before a file or a job's status was added to the reply. The answer
has already been streamed by then. If a file cannot be made, the step still runs and the answer is
kept.

The answer limit went from 8,000 to 32,000 characters. It is set from what the call can carry: with
every other part of the input at its own limit, the call stays near 17,000 tokens, which fits a
32,000-token context with room for the reply and one correction. A longer answer is still
shortened, and `text_is_excerpt` says so.

## Not changed

- **The agent memory tool.** An agent that has the Fact Memory action can still save, change and
  remove memories as one of its tools, without a confirmation. So "saved only when you choose
  Save" describes the offers under answers, not every way a memory can be saved.
- **What the model chooses to offer.** The facts above let a suggestion fit the answer. They do
  not guarantee it. An offer or question that does not fit can be ignored.
- **Defaults.** Follow-up questions and memory suggestions are still on by default.

## Files modified

- `application/single_app/functions_turn_follow_through.py`
- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/route_backend_chats.py`
- `application/single_app/route_backend_follow_through.py`
- `application/single_app/admin_settings_fields.py`
- `application/single_app/templates/admin/_panes/chat-experience.html`, `templates/profile.html` (text only)
- `application/v2_ui/src/components/chat/MemoryChangeLines.tsx`, `MessageList.tsx`
- `application/v2_ui/src/components/settings/PreferencesTab.tsx`
- `application/v2_ui/src/lib/followThrough.ts`, `suggestionPreferences.ts`
- `application/v2_ui/src/stores/toastStore.ts`

## Validation

@@PROOF@@
- `functional_tests/test_turn_follow_through.py`: the step runs against a store whose write methods
  fail the test; a reply that still carries `requested` gives an offer; both switches; the excerpt,
  files and open actions; the size of the whole input at its limits; undo of a change saved before
  this version.
- `functional_tests/test_orchestration_follow_through_once.py`: the files and cards an orchestrated
  run reports.
- `functional_tests/test_chat_follow_through_after_files.py`: the real chat routes, streamed and
  not. The whole answer reaches the person before the step's model call may start, and a file that
  fails, a reply with no file and a step that fails each keep the answer.
- `functional_tests/test_v2_memory_offer.py`: the rendered offer, and the notice and its ten
  seconds.
- `functional_tests/test_orchestration_request_memory_resolution.py`: the call after an
  orchestrated answer leaves the memory store as it was.

| | Before | After |
| --- | --- | --- |
| A task instruction the model reads as a request | Saved at once | At most an offer |
| "Please remember..." | Saved at once | Offered; saved with one press |
| Suggest Memories off | Some changes still saved | No offers and no changes from this step |
| An answer over the limit | Shortened, not said | Shortened, and marked as an excerpt |
