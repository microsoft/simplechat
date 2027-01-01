# Workflows that tag documents

## Overview

A workflow task can read documents and add the tags that fit, following rules its author writes. It can
also create tags, when three switches allow it. With a
schedule and **Since the last successful run**, it sorts new documents as they arrive.

**Implemented in version: 1.0.497** (the server), **1.0.498** (the editor and the result screen) and **1.0.500** (new tags
and the mark on a tag), in the React interface. [Create a workflow](../../guides/create-a-workflow.md) has the steps for authors.

Dependencies: the task's document selection
([Per-task rolling document selection](WORKFLOW_DOCUMENT_SELECTION.md)), the shared tag save
([File Sync keeps tags it didn't add](../fixes/FILE_SYNC_KEEPS_OTHER_TAGS_FIX.md)) and durable workflow runs.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `enable_workflow_tagging` | Off | Lets workflows have tagging tasks. While it is off, a tagging task can't be saved or run |
| `workflow_tagging_max_documents_per_run` | 200 | The most documents one task reads in a run, from 1 to 2,000 |
| `enable_workflow_tag_creation` | Off | Lets tagging tasks create tags in the workspaces that allow it |

All are under **Admin Settings > Workflow > Workflow**, in the React interface only.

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
    "new_tags_per_run": 0,
    "check_again": 0
  }
}
```

| Field | Meaning |
| --- | --- |
| `rules` | When each tag applies, in the author's words. Up to 4,000 characters |
| `tags` | The tags the task may add, from 1 to 50, or none when it may create tags. They have to exist in the workspace when the task is saved |
| `max_tags_per_document` | From 1 to 10, 3 if left out |
| `new_tags_per_run` | How many tags the task may create in one run, from 1 to 25. 0, or left out, means none |
| `check_again` | A number that is raised when the author asks for documents that were already read to be read again |

- The task tags only its workflow's own workspace: a personal workflow its owner's documents, a group's
  workflow that group's documents.
- It only adds tags. It can't remove or replace one.
- It always reads documents by the date they were added. Reading by update date would bring its own work
  back, so `time_basis: added_or_updated` is refused.
- It can't be inside a loop, and a runtime choice never picks it.
- `first_run: "all"` starts a since-last-run window with the oldest document in the workspace. Any task can
  use it.

## Setting it up

The task's **Document action** is **Tag documents**, offered while the administrator allows it and the task isn't
in a loop. The task then shows its documents and its tags as two sentences, each with a dialog of its own.

**Choose tags** has the rules, the tags the task may add and how many each document can get. The rules replace the
task's instructions and are saved as them too, so every place that shows instructions shows the rules.

**Try it** asks the model about the five oldest matching documents with the setup as it is on the screen, and shows
the tags and the reason for each. It uses the same reading, prompt and checks as a run, and saves nothing.

When the setup of a task that has already read documents changes, the author is asked whether to read them again.
**Read them again** raises `check_again`.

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

### New tags

Three switches have to be on. Each is off by default.

| Switch | Who has it | Stored as |
| --- | --- | --- |
| Workflows May Create Tags | The administrator | `enable_workflow_tag_creation` |
| Workflows can create tags | A group's Owner and Admins, or a person for their own workspace | `workflows_can_create_tags` on the group, `workflowsCanCreateTags` in the person's settings |
| Let this task create new tags | The task's author | `new_tags_per_run` |

```mermaid
flowchart TD
    A[The model proposes a tag and says why] --> B{Can it be a tag name?}
    B -- No --> C["new_tag_name_invalid"]
    B -- Yes --> D{Does the workspace have it?}
    D -- Yes --> E["new_tag_exists: offered as a choice"]
    D -- No --> F{Is there room in this run?}
    F -- No --> G["new_tag_limit_reached"]
    C --> H[The model answers once more]
    E --> H
    G --> H
    F -- Yes --> I[Save the tag in the workspace]
    I --> J[Add it to the document]
