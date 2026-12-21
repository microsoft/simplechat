# Runs Waiting on Their Person No Longer Hold the Scheduler

Version: 1.0.324
Fixed in: 1.0.324

## Issue

The orchestration scheduler continues paused chat runs without a browser. Every 30 seconds it
reads the four oldest runs that match its query (`enumerate_due_runs`,
`SELECT TOP 4 ... ORDER BY c.updated_at ASC`), with no paging, and works on each one.

A run that waits on its person for an agent's own question or for an action's credentials
matched that query, but the scheduler can do nothing for it until its deadline. The person's own
answer continues it, through their signed-in request. So each pass selected it, left it as it was
(`owned_or_not_due`), and wrote nothing. Its `updated_at` never moved, so it kept its place at the
front of the scan. Four such runs filled every pass, and every due run that paused after them was
not selected until the oldest of them reached its deadline. For a person wait that is the run's
limit plus up to 24 hours of credited waiting.

A run whose results need the person's session (`continuation_requires_session`) was deferred the
same way (`session_required`). The request that started it retries it every 30 seconds at most,
and each try writes it, so such a run held the scan only after that worker was lost.

What the held runs were waiting for:

- a step waiting on a native calculation, or on a quick saved-workflow run started from chat,
  after the person closed the page;
- the server's own form once it expired (completed as "continue without");
- an answer whose message was not saved (publication repair);
- the close of a run at its deadline.

Scheduled workflows' own runs are not in this scan. The workflow worker has its own, which is not
changed here.

This was tracker item 9 of the run 25 follow-ups. Run 26 added scheduled workflows and agent
steps that ask the person, which made it likelier.

## Root Cause

Since 1.0.268 one typed field takes a run out of the scan until a time: `scheduler_not_before`.
The close that pauses a run wrote it only when the run waited on nothing but the server's own
forms (`run_form_waits`). The run then left the scan until the form ended.

Every other run that only its person can move got no value. The query let it through, and the
pass could only defer it.

## Fix

The pause records, for every paused run, when the scheduler can next do something for it. The
value comes from saved, typed fields of the run (the wait kinds in `pending_results`,
`step_field_requests`, `continuation_requires_session`, `execution_deadline_at`,
`credential_wait_seconds`, `credential_wait_started_at`), never from step text.

| The paused run | `scheduler_not_before` |
| --- | --- |
| Waits on the person only for its own forms | When the forms end, or never when what is left needs the session (unchanged from 1.0.268) |
| Waits on the person for anything else: an agent's question, credentials, or a form beside one of those | The moment its deadline is passed |
| Waits on nobody, and its results need the session | Its deadline |
| Anything else (a calculation, a quick run, a file) | None: due at once, as before |

```mermaid
flowchart TD
    A[A run pauses] --> B{Does it wait on its person?}
    B -- "Only for its own forms" --> F[Skipped until the forms end, or for good if the session is needed]
    B -- "For an agent's question or credentials" --> D[Skipped until its deadline is passed]
    B -- No --> C{Do its results need the person's session?}
    C -- Yes --> D
    C -- No --> E[Due at once: the scheduler checks its calculation, quick run or file]
    D --> G[At the moment, the scheduler closes it as timed out]
    F --> H[The scheduler completes the expired form]
    A2[The person stops the run] --> S[Looked at on the next pass, whatever the moment]
```

**The moment a deadline is passed** is `execution_timeout_at` in `action_credential_deadline.py`,
beside `execution_deadline`. While a person wait is under its 24-hour bound, the credited time
grows as fast as the clock, so the deadline moves away as fast as it is approached. Once the
bound is reached it stands still. The moment is therefore:

- the deadline plus what was credited, when that is already 24 hours or more, or when the wait
  began after the deadline;
- otherwise the deadline plus 24 hours.

A test holds this to `execution_deadline` itself: passed at the moment, not one second before,
and at every later time.

**Written at every pause.** Before, the field was written only when it had a value. Now each pause
writes the value it computes, None included, whenever the run holds one. An earlier pause's moment
cannot outlive the pause that set it.

