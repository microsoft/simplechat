# Orchestration: Five Planned Items Built in 1.0.2

Version: 1.0.2
Implemented in: 1.0.2

## Overview

Five open items of the orchestration loop proposal
([ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md), section
5.1) are built in this version. None is behind a setting.

| Item | Before | Now |
| --- | --- | --- |
| 75 | A revised plan that reached for a capability or a source outside the approved plan was refused, and the turn ended | The planner is told once. A plan that still adds to the approved one is kept, and runs when the person starts it |
| 61 | A request sent while the turn before it was still being worked on was refused, and the person had to send it again | The page sends it again when that turn has finished |
| 87 | A text-reading step given a spreadsheet beside its documents was refused | It reads the documents and reports the spreadsheet |
| 76 | A question whose plan was approved by hand kept "waiting for review" as its saved status after its run ended | It says the run started and how it ended |
| 74 | The server step that asks the planner for a revised plan had no test of its own | It has one |

Dependencies: the reactive loop, one run per turn and plan revision, which are on by default.

## Technical specifications

### A revised plan that adds to the approved plan (item 75)

Decided 18 November 2026 (section 4, decision 1): a change inside the approved scope
continues without sign-off, and scope growth waits for the person.

- `check_successor_plan` takes a dict to fill (`wider`). With it, a capability the approved
  plan does not use and a source outside the approved plan and the person's selection are
  recorded and not refused. Without it, as for a plan the server writes itself, both are
  refused as before.
- A step that acts outside the conversation, or runs only when a person starts it, is
  refused either way (`step_needs_approval`). Approval of such a step is not built.
- `PlanRevision.check` tells the planner once (`plan_adds_to_the_approved_plan`, with the
  capabilities and sources by name and the capabilities the approved plan uses). A plan
  inside the approved plan runs as the next attempt without anyone being asked, so the
  planner is given the chance to write that plan first. A plan that still adds then stands.
- The accepted plan is saved on the failed attempt with what it adds
  (`plan_revision.wider`). When it is read back it stands only if what it adds is exactly
  what was saved.
- `recovery_projection` says `revised_plan_needs_approval` and `revised_plan_adds`: the
  capability names and how many sources. No document identifier is sent.
- `automatic_continuation` returns no decision for such an attempt (`needs_approval`). The
  server step that follows a failed attempt stops there, and `prepare_retry` refuses a
  server-started attempt of it (`approval_required`).
- The page shows what the plan adds and a button, "Run the revised plan". Pressing it is
  the approval: it is the existing request a person makes to continue from saved work.

### A request that waits its turn (item 61)

- The server admits one turn of a conversation at a time and refuses the next with
  `turn_in_progress` before anything of it is saved. That is unchanged.
- `planOrchestration` in `application/v2_ui/src/lib/orchestration.ts` sends the request
  again every 4 seconds while it is refused for that reason, for up to 20 minutes, and says
  once where planning progress is shown that the request is waiting. Stopping the request
  ends the wait. After 20 minutes the server's refusal is shown.
- Nothing is held on the server and no worker waits.

### A text-reading step reads what it can (item 87)

- `_readable_narrative_sources` in `functions_orchestration_adapters.py` returns the
  sources a document analysis or comparison step can read as text, and one sentence that
  counts and names the others.
- The sentence is given to the analysis and kept with its result as a limitation, so the
  answer can say which files were not read.
- A step with nothing it can read is refused as before (`narrative_sources_required`). So is
  a comparison whose first document cannot be read as text.
- A source the person may not read is never passed over as one that cannot be read.

### A question approved by hand (item 76)

- `mark_planning_run_started` in `functions_orchestration_planning.py` sets a question that
  is waiting for review to running when its run is prepared for execution. The end of the
  run is then settled on the question as for a plan the server started.
- Once the run has started the plan is no longer one to review. Planning the question
  again goes through the run's own retry, as for a plan the server started.

### Files

- `application/single_app/functions_orchestration_plan_successor.py`
- `application/single_app/functions_orchestration_recovery.py`
- `application/single_app/functions_orchestration_progress.py`
- `application/single_app/functions_orchestration_planning.py`
- `application/single_app/functions_orchestration_adapters.py`
- `application/single_app/route_backend_orchestration.py`
- `application/v2_ui/src/lib/orchestration.ts`
- `application/v2_ui/src/components/chat/OrchestrationRecoveryNotice.tsx`

## Usage

Nothing to enable. A person sees two changes:

- After a failed attempt, the notice under the reply may say that a revised plan is ready
  and what it adds. It runs only if they press "Run the revised plan".
- A message sent while the request before it is still being worked on shows "Waiting for
  the request before this one to finish." and is then planned.

## Testing and validation

- `functional_tests/test_orchestration_wider_plan_approval.py` (4 tests).
- `functional_tests/test_v2_orchestration_request_waits_its_turn.mjs` (5 tests): the real
  plan request with only HTTP replaced.
- `functional_tests/test_orchestration_open_items_76_87.py` (2 tests).
- `functional_tests/test_orchestration_revise_failed_plan_step.py` (1 test, item 74).
- `functional_tests/test_orchestration_plan_revision.py`: the end-to-end revision test now
  expects the planner to be told once that its plan adds to the approved one.

Limitations:

- A plan that adds a step which acts outside the conversation is still refused.
- The wait for a turn is the page's. A client that does not wait is refused as before.
- None of this is measured until a test run through the application.
