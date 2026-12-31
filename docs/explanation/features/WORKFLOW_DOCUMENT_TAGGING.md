# Workflows that tag documents

## Overview

A workflow task can read documents and add the tags that fit, following rules its author writes. With a
schedule and **Since the last successful run**, it sorts new documents as they arrive.

**Implemented in version: 1.0.497** (server). The editor and the result screen come in a later version.

Dependencies: the task's document selection
([Per-task rolling document selection](WORKFLOW_DOCUMENT_SELECTION.md)), the shared tag save
([File Sync keeps tags it didn't add](../fixes/FILE_SYNC_KEEPS_OTHER_TAGS_FIX.md)) and durable workflow runs.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `enable_workflow_tagging` | Off | Lets workflows have tagging tasks. While it is off, a tagging task can't be saved or run |
| `workflow_tagging_max_documents_per_run` | 200 | The most documents one task reads in a run, from 1 to 2,000 |

Both are under **Admin Settings > Workflow > Workflow**, in the React interface only.

## The task

```json
"document_action": {
  "type": "tag",
  "target_mode": "recent",
  "document_selection": {
    "scopes": [{"scope_type": "group", "scope_id": "<group-id>"}],
    "filters": {"operator": "and", "conditions": []},
    "window": {"kind": "since_last_run", "first_run": "all"},
    "on_empty": "skip_run"
  },
  "tagging": {
    "rules": "Tag it forensics when it reports on physical or digital evidence.",
    "tags": ["forensics", "witness-statement"],
    "max_tags_per_document": 3,
    "check_again": 0
  }
}
```

| Field | Meaning |
| --- | --- |
| `rules` | When each tag applies, in the author's words. Up to 4,000 characters |
| `tags` | The tags the task may add, from 1 to 50. They have to exist in the workspace when the task is saved |
| `max_tags_per_document` | From 1 to 10, 3 if left out |
| `check_again` | A number that is raised when the author asks for documents that were already read to be read again |

- The task tags only its workflow's own workspace: a personal workflow its owner's documents, a group's
  workflow that group's documents.
- It only adds tags. It can't remove or replace one.
- It always reads documents by the date they were added. Reading by update date would bring its own work
  back, so `time_basis: added_or_updated` is refused.
- It can't be inside a loop, and a runtime choice never picks it.
- `first_run: "all"` starts a since-last-run window with the oldest document in the workspace. Any task can
  use it.

## A run

```mermaid
flowchart TD
    A[May this run tag here?] -- No --> X[Stop, and tell the people who can fix it]
    A -- Yes --> B[Choose the next documents, oldest first]
    B --> C[Take the next 25]
    C --> D[Read one document]
    D --> E[Ask the model which tags apply]
    E --> F{Can the answer be used?}
    F -- "No, first time" --> G[Send back what was wrong] --> E
    F -- "No, second time" --> H[Count it as failed]
    F -- Yes --> I[Add the tags it doesn't have]
    H --> J{More in this batch?}
    I --> J
    J -- Yes --> D
    J -- No --> K[Save the task's place]
    K --> L{More, and time left?}
    L -- Yes --> A2[Check again that it may tag] --> C
    L -- No --> M[Report]
```

### What the model may answer

For each document the model gets the rules, the allowed tags with a short reference each, the document's
details, the tags it already has, and the start of its text (12,000 characters). It answers with references
and one sentence saying why. The schema lists only the allowed references, so it can't name another tag.

The code checks the answer. When it can't be used, the model gets the reasons as codes and answers once more:
`answer_not_valid`, `unknown_tag`, `too_many_tags`, `reason_missing`. If the second answer can't be used
either, the document counts as failed. No tag is a normal answer.

### Large workspaces

A run reads up to the administrator's limit and stops taking new batches after 30 minutes. The rest wait for
the next run. The other date choices work in the same way, so a tagging task is never refused for having too
many documents.

After each batch the task's place is saved on the workflow. Each document's outcome is saved as soon as it is
known, so a run that was interrupted doesn't ask about it again.

### Documents that don't work out

| Outcome | Codes | What happens next |
| --- | --- | --- |
| Failed | `answer_not_usable`, `model_unavailable`, `document_changed`, `not_read`, `not_saved` | Tried again by the next run, in three runs at most |
| Skipped for now | `still_processing`, `not_available` | Looked at again, in 30 runs at most |
| Skipped | `not_found`, `not_owned`, `not_current_version`, `processing_failed` | Not looked at again |

Earlier failures take at most half of a run while new documents wait. If the model gives no answer for three
documents in a row, the run stops, and those documents don't count as tried.

### Who a run tags as

A group's workflow runs as the person saved on it. That person has to be an Owner, Admin or Document Manager.
It is checked when the task is saved, when the scheduler starts a run, and before each batch.

| Code | Why a run stops |
| --- | --- |
| `tagging_permission_lost` | The person can no longer tag in this group, or left it |
| `workspace_agreement` | The person has to accept the workspace agreement |
| `workspace_read_only` | The group is locked or has uploads turned off |
| `workspace_archiving`, `workspace_archived` | The group is being archived, or is archived |
| `tagging_tags_missing` | None of the task's tags exist any more. A deleted tag is never created again |
| `tagging_turned_off` | The administrator turned tagging off |

The run fails with that reason, and the group's Owner and Admins get one notification for it. For a personal
workflow its owner does. The workflow keeps its place and goes on by itself when the reason is gone.

They aren't told again while the same reason lasts. Once the workflow may tag again, the next run or scheduled
check forgets the stop, even when there is nothing to tag, so a later stop is told again.

A group under legal hold can be tagged. A hold protects documents from being deleted, and this task only adds.

### After a change to the task

New rules or tags apply to documents that are still to come. A different workspace, filter or period, or a
raised `check_again`, starts over from the first-run choice.

## What a tag change sets off

- **Search** gets the new tags from the existing background update.
- **Tagging tasks and workspace monitoring** read by the date a document was added, so a tagging run gives them
  nothing new.
- **A task that reads "added or updated"** sees each newly tagged document once. That is how another workflow can
  react to tags.

## What is recorded

- On the document, `tag_sources` names the workflow, the task, the run and the reason for each tag. It isn't sent
  to browsers.
- Each document has a run item with its outcome under `tagging`.
- The task's result has the numbers in `document_selection.tagging`: `matched`, `updated`, `unchanged`, `skipped`,
  `failed`, `waiting`, `given_up`, `by_tag`, `codes` and `stopped_by`. `matched` is the sum of the four outcomes.

## Files

- `functions_workflow_tagging_policy.py`: the contract, the schema, the checks and the messages
- `functions_workflow_tagging.py`: one run
- `functions_workflow_tagging_access.py`: permission, notifications, reading and tagging one document
- `functions_workflow_runner.py`, `background_tasks.py`: how a run reaches them
- `functions_workflow_document_selection.py`: reading oldest first, and `first_run: "all"`

## Tests

- `functional_tests/test_workflow_document_tagging.py`: the contract, the answer checks, batches, retries, permission,
  saving, and which documents are read
- `functional_tests/test_workflow_document_tagging_run.py`: whole runs through the real store, queue, worker, runner
  and scheduler

## Limits

- The task can't create tags yet.
- Public workspaces and conversations can't be tagged.
- The model reads the start of a long document, not all of it.
- Ask AI can't set the task up.
