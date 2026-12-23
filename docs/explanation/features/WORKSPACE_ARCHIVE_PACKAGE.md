# Workspace Archive Package

## Overview

A workspace archive package is one folder with a copy of what a group workspace holds: its documents with every version, its prompts, its agent memory, its follow-ups, and every conversation that used its documents. A manifest lists every file with its SHA-256, so the package can be checked later, with or without SimpleChat.

**Version implemented: 1.0.392**

**Dependencies:** the workspace conversation usage index ([WORKSPACE_CONVERSATION_USAGE_INDEX.md](WORKSPACE_CONVERSATION_USAGE_INDEX.md)), Data Management backup storage, Azure Cosmos DB, Azure Blob Storage.

## Technical specifications

### Architecture

A package is built by a `workspace_archive` job on the Data Management engine. The job has the engine's lease, recovery, cancel and retry. It is not a backup: backup retention does not remove packages, and backups do not contain them.

The work is one saved item per document version and per conversation, plus one each for the group record, prompts, agent memory and follow-ups. A job that stops carries on from the last finished item.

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
  follow_ups/follow_ups.json, notes.jsonl  every follow-up, open and closed, and their history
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

All routes need a Control Center administrator.

| Route | Action |
| --- | --- |
| `GET /api/v2/control-center/groups/<group_id>/archive-packages` | List the group's packages |
| `POST /api/v2/control-center/groups/<group_id>/archive-packages` | Start one. Takes `reason` (required) and `case_number` |
| `GET /api/v2/control-center/archive-packages/<archive_id>` | Read progress, counts, gaps and the check |
| `POST /api/v2/control-center/archive-packages/<archive_id>/retry` | Carry on after a failure or a cancel |
| `POST /api/v2/control-center/archive-packages/<archive_id>/cancel` | Stop |

`ready` is true only for a package that was read back, matched and sealed.

Each step writes a `workspace_archive_*` activity record on the group: requested, sealed, failed, retried, canceled. The activity log in Control Center shows them. The group's own activity feed doesn't.

### Configuration

`enable_workspace_archive`, off by default. It needs `enable_workspace_conversation_usage_index` and the backup storage account in Data Management. Packages go to the `simplechat-workspace-archives` container of that account, which is created when needed and refused if it allows public access.

Package files are not encrypted by the application, so they can be read and checked without it. Backup encryption does not apply to them. Limit access to the storage account.

### Files

- `functions_workspace_archive_package.py`: the format, the manifest, the seal and verification
- `functions_workspace_archive.py`: what is copied, and the run
- `functions_data_management.py`: the job
- `functions_control_center_activity_display.py`: how the activity log shows it
- `route_backend_workspace_archive.py`: the API

## Usage

1. In Data Management, set up and test backup storage.
2. Turn on **Record which conversations use workspace documents** and let **Past conversations** complete. An archive can't start before that.
3. Turn on **Archive packages of group workspaces**.
4. Start a package through the API with a reason and, if there is one, a case number.
5. Wait for `ready`, and read `completeness` and `gaps`.

To check a package without SimpleChat, download its folder and run `sha256sum -c manifest.sha256`. Then compare the files with the hashes in `manifest.json`.

## Testing and validation

- `functional_tests/test_workspace_archive_package.py`: sealing rules, and that every changed, missing or added file is found
- `functional_tests/test_workspace_archive_job.py`: complete packages, gaps, failures, retry, cancel and recovery through the real engine
- `functional_tests/test_workspace_archive_routes.py`: who can use the API, and what is recorded

### Limitations

- The group stays writable while its package is built. The manifest notes this. A document or conversation added after the plan step is not in the package.
- There is no approval step, download link or screen yet. The files are read from the storage account.
- Documents that other groups shared with this group are not included. The conversations that used them are.
- **Masked text can be read in the package.** Masking hides text in chat but keeps it in the stored message, and stored messages are copied as they are. The full text is in `messages.jsonl`, with the mask beside it in `metadata`.
- Building a package doesn't place or release a legal hold, and doesn't stop the group from being deleted. A group deleted while its package is built leaves gaps. Finished packages stay when the group is deleted.
