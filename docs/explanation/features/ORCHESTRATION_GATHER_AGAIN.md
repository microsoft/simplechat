# Gather Again When the Answer States a Gap

Version: 1.0.413
Implemented in: 0.261.555
The hold ends with its answer when the attempts after it end without one: 1.0.223
The planner is given the earlier rounds, every statement and how each input was read: 1.0.253
A round revises the held answer from its saved check, and each call is timed: 1.0.321
Every driver of a run asks the planner, not only a chat request: 1.0.413

## Overview

A turn gathers, reasons and writes an answer. When what was gathered does not hold something
the request asks for, an honest answer says so, and the answer check accepts that. Until this
version the turn ended there. Nothing sent it back to look again.

In the tenth test run two answers showed it. One web answer left out the equipment and
certificate requirements it was asked for: its plan made one search with one query, about
something else. One chart was built on projections for years that have ended, and its answer
said that the search results held no final figures.

With this feature the turn goes back once. The answer check says which requirements the
answer met only by stating that something was not found. The answer is held, and the planner
is asked for a plan that gathers more. If the planner writes one, the next attempt runs it
and answers again. If it does not, the held answer is delivered as it stands.

From 1.0.145 the planner decides whether another gather can fill the gap, while the answer
step waits. It replies with a plan that gathers again, which holds the answer for the next
attempt, or with `cannot_be_filled`, which delivers the answer at once. Before, the server
decided from what the attempt had left unread, and in test run 21 that held three answers no
gather could fill (each delivered 96 to 275 seconds later by an attempt that ran nothing new)
and delivered one that an aimed second web search could have filled. See
`docs/explanation/fixes/ORCHESTRATION_GAP_LOOP_FIX.md`.

It is on by default from 1.0.4 (off before), by the project owner's decision. It adds planner
calls and time to the turns it applies to, and no test run has measured it. A deployment whose
settings were saved while it was off keeps it off until an administrator turns it on.

Dependencies: the reactive loop (`enable_chat_orchestration_reactive_loop`), the planner's
revision of a plan (`enable_chat_orchestration_plan_revision`) and the answer check
(`enable_chat_orchestration_completeness_check`).

## Technical specifications

### How it works

