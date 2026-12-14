# Workflow Merge File Publication Fix

**Version: 1.0.213**

**Fixed in version: 1.0.213**

Related: [Workflow file deliverables](../features/WORKFLOW_FILE_DELIVERABLES.md),
[Saved workflow output publication](../features/WORKFLOW_SAVED_OUTPUT_PUBLICATION.md),
[V2 File Merge Phase 3: Merges as Workflow Tasks](../features/V2_FILE_MERGE_PHASE_3_WORKFLOWS.md).

## Issue

From 1.0.210 a workflow run had two ways to publish a file. A file task went through
`functions_workflow_artifacts`: its file was bound to its run, every download and history
read checked the reader against that binding, and the run recorded a typed outcome that put
the file's card in the chat that asked. A **Merge files** task did none of that. A closure in
the runner uploaded the merged file directly, with no binding, so a download rested on
conversation access alone. A refusal reached the task as text only. The run record said
nothing about the file, so a chat that started a workflow with a Merge task got the report
text and no card; the file was reachable only in the workflow's own conversation.

## Root cause

Two publishers. PR 2214's file-task publisher proves a file from a node output receipt and
two journal rows, which exist only in version 3 structured runs. Merge tasks are saved in
version 1, 2 and 3 definitions (the workflow editor still creates version 2), and a merged
file is made from workspace documents, not from a node output. So Merge could not use that
publisher as it was, and kept its own upload.

## Technical details

### One publisher

`functions_workflow_artifacts` is now the only place a workflow run publishes a file.

- `_upload_bound` is the one upload call for every workflow file: the file-task publisher
  (`_materialize`) and the new `materialize_workflow_merged_file` both use it.
- The runner's `publish` closure in `_execute_document_merge_workflow` and its direct call to
  `upload_generated_file_artifact_stream_for_user` are deleted. The merge module receives the
  publisher and builds the card with the same `workflow_file_card` file tasks use.
- The merged bytes are made exactly as before (the registry renderer for rows, the document
  merge engine for PDF, Word, PowerPoint and workbooks). Only what happens after the bytes
  exist changed.

### The binding: `workflow_saved_output` version 3

```json
{
  "version": 3, "kind": "workflow_saved_output",
  "scope": {"type": "personal|group", "id": "<scope>"},
  "producer": {"workflow_id": "<workflow>", "run_id": "<run>", "task_id": "<task>"},
  "source": {"kind": "workspace_merge", "merge_kind": "pdf",
             "documents_sha256": "<digest>", "document_count": 7},
  "output_format": "pdf", "file_name": "Board pack.pdf",
  "content_sha256": "<digest>", "size_bytes": 123456, "blob_container": "<container>",
  "export_key": "<digest of every other field>"
}
```

- Same kind as versions 1 and 2, so the existing dispatch, history projection and the rule
  that lets a workflow file's card name the run's conversation apply unchanged.
- `documents_sha256` is the digest of the ordered merged sources (each document id and its
  source version). No file name or id is stored in the binding.
- **The descriptor is inside the binding.** A merge knows its bytes before it uploads, so the
  digest and size a version 2 binding keeps in a journal descriptor are binding fields here.
  No journal row is written or read, so the same check works for version 1, 2 and 3 runs,
  durable or not. This is a typed difference between two source kinds (a node output and a
  workspace merge), not a second route for one input.
- **Checked at every download and history read** (`_load_merge_binding`): the binding's shape
  and key; the reader's current access to the workflow's scope (group role and status,
  workflow and run still exist and belong together); the run's conversation is the file's; the
  address recomputes; the stored file's digest, size, name, format and key equal the
  binding's. The merged documents are not read again, as for every generated file.
- The key leaves out the workflow's definition revision: version 1 and 2 runs keep no
  definition snapshot, so an edit of the workflow would otherwise make its earlier files
  unreadable.
- A replay of the same merge over the same files makes the same bytes and the same key and
  reuses the file; one over changed files makes a new file.

### Typed outcome

| Case | `file_output` on the merge result | Run outcome |
| --- | --- | --- |
| File made | `{state: delivered, card}` | `delivered` with the card |
| Nothing matched (non-selected modes) | `{state: not_needed, reason: nothing_to_merge}` | `not_needed`: no line, not partial |
| Refused | the task fails as before, with a closed `error_code` | `not_delivered`, `task_failed`, `cause` the code |

- `WorkflowMergeError` and `WorkflowMergeAccessError` carry a closed `code`: the merge's own
  (`merge_kind_unavailable`, `output_format_invalid`, `no_files_selected`, `too_many_files`,
  `files_unauthorized`, `selected_file_unavailable`, `wrong_file_type`, `merged_file_failed`),
  or the tabular engine's, the document engine's or the renderer's own code.
- `WorkflowInputError` takes an optional `failure_code`. The runner passes the merge's code;
  it becomes the error's `code` (so a durable unit's failure facts hold it) and the failed
  task's `error_code`. No message text is read.
- `workflow_deliverable_outcomes` covers file tasks, tasks whose saved `document_action.type`
  is `merge`, and any task whose result carries `file_output` (a runtime choice that resolved
  to Merge). A Merge task's deliverable is derived, never stored: id `merge-<task id>` and the
  file name as its description. A workflow whose one action is a Merge (no tasks) gets one
  outcome from its result.
- `not_needed` is a third state. It is not `not_delivered`: a nightly "merge what changed" run
  with no changes is a whole run, so it adds no "Not delivered" line and does not make the run
  partial. The partly-complete ending (1.0.211) counts only `not_delivered` outcomes in
  `file_counts` and `partial_causes`, so a Merge task that failed while a version 3 run went on
  makes the run **Partly completed**, and one with nothing to merge leaves it **Completed**. Its
  "Not delivered" line uses that change's sentence for `task_failed` ("Making the file failed.").
