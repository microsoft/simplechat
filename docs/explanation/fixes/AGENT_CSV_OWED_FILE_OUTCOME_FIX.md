# Agent CSV: The Owed-File Outcome Counts Attached Files, And No False Background Note

## Issue

In run 20 (NASA-02 turn 3, all four runs of the batch) a person asked a classic chat agent to "put the exceptions in a CSV so the engineer can review them". The agent filtered the register to one row with five columns and named that result with `GeneratedFile.use_action_result`. The saved reply said "I generated the exception CSV…" and showed the one-row table. It then ended with a note:

> Note: I did not start background processing of the full dataset for this request because it was not clear that you wanted that. This reply covers only what fits in a single chat response…

The run report scored the turn PARTIAL because no file was made.

## Root Cause

The file was made. Reading the saved message (read-only) shows a `generated_analysis_artifacts` entry for a one-row CSV with all five columns and an artifact message. The download route returns the CSV, and the chat page shows its "Generated CSV export" card. The saved `generated_file_outcome` was `file_created: true`, so the "no file was made" note was right not to fire. The run's check missed the artifact card. That is a harness matter, handled separately.

Two real defects remained:

1. **The withheld-background note was false.** The keyword detectors nominate a background run whenever a request names a CSV, here as a "complete export of every row". The request check judged that run not wanted, and the reply note reported it as held back, saying the reply "covers only what fits in a single chat response". Nothing was held back: the turn attached the complete file it owed, and no background run would have started for one row. The note was decided by the nomination alone, not by what the turn delivered.
2. **The owed-file outcome counted any output in the owed format.** `resolve_owed_file_outcome` matched outputs by format or file name. A payload or selection that never became a file, or a queued run, counted as `file_created`, so the "no file was made" note could be suppressed when nothing was attached.

## Version

Fixed in **1.0.110**.

## Technical Details

### Files Modified

- `application/single_app/functions_request_intent.py`
  - The decision records what a nominated background run would have delivered, as typed facts: `background_kinds` (`full_export`, `full_analysis`, `per_row_output`) and `nominated_formats`.
  - `background_run_delivered_in_turn(decision, delivered_file_formats)`: a run nominated only for a complete export is delivered when the turn attached a complete file in a format the request named.
  - `build_request_intent_withheld_notice(decision, delivered_file_formats=())` leaves out a withheld background run that the turn delivered. A run that would have analyzed every row, or written one result per row, is still reported.
- `application/single_app/route_backend_chats.py`
  - `_generated_output_attached`: a file the saved reply carries has an artifact message or a workspace document, and did not fail. `_generated_output_pending`: a queued run that will deliver later.
  - `complete_attached_file_formats(outputs)`: the formats of attached files whose rows are not truncated.
  - `resolve_owed_file_outcome` counts `file_created` only for attached files in the owed format. It adds `file_pending` for a queued run, whose hand-off names it. A selection, payload or queued run never counts as made.
  - `note_owed_file_not_made` leaves a pending run's hand-off as it is.
  - `append_request_intent_withheld_notice(..., generated_outputs=...)` passes the turn's generated files to the notice. The streaming and non-streaming chat routes both pass them.
- `functional_tests/cosmos_response_boundaries.json`: module digests and review sentences refreshed for `route_backend_chats.py`. No Cosmos operation changed.

### Design

Both the note and the outcome come from typed facts: the decision's nominated run kinds and formats, and the attached artifacts' identifiers, formats and `rows_truncated` flag. Neither reads the reply's text or the request's wording.

### Testing

`functional_tests/test_agent_csv_named_rows_reach_message.py` runs the route's publication and outcome functions against the real export code, in the NASA-02 shape:

- A streamed agent turn that owes a CSV and names a 1 × 5 `filter_rows` result ends with that CSV attached (one upload, five columns, one row). The outcome is `file_created`, and the reply carries no withheld-background note.
- When the upload fails, nothing counts as made, and the reply ends with the "no CSV file was made" note. The withheld background export is still reported.
- A payload without an artifact is not made. A queued run is pending and gets no note. A workspace document is made, and a failed artifact is reported as failed.
- A withheld background run is still reported when no file was delivered, when the delivered file has a different format or truncated rows, or when the run would have analyzed every row.

`test_agent_paths_run17.py` and `test_agent_paths_run18.py` now give made files an artifact message and expect `file_pending`.

## Validation

| | Before | After |
|---|---|---|
| NASA-02 t3 reply | Table, then "did not start background processing… covers only what fits in a single chat response" | Table; the attached CSV card is the deliverable |
| Owed CSV payload with no artifact | Counted as made, so no note | Not made, and the reply says so |
| Queued background export | Counted as made | `file_pending`, and its hand-off names it |
| "Analyze every row" with background withheld | Note shown | Note shown |
