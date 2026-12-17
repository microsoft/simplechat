# Workflow file deliverables

**Version: 1.0.213** (tracked in `application/single_app/config.py`)

**Implemented in version: 1.0.210**

**Merge tasks on the same publisher: 1.0.213** (see
[Workflow merge file publication fix](../fixes/WORKFLOW_MERGE_FILE_PUBLICATION_FIX.md))

Dependencies:
[Chat orchestration workflow hand-off](CHAT_ORCHESTRATION_WORKFLOW_HANDOFF.md),
[Orchestration deliverables](ORCHESTRATION_DELIVERABLES.md),
[Generated File Export Framework](GENERATED_FILE_EXPORT_FRAMEWORK.md),
[Saved workflow output publication](WORKFLOW_SAVED_OUTPUT_PUBLICATION.md),
[Workflow result delivery to chat](CHAT_WORKFLOW_RESULT_DELIVERY.md) and
[Durable workflow execution](WORKFLOW_DURABLE_EXECUTION.md).

## Overview

A chat request that is too large for one plan is handed off to a one-time
workflow. Until this version, that workflow posted one written report and made
no files, so a request such as "review these 19 contracts and give me a
tracker spreadsheet and a summary memo" lost its files: in test run 23 a
request for four files was handed off to a workflow that made none.

A hand-off now makes the files the request asked for. The chat plan declares
each one as a file deliverable, as it does for a `render_file` step, and the
hand-off blueprint names it in `outputs`. The workflow adds a **file task** per
output. When the run finishes, the message it posts back in the chat carries a
card for each file it made, and chat's own "Not delivered" line for each file
it could not make.

File tasks are a general workflow feature: any version 3 durable workflow can
have one. The hand-off builder is the first place that writes them.

From 1.0.213 a workflow run has one way to publish a file. A Merge task's file
goes through the same publisher as a file task's, is bound to its run, ends
with the same typed outcome and reaches the chat that asked as a card.

## Technical specifications

### Architecture

```mermaid
flowchart TD
    P[Chat plan: file deliverables, workflow_handoff step with blueprint outputs] --> C{Plan checks}
    C -- output names no planned file --> R1[handoff_output_undeclared]
    C -- format differs --> R2[handoff_output_format_mismatch]
    C -- planned file no step makes --> R3[missing_deliverable_producer]
    C -- passes --> D[Draft service: profile, options, instructions, task limit]
    D --> W[One-time workflow: For each, Collect, report]
    W --> F1[Records profile: file task reads the Collect records]
    W --> F2[Text profile: content task writes from the records, then a file task]
    W --> F3[Structured value: content task writes it for its file from the report, then a file task]
    F3 --> K{prepared_for: the profile's own schema and checks}
    K -- refused --> X[Differences back to the task's model, bounded corrections]
    X --> F3
    F1 --> M[materialize_workflow_file_output: render, journal, bind v2]
    F2 --> M
    F3 --> M
    G[Merge task, any definition version: merged workspace files] --> MM[materialize_workflow_merged_file: bind v3]
    M --> U[_upload_bound: the one upload of a workflow file]
    MM --> U
    F2 -. content task fails or is not accepted .-> S[File task skipped: source_not_produced]
    F3 -. content task fails or is not accepted .-> S
    U --> O[deliverable_outcomes on the run record]
    S --> O
    O --> E{Any file not delivered?}
    E -- no, or not needed --> E1[Run Completed]
    E -- yes --> E2[Run Partly completed: report and the files made]
    E1 --> Q[Delivery message: file cards and Not delivered lines with a reason]
    E2 --> Q
```

The dotted path is the file branch (from 1.0.211): a failure there costs only
the files that depend on it, never the report or the other files.

### The file task

A task with `file_output` renders exactly one committed node output into a
file. It has no model call of its own.

```json
{
  "id": "tracker-file",
  "name": "Tracker",
  "instructions": "Make the file: Project tracker",
  "inputs": [{"name": "records", "required": true, "expected_kind": "records",
              "source": {"kind": "node_output", "node_id": "collect", "output": "records", "scope": "current"}}],
  "file_output": {
    "deliverable": {"id": "tracker", "description": "Project tracker"},
    "output_format": "csv",
    "profile": "exact_tabular_records_v1"
  }
}
```