| Stage | What happens | Where |
| --- | --- | --- |
| Check | The answer check returns, for each requirement, how it was met: `answer`, `stated_gap` or `not_met`, only while the setting is on. The claim check reads it from its own typed results, never from wording (the only answer check from 1.0.201; before, the check made on the whole answer was asked for the field in its reply schema). A requested item is `stated_gap` when a claim that addresses it says what was gathered does not hold something and no piece holds it, whether or not other claims give part of the item (from 1.0.83). From 1.0.132 each stated gap also has a kind: what would fill it (below). | `functions_task_completeness.py`, `functions_claim_check.py` |
| Hold point | The step that writes the turn's answer may be delivered as it stands, and a requirement is `stated_gap`. It may be delivered when its check passed or, from 1.0.83, when its check left only what an answer is delivered with: something missing, a claim no source supports, or a difference, each stated in the note. An answer the check withholds is not held: it fails as before. Only a gap a source could fill (`information_missing`) goes further (from 1.0.132), and only in an admitted attempt (below). | `functions_orchestration_composition.py`, `functions_orchestration_progress.py` |
| Ask | From 1.0.145 the answer step asks the planner while it waits (`context.gap_decider`). The planner is asked through the same planning call, checks and bounded correction as every revision of a plan, and is given the plan, how each step ended, what each completed step returned, and `plan_revision.gap`: the requirements met only by a stated gap, the check's reason for each, and the reasons it may give for `cannot_be_filled`. From 1.0.253 it is also given every statement of what was not found, how each input was read and the turn's earlier rounds (below). Before 1.0.145 the planner was asked only after the attempt ended. | `functions_orchestration_composition.py`, `route_backend_orchestration.py`, `functions_orchestration_plan_successor.py`, `functions_orchestration_planner.py` |
| Decide | The planner replies with a plan that gathers again, or `{"kind": "cannot_be_filled", "reason": ...}`. A plan must run a step of role gather that is not a completed step again: its capability, arguments and inputs differ from every step the attempt completed (from 1.0.96). Another query, another source or a deeper read is new. A plan without one is a finding the planner is given back within its correction allowance (`no_new_gather_step`). | `functions_gap_loop.py`, `functions_orchestration_plan_successor.py` |
| Gather | An accepted plan is saved on the attempt with the round of the loop it begins, and the step ends with `answer_states_gap`: the answer is held. The answer and its check stay saved with the step. The next attempt keeps every completed step, runs the new gather steps and, from 1.0.321, revises the held answer from its saved check (below); before, it wrote and checked a whole answer again. The plan passes the check every plan that follows an attempt passes: nothing that acts outside the conversation, and a plan that adds a capability or a source to the approved plan waits for the person's approval (from 1.0.3). | `route_backend_orchestration.py`, `functions_orchestration_recovery.py` |
| Deliver | `cannot_be_filled`, a planner that gives no plan the server accepts, a spent call budget, or a decision that cannot be made: the answer is delivered at once by the attempt that prepared it, with the gap stated. When a held answer's plan cannot run (the turn's model calls are spent), the approved plan is run again from the answer step, which reads its saved check and delivers the held answer with no model call. From 1.0.223, when the attempts that gathered again end without an answer, the server delivers the held answer by one more attempt (below). | `functions_orchestration_composition.py`, `functions_orchestration_recovery.py` |
| End of the hold | From 1.0.223 a held answer is the turn's answer unless a later attempt completes. When the attempts after the hold end with nothing to follow them (`HOLD_ENDING_REASONS`: not eligible, the round limit, stalled, a repeat, the call budget, an effect or confirmation the server does not repeat), the server's decision is `held_answer`: an attempt that follows the last one, runs the holder's plan from the holder's saved steps and saved check (`hold_delivery`), makes no model call, and adds the note "Another search was started for what this answer could not find. It did not finish." Nothing is delivered for the person's cancel, a turn still running or waiting on the person, a plan waiting for approval, or with the setting off. See [the fix](../fixes/HELD_ANSWER_DELIVERED_FIX.md). | `functions_orchestration_progress.py`, `functions_orchestration_recovery.py`, `route_backend_orchestration.py` |

Nothing is decided from the wording of the answer or of the request. The one judgment is the
answer check's, and it is a field of its reply.

### When an attempt may hold its answer

All of these are facts the server holds before the answer step runs. From 1.0.96
`gather_again_decision` replaces `gather_again_admitted`: it gives the first condition not met,
or none. Each condition has its own code, recorded when an answer that states a gap is not
held, and they are read in this order:

| Code | Condition not met |
| --- | --- |
| `setting_off` | The setting, the reactive loop or the planner's revision is off. |
| `not_followed` | Nothing follows the attempt when it ends. From 1.0.413: recovery is off, or whoever runs the attempt does not hold what a next one needs. |
| `not_first_attempt` | It is not the turn's first attempt, and from 1.0.145 it runs no round of the gap loop. |
| `no_rounds` | No further attempt is allowed: the attempt that would follow is past the round limit. |
| `acting_step` | A step acts outside the conversation or runs only when the person starts it. |
| `no_gather_step` | The plan has no step of role gather. A plan whose only reads are analyses is one. |
| `step_after_answer` | From 1.0.145: a step after the answer step does not read the answer. The planner decides while the answer step runs, so every step the attempt completes has to have run by then. |

In more detail:

- The setting is on, with the reactive loop and the planner's revision, and at least one more
  attempt is allowed (`chat_orchestration_max_recovery_rounds`).
- It is the turn's first attempt, or from 1.0.145 an attempt that runs a round of the gap loop
  (below).
- Whoever runs the attempt follows it when it ends, and holds what a next attempt of its plan
  needs. From 1.0.413 that is a chat request, a form's answer, a workflow's task or the
  scheduler. The scheduler has no roles, so a plan that reads a web search, for example, is not
  held there ([fix](../fixes/ORCHESTRATION_ONE_FOLLOWER_FIX.md)).
