# Per-task rolling document selection — v0.261.335

## Overview

**Implemented in version: 0.261.332**, tracked by
`application/single_app/config.py`.

Unified controls, Added semantics and runtime choice implemented in version:
**0.261.335**, also tracked in `application/single_app/config.py`.

Workflow tasks can select documents at execution time using an explicit
workspace, rolling update window, and typed metadata conditions. This makes
scheduled document reviews useful without repeatedly attaching individual
files. Each task owns its selection; a summary task and a comparison task need
not read the same documents.

Dependencies are the authorized document-access catalog, current-document
reader, existing native document actions, and the repository-pinned `regex`
package. The guided editor uses only bundled local frontend assets.

## Technical contract

The task's `document_action` retains `target_mode: recent` and canonical
`recent_window_minutes`, plus `document_selection`:

```json
{
  "scopes": [{"scope_type": "personal"}],
  "time_basis": "added",
  "filters": {
    "operator": "and",
    "conditions": [
      {"field": "file_type", "operator": "has_any", "value": ["pdf", "csv"]},
      {"operator": "or", "conditions": [
        {"field": "filename", "operator": "starts_with", "value": "Tim"},
        {"field": "tags", "operator": "has_any", "value": ["X"]}
      ]}
    ]
  },
  "on_empty": "report"
}
```

Workspace and time boundaries are outside the Boolean tree. Filename
conditions support equality, prefix, substring, and regex. Tags support any, all
or none of the selected values (`has_any`, `has_all`, `has_none`), and
`{"field": "tags", "operator": "is_empty"}` selects documents that have no tags.
It takes no `value`. `has_none` and `is_empty` are available from **1.0.483**. A document that was never tagged matches both `has_none` and
`is_empty`. File types support alternative extensions. Classification,
authors, and keywords support text conditions. Matching defaults to
case-insensitive; `match_case` changes that default. Regex inline flags still
follow the regex engine's syntax.

Windows are whole canonical minutes from 1 through 525,600. The optional
`time_basis` is `added` or `added_or_updated`. Omission retains `_ts` semantics:
both new uploads and metadata/content edits qualify. Added parses the current
record's authoritative `upload_date`, including timezone offsets and historical
naive UTC values. Missing/malformed upload metadata never falls back to `_ts`.
Added describes the current upload, including a newly uploaded revision, not
the original revision family's creation. Both endpoints are inclusive; future
timestamps do not qualify. Matches sort newest-first by the chosen time basis.
Conditions require recorded metadata rather
than inferring authors or classifications from document content.

Selections allow 1–20 explicit workspaces, 32 filter nodes including groups,
and four total tree levels. Predicate strings are at most 256 characters.
Regex matching has a 20 ms per-match timeout. Capture is bounded by 10,000
candidates, 30 seconds, and the action's document limit. These are safeguards,
not new admin settings. A failure never becomes an empty or truncated success.

## Since the last run

