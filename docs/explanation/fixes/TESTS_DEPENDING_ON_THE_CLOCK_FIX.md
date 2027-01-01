# Four tests no longer depend on when or how fast they run

Fixed in version: **1.0.428**

## Issue

On 1 January 2027 the checks on the Staging to main pull request failed on code that had passed
every check three days earlier. The failures came from four tests:

- `ui_tests/test_v2_control_center_activity_logs.py::test_times_default_to_local_and_the_utc_choice_is_remembered`
  failed on every run from that day on.
- `functional_tests/test_document_transform_core.py::test_best_effort_applied_skipped_unresolved_and_preservation`
  failed once, and could fail again on any run.
- `ui_tests/test_admin_shared_ai_connections_classic.py::test_classic_duplicate_editor_preserves_image_profiles_and_secret_copy_policy`
  and `ui_tests/test_content_screening_classic.py::test_classic_queued_candidate_polls_until_complete_without_premature_approval`
  failed now and then. Both had failed on earlier pull requests too.

## Root cause

- **Activity Logs test.** The time cell leaves the year off a time in the current year and shows
  it for any other year (`formatActivityTime` in `application/v2_ui/src/lib/activityLogs.ts`).
  The test's records are dated 2026-10-01 and it expected `Oct 1, 8:00:00 AM`. That held only
  while the calendar year was 2026. From 2027 the page shows `Oct 1, 2026, 8:00:00 AM`, which is
  what it should show.
- **Document transformation test.** The test builds an archive from its files, transforms it,
  builds the archive again and compares the two, to show that the files were left as they were.
  Its helper wrote each entry with `writestr(name, data)`, which stamps the entry with the current
  time. A zip keeps that time to two seconds, so the two archives differed whenever a two-second
  boundary fell between them.
- **The two classic browser tests.** Each presses a button in a confirmation dialog, and the page
  closes the dialog in answer. Bootstrap ignores a close that arrives while a dialog is still
  opening, so when the press landed in that short window the dialog stayed open: over the
  endpoint editor in one test, and for good in the other. `ui_tests/fixtures/bootstrap_modal.py`
  has had a wait for this since 1.0.336, and three other tests use it. These two did not.

Only the tests change. In the first two cases the application was right. In the third, a person
who presses the button within the first third of a second sees the same stuck dialog; that is a
matter for the classic pages themselves and is not changed here.

## Fix

- **Activity Logs test.** The test sets the page's clock to a moment in the year of its records
  before it opens the page, as `test_relative_ranges_follow_the_clock_on_refresh_and_export` in the
  same file already does. A new test, `test_a_time_from_another_year_shows_its_year`, sets the
  clock to 2027 and checks that the same record shows its year. Both sides of the rule are now
  tested on purpose, where one of them used to pass by the date of the run.
- **Document transformation test.** `archive_bytes` writes every entry with one fixed time, and
  with the compression and file attributes that `writestr` gives a name, so nothing else about the
  archives changes.
- **The two classic browser tests.** `confirm_action` in the Content Screening test, which eleven
  steps go through, and the key warning in the AI Connections test call `wait_for_modal_shown`
  before they press the button. The AI Connections test also checks that the warning has closed
  before it goes on, so a stuck warning is reported where it happens.

## Files modified

| File | Change |
| --- | --- |
| `ui_tests/test_v2_control_center_activity_logs.py` | Fixed clock for the time cell test, and a new test for a time from another year |
| `functional_tests/test_document_transform_core.py` | One fixed entry time in the archive helper |
| `ui_tests/test_content_screening_classic.py` | Every confirmation waits for its dialog to finish opening |
| `ui_tests/test_admin_shared_ai_connections_classic.py` | The key warning waits the same way, and is checked closed |
| `application/single_app/config.py` | Version 1.0.428 |
| `docs/explanation/release_notes.md`, `docs/explanation/release-notes/` | Release note |

## Validation

Run on 2027-01-01, on the real clock, before and after the change:

| Check | Before (1.0.426) | After (1.0.428) |
| --- | --- | --- |
| `ui_tests/test_v2_control_center_activity_logs.py` | 1 failed, 13 passed | 15 passed |
| Two archives of the same files, built 2.1 seconds apart | Different | Identical |
| `functional_tests/test_document_transform_core.py` | Passes or fails with the time of the run | 71 passed |
| Key warning, Continue pressed the moment it starts to open | Warning stays open over the editor | |
| Key warning, Continue pressed after `wait_for_modal_shown` | | Warning closes, editor opens |

The two classic test files pass on a developer machine with and without the change, because the
window is short there. On the pull request checks they failed three times in one afternoon.

## Impact

No change for people who use SimpleChat or for administrators. Pull requests opened from 2027 on
no longer fail the browser test shard that holds the Activity Logs test, and the shard that holds
the two classic tests fails less often.
