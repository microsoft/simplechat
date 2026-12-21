# Workflow Tasks Read Spreadsheet References in Full

Version: 1.0.318
Fixed in: 1.0.318

## Issue

A workflow task that reads a CSV or Excel file as a shared reference saw only the file's columns
and first three rows. In a test run, a monthly shelter-capacity workflow proposed from chat had a
task that read three CSV files and was asked for one record per shelter. Its answer said it could
see "only the first three rows of each source file", made no CSV, and calculated one shelter of
four. A chat turn on the same three files, a few minutes earlier, read every row with spreadsheet
analysis and reported all four shelters.

The task was marked succeeded. Its completeness check found the gap, and its answer check found
that the answer said the full records were not available while its source said the file "is
available for detailed analysis via the Tabular Processing plugin".

## Root cause

Two things combined.

1. **A shared reference was its indexed text, and a spreadsheet's indexed text is a preview.**
   `load_workflow_reference` (`functions_workflow_bindings.py`) returns a shared reference as the
   document's search-index chunks joined, which for a narrative document is its full text. A
   spreadsheet is indexed as one schema-summary chunk: its columns and first three rows
   (`_build_tabular_schema_summary` in `functions_documents.py`). The loader's completeness check
   compares the chunks returned with the chunks indexed, so it passed: that one chunk is all the
   index holds. The task prompt then presented the preview as the complete reference. This applied
   to every workflow with a spreadsheet reference, built in the editor or proposed from chat.
2. **The task had no tool to read the rest.** A workflow proposed from chat saves its task inputs
   as shared references and is saved without chat execution (`_blueprint_payload` in
   `functions_workflow_drafts.py`), so its tasks run on the model alone. Even a task with chat
   execution got no documents from its shared references: `build_workflow_chat_seeds` selected
   only the task's document-action documents.

## What changed

- **References are typed.** `load_workflow_reference` classifies the authorized document with
  the source classifier Analyze uses (`classify_source_kind`) and returns `source_kind` and
  `file_name` with the snapshot. A snapshot frozen before this version gets both from the
  re-authorized document, so a resumed run is not refused as changed.
- **The preview stays, typed as one.** `resolve_workflow_task_inputs` puts a spreadsheet's text
  under `preview` with `content: "spreadsheet_preview"` instead of `text`, and returns the
  spreadsheets as `tabular_reference_documents`. The runner adds a fixed note to the prompt that
  such a reference shows only columns and first rows and that the complete file is a selected
  document to read in full. Narrative references keep their shape.
- **The task reads the files the way chat does.** `_prepare_spreadsheet_reference_task`
  (`functions_workflow_runner.py`) runs a task with spreadsheet references through workflow chat
  execution. `chat_execution_reading_spreadsheets` (`functions_workflow_configuration.py`) makes
  its configuration **Selected capabilities** with `tabular_analyze` added to whatever
  capabilities and visuals it already required, and `build_workflow_chat_seeds` adds the
  spreadsheets to the child's selected documents, each in its own authorized workspace and
  labelled with its file name. The chat planner then uses `tabular_analyze`, and `render_file`
  when a file is asked for. A planned child that omits `tabular_analyze` fails as any other
  required capability does.
- **A task that can't do that fails with a typed code.** The task fails with
  `workflow_spreadsheet_reference_unreadable` and a message saying what to change when its chat
  execution is **Off**, when chat orchestration is off or `tabular_analyze` is not among the
  enabled capabilities, when it also reports saved records, or when it chooses its documents at
  run time. It never answers from the preview.

Nothing stored on a workflow changes. Saved workflows, including those proposed from chat, read
their spreadsheets in full from their next run. Tasks with no spreadsheet reference run as
before.

## Not changed

- A workflow proposed from chat is still saved without chat execution; only its tasks that read
  a spreadsheet use it.
- The editor does not warn when a task with a spreadsheet reference has chat execution **Off**;
  the run says so.
- Alert rules that a model evaluates still read the run's text. A computed threshold condition
  over a task's records is separate work.

## Files

| File | Change |
| --- | --- |
| `application/single_app/functions_workflow_bindings.py` | Typed reference snapshots, preview entries, `tabular_reference_documents` |
| `application/single_app/functions_workflow_configuration.py` | `chat_execution_reading_spreadsheets` |
| `application/single_app/functions_workflow_runner.py` | `_prepare_spreadsheet_reference_task`, the prompt note, the typed failure code |
| `application/single_app/functions_workflow_chat_execution.py` | Spreadsheets as selected documents in `build_workflow_chat_seeds` |
| `functional_tests/test_workflow_spreadsheet_reference_inputs.py` | New tests |
| `functional_tests/fixtures/workflow_spreadsheet_reference_wf08.json` | The test run's saved definition, scrubbed |

## Testing

`functional_tests/test_workflow_spreadsheet_reference_inputs.py` covers:

- the loader typing a CSV as `tabular` and a Word document as `narrative`, and a snapshot frozen
  before this version getting its kind on resume without re-reading content;
- the prompt keeping each spreadsheet's summary under `preview` with its `content` type, and a
  narrative reference keeping its old shape;
- the configuration for no setting, orchestration, selected with other requirements, and off,
  and an invalid saved setting still being refused;
- chat seeds selecting spreadsheets in personal, group and public workspaces, and seeds without
  spreadsheets being unchanged;
- a task with three CSV references through the real task loop: one chat execution with the three
  files selected and `tabular_analyze` required, no model-only call, and the note in its prompt;
- the typed failure for chat execution **Off**, chat orchestration off, and `tabular_analyze`
  not enabled;
- the saved definition of the test run, scrubbed: task 1 reads its three CSVs through chat
  execution, and task 2, which has no spreadsheet reference, runs as saved on task 1's rows.

Existing coverage run: `test_workflow_named_input_resolution.py`,
`test_workflow_data_flow_execution.py`, `test_workflow_conversation_references.py`,
`test_workflow_structured_edges.py`, `test_workflow_choose_task_resume.py`,
`test_workflow_chat_execution.py` and `test_import_layering.py`.

## Validation

| | Before | After |
| --- | --- | --- |
| What the task gets for a CSV reference | Columns and first three rows, presented as the reference's text | The same preview, typed `spreadsheet_preview`, and the file as a selected document |
| How the task runs | The model alone, one request, no tools | Chat execution with `tabular_analyze` required |
| Test run, four shelters | One shelter calculated, no CSV | Every row read by spreadsheet analysis |
| A task that can't use spreadsheet analysis | Answers from the preview | Fails with `workflow_spreadsheet_reference_unreadable` |
