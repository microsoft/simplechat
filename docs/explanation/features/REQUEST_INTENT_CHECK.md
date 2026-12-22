# Request Intent Check

## Overview

A chat turn can start work the user did not type a command for: one or more downloadable files, or a background run over a whole spreadsheet. The request intent check reads each chat turn once with the model and records what the request asks the application to make. Every part of the chat route that makes a file or starts a run reads that record, and only that record.

- **Understanding the request.** One short model call with a strict output schema returns the files the request asks for, in order and by format, and the background run, if any. Nothing reads the request's wording with keyword patterns.
- **Controlling execution.** The record is bound for the turn and saved with the user message. The code that writes a file or starts a background run checks it again.

**Version implemented:** 0.261.493 (keyword nomination with a model veto). **Typed record (request-intent-v2):** 1.0.332.

**Dependencies:** the conversation's selected chat model (for the read), `functions_appinsights.log_event`.

## Technical Specifications

### The read

`functions_request_intent.py` sends the latest user message, and the previous assistant reply with its saved file outcome when there is one, to the conversation's chat model. The answer must match `REQUEST_INTENT_SCHEMA`:

| Field | Meaning |
|---|---|
| `file_request.files` | The files the user asks to receive with this reply, in the order asked: `{format, format_named}`. Formats: `csv`, `json`, `xml`, `md`, `docx`, `pdf`. `format_named` is false when the user asked for a file without naming a format; the read then picks the format that fits (CSV for rows of a table). |
| `file_request.continues_previous_file_request` | The message answers the assistant's earlier question about a file that was owed and not made; that file is listed again. |
| `file_request.forbids_files` | The user said not to make a file. |
| `background_run.full_export`, `full_analysis`, `per_row_output` | The user wants the complete result over every row, which may continue after this reply. The read does not know the table's size: from 1.0.422, `full_analysis` with no file starts a run only past the inline row and batch limits. |
| `background_run.forbidden` | The user ruled out background or later processing. |

The read starts on a worker thread as soon as the model client is ready and is collected the first time something needs it, so it runs alongside the turn's searches. It has a 12 second timeout and one repeat. A read that fails twice, or whose answer does not match the schema, leaves the record `unavailable`.

Image-generation turns, and turns the content check blocks, start no read.

### The record

The record holds, per action:

| Action | Allowed when |
|---|---|
| `file_export` | The read listed at least one file, the user did not forbid files, and the turn did not turn files off. |
| `background_run` | The read asked for a background run, the user did not forbid it, and the turn did not turn it off. |

Order of authority:

1. **Per-turn override** sent by the client (`suppress_side_effects` on the chat request). Source `user_override`.
2. **The read.** Source `model`.
3. **Unavailable read.** Both actions are withheld. Source `unavailable`. No file is owed, no run starts, and nothing is added to the reply; the event is logged.

`owed_files(record)` is the list of files the turn owes: every allowed file in a format the chat route writes (CSV, JSON, XML, Word, PDF), in the order asked. A Markdown file is recorded when asked for but not written.

The record is saved on the user message as `metadata.request_intent` (without the message hash), and kept with an agent's form question so the form's continuation reads the same record.

### Consumers

| Where | What it reads |
|---|---|
| `chat_turn_owed_files`, `chat_turn_file_guidance` (`route_backend_chats.py`) | The owed files; the file guidance the reply model gets; whether a JSON or XML file's content stays out of the streamed reply. |
| `publish_owed_files` (`route_backend_chats.py`) | Writes every owed file, in order, after the reply: CSV, Word and PDF through `maybe_create_generated_file_output`, JSON and XML through `maybe_create_assistant_file_generated_output`. Each receives its format as an argument. |
| `resolve_owed_file_outcome` (`route_backend_chats.py`) | The saved file outcome: one entry per owed file (`format`, `file_created`, `file_pending`, `file_failure_reported`); the turn's `file_created` is true only when every owed file was made. |
| `note_owed_file_not_made` (`route_backend_chats.py`) | Adds the saved note for each owed file that was not made. |
| The agent's `GeneratedFile` tool | Offered to the agent whose reply owes a file (the first owed format). |
| `question_requests_tabular_generated_output`, `..._hierarchical_analysis`, `..._exhaustive_row_output` (`functions_tabular_orchestration.py`) | Whether the record asks for that kind of background run. |
| `get_requested_artifact_formats` (`functions_generated_file_exports.py`) | The record's formats, when a record is bound for the exact message. |
| `queue_tabular_generated_output_run` and the tabular output entry points | Raise or return early when `background_run` is withheld. |

