# Orchestration Plan Revision After A Failed Attempt

Version: 1.0.248
Implemented in: 0.261.552

## Overview

A **turn** is one message from a person and everything the server does to answer it. An
**attempt** is one run of the turn's plan. When an attempt fails, the server may start
another without asking. That is the reactive loop.

Until this version the server had three ways to follow a failed attempt, each written by the
server from the failed attempt alone:

1. The approved plan again, from the step that failed.
2. An answer from partial search results.
3. A file's content written as the reply, where only the file could not be made.

A turn whose calculation, search or analysis step failed, and whose plan would fail the same
way again, ended with no answer.

With this version the planner can be asked for the plan that follows. It is given how every
step of the attempt ended and writes a plan that keeps the completed work.

Dependencies: the reactive loop (`enable_chat_orchestration_reactive_loop`). The turn ledger
records the planner's calls where it is on.

## Technical Specifications

### One successor, three writers

A failed attempt has one kind of successor: **a plan, and the completed steps it keeps**.
The plan has one of three writers.

| Writer | When | Cost |
| --- | --- | --- |
| The approved plan itself | While running it again can still make progress | None |
| The server | Where it can write the plan from the failed attempt alone (2 and 3 above) | None |
| The planner | Otherwise | One planning exchange |

`automatic_continuation` in `functions_orchestration_progress.py` is the one place that
chooses. Its decisions are `retry`, `available_information` (a plan that is not the approved
one and is ready now) and `revise_plan` (no such plan exists yet, so the planner is asked).

The server's own plan is taken first wherever there is one, because it costs no model call.
The planner is the general case.

### What the planner is given

The planner's request carries a `plan_revision` object, built by `PlanRevision.context()` in
`functions_orchestration_plan_successor.py`:

| Field | Content |
| --- | --- |
| `approved_plan` | The plan as it was approved |
| `attempt` | The attempt's number, the next one's, and the last one the turn may have |
| `completed_steps` | Each completed step, its outputs, and whether its result is complete or partial |
| `failed_steps` | Each failed step with its failure in the application's words, and the finding its author was last given |
| `steps_not_run` | Steps that did not start, or that run again in a new attempt (a file is rendered anew) |
| `deliverables` | Every deliverable the approved plan undertook |
| `calculation_required_for` | From 1.0.176, when the approved plan required one: the documents it required a calculation for, by mode |

The finding of a failed step is the code and rule the turn ledger holds for it. For a
calculation it is also the finding itself, read from the step's own authoring record. A
finding too large to show whole is named by its code and never cut.

A failed step can also carry an `observation`: what the step itself found, with a closed
code. From 1.0.222 a calculation that ended on its author's own statement that no program
can compute it carries that statement as its observation (`author_statement_stands`):

| Field | Content |
| --- | --- |
| `kind` | What the author said is missing: `operation`, `column`, `dataset`, `limit`, `rule`, or `not_named` |
| `name_checked` | The name the server checked, when the author gave one |
| `server_check` | What the server's check established, one closed value per kind |
| `author_reason` | The author's reason, at most 800 characters |
| `author_reason_is` | `the_author_s_own_words_not_checked_by_the_server` |

Such a step shows no finding: the statement was never given to its author, so no finding's
code is put around it.

The instructions added to the planner's prompt describe this object and what the server
accepts back. They name no fault. What went wrong is data in the object.

### What the planner returns

A plan, through the same planning call, schema checks and bounded correction as a first
plan. Two things are the server's:

- **A completed step is the saved one.** The planner names it by step ID. Whatever the reply
  holds under that ID is replaced by the saved step, and every kept step is in the plan
  whether or not the reply named it.
- **A step that runs now has an ID of its own.** A step the reply gives the ID of any other
  step of the approved plan is renamed, and every binding to it follows.

The planner lists in `not_delivered` the deliverables its plan does not deliver.

### At a gap the answer states (from 1.0.145)

