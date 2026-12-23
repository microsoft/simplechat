# One Follower for Every Run Fix

**Version:** 1.0.426

## Issue

When an attempt of a chat turn fails, the server follows it with the next one. When its answer states
a gap, the planner decides whether to search again. Both happened only for an attempt that a
signed-in request ran:

| Who ran the attempt | A failure | An answer that states a gap |
|---|---|---|
| A chat request | Followed by the next attempt | The planner decides |
| The scheduler, after a pause | The end of the turn | Delivered, recorded as `not_followed` |
| A form or credential answer | The end of the turn | Delivered, recorded as `not_followed` |
| A workflow's task | The task failed | Delivered, recorded as `not_followed` |

In a test run, a scheduled task searched a site for new notices. The search returned nothing, the
answer said "No updates were found.", and nobody asked whether to search another way.

## Root cause

| Cause | Where |
|---|---|
| The code that follows an attempt was part of the chat route and read the request's session, so only a request could call it. | `route_backend_orchestration.py` |
| Every other caller ran an attempt and stopped when it ended. | `functions_orchestration_scheduler.py`, `functions_workflow_chat_execution.py`, `route_backend_action_credentials.py` |
| A workflow's chat run is saved with the task's own search words. The check before a next attempt left them out, so it would have refused every next attempt of a task as changed (`execution_binding_changed`). | `functions_orchestration_attempt_inputs.py` |
| A workflow task's **Retry count** read the same failed chat run again, so a retry could not succeed. | `functions_workflow_chat_execution.py` |

## Technical details

### One follower, and what its caller holds

The follower is now a module of its own, `functions_orchestration_attempt_follow.py`. Whoever runs an
attempt calls it with a driver, which says what it holds. The decision to go on, the checks of the
next attempt and the round limit are the same for all of them, and are unchanged.

```mermaid
flowchart LR
    A[Chat request] -->|the person's session| F
    B[Form or credential answer] -->|the person's session| F
    C[Workflow task] -->|the workflow's principal| F
    D[Scheduler] -->|nothing| F
    F{Does the driver hold<br/>what the next attempt needs?}
    F -->|Yes| N[The next attempt, or the planner's decision]
    F -->|No| S[The attempt stays as it ended]
```

What an attempt needs is read from its plan, by the comparison that already decides who may continue
a paused run ([Workflow Waits on Its Own Work](WORKFLOW_CHAT_RUN_WAIT_FIX.md)):

| The plan has | It needs | Scheduler | Workflow task | Request |
|---|---|---|---|---|
| Only the server's own work | Nothing | Followed | Followed | Followed |
| A web search, a URL, deep research, an agent or an action whose result is read | The caller's roles | Not followed (`driver_without_roles`) | Followed | Followed |
| An action step still to run | The person's session | Not followed (`driver_without_session`) | Not followed | Followed |

A deployment that requires a role to use orchestration also needs roles for every next attempt.
An attempt that is not followed saves why (`server_continuation_end_reason`). In chat, the person's
retry stays on its reply.

### Decided once, from the attempt

Whether an ended attempt is followed is read from the attempt, so any caller may ask about any
attempt and gets the same answer. A second ask does nothing.

| Saved on the attempt | Meaning |
|---|---|
| `closed_for` | The server closed it: its deadline, the end of a wait, a workflow task that needs its person, a refused start, or a next attempt that could not be prepared. It is not tried again. |
| `follow_claimed_until` | One worker is deciding. Another worker leaves it alone for 10 minutes, then may take over. A workflow's own worker takes over at once, because no other worker runs its task. |
| `server_continuation_ended_at`, `server_continuation_end_reason` | Decided: nothing follows, and why. |
| `turn_recorded_at` | The turn's summary record was written. It is written once. |

### A held answer is never lost

An answer that states a gap is held only for a next attempt that its driver can start.

| What happens | A request | The scheduler or a workflow's task |
|---|---|---|
| The planner's plan adds a capability or a source, so a person must approve it | Held. The plan is offered to the person, as before. | Not held. The answer is delivered with the gap it states. |
| The next attempt is refused at its start | Left for the person to start, unless its saved context changed | The attempt ends (`start_refused`) and the held answer is delivered. |
| The next attempt cannot be prepared | The failed attempt keeps its retry | The hold ends and the held answer is delivered. |

A person who comes back to a chat that the scheduler finished finds the answer with its gap, and can
ask again. No approval is waiting for them.

### The scheduler hands the next attempt back

The scheduler prepares the next attempt and leaves it to its next selection, by when it was last
updated. Before it returns to that run, it works on the others that were waiting longer.

Chat shows the turn as working for 10 minutes after the next attempt was prepared:

