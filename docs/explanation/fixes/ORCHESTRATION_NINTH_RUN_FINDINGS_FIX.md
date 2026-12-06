# Findings of the Ninth Test Run

Version: 0.261.553
Fixed in: 0.261.553

## Issue

The ninth test run (3 December 2026, build 0.261.552) repeated the 86 cases of the two runs
before it. It was scored 68 passed, 15 partial and 3 failed (64, 14 and 8 for the eighth
run). It recorded 169 orchestration turns: 160 completed, 4 completed after waiting on
files, 3 failed, 1 could not be planned and 1 asked a question. 15 attempts failed. It was
read from Application Insights, from the saved runs and from the code.

It was the first run with plan revision on. The planner was asked to revise a failed
attempt's plan three times: two revisions were accepted and both turns completed, and one
was refused at planning.

| Group | Evidence | Cause |
| --- | --- | --- |
| A calculation that reached its time limit | One turn failed three times over 89 minutes. Thirteen findings said the engine's 180-second limit was reached, each on a step over 300 rows or fewer | The engine asks whether its run was stopped on every row. In a run that question reads the conversation and the whole run record. Five steps of the turn's own program over 300 rows take 0.065 seconds outside the application and ask 3,921 times. While only that turn ran, one conversation document was read 52,188 times and one run document 46,217 times in five minutes |
| A plan over its step budget | One request could not be planned. The plan had 72 steps against a limit of 30; the corrected plan had 60. Planning stopped at attempt 2 of 6 | A correction loop asks again only for something its author has not been told. The refusal did not state the counts, so the second refusal read the same as the first |
| A calculation that ended with most of its calls unused | Two turns: one ended at 5 and 6 of 24 calls, one at 3 | The finding that came back twice had nothing to act on. One said "one extra property" without its name: the author had wrapped its program in one. One was a rule's code and a step number. 24 findings in the run carried no detail, all to the calculation's author, half of them from one check |
| A table query that named no column | Two attempts of one turn failed in four seconds each | The query engine's error for a name that is not a column reached the step as an unexpected error, so the same plan was run again |
| A plan revision that was refused | One turn: both attempts failed, the revision was refused twice with `producer_not_found`, and nothing was delivered | What produced each earlier result, and the documents behind it, are given to a first plan and never saved. A plan that is edited, or revised after a failed attempt, was planned with the result names alone, so the rule that asks what produced an input found nothing |
| An answer step failed for another step's work | The same turn: content for a CSV was refused twice for not containing the review note that the next step of the same plan writes | The check reads the person's whole request as evidence and was not told how the plan divides the work |
| The check's reasoning in the reply | Two answers that showed their image ended by saying the answer "does not place the required ((image:...)) token on its own Markdown line" | The server replaces each image token before the answer is checked, and the check was told only the author's rule for writing one. An answer delivered with unmet requirements quoted the check's reason |
| An action call that failed | One telemetry read answered 404 for its instance argument: the action's model had named the spacecraft as the instance. It stopped there, where five runs before had read the samples. No record said which function was called or that it failed | Every telemetry function takes an optional instance and uses the configured one without it. The server's 404 came back as a failed operation, which the action's instructions say not to repeat |
| The wrong action | One plan whose step said to read spacecraft telemetry carried the reference of a ticket lookup, out of seven actions offered. The lookup was blocked and the turn was answered from that | An action reference is a long opaque string, and two references of one person's actions are the same for most of their length. The planner copies them |
| A turn whose rounds ran out without a revision | The first turn above: time limit, then an invalid program, then time limit | Another plan was considered only when two attempts in a row failed the same steps for the same reason |

## What changed

### The stop check

- Inside its loop over rows the calculation engine reads the run at most once a second to
  ask whether it was stopped. A stop, once seen, is returned from then on. A check that
  cannot be made (the lease is lost, the record cannot be read) is raised every time it is
  made and is never remembered as "not stopped". The same program now asks once where it
  asked 3,921 times.
- Between pieces of work a step and the executor still ask the run every time, so a stop
  at a step boundary is seen at once. Pacing every check was tried first and was wrong:
  three existing tests expect a stop requested during a step to be seen when it ends.
- Writes are not affected: each is checked against the lease when it is made.
- The record reader already asks once per 256 rows and file renders pace their own checks.

### Findings

- A plan over its step budget is told how many steps it has and how many it may have. A
  step over a document limit is told the step, the count and the limit.
- A refused expression says the rule in words, the output field and its position. A
  reference that names nothing says the names it used and the names there are.
- A join whose two sides carry the same column prefixes says the sides, the prefixes and
  the datasets both derive from.
- A program with a property its schema does not define is told the property's name, and
  the same problem is stated once.
- A row that could not be evaluated says its rule in words.
- A table query that names something that is not a column has its own code and message,
  and is marked as one the same plan would repeat, so the planner is asked for another plan.
- An input whose producer is not found says what the input names, the steps of the plan
  and the earlier results that were offered.

### Earlier results in a revised or edited plan

