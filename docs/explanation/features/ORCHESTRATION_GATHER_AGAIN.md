# Gather Again When the Answer States a Gap

Version: 1.0.132
Implemented in: 0.261.555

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
| Check | The answer check returns, for each requirement, how it was met: `answer`, `stated_gap` or `not_met`. The field is in the check's reply schema and its policy text only while the setting is on. Under the claim check, a requested item is `stated_gap` when a claim that addresses it says what was gathered does not hold something and no piece holds it, whether or not other claims give part of the item (from 1.0.83). From 1.0.132 each stated gap also has a kind: what would fill it (below). | `functions_task_completeness.py`, `functions_claim_check.py` |
| Hold | The step that writes the turn's answer may be delivered as it stands, and a requirement is `stated_gap`. It may be delivered when its check passed or, from 1.0.83, when its check left only what an answer is delivered with: something missing, a claim no source supports, or a difference, each stated in the note. If the attempt was admitted (below), the step ends with `answer_states_gap`. The answer and its check stay saved with the step. An answer the check withholds is not held: it fails as before. From 1.0.132 an answer is held only for a gap a source could fill, and only while the attempt left something new to gather. | `functions_orchestration_composition.py`, `functions_orchestration_progress.py` |
| Ask | The server follows the attempt as it follows any attempt that ended on a step failure. For this failure it asks the planner first. The planner is given the plan, how each step ended, and for the answer step the requirement and the check's reason. From 1.0.96 it is also given `held_answer`: the held step and the rule that a plan runs next only with a new gather step. From 1.0.132 `held_answer` also has `something_new`, what the attempt did not read. | `functions_orchestration_progress.py`, `route_backend_orchestration.py`, `functions_orchestration_plan_successor.py` |
| Gather | An accepted plan keeps every completed step, adds steps, and writes the answer again. It passes the check every plan that follows an attempt passes: nothing that acts outside the conversation, and a plan that adds a capability or a source to the approved plan waits for the person's approval (from 1.0.3). From 1.0.96 it must also run a step of role gather that is not a completed step again: its capability, arguments and inputs differ from every step the attempt completed. A plan without one is not accepted (`no_new_gather_step`) and does not run. From 1.0.132 one of those steps must read something new (`gather_reads_nothing_new`). | `functions_orchestration_plan_successor.py`, `route_backend_orchestration.py` |
| Deliver | When no plan is accepted, including a plan that gathers nothing new, the approved plan is run again from the answer step. That step reads its saved check and delivers the held answer, with its note when the check left something. No model is called, and a saved check that left only what an answer is delivered with is not made again. | `functions_orchestration_recovery.py`, `functions_orchestration_composition.py` |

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
| `not_followed` | Nothing follows the attempt when it ends. |
| `not_first_attempt` | It is not the turn's first attempt. |
| `no_rounds` | No further attempt is allowed. |
| `acting_step` | A step acts outside the conversation or runs only when the person starts it. |
| `no_gather_step` | The plan has no step of role gather. A plan whose only reads are analyses is one. |

In more detail:

- The setting is on, with the reactive loop and the planner's revision, and at least one more
  attempt is allowed (`chat_orchestration_max_recovery_rounds`).
- It is the turn's first attempt. The planner is asked once per turn.
- The request's worker follows the attempt when it ends. An attempt the scheduler resumed is
  followed by nobody, so it delivers its answer as before.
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
| `deliverable_missing` | A chart, diagram, image or file of the plan | Delivered at once. A render step runs once the answer is delivered. A chart the delivered answer does not show fails the attempt as `visual_not_delivered`, and the automatic retry runs only the answer step again. | `deliverable_made_by_its_step` |
| `person_only` | What only the person can supply, such as their own location | Delivered on the attempt that found it, with nothing gathered. The reply's note names what only the person can give, and they give it in their next message | `person_only` |
| `information_missing` | Something a source could hold | Held while there is something new to gather; otherwise delivered at once | `nothing_new_to_gather` |

When an answer states gaps of several kinds, an information gap decides. Then `person_only`
does. A gap saved before 1.0.132 has no kind and is information.

**Something new to gather.** The executor records it before the answer step runs, as
`gather_again_new`:

- `unread_sources`: the documents the person selected that the plan does not read;
- `unused_capabilities`: when no step of the plan reads the public web, the web capabilities
  (`web_search`, `url_fetch`, `deep_research`) the turn may use.

Another query, or a deeper read, of a source the attempt read is not new. Neither are documents
the person did not select (the server's candidate probe already searched them), or capabilities
that read no source of the question.

A plan that follows a held answer must have a new gather step that reads something new:

- it uses one of `unused_capabilities`;
- or it names an unread document;
- or it is a document search over the whole selection while a document is unread.

A step that uses an unused web capability adds to the approved plan, so that plan waits for the
person's approval.

### Configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `enable_chat_orchestration_gather_again` | `True` (from 1.0.4; `False` before) | Hold an answer whose check says it states a gap, and ask the planner for a plan that gathers more. |

Admin Settings, Chat Orchestration: **Gather again when the answer states a gap**.

### What a person sees

The page treats the held attempt as it treats any attempt the server goes on from: the turn
stays in progress and ends with one message. The progress line is the existing one for a
further attempt.

### Records

- The turn's record gets an observation on the answer step (`answer_states_gap`, with the
  number of requirements, and from 1.0.83 `outcome` `held`).
