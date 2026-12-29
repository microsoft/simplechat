# Orchestration: Waiting Runs, Their Continuation And Their Records

Version: 1.0.42
Implemented in: 1.0.19
The file's run counts in the wait limit from: 1.0.42

## Overview

This version builds four open items of section 5.1 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md). Each one
either left a run waiting with nothing advancing it, or left the run's record unclear.

| Item | Before | From 1.0.19 |
| --- | --- | --- |
| 28 | Only the worker of the request that started a paused run that needs the person's session could continue it. When that worker was lost (a restart, a deploy or a scale event), nothing continued the run, and its deadline closed it as `run_timeout`. The continuation also used the identity captured when the run started. | The run read says when nothing is advancing such a run. The run's own page then asks a signed-in route to continue it, using the session as it is at that moment. |
| 70 | A run waited until its deadline on a file nothing was working on: 49 minutes in one turn on 0.261.514. The log did not say what the run was waiting on. | A file that is due for an attempt, but that nothing claims for two of its leases, fails with `output_wait_limit`. The planner's revision is given that code. The log says what a waiting run is waiting on. |
| 23 | An offer of a next attempt was recorded two or three times for the same run, and again when the conversation was opened later. | Each record says which path wrote it, with the failed attempt. The end of the attempt's stream records its decision once. A read of the run records it only until that decision is saved. |
| 45 | The logs showed how each plan ended, but not what the planner had chosen to read. | One record per accepted plan gives each step's capability and its kinds of source, as counts. |

Item 92 is a fix in the same version: a research step that ended when one of its searches
failed. See
[ORCHESTRATION_RESEARCH_FAILED_SEARCH_FIX.md](../fixes/ORCHESTRATION_RESEARCH_FAILED_SEARCH_FIX.md).

**Dependencies**

- Chat orchestration (`enable_chat_orchestration`).
- The reactive loop (`enable_chat_orchestration_reactive_loop`). Where it is on, a failed
  attempt of a continued run is followed by its next attempt.
- One run per turn (`enable_chat_orchestration_one_turn`). Where it is on, the last frame of
  a continued run's failed attempt says whether its turn goes on, as on the first request's
  stream.

No setting is added.

## Technical Specifications

### A paused run continued by its page (item 28)

**How a run pauses.** A run pauses while a step's work is still pending, for example a file
being rendered or an external agent's result. The scheduler resumes paused runs, but it has no
session.

Some runs keep results that are authorized against the person's session
(`continuation_requires_session`). The scheduler cannot resume those, so it leaves them alone
(item 83). From 1.0.324 its query skips them until their deadline, as it skips runs waiting on an
agent's question or on credentials, so they never take a place from a run it can continue
([ORCHESTRATION_SCHEDULER_PERSON_WAITS_FIX.md](../fixes/ORCHESTRATION_SCHEDULER_PERSON_WAITS_FIX.md)). Instead, the request that started the run continues it from its own worker
(`_continue_waiting_run`). It tries every 5 to 30 seconds, and every try writes the run.

**What may change while a run waits.** Saved memories, and agents and actions the plan
doesn't name. The steps that run afterwards use them as they are then. A change to an agent or
action the plan names, to its model or to the app's settings ends the run and says which it was
(from 1.0.423; [fix](../fixes/ORCHESTRATION_WAITING_RUN_HOLDINGS_FIX.md)).

**When the page continues a run.** `_page_continuation_due` (in
`route_backend_orchestration.py`) is true only when all of these hold:

- The run is waiting, needs a session, has no cancellation requested, and is before its
  deadline.
- It is not waiting for the person's own answer or credentials. Those waits are continued by
  the answer's own signed-in request. From 1.0.194 the run's question and credential events,
  and its run rows, carry the typed wait (`waiting`, subject `orchestration_run`), and a run
  in a personal conversation raises a `waiting_on_you` notification
  ([fix](../fixes/WAITING_ON_PERSON_STATE_FIX.md)).
- It holds no live lease.
- Nothing has written it for more than 60 seconds. That is twice the longest pause of the
  request that continues it.

When it is true, the run detail route (`GET /api/v2/orchestration/runs/<run_id>`) adds
`session_continuation: {"due": true, "since": <the run's last write time>}`.

**The route.** `POST /api/v2/orchestration/runs/<run_id>/continue`. The body is
`{"conversation_id": "..."}` and nothing else. It has the swagger, sign-in and user
decorators, in that order.

