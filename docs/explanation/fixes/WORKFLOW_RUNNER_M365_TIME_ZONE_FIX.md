# Microsoft 365 Times in a Workflow Run's Time Zone

Version: 1.0.7
Fixed in: 1.0.7

## Issue

The 1.0.6 fix (`ORCHESTRATION_M365_USER_TIME_ZONE_FIX.md`) gave Orchestrate's Microsoft 365
steps the turn's time zone, and made the Graph calendar and mail tools read a date or time
written without a UTC offset in that zone. It left the classic workflow runner out, as its
"Not changed" section said: a workflow run gave the tools no zone, so they read and showed UTC.

Take a workflow scheduled for 7:00 AM every Monday in `America/Los_Angeles` (UTC-8 in December)
that asks what is on the calendar today. On Monday 7 December 2026 the run tells its model the
local date, and the model asks `get_my_events` for `2026-12-07`. Before this fix:

1. **The user's Monday was read as a UTC day.** The tool asked Graph for 4 PM on Sunday to 4 PM
   on Monday, Los Angeles time. A meeting at 7:30 PM on Monday was left out, and Sunday
   evening's were listed. A run reading the week's mail through Friday 4 December left out a
   message received at 7 PM that Friday and included one received at 11:30 PM on the Sunday
   before the week began.
2. **Every time was shown in UTC.** Event and message times in the tool's results and source
   cards were in UTC, whatever the schedule's zone.

## Root cause

A workflow run records a time zone: `time_zone` in its run record, which is the zone the run's
first attempt recorded, else the calendar schedule's `timezone`, else a `time_zone` saved on the
workflow, else UTC. A calendar workflow's prompt
also gets a local-time line in the schedule's zone. But nothing gave the zone to the Microsoft
365 tools. They read it from `m365_display_time_zone(...)` in `functions_m365_citations.py`, a
context variable. Orchestrate's action and agent steps enter it with the run context's zone
(`functions_orchestration_adapters.py`); the classic runner never entered it, so the tools had
no zone and used UTC.

## What changed

