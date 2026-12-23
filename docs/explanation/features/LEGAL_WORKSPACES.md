# Legal Workspaces

## Overview

A legal workspace is a group workspace for an investigation or a case. It is on legal hold from the moment it is created. Every other group is a standard workspace and behaves as before.

**Version implemented: 1.0.402**

**Dependencies:** legal hold ([LEGAL_HOLD.md](LEGAL_HOLD.md)), the workspace conversation usage index ([WORKSPACE_CONVERSATION_USAGE_INDEX.md](WORKSPACE_CONVERSATION_USAGE_INDEX.md)), Azure Cosmos DB.

## Technical specifications

### Record

The type is stored on the group document. A group without it, or with any other value, is standard.

| Field | Meaning |
| --- | --- |
| `workspace_type` | `legal` |
| `lifecycle.legal` | `since`, `origin` (`created`) and `by` |
| `lifecycle.hold` | An ordinary active hold, with `source: legal_workspace` |

All three are saved in the write that creates the group, so it never exists without its hold. Creating one writes a `legal_workspace_created` activity record.

`lifecycle.legal.since` is when the group became legal. Anything that later lets a case team read conversations has to start from it. `legal_since()` returns `None` when the time can't be read, which means "nothing yet".

### What it changes

- The group, its documents, prompts and agent memory, and the conversations that used its documents can't be deleted, by the rules of legal hold. For now there is no way to delete any of it, not even with approval. The exception is a conversation the workspace keeps its own copy of ([LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md)), when an administrator has turned that on.
- The hold can't be released while the workspace is legal. Asking is refused with a 409 and no request is stored. `release_legal_hold` checks again when it saves, so a request approved after the group became legal changes nothing and is marked failed. This still applies when `enable_legal_workspaces` is off.
- Members see a badge and a notice on the workspace page, and a badge in the directory. The directory doesn't tell anyone else that a group is a legal workspace.

It does not change who can read a conversation or list conversations. `test_legal_workspace.py` lists every module that reads the type, and fails when a new one is not recorded with what it does.

### API

| Route | Change |
| --- | --- |
| `POST /api/groups/directory` | Takes `workspace_type`, `standard` (default) or `legal` |
| `GET /api/groups/directory` | Member rows carry `workspace_type`; the hints carry `can_create_legal_workspace` |
| `GET /api/v2/workspaces/group/<group_id>` | `workspace` carries `workspace_type` and `legal_since` |

A refused legal workspace is a 403 and nothing is created. The codes are `legal_workspaces_disabled`, `legal_hold_required` and `create_legal_workspaces_role_required`, after the ones for creating any group.

### Configuration

| Setting | Default | Notes |
| --- | --- | --- |
| `enable_legal_workspaces` | Off | Can't be on without `enable_legal_hold` and `enable_workspace_conversation_usage_index` |
| `require_member_of_create_legal_workspace` | Off | Needs the `CreateLegalWorkspaces` app role, which the deployment role manifest declares |

Turning `enable_legal_workspaces` off stops new legal workspaces. Existing ones stay legal and on hold.

### Files

- `functions_legal_workspace_policy.py`: the type, who may create one, and the settings rule
- `functions_legal_workspace.py`: creating one
- `functions_group_directory.py`, `functions_workspace_context.py`: the API
- `functions_legal_hold.py`, `route_backend_legal_hold.py`: refusing to release the hold
- `application/v2_ui/src/components/workspace/LegalWorkspace.tsx`, `CreateGroupDialog.tsx`: the screens

## Usage

1. Turn on **Record which conversations use workspace documents**, **Legal hold on group workspaces** and **Legal workspaces**.
2. To limit who can create one, assign the `CreateLegalWorkspaces` app role, then turn on **Require CreateLegalWorkspaces App Role**.
3. In the group directory, choose **Create group**, then **Legal**.

## Testing and validation

- `functional_tests/test_legal_workspace.py`: creation, refusals, the hold's shape, who is told, the settings rule, and the list of modules that read the type
- `functional_tests/test_legal_hold_release.py`: the real approvals and routes refuse to release a legal workspace's hold
- `functional_tests/test_v2_group_workspace_context.py`: the workspace page's fields, and that the type opens no section
- `ui_tests/test_v2_group_directory.py`: the choice in the dialog, the request it sends, and the notice

### Limitations

- An existing group can't be turned into a legal workspace yet, and a legal one can't be turned back.
- The hold has the limits of legal hold: editing a document's details or a prompt is not blocked.
- One item can't be deleted from a legal workspace yet, even with approval.
- The server-rendered pages don't offer or name legal workspaces.