**Cleared by every claim.** The moment belongs to the wait, and a claim ends the wait. The claim for
a calculation or a quick run (`claim_waiting_continuation`) did not clear it; now it does, as
`claim_run_continuation` already did. The signed-in request continues a session-only run through
that claim. If its worker is lost, for example in a deployment, the scan selects the run as soon as
its lease ends, as it did before this change, and not only at its deadline.

**What stays the same.** The query is unchanged. A run the person stopped is still looked at
whatever its moment. The scheduler does no less than before for
the excluded runs: before their deadline it could only defer them.

**A record for each deferral.** Every run the scheduler selects and cannot move now sends
`[ORCHESTRATION_RUNS] The scheduler selected a run it could not continue.` with its typed
`deferral_state` (`owned_or_not_due`, `session_required`, `waiting_outputs`, `workflow_replay`).
It is a harness summary record, sent whether or not Orchestration Harness Telemetry Logging is
on. After this fix it should be rare. Before, a deferral wrote no record, so telemetry could not
show the hold.

A waiting run with only files left (`waiting_outputs`) is still selected and deferred. Its
answer may still need to be published when it pauses, so the scheduler must be able to reach it.
It is short-lived, and the new record now shows how often it happens.

## Files Changed

| File | Change |
| --- | --- |
| `application/single_app/action_credential_deadline.py` | `PERSON_WAIT_KINDS`, `person_waits`, `execution_timeout_at` |
| `application/single_app/functions_orchestration_field_requests.py` | `scheduler_not_before` gives person waits and session-only runs their moment |
| `application/single_app/functions_orchestration_execution.py` | The pause writes the moment it computes at every pause |
| `application/single_app/functions_orchestration_recovery.py` | `claim_waiting_continuation` clears the moment |
| `application/single_app/functions_orchestration_scheduler.py` | `_Tick.deferred` sends the deferral record; query comment |
| `application/single_app/functions_appinsights.py` | The deferral record is a harness summary record |
| `functional_tests/test_orchestration_scheduler_person_waits.py` | New |
| `functional_tests/test_orchestration_harness_routes.py`, `test_orchestration_run14_findings.py` | Read the deferral through its helper |
| `functional_tests/test_workflow_plan_replay_boundaries.py` | A deferred replay sends the deferral record and nothing else |
| `functional_tests/cosmos_response_boundaries.json` | Module digests; `HarnessExecution._finalize` and `claim_waiting_continuation` reviewed |

## Measurements

**Method.** The production `enumerate_due_runs` runs over the functional tests' query double,
which applies the query's filter and order. Each 30-second pass selects the top four. A selected
person-waiting run before its deadline is left unwritten, as the deferral did; at its deadline it
is closed and leaves the scan. The blocking runs paused at even intervals over the 24 hours before
the due run, each with a one-hour run limit plus the 24-hour credit. The due run paused one second
before the first pass. This measures selection order only, not Cosmos latency.

Passes until the due run is selected:

| Older person-waiting runs | Before: passes | Before: wait | After: passes | After: wait |
| --- | --- | --- | --- | --- |
| 0 | 1 | 0 s | 1 | 0 s |
| 1 | 1 | 0 s | 1 | 0 s |
| 3 | 1 | 0 s | 1 | 0 s |
| 4 | 122 | 1.0 h | 1 | 0 s |
| 5 | 698 | 5.8 h | 1 | 0 s |
| 40 | 2714 | 22.6 h | 1 | 0 s |
| 50 | 2772 | 23.1 h | 1 | 0 s |
| 400 | 2974 | 24.8 h | 1 | 0 s |
| 4000 | 3000 | 25.0 h | 1 | 0 s |

With four blocking runs the wait is one hour only because the oldest of them reached its deadline
an hour in. Four runs that paused at the same time hold the scan for the whole 25 hours.

**By number of users.** This assumes 5 orchestrated turns per user per day and 1% of person waits
left unanswered. Each lives about a day, so the live count is about the daily rate. Both figures
are assumptions, not measurements.

