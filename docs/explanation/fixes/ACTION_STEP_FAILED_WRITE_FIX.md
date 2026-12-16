# An Action Step Whose Change Was Not Made No Longer Completes

Version: 1.0.259
Fixed in: 1.0.259

## Issue

A chat orchestration action step makes several function calls. The step failed only when every
call returned an error. A step that read a record (HTTP 200) and then failed to delete it (HTTP
404 or 500) was recorded as completed. The steps after it ran as if the record had been
deleted, and the answer could describe work that was not done.

Found by code review while the previous fix to these calls was built
(`ACTION_NOT_FOUND_RESULT_AND_READ_ONLY_OPENAPI_FIX.md`), not by a test run. Every saved run of
the test environment was checked and none shows the case, so the proof is by fixture.

## Root cause

| How the step's calls ended | Before | Now |
|---|---|---|
| Every call returned | Completed | Completed |
| Every call failed, and none could write | Failed | Failed |
| Reads only, some failed or found nothing | Completed; the answer was told only when one found nothing | Completed; the answer is always told |
| A read failed beside a write that was made | Completed, as above | Completed; the answer is told |
| **A read returned beside a write that failed** | **Completed** | **Failed** |
| A write's answer was lost, in an `operate` step | Failed | Failed |
| **The same in a `gather` step, beside a read that returned** | **Completed** | **Failed** |
| **A write refused for its arguments and never corrected, beside another call that returned** | **Completed** | **Failed** |
| **A Microsoft 365 write refused before anything was sent** | **Completed, "not confirmed complete"** | **Failed** |

1. The step's end rule asked whether any call had returned data, not whether a change it was
   to make had been made.
2. Microsoft 365 steps were left out of that rule altogether.
3. The server could tell that a *failed* call had only read (its result says so), but not what
   a call that *returned* had done.

## Fix

### One rule

An action step completes only if no call that can write is left failed. Typed facts decide;
nothing reads a message or a service's reply.

- **Can write** means: not known to have only read. An action whose definition only reads, the
  plugin (next section), the Microsoft 365 list of write functions, and an error's own HTTP
  method or `reads_only` field can each say that a call only read. A call that says nothing
  is taken as able to write.
- **Left failed** means no later call made it good. A later call does when it returned and was
  the same function with the same arguments. When the failed call was refused for what it asked
  (an argument refusal, or HTTP 400 or 422) it did nothing, so a later call of the same function
  that returned is the corrected request. A write whose answer was lost is never made good.

The step fails with `action_write_not_done`, or with the existing `operation_recovery_required`
when a write's answer was lost. Steps that depend on it are skipped by the rule that already
applied to a failed step.

### A plugin states which of its functions only read

`BasePlugin.call_only_reads(function_name, arguments)` answers for a call, from the plugin's
`READ_ONLY_FUNCTIONS`. Without it, a failed read in Log Analytics or Bitbucket would have failed
its step as a change that was not made. The SQL, Databricks and Snowflake plugins answer for a
statement from the action's `read_only` setting, MCP from a tool's `readOnlyHint` annotation, and
OpenAPI from the method of the operation the call runs. `call_operation` finds that operation with
the same lookup the call itself uses, loose matches included.

### What is recorded and said

- The step's observation (`action_call_outcomes`) lists every call: each that failed, each write
  that was made (`can_write`), and each read that returned. A revised plan reads what must not
  be repeated.
- The failure's text is written from typed counts, for example: "This step did not complete a
  change it was asked to make (the service answered HTTP 404), so steps that need it did not
  run. 1 other call that can make changes completed and was not undone. What 2 calls read is
  not shown here." When no other change was made it says "Nothing else was changed."
- The text carries these facts because the next turn's planner is given the saved reply and not
  a step's observation. Only a revision of the same turn's plan reads the observation.

### What a retry may do

- No attempt follows by itself: the step is one whose effects are uncertain, so a retry asks the
  person to confirm, as before.
- In an `operate` step, the operation journal saved any returned result as the call's result, an
  error included, and gave it back on a retry. A retry could therefore never make the change. A
  call the service refused with HTTP 4xx is now saved as refused, the state the journal already
  had for "nothing was done", and a confirmed retry may make it again.
- A write that was made is never made again. A 5xx answer is still saved and not repeated, and
  a write whose answer was lost still stops the step for review.

### Approval cards

A message or event waiting for the person's approval is not a failed call. It either stops the
step under its own code before the call is counted, or comes back with a delivery status and no
error.

## Known costs and limits

- **What a read returned in the same step is not shown in that turn.** The step failed, so its
  findings are not used. The reply says how many calls read something.
- Two different writes through one function, the first refused for its arguments and dropped, the
  second made, read as complete.
- A custom action that states nothing about its functions has a failed read counted as a change
  that was not made.
- A 404 to a delete can mean that the record was already gone. It still fails the step: the
  status is stated and the person decides.

Left out, each a follow-up:

1. An agent step whose agent calls action functions takes another path and is unchanged.
2. The SQL, Cosmos DB and RocksDB plugins return their errors inside a wrapper the step counts
   as returned data.
3. In a `gather` step, only the instructions keep an OpenAPI action from writing, and no journal
   is kept there.

## Files changed

- `functions_orchestration_actions.py`: the end rule, the call records and their corrections.
- `functions_orchestration_failures.py`: the failure, its counts and text, the observation.
- `functions_orchestration_schema.py`, `functions_orchestration_adapters.py`: carry them.
- `functions_orchestration_operations.py`: a refused call in the journal.
- `semantic_kernel_plugins/base_plugin.py` and the action plugins: which functions only read.

## Testing

- `functional_tests/test_orchestration_action_failed_write.py`: one case for each row above
  through the real OpenAPI plugin, action loop, adapter, executor and recovery, with the HTTP
  call stubbed; the Microsoft 365 and approval cases; the journal on a retry; and what each
  plugin states.
- Updated: `test_orchestration_action_not_found_result.py`, `test_orchestration_run13_findings.py`.
- `functional_tests/test_orchestration_run25_completed_results.py`: a turn that ends with no answer
  because a change was not made names the step as not finished, gives it no result to open, says what
  was not done, and still lists the steps that finished.