The same revision decides whether another gather can fill a gap an answer states
(`docs/explanation/features/ORCHESTRATION_GATHER_AGAIN.md`). It is asked while the answer step
waits, not after the attempt ends, and `plan_revision` then also has `gap`: the answer step,
each requirement the answer met only by stating what was not found with the check's reason,
the round, and the reasons a `cannot_be_filled` reply may give. Each completed step also shows
how many sources it returned. From 1.0.253 `gap` also has every statement of what was not found,
how each input of the answer was read, and the turn's earlier rounds.

The planner replies with one of:

- a plan whose steps to run now include a gather step that is not a completed step again.
  A plan without one is refused inside the correction (`no_new_gather_step`), with the
  completed gather steps and the other reply named;
- `{"kind": "cannot_be_filled", "reason": ...}`, with `sources_read_in_full`,
  `not_in_reachable_sources` or `needs_the_person`. Any other reason is corrected
  (`cannot_be_filled_reason_invalid`). The prepared answer is then delivered as it stands.

### The one check

`check_successor_plan` is passed by every successor plan that is not the approved plan,
whoever wrote it. The server's own plans are checked by it too.

| Rule | Refused when |
| --- | --- |
| `completed_step_missing`, `completed_step_changed` | A kept step is absent, or differs from the step that ran |
| `step_needs_approval` | A step that runs now acts outside the conversation, or runs only when the person starts it |
| `capability_outside_approved_plan` | A step that runs now uses a capability the approved plan does not use (writing from results is always allowed) |
| `source_outside_approved_plan` | A step names a source that is neither in the approved plan nor selected for the request |
| `deliverable_dropped` | A deliverable is neither planned nor listed in `not_delivered` |
| `deliverable_changed`, `not_delivered_is_planned` | A deliverable changed kind or format, or is listed both ways |
| `calculation_requirement_dropped` | From 1.0.176: a document the approved plan required a calculation for (`calculation` or `calculation_answer`) is no longer required in one |

The planner's own reply is also checked for `not_delivered_unknown`, `not_delivered_invalid`,
`nothing_to_run` and `completed_results_not_reusable` (a completed step that preparing the
next attempt could not reuse under this plan).

A refusal names the rule and the steps, capabilities, sources or deliverables it is about.
The planner is told through the same correction as for any refused plan, at most as often as
a first plan is corrected.

### How the plan becomes the next attempt

1. An accepted plan is saved on the failed attempt as `plan_revision`, with a digest.
2. From then on the failed attempt gives that plan as the plan that follows it. The existing
   continuation checks compare the next attempt with the plan its parent gives, so nothing in
   them changed.
3. The next attempt is prepared and run by the same fenced code as a server-written
   continuation. Kept steps are reused from their checkpoints and not run again.

The saved plan is checked again every time it is read. A plan that was changed where it is
stored, or an attempt whose saved steps changed, gives no plan.

A revision is asked for once per attempt. One that is not accepted is saved as that, with
the code and rule that refused it, so the server does not ask again and no reader counts the
turn as going on.

### What the reply says

- A reply states only what a step result establishes. The revised plan's answer step reads
  step results, and the answer check runs on it as on any answer.
- Each deliverable listed in `not_delivered` is stated after the answer: "Not delivered:
  ... The work it depends on did not complete."

### Bounds

- A revision is one of the turn's attempts, inside the round limit
  (`chat_orchestration_max_recovery_rounds`) and the turn's call budget.
- A failed step that acts outside the conversation is never followed, and neither is an
  attempt that needs the person's confirmation.
- The planner does not ask a question in a revision. At a gap it may say that no gather can
  fill it (from 1.0.145); that is a typed reply, not a question.

### Records

| Record | Content |
| --- | --- |
| Turn ledger | An `attempt_outcome` observation when the planner is asked, the planner's calls and each refusal with its rule, and a `revise_plan` recovery entry that says accepted or not accepted |
| Log | `[ORCHESTRATION_RUNS] The planner was asked to revise a failed attempt's plan.` with the outcome, the refusing code and rule, counts of kept, new and not delivered, and the time taken |
| Log | `[ORCHESTRATION_PROGRESS] Progress recorded.` with recovery `revise_plan` for the attempt that follows |
| Log | From 1.0.145, at a gap: `[ORCHESTRATION_RUNS] The planner decided about a gap the answer states.` with the outcome, the round and counts; the turn ledger has a recovery entry on the answer phase |

