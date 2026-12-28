# Workspace Archive Package

## Overview

A workspace archive package is one folder with a copy of what a group workspace holds: its documents with every version, its prompts, its agent memory, its follow-ups, its monitoring findings, and every conversation that used its documents. A manifest lists every file with its SHA-256, so the package can be checked later, with or without SimpleChat.

Archiving a group takes two people. One asks, a different one approves, and only then is the package made. The group is read-only from the approval on, and is marked archived with the package's hash once the package is confirmed.

**Version implemented: 1.0.392** (packages), **1.0.441** (asking, approval, read-only groups and the screens), **1.0.461** (a legal workspace's own copies of its conversations)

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

- **A failed package** leaves the group read-only, so a retry carries on from what was copied. Stopping it puts the group back to the status it had, and needs one person. If someone changed the status in between, their status stays.
- **A job whose worker disappears** counts as stopped after 20 minutes without a sign of life. It can then be retried or stopped like one that failed.
- **A group that is being archived can't be deleted, and its status can't be changed.** Stop the archive first.
- **Reopening an archived group** ends the archived mark, because the group can differ from its package from then on. Only a Control Center administrator can do it; the group's Owner and Admins can't change its status. The record stays in `lifecycle.archive_history`: the package and its hash, who asked, approved and accepted gaps, and who reopened it and when. Archiving it again needs a new request.
- If the group was locked but its job was never saved, the group is opened again automatically.

### What read-only covers

While a group is being archived or is archived, nobody can add or change its documents, versions, tags, sharing, prompts, agent memory or follow-ups, and file sync and monitoring don't run for it. The check is in the functions that write, so it covers every route and agent. A document that was already being processed when the archive began may finish.

Deleting is refused too, for people and agents, including a held item that two people agreed to delete (see [LEGAL_HOLD.md](LEGAL_HOLD.md)). Someone who asks is told that the group is archived, and a request from before the archive fails when it is approved. Retention is the exception: see the limitations.

Search normally corrects which version of a document is the current one. It doesn't do that in an archived group.

### Restore and migration

A Data Management restore or migration is refused while a group it could write to is being archived, until that archive is finished or stopped:

- A restore writes whatever its backup holds, so any group being archived at the destination stops it. The restore review shows this as **Groups being archived**. A restore that includes no Cosmos DB records, search documents or files writes nothing, so it isn't checked.
- A migration of all groups is stopped by any of them. A migration of selected groups is stopped only by one that was selected.
- If an archive starts while a restore or migration is running, the job stops within about 10 seconds and can be retried later. If something was written to the group in that time, the package names it as a `changed_while_archiving` gap.
- If the check can't be made, the job stops before it writes anything more, and says that the check failed.

A finished archive doesn't stop a restore or migration.

### What members see

Members see that the group is archived, the date, and what they can still do. The group's workspace response has one field for this, `archived_at`. It is empty until the archive is finished, and again after the group is reopened. Who asked and approved, the reason, the case number and the package's hash are shown only to the group's Owner and Admins and to Control Center administrators.

### Legal workspaces

- The case status becomes `archived` when the archive is finished. Until then, and after a stop, it stays as it was. Reopening the group puts the earlier status back.
- The Owner and Admins can't change the case details while the group is read-only, and the Owner can't change its agreement.
- The package has the case details and the current agreement, in `workspace/group.json`. The case status there is the one from before the archive.
- The package has the workspace's own copies of its conversations ([LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md)), including those a member removed from their list.

These parts of a legal workspace are not in the package. `not_included` names them:

| Name in `not_included` | What it is |
| --- | --- |
| `related_cases` | The links to other cases. Whoever reads the package may not be a member of them |
| `workspace_agreement_acceptances` | Who accepted the agreement, when, and which version. They stay in the `workspace_agreements` container |

### What can still change

Archiving doesn't make everything about the group read-only. These can still change:

| What | While the package is made | After the group is archived |
| --- | --- | --- |
| The group's name, description, members, join requests, retention rules and download setting | Named as a `changed_while_archiving` gap if it happens after the approval and before they are copied. Later changes don't reach the package | The group changes. The package doesn't |
| Logo, color, agents, actions, workflows, identities, model endpoints and file source definitions | Not in the package | They change |
| Content that retention removes | Held back until the archive ends | Removed, unless the group is on legal hold. Keep legal hold on for an archived group |
| Records edited directly in the database, including with the Cosmos editor in Data Management | Not stopped. A changed document, prompt or memory is a gap if it is changed before it is copied | Not stopped |

A finished package is never written to again. `manifest.sha256` shows whether its files are still the ones that were sealed.

### What the package holds

The package is what the group had when the archive was approved, however often it is retried.

- **Conversations:** one that first used the group's documents after the approval is left out, and so are messages from after it. The conversation's row in `conversations/index.json` counts the messages left out, and the ones that were changed after the approval.
- **Documents, prompts, agent memory, follow-ups and monitoring:** the group is read-only, so these shouldn't change. If one did change after the package was planned and before it was copied, the package has the changed copy and names it as a gap, `changed_while_archiving`.
- **The group's details and members:** compared with what they were at the approval, in the same way.
- **Storage:** the storage account is fixed when the archive starts. If backup storage is changed after that, the archive can't go on until it is changed back.

Chat stays on. Members can still use the documents. Later conversations are recorded in the usage index and covered by a legal hold on the group, but they aren't in the package.

### Legal hold

If legal hold is on, the group is placed on hold when the archive is approved, with the same reason and case number. If it is off, no hold is placed, and the request says so. If legal hold is turned off between the request and the approval, the approval is refused and a new request is needed. Stopping or finishing an archive does not end the hold: releasing it needs its own request and a second person.

### Architecture

A package is built by a `workspace_archive` job on the Data Management engine. The job has the engine's lease, recovery, cancel and retry. It is not a backup: backup retention does not remove packages, and backups do not contain them.

The work is one saved item per document version and per conversation, plus one each for the group record, prompts, agent memory, follow-ups and monitoring. A job that stops carries on from the last finished item.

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
  monitoring/monitor.json, findings.jsonl  the setup, and every finding with the decisions about it
  monitoring/web_searches.jsonl           each text monitoring sent to a web search, if it sent any
  monitoring/web_results.jsonl, web_checks.jsonl  the pages it judged, and when each follow-up was checked
  monitoring/agent_requests.jsonl         what monitoring asked the group's agents, if it asked any
  monitoring/agent_results.jsonl, agent_checks.jsonl  the records it judged, and when each follow-up was checked
  conversations/index.json
  conversations/<id>/usage.json           which of the group's documents it used
  conversations/<id>/<store>/conversation.json, messages.jsonl
  conversations/<id>/source/<id>/...      the hidden source of a shared conversation
  conversations/<id>/case_record/         a legal workspace's own copy: record.json, conversations.jsonl, messages.jsonl, thoughts.jsonl
  conversations/<id>/thoughts.jsonl, agent_facts.jsonl
```

Conversations are stored records, not a transcript: deleted messages that are still stored are included.

The group record can hold connection credentials, so only listed fields are copied. `workspace/fields_not_copied.json` names the others.

`manifest.json` has a `not_included` list that names what this version leaves out, such as documents other groups shared with this group, files attached in a chat, approvals, records of who was given access to conversations, who accepted the workspace agreement, and the activity log.

### When something is missing

| Outcome | Meaning | Result |
| --- | --- | --- |
| `written` | Copied and hashed | |
| `absent` | The record says there is nothing to copy: the file was not kept at upload, or the conversation was deleted before the archive | Listed in the section's index with its reason |
| `gap` | Something that should be there is missing, belongs to another version, or changed after the archive started | The package is sealed with `"completeness": "gaps"` and names each gap. The job completes with warnings |
| `failed` | An error that a retry may fix | The package is not sealed. The job fails |

When a version has a hash from its arrival (`enable_document_version_hashes`), the stored file is compared with it, and `documents/index.json` shows it as `received_sha256`. It is empty for a version that arrived without one. A hash the archive calculated is never shown as the received one.

A document held by content screening is included with its record and `screening_state`. Its file stays in screening's own storage, so it is a gap. A file whose text was changed in a review is included as published, and is a gap because it isn't the file that arrived.

The panel groups the gaps by reason, says what the package has instead, and names the documents. Conversations are shown by ID, because a title belongs to the people in the conversation. The panel shows the first 100 gaps with full counts; the manifest lists them all. Each reason has to be ticked before the gaps can be accepted.

The requester can't accept the gaps. Whoever does must be an Owner or Admin at that moment, or a Control Center administrator. The activity record names them, the manifest's hash and the gaps they were shown.

A folder without `manifest.sha256` is unfinished and is not a package. If a file doesn't match the manifest when it is read back, the package is not sealed and the job fails. A retry copies the affected items again.

### Conversations that used other workspaces

A legal workspace can keep its own copy of the conversations that use it ([LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md)). The package includes that copy, brought up to date first. If a member removed the conversation from their list, the copy is all there is: the row in `conversations/index.json` then has `"copied_from": "case_record"`. Each line has a `case_record` field with when it was copied and the hash of the first and the latest copy. A copy that doesn't hold everything since the group was first used is a `case_record_incomplete` gap.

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

Each step writes a `workspace_archive_*` activity record on the group: requested, approved, sealed, gaps accepted, archived, failed, retried, canceled. The activity log in Control Center shows them. The group's own activity feed doesn't. The two people who agreed to the archive are notified when it is archived, has gaps or fails.

### Configuration

`enable_workspace_archive`, off by default. It needs `enable_workspace_conversation_usage_index` and the backup storage account in Data Management. Neither setting can be turned off while a group is being archived. Packages go to the `simplechat-workspace-archives` container of that account, which is created when needed and refused if it allows public access.

Package files are not encrypted by the application, so they can be read and checked without it. Backup encryption does not apply to them. Limit access to the storage account.

### Files

- `functions_workspace_archive_package.py`: the format, the manifest, the seal and verification
- `functions_workspace_archive.py`: what is copied, and the run
- `functions_workspace_archive_approval.py`: the request, the approval, and the group's state around the package
- `functions_workspace_archive_state.py`: the archive record on the group
- `functions_legal_hold.py`: the checks that refuse changes and deletion
- `functions_data_management.py`: the job, and the refusal of restores and migrations
- `functions_workspace_context.py`: what members see
- `functions_control_center_activity_display.py`: how the activity log shows it
- `route_backend_workspace_archive.py`: the API
- `route_backend_control_center.py`: runs the archive when its request is approved
- `v2_ui/src/components/workspace/GroupArchivePanel.tsx`, `ArchiveGapReview.tsx`, `v2_ui/src/pages/GroupWorkspacePage.tsx`, `v2_ui/src/lib/workspaceArchive.ts`: the screens

## Usage

1. In Data Management, set up and test backup storage.
2. Turn on **Record which conversations use workspace documents** and let **Past conversations** complete. An archive can't start before that.
3. Turn on **Archiving of group workspaces**.
4. In the new interface, open the group's **Settings**, or the group's **Archive** tab in Control Center, and choose **Ask to archive this group**. Give a reason and, if there is one, a case number.
5. A different person opens the request on the **Approvals** page and approves it.
6. Follow the steps in the same panel. If the package has gaps, someone other than the requester chooses **Review missing items**, checks off each reason and chooses **Accept and archive**.

To check a package without SimpleChat, download its folder and run `sha256sum -c manifest.sha256`. Then compare the files with the hashes in `manifest.json`.

## Testing and validation

- `functional_tests/test_workspace_archive_package.py`: sealing rules, and that every changed, missing or added file is found
- `functional_tests/test_workspace_archive_job.py`: complete packages, gaps, failures, retry, cancel and recovery through the real engine
- `functional_tests/test_workspace_archive_routes.py`: who can use the API, and what is recorded
- `functional_tests/test_workspace_archive_approval.py`: request, approval, package, gaps, failure, stop and reopen through the real routes, and the case status of a legal workspace
- `functional_tests/test_workspace_archive_read_only.py`: that documents, prompts, memory and file sync refuse changes
- `functional_tests/test_workspace_archive_writes_refused.py`: that every document and prompt route, and files saved by workflows and agents, write nothing in an archived group and do write in an open one
- `functional_tests/test_workspace_archive_transfers_refused.py`: that restores and migrations write nothing into a group being archived, and stop when an archive starts
- `functional_tests/test_legal_hold_delete_item.py`: that an approved delete of a held item is refused in an archived group
- `functional_tests/test_v2_group_workspace_context.py`: that a member's responses have the archive date, and no names, reason or case number
- `ui_tests/test_v2_workspace_archive.py`: the panel, the review of the gaps, what members see, Control Center and the approval page

### Limitations

- A document still being processed when the package is planned is a gap: its file was not stored yet. Let uploads finish before asking.
- An upload that is waiting in the queue when the archive is approved may not be processed. It is then a gap.
- Editing or masking a message after the approval but before it is copied changes what is copied. The conversation's row counts such messages.
- The checks in the functions that write run only while archiving is turned on. If it is turned off later, an archived group stays locked, but file sync and agent memory no longer check it.
- Not everything about an archived group is read-only. See [What can still change](#what-can-still-change).
- There is no download link. The files are read from the storage account.
- Documents that other groups shared with this group are not included. The conversations that used them are.
- Agreement acceptances and links to related cases are not included. See [Legal workspaces](#legal-workspaces).
- **Masked text can be read in the package.** Masking hides text in chat but keeps it in the stored message, and stored messages are copied as they are. The full text is in `messages.jsonl`, with the mask beside it in `metadata`.
- Finished packages stay when the group is deleted.
