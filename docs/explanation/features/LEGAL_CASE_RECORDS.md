# Legal Case Records

## Overview

A legal workspace can keep its own copy of the conversations that use its documents: the case record. A member can then remove such a conversation from their own list, and the workspace still has it.

The copy changes who can delete, not who can read. No route shows a case record to anyone. An archive package of the workspace includes it.

**Version implemented: 1.0.425** (the copy), **1.0.461** (removing a conversation, and the copy in an archive package)

**Dependencies:** legal workspaces ([LEGAL_WORKSPACES.md](LEGAL_WORKSPACES.md)), legal hold ([LEGAL_HOLD.md](LEGAL_HOLD.md)), the workspace conversation usage index ([WORKSPACE_CONVERSATION_USAGE_INDEX.md](WORKSPACE_CONVERSATION_USAGE_INDEX.md)), Azure Cosmos DB.

## Technical specifications

### Which groups keep one

Only a group whose type is `legal`, with a readable `lifecycle.legal.since`, while `enable_legal_case_records` is on. A standard group never has a case record. A conversation that uses two legal workspaces is in both records.

### What a record holds

A record starts at the turn that first used the workspace and holds every message after it, including turns that searched nothing. Files attached just before that first question belong to its turn. Nothing from before the group became legal is copied.

| Copied | Not copied |
| --- | --- |
| Messages, as stored, with their mask records | Bytes of files and images kept in blob storage |
| File text and images stored on the message itself | Documents a chat upload created in a workspace |
| Processing notes of the copied answers | Saved analysis results |
| The conversation's own record | Messages from before the workspace was used |

A masked message keeps its original text in the record, as it does in the conversation and in an archive package.

A usage entry added from saved history has only a rough date, so its record starts at the first answer that cites the workspace. If no answer does, there is no record.

### Storage

Container `case_conversation_records`, partition key `/record_key`. It is part of Data Management backups. The copies themselves are left out of its index, because they are never searched there.

| `record_key` | Items |
| --- | --- |
| `group:<group id>\|<conversation id>` | `record`, the header; then one item for each stored conversation, message and processing note |
| `conversation:<conversation id>` | `cases`, which names the records the conversation is in |

Each message item has the hash and time of the first copy and of the latest one, how often it was copied, and `other_scopes`: the other groups and personal workspaces the conversation had used when the message was first copied.

### When a held item is deleted

Two people can agree to delete one held document, prompt or agent memory (see [LEGAL_HOLD.md](LEGAL_HOLD.md)). That deletes the item and changes no conversation, so it changes no case record either. What an answer quoted from the item stays in both, and so does a citation that names it. The record never holds the document's own file.

### Keeping it current

`sync_case_record` reads back the messages stored since the last copy, by their Cosmos `_ts` and `_etag`. A mask, a retry or a withdrawn answer is picked up whatever code wrote it. A message deleted from the conversation stays in the record. When the conversation itself is gone, the record is left as it is, and a copy that had failed stays marked as failed.

| When it runs | If it fails |
| --- | --- |
| When a chat turn, an orchestrated run or a workflow run ends | The turn is not affected. It is logged and tried again |
| Before a person or retention removes a conversation | The delete is refused with a 503 |
| Before an archive package copies a conversation that still exists | The item fails and a retry finishes it |
| Every five minutes in the background, for what a turn missed. Once a day, for every conversation | Tried again, waiting longer each time |

Workspaces that existed before the setting was turned on get their records from the first background pass.

### Removing a conversation

A conversation that a legal workspace holds can be removed when all of these are true. Otherwise the refusal is the same as for any held conversation.

- every group that holds it is a legal workspace with a record of it
- each record holds everything since the conversation first used that workspace
- no message is too large to copy
- the conversation has no files, images or saved analysis results stored outside its messages. The refusal says when this is the reason
- it is not known only from saved history
- none of those groups is being archived

This applies to the whole conversation. Deleting one message or thread, or a document uploaded in the conversation, is refused as before.

### API

| Route | Change |
| --- | --- |
| `GET /api/v2/bootstrap` | A group in `scope.groups` has `keeps_case_record: true` when it keeps records |
| `GET /api/v2/workspaces/group/<group_id>` | `workspace.keeps_case_record` |
| The conversation deletes | Allowed in the case above |

### Configuration

`enable_legal_case_records`, off by default. Turning it on needs `enable_legal_workspaces`. While it is off, a chat turn does no extra reads.

Turning it off stops copying and keeps the records. Conversations that used a legal workspace then can't be removed, as before.

### Files

- `functions_case_record_policy.py`: which groups keep a record, where it starts, and what a message holds itself
- `functions_case_records.py`: the copy, the end of a turn, the check before a delete, what a package reads, and the background pass
- `functions_legal_hold.py`: `assert_conversation_removable`
- `functions_workspace_archive.py`: the case record in an archive package
- `functions_workspace_conversation_usage.py`, `functions_orchestration_execution.py`, `functions_workflow_runner.py`, `app.py`, `background_tasks.py`: where it runs
- `application/v2_ui/src/lib/caseRecord.ts`, `components/chat/CaseRecordNotice.tsx`: the line in chat

## Usage

1. Turn on legal workspaces, then **Keep case conversations with the legal workspace** in Admin Settings.
2. While a message would use a workspace that keeps records, and in a conversation that already has, a line above the message box says so. It can't be dismissed.
3. A member deletes a conversation as usual.

## Testing and validation

- `functional_tests/test_case_records.py`: who keeps a record, where it starts, changes, simultaneous and failed copies, and every module that opens the container
- `functional_tests/test_case_record_removal.py`: when a conversation can be removed
- `functional_tests/test_workspace_archive_job.py`: the case record in a package, and what is a gap
- `functional_tests/test_legal_hold.py`: which deletes may use the wider check
- `functional_tests/test_v2_case_record_notice_logic.mjs`: which workspaces the line in chat names
- `ui_tests/test_v2_case_record_notice.py`: the line in chat, light and dark, desktop and phone

### Performance

With the setting on, a chat turn that belongs to no case costs one point read. A turn in a case costs a few reads and a write for each new message. Each copy logs its request units and time with `[CASE_RECORD]`. The cost has not been measured on a deployment yet.

### Limitations

- A message close to the Cosmos item size limit of 2 MB can't be copied. The header lists it, and its conversation can't be removed.
- Only the latest version of a changed message is kept, with the hash of the first.
- A case record can't be deleted.
- The server-rendered pages don't show the line in chat.