- `merge_summary`, the reply, `generated_analysis_artifacts` and `generated_tabular_outputs`
  are kept. The card now has the shape a file task's has (`source_kind`
  `workflow_saved_output`, `storage_scope`, `suppress_assistant_text`, and for rows the
  registry profile); its capability stays `file_merge`.

### Runs and checkpoints saved before the upgrade

| Saved state | After the upgrade |
| --- | --- |
| Merge unit `completed` | Replays its saved result. Its saved digest still matches: nothing is added to the task, its prompt, its bindings or its action, so `execution_fingerprint(inputs)` is byte-identical for the task unit and the nested `task:<id>:document` unit. The result has no `file_output`; its outcome is read from the typed `merge_summary.status` it saved (`merged` is delivered, `nothing_to_merge` is not needed). Its file has no run binding, so its card is not posted to another chat: the run delivers what it would have before. |
| Merge unit `running` or `failed` | Runs again under the new code (merge units are replay-safe) and publishes the same bytes with a version 3 binding. If the old attempt had already uploaded, that copy (old key) stays in the workflow's conversation as an extra file the result does not reference. |
| Files published before | No binding, so they keep the conversation check they had and stay downloadable. Nothing is migrated. |
| Run records without `deliverable_outcomes` | The delivery worker reports only file tasks as not delivered (as in 1.0.210); nothing is said about a Merge task, whose file may have been made before the run failed. |
| Version 1 and 2 bindings | Untouched: same keys, names and checks. |
| Rollback to 1.0.212 | The old code refuses a version 3 binding, so files made by 1.0.213 show as unavailable until the app is upgraded again. |

Saved workflow definitions and agent configurations are not edited.

### Files modified

| File | Change |
| --- | --- |
| `functions_workflow_artifacts.py` | Version 3 binding (validate, key, load), `materialize_workflow_merged_file`, `merge_documents_digest`, the shared `_upload_bound` and `_transport` |
| `functions_workflow_merge.py` | Publishes through the injected publisher; `file_output` on its results; closed codes on its errors |
| `functions_workflow_deliverables.py` | `not_needed`; Merge tasks in outcomes; `workflow_merge_outcome`; the shared `workflow_file_card`; the old-result adapter; `workflow_produces_files` |
| `functions_workflow_runner.py` | `_execute_document_merge_workflow` passes the publisher and the code; the file task uses the shared card; outcomes for Merge tasks and Merge-only workflows; the failed task keeps a typed input code |
| `functions_workflow_bindings.py` | `WorkflowInputError(public_message, failure_code=None)` |
| `functions_artifact_publication.py` | A workflow binding's node receipt is read only when it has one; a `saved_output` publication refuses a merged file |
| `functions_workflow_chat_delivery_worker.py` | The log counts only `not_delivered` outcomes |
| `functional_tests/cosmos_response_boundaries.json` | Module digests refreshed; eight publication owners and one runner owner re-reviewed (their Cosmos points are unchanged) |
| `config.py` | 1.0.213 |

## Validation

### Tests

| Test | Covers |
| --- | --- |
| `test_workflow_merge_bound_publication.py` (new) | A merged file through the real generated-file upload and download: version 3 binding, exact bytes, one upload for definition versions 1, 2 and 3 with no journal read, replay and changed sources, refusal after the workflow or the conversation is lost, after the stored digest, size, name, key or bytes change, for another reader and for a run in another conversation, malformed and re-keyed bindings, and the history card |
| `test_workflow_merge_upgrade_checkpoint.py` (new) | A fixture written by the 1.0.210 code (`fixtures/workflow_merge_checkpoint_1_0_210.json`): same input digests, a completed unit replays and delivers what it did before, a saved "nothing to merge" is not needed, a run without outcomes claims nothing about its merge, a running unit merges the same bytes again under a binding, an old file keeps its own check |
| `test_workflow_merge_task.py`, `test_workflow_merge_pdf_workbook.py`, `test_workflow_merge_word.py`, `test_workflow_merge_powerpoint.py` | The publisher contract, the card, `file_output`, closed codes on each refusal and their path to the failed task's code |
| `test_workflow_file_branch_partial_ending.py` | A Merge outcome counted by the run's partial rule: not needed leaves the run complete, failed makes it partly complete |
| `test_workflow_deliverable_outcomes.py`, `test_workflow_chat_delivery_files.py` | Merge outcomes (delivered, failed with cause, not run, not needed, runtime choice, no tasks), the merged file's card in the chat that asked, and nothing added for a run saved without outcomes |

### Before and after

| | Before (1.0.212) | After (1.0.213) |
| --- | --- | --- |
| Merged file's upload | runner closure, key `workflow-merge:{run}:{task}:{sha256}` | `_upload_bound`, key `generated-export:v1:{export_key}` |
| Same files, same bytes | yes | yes: the upgrade test merges the fixture's files again and gets the digest the old code uploaded |
| Download check | conversation access | conversation access and the run binding |
| Chat that asked | report text only | report text and the merged file's card |
| Refusal on the task | sentence | sentence and closed `error_code` |

### Not verified here

- The change was proved with the real merge engines, renderers, upload, download and history
  code over in-memory storage doubles, and an upgrade fixture written by the old code. No run
  was made through a deployed app: the build was asked not to touch Azure.
- Saved Merge workflows on the deployments were not counted. The design does not depend on
  the count.

### Follow-up

- A hand-off that asks for one merged file (the hand-off builder writing a Merge task) is a
  separate change on top of this one.