`_run_authorized_workflow_impl` in `functions_workflow_runner.py` enters
`m365_display_time_zone(run_record['time_zone'])` as soon as the run record is saved, and holds
it for the rest of the run. That covers every step after it: File Sync, URL Access, the task
sequence or the legacy dispatch with its agent and model steps (a model task that reads
Microsoft 365 sources through the organization's Enterprise Connections among them), the
assistant message, results delivery and the alert. The rest of the function moves one level
deeper, inside the `with` block. Nothing else in it changed; `git diff -w` shows only the
added lines.

- The zone is the one the run records, so the tools, the run record and results delivery
  (which formats its times in `run_record['time_zone']`) agree.
- A resumed run keeps the zone its first attempt recorded, even if the schedule's zone has
  changed since, so a run that waited for a Microsoft 365 approval or sign-in resumes in the
  zone it started in.
- A run with no zone (an interval schedule or none, and no zone saved on the workflow) runs in
  UTC. Its tools read and show UTC and name it, as they did.

### How the zone reaches the tools

`m365_display_time_zone` sets a `ContextVar`. A new thread or `run_in_executor` does not carry a
context variable unless the context is copied, so each path from the run to a tool was checked:

- A run's steps run on the thread that runs the run: `_execute_cancelable_workflow_step` calls
  each one inline. `asyncio.run(...)`, around each agent and model step, runs its coroutine in a
  task, and a task copies the current context. A model task with Microsoft 365 sources loads
  their actions into its kernel and runs the same way.
- Semantic Kernel runs a turn's function calls with `asyncio.gather`, whose tasks copy the
  context. It calls a synchronous plugin function such as `get_my_events` directly on the
  event loop's thread (`KernelFunctionFromMethod`), and the plugin invocation logger calls it
  inline. In Semantic Kernel 1.39.4 only the Bedrock connectors use `run_in_executor`.
- The agent delegation runtime awaits an agent with `asyncio.ensure_future`, which copies the
  context, or, for a stream, in a context copied from the current one (`await_agent_operation`
  in `agent_delegation_runtime.py`).
- A durable run starts on a worker thread (`functions_workflow_runtime_worker.py`), which does not
  inherit its caller's context. The zone is entered inside the run, on that thread.
- A task run through chat orchestration (`functions_workflow_chat_execution.py`) runs on the
  run's thread, and Orchestrate's steps enter the zone its turn records, the schedule's.
- A plan replay task (`functions_workflow_plan_replay.py`) runs its plan as Orchestrate on a
  thread of its own. Its steps use the zone its turn records, as before: the schedule's, else
  the zone of the turn the plan came from, else UTC.
- The document action executor copies the context for its model calls, and runs no tools.

For the Monday workflow above (`start_datetime` and `end_datetime` both `2026-12-07`):

| | Before | After |
| --- | --- | --- |
| Window sent to Graph | `2026-12-07T00:00:00Z` to `2026-12-08T00:00:00Z` | `2026-12-07T08:00:00Z` to `2026-12-08T08:00:00Z` |
| `coverage.start_datetime` | `2026-12-07T00:00:00Z` | `2026-12-07T00:00:00-08:00` |
| `coverage.time_zone` | `UTC` | `America/Los_Angeles` |
| A meeting at 7:30 PM on Monday | Left out | Listed, "Mon, Dec 7, 2026, 7:30 PM – 8:00 PM PST" |

### Files

- `application/single_app/functions_workflow_runner.py`
- `application/single_app/config.py`
- `functional_tests/test_workflow_runner_m365_time_zone.py` (new)
- `functional_tests/test_workflow_run_time_context.py` and
  `functional_tests/test_workflow_cancellation.py`: their compiled copies of the run function
  get the new name
- `functional_tests/test_workflow_task_result_handoff.py`: its whole-run harness, which the
  workflow integration tests share, gets the real `m365_display_time_zone`. That import changes
  the file's imports, so its `RunItemsContainer` double moves off the legacy inline baseline to
  the SDK default: its `upsert_item` returns the installed SDK's `CosmosDict` through its base
  class's response, as its reads already did.
- `functional_tests/cosmos_response_boundaries.json`
- `docs/explanation/fixes/ORCHESTRATION_M365_USER_TIME_ZONE_FIX.md`: its "Not changed" note
  points here

## Testing

- New `functional_tests/test_workflow_runner_m365_time_zone.py` (7 tests). The real
  `_run_authorized_workflow_impl` is compiled from the runner with its storage and messages
  doubled, and runs whole. Its step does what an agent or model step does: `asyncio.run` around
  a Semantic Kernel chat call with automatic function calling. A scripted model asks for one
  Graph call, and Semantic Kernel runs the real Graph plugin, with scripted Graph responses, as
  a gathered function call. The tests cover a weekly schedule in `America/Los_Angeles` reading
  Monday, through both the task sequence and the legacy dispatch; the same run reading the
  week's mail; a run from an interval schedule, in UTC; a resumed run keeping its recorded
  zone; and a run on a worker thread whose caller holds another zone. Each checks the window
  sent to Graph, the result's coverage and zone, the times shown, and that the zone ends with
  the run.
- Run against the runner without this change, the six behaviour tests fail: the step sees no
  zone, and the west-of-UTC runs send Graph UTC days. The seventh is the version check.
- Existing tests that compile or run the run function pass, one pytest process per file:
  - those that compile it on their own: `test_workflow_run_time_context.py` (its prompt
    goldens unchanged), `test_workflow_cancellation.py`,
    `test_workflow_authoring_sdk_boundaries.py` and `test_workflow_plan_replay_routes.py`;
  - the 15 files that run whole runs through the harness in
    `test_workflow_task_result_handoff.py`: that file, `test_workflow_runtime_integration.py`,
    `test_workflow_policy_failures.py` (but see below), `test_agent_message_name_compatibility.py`,
    `test_workflow_m365_rebase_integration.py`, `test_workflow_repeat_execution.py`,
    `test_workflow_repeat_dispatcher.py`, `test_workflow_data_flow_execution.py`,
    `test_workflow_structured_flow.py`, `test_workflow_structured_edges.py`,
    `test_workflow_structured_publication.py`, `test_workflow_loop_native_analysis.py`,
    `test_workflow_loop_reporting_integration.py`, `test_analysis_unavailable_message_families.py`
    and `test_analyze_live_write_fences.py`. `test_workflow_task_result_handoff.py` also passes
    with network access blocked, as the contract gate runs it;
  - other runner and Microsoft 365 tests: `test_agent_delegation_workflow_actor.py`,
    `test_agent_workflow_runtime_usage.py`, `test_analyze_backend_saved_integration.py`,
    `test_group_workflows_feature.py`, `test_personal_workflows_feature.py`,
    `test_workflow_alert_agent_signal.py`, `test_workflow_alert_error_redaction.py`,
    `test_workflow_url_access_policy.py`, `test_m365_source_citations.py`,
    `test_m365_mail_calendar_user_time_zone.py` and `test_m365_mail_calendar_search.py`.
- In `test_workflow_policy_failures.py`, 66 of 67 tests passed, and alone two of the six cases
  of `test_policy_contract_cold_imports_without_cloud_bootstrap` hit their 60-second limit.
  Each case starts a fresh Python that imports the policy modules, none of which loads the
  runner. Timed alternately on this branch and the unchanged base, that probe took 34 to 66
  seconds on either, so on a loaded machine it can time out on both.
- No test asserts on runner source text that the deeper indentation changed: every string of
  eight or more characters in `functional_tests` and `ui_tests` that occurs in the runner
  before this change still occurs in it.
- The Cosmos response boundary inventory has the runner's new module digest for its 14
  owners. `_run_authorized_workflow_impl`'s own digest changed, because its body now sits in
  the `with` block; its contract has a review sentence saying its Cosmos read and the use of
  its response are unchanged. `RunItemsContainer` is recorded as an SDK-default double with
  `test_workflow_task_result_handoff.py` as its runtime evidence, which the contract gate now
  runs, and its legacy exemption is removed. The checker reports no review gaps.

## Validation

| | Before | After |
| --- | --- | --- |
| Zone of a workflow run's Microsoft 365 steps | None, so UTC | The run's recorded zone |
| "Monday" for a schedule west of UTC | Read from Sunday afternoon to Monday afternoon | Read from the schedule's midnight to the next |
| Event and message times in a scheduled run | UTC | The schedule's zone, with its abbreviation |
| A result's coverage times | UTC with a Z, `time_zone` "UTC" | With the zone's offset, the zone named in `time_zone` |
| A run with no schedule zone | UTC, named as such | Unchanged |

## Not changed

- How a run's zone is chosen: the zone its first attempt recorded, else its calendar
  schedule's `timezone`, else a `time_zone` saved on the workflow, else UTC. An interval
  schedule has no zone, so a workflow with neither a calendar schedule nor a zone of its own
  runs in UTC, and a manual Run does not take the browser's zone.
- The step's model still writes the bounds. One it gives with a UTC offset or a Z is read as
  written; the parameter descriptions tell it that a value without an offset is in the user's
  zone.
- Not measured yet: whether a scheduled run in the deployed app reads the calendar and mail by
  the schedule's days and shows local times is for the next runs there.
