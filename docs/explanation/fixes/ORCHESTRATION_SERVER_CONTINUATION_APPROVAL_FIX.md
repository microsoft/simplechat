# The Server's Next Attempt Records the Server as Its Approver

Version: 1.0.50
Fixed in: 1.0.50

Found in run 16 (build 1.0.28) and confirmed in the 1.0.28 source.

## Issue

When an attempt fails, the server can start the next attempt by itself (`_continue_failed_run`).
Nobody presses anything: the server prepares the attempt and runs it on the failed attempt's
worker. The record of that attempt said otherwise:

- Its approval mode was `manual`, and it was created with state `pending` and status
  `awaiting_approval`.
- When the server started it, `approved_by` became the signed-in person's id and `approved_at`
  the start time.
- In run 16, attempts 2 and 3 of one turn both read mode `manual`, `timeout_seconds` 10 and
  `approved_at` equal to `started_at`. Another continuation was read in `awaiting_approval` for
  about 2 minutes.

### Root cause

`prepare_retry` prepared every next attempt the way it prepares a retry the person asks for:
status `awaiting_approval`, approval mode `manual` and state `pending`, with the rest of the
plan's approval block, its countdown included. The server's continuation called it with
`server_continuation=True`, which only added a mark that the server was about to start the
attempt. The server then started the attempt through the person's run path
(`run_plan(..., chained=True)`), and `claim_plan_run` recorded every claim as the person's
approval: state `approved`, `approved_at` the claim time, `approved_by` the user id.

So the record named the person as the approver of an attempt they never saw. It had the mode
and countdown of a manual retry, and until the claim it read as waiting for the person.

This change does not explain the 2 minutes. The time from the failed attempt's release to
preparing the next attempt, and from there to admitting it, is logged per stage
(`release_wait_ms`, `prepare_ms`, `admission_ms`), and those records were not read for this fix.
Whatever the cause, the attempt no longer holds a waiting state while the server holds it.

## What changed

### The server's approval record

The new module `functions_orchestration_approval.py` writes and reads who approved an attempt.
An attempt the server continues by itself gets its own approval record when it is prepared:

| Field | Value |
| --- | --- |
| `mode` | `automatic_continuation`. A recorded mode only: it is not in `APPROVAL_MODES`, so no request, setting or planner can ask for it |
| `state` | `approved` from the start |
| `approved_at` | When the server prepared the attempt |
| `approved_by` | `system` |
| `inherited_approval` | `{run_id, mode, approved_at}`: the approval a person gave that the attempt continues under |
| `edited`, `floor` | Kept from the plan's approval block, since they describe the plan |

It has no `timeout_seconds`, because nobody is asked.

The module also defines the approval modes and states (`APPROVAL_MODES`, `APPROVAL_STATES` and
their values). `functions_orchestration_schema.py` imports the ones it uses from it. It imports
nothing of the application's, so the schema, recovery and plan revision modules can all import
it without an import cycle.

`inherited_approval` always names an approval a person gave. After an attempt the person ran,
it is that attempt's approval. After an attempt the server started, it is the approval that
attempt continued under. So every automatic attempt of a turn names the root attempt's
approval, or the approval of a later attempt the person ran themselves.

### Preparing the next attempt (`prepare_retry`)

- With `server_continuation=True`, the next attempt is created with status `approved` and the
  server's approval record, on the run record and on its plan. It never has status
  `awaiting_approval` or state `pending`.
- A failed attempt whose record names no approval a person gave is refused with
  `approval_unavailable`, before anything is fenced or written. The failed attempt keeps its
  own retry controls.
- The gates are unchanged. A revised plan that adds a capability or a source to the approved
  plan is refused with `approval_required`, and the server's decision stops on it
  (`needs_approval`, from 1.0.3). The decision also does not continue an attempt that needs the
  person's confirmation (`confirmation_required`) or would run an external-effect step again
  (`external_effect`).
- A retry the person asks for is prepared as before: status `awaiting_approval`, mode `manual`,
  state `pending`.

### Starting it (`claim_plan_run`)

