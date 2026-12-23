# Workspace Archive Package

## Overview

A workspace archive package is one folder with a copy of what a group workspace holds: its documents with every version, its prompts, its agent memory, and every conversation that used its documents. A manifest lists every file with its SHA-256, so the package can be checked later, with or without SimpleChat.

Archiving a group takes two people. One asks, a different one approves, and only then is the package made. The group is read-only from the approval on, and is marked archived with the package's hash once the package is confirmed.

**Version implemented: 1.0.392**

**Dependencies:** the workspace conversation usage index ([WORKSPACE_CONVERSATION_USAGE_INDEX.md](WORKSPACE_CONVERSATION_USAGE_INDEX.md)), Data Management backup storage, Azure Cosmos DB, Azure Blob Storage.

## Technical specifications

### Two people

A request is an approval of type `archive_workspace`, with a reason and an optional case number. It follows the rules that ending a legal hold follows:

- The group's Owner, an Admin or a Control Center administrator can ask. A different Owner or Admin, or a platform admin, approves. The requester never can.
- Each person's rights are read again when they decide. A request ends after three days.
- The request names one group and one package. Another package needs a new request.
- The package's job reads the approval and the group again each time it runs, is retried or is recovered. A job without an approved request does not run.

### What the group's status does

Archiving uses the existing `locked` status, with a record in the group's `lifecycle.archive`.

| Archive state | The group | What can be done |
| --- | --- | --- |
| Waiting for approval | Unchanged | Approve or deny the request |
| `archiving` | Read-only | Stop. If the package failed, retry or stop |
| `gaps` | Read-only | Someone other than the requester accepts the gaps, or stop |
| `archived` | Read-only, with the package's SHA-256 | A Control Center administrator can set the group active again |

- **A failed package** leaves the group read-only, so a retry carries on from what was copied. Stopping it puts the group back to the status it had, and needs one person.
- **A group that is being archived can't be deleted, and its status can't be changed.** Stop the archive first.
- **Reopening an archived group** is recorded, and the archive stays in `lifecycle.archive_history`. Archiving it again needs a new request.
- If the group was locked but its job was never saved, the group is opened again automatically.

### What read-only covers

While a group is being archived or is archived, nobody can add or change its documents, versions, tags, sharing, prompts or agent memory, and file sync doesn't run for it. The check is in the functions that write, so it covers every route and agent. A document that was already being processed when the archive began may finish.

Chat stays on. Members can still use the documents, and those conversations stay outside the package if they start after it is planned.

### Legal hold

If legal hold is on, the group is placed on hold when the archive is approved, with the same reason and case number. If it is off, no hold is placed, and the request says so. If legal hold is turned off between the request and the approval, the approval is refused and a new request is needed. Stopping or finishing an archive does not end the hold.

### Architecture

A package is built by a `workspace_archive` job on the Data Management engine. The job has the engine's lease, recovery, cancel and retry. It is not a backup: backup retention does not remove packages, and backups do not contain them.

The work is one saved item per document version and per conversation, plus one each for the group record, prompts and agent memory. A job that stops carries on from the last finished item.

1. **Plan:** list what the group holds and save one item for each part.
2. **Items:** copy each part and hash the bytes as they are sent.
3. **Manifest:** write the indexes, then `manifest.json`.
4. **Verify and seal:** read every file back and compare it with the manifest. Only when all of them match, write `manifest.sha256`.

### Package layout

```
<group id>/<archive id>/
  manifest.json                 every file with its SHA-256 and size, counts, gaps, who asked and why
  manifest.sha256               the hash of manifest.json; written last
  workspace/group.json, members.json, fields_not_copied.json
  documents/index.json
  documents/<family id>/<version id>/record.json, original.<ext>
  prompts/prompts.json
  agent_memory/facts.json
  conversations/index.json
  conversations/<id>/usage.json           which of the group's documents it used
  conversations/<id>/<store>/conversation.json, messages.jsonl
  conversations/<id>/source/<id>/...      the hidden source of a shared conversation
  conversations/<id>/thoughts.jsonl, agent_facts.jsonl
```

Conversations are stored records, not a transcript: deleted messages that are still stored are included.

The group record can hold connection credentials, so only listed fields are copied. `workspace/fields_not_copied.json` names the others.

`manifest.json` has a `not_included` list that names what this version leaves out, such as documents other groups shared with this group, files attached in a chat, approvals and records of who was given access to conversations, and the activity log.

### When something is missing

| Outcome | Meaning | Result |
| --- | --- | --- |
| `written` | Copied and hashed | |
| `absent` | The record says there is nothing to copy: the file was not kept at upload, or the conversation was deleted before the archive | Listed in the section's index with its reason |
| `gap` | Something that should be there is missing, or belongs to another version | The package is sealed with `"completeness": "gaps"` and names each gap. The job completes with warnings |
| `failed` | An error that a retry may fix | The package is not sealed. The job fails |

When a version has a hash from its arrival (`enable_document_version_hashes`), the stored file is compared with it, and `documents/index.json` shows it as `received_sha256`. It is empty for a version that arrived without one. A hash the archive calculated is never shown as the received one.

