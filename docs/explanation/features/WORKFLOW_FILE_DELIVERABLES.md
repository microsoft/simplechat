# Workflow file deliverables

**Version: 1.0.212** (tracked in `application/single_app/config.py`)

**Implemented in version: 1.0.210**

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
    F1 --> M[materialize_workflow_file_output: render, upload, bind]
    F2 --> M
    F3 --> M
    M --> O[deliverable_outcomes on the run record]
    O --> Q[Delivery message: file cards and Not delivered lines]
```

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
  `functions_workflow_deliverables.normalize_workflow_file_output` checks it.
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

### Outcomes

Each file task ends with one typed outcome, saved on the run record as
`deliverable_outcomes`:

| `state` | `reason` | When |
| --- | --- | --- |
| `delivered` | | The file was made; the outcome carries its public card. |
| `not_delivered` | `render_refused:<code>` | The renderer refused the input, with its closed code (for example `invalid_records`, `layout_overflow`). |
| `not_delivered` | `source_unavailable` | The node output could no longer be read. |
| `not_delivered` | `task_failed` | The file task failed. |
| `not_delivered` | `not_run` | The run ended before the file task ran. |

A refusal or an unreadable source ends only that file; the run goes on and its
report is still delivered. Any other error (storage, a retryable render error)
is raised, so the runtime's own retry and halt rules apply. Each refusal logs
`[WORKFLOW_RUNNER] File task render refused; the file is not delivered.` at
warning, with the run id, format and code only.

### Delivery to the chat

The delivery worker (`_with_files` in `functions_workflow_chat_delivery_worker.py`)
adds to the message it posts:

- the public card of each delivered file, in `generated_analysis_artifacts`;
  each card names the run's conversation, where the file is;
- `workflow_delivery_notes`: chat's own "Delivery notes:" list with
  "Not delivered: {description}. The file was not created." for each file not
  made.

A failed or cancelled run reports every file task as not delivered. With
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
| `functions_workflow_deliverables.py` | New: `file_output` checks, request, file name, outcomes, delivery notes, cards |
| `functions_workflow_artifacts.py` | Version 2 bindings, text and structured sources, `materialize_workflow_file_output` |
| `functions_workflow_runner.py` | File task execution, outcomes on the run record |
| `functions_workflow_definitions.py`, `functions_workflow_flow.py`, `functions_personal_workflows.py` | `file_output` field, catalogue and compile checks |
| `functions_workflow_handoff_builder.py`, `functions_workflow_drafts.py` | Blueprint `outputs`, content and file tasks, draft refusals |
| `functions_orchestration_deliverables.py`, `functions_orchestration_planner.py`, `functions_orchestration_workflow_handoffs.py` | Plan rules, planner text, the hand-off note and card summary |
| `functions_workflow_chat_delivery_worker.py`, `functions_generated_artifact_sources.py`, `functions_simplechat_operations.py` | Cards and notes in the delivery message, history reads, upload checks |
| `functions_workflow_inspection.py` | A file task's row in workflow inspection |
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
| `test_workflow_handoff_format_parity.py` | Every registry format and profile a chat turn can make is made by a hand-off (document profiles aside), including a format added to the registry later |
| `test_workflow_output_contract_prepared_for.py` | `prepared_for` contracts, the profile schema in the task's instruction, closed codes with differences, the answer check's content fields, the correction loop |
| `test_workflow_deck_materialization.py` | A real deck rendered by a file task, opened with python-pptx; the compiler's `prepared_for` rule |

Word, Excel and PowerPoint renders fix their document dates, so a resumed
render matches the digest saved for it.

### Known limitations

These two are known follow-ups, each planned as its own change after this one
(PowerPoint from a hand-off, the third, came in 1.0.212):

- **The Merge action is unchanged.** Merge still publishes its files through
  its own path, not through the bound file-task publish half: the version 2
  binding authorizes by a node output receipt, and a Merge file is made from
  workspace documents, so it needs a document-source binding of its own.
- **A failed file task stops the run.** Error handling is set for a whole run,
  and hand-off runs halt on the first error. A content or file task that fails
  (not a refused render or an unreadable source, which only leave that file
  out) halts the run, so its report is not delivered either. The follow-up ends
  such a run partly complete, with the report and the files that were made.

Also:

- Plan replay and proposed recurring workflows do not declare file outputs yet.
- The run makes its files in its own conversation; the chat that asked gets
  cards that point there.
