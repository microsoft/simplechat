# One Follower for Every Run Fix

**Version:** 1.0.413, and 1.0.417 for [an answer that could not be saved](#when-what-follows-cannot-be-saved)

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
| `closed_for` | The server closed it: its deadline, the end of a wait, a workflow task that needs its person, a refused start, a start that came too late or beside a newer question, or a next attempt that could not be prepared. It is not tried again. |
| `follow_claimed_until` | One worker is deciding. Another worker leaves it alone for 10 minutes, then may take over. A workflow's own worker takes over at once, because no other worker runs its task. |
| `server_continuation_ended_at`, `server_continuation_end_reason` | Decided: nothing follows, and why. |
| `turn_recorded_at` | The turn's summary record was written. It is written once. |

### A held answer is the answer when nothing follows

An answer that states a gap is held only for a next attempt that its driver can start. When it is
held, it is also saved exactly as it would be delivered (`held_result` on its step, which is never
sent to the browser). Giving that answer later runs no step, asks no model, and does not have to be
admitted as an attempt is. So the attempt that delivers it can fail without losing it.

| What happens | A request | The scheduler or a workflow's task |
|---|---|---|
| The planner's plan adds a capability or a source, so a person must approve it | Held. The plan is offered to the person, as before. | Not held. The answer is delivered with the gap it states. |
| The next attempt is refused at its start | Left for the person to start, unless its saved context changed. Then it ends and the held answer is delivered. | The attempt ends (`start_refused`) and the held answer is delivered. |
| The next attempt cannot be prepared | The held answer is given | The held answer is delivered |
| The attempt that delivers the answer is refused, cannot be prepared, or fails | The held answer is given | The held answer is given |
| The person cancels, or gathering again is turned off | Nothing is given, as before | The same |

"Given" means that the saved answer becomes the result of the turn's last attempt. If that attempt
has a reply of its own, or had another plan, one more attempt is saved, already ended, to carry it. When a step after the
answer did not run, such as one that writes a file, the attempt ends as partial and says so
(`steps_after_answer_not_run`).

The attempt that carries the answer is recorded as the turn's last (`held_answer_given`), also when it
stays failed. A new question is not held back by it, and asking about it again gives nothing more.

**What is checked again when the answer is given**

| | Checked |
|---|---|
| The person owns the conversation, and a workflow's principal may still run its task | Yes |
| Every source the answer was made from can still be read, and its citations | Yes. An answer the person may no longer read is not shown. |
| The conversation's saved context and memory audience | Yes |
| The role that a deployment requires to use orchestration | No. Giving the answer starts no orchestration, and the run was admitted with the role. |
| Sources that are read by role, when the scheduler gives the answer | The scheduler has no roles, so it does not give such an answer. The person's retry stays. |

**Where the answer stands**

A reply is placed by its time, both on the page and in the history that a later turn reads. A held
answer keeps the time at which it was held. However late it is given, it stands where the turn's reply
already stood, before a question asked since.

**An earlier turn's messages stay as a newer turn read them**

A turn saves the conversation as it stood when its question was asked, and is refused with
`context_unavailable` when a message of it has changed. So once a newer question has been asked, the
server changes no reply that already exists:

| What the server does late | What it writes |
|---|---|
| Gives the held answer | Always a new message. It names the reply it takes the place of, and the page and the history show only the answer. |
| Ends a prepared attempt with nothing to give | Nothing in the conversation. The person's retry is offered on the run. |
| Comes to a failed attempt that nobody followed | Starts nothing. It gives the held answer if there is one. |
| Settles who acts next on a failed reply, or marks it as replaced | Only while no newer question has been asked. The reply otherwise keeps its text, which may still say that the next attempt follows. |

A new question waits while a reply is being written, and while a worker decides what follows a failed
attempt.

**When it is saved and not yet written**

The answer first becomes the attempt's result and is then written to the conversation. If the writing
fails, or the worker is lost in between, whoever drives the run writes it later: the scheduler for a
chat run, and for a workflow's task the next pass over the task or its next try. That pass waits for
the lost worker's lease to end, writes the reply, and returns the answer. It plans nothing. The rule
is for every answer of a task, not only a held one. Before, such a task failed for good with "The task
outcome has not been saved."

A person who comes back to a chat that the scheduler finished finds the answer with its gap, and can
ask again. No approval is waiting for them.

### The scheduler hands the next attempt back

The scheduler prepares the next attempt and leaves it to its next selection, by when it was last
updated. Before it returns to that run, it works on the others that were waiting longer.

Chat shows the turn as working for 10 minutes after the next attempt was prepared. That is also the
attempt's start-by time:

| When the scheduler comes to the attempt | What it does | `closed_for` |
|---|---|---|
| Within the 10 minutes, or when the clock of the worker that prepared it is up to 10 minutes ahead | Starts it | |
| After them | Ends it without starting it | `start_late` |
| The person has asked something newer in the conversation | Ends it without starting it | `newer_turn` |
| It is refused because what it was saved with has changed, for example because a role is now required | Ends it | `start_refused` |
| It is refused for a reason that can pass | Leaves it to the person, who can start it | |

When it ends one, the turn's held answer is given if there is one. If not, the attempt before it is
the turn's last one again, and the person can retry it from its reply. Both changes are saved
together or not at all. If the conversation's messages cannot be read, the attempt is neither
started nor ended, and the next selection looks again.

A failed attempt is different. The scheduler and a request decide with what they see, and only a
workflow's pass waits for a worker that still holds the attempt:

| What the follower meets | A workflow's pass | The scheduler, or a request |
|---|---|---|
| The attempt's worker still holds it after ten looks | Leaves it undecided and asks again once the lease has ended | Ends the turn, and the person has their retry |
| The conversation's messages cannot be read (only the scheduler reads them here) | Does not apply | Reads them up to three times. Then it starts nothing, and gives the held answer if there is one |

A look that leaves the attempt undecided does not write the turn's record.

### When what follows cannot be saved

From 1.0.417 a turn never ends where the person has neither the answer nor a retry. Before, the
attempt that carries a held answer was saved first and the answer second. When only the first write
succeeded, the attempt before it could not be retried and the new one had nothing to show.

- **One write.** The attempt that carries the answer is saved together with the answer. Either both
  are saved and only the reply is left to write, or nothing has changed.
- **Somebody comes back.** An attempt whose decision was started and never saved stays open. The
  scheduler selects it, for a chat run, once the worker's claim on it has ended. A worker that was
  lost while it decided is covered the same way, and so is one lost right after it ended a prepared
  attempt. Nothing extra has to be saved for this, because storage that fails could not save it.
- **The waits grow.** After a failed look the next ones follow after 1, 2, 4, 8 and 16 minutes. A new
  question is not held back in between.
- **Then the turn ends with a retry.** If the last attempt never started, the last one that ran is the
  turn's last one again, in one write, and its reply says that **Retry** delivers the answer. While
  that write fails, the turn does not end: the scheduler keeps looking, at most
  16 minutes apart, until it is saved.
- **A workflow's task waits between its looks.** It asks about the attempt again after each look's
  wait, and stops when its wait limit is over.

| Storage fails | A chat run | A workflow's task |
|---|---|---|
| For a while, at any write | A later scheduler look gives the answer | The same pass or the next one gives it |
| Each time the answer is saved | After six looks the person has a retry that delivers it | The task fails, and its next try is a new run |

A failed reply that could not be changed to say who acts next is settled by a later look too. Before, it
kept saying that the next attempt follows.

How many paused runs ahead of it end a turn this way depends on how long each takes. The scheduler
takes four runs, then pauses for 30 seconds. This is calculated from those numbers, not measured:

| Time each run ahead takes | Runs ahead at which the turn ends with its retry offered, or its held answer |
|---|---|
| Almost none, a check that finds nothing to do | About 80 |
| 15 seconds | About 28 |
| 60 seconds | About 10 |
| 93 seconds: a planner reply, a search and an answer | About 7 |
| 15 minutes, the default limit of an attempt | 1 |

### Runs that were in progress at the upgrade

- An attempt prepared before 1.0.413 is not marked for the scheduler (`scheduler_starts`), so the
  scheduler never starts or ends it. If its worker was lost at the upgrade, the turn stops showing as
  working after 10 minutes. The attempt stays as it was: the person reaches it with **View current
  attempt** and can start it.
- An answer held before 1.0.413 has no saved copy to give. It is still delivered by an attempt, as
  before. If that attempt is refused, the turn ends without it.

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
- A next attempt that is refused at its start ends the task at once, with the refusal's code. If a held
  answer is then given without its file, the task has that failure's code (`steps_after_answer_not_run`).
- A failed run whose worker was lost is asked about once that worker's lease has ended.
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

Whether a new try is allowed is decided in one place: where the new chat run would be planned, from
the saved attempts of the tries before it. If one of them acted, or may have, nothing is planned until
a person has chosen **Retry** for that failure. That holds whichever way the task came back, and
whether or not its failure had a code. A failure that says it must not be repeated is not repeated,
also when it names no code.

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

The most a task can take with **Retry count** 5, the largest:

| | Before | Now, saved checkpoints | Now, no saved checkpoints |
|---|---|---|---|
| Tries | 1 that ran | 3, then a person decides | 6 |
| Attempts in each try, with the default of 2 recovery rounds | 1 | 3, and 1 that only delivers a held answer | The same |
| Attempts in all | 1 | 12 | 24 |
| Model calls, at 48 for each try | 48 | 144 | 288 |
| Longest run time, at 15 minutes for each attempt | 15 minutes | 3 hours | 6 hours |

These are limits, not usual times. With **Retry count** 0, the default, a task has one try: at most 4
attempts, 48 model calls and 1 hour. With **Retry count** 2 or more, a run with saved checkpoints
already reaches its 3 tries. An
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
| `functions_orchestration_composition.py`, `functions_orchestration_executor.py` | Save a held answer with its step. |
| `functions_orchestration_recovery.py` | Makes a held answer the result of the turn's last attempt, and gives the person their retry back. |
| `functions_orchestration_scheduler.py` | Gives an attempt its decision before it runs, and follows it when it ends. |
| `functions_workflow_chat_execution.py`, `functions_orchestration_waits.py` | Follow a task's failed run, start a new run for a new try, and write a reply that was saved and not yet written. |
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
- The held answer is also the answer when the attempt that delivers it is refused, cannot be prepared,
  or starts and fails, and when no attempt can be prepared at all. It is not shown when a source can
  no longer be read. It stands before a question asked since.
- A publication that failed, or whose worker was lost, is made by a later tick, or by a later pass or
  the next try of a workflow's task, with no new plan. The turn is over for a new question.
- A prepared attempt that is late, beside a newer question, or refused is not started. The person's
  retry is offered on the turn and can be used, and the scheduler does not take the turn up again.
- With storage failing from each write in turn, a chat turn and a workflow's task still get the held
  answer, once. When it can never be saved, the chat turn ends with a retry that works (1.0.417).
- A decision that a lost worker left open is made by a later tick (1.0.417).
- When giving the retry back fails, or the reply to that write is lost, the turn stays open until the
  retry is back. A task asks once for each look and stops at its wait limit (1.0.417).

`test_workflow_policy_failures.py`: on both engines with saved checkpoints, a failed chat task is
not planned again when the run resumes or its worker was lost, and a person's **Retry** still gives
it one try.

`test_guided_user_input_orchestration.py` and `test_action_credentials_orchestration_continuation.py`:
the two routes that continue a run, after a form and after a credential answer, reach the follower
with the request's driver.

The tests of the moved code read it where it is now. What they check is the same.

## Limitations

- With many runs waiting, the next attempt that the scheduler prepared is not started, and the turn
  ends with its retry offered. From how many runs is under
  [The scheduler hands the next attempt back](#the-scheduler-hands-the-next-attempt-back).
- When a held answer is given and a step after it did not run, the answer is shown without its file.
  That attempt cannot be retried, because the answer's step has no checkpoint. The person asks for the
  file again. A workflow's task fails, because it has no complete result.
- A held answer is not given while storage stays unreadable or unwritable through every look. The
  last attempt that ran then has its retry again. If that attempt ran another plan and failed for a
  reason that its retry would repeat, its own reply says what the person can do instead.
- A turn whose retry cannot be given back stays open, with no limit on the number of looks. They are at
  most 16 minutes apart. They end when the write succeeds, or when the person can no longer open the
  conversation or its runs.
- A look whose worker is lost is not counted. The attempt is looked at again when that worker's claim
  ends, after ten minutes, and a new question waits until then. If every look is lost, there is no
  upper limit.
- A workflow's task without saved checkpoints counts its ten-minute wait limit from the start of the
  pass, not from the failure. If its run worked that long before it failed, and what follows cannot be
  saved at the first ask, the task ends at once with "The task outcome has not been saved." Its next
  try is a new run.
- A retry is refused when a setting that the saved steps are bound to changed after the attempt ran,
  as turning off next attempts does. The person asks again. This is so for every turn.
- A task that needs the person's answer or session still fails and says so
  (`person_needed_in_workflow`). It cannot pause and ask.
- A chat run that needs roles, whose worker was lost and whose page is closed, still ends at its
  deadline. The scheduler has no roles to follow it with.

## Related

- [Workflow Waits on Its Own Work](WORKFLOW_CHAT_RUN_WAIT_FIX.md)
- [Gather Again When the Answer States a Gap](../features/ORCHESTRATION_GATHER_AGAIN.md)
- [Durable Workflow Execution](../features/WORKFLOW_DURABLE_EXECUTION.md)
