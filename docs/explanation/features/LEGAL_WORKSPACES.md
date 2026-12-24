# Legal Workspaces

## Overview

A legal workspace is a group workspace for an investigation or a case. It is on legal hold from the moment it is created. Every other group is a standard workspace and behaves as before.

**Version implemented: 1.0.402** (case details: 1.0.439)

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

`lifecycle.legal.since` is when the group became legal. The case team can read nothing from before it. `legal_since()` returns `None` when the time can't be read, which means "nothing yet".

### What it changes

- The group, its documents, prompts and agent memory, and the conversations that used its documents are kept by the rules of legal hold. Deleting a document, prompt or agent memory needs a second person (see [LEGAL_HOLD.md](LEGAL_HOLD.md)). The group itself and those conversations can't be deleted for now. The exception is a conversation the workspace keeps its own copy of ([LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md)), when an administrator has turned that on.
- The hold can't be released while the workspace is legal. Asking is refused with a 409 and no request is stored. `release_legal_hold` checks again when it saves, so a request approved after the group became legal changes nothing and is marked failed. This still applies when `enable_legal_workspaces` is off.
- Members see a bar on every section of the workspace, which opens the full rules, and a badge in the directory. For the Owner and Admins the rules link to the **Legal hold** section. The directory doesn't tell anyone else that a group is a legal workspace.

The type alone does not change who can read or list conversations. Two settings together let the Owner and Admins read the workspace's own copy of some of them ([LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md#reading)). `test_legal_workspace.py` lists every module that reads the type, and fails when a new one is not recorded with what it does.

### Case details

Stored on the group as `case_details`. A legal workspace without them is an open case with nothing entered. See `functions_case_details_policy.py` for the fields and their rules.

- Members read them, and the Owner and Admins change them while the group is active or only uploads are turned off.
- A person sets the status to `open`, `cold` or `closed`. `archived` is refused: a finished archive of the group sets it, and reopening the group puts the earlier status back.
- `related_cases` holds group ids. A person is told about a related case only when they are a member of it. The others are left out of the answer without a count, are kept when that person saves, and don't affect the `revision` they get. Linking a case that doesn't exist, isn't legal or isn't theirs gives one answer. Links are one-way.
- `disposition_date` sends the Owner and Admins one notification when it arrives, from a background check every six hours. `lifecycle.disposition_reminder` records the date they were reminded of. Nothing is deleted.
- Each change writes a `case_details_changed` activity record with the values before and after. The group's own activity feed says only that the details changed.
- Control Center administrators see the case number, title, type, lead investigator, status and dates, and can filter, sort by case number or opened date, and export by them. Once a legal workspace exists, the Groups page has a **Legal workspaces** list with its own filters and columns. They don't see related cases, reference numbers or the extra fields in the list. The activity record has them.
- An archive package includes the details, except the related cases, which `not_included` names. Whoever reads a package may not be a member of them. See [WORKSPACE_ARCHIVE_PACKAGE.md](WORKSPACE_ARCHIVE_PACKAGE.md#legal-workspaces).

### Agreement

A legal workspace always has a workspace agreement, asked before anything opens, whether or not `enable_group_workspace_agreements` is on. Until its Owner writes one, `DEFAULT_LEGAL_AGREEMENT_TEXT` applies. The case details wait for it too. See [WORKSPACE_AGREEMENTS.md](WORKSPACE_AGREEMENTS.md).

### API

| Route | Change |
| --- | --- |
| `POST /api/groups/directory` | Takes `workspace_type`, `standard` (default) or `legal` |
| `GET /api/groups/directory` | Member rows carry `workspace_type`; the hints carry `can_create_legal_workspace` |
| `GET /api/v2/workspaces/group/<group_id>` | `workspace` carries `workspace_type` and `legal_since`; `sections.case` for a legal workspace |
| `GET /api/groups/<group_id>/case-details` | The details, the extra fields, and for an editor the choices |
| `PATCH /api/groups/<group_id>/case-details` | Changes the fields sent, given `revision`. A stale one is a 409 `group_settings_changed` |
| `GET /api/v2/control-center/groups` | Rows carry `workspace_type` and `case`; takes `workspace_type`, `case_status`, `case_type`, `opened_from` and `opened_to` |

A refused legal workspace is a 403 and nothing is created. The codes are `legal_workspaces_disabled`, `legal_hold_required` and `create_legal_workspaces_role_required`, after the ones for creating any group.

### Configuration

| Setting | Default | Notes |
| --- | --- | --- |
| `enable_legal_workspaces` | Off | Can't be on without `enable_legal_hold` and `enable_workspace_conversation_usage_index` |
| `require_member_of_create_legal_workspace` | Off | Needs the `CreateLegalWorkspaces` app role, which the deployment role manifest declares |
| `case_types` | Empty | The types a case can be given |
| `case_custom_fields` | Empty | Extra fields, each with a `key` that a rename keeps |

Turning `enable_legal_workspaces` off stops new legal workspaces. Existing ones stay legal and on hold.

### Files

- `functions_legal_workspace_policy.py`: the type, who may create one, and the settings rule
- `functions_legal_workspace.py`: creating one
- `functions_group_directory.py`, `functions_workspace_context.py`: the API
- `functions_case_details_policy.py`, `functions_case_details.py`: the case details
- `application/v2_ui/src/pages/workspace/CaseDetailsSection.tsx`, `CaseCustomFieldsEditor.tsx`: their screens
- `functions_legal_hold.py`, `route_backend_legal_hold.py`: refusing to release the hold
- `application/v2_ui/src/components/workspace/LegalWorkspace.tsx`, `CreateGroupDialog.tsx`: the screens

## Usage

1. Turn on **Record which conversations use workspace documents**, **Legal hold on group workspaces** and **Legal workspaces**.
2. To limit who can create one, assign the `CreateLegalWorkspaces` app role, then turn on **Require CreateLegalWorkspaces App Role**.
3. In the group directory, choose **Create group**, then **Legal**.

## Testing and validation

- `functional_tests/test_legal_workspace.py`: creation, refusals, the hold's shape, who is told, the settings rule, and the list of modules that read the type
- `functional_tests/test_case_details.py`, `ui_tests/test_v2_case_details.py`: the case details
- `functional_tests/test_legal_hold_release.py`: the real approvals and routes refuse to release a legal workspace's hold
- `functional_tests/test_v2_group_workspace_context.py`: the workspace page's fields, and that the type adds only the Case section
- `ui_tests/test_v2_group_directory.py`: the choice in the dialog, the request it sends, and the bar

### Limitations

- An existing group can't be turned into a legal workspace yet, and a legal one can't be turned back.
- The hold has the limits of legal hold: editing a document's details or a prompt is not blocked.
- A conversation that used the workspace's documents can't be deleted, even with approval, unless the workspace has a complete copy of it ([LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md)).
- The server-rendered pages don't offer or name legal workspaces.