The XSD-constrained XML path loads its schema contract only when the turn owes an XML file.

### Callers without a chat turn

The workflow runner, document analysis and the document-action route have no chat-turn record. For them the keyword detectors in `functions_generated_file_exports.py` and `functions_tabular_orchestration.py` still answer from the wording, as before. The document-action route passes the format its request names to the export helpers as an argument.

### What the user sees

- Every file the request asked for is made, or the saved reply says which one was not.
- When the user ruled out files or background work, or turned them off for the turn, or the read was unavailable, the answering model receives a system message that no file or background work will happen this turn and that it should answer now.
- The background handoff message is worded as application status and, from 1.0.422, follows the reply instead of replacing it. The background export card has an **Answer in chat instead** button, which cancels the run and resends the request with both actions withheld.

### Configuration

None. The `request_intent_check_mode` setting (`active`, `shadow`, `off`) was retired in 1.0.332: the record is the only way a chat turn's files and background runs are decided, so there is no keyword path to fall back to. A stored value is ignored.

### Logging

`[REQUEST_INTENT]` events record each read: the files by format and whether each format was named, the background kinds, whether files or background work were forbidden, the attempts and the duration. A read that could not be made is logged as a warning with its error type. Message text is not logged.

### Files

- `application/single_app/functions_request_intent.py`
- `application/single_app/functions_generated_file_exports.py`
- `application/single_app/functions_tabular_orchestration.py`
- `application/single_app/functions_tabular_generated_exports.py`
- `application/single_app/route_backend_chats.py`
- `application/single_app/route_backend_user_input.py`
- `application/single_app/agent_delegation_runtime.py`
- `application/single_app/functions_settings.py`
- `functional_tests/test_request_intent_side_effect_gate.py`
- `functional_tests/test_owed_files_run26_saved_requests.py`

## Usage

No setup is needed.

To send a turn with actions withheld from a client, add `"suppress_side_effects": true` to the chat request, or a list such as `["file_export"]`.

Examples of what the read records:

| Request | Owed files |
|---|---|
| "Put the exceptions in a CSV." | CSV |
| "Export the planning table." | CSV (no format named; the read picks it) |
| "Make a PDF and an exception CSV." | PDF, then CSV |
| "Create a Word memo, an evidence-register CSV and a PDF review pack." | Word, CSV, PDF |
| "Summarize it here, no files." | None |

## Testing and Validation

- `functional_tests/test_request_intent_side_effect_gate.py`: the schema and normalization, the record's permissions and sources, the unavailable read, the per-turn override, binding to the exact message, the saved summary and its restore, and an architecture check that the chat routes and the file step call no keyword detector.
- `functional_tests/test_owed_files_run26_saved_requests.py`: four run 26 requests, before (the patterns' owed and written formats) and after (every owed file written in order with the real export code, one outcome entry per file).
- `functional_tests/test_agent_paths_run17.py`, `test_agent_paths_run18.py`, `test_agent_resume_turn_outputs.py`: the form continuation keeps the record; a Word document owed offers the `GeneratedFile` tool.

### Limitations

- One short model call runs on every chat-route text turn. It runs alongside the turn's searches; its 12 second timeout bounds the wait.
- The turn registry is in process memory. It is enough because a record is consulted only while its own request runs; the saved copy on the user message and the form descriptor carry it further.
- **Answer in chat instead** resends the original prompt as a new message, which adds a second copy of it to the conversation.