- `[ORCHESTRATION_EXECUTOR] Answer held: its check says it states a gap in what was gathered.`
- The planner's revision is logged as every revision is.
- `[ORCHESTRATION_RUNS] No plan gathers more; the held answer is delivered as it stands.`
  From 1.0.96 it has `revision_code` and `revision_rule`, as saved on the attempt.
- From 1.0.96 a revision that gathers nothing new is saved on the attempt as not accepted, with
  code `plan_revision_invalid` and rule `no_new_gather_step`, and the turn's record has the same
  code and rule on its recovery entry. The revision's log line has `held_answer` and
  `new_gather_step_count`.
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
  - three more reasons may be recorded for an answer that is not held: `nothing_new_to_gather`,
    `person_only` and `deliverable_made_by_its_step`;
  - a held answer's report has `gather_again_new`;
  - the held log line has `gap_kinds`, `unread_source_count` and `unused_capability_count`;
  - a revision refused because no new step reads something new has rule
    `gather_reads_nothing_new`.

### Files

- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_claim_check.py` (the gap kinds, from 1.0.132)
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_progress.py`
- `application/single_app/functions_orchestration_plan_successor.py`
- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_recovery.py`
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_settings.py`, `admin_settings_fields.py`,
  `route_frontend_admin_settings.py`, `templates/admin/_panes/chat-orchestration.html`

## Usage

Turn the setting on in Admin Settings. Nothing else changes for a person: ask as before. A
turn whose answer would have said "the sources did not have this" takes one more planning
call, and where the planner finds something to gather, one more attempt.

## Testing and validation

`functional_tests/test_orchestration_gather_again.py` (9 tests):

- The check's field: present only while the setting is on, never set for a requirement that
  is not satisfied, and a reply that contradicts itself is refused.
- Each condition for holding an answer.
- Who writes the next attempt: the planner first, then the same plan.
- Both branches with the real services: a held answer delivered from its saved check with no
  model call, and a revised plan that keeps the completed step and answers again.
- An answer is delivered at once when the setting is off, when nothing follows the attempt,
  and when the check says the answer provided what was asked.

`functional_tests/test_orchestration_stated_gaps_gather_again.py` (6 tests, from 1.0.83, after
test run 18A):

- A requested item the answer gives in part and states as not found in part is `stated_gap`,
  with the answer's statements of what was not found as the reason the planner is given. A
  remark about coverage and a statement a source contradicts are not.
- Which checks give their stated gaps: one that passed or left only what an answer is delivered
  with, never one whose answer is withheld.
- A full turn whose answer states a gap and differs from a source: it is held, the planner
  writes no plan, and the next attempt delivers it from its saved check with the difference in
  the note and no model call.
- A stated gap that is not held, recorded with why on the report, in the turn's record and in
  the log.

`functional_tests/test_orchestration_gather_again_new_gather.py` (7 tests, from 1.0.96, after
test run 19):

- The code of each condition, and the order they are read in.
- `held_answer` in what the planner reads, and the refusal of a plan that only writes the answer
  again, of a completed read copied under a new step ID and of a gather step that is turned off.
- The server step with the real revision: the refusal saved with its code and rule, the turn's
  record and the log fields; a plan with a new gather step accepted.
- The decision on the step's report and in the turn's record.

`functional_tests/test_orchestration_gap_kinds.py` (from 1.0.132, after test run 20):

- The three kinds from the check's items, deliverables and labels.
- The decision for each kind, with and without something new.
- A missing chart drawn again by the answer step.
- A missing file made by its render step on the first attempt.
- A gap only the person can fill delivered on its first attempt, with nothing gathered and no
  other attempt, and the reply's note naming what only the person can give.
- An information gap with nothing new delivered at once.
- An information gap with an unread selected document held, with only a plan that reads it
  accepted.

### Limitations

- Not measured. It has not run through the deployed application.
- If the revised attempt fails and its own retries fail, the turn ends without an answer,
  although the first attempt had prepared one. The held answer is delivered only when no
  revised plan was accepted. The person can still retry.
- If the request's worker is lost between the held attempt and the next one, the held attempt
  stays as a failed attempt. Its message says that Retry delivers the answer as it stands.
- A plan that adds a capability the approved plan does not use, such as a web search after a
  plan that only searched documents, waits for the person's approval (from 1.0.3). The server
  never starts it.
- From 1.0.132 a gap only the person can fill is asked for in the reply's note, never in a form:
  the planning form is asked only before a plan runs, and the planner does not ask before a run
  for something only the person has. A new query over a source already read is no longer a
  reason to hold.
- The page's progress line says that the attempt did not finish, which is the existing text
  for any further attempt.
- A files-only plan, whose answer is a file's content, is not held.
- An answer checked against the application's three requirements (an answer written from
  what is available) that leaves a requested item unaddressed is not held, even when it states
  a gap for another item. There the requested items are one requirement, which is missing, not
  met by a stated gap. The answer is delivered with what is missing stated. An answer checked
  item by item is held for the item it states as not found.
- A gap no source could fill, such as a placeholder code, is held when it is typed as
  information and the attempt left something new. The planner is asked once, and the held answer
  is delivered when it writes no plan.
- A new gather step does not make the gap close. The revised attempt can state the same gap
  again, and it is then delivered with it.
- A web search cannot take an earlier step's result as its query, so a search for something only
  the person's documents name runs with the words the planner wrote. See
  `docs/explanation/fixes/ORCHESTRATION_GATHER_AGAIN_NEW_GATHER_FIX.md`.