- Whoever runs the attempt can start the plan it is held for. A plan that needs approval holds the
  answer only for a chat request or a form's answer, where a person can give it (from 1.0.413).
- The plan has a step that gathers.
- No step of the plan acts outside the conversation or runs only when the person starts it.
  The server never runs such a step again by itself.

Only the step that writes the turn's answer is held. A step that prepares content for a file
is not, and neither is a final report an earlier step made, which is checked but never written
again.

### What would fill the gap (from 1.0.132)

In test run 20 every one of 14 held answers gathered again, and three gaps closed. Two of the
useful second attempts made a missing chart and a missing Word file. One gap was where the
person's exercise takes place, which no source holds. So each stated gap now has a kind, from
the answer check:

| Kind | What is missing | What follows | `gather_again_skipped` |
| --- | --- | --- | --- |
| `deliverable_missing` | A chart, diagram, image or file of the plan | Delivered at once. A render step runs once the answer is delivered. A chart the delivered answer does not show, although its answer step was told it owed it, is stated in the reply's delivery notes, and nothing runs again for it (from 1.0.189; before, it failed the attempt and the answer step ran again). | `deliverable_made_by_its_step` |
| `person_only` | What only the person can supply, such as their own location | Delivered on the attempt that found it, with nothing gathered. The reply's note names what only the person can give, and they give it in their next message | `person_only` |
| `information_missing` | Something a source could hold | The planner decides (from 1.0.145): held for its plan that gathers again, delivered at once when it replies `cannot_be_filled` | The decision's outcome, below |

When an answer states gaps of several kinds, an information gap decides. Then `person_only`
does. A gap saved before 1.0.132 has no kind and is information.

From 1.0.132 to 1.0.144 an information gap was held only while there was something new to
gather by the server's rule: a selected document the plan did not read, or a web capability the
turn could use when the plan read none of the web. Another query of a source already read was
not new (`gather_reads_nothing_new`), and with nothing new the answer was delivered at once
(`nothing_new_to_gather`). From 1.0.145 the planner decides.

### The planner's decision (from 1.0.145)

```mermaid
flowchart TD
    A[Answer step: answer written and checked] --> B{A requirement met only by a stated gap?}
    B -- no --> D[Deliver the answer]
    B -- yes --> C{Kind of gap}
    C -- deliverable_missing or person_only --> D
    C -- information_missing --> E{Attempt admitted?}
    E -- no --> D
    E -- yes --> F{A later round with no new sources?}
    F -- yes --> D
    F -- no --> N[Planner is given every statement, how each input was read, and the earlier rounds]
    N --> G[Planner decides while the answer step waits, its budget paused]
    G -- plan that gathers nothing new --> H[Finding no_new_gather_step, within the correction allowance] --> G
    G -- cannot_be_filled, no plan accepted, budget spent --> D
    G -- plan that gathers again --> I[Plan saved with its round, answer held]
    I --> J{Adds a capability or a source?}
    J -- yes --> K[Waits for the person's approval]
    J -- no --> L[Next attempt: keeps completed steps, gathers]
    K -- approved --> L
    L --> R[Loads the held answer's saved check]
    R --> S[Revises the held answer, given each statement of what was not found and the new inputs]
    S --> T[Checks the revision: the held items, and every verdict whose claim and pieces are unchanged]
    T --> M[Record whether each gap closed, and the round with the earlier ones] --> B
```

`functions_gap_loop.py` holds the rules. The answer step asks, and the route makes the
decision (`_decide_gap`):

| Outcome | What happened | What follows |
| --- | --- | --- |
| `gather` | The planner's plan gathers again, and the server accepted it. | Held. The plan is saved on the attempt with its round; the next attempt runs it. |
| `cannot_be_filled` | The planner says no gather can fill the gaps: `sources_read_in_full`, `not_in_reachable_sources` or `needs_the_person`. | Delivered now, with the gaps stated. |
| `no_plan_accepted` | The planner's replies were refused until its correction allowance was spent, or it failed. | Delivered now. |
| `turn_call_budget` | The turn's model calls are spent, so the planner is not asked. | Delivered now. |
| `decision_unavailable` | Nothing could ask the planner. | Delivered now. |
| `no_new_evidence` | A later round: the round before it returned no source the turn had not returned before. The planner is not asked. | Delivered now. |