- `file_output` has `deliverable` (`id` and a description of up to 300
  characters), `output_format`, `profile`, and optionally `title` (up to 200),
  `sheet_name` (up to 31) and `columns` (1 to 200 distinct names).
  `functions_workflow_file_output.normalize_workflow_file_output` checks it.
- The format is any format in the export registry, stored as its canonical id.
  Each profile takes only its own options; a profile option it does not take,
  or a required one left out, is refused when the workflow is saved, naming
  the options the profile takes. Profiles that read workspace documents
  (`assembled_document_v1`, `document_transform_v1`) are refused: a file task
  is made from the run's own results.
- A file task needs a version 3 durable workflow and exactly one required
  `node_output` input whose `expected_kind` is `records`, `text` or `json`. The
  flow compiler (`check_file_task`) checks that the producer returns that kind
  and that the profile reads it: records as `records`; text as `markdown` or
  `text`; JSON as `structured_value`.
- It takes no publication, input processing, approval, conversation send, chat
  execution, document action, references or runner other than `inherit`.

### Rendering and storage

`functions_workflow_artifacts.materialize_workflow_file_output` renders the
node output with `build_generated_file_export`, the same registry renderer chat
files use, and uploads it into the **run's own conversation**. It goes through
the same two journal units as the saved-output publication
(`generated-file-prepare`, `generated-file-ready`), so a worker lost mid-render
resumes under the same idempotency key without a second upload.

The binding is version 2: it names the format, profile, source kind, options
and file name, and they are part of the export key. Every download and every
history read re-authorizes the reader against the binding. A version 1
binding (the JSON publication) keeps its key, file name and checks.

The file name comes from the title or the deliverable's description, through
`secure_filename`, at most 80 characters, plus the format's extension.

### Merge tasks (from 1.0.213)

A task whose document action is `merge` makes a file from workspace documents,
not from a node output, and is saved in version 1, 2 and 3 definitions. Its
bytes are made as before (the registry renderer for rows, the document merge
engine for PDF, Word, PowerPoint and workbooks). They are then published by
`materialize_workflow_merged_file`, through the same upload call as a file
task (`_upload_bound`), with a **version 3** `workflow_saved_output` binding:

```json
{
  "version": 3, "kind": "workflow_saved_output",
  "scope": {"type": "personal", "id": "<owner>"},
  "producer": {"workflow_id": "<workflow>", "run_id": "<run>", "task_id": "<task>"},
  "source": {"kind": "workspace_merge", "merge_kind": "pdf",
             "documents_sha256": "<digest of the ordered document ids and versions>", "document_count": 7},
  "output_format": "pdf", "file_name": "Board pack.pdf",
  "content_sha256": "<digest>", "size_bytes": 123456, "blob_container": "<container>",
  "export_key": "<digest of every other field>"
}
```

A merge knows its bytes before it uploads, so the binding carries the file's
digest and size itself, in place of the journal descriptor a version 2 binding
points to. No journal row is written or read, so the same check works for every
definition version, durable or not. Every download and history read checks the
reader's current access to the workflow's scope, that the run still exists and
its conversation is the file's, that the key and the address recompute, and that
the stored file's digest, size, name and key match. The documents merged are not
read again, as for every generated file. Files made by Merge before 1.0.213 have
no binding and keep the conversation check they had.

The merge result carries the same `file_output` a file task has, and a refusal
carries a closed code on the failed task (`error_code`), for example
`selected_file_unavailable`, `wrong_file_type` or the merge engine's own code.

### Outcomes

Each file task ends with one typed outcome, saved on the run record as
`deliverable_outcomes`:

| `state` | `reason` | When |
| --- | --- | --- |
| `delivered` | | The file was made; the outcome carries its public card. |
| `not_delivered` | `render_refused:<code>` | The renderer refused the input, with its closed code (for example `invalid_records`, `layout_overflow`). |
| `not_delivered` | `source_unavailable` | The node output could no longer be read. |
| `not_delivered` | `source_not_produced` | The task that writes the file's content failed, or its output was not accepted (from 1.0.211). The file task was skipped without starting. |
| `not_delivered` | `task_failed` | The file task failed. |
| `not_delivered` | `not_run` | The run ended before the file task ran. |
| `not_needed` | `nothing_to_merge` | A Merge task found no files to merge (from 1.0.213). No file was due: no line, and the run is not partial. |

