# Legal Case Records

## Overview

A legal workspace can keep its own copy of the conversations that use its documents: the case record. A member can then remove such a conversation from their own list, and the workspace still has it.

The copy alone changes who can delete, not who can read. A second setting lets the workspace's Owner and Admins read the copy (see [Reading](#reading)). An archive package of the workspace includes it.

**Version implemented: 1.0.425** (the copy), **1.0.461** (removing a conversation and the copy in an archive package), **1.0.479** (reading), **1.0.484** (asking before a case is combined with other sources)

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
| `conversation:<conversation id>` | `cases`, which names the records the conversation is in; then one item for each answer its member gave about combining a case with other sources |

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

### Reading

`enable_legal_case_conversation_reading`, off by default, lets the current Owner and Admins of a legal workspace read its case record without asking for approval. No other role can, and no standard group has this. The reader must have accepted the workspace agreement too.

Everything shown comes from the case's own copy, which is brought up to date first. A member's conversation is never read for it. If the copy can't be brought up to date, or the read can't be recorded, nothing is shown.

`functions_case_reading_policy.py` decides turn by turn. A turn opens only when stored facts prove all of this:

| Condition | What it is checked against |
| --- | --- |
| The conversation began after everyone who wrote in it had accepted an agreement that says the case team can read | `told_at()` for each person, and the time of the first message, including those before the record |
| The turn has a question by a known person, asked after the group became legal and after the record began | The question's author. In a shared conversation an answer belongs to the question it names |
| Nothing private had been used in the conversation by the end of the turn, or the member had agreed to it before the turn (see [Combining a case with other sources](#combining-a-case-with-other-sources)) | The message fields, the question's document scope, the usage index, the conversation's own record and the copy's `other_scopes` |

Private is everything except this case's documents, public workspaces and the web. `functions_case_reading_policy.py` lists the message fields that are known to be harmless. A field that isn't on the list keeps the turn closed, so a new kind of source is private until someone adds it.

One private source closes its own turn and every later one, because later answers can repeat it. These always count as private: an agent's answer, a workflow's message, recalled facts about the person, Microsoft 365 items and another conversation. Saved instructions don't.

A closed turn is counted where it is. The answer doesn't say why it is closed, because the reason could tell what else the person had used. The conversation's title is left out unless all of it is open. What stays closed can be read through a request that a different person approves, if that is turned on (see [CONVERSATION_CONTENT_ACCESS.md](CONVERSATION_CONTENT_ACCESS.md)). A grant that works is used first, because it covers more.

Masked text stays masked, and a withdrawn answer is not shown. A conversation that the member removed from their list can still be read.

Each read writes a `conversation_content_viewed` activity record with `basis: case_record` and the number of messages shown and turns not shown. It never holds what was said.

### Combining a case with other sources

A member can use a case together with their own documents, another group or another legal workspace. They can say, before sending, that the Owner and Admins may read what the conversation takes from there. The server stores that answer with who gave it, when, which cases it is for and which workspaces it names. An answer is only ever added, never changed, and giving the same answer again keeps the time of the first one.

A turn that used something private opens only when an answer from the person whose conversation it is

- was given before the turn began
- is for this case
- names every workspace that had been used by the end of the turn, including what was used before the case

The message is never refused for lack of an answer. The turn is kept in the record and stays closed, so a page that didn't ask opens nothing. An answer given later opens the turns after it, not the ones before.

| Used in the turn | What the answer has to name |
| --- | --- |
| The member's own documents | Their personal workspace |
| Another group, or another case | That group. Agreeing to two cases covers each for the other |
| A search of all documents | That everything was searched, and every workspace the answer drew on. A workspace the member joined later was not part of the question |
| A personal document that someone else shared with them | Nothing covers it, because it isn't theirs to agree to |
| Anything that can't be traced to a workspace | Nothing covers it |

A shared conversation is never opened by an answer, because the other people in it were not asked.

A later refusal takes back the workspaces it names, for the turns after it. What was already open stays open.

The Owner and Admins read the text of the turn. Documents from the other sources are not named and can't be opened.

**In chat.** `caseSources.ts` works out what the next message combines from its chosen sources and from what the conversation has used. When that is a case and something else, **Send** opens a dialog that names both. The message waits until the member chooses:

| Choice | What happens |
| --- | --- |
| **Agree and send** | The answer is stored, then the message is sent. If it can't be stored, the dialog says so and nothing is sent |
| **Send without agreeing** | The refusal is stored, so the same combination isn't asked again, and the message is sent. If it can't be stored, the message is sent all the same, because nothing opens without an answer |
| **Go back**, Escape or closing it | Nothing is sent or stored, and the message stays in the box |

An answer belongs to a conversation, so a new chat's conversation is created before its first message, as an upload does. If the member opens another chat while the answer is being stored, nothing is sent.

The question is asked again when a source is added, and for a search of everything when the member can use a workspace they couldn't use before. It isn't asked in a shared conversation, with an agent, with a saved result or when the message refers to another conversation, because agreeing opens nothing there.

After a refusal, the line above the message box says that reading the conversation from that point on needs approval.

### API

| Route | Change |
| --- | --- |
| `GET /api/v2/bootstrap` | A group in `scope.groups` has `keeps_case_record: true` when it keeps records |
| `GET /api/v2/bootstrap` | The same group has `case_team_reads: true` while its Owner and Admins can read the record |
| `GET /api/v2/workspaces/group/<group_id>` | `workspace.keeps_case_record`, `workspace.case_team_reads`, and `sections.conversations` while the record can be read |
| `GET /api/workspaces/group/<group_id>/conversation-access/conversations/<conversation_id>` | Without a grant, the open turns of the case record. `access.basis` is `case_record`, and `{"closed_turns": n}` stands where turns are closed |
| `GET /api/workspaces/group/<group_id>/conversation-usage` | Open to the Owner and Admins while the record can be read. With the group conversation list off, it has no titles or counts of other workspaces, and `titles_shown` is `false` |
| `GET /api/conversations/<conversation_id>/case-sources` | The caller's own answers in their own conversation, oldest first. `search_all` is true while the answer still covers everything the caller can use |
| `POST /api/conversations/<conversation_id>/case-sources` | Stores `agreed`, `case_ids`, `sources` and `search_all`. Refused for a conversation that isn't the caller's alone, a workspace they can't use, or a case whose record can't be read. With `search_all`, a case only has to be one they belong to, because its agreement may still be waiting for them |
| The conversation deletes | Allowed in the case above |

### Configuration

`enable_legal_case_records`, off by default. Turning it on needs `enable_legal_workspaces`. While it is off, a chat turn does no extra reads.

`enable_legal_case_conversation_reading`, off by default. Turning it on needs `enable_legal_case_records`. Nothing opens until members accept the agreement again, because its text now says that the Owner and Admins can read.

Turning it off stops copying and keeps the records. Conversations that used a legal workspace then can't be removed, as before.

### Files

- `functions_case_record_policy.py`: which groups keep a record, where it starts, and what a message holds itself
- `functions_case_records.py`: the copy, the end of a turn, the check before a delete, what a package reads, and the background pass
- `functions_case_reading_policy.py`: which turns open. `conversation_opens` alone decides about conversations that began earlier
- `functions_case_reading.py`: what a reader gets, from the copy only
- `functions_case_sources.py`, `route_backend_case_sources.py`: what a member answers before combining a case with other sources
- `functions_conversation_access.py`: who gets in, by grant or by running the legal workspace
- `functions_legal_hold.py`: `assert_conversation_removable`
- `functions_workspace_archive.py`: the case record in an archive package
- `functions_workspace_conversation_usage.py`, `functions_orchestration_execution.py`, `functions_workflow_runner.py`, `app.py`, `background_tasks.py`: where it runs
- `application/v2_ui/src/lib/caseRecord.ts`, `components/chat/CaseRecordNotice.tsx`: the line in chat
- `application/v2_ui/src/lib/caseSources.ts`, `components/chat/useCaseSources.tsx`, `components/chat/CaseSourcesDialog.tsx`: the question before a case is combined with other sources
- `application/v2_ui/src/components/workspace/CaseConversations.tsx`, `ConversationTranscript.tsx`, `ClosedTurns.tsx`: the list and reader

## Usage

1. Turn on legal workspaces, then **Keep case conversations with the legal workspace** in Admin Settings.
2. While a message would use a workspace that keeps records, and in a conversation that already has, a line above the message box says so. It can't be dismissed.
3. A member deletes a conversation as usual.
4. To let the Owner and Admins read, also turn on **Owner and Admins can read case conversations**. Members accept the agreement again, and the line in chat says who can read.
5. A member who sends a message that uses the case and another source chooses whether the Owner and Admins can read it.
6. The Owner or an Admin opens **Conversations** in the workspace and chooses one. On a wide screen it opens beside the list. Nothing opens by itself, because each one opened is recorded.

## Testing and validation

- `functional_tests/test_case_records.py`: who keeps a record, where it starts, changes, simultaneous and failed copies, and every module that opens the container
- `functional_tests/test_case_reading.py`: each condition, shared conversations, a live message that differs from the copy, unknown sources, and the record of each read
- `functional_tests/test_case_sources.py`: which answers open a turn, what no answer covers, and who can store one
- `functional_tests/test_v2_case_sources_logic.mjs`: when the question is asked, which answers settle it, and what it names
- `ui_tests/test_v2_case_sources_question.py`: the dialog, what is stored before what is sent, and leaving the chat, light and dark, desktop and phone
- `ui_tests/test_v2_case_conversations.py`: the list and reader, light and dark, desktop and phone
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
- A conversation that began before someone in it accepted the agreement stays closed as a whole, also for what is written later.
- The list shows how many turns a conversation has, not how many open. Working that out would mean reading every record.
- One message that is too large to copy keeps its whole conversation closed.
- A member can't change an answer for the same sources in the same conversation. A new conversation asks again.
- A member who agrees may still have closed turns after an agent, a workflow, Microsoft 365 or another conversation was used, because no answer covers those.
- In a conversation that is locked to the case alone, a message that searches everything stays closed. The stored message doesn't say that the search was limited.
- The server-rendered pages don't show the line in chat or ask the question. Mixed turns sent there stay closed.