| | In the 10 minutes | After them, until the attempt starts | When the attempt ends |
|---|---|---|---|
| A page that was open and following the turn | Working | Still working. It checks every 5 seconds. | The answer appears by itself |
| A page opened or reloaded | "Still working on this answer. Another attempt is gathering more and starts on its own." | The failed attempt's reply, which ends "The next attempt follows on its own.", and "A newer attempt of this plan exists." with **View current attempt** | The answer is in the conversation. A page opened in this time shows it when it is opened again. |
| Another message in the conversation | Refused while the turn is working | Accepted | Accepted |

The scheduler starts the attempt however late it is. How many paused runs ahead of it make it later
than 10 minutes depends on how long each takes. The scheduler takes four runs, then pauses for 30
seconds. This is calculated from those numbers, not measured:

| Time each run ahead takes | Runs ahead at which it starts too late |
|---|---|
| Almost none, a check that finds nothing to do | About 80 |
| 15 seconds | About 28 |
| 60 seconds | About 10 |
| 93 seconds: a planner reply, a search and an answer | About 7 |
| 15 minutes, the default limit of an attempt | 1 |

### The workflow's principal ends with its task

Work that a task hands to another thread carries the task's principal. A call made after the task has
ended is refused with `PermissionError`.

### Identity

- A workflow's attempts run with the workflow's own principal, and its context is copied to every
  thread that asks the planner. They never use a session.
- The scheduler has no roles, and is not given any.
- A request's attempts keep the person's session, as before.

### A workflow's task

- A failed chat run is followed by its next attempt, up to the limit a chat has
  (`chat_orchestration_max_recovery_rounds`). The task returns the last attempt's outcome.
- Every next plan must keep what the task requires. One that does not is refused with
  `task_requirement_missing`.
- A run that was closed because its wait ended, or because it was cancelled, is not followed.
- A next attempt that is refused at its start ends the task at once, with the refusal's code.
- **Retry count** is now a whole new try: a new chat run with a new plan. It starts only after the
  try before it ended without an outcome. A task that resumes after a wait, or on another worker,
  takes up the run it has.
- A new try could repeat what the one before it did. When the saved steps show that a step acted
  outside the conversation, or may have, the server does not try again by itself. A run with saved
  checkpoints opens its recovery gate and a person decides, also when **Retry count** is 0. A run
  without them ends with the failure.
- A task that needs its person (`person_needed_in_workflow`) is not tried again.

### When a failed chat task is tried again

**Retry count** means the same on every engine: how many more times the server may plan and run a
failed chat task by itself, in the whole run. With 0 it never does.

A run with saved checkpoints comes back to its tasks each time it resumes: after an approval, after
a wait, or on another worker. It ran a failed task again each time, up to three times, whatever
**Retry count** said. That happened when the workflow goes on after a failed task, or when the
worker was lost just after the failure. Each time would now have been a new chat run with a new
plan. The tries are therefore counted on the task's saved unit (`try`), not in each pass, and a
task with none left keeps the failure it has.

On a run with saved checkpoints:

| What happened | Who tries again | How many times |
|---|---|---|
| The chat run failed, did not act, and the failure may pass | The server, at once | Up to **Retry count** in the whole run. From the fourth start of the task, a person decides |
| The chat run acted, or may have, and failed | Nobody, until a person chooses **Retry** at the recovery gate | One try for each decision |
| The failure would repeat, a model quota is spent, or the task needs its person | Nobody | 0 |
| The worker was lost while the chat run was running, or the task resumes after a wait | The server takes up the same chat run. It is not a new try and has no new plan | Up to three starts, then a person decides |
| The chat run completed and its result was refused | Nobody. A later pass reads the same chat run | 0 |

A run without saved checkpoints has one pass, so its **Retry count** was already the limit.

### How long a task can take

| | Before | Now, saved checkpoints | Now, no saved checkpoints |
|---|---|---|---|
| Tries, at the largest **Retry count** (5) | 1 that ran | 3, then a person decides | 6 |
| Attempts in each try, with the default of 2 recovery rounds | 1 | 3, and 1 that only delivers a held answer | The same |
| Attempts in all | 1 | 12 | 24 |
| Model calls, at 48 for each try | 48 | 144 | 288 |
| Longest run time, at 15 minutes for each attempt | 15 minutes | 3 hours | 6 hours |

These are limits, not usual times: with **Retry count** 0, the default, a task has one try. An
administrator changes the rounds (`chat_orchestration_max_recovery_rounds`, at most 5), the model calls
(`chat_orchestration_turn_call_budget`) and the time of an attempt
(`chat_orchestration_total_timeout_seconds`). No other limit stops a task that keeps running.
Cancelling the workflow does.

### Also changed for a chat request

