# Week Bounds for the Planner and Layout Findings in the Answer Check

Version: 0.261.560
Fixed in: 0.261.560

## Issue

One Orchestrate run on Friday 4 December 2026 asked: "Catch me up on this week's email and
tell me what's on my calendar Monday." Two things went wrong in it.

1. **The wrong week.** The plan assumed that "this week" ran from "Monday, December 1, 2026"
   to the time of the request. 1 December 2026 was a Tuesday. That week's Monday was
   30 November, in the previous month, so the mail was searched from the wrong day.
2. **An answer marked incomplete over its layout.** The answer put a colon after each
   message's subject. The mail result lays each message out with an em dash, and the review
   marked the requested content missing over the separator alone. Its two corrections could
   not settle it. The check ended `incomplete` (`completeness_requirements_unmet`, one unmet
   requirement), and the answer was delivered ending with "A final check of this answer could
   not confirm all of it". A second run that day ended the same way.

## Root cause

### The week

The planner's context gave the moment of the request as a UTC timestamp,
`request_time_utc`. It gave no weekday and no dates, and the user's time zone reached the
planner only with workflow planning: the planning route kept the browser's time zone only
while a workflow feature was on. The planner counted the week out itself and got its Monday
wrong.

### The layout

The mail result carries a layout the server writes (`presentation`, from
`m365_mail_presentation` in `functions_m365_citations.py`), with an em dash between each
subject and its summary. The user's saved memory asks for no em dashes. The answer followed
the memory and the review held it to the result's layout. A review judgment had no way to
say that what it found concerned only the layout, so the finding counted as missing content:
it failed the check, asked for corrections, and its requirement was named in the reply.

## What changed

### Calendar facts for the planner

- New `functions_request_calendar.py`. `request_calendar(time_zone, now)` returns the time
  zone, the local time, today's date and weekday, and the date of every day of the previous,
  current and next week. Each week runs Monday to Sunday (ISO 8601). The dates are computed in
  the user's zone, so a Sunday evening in Los Angeles is a Sunday, not the Monday it already is
  in UTC. A missing zone, or one the server cannot load, gives UTC, and the result names UTC.
- `build_planner_context` takes the turn's `time_zone` and gives the planner
  `request_calendar` in place of `request_time_utc`. The planner prompt says what it holds.
- The planning route validates the browser's time zone and keeps it with every turn, not
  only while a workflow feature is on. Edits and revisions of a plan read the zone saved with
  the run, and a workflow task planned from chat uses its schedule's zone.
- Execution is unchanged: it reads the saved zone only for workflow proposals and results.

For 15:45 UTC on 4 December 2026 in `America/New_York`:

```json
{"time_zone": "America/New_York", "now": "2026-12-04T10:45-05:00",
 "today": {"date": "2026-12-04", "weekday": "Friday"},
 "weeks": {"previous": {"Monday": "2026-11-23", "Sunday": "2026-11-29"},
           "current": {"Monday": "2026-11-30", "Tuesday": "2026-12-01", "Sunday": "2026-12-06"},
           "next": {"Monday": "2026-12-07", "Sunday": "2026-12-13"}}}
```

(Shortened: each week lists all seven days.)

### Layout findings in the answer check

- Each judgment of the review has an `aspect`: `content`, or `presentation` when the
  requirement, or what is unmet in it, concerns only how the answer is laid out (separators,
  punctuation, emphasis, markup, list or table layout), every requested fact and item is
  present and supported, and neither the user's own request nor saved memory asks for that
  layout. The review's response schema requires the field and allows only those two values.
- A presentation finding never fails the check. On its own it asks for no correction: the
  check passes and the finding stays in its report. When a correction is made for content,
  the presentation findings go to the author with the content ones, each with its aspect.
- An answer delivered with unmet requirements names only content requirements. A
  presentation finding never withholds an answer and is never a line under "A final check of
  this answer could not confirm all of it".
- A judgment without an aspect, or with another value, is sent back once with the rule it
  broke (`judgment_fields_invalid` or `aspect_invalid`) and the fields or values allowed, the
  same way as any other malformed judgment. The diagnostic record names the rule.