All are codes and counts. No part of a plan or a finding is logged.

### File structure

| File | Role |
| --- | --- |
| `functions_orchestration_plan_successor.py` | `PlanRevision`, `check_successor_plan` |
| `functions_orchestration_progress.py` | The decision, `automatic_continuation`, and the setting |
| `functions_orchestration_recovery.py` | The saved revision as the plan that follows; `recovery_projection` fields `can_revise_plan` and `revised_plan_ready` |
| `functions_orchestration_planner.py` | The revision input, its instructions, the check inside the correction loop |
| `functions_orchestration_plan_editing.py` | The planner's context, built as for a plan edit |
| `functions_orchestration_attempt_follow.py` (until 1.0.413 `route_backend_orchestration.py`) | `_revise_failed_plan`, called when the server follows a failed attempt; from 1.0.145 `_decide_gap`, called by the answer step at a gap |
| `functions_gap_loop.py` | From 1.0.145: the replies at a gap, their reasons, and the rounds of the gap loop |
| `functions_orchestration_deliverables.py` | The "Not delivered" line |

## Usage Instructions

Admin Settings, Chat Orchestration: **Revise the plan after a failed step**
(`enable_chat_orchestration_plan_revision`). It has no effect unless **Recover from step
failures** is on.

It is **on by default**, by the project owner's decision of 3 December 2026. No test run had
measured it when it was turned on. Turning it off returns a failed attempt to the three
successors the server had before.

It is not one of the settings an upgrade once turned on: no deployment holds a stored off
for it, and an administrator who turns it off keeps that choice.

An example. A plan searches a policy, calculates overpayments from two tables, writes an
answer and renders a workbook. The calculation fails twice on the same finding.

- Before: the turn ends with "I couldn't complete this request."
- Now: the planner is given the finding. It plans the calculation another way over the
  same tables, and every deliverable stays. The search is not run again.
- From 1.0.176, when the approved answer required a calculation over those tables (a
  `tabular_requirement` in mode `calculation` or `calculation_answer`), it may not instead
  answer from the policy search or the prepared rows: that requirement stays
  (`calculation_requirement_dropped`). Until then a
  revision could, and in run 22 (TRE-10) one answered from the prepared rows with figures of
  the composing model's own. If the calculation keeps failing, the turn ends failed at the
  round limit. See `RUN22_RETRY_KEEPS_CALCULATION_FIX.md`.
- From 1.0.248, when the answer step itself was refused for what its inputs are, the planner
  is given the condition: the documents the step needed, the ones that reached it and what each
  input reads. A revision that would meet the same condition is returned to the planner, even
  with another instruction or other input names. See `RUN25_TABLE_REACH_FIX.md`.

## Testing and Validation

`functional_tests/test_orchestration_plan_revision.py` (11 tests):

- What the planner is given, including a finding and one too large to show.
- A kept step is the saved one; a step that runs now gets its own ID.
- A revised plan that changes a completed step, drops a deliverable without stating it,
  names a source or capability outside the approved plan, or adds a step that acts outside
  the conversation is refused, with the names.
- The plans the server writes itself pass the same check.
- The decision: the setting off, a stall, a step that repeats, the server's plan first, a
  saved revision, the round limit, an external action, a needed confirmation.
- The whole path on the real services: a calculation over a column the file does not have
  fails, the planner's first revision is refused for a capability outside the plan and
  corrected, the next attempt reuses the completed step, runs the corrected calculation
  and replies.

Limitations:

- Not measured. No run of the test set has been made with it.
- A plan wider than the approved one is refused. Pausing for the person's approval of it is
  not built (open item 75 of the loop proposal).
- A failed step that acts outside the conversation ends the turn as before.
- The end-to-end test asks the planner through the function the server step calls to build
  the planner's request (`build_plan_edit_outcome` with action `revise`). The server step
  itself, which runs after a real failed attempt (`_revise_failed_plan`), is not run by a
  test; the next run through the application is its first run (open item 74).
- The page shows the turn as going on while the planner is asked, as it does for any next
  attempt. It has no text of its own for a revision.