**Rounds.** A held answer begins a round. The attempt that runs it carries the round
(`gap_round`: its number, its gather steps, the gaps it set out to fill, and the digest of
every source the turn's gathers returned). If its answer still states an information gap, the
planner is asked again only when the round's gather steps returned a source no earlier gather
did, and only within the round limit (`chat_orchestration_max_recovery_rounds`).

**A round revises the held answer (from 1.0.321).** The round's answer step is a new step of
the revised plan (`_v2`), because its inputs changed. Before, it wrote the whole answer from its
inputs and its check started with nothing: the items were listed again, every part labeled
again and every claim asked of every input again, and findings that had nothing to do with the
gap were found and corrected again. In run 25 (OWEB-09) each round took 360 to 442 seconds, of
which the search it ran for was 26 to 28. Now:

| Part | What happens | Where |
| --- | --- | --- |
| The round names its answer | The saved round has `held`: the answer step whose answer it set out to fill. | `functions_gap_loop.gap_round_facts`, `functions_orchestration_attempt_follow._decide_gap` |
| The held check is loaded | The attempt that runs the round reads that step's saved check from the held attempt's own store, under the binding that attempt ran with, and only when the step is held there (`answer_states_gap`). | `functions_orchestration_recovery._gap_held_check` |
| One write from the held answer | The turn's answer step writes once from the held answer, as a correction does (`previous_answer` and `findings`). It is given a `stated_gap` finding for each statement of what was not found, with `new_inputs`, the inputs bound to the round's gather steps, and every finding the held check left. The rest of the held answer is kept as written. | `functions_orchestration_composition.held_answer` |
| The check goes on from the held check | The revision's check is given the held check's record as the earlier check: the items it listed, while the request, the deliverables and the delivered outputs are the same by digest, and the verdict of every claim whose wording is the same, for every earlier call whose pieces are all unchanged by digest (the claim check, version 12). A claim is asked only of the pieces none of its kept verdicts held. | `functions_task_completeness.check_and_correct`, `functions_claim_check.carried_verdicts` |

It applies only to the turn's answer step, to an answer of the same declared outputs (by digest),
and never to an answer written to a native audit contract or a document transformation, which
are written from their whole inputs. In any other case, and for a held check saved before this
version, the round's answer step writes from its inputs as before. A contradiction the revision's
check finds is delivered in the note, as every contradiction is.

What a verdict is kept by is in [the claim check](ORCHESTRATION_CLAIM_CHECK.md). In short: when a
round adds a document or a table, unchanged claims are asked only of it. When it adds a page of
the public web, an unchanged claim is asked of every piece again, because another piece may be
the one that links the page to what the claim names, and only a call that holds both can say so.
All pieces usually go in one call, so that costs input, not calls.

**What the planner is given of the gap (from 1.0.253).** `plan_revision.gap` holds facts only:

| Field | What it holds |
| --- | --- |
| `statements`, `statement_count`, `statements_not_attributed` (on each gap) | Each statement of what was not found, with `about_inputs`: the answer step's inputs that the answer check named as showing it. At most 60 are listed (`statements_not_all_listed`); the counts are exact. |
| `answer_inputs` | What the answer step reads: the step that made it, its `reading`, its coverage counts and how many statements are about it. |
| `earlier_rounds` | Each round already made in the turn: its gather steps with `sources_returned` and `new_to_the_turn`, what became of each gap (`gaps_after`), and the number of statements by step before and after it. |

A `reading` comes from the check its producer recorded on the result, never from its text:

- `whole`: every part of the source the step was given was read. The step's arguments say what it
  was asked to take from it.
- `partial`: the result says it is partial.
- `returned_excerpts`: what a search or a service returned, which is not its whole source.

A result whose producer records neither, such as a composed answer, has no reading. A statement the
check named no input for is counted as not attributed. Statements are not matched between
attempts, because the answer is written again each time; only their counts are compared.

**What a gather returned.** The executor keeps, for each gather step, the number of sources
its result cited and the SHA-256 of each source's identity (its address, or its document,
page and chunk). Identifiers only: no title, text or address. The step record keeps it, so a
later attempt that reuses the step still has it.

