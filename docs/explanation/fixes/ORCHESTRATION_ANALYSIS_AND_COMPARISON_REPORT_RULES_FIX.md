# Analysis and Comparison Reports and Their Word and PDF Rules

Version: 1.0.18
Fixed in: 1.0.18

Items 53 and 90 of section 5.1 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](../features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md).
Follows [ORCHESTRATION_FILES_AND_RUN_ENDINGS_FIX.md](ORCHESTRATION_FILES_AND_RUN_ENDINGS_FIX.md)
(1.0.9).

## Issue

From 1.0.9, content a compose step writes for a Word or PDF file is held to that file's rules
when it is written. A refusal goes back to the content's author as a typed finding,
`result_file_content_refused`, for one bounded correction. A report written by a document
analysis or a document comparison (the step's optional `report` output, which a file step can
render as a Word file or a PDF) was left out. It was checked only when its file was rendered.

The question for 1.0.18 was whether those reports could be held to the same rules when they are
written, with the same check (`check_prepared_file_content`), returned to the report's author
through the correction each producer already has.

## Root cause: neither report has an author that can be corrected

The code of both producers shows that no correction can return a refusal to the author of the
report.

| Producer | Who writes the report | The corrections it has | Why a refusal cannot go back |
| --- | --- | --- | --- |
| Document analysis (`document_analyze`) | The server. `build_document_analysis_report` assembles it from the findings the analysis has finalized and saved: each finding's values as the source holds them, the coverage and the limitations. No model call writes it | One: a window reply whose fields are malformed is asked for again in the right shape (`<ResponseShapeCorrection>`, checked by `validate_analysis_response_correction`). It may not change a value, a finding's key or its qualification, and it is spent and saved before the report exists | The report has no author to return a refusal to. What a file cannot hold comes from a finding's value, which is the source's own text: a word wider than a PDF line, a form feed copied from a page break, markup nested too deeply. The one correction refuses a changed value ("changed supported content"), and may not rewrite a value at all ("cannot synthesize"). A recovered analysis rebuilds the report from the saved findings, again with no model call |
| Document comparison (`document_compare`) | One model call. With one target, the pairwise comparison (stage `comparison`); with several, the reduction of the pairwise comparisons (stage `comparison_reduction`) | None. Each call is made once and its text is kept as written | Nothing returns a finding to the call that wrote the report. The larger-budget request for a reply cut at its output budget is the server's own, made inside `invoke_prompt` for every caller, and carries no finding |

The check itself is not added for these reports either. From 1.0.9 a compose step runs the
check only while a correction remains: with no one to return the refusal to, the check would
render the report once more and change nothing, since the file step applies the same rules.
No second correction path is built.

## What happens to a refused report

Unchanged, and now covered by tests through the real renderers:

- The report is kept as its producer wrote it.
- Its file step refuses it under the renderer's rule, with where it is and the measurements (from
  1.0.9). The refusal is a refusal of the content, so the step is not run again unchanged
  (`repeats_on_retry`).
- The planner is given the rule (`file_content_refused`) with the step that wrote the content
  (`content_written_by_steps`), as for any refused content (from 1.0.2). A revised plan may not
  render the same content again for the same format. It can render another format, or have a
  compose step write the file's content, which is then checked when it is written.

## What changed

### Logging

- "A file step did not produce its file." now carries `producer_capability_id`: the capability
  of the step whose output the file step renders (`compose`, `document_analyze`,
  `document_compare` and so on). The next run can count refused files by what wrote their
  content, and tell a refusal a compose correction could have prevented from one no author can
  correct. It reaches the log as its value (`producercapabilityid` is already a code key).
- No record is added for the reports' content: there is no check, so there is no check record.
  A refused report's file step logs the rule, where it is and the measurements, as in 1.0.9.
- A code only: no text of the content is in the record.

## Files modified

- `application/single_app/functions_orchestration_executor.py`: `_content_producer_capability`
  reads the capability of the step bound to a file step's `source` from the run's plan, and the
  failed file step's record carries it.
- `application/single_app/config.py`: version 1.0.18.

## Testing

- New `functional_tests/test_orchestration_analysis_comparison_report_rules.py` (7 tests).
  Three run the real harness with the real producers and the real renderers, with the setting
  on (`enable_chat_orchestration_file_content_check`):
  - An analysis report holding a value no PDF line can lay out (`text_not_laid_out`), and one
    holding a form feed no Word file can hold (`character_a_file_cannot_hold`). The analysis
    completes, every model call reads a window of the source and none is a correction, no check
    record is written, the report is kept with the value, and the file step refuses it under
    the rule with its place and measurements and is not run again. The planner's facts name the
    analysis step, and the failed step's record names `document_analyze`.
  - A comparison report written as a table of 70 columns
    (`table_has_more_columns_than_word_allows`, `column_count` 70). One pairwise call, the
    report kept as written, refused by its Word step, and the record names `document_compare`.
  - The others: the analysis correction refuses a changed value and may not rewrite a value;
    the analysis report is assembled from the findings alone; the producer is named for each
    producer, and not for a step the plan does not hold, a missing plan or a missing binding;
    and the field reaches the log as its value.
- Run locally, one process per file: the new file (7 passed),
  `test_orchestration_prepared_file_content_check.py`, `test_orchestration_run15_findings.py`,
  `test_orchestration_reason_render_pipeline.py`, `test_orchestration_executor.py`,
  `test_orchestration_render_read_failures.py`, `test_orchestration_render_resume.py`,
  `test_orchestration_render_check_cadence.py`, `test_orchestration_render_waiting_runtime.py`,
  `test_orchestration_file_render_scratch_dir.py` and `test_orchestration_harness_execution.py`.
  All passed except one case of the last file, which timed out. That case runs two catalog and
  scheduler tests in a subprocess under `-O` with a 180 s limit, while other test runs loaded
  the machine. Run directly under `-O`, both tests passed. The full suite is left to CI.

## Validation

| | Before | After |
| --- | --- | --- |
| A refused analysis or comparison report | Kept, refused by its file step under the rule, given to the planner with the step that wrote it | The same, now tested through the real renderers |
| The failed file step's record | The rule, where it is, the measurements, the format | The same, and the capability that wrote the content |
| Telling the two kinds of refused content apart in a run's log | Only by joining the step's hashed id to the plan, which the log does not hold | `producer_capability_id` on the record |

## Not changed, and not established

- How often an analysis or comparison report is refused by its file is not known. No run has
  recorded one. The next run's records can count them by `producer_capability_id`.
- A refused report still costs its turn the file, until a revised plan writes the content
  another way. Whether the planner does so is not measured.
- Found while writing the tests, and fixed separately in 1.0.16
  (`ORCHESTRATION_COMPARISON_REPLY_WHITESPACE_FIX.md`): a comparison kept each pairwise reply as
  written, and its saved result does not accept a text with a space or a line break at its
  start or end (`result_identity_invalid`), so a pairwise reply that ended with a line break
  failed the comparison step before any report existed.
