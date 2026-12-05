# Gather Again When the Answer States a Gap

Version: 1.0.4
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
| Check | The answer check returns, for each requirement, how it was met: `answer`, `stated_gap` or `not_met`. The field is in the check's reply schema and its policy text only while the setting is on. | `functions_task_completeness.py` |
| Hold | The step that writes the turn's answer passed its check, and a requirement is `stated_gap`. If the attempt was admitted (below), the step ends with `answer_states_gap`. The answer and its check stay saved with the step. | `functions_orchestration_composition.py` |
| Ask | The server follows the attempt as it follows any attempt that ended on a step failure. For this failure it asks the planner first. The planner is given the plan, how each step ended, and for the answer step the requirement and the check's reason. | `functions_orchestration_progress.py`, `route_backend_orchestration.py` |
| Gather | An accepted plan keeps every completed step, adds steps, and writes the answer again. It passes the check every plan that follows an attempt passes: only capabilities and sources of the approved plan, nothing that acts outside the conversation. | `functions_orchestration_plan_successor.py` |
| Deliver | When no plan is accepted, the approved plan is run again from the answer step. That step reads its saved check, which passed, and delivers the held answer. No model is called. | `functions_orchestration_recovery.py` |

Nothing is decided from the wording of the answer or of the request. The one judgment is the
answer check's, and it is a field of its reply.

### When an attempt may hold its answer

All of these are facts the server holds before the answer step runs
(`gather_again_admitted`):

- The setting is on, with the reactive loop and the planner's revision, and at least one more
  attempt is allowed (`chat_orchestration_max_recovery_rounds`).
- It is the turn's first attempt. The planner is asked once per turn.
- The request's worker follows the attempt when it ends. An attempt the scheduler resumed is
  followed by nobody, so it delivers its answer as before.
- The plan has a step that gathers.
- No step of the plan acts outside the conversation or runs only when the person starts it.
  The server never runs such a step again by itself.

Only the step that writes the turn's answer is held. A step that prepares content for a file
is not.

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
  number of requirements).
- `[ORCHESTRATION_EXECUTOR] Answer held: its check says it states a gap in what was gathered.`
- The planner's revision is logged as every revision is.
- `[ORCHESTRATION_RUNS] No plan gathers more; the held answer is delivered as it stands.`
- The held attempt is saved with status `failed` and failure code `answer_states_gap`. A count
  of failed runs includes it; the code tells it apart.

### Files

- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_progress.py`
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

### Limitations

- Not measured. It has not run through the deployed application.
- If the revised attempt fails and its own retries fail, the turn ends without an answer,
  although the first attempt had prepared one. The held answer is delivered only when no
  revised plan was accepted. The person can still retry.
- If the request's worker is lost between the held attempt and the next one, the held attempt
  stays as a failed attempt. Its message says that Retry delivers the answer as it stands.
- The planner can add only capabilities the approved plan already uses. A plan that searched
  documents and never the web cannot be sent to the web.
- The page's progress line says that the attempt did not finish, which is the existing text
  for any further attempt.
- A files-only plan, whose answer is a file's content, is not held.
