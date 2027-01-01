# Suggested Follow-ups and Memory Suggestions

Implemented in version: **1.0.344** (`application/single_app/config.py`).

Every memory change is an offer since version: **1.0.425**. See
[Memory Saved Without Being Asked Fix](../fixes/MEMORY_SAVED_WITHOUT_BEING_ASKED_FIX.md).

## Overview

After each answer in a private conversation, one model call reads the exchange and
returns two things:

- **Follow-up questions.** Up to four questions the person might ask next. They show as
  buttons under the latest answer, and selecting one sends it at once. A question drawn
  from the person's saved memories carries a bookmark.
- **Memory changes.** Facts or instructions to add, update or remove. Each one is an offer
  under the answer with **Save** (or **Forget**), **Edit** and **Not now**, also when the
  person asked for it ("remember that...", "forget..."). In V2 the offer is a card, and in the
  classic interface it is a line. This step never changes a memory. The person's press does, and
  the line that replaces the offer has **Undo**.

Normal chat and orchestration use the same pass. For an orchestrated answer it also reads
the plan and the steps that ran, so questions can follow up on what the work found.

This replaces two older mechanisms:

- Classic chat parsed follow-up questions out of the answer text by pattern and sent the
  first one after a five-second countdown. V2 had no follow-ups.
- Memory saving was triggered by a fixed list of phrases, saved through a plugin with no
  confirmation, never ran for orchestrated answers, and did not check for duplicates. A
  turn could also read one scope's memories and write to another's.

