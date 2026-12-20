# Chat Owed Files From a Typed Request Read Fix

**Version:** 1.0.388

## Issue

Which files a chat turn owed was decided by keyword patterns on the request text. Three run 26
requests show the gaps when sent through the chat route:

| Request | Told the reply model it owed | Wrote |
|---|---|---|
| "Export the planning table." | nothing | nothing |
| "Use the approved Word template and make a PDF and exception CSV." | CSV | PDF only |
| "Create a Word case memo, an evidence-register CSV, and a PDF review pack." | CSV | Word only |

A request that named no format owed nothing, and the model check could not add it: it could only
veto what the patterns had nominated. A request for several files owed one, and two different
"first formats" were used in one turn: the guidance and the saved outcome took the first of CSV,
JSON and XML, the file step wrote the first of CSV, Word and PDF.

A separate finding (tracker #82): an empty table result such as
`{"filename": ..., "data": [], "total_matches": 0}` was read as one row of its own fields, so a
filter that matched nothing was listed as nameable with one row.

## Root cause

The request text was read in several places, each with its own patterns and its own order of
formats: the file guidance, the streamed-file status, the XSD contract load, the CSV, Word and PDF
file step, the JSON and XML file step, the saved outcome, the background-run detectors and the
earlier clarification carry-over. The request-intent check (0.261.493) sat behind those patterns
as a veto. Nothing held one answer to "which files does this turn owe" that every consumer read.

`_extract_function_result_rows` returned a result's own fields as one row when it found no
non-empty row list, so an empty row list fell through to that case.

## Technical details

### Design

One strict-schema model read per chat-route text turn returns the files the request asks for, in
order and by format (with `format_named` false when the read picked the format), whether it
continues an earlier file request, whether it forbids files, and the background run it asks for.
The answer becomes the turn's record (`request-intent-v2`). Every chat-route consumer reads the
record. No consumer reads the request text. A read that fails twice leaves the record
`unavailable`: no file is owed, no run starts, and the event is logged.

See [Request Intent Check](../features/REQUEST_INTENT_CHECK.md) for the record and its consumers.

### Files modified

| File | Change |
|---|---|
| `functions_request_intent.py` | Rewritten: the schema, the read (one repeat, 12 s timeout), the record, `owed_files`, a read handle started on a worker thread and collected lazily, binding by exact message, the saved summary and `restore_request_intent`. Removed: check modes, opt-out patterns, the nomination prompt, the withheld notice. |
| `route_backend_chats.py` | `start_chat_turn_request_intent` (both routes, after the input check; image turns start none); the record saved as `metadata.request_intent` on the user message; `chat_turn_owed_files`, `chat_turn_file_guidance`; `publish_owed_files` writes every owed file in order; `resolve_owed_file_outcome` keeps one entry per file; `note_owed_file_not_made` notes each missing file; the XSD contract loads only when an XML file is owed; the file helpers take `output_format`. Removed: `resolve_chat_turn_request_intent`, `append_request_intent_withheld_notice`, the clarification and table-export pattern carry-overs. |
| `functions_generated_file_exports.py` | `get_requested_artifact_formats` answers from the bound record; `build_owed_files_guidance`; the export uses the format it is given; `resolve_pending_generated_file_format` removed; an empty row list is no rows (#82). |
| `functions_tabular_orchestration.py` | The three background-run detectors answer from the bound record; `nominate_side_effect_actions` removed. |
| `agent_delegation_runtime.py`, `route_backend_user_input.py` | The record is kept with an agent's form question and restored for its continuation. |
| `functions_settings.py` | `request_intent_check_mode` retired. |
| `functional_tests/cosmos_response_boundaries.json` | Re-reviewed owners; the user message gains one field and no Cosmos call is added. |

### Callers without a chat turn

The workflow runner, document analysis and the document-action route keep their keyword
detectors; they have no chat-turn record.

### Tests

- `test_owed_files_run26_saved_requests.py` (new): the four run 26 requests, before and after.
  Before: the patterns' owed and written formats. After: with the record the read returns,
  every owed file written in order through the real export code, one outcome entry each. A
  failed read owes and makes nothing and adds no note.
- `test_request_intent_side_effect_gate.py` (rewritten): schema, record, permissions and
  sources, unavailable read, override, binding, saved summary and restore, and an architecture
  check that the chat routes and file step call no keyword detector.
- `test_generated_file_earlier_turn_results.py`: an empty filter result has no rows and is not
  nameable (#82).
- Updated for the new signatures: `test_agent_csv_named_rows_reach_message.py`,
  `test_agent_paths_run17.py`, `test_agent_paths_run18.py` (a Word file owed offers the
  `GeneratedFile` tool; the record is kept for the form), `test_agent_resume_turn_outputs.py`,
  `test_analysis_answer_and_export_data.py`, `test_assistant_table_csv_artifact.py`,
  `test_generated_artifact_paging_and_guidance.py`, `test_generated_csv_uses_authorized_action_rows.py`,
  `test_generated_json_xml_exports.py`, `test_image_chat_route_integration.py`,
  `test_mixed_source_hardening.py`, `test_xsd_ingestion_generation_integration.py`.

## Validation

| Request | Before (owed / written) | After (owed = written) |
|---|---|---|
| "Put the exceptions in a CSV so the engineer can review them." | CSV / CSV | CSV |
| "Export the planning table." | nothing / nothing | CSV |
| "Use the approved Word template and make a PDF and exception CSV." | CSV / PDF | PDF, CSV |
| "Create a Word case memo, an evidence-register CSV, and a PDF review pack." | CSV / Word | Word, CSV, PDF |

The read's answers in these tests are the answers the schema allows for each request. Its
accuracy on real requests is measured through the deployed application in the next test run.

### Impact

- One short model call on every chat-route text turn, started early and run alongside the
  turn's searches. Before, the check ran only when a pattern nominated an action, and blocked.
- The `request_intent_check_mode` setting no longer exists; a stored value is ignored.
- A turn that withheld an action no longer gets an added note on its reply; the answering model
  is told no file or background work will happen.