- What each earlier result is, and the documents it was made from, are worked out again
  from the conversation's runs for the results the turn already holds. Nothing new is
  admitted. The plan's rules and its source coverage then read them as a first plan does.

### The answer check

- A step that is not the plan's final step is checked with the plan's own division of the
  work: what this step prepares and what the other steps deliver.
- Where a step has images, the check is told what the answer holds in place of each token.
- A reply that was delivered with unmet requirements states what was asked for. An
  obligation the application defines has its own plain sentence. The check's reason stays
  in the run details.

### Actions

- The planner reads and writes `act:1`, `act:2`, ... in place of each action reference,
  as it reads `doc:N` for a document, with the same setting. The server puts the reference
  back before any check. A label the request does not have is refused by the plan's check.
- An instance argument the telemetry server does not have is refused as a request: the
  argument, that nothing was read, and what to do instead. The argument's description says
  to leave it empty for the configured instance. (Superseded in 1.0.44: no telemetry
  function takes an instance argument any more. See
  [the instance argument fix](YAMCS_INSTANCE_ARGUMENT_REMOVAL_FIX.md).)
- The action step's instructions say that a call refused for its arguments performed
  nothing and may be made again with corrected arguments.
- Every function call of an action step is logged by its code-owned names, and an error
  is entered in the turn's ledger as a finding of the action's model.

### An action that only reads

- An action type whose every function only reads is listed in `READ_ONLY_ACTION_TYPES`
  (`functions_action_manifest.py`). A step of such an action may be run again without the
  person's confirmation, by the same plan or by the planner's revision, inside the round
  limit. Running it twice changes nothing outside the conversation.
- The fact is the action's own stored type, recorded with the step when it runs. It is
  never taken from the plan: a step's intent is what the planner wrote, and a plan could
  call a write a read.
- A type is listed only after its plugin has been read and found to have no function that
  sends, creates, changes or deletes anything. One type is listed: the telemetry reader,
  whose one SQL function refuses any statement that is not a read. Every other action
  still waits for confirmation.
- A step whose every function call returned an error now fails (`action_results_missing`).
  It used to complete, and the answer was written from the errors.

### The next attempt

- An attempt that fails the same steps as the one before it for another reason is
  followed by another plan where there is one: the server's, or the planner's revision.
  Without one the approved plan is tried again, as before.

### Logging

- `Calculation program evaluated`: how long one run of a program took, against its limit,
  how it ended, and how many times it read the run to ask whether it was stopped.
- `Action function called`: the function, the kind of action, whether it returned an
  error and the error's type.

## Files modified

- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_native_results.py`
- `application/single_app/functions_native_tabular_compute.py`
- `application/single_app/functions_tabular_relational.py`
- `application/single_app/functions_tabular_transformations.py`
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/functions_orchestration_services.py`
- `application/single_app/functions_orchestration_plan_editing.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_source_names.py`
- `application/single_app/functions_orchestration_planner.py`
- `application/single_app/functions_orchestration_actions.py`
- `application/single_app/semantic_kernel_plugins/yamcs_plugin.py`
- `application/single_app/functions_orchestration_progress.py`
- `application/single_app/functions_orchestration_recovery.py`
- `application/single_app/functions_orchestration_adapters.py`
- `application/single_app/functions_action_manifest.py`
- `application/single_app/functions_appinsights.py`

## Testing

- New `functional_tests/test_orchestration_run13_findings.py` (24 tests).
- The engine measurement was made outside the application with a counting stand-in for
  the stop check, on the first five steps of the failed program and 300 synthetic rows.

## Looked at and not changed

- **The answer from completed work and the refused CSV.** It was not chosen because the
  plan writes its own answer: the review note is the plan's reply, and the server derives
  an answer from completed work only for a plan that has none. The cause of that turn is
  the answer check and the revision, both above.
- **"Selected sources this answer did not use" on a follow-up.** One follow-up listed ten
  of eleven files. Its plan read one earlier result, made from one file, and wrote the rest
  from the conversation. The list is right about what the turn's steps read. A revised
  plan's list was wrong for the reason given under earlier results.
- **The question's planning status.** The change in 0.261.552 worked: a turn that was
  retried and completed reads `completed`, and `failed` is the status of a turn whose last
  attempt failed. The two readings of `running` were taken before, or within a minute of,
  the run's end.
- **A retried answer's time.** The next attempt inherits the reply's creation time from
  the first. Whether that is meant, to keep the reply under its question, is not established.

## Not changed, and not established

- Only the telemetry reader is listed as read-only. A search, a map or a query action may
  qualify; each has to be read first. A query action that accepts any statement does not.
- A step of an action that can act, whose every call returned an error, now fails and
  waits for confirmation before it runs again. Before, its turn got an answer written
  from the errors.
- Whether the planner mis-copied the action reference or misjudged the action is not
  established. Short labels remove the first.
- One web research step made one search and returned one source. Nothing judges whether
  what was gathered is enough before the answer is written.
- The agent cases (a request outside the agent's role, a follow-up that asked which rows)
  and answer length are the agent's or the model's judgment.
- None of this is measured until the next run.
