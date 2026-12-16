# Golden Source Line Numbers Fix

**Fixed in version: 1.0.252**

Version reference: `application/single_app/config.py`, `VERSION = "1.0.252"`.

## Issue

`test_planning_is_byte_identical_when_handoff_is_unavailable` in
`functional_tests/test_orchestration_workflow_handoff_off_golden.py` failed in all four of its cases
when lines were added above `normalize_plan` in `functions_orchestration_schema.py`. Nothing the
planner does had changed. Each such change needed the 2.5 MB fixture recaptured, or the module kept
at the same length.

## Root cause

The test compares the planner's log entries with a saved fixture. 26 of the 66 saved entries hold
`error_site`, which names where a refusal was raised as `file.py:function:line`, up to six frames.
The line numbers belong to four modules: the plan schema, the planner, workflow runs and workflow
proposals. An edit above any of those functions moved them.

A line number is useful in telemetry, where it finds the statement that raised. In a golden it says
where code sits in a file, not what the code did.

## Fix

| Part | Change |
| --- | --- |
| `functions_appinsights.py` | `format_error_site` writes the text and `error_site_frames` reads it back. `exception_log_fields` uses the writer. What is logged is unchanged, with its line numbers. |
| `functional_tests/test_support/golden_records.py` | `golden_log_record` returns a log entry as a golden stores it. `SOURCE_POSITION_FIELDS` lists each field that holds a source position and the form stored for it. `error_site` is stored as the file and function of every frame, in order. A value that is not an `error_site` raises an error. |
| `test_orchestration_workflow_handoff_off_golden.py` | Its log recorder uses `golden_log_record`. |
| `test_golden_fixtures_hold_no_source_line.py` | New. Reads every JSON file under `functional_tests/` and `ui_tests/`, and names the file, the path and the value of any line number of an application source file, in any field. |

The recorder is used both when the fixture is written and when it is compared, so the two sides
always have the same form. The comparison is still exact for prompts, payloads, plans, validation
errors, log messages and every other log field.

The fixture was recaptured through pytest. Exactly 26 lines changed, each an `error_site` that lost
its line numbers.

The four other planner goldens hold no log entries. Statements in their headers that they pin
`error_site` line numbers were wrong and are removed.

## What a golden no longer tells apart

Two refusals raised by the same function on different lines now have the same `error_site` in the
fixture. Their entries still differ by validation code, rule and reason.

## Testing

| Check | Result |
| --- | --- |
| 11 blank lines added above `normalize_plan`, not committed | All five planner goldens pass. |
| A frame's function renamed, a frame removed, a log message changed, a validation rule changed, a prompt line changed, each in the fixture, not committed | The golden fails each time. |
| The fixture as it was before this fix | The new test fails and names the file and each path. |

`test_golden_fixtures_hold_no_source_line.py` also checks that the logged text keeps its line
numbers and that the reader returns the frames of the real traceback.

## Not changed

Other telemetry fields hold a source line. No fixture records them, and the new test would name one
that did.

- `_refusal_detail` in `route_backend_orchestration.py` writes `error_site` as `file.py:line`,
  without the function.
- `_fault_location` is defined three times, in `functions_workflow_assist.py`,
  `functions_editor_assist.py` and `functions_review_assist.py`.