**Implemented in version: 1.0.470**. The editor control is described under
[Preview APIs and editor](#preview-apis-and-editor).

A selection can carry a `window` instead of a rolling number of minutes. A task
then reads only the documents that are new since its last good run:

```json
{
  "scopes": [{"scope_type": "group", "scope_id": "<group-id>"}],
  "filters": {"operator": "and", "conditions": []},
  "window": {"kind": "since_last_run", "first_run_minutes": 1440},
  "time_basis": "added",
  "on_empty": "skip_run"
}
```

| Window | Meaning |
| --- | --- |
| `{"kind": "rolling", "minutes": N}` | The existing rolling window. It is stored as `recent_window_minutes`, so saved selections don't change. |
| `{"kind": "since_last_run", "first_run_minutes": N}` | New since the last good run. The first run reads the last `N` minutes: 1,440 by default, 525,600 at most. |
| `{"kind": "none"}` | From **1.0.483**. Any time. Documents without a readable date are included. |
| `{"kind": "between", "from": "2026-12-01", "to": "2026-12-24", "timezone": "America/New_York"}` | From **1.0.483**. Between two dates. Both days are included in full, in the given IANA time zone, including days when the clocks change. |

`none` and `between` use the action's normal document limit. When more documents
match than the action can read, the task is refused rather than given part of
the list. `recent_window_minutes` stays on the action for these windows, and
nothing reads it.

Any other kind is refused with `document_selection_window_unsupported`. It is
never read as a rolling window. With a `since_last_run` window, `time_basis`
defaults to `added`.

### The mark

Each task keeps a mark on the workflow record, in `selection_watermarks`, under
its task ID (or `workflow` for a workflow with no task list). The mark is a time
and a document ID, so documents that share a second are still told apart. The
next window starts just after it.

- The mark moves only when the run ends well: completed, partly completed or
  skipped, with every requested file delivered. After a failed, cancelled or
  incomplete run, the next run reads the same documents again.
- It is saved in the same write that finishes the run. The runtime owns it, so
  saving the workflow in an editor neither sets nor clears it.
- It belongs to one selection. When the workspaces, filters or time basis
  change, or the file kind of a merge does, the task starts again from the
  first-run window.

```mermaid
flowchart LR
    A[Mark from the last good run] --> B[Read new documents, oldest first]
    B --> C{Anything new?}
    C -- Yes --> D[Run the task]
    C -- "No, on_empty: skip_run" --> E[Skip quietly]
    D -- Ended well --> F[Move the mark]
    D -- Failed --> G[Leave the mark]
    E --> F
```

### Where a window ends

The window ends 10 seconds before the documents are chosen, because an upload is
stamped shortly before it is written. It ends earlier in three cases:

- **A document is still processing.** The window stops before it for up to 24
  hours from its upload, so it is read once it is ready. After that, or when its
  processing failed, it is passed over and counted.
- **There are more new documents than the task's limit.** The oldest are read
  first and the mark stops after them. The rest wait for the next run.
- **Reading reached its candidate or time limit.** The window ends at the last
  second that was read completely, so a large import is worked through over
  several runs.

The task's selection summary reports this in `window`: `remaining`,
`remaining_exact` (false when `remaining` is only a lower bound), `more` and
`passed_over`. The run's activity says the same in words.

### Nothing new

`on_empty: "skip_run"` is available only with this window. When every task that
uses it finds nothing, the run ends as `skipped` before it creates a message,
calls a model or sends an alert, and those marks move. The workflow's other
tasks don't run either. If the check can't be completed, the run goes ahead and
the task reports the problem.

### Limits

- `added` looks at upload time. A document that is shared into a workspace, or
  given a matching tag, after the mark passed its upload time isn't picked up.
  Use `added_or_updated` when a filter depends on tags or other details that
  are set later.
- `added_or_updated` can't use the catalog's order. More than 10,000 candidates
  in the chosen workspaces fail with `document_selection_incomplete`.
- A task inside a loop can't use this window, because one mark can't describe
  several rounds of the same task.
- Preview starts from the task's mark only when it is sent the saved workflow and
  task IDs. Without them it shows what a first run would read.
- Ask AI can set a rolling window. The other windows are chosen in the editor.

## Authorization, capture, and native actions

The preview and runtime share `functions_workflow_document_selection.py` and
the existing `functions_workflow_loop_inputs.py` authorized paging boundary.
Filters apply before matching-document limits. Native Merge also applies its
supported input extensions before that limit.

Every selected source retains its scope and source proof. Task-local retries
reuse their snapshot; durable execution stores it in a replay-safe task/visit
unit. Resume checks current scope access and source versions, including when
the stored selection was empty. New runs capture again.
Merge reads full source metadata and validates its frozen proof in the same
authorized read, so it cannot accidentally assemble a later revision.

Native source readers and Search hits are bound to the selected workspace.
The binding is actor-scoped and cleared after each operation; it is an
additional restriction, not authorization. A task whose selected documents
share an identifier across workspaces is refused rather than ambiguously
resolving one of them.

Analyze, Search, Compare, and Merge accept guided selectors. Search ranks
content within the matching set; it does not guarantee whole-document coverage.
Compare uses the newest match as Source and requires at least two matches.
With `on_empty: report`, no matching documents produces an informational result
without a processing-model/native-merge call. Explicit output contracts still
apply; the implementation does not manufacture documents or structured records.
Legacy recent actions keep their prior empty-selection behavior.

## Preview APIs and editor

- `POST /api/user/workflows/document-selection/preview`
- `POST /api/group/workflows/document-selection/preview?group_id=<explicit-group>`

Both require the existing login, user, workflow enablement, and management
policies. A group task is restricted to its own group. Responses contain an
advisory exact count, limit, cutoff, and at most 50 safe document descriptors;
they expose neither settings nor storage locators. Over-limit responses use
422, and the message says how many documents match, the task's limit and what to
narrow. Counting past the limit stops after 3 seconds. The message then says "at
least", and `count_exact` is false. Incomplete capture does
not claim an exact count.

The request may name a saved workflow with `workflow_id` and `task_id`. The route
loads that workflow in the caller's own scope and starts a since-last-run window
from the task's mark. It never moves the mark. Each returned document also has
`time` (Unix seconds by the selection's time basis, or `null`) and `tags`. For a
since-last-run window, `window.first_run` says whether the task has a mark yet.
The times and tags are for the preview only, so runs don't store them.

From **1.0.483**, in the V2 editor, a task whose source is **Documents that match when the task
runs** shows a summary card: one sentence that describes the selection, and how
many documents match now. **Change documents** opens the **Choose documents**
dialog.

```mermaid
flowchart LR
    A[Summary card on the task] -- Change documents --> B[Choose documents]
    B --> C[Which documents: workspaces, tags, other filters]
    B --> D[When: any time, last run, last N, dates]
    C --> E[Matching now]
    D --> E
    E -- Use this selection --> F[The task's draft changes]
    E -- Cancel --> A
    F -- Save workflow --> G[Saved with the workflow]
```

- The dialog edits its own copy. The task changes only with **Use this
  selection**, and the workflow is still saved separately. Closing the dialog
  with changes in it asks before they are lost.
- Tags have three rows, **Any of**, **All of** and **None of**. A row is stored as
  one top-level tag condition. A saved filter that doesn't fit the rows, such as
  a tag inside an OR group, opens in the filter editor under them and keeps its
  meaning.
- The matches are checked again shortly after each change. An older request is
  cancelled, and an incomplete selection isn't sent.
- **Since the last successful run** can't be chosen for a task inside a loop.

An unavailable workspace can be removed without losing the other filters.
Malformed saved selectors have an explicit reset action rather than crashing
the editor.

The card is in `WorkflowDocumentSelection.tsx` and the dialog in
`WorkflowDocumentDialog.tsx`, with its filters in `WorkflowDocumentFilters.tsx`
and its matches and timeline in `WorkflowDocumentMatches.tsx`. The pure
frontend contract is in `workflowDocumentSelection.ts`. Save normalization is in
`functions_document_actions.py`; runtime capture and dispatch are in
`functions_workflow_runner.py`. Classic editors retain their existing controls
with the updated one-year recent-window bound.

## Ask AI

Ask AI uses authorized workspace handles, never raw workspace IDs, to author
Analyze/Search/Compare/Merge selectors. Window and individual-filter follow-ups
have targeted operations that preserve other filters and tasks. Merge output
settings/options and broader scoped Search also have closed operations.

Clear edits may include a separate clarification question. An incomplete new
goal leaves execution details unresolved rather than inventing a time, window,
or workspace. The user reviews and saves the resulting draft; the assistant
does not save, enable, or run it.

Known instructions and selectors are authored even when only the schedule time
is missing. A separate draft-calendar contract accepts the requested recurrence
with blank time; the executable schedule normalizer still rejects it.

## Opt-in runtime choice

`type: choose` is accepted only by workflow-task normalization. It requires a
guided recent selection or selected `document_sources` carrying exact scope and
document identity. It cannot use broad Search or all-files mode. Selection uses
the smallest enabled action limit, then rechecks the chosen action's own limit
without truncation.

`functions_workflow_action_choice.py` projects eligible capabilities and opaque
document handles into action-specific closed schemas. The model returns one
action or a structured refusal; it supplies neither raw IDs/scopes nor output
destinations, task mutations, arbitrary steps or tools. Compare handles must
cover the captured set exactly. Merge is eligible only with explicit authored
kind/format and compatible extensions. Metadata is untrusted data.

The runner retains the capture and decision in task/visit units, including
refusals and malformed/incomplete model outcomes. Resume checks permissions,
source proofs, enabled capabilities and digests; missing retained state cannot
trigger a new decision. Processing uses model-only document runners with agent
tools and URL access disabled. The selected-input reader fence refuses unknown
IDs for runtime-choice actions.
An interrupted decision with unknown outcome, or a retained provider failure,
also requires a new run. The same visit does not silently issue another choice.

Results/history expose `document_action_choice`: action, bounded public summary,
input count and `selection_token_usage`. Token totals include selection cost
once, even for Merge. Refusals use existing safe task failures, not background
elicitation. An empty report-policy capture makes no selection or processing call.
Frozen plan replay is not changed.

## Validation and limitations

`functional_tests/test_workflow_document_selection.py` covers Boolean truth
tables, time/case/regex boundaries, complete authorized paging, filter-before-
limit behavior, task snapshots, resume authorization, native scope binding, and
typed conversational edits. Preview policy tests are in
`functional_tests/route_tests/test_workflow_document_selection_policy.py`.
`functional_tests/test_workflow_goal_first_authoring.py` covers partial calendars,
3/10/16/64 operations, upload-time semantics, every runtime action, strict
decision validation, selected/scoped authorization and retry/resume integrity.

`functional_tests/test_workflow_selection_since_last_run.py` covers the
`since_last_run` window: when the mark moves, batches that share a second,
documents still processing, large imports, changed selections, quiet runs, and
whole durable runs through the production queue and runner.

`functional_tests/test_workflow_selection_dates_and_tag_exclusions.py` covers any
time, date ranges and time zones, excluded tags, untagged documents, and the
preview's times, tags and starting point.

`ui_tests/test_v2_workflow_document_selection.py` exercises the production bundle
at mobile and desktop widths: the card and dialog, exact save payloads, keyboard
use, discarding changes, escaped filenames, and visible error and empty states.

Preview is advisory: documents can change between preview and execution.
Regexes are evaluated only on the server. Read
[the workflow guide](../../guides/create-a-workflow.md#rolling-documents-for-each-task)
for usage.