Merge tasks (from 1.0.213) have outcomes in the same list. Their deliverable is
derived, never stored: id `merge-<task id>` (`merge` for a workflow without
tasks) and the merged file's name as the description. A Merge task that failed
is `not_delivered` with `task_failed` and its closed code as `cause`. A task
whose runtime choice resolved to Merge is reported the same way. A Merge task
checkpointed before 1.0.213 has no `file_output`; its outcome is read from the
`merge_summary.status` it saved, and its file, which has no run binding, is not
posted to another chat.

From 1.0.211 a `not_delivered` outcome can also carry:

- `cause`: the closed code of why the work did not finish. For
  `source_not_produced` it is the content task's own failure code (for example
  `workflow_task_exception`, a model endpoint code) or `output_invalid` /
  `output_incomplete` when its output was not accepted. For `task_failed` it is
  the file task's failure code.
- `source_task_id`: the content task that did not produce the file's content.

The cause comes from the typed failure facts the task's unit records
(`functions_workflow_policy_errors.py`, from 1.0.207); no message text is read.

A refusal or an unreadable source ends only that file; the run goes on and its
report is still delivered. Any other error (storage, a retryable render error)
is raised, so the runtime's own retry rules apply; once its attempts are spent
the failure is contained like any other on the file branch (below). Each refusal logs
`[WORKFLOW_RUNNER] File task render refused; the file is not delivered.` at
warning, with the run id, format and code only.

### A file that cannot be made never stops the run

From 1.0.211 the flow compiler marks the **file branch** (`file_branch` in the
compiled flow, `_file_branch` in `functions_workflow_flow.py`): every file task
outside a loop, and every task outside a loop whose saved outputs only those
tasks read. The readers come from the compiled bindings: tasks, joins, loop
and Repeat exports, Collects, conditions and the flow's own outputs. So a task
that anything else reads, the run's report among them, is never on the branch.
The rule reads the flow's wiring, not task names, formats or text.

When a task on the file branch fails, or its output is not accepted, the runner
records the failure with its typed facts and goes on, under either error
strategy (`halt` or `continue`). The flow runner then skips, with reason
`source_not_produced`, every file-branch task that reads it, so no model is
called and no file task starts for content that does not exist.

When the run ends:

| What happened | Run status | `partial_causes` |
| --- | --- | --- |
| Every file made | `completed` | |
| A file `not_delivered` for any reason | `completed_partial` (**Partly completed**) | `files_not_delivered` |
| A result accepted as partial | `completed_partial` | `accepted_partial_result` |
| Both | `completed_partial` | both |
| A task off the file branch failed (the report, an item task, the Collect) | `failed`, as before | |

Only `not_delivered` counts; an outcome state that is not a failure (for
example a file with nothing to make) does not make the run partly complete.
`partial_causes` is saved on the run record. A follow-up question about the
run reads its report as whole unless `accepted_partial_result` is among them,
so a report with a missing file is not described as possibly incomplete. A run
record saved before this version keeps the status reading.

The run record also saves `file_counts` (`{delivered, not_delivered}`), and the
run's card in the chat says how many files were made when some were not, for
example "3 of 4 files made".

A file-branch task that may have acted outside the run (an agent with tools)
still waits at the recovery gate, as from 1.0.194; the run is not lost while it
waits.

### Delivery to the chat

The delivery worker (`_with_files` in `functions_workflow_chat_delivery_worker.py`)
adds to the message it posts:

- the public card of each delivered file, in `generated_analysis_artifacts`;
  each card names the run's conversation, where the file is;
- `workflow_delivery_notes`: chat's own "Delivery notes:" list with one
  "Not delivered: {description}. {why}" line for each file not made. From
  1.0.211 the sentence comes from the outcome's closed reason:

  | Reason | Sentence |
  | --- | --- |
  | `render_refused` | Its content could not be made into this format. |
  | `source_unavailable` | The result it is made from could no longer be read. |
  | `source_not_produced` | The step that writes its content did not finish. |
  | `task_failed` | Making the file failed. |
  | `not_run` | The run ended before it was made. |

  A reason this version does not know keeps "The file was not created." Chat's
  own `render_file` lines are unchanged. The cause code is not put in the
  sentence; it is on the outcome and the run page.