- The server's own start passes `server_continuation=True`, through
  `_run_saved_plan(..., chained=True)` and `_prepare_execution_stream`. That claim is refused with
  `approval_required` unless the record is an attempt the server prepared, recorded as such:
  the `server_continuation` mark, a `retry_of_run_id`, and the same server approval on the
  record and its plan, naming a complete approval a person gave. The claim keeps that approval.
- Every other claim is the person running a plan, and records them as before. That includes an
  attempt the server prepared that the person runs first: the server's approval is replaced by
  the person's (`manual`, `approved_by` the person).
- The approval floor (a step whose capability always needs a person) is met by an automatic
  continuation through the approval it continues under: that approval's mode must be the
  floor's (`manual`). A plan with a floor is saved as manual, so this holds whenever a person
  approved it.
- A conversation send still needs the person's own manual approval:
  `validate_conversation_send_approval` refuses the server's. The server does not continue an
  attempt that would run a send (`external_effect`), so this changes no run.

### An attempt the server could not start

`_release_server_continuation` now calls `hand_back_server_continuation`. Under the record's
ETag, it takes off the `server_continuation` mark and the server's approval, and leaves a retry
that waits for the person: status `awaiting_approval`, mode `manual`, state `pending`.

- An attempt that has started, or is no longer the server's to start, is left as it is
  (`not_pending`).
- Four conflicting writes in a row give `busy`.
- The outcome is logged as before (`release_outcome`).

### Readers

- **Turn ledger.** Each attempt's `started` entry adds `approval_mode`, a closed code, and
  `approval_run_id`: the run whose approval the attempt runs under, its own or the one it
  continues under.
- **Turn record export** (`GET /api/v2/orchestration/turns/<turn_id>/ledger`). Each attempt row
  adds `approval`: `mode`, `state`, `approved_at`, `approver` (`person`, `system`, or null while
  nobody has approved it) and `inherited_approval`. The approver's user id is not in the row.
- **Run reads and listing.** They return the saved approval, so the server's attempts read
  `automatic_continuation`.
- **V2 interface.**
  - The approval types know the recorded mode and `inherited_approval`.
  - `normalizeApproval` keeps `automatic_continuation` and gives it no countdown
    (`timeout_seconds` 0). It keeps `inherited_approval` only on that mode, and only when the
    approval is complete.
  - `planRequiresApproval` is false for it, and a regenerated plan's fresh-review rule no
    longer turns it into a manual plan.
  - The plan card says "Started automatically after the last attempt did not finish, under the
    approval you gave this turn." Its button reads Run rather than Approve.
  - The V2 interface shows no approver, so there was no "approved by" display to change.

### Not changed

- An auto or timed first attempt still records the person who sent the request: their request,
  in the mode they chose, approves it.
- The retry route's `automatic` flag is unchanged. The V2 page does not send it.
- No setting. Ledger entries and the export carry codes, times and run ids, never a user id.

## Files modified

- `application/single_app/functions_orchestration_approval.py` (new).
- `application/single_app/functions_orchestration_recovery.py`: `prepare_retry` and
  `hand_back_server_continuation`.
- `application/single_app/functions_orchestration_plan_revisions.py`: `claim_plan_run` and
  `_require_approval_floor`.
- `application/single_app/functions_orchestration_schema.py`: imports the approval modes and
  states from the new module and re-exports them.
- `application/single_app/route_backend_orchestration.py`: the server's claim,
  `_release_server_continuation` and the export's attempt row.
- `application/single_app/functions_orchestration_execution.py`: the `started` ledger entry.
- `application/single_app/functions_orchestration_turn_ledger.py`: the two new entry fields.
- `application/single_app/config.py`: version 1.0.50.
- `application/v2_ui/src/lib/orchestration.ts`, `application/v2_ui/src/lib/orchestrationPlan.ts`
  and `application/v2_ui/src/components/chat/OrchestrationPlanCard.tsx`.
- `functional_tests/cosmos_response_boundaries.json`: `prepare_retry` re-reviewed. Its body
  changed, but no Cosmos call, response consumer or ETag condition did. Digests are refreshed
  for the other owners in the changed modules.