**Whether a gap closed.** The answer check of a round's attempt records, for each gap the round
set out to fill, `closed` (met by the answer itself), `open` (met again only by stating it) or
`not_checked` (the check lists no requirement for it, or left it unmet).

The next check finds a gap by what it covers, not by its id, when the gap was one of the
claim check's items. The claim check numbers its items `i1`, `i2` in the order it lists them,
and the next attempt's check lists them again, so its `i1` can be another item. What an item
covers is named alike by every check of the turn: the parts of the person's request, which the
server numbers from their own words (`r1`, `r2`), and the plan's deliverables. The round saves
them for each such gap (`anchors`), and the gap is matched to every item of the next check that
covers one of them: `open` if any of those states the gap again, `closed` if each is met by the
answer. A narrative answer's fixed obligations (`requested_content`) keep their ids from check
to check and are matched by them.

**The step's time.** The answer step's own time budget stops while the planner decides; the
run's deadline does not.

### Configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `enable_chat_orchestration_gather_again` | `True` (from 1.0.4; `False` before) | Ask the planner whether another gather can fill a gap the answer states, and hold the answer for its plan that does. |
| `chat_orchestration_max_recovery_rounds` | 2 | The attempts that may follow the first. From 1.0.145 it also bounds the rounds of the gap loop. |

Admin Settings, Chat Orchestration: **Gather again when the answer states a gap**.

### What a person sees

The page treats the held attempt as it treats any attempt the server goes on from: the turn
stays in progress and ends with one message. The progress line is the existing one for a
further attempt.

While the planner decides, the answer step's progress line reads "Answer prepared; checking
whether another search can find what it could not." In run 21 the decision's context and calls
took 30 to 40 seconds, and before this line the step showed nothing new for that time.

### Records

- The turn's record gets an observation on the answer step (`answer_states_gap`, with the
  number of requirements, and from 1.0.83 `outcome` `held`; from 1.0.145 with its `round`).
- `[ORCHESTRATION_EXECUTOR] Answer held: the planner's plan gathers again for the gap it states.`
- From 1.0.145 the decision:
  - the answer check's report has `gap_decision`: its `outcome`, `round`, and the `reason`,
    `code`, `rule`, `gather_step_count` or `needs_approval` that apply;
  - the turn's record has the planner's observation (`answer_states_gap`, the number of gaps,
    the round and the round limit), its calls and findings as every planning call has, and a
    recovery entry on the answer phase with the outcome, its reason as `rule`, and the round;
  - `[ORCHESTRATION_RUNS] The planner decided about a gap the answer states.` with counts and
    codes only: the outcome, the round, the number of gaps, of gather steps that returned
    something and of their sources, and the time it took;
  - an accepted plan is saved on the attempt with `gap`, the round it begins, including what
    each gap that is a claim item covers (`anchors`: request part and deliverable ids);
  - a round's attempt records `gap_closure` on its report, and logs
    `[ORCHESTRATION_EXECUTOR] A round of the gap loop was checked.` with the counts.
- From 1.0.253:
  - a requirement met by a stated gap has `gap_statements` on the answer check's report;
  - the saved round has `rounds`, the turn's rounds before it, and `statements`, the counts by
    step when it was planned;
  - the decision's log has `earlier_round_count`, `gap_statement_count` and
    `gap_statement_not_attributed_count`.
- Before 1.0.145 a revision that gathered nothing new was saved on the attempt as not
  accepted (`no_new_gather_step`, or from 1.0.132 `gather_reads_nothing_new`), and the held
  answer was delivered by the next attempt.
- The held attempt is saved with status `failed` and failure code `answer_states_gap`. A count
  of failed runs includes it; the code tells it apart.