| Condition | Answer |
| --- | --- |
| Chat orchestration is off | 403 |
| No signed-in user | 401 |
| The body holds anything other than the conversation id | 400, `invalid_request` |
| The conversation is not the caller's, or the run is not in it | 404 |
| A plan saved before the current planner contract, or a workflow replay run | 409, as on every run route |
| The run is not due (see above) | 409, `continuation_not_due` |
| The run is held, or another continuation claimed it first | 409, `continuation_claimed` |
| Saved progress could not be verified | 409, `recovery_unavailable` |
| The run could not be read | 503, `run_unavailable` |
| Preparation saved an outcome on the run | The frames of that outcome, or 503 with its code |
| Preparation failed unexpectedly | The claim is released; 503, `recovery_unavailable` |
| Otherwise | The continuation's event stream |

**One continuation at a time.** The claim is `claim_run_continuation`, the compare-and-swap
claim every continuation makes. It fails while any lease is live. So a run is never continued
twice at once: not by two tabs, and not by the page together with the request that started
the run.

When a claim fails, the route reads the run again. It claims again only while the run is still
due, at most `_PREPARE_NEXT_TRIES` times.

**The session as it is now.** The continuation is prepared with this request's identity
(`_request_identity` and `capture_execution_identity`). A role removed during the pause is
therefore seen.

**After the claim.** The continuation runs on this request's worker. That worker then follows
the run as the first request did:

- A run that pauses again is continued from there.
- A failed attempt is followed by its next one, where the reactive loop is on.

The scheduler did not make these attempts (item 83). From 1.0.413 it follows a run it ended when
the next attempt needs neither the person nor their roles ([fix](../fixes/ORCHESTRATION_ONE_FOLLOWER_FIX.md)).

**The page.** `reconcileOrchestrationRun` (in `orchestrationController.ts`) reads an unfinished
run every 5 seconds.

- When the read says `session_continuation.due`, `continuePausedRun` calls
  `requestPausedRunContinuation` (in `orchestration.ts`).
- It calls once for each quiet spell, keyed by `since`.
- It calls again only when the server could not be reached or answered 500 or above, and
  never while a call is in flight.
- It does not read the continuation's stream. The server's worker runs the continuation, and
  the page follows the saved run as it follows any paused run.

**Records.** Each record has `stage=session_continuation` and `continued_by=page`.

| Message | When | Fields |
| --- | --- | --- |
| `[ORCHESTRATION_RUNS] A paused run is continued by its page.` | The claim was made | `quiet_seconds`, `expired_lease`, `deadline_remaining_seconds`, `attempt_index` |
| `[ORCHESTRATION_RUNS] A paused run was not continued by its page.` | A refusal | `validation_code`; `task_status` for `continuation_not_due` |
| `[ORCHESTRATION_RUNS] A paused run could not be continued by its page.` | Preparation saved an outcome | `execution_code`, `durable_status` |
| `[ORCHESTRATION_RUNS] A paused run could not be prepared for its page.` | An unexpected failure | The exception's type and application frames |

The fields mean:

- `quiet_seconds`: how long nothing had written the run.
- `expired_lease`: whether the last holder's lease ran out rather than being released. A
  lease that ran out means a worker was lost while holding the run.

### A limit on waiting for a file (item 70)

**What advances a file.** Only a claim of the file's next attempt advances it:

- The run that owns the step makes that attempt for a file whose results need its sign-in.
  From 1.0.42 it also makes it for every file of a run whose continuation needs the person's
  sign-in, since the scheduler leaves all of that run's files to it.
- The scheduler makes it for every other file, every 30 seconds. It claims the file's run
  before it does, so it cannot make the attempt while the run is held.

A live attempt holds a lease that it renews. A failed attempt that will be tried again names
when (`next_retry_at`).

**When a file is due.** A file is due for an attempt from the latest of:

- its last write,
- the end of its lease,
- its retry time.

While a lease is live, or a retry time is still to come, the file is not due. Something is
working on it, or waiting for it.

**The file's run (from 1.0.42).** While the file's run holds a live execution lease, the file
is not due either: the run makes its attempt under that lease, and the scheduler cannot claim
the run to make one. Otherwise the end of the run's last lease is one more moment in the list
above. A lease still named on the run ended at its expiry, and a released one at the run's last
write. In the sixteenth test run a file was failed at 259 seconds while its run was still
checking a parallel step's answer; see
[ORCHESTRATION_OUTPUT_WAIT_RUN_LEASE_FIX.md](../fixes/ORCHESTRATION_OUTPUT_WAIT_RUN_LEASE_FIX.md).

