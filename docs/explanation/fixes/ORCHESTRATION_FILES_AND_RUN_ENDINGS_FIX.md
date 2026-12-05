# Word and PDF Content Checked When It Is Written, and Closed Runs Reported as Saved

Version: 1.0.9
Fixed in: 1.0.9

Items 29, 34, 46, 53, 54 and 90 of section 5.1 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](../features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md).

## Issue

| Item | What was seen | Cause |
| --- | --- | --- |
| 53 and 90 | A Word or PDF file refused for its content. On 0.261.508 two turns spent 10 to 12 minutes each on a refused PDF. On 0.261.555 a Word file and a PDF were refused 8 times in 2 turns | The renderer holds the content rules and applies them only when the file is rendered, after the content is kept. From 1.0.2 the planner is given the rule, but the author of the content is not. A slide deck's content is checked when it is written, and its author corrects it |
| 34 | A run whose saved record says completed was reported to its client as failed, with its message not saved. On 0.261.490 that was every run ending (225 of 225) | The final event was built after the run was closed, from the close's reply, and three writes followed the close with no guard: the outcome log, the question's planning status and a retried question's attempt state. An error from any of them reached `_finish`, which reported the run as failed |
| 29 | On 0.261.482 an answer was published and then not found when read back (`message_not_saved`) | Not explained. The publish returned nothing, and the read after it had no record of its own: which read, its status code, the time since the publish and how the publish ended were not logged |
| 54 | A rendered file took two to four minutes on 0.261.508, mostly in the checks around the render | The renderer's own parts were one `render` phase, the checks around the render were not timed, and the record held neither the file's format nor its size |
| 46 | On 0.261.495 two Word files were refused as invalid data and one PowerPoint file was not found after rendering. None could be traced | From 1.0.2 a refusal's rule is logged with the render attempt. Where in the content it is, its measurements and the renderer's own code were not, and the failed step's record held none of them. A file not found after it was staged did not say whether the file or its message was missing |

## What changed

### Word and PDF content checked when it is written (items 53 and 90)

- A step that prepares markdown or text content is followed by a check of each enabled file
  step of the plan that renders that content as a Word or PDF file. The check renders the
  content with the file step's own request (format, profile and title), the rendering
  service's limits and the same choice of images the file step makes, and discards the file.
  The rules stay in one place: the renderer applies them at both points.
- A PDF is laid out at the check as it is when it is rendered, so a layout refusal
  (`text_not_laid_out`, `content_outside_the_page`, `image_not_laid_out`) is found there too.
- A refusal goes back to the content's author as a typed finding,
  `result_file_content_refused`, with one validation difference per refused file: its
  format, the rule, where it is (`block_number` and `block_tag`, `line_number`,
  `page_number`, `in_title`) and the measurements. Names and counts only. No text of the
  content is in a finding.
- The finding is the same bounded correction a slide deck's layout gets:
  - With the answer check off, it is the single corrective call (logged as
    `compose_file_content_retry`). The author is asked for the complete prepared text again.
  - With the answer check on, it is a deterministic finding of the check while the shared
    correction allowance (`chat_orchestration_completeness_max_corrections`) has a
    correction left.
- Content still refused once the correction is spent is kept. Its file step refuses it
  under the same rule, and the planner is given the rule as in 1.0.2.
- A chart with no values is left out of the content before it is checked, as it is left out
  before the content is kept.
- What is not a finding: a stop of the run during the check (`stopped`), an input that could
  not be read, such as an image (`not_checked`), a file request the file step cannot make
  (that step refuses it), and a file step that is disabled or renders another format.
- A size rule, such as a table with more columns than Word allows, is a refusal of the
  content (`size_limit`), at the check and at the render. The same content renders the same
  way, so a failed file step on a size rule is not run again unchanged.
- Setting: `enable_chat_orchestration_file_content_check` (Admin Settings, Chat
  Orchestration, "Check Word and PDF content when it is written"), on by default. Off, the
  rules apply only when the file is rendered.

### A closed run is reported with its saved outcome (item 34)

- The final event is built from the record as the close saves it, before the close: the
  record the last update returned, with the lease released. The outgoing-action cards on it
  are read from that record too.
- After the close, the outcome log (`outcome_log`), the question's planning status
  (`question_settle`) and a retried question's attempt state (`retry_attempt_state`) are
  guarded. An error in any of them is logged with its type, its code location and that stage,
  and changes nothing the client is told.

### Logging

- Item 29. "A read of the message store did not confirm the run's answer.", stage
  `answer_confirmation`: `read_kind` (`answer_after_publish`, `answer_before_delivery`),
  `read_outcome` (`not_found`, `failed`, `different`), `status_code`, `sub_status_code`,
  `ms_since_publish`, `finalize_attempt`, `attempt_index`, the error's type and code
  location, and how the publish ended: `publish_attempt` (which of the two tries saved it),
  `publish_operation` (`create` or `replace`), `publish_acknowledged` (false when the message
  was found saved after the store's reply was lost), `publish_returned_record` and
  `publish_status_code`.
- Item 54. "A file render attempt finished." now holds `output_format`, `size_bytes`, the
  file's counts (`page_count`, `layouts_tried`, `block_count`, `table_count`, `image_count`,
  `slide_count`, where the file has them) and, as `<phase>_ms`: `source_open`, `render`,
  and inside the render `source_read`, `diagrams`, `content_check`, `layout`, `layout_check`
  and `write`; then `verify`, `intent`, `stage`, `reconcile` and `commit`; and the checks
  around the render, `claim_checks` and `source_checks`. Phases nest: `render_ms` includes
  the renderer's parts, and a check made during the layout is counted in both.