```

- The schema has room for new tags only while the run may create some. After the limit is reached, later documents
  can get only tags that exist.
- A name follows the rules for every tag: it is saved in lowercase, with letters, numbers, hyphens and underscores,
  up to 50 characters.
- With creation on, a task can also use a tag of the workspace that isn't on its list, when its rules ask for it.
- The tag is saved before any document gets it. Its definition says which workflow, task and run created it, in
  `created_by_workflow`. So a run that was interrupted knows how many it had made, and later runs of the task can
  choose the tags it made. The model chooses from 200 tags at most.
- In a group, the person the workflow runs as needs the same role as for creating a tag by hand. Two people changing
  the group's tags at once don't undo each other.
- When a switch is turned off, the task goes on with the tags that exist, and its result says so. A task that has no
  tags of its own stops with `tagging_new_tags_off`. A task that could already create tags can still be saved.
- **Try it** shows proposed tags and creates none.

### Large workspaces

A run reads up to the administrator's limit and stops taking new batches after 30 minutes. The rest wait for
the next run. The other date choices work in the same way, so a tagging task is never refused for having too
many documents.

After each batch the task's place is saved on the workflow. Each document's outcome is saved as soon as it is
known, so a run that was interrupted doesn't ask about it again.

### Documents that don't work out

| Outcome | Codes | What happens next |
| --- | --- | --- |
| Failed | `answer_not_usable`, `model_unavailable`, `document_changed`, `not_read`, `not_saved`, `new_tag_not_saved` | Tried again by the next run, in three runs at most. After that, only when someone chooses **Try it again** on the run |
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
| `tagging_new_tags_off` | The task has no tags of its own, and may not create any now |
| `tagging_turned_off` | The administrator turned tagging off |

The run fails with that reason, and the group's Owner and Admins get one notification for it. For a personal
workflow its owner does. The workflow keeps its place and goes on by itself when the reason is gone.

They aren't told again while the same reason lasts. Once the workflow may tag again, the next run or scheduled
check forgets the stop, even when there is nothing to tag, so a later stop is told again.

The group's workflow page says who the workflow runs as and why it can't run. An Owner or Admin can choose **Run as
me**. The workflow keeps its setup and its place, and its next run starts a new conversation, because the earlier one
belongs to the other person. It is refused while the workflow runs, while it uses private conversations, and when it
uses a reference document the new person can't open.

A group under legal hold can be tagged. A hold protects documents from being deleted, and this task only adds.

### After a change to the task

New rules or tags apply to documents that are still to come. A different workspace, filter or period, or a
raised `check_again`, starts over from the first-run choice.

## Reading a run

A step that tagged shows what it did under its name in the run: how many documents it read, a button for each outcome
with its count, how many documents still wait, and the documents behind the chosen count with their tags and reasons.
Failures are shown first when there are any. New tags are listed with the reason and how many documents got each one.

## The mark on a tag

Lists and details show a mark on each tag that a workflow added. Beside the picture there is a text for screen readers,
and a line under the list says what the mark means, for people who can't point at it.

A list carries only `workflow_tags`, the names of those tags. A detail read with `origin_summary=1` also has
`tag_origins`: who added each tag, and when. It is worked out for each reader.

| Added by | What the reader sees |
| --- | --- |
| A workflow the reader may open | Its name, a link to the run, the day and the reason |
| Another workflow | "Added by a workflow" and the day |
| A person | The name, for members of the group. Otherwise "a person" |
| File Sync | "Added by File Sync" |

Tags from before 1.0.496 have no record, so nothing is said about them.

## Routes

`{scope}` is `user` or `group`. Group routes take `?group_id=` and need a role that manages the group's workflows.

| Route | What it does |
| --- | --- |
| `POST /api/{scope}/workflows/document-tagging/try` | Asks about one document. Body: `tagging`, `document_id` and, if the task has one, `model` |
| `GET`, `PATCH /api/user/workflow-tag-creation`, `/api/groups/<id>/workflow-tag-creation` | Reads or changes the workspace's switch. Body: `allowed` |
| `POST /api/group/workflows/<id>/run-as-me` | Makes the workflow run as the person asking |
| `POST /api/{scope}/workflows/<id>/runs/<run>/tasks/<task>/tagging/retry` | Has the next run try again the documents this run gave up on |

A group's workflows also carry `tagging_run_as` when they tag: the name, whether it is the reader, why it is blocked,
and whether the reader could take over. It is worked out for each response and never stored.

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
  `failed`, `waiting`, `given_up`, `by_tag`, `codes` and `stopped_by`, and `new_tags` for a task that may create some. `matched` is the sum of the four outcomes.

## Files

- `functions_workflow_tagging_policy.py`: the contract, the schema, the checks and the messages
- `functions_workflow_tagging.py`: one run
- `functions_workflow_tagging_access.py`: permission, notifications, reading and tagging one document
- `functions_workflow_tag_creation.py`: the workspace's switch, and creating a tag
- `functions_document_tag_sources.py`, `functions_document_provenance.py`: which tags a workflow added, and what a
  reader may know about each
- `functions_workflow_runner.py`, `background_tasks.py`: how a run reaches them
- `functions_workflow_document_selection.py`: reading oldest first, and `first_run: "all"`
- `route_backend_workflows.py`, `functions_workflow_run_steps.py`: the routes above and a run's counts
- `v2_ui/src/lib/workflowTagging.ts`: the setup, its checks and its wording
- `v2_ui/src/components/workflows/WorkflowTaggingFields.tsx`, `WorkflowTaggingDialog.tsx`: the task's card and **Choose
  tags**
- `v2_ui/src/components/workspace/WorkflowTagCreationSwitch.tsx`: the workspace's switch
- `v2_ui/src/components/documents/documentPresentation.tsx`, `DocumentDetailsPane.tsx`: the mark and what it says
- `v2_ui/src/components/workflows/WorkflowTaggingResult.tsx`, `WorkflowTaggingRunAs.tsx`: a run's result, and who it
  runs as

## Tests

- `functional_tests/test_workflow_document_tagging.py`: the contract, the answer checks, batches, retries, permission,
  saving, and which documents are read
- `functional_tests/test_workflow_document_tagging_run.py`: whole runs through the real store, queue, worker, runner
  and scheduler
- `functional_tests/test_workflow_document_tagging_routes.py`: trying a task, running it as yourself and trying again
- `functional_tests/test_workflow_tag_creation.py`: creating tags, the switches, and who may see who added a tag
- `functional_tests/test_v2_workflow_tagging_logic.mjs`: the setup, its checks and its wording in the editor
- `ui_tests/test_v2_workflow_document_tagging.py`: the screens, at phone and desktop widths and by keyboard
- `ui_tests/test_v2_document_provenance.py`, `ui_tests/test_v2_group_settings.py`: the mark, and the workspace's switch

## Limits

- A tag a task created and a person deleted can be created again by a later run, if the rules still ask for it.
- The workspace's switch isn't checked for tags people or File Sync add.
- Public workspaces and conversations can't be tagged.
- The model reads the start of a long document, not all of it.
- Ask AI can't set the task up.