**The limit.** A file that has been due for longer than two of its leases fails with
`output_wait_limit`:

- The output store's lease is 120 seconds, so the limit is 240 seconds.
- `OrchestrationRenderingService._read_record_state` checks it whenever the file is read, after
  the run's deadline. The deadline comes first.
- The failure is not retryable.
- If a claim was made between the read and the failure (`OutputConflictError`), the file is
  kept. From 1.0.42 the rule is applied to the file and its run as the failure's write reads
  them, and the write is conditional on both, so a claim of the run made meanwhile keeps the
  file too.

The wait is not limited by its length alone. A long render that keeps renewing its lease is
working, and so is a file waiting out a retry delay.

**The step.** The step fails with the same code (`render_failure_code`).

- The code has a message in `FAILURE_MESSAGES`, so `safe_failure` keeps it, and the planner's
  revision is given it.
- It is not transient, so the step is not tried again in place.
- The run's next attempt is decided like any other failure's, and that attempt makes a new
  file.

**Records.**

| Message | Stage | When |
| --- | --- | --- |
| `[ORCHESTRATION_OUTPUT] A run is waiting on a file.` | `output_wait_started` | Once, when a file step starts waiting. Not when a saved wait is read again. |
| `[ORCHESTRATION_OUTPUT] A file nothing worked on reached its wait limit.` | `output_wait_limit_reached` (warning) | Once, when the file is failed. |

Fields:

| Field | Meaning |
| --- | --- |
| `wait_kind` | `orchestration_output` |
| `output_id_hash` | Hash of the file's key |
| `output_format`, `output_state` | The file's format and state |
| `waited_seconds` | Time since the file was made |
| `attempt_started_seconds` | Time since its latest attempt started |
| `due_seconds` | Time since it was due |
| `claim_holder` | `none`, `worker_claim` (the scheduler's), `this_run_claim`, `earlier_run_claim` or `unknown` |
| `lease_live`, `lease_remaining_seconds` | Whether a lease is live, and how long it has left |
| `run_lease_live`, `run_lease_ended_seconds` | From 1.0.42: whether the file's run holds a live execution lease, and how long ago its last lease ended |
| `output_attempt`, `automatic_attempts` | The file's attempts |
| `run_attempt` | The run's attempt |
| `retry_due_seconds` | Time until its retry |
| `wait_limit_seconds` | The limit |

Each record also carries the run, the conversation and the step, as hashes.

**How items 28 and 70 fit together.** A paused run that needs a session is continued by its
page after 60 quiet seconds. A file's wait limit is 240 seconds. So the page continues such a
run before its file reaches the limit. From 1.0.42 that continuation also makes the attempt at
each of the run's files that is due.

### Which path recorded an offer (item 23)

`[ORCHESTRATION_PROGRESS] Progress recorded.` has stages `automatic_continuation_offer` and
`automatic_continuation`. It gains three fields:

- `offer_path`: `stream_end`, `run_read` or `retry_request`.
- `failed_attempt`: the failed attempt's number.
- `failed_attempt_age_seconds`: time since that attempt ended.

Each path:

- **`stream_end`**: the end of the failed attempt's stream (`_continue_failed_run`). This is
  where the server decides, and it is recorded once.
- **`run_read`**: the run detail route. It is recorded only until the decision is saved on the
  run (`latest_attempt_run_id` or `server_continuation_ended_at`), and once per run and answer
  on each worker.
- **`retry_request`**: the page asking for the next attempt. There are two call sites.

### One record per accepted plan (item 45)

`[ORCHESTRATION_PLANNER] A plan was accepted.` has stage `plan_accepted`.

`plan_request` writes it once for each accepted plan, just before returning it, after every
check of the plan has passed. A revision is planned through `plan_request`, so a revised plan
gets its own record. The successor check may still refuse a revised plan afterwards; the
revision's own log records that outcome.

| Field | Meaning |
| --- | --- |
| `step_count`, `disabled_step_count` | The plan's steps, and how many are disabled |
| `document_count`, `table_count` | Documents read, and how many of them are tables (source kind `tabular`), each counted once per plan |
| `earlier_result_count` | Results kept from earlier turns that the plan reads |
| `action_count` | Actions invoked |
| `step_input_count` | Inputs bound to another step of this plan |
| `step_shapes` | One token per enabled step, in plan order, at most 32 |
| `revision`, `attempt` | Which revision and which planner call |

Each record also carries the conversation, the turn and the run, as hashes.

A token reads `<capability>_d<documents>_t<tables>_r<earlier results>_a<actions>_s<step inputs>`.
For example, `tabular_analyze_d1_t1_r1_a0_s1` is a calculation that:

- reads one document, which is a table,
- reads one earlier result,
- invokes no action,
- has one input bound to another step.

Rules for the counts:

- A search that names no document reads the selected ones, and they are counted.
- A capability id that is not a code is written as `unknown_capability`.
- If a plan cannot be described, `An accepted plan could not be described.` is logged with
  `error_type`, and the planner goes on.

### Changes outside this work's own area

These changes are small and sit in code that other work owns:

- `functions_orchestration_rendering.py`: `_read_record_state` checks the wait limit, and
  `_fail_unattended` fails the file. `render_failure_code` maps the new code.
- `functions_orchestration_output_store.py`: a message for `output_wait_limit`.
- `functions_orchestration_schema.py`: `FAILURE_MESSAGES['output_wait_limit']` (in
  `functions_orchestration_failures.py` from 1.0.181).
- `functions_orchestration_executor.py`: records when a file step starts waiting, and keeps a
  research step's observation on its saved step.
- `functions_orchestration_planner.py`: the accepted-plan record.
- `functions_appinsights.py`: allowlist entries for `offer_path`, `wait_kind`, `claim_holder`
  (codes), `step_shapes` (a code list) and `output_id_hash` (a hash).
- `functions_chat_web_search.py` (`perform_research_web_searches`; in `route_backend_chats.py` until 1.0.256): see the fix document for item 92.

### Files

| File | Change |
| --- | --- |
| `functions_orchestration_output_wait.py` | New: the wait limit, the claim holder, the wait records |
| `functions_orchestration_plan_shape.py` | New: the accepted-plan record |
| `functions_orchestration_progress.py` | Offer paths, `continuation_decided` |
| `route_backend_orchestration.py` | The continue route, `session_continuation` on the run read, offer paths |
| `application/v2_ui/src/lib/orchestration.ts` | `requestPausedRunContinuation`, `session_continuation` |
| `application/v2_ui/src/lib/orchestrationController.ts` | `continuePausedRun` |

## Usage

Nothing needs to be turned on. The page continues its own paused runs whenever chat
orchestration is on.

What the next test run through the deployed application should look at:

- **Item 28**
  - `A paused run is continued by its page.`: how many, with `quiet_seconds` and
    `expired_lease`.
  - Whether any run still ends `run_timeout` while it was paused for a session.
  - `A paused run was not continued by its page.` with `continuation_claimed` is the claim
    working, not a fault.
- **Item 70**
  - `A run is waiting on a file.`: `claim_holder`, `due_seconds` and `lease_live`.
  - `A file nothing worked on reached its wait limit.`: how often it appears, and whether the
    next attempt then delivered the file.
  - No run should wait on a file to its deadline.
- **Item 23**
  - `Progress recorded.` grouped by run, `stage` and `offer_path`. `stream_end` should appear
    once per failed attempt. `run_read` should appear only before the decision is saved.
- **Item 45**
  - `A plan was accepted.`: `step_shapes` for requests about files only, and whether any of
    them plans `action_invoke` (the finding behind item 45).

## Testing And Validation

| Test | What it covers |
| --- | --- |
| `test_orchestration_paused_run_page_continuation.py` | When a run is due; the continuation with the session as it is now; the worker following the run; sign-in, ownership and request checks; refusals for a run that is not due, held or taken; a failed preparation releasing its claim; the log fields in telemetry; the route's decorators |
| `test_v2_paused_run_continuation.mjs` | The real controller: one call per quiet spell, none while in flight, another only after a failure, and the stream not read |
| `test_orchestration_output_wait_limit.py` | The real output store and rendering service: the limit, the deadline first, retries and live leases not limited, a conflicting claim keeping the file, the claim holder, the wait records and their telemetry, and where the executor records a wait |
| `test_orchestration_continuation_offer_paths.py` | One record from reads until the decision is saved, the stream end and retry paths, the fields in telemetry, each route's path |
| `test_orchestration_plan_shape_logging.py` | Tokens and totals, the cap of 32, telemetry, a plan that cannot be described, the planner writing the record once |
| `test_orchestration_automatic_continuation.py` | Updated for the run read's offer path |

**Not measured.** None of this has run in the deployed application:

- The page continuation needs a worker to be lost during a pause, which a test run does not
  cause on purpose.
- The wait limit needs a file that nothing claims.

How often either happens is not known. The records above will say.