Dependencies: Azure OpenAI (the conversation's own model), Fact Memory
(`enable_fact_memory_plugin`) for anything about memories, and the `agent_facts`
Cosmos container.

## Technical specifications

### Architecture

| Piece | File | Role |
| --- | --- | --- |
| Pass | `functions_turn_follow_through.py` | Builds the input, calls the model with a strict JSON schema, checks the reply, records everything on the message. Reads the memory store and never writes to it |
| Chat wiring | `route_backend_chats.py` (`run_chat_turn_follow_through`) | Runs the pass after streaming and non-streaming answers, once the reply's files are made and before the assistant message is saved |
| Orchestration wiring | `functions_orchestration_execution.py` (`HarnessExecution._follow_through`) | Runs the pass once per run, when the answer's text is first published, with the plan and step outcomes |
| Decision route | `route_backend_follow_through.py` | Save, dismiss or undo one memory entry |
| V2 | `FollowUpPills.tsx`, `MemoryChangeLines.tsx`, `ChatCard.tsx`, `lib/followThrough.ts`, `MessageList.tsx`, `Composer.tsx`, `chatStore.ts` | Pills under the last answer, memory cards and lines inside the answer, the send queue |
| Classic | `static/js/chat/chat-messages.js`, `chat-streaming.js`, `static/css/chats.css` | The same pills and lines |

### The pass

The model receives JSON with:

- `allowed`: which outputs are permitted this turn (follow-ups, memory changes).
- `latest_user_message` and up to six recent user messages.
- `answer`: its `text` (up to 8,000 characters), whether that `text_is_excerpt`, and the
  answer's `total_chars`.
- `files`: up to 20 files of the answer, with their name, format and state (`ready`,
  `being_prepared`, `not_made` or `unavailable`), by the rule behind the reply's own line about
  each file. `files_are_excerpt` and `total_files` say when there are more.
- `open_actions`: the cards on the answer that have a button now (`workflow_proposal`,
  `workflow_change`, `workflow_handoff`, `m365_approval`, `form`, `sign_in`), by each card's own
  rule. A normal chat reply can carry only `m365_approval`.
- `saved_memories`: id, type and value of up to 60 of the person's memories in the scope
  this turn read from. They are given with memory suggestions off too, because a follow-up
  question can draw on them.
- `work_done` (orchestration only): the plan summary and each enabled step's title and
  status.

It replies with a strict schema:

```json
{
  "follow_ups": [{"text": "...", "basis": "answer | memory"}],
  "memory_changes": [{
    "action": "add | update | remove",
    "memory_type": "fact | instruction",
    "value": "...",
    "memory_id": "id of an existing memory, or empty"
  }]
}
```

The reply is checked in code. Each problem is a closed code: `reply_not_json`,
`too_many_follow_ups`, `follow_up_empty`, `follow_up_too_long`, `follow_up_basis_invalid`,
`follow_ups_not_allowed`, `too_many_memory_changes`, `memory_action_invalid`,
`memory_type_invalid`, `memory_value_empty`, `memory_value_too_long`,
`memory_target_required`, `memory_target_unknown`, `memory_target_not_allowed` and
`memory_changes_not_allowed`. If there are any, the
codes go back to the model once and it answers again. Valid items are kept either way.
The pass never fails the turn: a model error or timeout (30 seconds) leaves the answer
without suggestions and is logged as `[FOLLOW_THROUGH]`.

### Orchestrated runs

- The pass runs once per run. The run record is marked before the pass and keeps its result
  (`follow_through`), so closing the run again asks no model. If the
  process stops during the pass, it is not run again.
- An answer that is shown while its files are still being made gets its pass then.
- Publishing the answer again keeps the entries the message already holds, with what the person
  decided on them (`_carry_follow_through` in `functions_orchestration_recovery.py`).
- An attempt the server is about to follow with another gets no pass. The attempt that answers
  the turn does.
- A run that a workflow started, or a plan replay, never gets the pass. Its request is a saved
  task with earlier tasks' output, not a message somebody typed.

The pass's tokens are counted in the turn's `token_usage`, in chat and in orchestration, and in
`usage_by_model` for an orchestrated run.

Limits: 4 follow-ups of up to 200 characters, and 3 memory changes of up to 500
characters. An update or removal must name a memory that was in `saved_memories`.

### What is stored

The result is saved on the assistant message as `metadata.follow_through`:

```json
{
  "version": 1,
  "follow_ups": [{"id": "a1b2c3d4", "text": "...", "basis": "memory"}],
  "memory": [{
    "id": "...", "action": "add", "memory_type": "fact", "value": "...",
    "memory_id": null, "scope_type": "user", "scope_id": "...",
    "status": "suggested | saved | dismissed | undone", "updated_at": "..."
  }]
}
```

An update or removal also keeps `previous_value` and `previous_memory_type`, so **Undo**
can restore them. It reaches both interfaces through the existing done frame of the chat
stream and the `orchestration_done` frame; no new stream event was added. An entry saved
before 1.0.425 may also carry `requested`, which is no longer read.

### The offer in V2

Each offer is a card inside the answer. Its heading asks the question ("Save this to memory?",
"Update this memory?" or "Forget this memory?"), and the memory stands on its own line. An update
shows the saved text as **Now** and the offered text as **New**. **Edit** turns the memory into a
text field with **Save** and **Cancel**, and Escape cancels. A refusal is shown on the card. Once a
change is made or undone, one line takes the card's place. Several offers under one answer are
several cards, below the lines of changes already made.

For a personal memory the card adds "Saved memories can be used in your other chats." This holds
for facts and for instructions: both are recalled by owner, and not by the conversation they were
saved in. A change in an answer that used a group's memories is saved for the group. Its card says
"This is saved for the whole group, so every member who chats with the group's documents can use it."
The card that forgets one says "This removes it for the whole group."

`ChatCard.tsx` holds the frame, the heading and the row of actions of a card in an answer, so a card
built on it changes its look there. The memory card is the first to use it.

### Decision API

`POST /api/conversations/<conversation_id>/messages/<message_id>/memory-changes/<change_id>`

Body: `{"decision": "save" | "dismiss" | "undo", "value": "optional edited text"}`.
`value` is used only with `save`.

| Decision | Allowed from | Effect |
| --- | --- | --- |
| `save` | suggested, undone | Applies the change (with the edited value if given) and marks it saved |
| `dismiss` | suggested, undone | Marks it dismissed |
| `undo` | saved | Reverts the change: deletes an added memory, restores an updated one, re-creates a removed one |

The route re-reads the conversation and message, checks that the message is an assistant
message in that conversation, and re-authorizes the entry's memory scope for the caller.
It refuses shared and converted conversations, and requires Fact Memory to be on. The
message is replaced with its ETag; a message changed since it was read returns `409
message_changed`.

Responses: `200 {"entry": {...}, "follow_through": {...}}`, or `{"error", "code"}` with
400 (`memory_decision_invalid`, `memory_value_invalid`, `memory_value_empty`,
`memory_value_too_long`), 403
(`memory_disabled`, `memory_suggestions_off`, `memory_scope_unavailable`, or the memory context check's own code such as
`memory_context_unavailable`), 404 (`message_not_found`,
`memory_change_not_found`) or 409 (`memory_decision_not_allowed`,
`memory_target_missing`, `message_changed`).

### Configuration

| Setting | Default | Notes |
| --- | --- | --- |
| `enable_suggested_follow_ups` | On | Admin > Chat Experience > Follow-up Questions |
| `enable_memory_suggestions` | On | Admin > Chat Experience > Fact Memory; needs Fact Memory |
| `suggestedFollowUpsEnabled` | On | Per user |
| `memorySuggestionsEnabled` | On | Per user. Only a stored `false` turns either switch off |

Either preference can also be turned off from the chat: **Turn off suggestions** at the end of
the question row, and **Don't suggest memories** on an offer. Both write the per-user
settings above and show a notice with **Undo**. When a switch is off, for everyone or for one person, both interfaces hide
pills and unanswered offers stored on earlier answers, and the decision route refuses to save
such an offer (`memory_suggestions_off`). Saved changes stay visible with **Undo**.

With memory suggestions off, "remember that..." gives no offer either, and memories are managed
in the user's settings. With both outputs off the pass is skipped. It never runs in shared
conversations. Agent turns get follow-up questions only: an agent that has the Fact Memory
action saves memories with that tool, which this feature does not change.

## Usage

1. Ask a question in a private conversation. Suggested questions appear under the answer.
   Select one to send it.
2. Say "remember that I lead the Contoso account". A card under the answer offers to save it.
   Choose **Save**. A line then says it was saved, with **Undo**.
3. Mention a detail in passing ("I'm preparing for the board review on Friday"). With
   memory suggestions on, a card offers to save it. Choose **Save**, **Edit** to change the
   wording first, or **Not now**.
4. Turn either feature off from the chat, under User Settings > Preferences > Memory and data (Profile >
   Settings > Chat Suggestions in the classic interface), or for everyone in Admin Settings.

## Testing and validation

- `functional_tests/test_chat_follow_through_after_files.py`: the chat routes with a file, a file
  that fails and no file.
- `functional_tests/test_v2_memory_offer.py`: the V2 card for each kind of offer, and its turn-off
  notice.
- `ui_tests/test_v2_memory_offer_card.py`: the card in a browser. Save, Forget, Not now, Undo, Edit,
  a group's memory, a refusal, and the saved line on a narrow screen.
- `functional_tests/test_orchestration_follow_through_once.py`: one pass per orchestrated run,
  none for workflow runs and replays, kept entries when an answer is published again, and usage.
- `functional_tests/test_turn_follow_through.py`: options, reply findings and the
  correction, the input, failures that leave the answer alone, offers from a pass that cannot
  write to the store, every decision and refusal, undo of an update and a removal, the decision
  owner against SDK point reads and its ETag guard, and the wiring in chat, orchestration,
  the route and settings.
- `functional_tests/test_chat_follow_up_prompt_actions.py` and
  `ui_tests/test_chat_follow_up_prompt_actions.py`: the classic pills and memory lines.
- `functional_tests/test_orchestration_request_memory_resolution.py`: an orchestrated turn
  with Fact Memory makes the follow-through call after the answer.

Cost: one extra model call per answered turn, on the conversation's model, with a small
JSON reply. Known limits: if the message changes between a decision being applied and the
message being saved, the memory change stays and the route returns `409 message_changed`;
choosing the same decision again is refused rather than repeated. A Save applies to the memory as
it is at that moment, so a change made since the offer is overwritten without a notice, and adding
a value that is already saved makes a second copy.
