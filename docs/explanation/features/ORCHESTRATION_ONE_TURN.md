# Orchestration One Turn Across Attempts

Version: 1.0.413
Implemented in: 0.261.503

## Overview

A **turn** is one message from a person and everything the server does to answer it. An
**attempt** is one run of the turn's plan. When an attempt fails and the server has a
successor for it (the same plan run again from its failed step, or an answer from what was
already retrieved), the server starts another attempt without asking. That is the reactive
loop, on since 0.261.458.

Until this version each attempt was presented as its own run:

1. The failed attempt saved its failure message, and the page showed it.
2. The next attempt started. The page then showed the failure message and, because a run
   was live, a Stop button beside it.
3. When the next attempt saved its message, that message replaced the failure.

In the test run on 0.261.495, 43 turns had a next attempt and 14 of them then completed. Each
of those 14 showed a failure first.

With this version a failed attempt the server goes on from is part of one turn that is still
in progress. The person sees one turn and one message. It is the first part of the third
build described in section 7.5 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md).

Dependencies: Chat Orchestration (`enable_chat_orchestration`) and the reactive loop
(`enable_chat_orchestration_reactive_loop`). The attempts themselves are unchanged: each is
still its own run, with its own plan binding, checkpoints and saved message.

## Technical Specifications

### The server says when a turn goes on

A failed attempt carries `turn_continues` when its turn goes on past it. It is stated in two
places, by the same function, from the same decision the server acts on:

| Place | When | Value |
| --- | --- | --- |
| The attempt's last stream frame | The attempt has closed and the server has decided to start another | `{"round": 1, "round_limit": 2}`: which automatic attempt follows, and how many are allowed |
| The saved run, when it is read | The server has decided, or the next attempt has started | The same, or `{"run_id": "<next attempt>"}` once that attempt has started |

It is absent when the turn ends with the attempt: the server found no successor, the limit
was reached, the same failure came back, or an external action would be repeated. A later
attempt that was prepared and never started does not count, because it is waiting for the
person.

The last frame is decided before it is sent. The run is closed first, so the decision is made
on its saved outcome, and it is the decision the server acts on a moment later.

### The failed attempt's message is marked

When the next attempt is admitted, the server records on the failed attempt's saved message
which attempt replaced it: `metadata.orchestration.superseded_by_run_id`.

Every reader that drops replaced attempts honours the mark: the history sent to a model, the
conversation export, and the V2 thread. Before this version a reader could tell only once the
next attempt had a message of its own, so a page loaded in between showed the failure beside
a running turn.

Only the mark is added. The message's content, timestamp and fingerprint are unchanged. A
mark that cannot be saved is logged and changes nothing else.

From 1.0.190 the classic chat page hides a replaced attempt by the same rule as the V2 thread
(`chat-orchestration-lineage.js`): its own mark, or a later message's `retry_of_run_id`.

### Who acts next (from 1.0.190)

Every failed attempt's reply ends with a closing written from one typed fact,
`turn_disposition`, saved on the run and in `metadata.orchestration`:

| Value | When | The reply's last paragraph |
| --- | --- | --- |
| `server_continues` | The server's own decision is to follow the attempt | "The next attempt follows on its own." No next step. |
| `person_may_act` | The server does not go on, and the attempt offers Retry, continuing with what was completed, a revised plan to approve, or a step taken by asking again | The next steps that apply now: a Retry step only while Retry is offered |
| `nothing_to_do` | The server does not go on and offers nothing | None |

The fact is written in three places, and the reply changes only when the fact does:

```mermaid
sequenceDiagram
    participant A as Attempt (close)
    participant S as Saved message and run
    participant R as Worker that ran the attempt
    A->>A: Decide on the record as closed (continuation_decider)
    A->>S: Save the reply with its closing and turn_disposition
    R->>R: Decide again once the attempt is released
    alt Next attempt admitted
        R->>S: superseded_by_run_id, server_continues (closing rewritten only if it changed)
    else Server stops
        R->>S: person_may_act or nothing_to_do, closing rewritten, then server_continuation_ended_at
    end
```

A reply that does not end with the closing it was saved with (retracted, or replaced by its
output check) keeps its text; the fact is still updated and a warning is logged. Messages
saved before 1.0.190 have no `turn_disposition` and are left as they are
([fix](../fixes/FAILED_ATTEMPT_REPLY_DISPOSITION_FIX.md)).

### The page

| Event | Before | Now |
| --- | --- | --- |
| A failed attempt ends and the server says the turn goes on | The failure message is shown | The turn stays in progress, with a line saying another way is being tried |
| The next attempt starts | Stop appears beside the failure | Stop acts on the running attempt |
| The next attempt ends | Its message replaces the failure | Its message is the turn's one message |
| No next attempt appears | The failure was already on the page | The failure is shown after all |

The page follows the next attempt the way it already did, by reading the saved runs. It
never starts an attempt.

### A page loaded during or after a later attempt

The saved state of a question names the run that answers it. It used to name the first
attempt, so a conversation reloaded after a later attempt opened the first attempt's plan and
its failed step. With the setting on, the question's saved row follows each attempt to the
next one that started, so the page opens the latest attempt. A later attempt that was only
prepared is not followed.

### Configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `enable_chat_orchestration_one_turn` | On (from 0.261.506) | A failed attempt the server goes on from says so and is marked as replaced. Has no effect unless the reactive loop is on |

Admin Settings, Chat Orchestration, "Show attempts as one turn".

With the setting off the server states nothing and marks nothing, and the page behaves as
before.

### Files

| File | Purpose |
| --- | --- |
| `application/single_app/route_backend_orchestration.py` | `_turn_continuation`, the last frame, the mark, the saved run read, and the question's row |
| `application/single_app/functions_orchestration_progress.py` | `one_turn_enabled` |
| `application/single_app/functions_orchestration_attempts.py` | Readers honour the mark |
| `application/v2_ui/src/lib/orchestration.ts` | Reads `turn_continues` and the mark |
| `application/v2_ui/src/lib/orchestrationController.ts` | Holds a failed attempt's failure while the turn goes on |

## Usage Instructions

1. In Admin Settings, open Chat Orchestration. Turn on "Recover from step failures" and
   "Show attempts as one turn".
2. Send a request whose first attempt fails for a reason the server has a successor for.
3. The turn shows as in progress until its last attempt ends, and ends with one message.

With "Keep a record of each turn" on, the turn's record shows the server's decision to go on
(kind `recovery`, outcome `applied`) and the mark (kind `observation`, code
`attempt_replaced`).

## Testing and Validation

| Test file | Covers |
| --- | --- |
| `functional_tests/test_orchestration_one_turn.py` | The last frame and the saved run of a failed attempt the server goes on from, the mark on its message, every reader hiding it, an attempt whose turn ends with it, a prepared attempt that never started, the question's row following to the last attempt that started, and the setting off |
| `functional_tests/test_v2_orchestration_one_turn.mjs` | The page's reading of `turn_continues` and of the mark |
| `functional_tests/test_orchestration_automatic_continuation.py` | The page follows and never starts an attempt |

Limitations in this version:

- The next attempt is followed by reading its saved state, so its steps appear as they are
  saved, not as a live stream.
- Stop pressed in the second or two between the failed attempt ending and the next one being
  found does not stop the next attempt. Pressing it again does.
- If the server says a turn goes on and then cannot start the next attempt, the page waits up
  to about 20 seconds before showing the failure.
- The planner is not yet asked to revise a plan after a failure. That is the second part of
  the build.