A document held by content screening is included with its record and `screening_state`. Its file stays in screening's own storage, so it is a gap. A file whose text was changed in a review is included as published, and is a gap because it isn't the file that arrived.

A folder without `manifest.sha256` is unfinished and is not a package. If a file doesn't match the manifest when it is read back, the package is not sealed and the job fails. A retry copies the affected items again.

### Conversations that used other workspaces

The whole conversation is included. Its row in `conversations/index.json` lists the other workspaces it used, by type and ID. Their documents are not in the package.

### API

The group's Owner and Admins use `/api/groups/<group_id>/archive`. Control Center administrators use `/api/v2/control-center/groups/<group_id>/archive`, which also returns where the package is stored.

| Route | Action |
| --- | --- |
| `GET …/archive` | Read the archive, its package, the waiting request and what happens with a legal hold |
| `POST …/archive/request` | Ask. Takes `reason` (required) and `case_number` |
| `POST …/archive/retry` | Carry on after a failure. Takes `archive_id` |
| `POST …/archive/stop` | Stop and open the group again. Takes `archive_id` |
| `POST …/archive/accept-gaps` | Accept a package that has gaps. Takes `archive_id` |
| `GET /api/v2/control-center/groups/<group_id>/archive-packages` | List the group's packages |
| `GET /api/v2/control-center/archive-packages/<archive_id>` | Read one package's progress, counts, gaps and check |

Requests are approved and denied through the existing approvals API. No route starts a package without one.

`ready` is true only for a package that was read back, matched and sealed.

Each step writes a `workspace_archive_*` activity record on the group: requested, approved, sealed, archived, failed, retried, canceled. The activity log in Control Center shows them. The group's own activity feed doesn't. The two people who agreed to the archive are notified when it is archived, has gaps or fails.

### Configuration

`enable_workspace_archive`, off by default. It needs `enable_workspace_conversation_usage_index` and the backup storage account in Data Management. Neither setting can be turned off while a group is being archived. Packages go to the `simplechat-workspace-archives` container of that account, which is created when needed and refused if it allows public access.

Package files are not encrypted by the application, so they can be read and checked without it. Backup encryption does not apply to them. Limit access to the storage account.

### Files

- `functions_workspace_archive_package.py`: the format, the manifest, the seal and verification
- `functions_workspace_archive.py`: what is copied, and the run
- `functions_workspace_archive_approval.py`: the request, the approval, and the group's state around the package
- `functions_workspace_archive_state.py`: the archive record on the group
- `functions_legal_hold.py`: the checks that refuse changes and deletion
- `functions_data_management.py`: the job
- `functions_control_center_activity_display.py`: how the activity log shows it
- `route_backend_workspace_archive.py`: the API
- `route_backend_control_center.py`: runs the archive when its request is approved
- `v2_ui/src/components/workspace/GroupArchivePanel.tsx`, `v2_ui/src/lib/workspaceArchive.ts`: the screens

## Usage

1. In Data Management, set up and test backup storage.
2. Turn on **Record which conversations use workspace documents** and let **Past conversations** complete. An archive can't start before that.
3. Turn on **Archiving of group workspaces**.
4. In the new interface, open the group's **Settings**, or the group's **Archive** tab in Control Center, and choose **Ask to archive this group**. Give a reason and, if there is one, a case number.
5. A different person opens the request on the **Approvals** page and approves it.
6. Follow the steps in the same panel. If the package has gaps, someone other than the requester reads them and accepts them.

To check a package without SimpleChat, download its folder and run `sha256sum -c manifest.sha256`. Then compare the files with the hashes in `manifest.json`.

## Testing and validation

- `functional_tests/test_workspace_archive_package.py`: sealing rules, and that every changed, missing or added file is found
- `functional_tests/test_workspace_archive_job.py`: complete packages, gaps, failures, retry, cancel and recovery through the real engine
- `functional_tests/test_workspace_archive_routes.py`: who can use the API, and what is recorded
- `functional_tests/test_workspace_archive_approval.py`: request, approval, package, gaps, failure, stop and reopen through the real routes
- `functional_tests/test_workspace_archive_read_only.py`: that documents, prompts, memory and file sync refuse changes
- `ui_tests/test_v2_workspace_archive.py`: the panel, Control Center and the approval page

### Limitations

- A document still being processed when the package is planned is a gap: its file was not stored yet. Let uploads finish before asking.
- Conversations that start after the package is planned are not in it.
- The checks in the functions that write run only while archiving is turned on. If it is turned off later, an archived group stays locked, but file sync and agent memory no longer check it.
- Retention can still remove content from a finished archived group unless the group is on legal hold.
- The group's profile, members, agents, actions and workflows can still be changed. Agents, actions and workflows are not in the package.
- An administrator who edits database records directly is not stopped.
- There is no download link. The files are read from the storage account.
- Documents that other groups shared with this group are not included. The conversations that used them are.
- **Masked text can be read in the package.** Masking hides text in chat but keeps it in the stored message, and stored messages are copied as they are. The full text is in `messages.jsonl`, with the mask beside it in `metadata`.
- Finished packages stay when the group is deleted.