A next attempt that ended while it was being prepared is now followed like any other failed attempt.
Before, the turn ended there.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_attempt_follow.py` | New: the follower, moved from the chat route, and its drivers. |
| `functions_orchestration_attempt_inputs.py` | New: how an attempt is admitted and prepared, moved from the chat route. The search words of a task are part of the check. |
| `route_backend_orchestration.py` | Calls both. Its routes are unchanged. |
| `functions_orchestration_scheduler.py` | Gives an attempt its decision before it runs, and follows it when it ends. |
| `functions_workflow_chat_execution.py` | Follows a task's failed run, and starts a new run for a new try. |
| `functions_workflow_runner.py`, `functions_workflow_execution.py`, `functions_workflow_structured_execution.py` | Count a task's tries, and keep a chat task within its **Retry count** when the run resumes. |
| `route_backend_action_credentials.py` | A run continued by a form or credential answer is followed. |

## Before and after

From saved runs, with ids, names and questions replaced:

| Saved run | Before | After |
|---|---|---|
| A scheduled task: a search with no result, then an answer that states the gap | `not_followed`. The planner is not asked. | The planner is asked once, with the workflow's roles. |
| A workflow task whose chat run fails | The task fails | The next attempt runs, and the task returns its answer |
| "Run it now" from chat, then an answer that states a gap | `not_followed` | `acting_step`. The planner is still not asked, because a step of the plan starts a workflow. |
| A workflow task with an action step left | Not followed | Not followed |

## Performance

A turn that ends without a failure or a stated gap costs one more write, which marks its summary
as recorded. A failed attempt costs one more, which claims the decision. The other added work, using the times
recorded in the saved runs (a planner reply about 20 seconds, a web search 22, an answer 51), is
calculated, not measured under load:

| Run | Added when it fails or states a gap |
|---|---|
| Chat request | Nothing |
| Scheduler, form or credential answer | One planner reply for a gap; a next attempt for a failure |
| Workflow task | The same, and with **Retry count** a new run for each further try |

| Tasks an hour that state a gap | Planner replies an hour | If each searches again once |
|---|---|---|
| 1 | 0 → 1 | About 1.5 minutes of added run time |
| 10 | 0 → 10 | About 16 minutes |
| 100 | 0 → 100 | About 2.6 hours, across all instances |
| 1,000 | 0 → 1,000 | About 26 hours, across all instances |

A workflow task's next attempt runs on the same worker. The scheduler takes up to four runs, one after
another, and then pauses for 30 seconds. A next attempt takes one of those places, like a paused run
that is ready. A deployment with many failing tasks at the same time needs more workflow workers to
keep the same pace.

## Validation

`test_orchestration_attempt_follow_drivers.py`:

- What each saved plan needs, and which driver may follow it.
- The workflow's roles on other threads, and none in another conversation or after the task.
- A task's failed run and its next attempt through the real runtime, with the model and storage
  replaced by stand-ins. The answer is written once and a resumed task runs nothing.
- A task's answer with a gap put to the planner once.
- A run that the scheduler ends is followed when recovery is on, and not when it is off.
- A new try is a new run with a new plan, and a try after a lost worker takes up the same run.

`test_orchestration_follow_without_a_person.py`:

- A held answer is the task's answer when the next plan needs approval, when the next attempt is
  refused, and when it cannot be prepared.
- A scheduler tick, a workflow's task and a form that ended each stop where the next attempt needs
  what they lack, with the reason saved. The person's retry is still offered in chat.
- A second ask changes nothing, one worker decides, and a run closed at its deadline is not followed.
- The scheduler starts the attempt it prepared at its next selection.
- A task that may have acted opens the recovery gate, or is not tried again. One that only read is.
- A task inside the runner's own request context runs with the workflow's principal.
- An attempt that starts after the 10 minutes still puts its answer in the conversation.

`test_workflow_policy_failures.py`: on both engines with saved checkpoints, a failed chat task is
not planned again when the run resumes or its worker was lost, and a person's **Retry** still gives
it one try.

`test_guided_user_input_orchestration.py` and `test_action_credentials_orchestration_continuation.py`:
the two routes that continue a run, after a form and after a credential answer, reach the follower
with the request's driver.

The tests of the moved code read it where it is now. What they check is the same.

## Limitations

- With many runs waiting, the next attempt that the scheduler prepared can start after the 10
  minutes for which chat shows the turn as working. What the person sees, and from how many runs, is
  under [The scheduler hands the next attempt back](#the-scheduler-hands-the-next-attempt-back).
- A task that needs the person's answer or session still fails and says so
  (`person_needed_in_workflow`). It cannot pause and ask.
- A chat run that needs roles, whose worker was lost and whose page is closed, still ends at its
  deadline. The scheduler has no roles to follow it with.

## Related

- [Workflow Waits on Its Own Work](WORKFLOW_CHAT_RUN_WAIT_FIX.md)
- [Gather Again When the Answer States a Gap](../features/ORCHESTRATION_GATHER_AGAIN.md)
- [Durable Workflow Execution](../features/WORKFLOW_DURABLE_EXECUTION.md)
