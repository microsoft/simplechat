# Microsoft 365 Times in the User's Time Zone in Orchestrate

Version: 1.0.6
Fixed in: 1.0.6

## Issue

The week bounds fix in the same release (`ORCHESTRATION_WEEK_BOUNDS_AND_LAYOUT_FINDINGS_FIX.md`)
gives the planner the user's own dates, so "this week" starts on Monday 30 November 2026. It
named two faults it left under "Not changed". With every workflow feature off, an Orchestrate
turn that read the user's Microsoft 365 calendar or mail:

1. **Showed every time in UTC.** Event and message times reached the answer in UTC, whatever
   the user's time zone.
2. **Read the user's dates as UTC days.** The calendar and mail tools read a date or time
   written without a UTC offset in UTC, and a date alone as a whole UTC day. For a user in
   `America/Los_Angeles` (UTC-8 in December), Monday 7 December was read from 4 PM on Sunday
   to 4 PM on Monday: a meeting at 7:30 PM on Monday was left out and Sunday evening's were
   listed. Mail for the week through Friday 4 December left out a message received at 7 PM
   that Friday and included one received at 11:30 PM on the Sunday before the week began.

## Root cause

### The zone stopped at execution

With the week bounds fix, the planning route validates the browser's time zone and keeps it
with every turn. Execution gave it to the run context only while a workflow proposal or
results feature was on: `workflow_time_zone_configured(settings)` gated it in `HarnessExecution`
(`functions_orchestration_execution.py`) and in the retry check `_validate_retry_context`
(`route_backend_orchestration.py`). The Microsoft 365 action and agent steps
(`functions_orchestration_adapters.py`) write their display strings in the run context's
zone, so with every workflow feature off they had none and wrote UTC.

### The tools read bounds in UTC

`get_my_events` (`start_datetime`, `end_datetime`) and `get_my_messages` (`received_from`,
`received_to`) in `semantic_kernel_plugins/msgraph_plugin.py` read a bound without an offset
as UTC. The planner writes the user's dates into each step's task, and a date the step's
model passed on without an offset was read as a UTC day, so the user's Monday was read as
UTC's Monday. The parameter descriptions said a date alone was a whole UTC day, and a result
did not say which zone its times were in.

## What changed

### Every run has the turn's zone

- `HarnessExecution` and `_validate_retry_context` give the run context the zone saved with
  the turn on every turn, whatever workflow features are on. A turn whose request carried no
  zone runs without one, as before.
- With every workflow feature off, nothing else reads the zone: the answer's local-time line
  and the workflow steps still need their workflow feature and planning context. The
  Microsoft 365 steps are the only thing that changes.
- A workflow task run through chat orchestration records its schedule's zone on its turn
  (the week bounds fix), so its Microsoft 365 steps now read and show that zone too.

### The tools read and report times in the user's zone

- New `m365_time_zone()` in `functions_m365_citations.py`: the current execution's zone as
  `(tzinfo, name)`, the user's, or UTC when there is none. The display strings and the tools
  use the same zone.
- `get_my_events` and `get_my_messages` read a bound without a UTC offset in that zone. A
  bound with an offset or a Z is read as written. As an end, a date alone includes that whole
  day: the bound is the next local midnight, so a day a clock change makes 23 or 25 hours long
  is read whole. Microsoft Graph is still sent UTC. Graph's own times and the tools' bounds go
  through one parser, `_parse_iso_datetime`; a time without an offset is UTC for Graph and the
  user's zone for a bound.
- Each result's `coverage` gives its bounds, its first and last times and its `continue_with`
  arguments with the UTC offset of the user's zone (for example `2026-12-07T00:00:00-08:00`),
  or in UTC with a Z when there is no zone. A new `time_zone` field names the zone ("UTC" when
  there is none). Calling again with `continue_with` reads exactly the same instants.
- The parameter descriptions say that a value without a UTC offset is in the user's time
  zone and that an end given as a date alone includes that whole day.

For a user in `America/Los_Angeles` asking for Monday 7 December 2026 (`start_datetime` and
`end_datetime` both `2026-12-07`):