- A check saved before this version has no aspects and is read as content, as it was then.
- The public report and the run's review rows carry each requirement's aspect. The V2 run
  details and the classic workflow details add "(layout only, not a gap in the answer)" to a
  presentation finding.
- Telemetry: a check that passes with presentation findings logs
  `[ORCHESTRATION_EXECUTOR] Answer check passed with presentation findings.` (INFO) with
  `presentation_finding_count`, `corrections` and `checks`. The records of an answer
  delivered with gaps, and of a check that did not pass, carry `presentation_finding_count`.

### Files

- `application/single_app/functions_request_calendar.py` (new)
- `application/single_app/functions_orchestration_context.py`
- `application/single_app/functions_orchestration_planner.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_orchestration_plan_editing.py`
- `application/single_app/functions_workflow_chat_execution.py`
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/static/js/workflow/completeness.js`
- `application/v2_ui/src/components/ui/TaskCompletenessDetails.tsx`
- `application/single_app/config.py`

## Testing

- New `functional_tests/test_orchestration_request_calendar.py` (17 tests): the run's moment
  (the week of Monday 30 November, with 1 December its Tuesday), a week whose Monday is in the
  previous year, the user's zone against UTC, missing and unknown zones, every day of 2026 and
  2027 in four zones, the planner's context and prompt, and the real planning route with every
  workflow feature off.
- New `functional_tests/test_task_completeness_presentation_findings.py` (14 tests): an answer
  whose only finding is a layout detail passes with no correction and nothing said in the
  reply; a layout finding reaches the author with a content correction; a content gap left
  after the corrections is the only one the reply names; a wrong claim beside a layout finding
  still withholds the answer; a layout finding beside a requirement the instruction rules out
  still passes, and is never a gap the answer stated; a judgment without an aspect, or with
  another value, is sent back once; the schema requires the aspect; a saved check without
  aspects is read as content; and two runs through the real answer step.
- `ui_tests/test_task_completeness_ui.py` checks the classic label of a presentation finding,
  and that a requirement saved without an aspect is shown as before.
- The checker stand-ins in 14 existing test files return an aspect. The two workflow planning
  context tests expect the time zone on the run with the workflow settings off, and the
  single-contract test expects the prompt to name `request_calendar`.
- The research planning harness (`functional_tests/test_support/orchestration_research.py`)
  gives the planner the real calendar at a fixed moment, so a captured context does not change
  with the day it is captured on.
- The five planner golden fixtures were recaptured. Every difference is the prompt sentence,
  `request_calendar` in place of `request_time_utc` in the planner's context, and the
  planner's line numbers in log sites.
- The Cosmos response boundary inventory has the new module digests. The planning route and
  the workflow task's planner call were reviewed again: no Cosmos call changed.

## Validation

| | Before | After |
| --- | --- | --- |
| What the planner is told on Friday 4 December 2026 | The UTC time; the week counted out by the planner | Today is Friday 2026-12-04; this week runs from Monday 2026-11-30 to Sunday 2026-12-06, in the user's zone |
| The user's time zone with every workflow feature off | Dropped by the planning route | Kept with the turn |
| A review whose only finding is the layout | The check fails, two corrections, the answer ends with "could not confirm all of it" | The check passes with the finding recorded; no correction; nothing is added to the reply |
| A content gap and a layout finding left after the corrections | Both named in the reply | Only the content gap is named |

## Not changed

- The mail result keeps its own layout, and nothing chooses between it and a saved memory.
  The check no longer fails over the difference.
- The calendar and mail tools read a date given without a time as a whole UTC day. The planner
  now has the right dates; a window in the user's own zone needs times with an offset, as the
  calendar's `now` shows.
- Orchestration shows Microsoft 365 times in UTC unless a workflow proposal or results
  feature is on: execution reads the saved time zone only then.
- Neither change is measured yet: whether the planner reads the calendar as intended, and how
  often a check passes with presentation findings, is for the next runs in the deployed app.