| Users | Unanswered person waits alive | Before: longest wait of a due run | After |
| --- | --- | --- | --- |
| 1 | 0.05 | none | none |
| 10 | 0.5 | none | none |
| 100 | 5 | 5.8 h | none (first pass) |
| 1,000 | 50 | 23.1 h | none (first pass) |

**Database calls per pass.** These were counted on the production tick in the functional test
harness, with 4 and with 40 older runs waiting on credentials, and no files due (a throwaway
counting wrapper on the run and conversation containers, not committed):

| Older person-waiting runs | Before: queries | Before: point reads | After: queries | After: point reads |
| --- | --- | --- | --- | --- |
| 4 | 2 | 16 | 2 | 0 |
| 40 | 2 | 16 | 2 | 0 |

Each deferred run cost four point reads: the conversation and the run when it was read, and both
again when its claim was refused. While the scan was held, that was 16 reads every 30 seconds,
46,080 a day, spent on runs it could not move. The two queries are the due-run scan and the
deletion-enrollment scan, and both are unchanged.

**On a real case.** Run 25's OWEB-06 waited 218 seconds on an agent step's own question, with
results that needed the session and no form of the server's. Its saved run has no
`scheduler_not_before`, so each of the about seven passes in that wait selected it and left it.
Rebuilt from its saved times, its pause now records `2026-12-16T20:00:01.602625+00:00`: its
deadline plus the 24-hour bound. The deadline function is passed at that moment and not one second
before. The test `test_the_shape_of_a_run_that_waited_on_an_agents_own_question` keeps those times
and nothing else of the run. The wait's kind is inside the run's encrypted wait record. It is
known from typed fields: 218 credited seconds (only credentials and questions are credited), no
form of its own, and the waiting step an `agent_invoke`.

OWEB-06's continuation has a submission id that starts `scheduler_`. Every claim made through
`claim_run_continuation` has that prefix, including the person's own. Only the person's answer
route passes the question's id, so the scheduler never continues an answered question. Excluding
these runs takes nothing from it.

## Validation

- `test_orchestration_scheduler_person_waits.py`:
  - the moment against `execution_deadline` over 50 combinations of credit, start and wait kind;
  - the value for every typed wait shape;
  - OWEB-06's shape;
  - a real pause on credentials through the production executor: its moment is written, a pass
    before it selects nothing and writes nothing, the scan takes it one second after;
  - a stop is looked at whatever the moment, and its close keeps no moment;
  - a real calculation pause that needs the session, claimed by the signed-in request and then lost:
    the scan selects the run when its lease ends and the scheduler continues it (without the clear,
    it is not selected);
  - 4 and 40 older runs waiting on an agent question, on credentials, or needing the session, with
    the due run selected on the first pass;
  - the state before this change: the same runs fill three passes, each deferred, unwritten and
    recorded.
- Existing files, each in its own process, all passing:
  - `test_orchestration_harness_scheduler.py` (215);
  - `test_orchestration_step_field_form.py` (30);
  - `test_orchestration_field_request_at_call.py` (98);
  - `test_orchestration_continuation.py` (41, 1 expected failure);
  - `test_orchestration_output_wait_run_lease.py` (9);
  - `test_orchestration_harness_routes.py` (169);
  - `test_orchestration_run14_findings.py` (3);
  - `test_action_credentials_orchestration_continuation.py` (32);
  - `test_orchestration_paused_run_page_continuation.py` (19);
  - `test_telemetry_logging_switches.py` (5);
  - `test_workflow_plan_replay_boundaries.py` (15);
  - `test_orchestration_cosmos_response_contract.py` (34);
  - `test_orchestration_initial_claim_recovery.py` (45);
  - `test_orchestration_native_infrastructure_runtime.py` (22);
  - `test_orchestration_output_deletion_pipeline.py` (28);
  - `test_workflow_chat_execution.py` (38).
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps after the refresh.

**Not verified.** The hold was not seen in telemetry, because a deferral wrote no record before.
Run 27 can count the new record. The close of a run at the moment was not run end to end: the
saved deadline is bound into the run's checkpoint, so it cannot be moved back in a test. That close
is the existing timeout close.