| | Before | After |
| --- | --- | --- |
| Window sent to Graph | `2026-12-07T00:00:00Z` to `2026-12-08T00:00:00Z` | `2026-12-07T08:00:00Z` to `2026-12-08T08:00:00Z` |
| `coverage.start_datetime` | `2026-12-07T00:00:00Z` | `2026-12-07T00:00:00-08:00` |
| `coverage.time_zone` | (none) | `America/Los_Angeles` |
| A meeting at 7:30 PM on Monday | Left out | Listed, "Mon, Dec 7, 2026, 7:30 PM – 8:00 PM PST" |

### Classic chat

Classic chat already writes its Microsoft 365 display strings in the browser's zone
(`set_request_m365_display_time_zone` in `route_backend_chats.py`). There too a bound without
an offset is now read in that zone, the one its times were already shown in.

### Files

- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_orchestration_executor.py` (comment)
- `application/single_app/functions_orchestration_workflow_context.py` (docstring)
- `application/single_app/functions_m365_citations.py`
- `application/single_app/semantic_kernel_plugins/msgraph_plugin.py`
- `application/single_app/config.py`
- `functional_tests/cosmos_response_boundaries.json`

## Testing

- New `functional_tests/test_m365_mail_calendar_user_time_zone.py` (15 tests): Monday in
  `America/Los_Angeles` read whole, with its evening meeting shown in local time; the week's
  mail keeping Friday evening and leaving out the Sunday before; the same requests without a
  zone, read and shown in UTC and named as such; bounds with a Z, with an offset and without
  one; days a clock change makes 23 or 25 hours long in two zones; a continuation reading the
  same instants; the parameter descriptions; and an action step through the real adapter with
  the run context's zone and with none.
- New `functional_tests/test_orchestration_execution_user_time_zone.py` (5 tests): a turn
  planned and run through the real routes with every workflow feature off, in
  `America/Los_Angeles` and with no zone, and the retry check rebuilding the same context.
- Run against the earlier tool and citation code, 13 of the 15 fail; run against the earlier
  execution and route code, the two west-of-UTC cases of the 5 fail. The rest are the version
  checks and cases whose result does not change without a zone.
- Two existing tests expected a run to get no zone while neither workflow proposals nor
  results were on. They now expect the turn's zone:
  `test_orchestration_workflow_planning_context.py` (a turn saved while proposals were on, run
  after they were turned off, still without its planning context) and
  `test_orchestration_workflow_run_planning_context.py` (only workflow runs on, the run keeping
  its planning context for runs).
- The other existing tests of the Microsoft 365 tools, citations, adapters and actions, of the
  orchestration routes, execution, continuation and workflow planning, the five planner
  golden fixtures and the workflow chat and plan replay goldens pass unchanged, one pytest
  process per file. The planner and its prompt did not change, so no golden was recaptured.
- The Cosmos response boundary inventory has the new module digests of the three
  orchestration modules. No owner's own body or Cosmos call changed, so no owner needed a new
  review; the checker reports no review gaps.

## Validation

| | Before | After |
| --- | --- | --- |
| Microsoft 365 display strings with every workflow feature off | UTC | The user's zone, with its abbreviation |
| "Monday" for a user west of UTC | Read from Sunday afternoon to Monday afternoon | Read from the user's midnight to the next |
| A result's coverage times | UTC with a Z, the zone unnamed | With the zone's offset, the zone named in `time_zone` |
| A result's coverage times without a zone | UTC with a Z, the zone unnamed | UTC with a Z, `time_zone` "UTC" |
| A day a clock change shortens or lengthens | Read as a 24-hour UTC day | Read whole, 23 or 25 hours |

## Not changed

- A workflow run outside chat orchestration sets no Microsoft 365 zone, so its tools read and
  show UTC, and each result names UTC as its zone. From 1.0.7 the classic workflow runner
  gives them the run's zone (`WORKFLOW_RUNNER_M365_TIME_ZONE_FIX.md`).
- The step's model still writes the bounds. One it gives with a UTC offset or a Z is read as
  written; the descriptions tell it that a value without an offset is in the user's zone.
- Not measured yet: whether a step's model passes the user's dates as the planner wrote them,
  and whether answers show local times, is for the next runs in the deployed app.