- From 1.0.83, an answer whose check says it states a gap and that is delivered without being
  held says why. Its answer-check report has `gather_again_skipped`, the turn's record gets an
  `answer_states_gap` observation with `outcome` `delivered` and the reason as its `rule`, and
  the log has `[ORCHESTRATION_EXECUTOR] Answer states a gap in what was gathered and is
  delivered without gathering again.` with the attempt's index and whether it is followed. The
  reasons:
  - From 1.0.96, the condition the attempt did not meet: one of the codes above. Before, every
    one was `attempt_not_admitted`.
  - `not_the_turns_answer`: the step does not write the turn's answer.
  - `retained_final_answer`: the turn's answer is a final report an earlier step made.
- From 1.0.96 the report of every answer that states a gap says what was decided:
  `gather_again` is `held` or `delivered`.
- From 1.0.132:
  - each stated gap has `gap_kinds` (and `gap_deliverables` for missing deliverables, and
    `person_only_shown` for a gap only the person can fill, which the reply's note shows);
  - more reasons may be recorded for an answer that is not held: `person_only` and
    `deliverable_made_by_its_step`, and until 1.0.144 `nothing_new_to_gather`;
  - the held log line has `gap_kinds`.
- From 1.0.145 an answer delivered after the planner's decision has the decision's outcome
  as its reason: `cannot_be_filled`, `no_plan_accepted`, `turn_call_budget`,
  `decision_unavailable` or `no_new_evidence`.
- From 1.0.321:
  - the saved round has `held`, the answer step whose answer it revises;
  - a revision's answer-check report has `continued_from_step_id`, the held step;
  - every answer-check report has `timing`: the calls the answer step and its check made, and
    their milliseconds, by stage (`write`, `gather`, `items`, `labels`, `evidence`,
    `conclusion`, `correction`). The turn's ledger route returns it with `answer_check`, so a
    run can be timed through the application with the detailed log off;
  - `[ORCHESTRATION_EXECUTOR] Answer check measured.` adds each stage's milliseconds
    (`items_call_ms`, `evidence_call_ms` and so on, `check_call_ms`, `answer_write_ms`,
    `gather_call_ms`), `continued_held_answer`, and what the check kept
    (`partly_carried_claim_count`, `carried_verdict_set_count`, `reused_item_count`).
- From 1.0.223 the end of a hold: the server's decision on the last failed attempt has kind
  `held_answer` with `held_run_id` (its continuation records have recovery
  `deliver_held_answer`), the attempt that delivers the answer has `hold_delivery` and
  `retry_scope` `check`, and its answer's report has `gather_again_skipped` `hold_ended`.

### Files

- `application/single_app/functions_gap_loop.py` (the loop's rules, from 1.0.145)
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_claim_check.py` (the gap kinds, from 1.0.132)
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_progress.py`
- `application/single_app/functions_orchestration_plan_successor.py`
- `application/single_app/functions_orchestration_planner.py`,
  `functions_orchestration_plan_editing.py` (the `cannot_be_filled` reply, from 1.0.145)
- `application/single_app/functions_orchestration_executor.py`,
  `functions_orchestration_execution.py`
- `application/single_app/functions_orchestration_recovery.py`
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_settings.py`, `admin_settings_fields.py`,
  `route_frontend_admin_settings.py`, `templates/admin/_panes/chat-orchestration.html`
- `application/single_app/functions_answer_gathering.py` (the `stated_gap` finding the answer
  step is told of, from 1.0.321)

## Usage

Turn the setting on in Admin Settings. Nothing else changes for a person: ask as before. A
turn whose answer would have said "the sources did not have this" takes one planning decision
while its answer waits, and where the planner finds something to gather, one more attempt.

## Testing and validation

`functional_tests/test_orchestration_gap_loop.py` (17 tests, from 1.0.145, after test run 21),
built from four saved runs with every id a placeholder:

- What a gather returned, by the identity of each source, and the facts of a round.
- Whether each gap a round set out to fill closed.
- OIG-11, FAA-02 and TRE-14: what run 21 did (held, refused, delivered by a second attempt);
  now the planner is given the gap, a plan that writes the answer again is a finding it is
  given back, another query of the same documents is new, and `cannot_be_filled` delivers
  from the first attempt.
- W-09: what run 21 did (delivered with the gap); now an aimed second web search is a new
  gather inside the approved plan and holds the answer, and the next attempt asks again only
  after new sources and records the gap closed or open.

`functional_tests/test_orchestration_run25_gap_round_facts.py` (9 tests, from 1.0.253), on the four
saved attempts of one turn of test run 25, reduced to step ids, codes, counts and verdicts:

- Every statement reaches the planner with the inputs that show it, and how each was read.
- The second and third decisions hold the rounds before them.
- The route gives the planner the rounds and saves them with the next.

`functional_tests/test_orchestration_gap_round_speed.py` (12 tests, from 1.0.321):

- The check keeps a verdict by the pieces its call held: a round that adds a piece asks unchanged
  claims only of it, a new piece that states otherwise is a difference, a changed piece keeps
  nothing of its call, a renamed piece is found by its digest, and a claim a web page may link is
  asked of every piece.
- The revision's check starts from the held check, every call is counted and timed by stage, and
  a contradiction in a revision is delivered in the note.
- With the real services, an answer held, its round saved with `held`, and the next attempt given
  the held answer's saved check and every statement of what was not found.
- On the saved attempts of run 25 (OWEB-09): each round keeps every earlier input (the one the
  planner renamed found by its digest), and its revision is given one finding for each statement.

`functional_tests/test_orchestration_gather_again.py` (10 tests):

- The check's field: present only while the setting is on, never set for a requirement that
  is not satisfied, and a reply that contradicts itself is refused.
- Each condition for holding an answer, including a round's attempt and `step_after_answer`.
- What follows a held answer: the planner's saved plan, or the same plan again.
- Both branches through the real planning call and correction: a plan that only writes the
  answer again, then `cannot_be_filled`, delivered from the first attempt with the step's
  budget paused while the planner decided; and a plan that gathers again, held, saved with its
  round, and carried by the next attempt.
- An answer is delivered at once when the setting is off, when nothing follows the attempt,
  when no decision can be made, and when the check says the answer provided what was asked.

`functional_tests/test_orchestration_stated_gaps_gather_again.py` (6 tests, from 1.0.83, after
test run 18A):

- A requested item the answer gives in part and states as not found in part is `stated_gap`,
  with the answer's statements of what was not found as the reason the planner is given. A
  remark about coverage and a statement a source contradicts are not.
- Which checks give their stated gaps: one that passed or left only what an answer is delivered
  with, never one whose answer is withheld.
- A full turn whose answer states a gap and differs from a source: it is put to the planner
  and held for its plan; when that plan cannot run, the next attempt delivers it from its saved
  check with the difference in the note and no model call.
- A stated gap that is not held, recorded with why on the report, in the turn's record and in
  the log.

`functional_tests/test_orchestration_gather_again_new_gather.py` (13 tests, from 1.0.96, after
test run 19):

- The code of each condition, and the order they are read in.
- The gap in what the planner reads, and the finding for a plan that only writes the answer
  again, for a completed read copied under a new step ID and for a gather step that is turned
  off. Another query is new (from 1.0.145).
- The route's decision with the real revision and ledger, for each outcome: the plan saved
  with its round, and the reply, refusal, failure, spent budget or unreadable run delivered
  now, each with its ledger entry and log fields.
- The decision on the step's report and in the turn's record.

`functional_tests/test_orchestration_gap_kinds.py` (from 1.0.132, after test run 20):

- The three kinds from the check's items, deliverables and labels.
- Which kinds ask the planner.
- A missing chart the answer step was told about is reported with the answer, not drawn again (from 1.0.189).
- A missing file made by its render step on the first attempt, with no planner call.
- A gap only the person can fill delivered on its first attempt, with nothing gathered, no
  planner call and no other attempt, and the reply's note naming what only the person can give.
- An information gap the planner says no gather can fill, delivered at once.
- An information gap held for the planner's plan that gathers again.

### Limitations

- The planner's decision (1.0.145) has not run through the deployed application yet. In run 21
  the planner's context build and calls took 30 to 40 seconds a turn; that time is now spent
  while the answer step waits, on every turn whose answer states an information gap.
  From 1.0.165 the decision's log carries how long each part of the context build took
  (`build_inputs_ms`, `build_plan_inputs_ms`, `build_memory_ms`, `build_sources_ms`,
  `build_catalogs_ms`, `build_planner_context_ms`), and the build's conversation checks take a
  confirmation of the last second
  ([fix](../fixes/ORCHESTRATION_RETRY_HANDOVER_CONFIRMATIONS_FIX.md)).
- Before 1.0.223, if the revised attempt failed and its own retries failed, the turn ended
  without an answer although the first attempt had prepared one (run 24, OWEB-08). The held
  answer is now delivered by the server ([fix](../fixes/HELD_ANSWER_DELIVERED_FIX.md)). It is
  delivered by the worker that follows the failed attempt. From 1.0.413 that includes the
  scheduler and a workflow's task ([fix](../fixes/ORCHESTRATION_ONE_FOLLOWER_FIX.md)). An attempt closed by a
  cancellation is not followed, so its held answer is not delivered. From 1.0.413 the answer is also saved
  as it would be delivered when it is held, and is given when the attempt that should deliver it cannot.
  From 1.0.417 the scheduler comes back to a turn whose answer could not be saved
  ([details](../fixes/ORCHESTRATION_ONE_FOLLOWER_FIX.md#when-what-follows-cannot-be-saved)).
- In a chat request, a hold whose own gather plan waits for the person's approval ends with no answer
  shown until they approve or retry. Whether to deliver the held answer there is an open decision.
  The scheduler and a workflow's task deliver the answer instead (from 1.0.413).
- If the request's worker is lost between the held attempt and the next one, the held attempt
  stays as a failed attempt. From 1.0.175 only the reply names a next step; the step's own
  failure states the gap, and a page watching the turn does not show the held attempt's reply
  while the next attempt is prepared ([fix](../fixes/GATHER_AGAIN_FAILURE_WORDING_FIX.md)).
  From 1.0.190 the reply's last paragraph is written from who acts next (`turn_disposition`):
  a held attempt the server follows closes with "The next attempt follows on its own.", and
  "Retry delivers the answer as it stands." is said only when the server stops there and Retry
  is offered. The server writes the reply again when it stops; a worker lost before that leaves
  the reply saying the next attempt follows, as the turn's last frame did
  ([fix](../fixes/FAILED_ATTEMPT_REPLY_DISPOSITION_FIX.md)).
- A plan that adds a capability the approved plan does not use, such as a web search after a
  plan that only searched documents, waits for the person's approval (from 1.0.3). The server
  never starts it.
- From 1.0.132 a gap only the person can fill is asked for in the reply's note, never in a form:
  the planning form is asked only before a plan runs, and the planner does not ask before a run
  for something only the person has.
- The page's progress line says that the attempt did not finish, which is the existing text
  for any further attempt.
- A files-only plan, whose answer is a file's content, is not held.
- An answer checked against the application's three requirements (an answer written from
  what is available) that leaves a requested item unaddressed is not held, even when it states
  a gap for another item. There the requested items are one requirement, which is missing, not
  met by a stated gap. The answer is delivered with what is missing stated. An answer checked
  item by item is held for the item it states as not found.
- A gap no source could fill, such as a placeholder code, is put to the planner when it is typed
  as information; the answer is delivered when the planner says no gather can fill it.
- The facts of 1.0.253 inform the planner and decide nothing. Whether it then stops sooner can only
  be shown by a test run.
- Each round writes and checks the whole answer again
  ([fix](../fixes/RUN25_GAP_ROUND_FACTS_FIX.md), Known Gaps).
- A new gather step does not make the gap close. The revised attempt can state the same gap
  again; it is asked about again only after new sources, and is otherwise delivered with it.
- Classic chat's web coverage check does not use the gap loop yet; the loop's rules are in one
  module for it to call.
- A web search cannot take an earlier step's result as its query, so a search for something only
  the person's documents name runs with the words the planner wrote. See
  `docs/explanation/fixes/ORCHESTRATION_GATHER_AGAIN_NEW_GATHER_FIX.md`.
