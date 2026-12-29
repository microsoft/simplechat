# Save Generated Files to a Workspace

Implemented in version: **1.0.372** (`application/single_app/config.py`)

Related issues: [#2277](https://github.com/microsoft/simplechat/issues/2277), [#2264](https://github.com/microsoft/simplechat/issues/2264)

Dependencies: the artifact publication service (`functions_artifact_publication.py`), generated file approvals, group workspace roles, user settings.

## Overview

This is part of the V2 interface. Each person chooses what happens to the files a conversation makes for them, such as Word, Excel, PowerPoint, CSV and Markdown files:

| Choice | What happens |
| --- | --- |
| **Ask every time** (default) | Each file shows a small **Save to workspace** button. Nothing is saved until it is pressed. |
| **Always save** | Each new file is saved as soon as it is ready. |
| **Never save** | No button is shown. **Save to workspace** stays in the file's menu. |

The button replaces **Add to workspace**. It saves in one press, without a dialog, and says how far the file got. That state is read from the server, so it survives a reload.

A saved file is an ordinary document: extracted, indexed, searchable, and shown with its origin. Since version **1.0.408** the same choice and button cover charts and diagrams, which become items with a shared history: see [Workspace artifacts](WORKSPACE_ARTIFACTS.md#charts-diagrams-and-images). Since version **1.0.474** they cover generated images too.

## How it works

```mermaid
flowchart TD
    A["A generated file becomes available"] --> B{"The choice of the<br/>person who asked for it"}
    B -->|Always save| C["Automatic save, in the background"]
    B -->|Ask every time| D["Save to workspace button"]
    B -->|Never save| E["Entry in the file's menu"]
    D --> F{"Where does the<br/>conversation belong?"}
    E --> F
    C --> F
    F -->|A group| G{"Role in the group"}
    F -->|Anything else| H["Own workspace"]
    G -->|Owner, Admin or<br/>Document Manager| I["Saved to the group"]
    G -->|Any other member| J["Waits for approval"]
    J -->|Approved| I
    J -->|Not approved| K["Can be saved to<br/>the own workspace"]
```

### The choice

`artifactSaveMode` in the person's settings holds `always`, `ask` or `never`. A missing value reads as `ask`, so nothing changes for existing users until they choose. There is no administrator switch.

It is changed in **User Settings > Preferences > Files from conversations** and in the header of **My workspace > Documents**, both in the V2 interface.

### Automatic saves

- An automatic save runs on the server, so it does not need the browser to stay open.
- It follows the choice of the person who asked for the file. In a shared conversation, one participant's choice never saves another's file.
- It starts when the file can be opened: when a chat file is stored, when a background export or an orchestrated output is committed, or when a file held for download approval is approved.
- A first turn does not know its workspace until it ends. The save looks again after 5, 15, 45, 120, 300 and 600 seconds, then leaves the file to the button. The waits are held in memory, so a restart in that time also leaves the file to the button.
- It never saves a file twice, and never brings back a file that was deleted, cancelled or not approved.
- Files made by a workflow are not saved this way. The workflow's own publication step decides.
- Files made before the choice was changed are not saved in bulk.

### Where a file goes

A group conversation saves to its group. Every other conversation, including one that uses a public workspace, saves to the person's own workspace. **Save to another workspace** in the menu reaches the others, with the same roles and approvals as before.

### Group saves

An Owner, Admin or Document Manager saves to the group directly. Before this version their files waited for approval too. Any other member's file waits, and the button becomes **Waiting for approval** with **Cancel request**.

The role is checked when the request is made. A role gained later does not release a request that is already waiting.

A workflow's publication to a group still waits for approval, whoever runs it.

### Requests from one conversation

Above a group's documents, **Waiting for approval** lists the waiting files grouped by conversation. Approvers can approve or reject one file or all files of a conversation. Each file is still decided by its own request, so a file that changed meanwhile is reported and does not stop the others. Other members see their own requests and can cancel them.

The conversation is not named, because an approver may not be able to open it.

The group gets one unread notification per conversation, not one per file. It is removed once nothing from that conversation is waiting.

### What the button can say

| State | Shown |
| --- | --- |
| Not saved | **Save to workspace** |
| Being saved | "Saving…" |
| Saved | **Saved to workspace**, which opens the document |
| Waiting | "Waiting for approval", with **Cancel request** for the person who asked |
| Not approved | "Not approved", with **Save to my workspace** |
| Deleted | "No longer in the workspace", with **Save to workspace** |
| Not confirmed | A note, with **Check again**. Checking does not make a second copy. |
| Cannot be saved | The reason: waiting for download approval, not approved for download, the group is not accepting files, the file type is not allowed, or there is no workspace to save to |

## APIs

| Route | Purpose |
| --- | --- |
| `POST /api/chat_artifacts/saves` | Body `{ conversation_id, message_ids }`, up to 100 files. Returns the person's choice, the conversation's destination, and the state of each file. Storage paths are never returned. |
| `POST /api/chat_artifacts/promote` | Saves a file. Unchanged request. A direct group save answers 200 with `publication.state` `approved`. |
| `POST /api/chat_artifacts/saves/cancel` | Withdraws the person's own waiting request. |
| `GET /api/groups/<group_id>/documents/save-requests` | The group's waiting files, grouped by conversation. |

## File structure

| File | Role |
| --- | --- |
| `functions_artifact_save_mode.py` | The choice and its default |
| `functions_workspace_saves.py` | Destination, state, automatic saves, cancelling |
| `functions_generated_file_events.py` | Announces that a file is ready, through a platform hook |
| `functions_artifact_publication.py` | Direct group saves, one notice per conversation |
| `functions_group_save_requests.py` | The grouped list |
| `SaveToWorkspaceControl.tsx`, `workspaceSaves.ts`, `workspaceSaveStore.ts` | The V2 button |
| `GroupSaveRequestsPanel.tsx`, `groupSaveRequests.ts` | The V2 group list |
| `ArtifactSaveModeChoice.tsx`, `artifactSaveMode.ts` | The V2 choice |

## Upgrade

No data is migrated and no Cosmos DB container is added. A file added to a workspace before this version already has its record, so it shows **Saved to workspace**. Requests already waiting appear in the grouped list.

## Testing and validation

- `functional_tests/test_artifact_save_preference.py`: the three values, the default, rejection of anything else.
- `functional_tests/test_generated_file_workspace_saves.py`: automatic saves, roles, notices, decisions, states and routes.
- `functional_tests/test_v2_artifact_actions.py` and its TypeScript logic checks.
- `ui_tests/test_v2_artifact_actions.py`.
- `functional_tests/test_classic_pages_without_geospatial.py`: the classic **Add to Workspace** button against this route.

## Known limitations

- The classic interface keeps its **Add to Workspace** button, which asks where to save. It doesn't show the choice or how far a file got. The choice still applies to people who use it: with **Always save**, their files are saved.
- A saved file's document can still fail to process. Its row in the documents list says so.