A failed or cancelled run reports every file task as not delivered; it says
nothing about a Merge task, whose file may have been made before the failure. With
**Use workflow results in chat** off, only the status note is posted, with no
cards. A run without file tasks posts exactly what it did before.

History reads (`functions_generated_artifact_sources`) accept a
`workflow_saved_output` card whose conversation differs from the message's,
and authorize the reader in the file's own conversation, against its binding.
Every other source kind must still be in the message's own conversation.

### Hand-off outputs

See [The blueprint](CHAT_ORCHESTRATION_WORKFLOW_HANDOFF.md#the-blueprint) for
the `outputs` schema. What each output is made from follows from its profile's
source kinds in the registry, never from its format:

| Profile reads | Made from | Tasks added | `instructions` |
| --- | --- | --- | --- |
| records (CSV, Excel, JSON/YAML/XML records) | The Collect's records, one row per record the review task returns | 1 | Not allowed: say in the review task what each record holds |
| text or Markdown (Word, PDF, Markdown, text) | A content task, a saved-record report over the Collect | 2 | Required |
| structured value (JSON, YAML, XML values; a PowerPoint deck) | A content task over the report, whose output is written for its file (`prepared_for`) | 2 | Required |

A records file with nested values is refused by the renderer
(`render_refused`), so the review task should return flat fields.

### Content written for a file (`prepared_for`, from 1.0.212)

A content task that writes a structured value for a file names the file in its
output contract instead of an authored schema:

```json
{"kind": "json", "prepared_for": {"output_format": "pptx", "profile": "prepared_slide_deck_v1"}}
```

- Only the names are stored. The pair must read a structured value in the
  export registry and not read workspace documents; it takes no `schema` or
  `expected_count`. `normalize_workflow_prepared_for` checks it.
- The task is given the profile's own schema from the registry
  (`prepared_content_schema`), the schema a chat compose step is given, so the
  authored-schema subset (no `$ref`, `oneOf` or patterns) is never asked to
  express it. A rich-media format's task is also told no images are supplied.
- Its output is held to `check_prepared_content`
  (`functions_generated_file_exports.py`): the registry schema and, for a slide
  deck, the deck's own preparation (counts, limits, geometry, text fit), the
  same function chat's deck check calls. A refusal is one closed code with at
  most eight differences (paths, rules, measurements; never content):

  | Code | When |
  | --- | --- |
  | `output_profile_schema_mismatch` | The value does not match the schema, or places an image the task was not supplied (rule `image_unavailable`) |
  | `output_profile_count_mismatch` | A declared count differs from what it holds (`slide_count`) |
  | `output_profile_layout_invalid` | A shape leaves the slide, overlaps, or its text does not fit |
  | `output_profile_limit_exceeded` | Over a renderer limit, such as 200 slides (rule `slides_over_limit`) |

- With the answer check on, the task check returns the code and differences
  to the task's model as a format correction, within
  `workflow_completeness_max_corrections`. The answer check reads only the
  fields the profile's schema marks as content (`x-content`), not a slide's
  measurements. With the check off, or once corrections are spent, the task
  ends `invalid` with the code, and its file is reported not delivered.
- The flow compiler refuses a file task whose profile has a schema of its own
  unless every producer of its input names that file in `prepared_for`, so an
  unchecked deck never reaches the renderer. The renderer checks it again.

### Configuration

No new settings. The hand-off's existing gates apply, and file tasks count
against the administrator's task limit (`workflow_max_tasks`); outputs that
would pass it are refused as `handoff_output_limit`. A hand-off takes at most
12 outputs, and the run's admission budget keeps the 2,000-document loop limit.

### Files

| File | Change |
| --- | --- |
| `functions_workflow_deliverables.py` | New: file name, outcomes, delivery notes |
| `functions_workflow_file_output.py`, `functions_workflow_file_card.py` | `file_output` checks and render request; the file's public card (modules of their own from 1.0.274) |
| `functions_workflow_artifacts.py` | Version 2 bindings, text and structured sources, `materialize_workflow_file_output` |
| `functions_workflow_runner.py` | File task execution, outcomes on the run record |
| `functions_workflow_definitions.py`, `functions_workflow_flow.py`, `functions_personal_workflows.py` | `file_output` field, catalogue and compile checks |
| `functions_workflow_handoff_builder.py`, `functions_workflow_drafts.py` | Blueprint `outputs`, content and file tasks, draft refusals |
| `functions_orchestration_deliverables.py`, `functions_orchestration_planner.py`, `functions_orchestration_workflow_handoffs.py` | Plan rules, planner text, the hand-off note and card summary |
| `functions_workflow_chat_delivery_worker.py`, `functions_generated_artifact_sources.py`, `functions_simplechat_operations.py` | Cards and notes in the delivery message, history reads, upload checks |
| `functions_workflow_inspection.py` | A file task's row in workflow inspection |
| `functions_workflow_merge.py`, `functions_workflow_bindings.py` | From 1.0.213: Merge publishes through `materialize_workflow_merged_file`, `file_output` on its result, closed refusal codes |
| `v2_ui/src/lib/workflowHandoffs.ts`, `v2_ui/src/components/chat/WorkflowHandoffCard.tsx` | **This run will deliver** on the hand-off card |

## Usage

1. Turn on **Hand Off Large Work From Chat** (with its existing gates).
2. Ask for work beyond one plan that names files: "Review every contract in
   Legal and give me a renewals tracker as a spreadsheet and a memo."
3. The hand-off card lists the files under **This run will deliver**, and the
   answer's note names them by format.
4. Accept. When the run finishes, the chat gets the report with a card for
   each file, and a "Not delivered" line for any file the run could not make.

## Testing and validation

| Test | Covers |
| --- | --- |
| `test_workflow_handoff_file_outputs.py` | Builder layout, draft refusals with typed codes, task limit, admission reserve |
| `test_workflow_file_output_materialization.py` | Real CSV render, download, replay without a second upload, binding checks, history card across conversations |
| `test_workflow_deliverable_outcomes.py` | File task results for made, refused, unreadable and transient cases; outcomes and notes |
| `test_orchestration_workflow_handoff_file_deliverables.py` | Chat plan rules and the hand-off note |
| `test_workflow_chat_delivery_files.py` | Cards and notes in the delivery message, failed runs, results off |
| `test_workflow_saved_output_artifacts.py` | The JSON publication is unchanged |
| `test_workflow_merge_bound_publication.py` | From 1.0.213: a merged file through the real upload, one binding for every definition version, replay, refusals and the history card |
| `test_workflow_merge_upgrade_checkpoint.py` | From 1.0.213: a Merge checkpoint written by 1.0.210 keeps its digest, replays and delivers what it did before |
| `test_workflow_handoff_format_parity.py` | Every registry format and profile a chat turn can make is made by a hand-off (document profiles aside), including a format added to the registry later |
| `test_workflow_output_contract_prepared_for.py` | `prepared_for` contracts, the profile schema in the task's instruction, closed codes with differences, the answer check's content fields, the correction loop |
| `test_workflow_deck_materialization.py` | A real deck rendered by a file task, opened with python-pptx; the compiler's `prepared_for` rule |

Word, Excel and PowerPoint renders fix their document dates, so a resumed
render matches the digest saved for it.

### Known limitations

The three follow-ups named in 1.0.210 are done: a failed file task no longer
stops the run (1.0.211), a hand-off makes PowerPoint decks (1.0.212), and the
Merge action publishes through the same path as file tasks (1.0.213,
[Merge tasks](#merge-tasks-from-10213)). What those changes leave:

- **No retry of only the missing file.** A partly completed run has ended and
  its message is posted; it cannot be resumed to make one file. Ask for the
  file again in the chat, or start the workflow again.
- **The recovery gate has no "continue without this file" choice.** An agent
  content task that may have acted waits for retry or cancel, and Cancel loses
  the report. A third choice is a follow-up.
- **Hand-off content tasks get no second attempt.** Hand-off runs set
  `retry_count` to 0; a separate follow-up covers a retry allowance.
- A file task inside a loop keeps the run's own per-item rules; only file
  tasks outside every loop are on the file branch.
- **A hand-off cannot ask for one merged file.** Merge tasks publish through
  the same path from 1.0.213, but the hand-off builder does not write them.

Also:

- Plan replay and proposed recurring workflows do not declare file outputs yet.
- The run makes its files in its own conversation; the chat that asked gets
  cards that point there.