- `functional_tests/test_orchestration_turn_ledger_recording.py`: the export's attempt row now
  has `approval`.
- `functional_tests/test_orchestration_conversation_context_routes.py`: its stand-in for the
  execution stream takes the new argument.
- `functional_tests/test_orchestration_run6_findings.py` and
  `functional_tests/test_orchestration_run9_findings.py`: they read the plan card's Run button
  text, which now also covers an automatic continuation.
- `functional_tests/test_support/orchestration_research.py` and
  `functional_tests/test_v2_orchestration_approval_persistence.py`: they build the approval
  modes from the approval module's source.
- `functional_tests/test_support/orchestration_workflow_handoff_off_golden.json`: recaptured. Every
  difference is a line number in a log site of the schema module.
- `docs/explanation/release_notes.md` and the generated release notes pages.

## Testing

New `functional_tests/test_orchestration_server_continuation_approval.py`, 7 tests. The first
three run on the real harness: bootstrap, leases, run store and routes.

1. A first attempt the person approved fails, and the server prepares and starts the next one.
   Every write of the next attempt is observed. It is created with status `approved`, mode
   `automatic_continuation`, `approved_by` `system` and the first attempt's approval inherited,
   and no write saves `awaiting_approval`. The ledger's `started` entries, the export's
   `approval` rows and the run listing say the same.
2. A retry through the retry route waits as a manual retry, and running it records the person.
3. The server's start is refused. The attempt goes back to the person as a manual retry, and
   their run records them.
4. Which approval is inherited. None is inherited from a record nobody approved, or from a
   server approval that names no complete grant.
5. Which records the server may start, and what the person's run of one records.
6. The approval floor holds through the inherited approval.
7. A conversation send refuses the server's approval.

New `functional_tests/test_v2_orchestration_automatic_continuation_approval.mjs`, 3 tests, runs
the V2 plan normalization. An automatic continuation has no countdown and nothing to approve.
The fresh-review rule does not make it manual. Only a complete approval of the person's is read
as the one it continues under.

Before Development was merged in, 51 targeted files were run, one pytest process per file, and
all passed. `test_orchestration_turn_ledger_recording.py` passed once it expected the export's
new `approval` key. The files include `test_orchestration_server_continuation.py` and the turn
ledger and progress ledger tests. They also cover wider plan approval, approval floor,
continuation, plan revision, recovery, planning persistence, one-turn and conversation send. The
rest are the workflow and harness route tests, the Cosmos response contract and search result
integrity tests, and the run 7, 8, 12, 13 and 14 findings tests. `prepare_retry`'s evidence test
in `test_task_completeness_runtime.py` passed too.

After Development (1.0.39) was merged in, 12 files ran again and all passed: the new and changed
tests, the server continuation tests, the orchestration Cosmos response contract tests, the
progress ledger and planning persistence tests, and the Cosmos boundary, release notes and
version guard tests.

The 12 V2 node test files that load the plan helpers pass (109 tests), and so does the V2 type
check. `scripts/check_cosmos_response_boundaries.py` reports no gaps.

## Validation

| | Before | After |
| --- | --- | --- |
| Next attempt the server starts, as created | `awaiting_approval`, `manual`, `pending` | `approved`, `automatic_continuation` |
| Its `approved_by` | The person's id, written at the start | `system`, written when it is prepared |
| Its `approved_at` | The start time | The time it was prepared |
| The approval it continues under | Not recorded | `inherited_approval`: the run, mode and time of the person's approval |
| Countdown | The plan's (`timeout_seconds` 10 in run 16) | None |
| Ledger `started` entry | Run, attempt, the attempt it follows | Adds `approval_mode` and `approval_run_id` |
| Export attempt row | No approval | `approval`, with `approver` `person` or `system` |
| An attempt the server could not start | Mark removed; a manual retry | Mark and server approval removed; a manual retry |
| A retry the person asks for | Manual; records the person | Unchanged |

Not yet measured by a run in the deployed app.