- Items 53 and 90. One record per file checked: "Prepared content was checked against its
  file's rules.", stage `file_content_check`, with `outcome` (`accepted`, `refused`,
  `stopped`, `not_checked`), `output_format`, `check_ms` and its phases, the counts, the
  file step's and the content step's hashed ids, and for a refusal `render_rule` and its
  places and measurements.
- Item 46. A refused render attempt and the failed file step's record carry `render_rule`
  and `refusal_<fact>` for every count or yes-or-no the refusal names. The attempt also
  carries `renderer_code`, the renderer's own code before it is classified
  (`unsupported_content` and `invalid_input` are both `invalid_data` once classified). A
  staged file that is not found says what was not found: `staging_check` is `no_intent`,
  `file_not_found` or `message_not_found`.
- `renderer_code`, `read_kind`, `read_outcome`, `publish_operation` and `staging_check`
  reach the log as their values.

### Run 15's render failures, from the log alone (item 46)

The eight refused renders of 0.261.555 (a Word file and a PDF) would now be logged with the
rule, the renderer's code, the format, the hashed file step, the block and the measurements,
on the attempt and on the failed step. Content written by a compose step is now checked
before it is kept, so the first refusal goes back to its author. The PowerPoint file of
0.261.495 that was not found after rendering would say whether its file or its message was
missing. An error raised by the store itself is logged with its type and code location, as
before.

## Files modified

- `application/single_app/functions_orchestration_rendering.py`: the check
  (`check_prepared_file_content`, `OrchestrationRenderingService.check_prepared_report`), one
  image resolver for the check and the render, `size_limit` as a content refusal, the
  attempt's phases, format, counts, renderer code, refusal fields and staging check.
- `application/single_app/functions_orchestration_composition.py`: the finding is returned
  to the content's author, in the single corrective call or inside the answer check while a
  correction remains. A correction for prepared text asks for the text. (A small change in
  the answer's area.)
- `application/single_app/functions_orchestration_services.py`: the check is bound to the
  run's context.
- `application/single_app/functions_office_file_renderers.py`,
  `functions_generated_office_adapters.py`, `functions_generated_file_exports.py`: every
  refusal of report content says where it is and its measurements; the PDF layout check;
  the renderer's phases.
- `application/single_app/functions_orchestration_execution.py`: the final event before the
  close, the guarded writes after it, and the record of a read that did not confirm the
  answer.
- `application/single_app/functions_orchestration_recovery.py`: the publish returns how it
  ended.
- `application/single_app/functions_orchestration_artifacts.py`: the check after staging
  says what it did not find.
- `application/single_app/functions_orchestration_executor.py`: the failed file step's
  record carries the refusal.
- `application/single_app/functions_appinsights.py`: five new log codes.
- `application/single_app/functions_settings.py`, `admin_settings_fields.py`,
  `route_frontend_admin_settings.py`, `templates/admin/_panes/chat-orchestration.html`: the
  setting.

## Testing

- New `functional_tests/test_orchestration_prepared_file_content_check.py` (20 tests). Five
  run the real harness with the real renderers: a Word and a PDF refusal returned to the
  author and the corrected content rendered; content still refused after its correction,
  refused by its file step under the same rule; the finding inside the answer check while a
  correction remains, and the content kept once the allowance is spent; the setting off.
  The others cover which file steps are checked, a stop, an unreadable input, one finding
  per refused file, `size_limit`, the correction's wording, the check after staging, the
  phase times, and every refusal fact reaching the log as its value.
- New `functional_tests/test_orchestration_run_endings_after_close.py` (8 tests): an error
  in each of the three writes after the close leaves the client told the saved outcome; the
  final event is built before the close; an answer not found, or different, when read back
  is logged with its read and its publish, and each field reaches the log as its value; how
  a publish ended.
- `functional_tests/test_orchestration_run15_findings.py`: a refusal now says where it is.

## Not changed, and not established

- An error between the publish and the close (touching the conversation, mirroring a shared
  thread, usage reporting) still ends the run as failed with its message not saved, while
  the message is published.
- Why an answer was not found when read back on 0.261.482 is not established. The next
  occurrence is logged with its read and its publish.
- The check adds one render for each Word or PDF file step that reads the content, for each
  candidate checked. Its time is logged as `check_ms`; it is not measured.
- A slide deck keeps its own check at preparation; this check does not apply to it.
- A report written by a document analysis or comparison (its optional `report` output) is
  checked only when its file is rendered.
- None of it is measured until the next run.
