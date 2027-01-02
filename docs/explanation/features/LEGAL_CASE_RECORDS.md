# Legal Case Records

## Overview

A legal workspace can keep its own copy of the conversations that use its documents: the case record. A member can then remove such a conversation from their own list, and the workspace still has it.

The copy alone changes who can delete, not who can read. A second setting lets the workspace's Owner and Admins read the copy (see [Reading](#reading)). An archive package of the workspace includes it.

**Version implemented: 1.0.425** (the copy), **1.0.461** (removing a conversation and the copy in an archive package), **1.0.479** (reading), **1.0.484** (asking before a case is combined with other sources), **1.0.492** (the search index, and searches of all documents in a conversation locked to the case), **1.0.494** (the same for messages that Orchestrate plans), **1.0.502** (searching from chat and Orchestrate, on the server)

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
| A search of all documents, held to groups by the conversation's lock | Each of those groups. For the case alone, nothing has to be named |
| Any other search of all documents | That everything was searched, and every workspace the answer drew on. A workspace the member joined later was not part of the question |
| A personal document that someone else shared with them | Nothing covers it, because it isn't theirs to agree to |
| Anything that can't be traced to a workspace | Nothing covers it |

A conversation can be locked to the workspaces it uses. Chat applies the lock before it saves a question, and saves what was left as `document_scope` and `active_group_ids` beside the selection. The reading rule uses those two fields, so locking or unlocking the conversation later changes nothing about earlier turns. They count only when they name groups and nothing else, because a mix of kinds is saved as "all". These don't have them, so a search of all documents stays closed there unless the member agreed to one:

- a retried or edited question, unless it was planned and named its workspaces
- a planned turn that continues with the sources of such a question, because it searches them again and the lock may have changed
- a planned turn sent before version 1.0.494
- a shared conversation

**Planned messages name the workspaces.** In a locked conversation, a message sent with Orchestrate names the workspaces the conversation is locked to instead of asking for everything (`lockedSources` in `scopeLock.ts`). The rule then reads them as it reads sources a person chose: the case alone or with a public workspace opens, and the case with another source needs the member's answer. This applies to every locked conversation, also one without a legal workspace, and it searches the same documents as before.

The page sends `sources_from_lock` with those names. The server checks each name against the lock and the member's access. One that can't be used is left out, as it is from a search of everything. A source that the member picked is still refused, so they learn why. A later message that continues with these sources, and a message that is tried again, stay within what was named, also after the conversation is unlocked.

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

It also says so when a message searches all documents and nothing stored will show that it was held to the case: “Once you search all documents” before such a message, and “You searched all documents” after one. No question is asked in that case. The page works this out for the next message. For earlier ones the server applies the reading rule to the stored questions, and the page asks it again after each turn.

### Searching

`enable_case_conversation_search`, off by default, builds the search index and allows searching it. Chat requests and Orchestrate plans can search it. The chat page has no switch for it yet, so people see no difference until that screen is added. Agents and workflows can't search it.

`search_case_conversations` takes the id of a person and needs no signed-in session, so a scheduled run can search as the person it runs for. The Owner and Admins who can read a case can search it. Every other workspace in the request is refused with a reason:

| Reason | Meaning |
| --- | --- |
| `not_available` | The workspace doesn't exist, can't be opened now, or the person isn't in it |
| `standard_workspace` | It isn't a legal workspace, so its conversations are never searched |
| `search_off` | Case records, reading or searching is turned off |
| `not_owner_or_admin` | The person is a member without the right role |
| `agreement_needed` | The person hasn't accepted the current agreement |

The index only suggests. For each suggestion the conversation's copy is brought up to date and its open turns are worked out again by the function the reader uses. An entry is returned only when it still reads exactly as it was indexed, and its text is the one just built. Losing a role, turning a setting off, a new mask or a withdrawn answer therefore counts in the next search, even while the index is behind.

An index entry is a piece of one open turn, without its masked passages. Closed turns and the conversation's title are never in it. The index lets nobody read its text back: a query returns only ids and versions. `coverage` says how many conversations the index doesn't have in full yet. `incomplete` says that a conversation couldn't be checked and was left out. A result that was left out because it is no longer open is not mentioned, since that could tell the person what the hidden text says.

#### Asking in chat

A chat request names the workspaces in `case_conversation_search.group_ids`, up to five. `POST /api/chat/stream` and the Orchestrate plan route accept it. The other chat, document action and analysis routes refuse it instead of leaving it out. It can't be combined with an agent, an image, a document action or a saved result.

1. Who may search is checked first, so a refusal comes before anything is saved.
2. The question is saved with the workspaces it names. Only then is anything searched.
3. The passages go to the model as quoted source data with a citation id each. The model is told to say so when nothing was found.
4. The answer is saved with `case_conversation_citations`: the workspace, the conversation, the message, who asked and when. It never holds the passage or the conversation's title.

A search that fails, or that can't search any of the workspaces, ends the turn with a saved reply that says why. Chat doesn't answer without it.

A source is opened by reading its conversation through the case reader, with every check of that moment. Someone who has lost the role keeps the answer in their own chat and can't open its sources.

**In Orchestrate** the search is a step, `case_conversation_search`. A plan is offered it only when the person named workspaces, and the plan can't choose others. Only the step that writes the answer may read what was found, so a plan can't put it in a file or give it to an agent or an action. The saved step holds the words searched and the citations. After a restart or a retry it searches again.

#### Who can read the answer

The chat stays with the person who asked:

- Only a chat that is theirs alone can search. A shared conversation can't. What the chat was about doesn't matter, so one that began with a public workspace can search too.
- From the question on, the chat can't be shared (`case_answers_stay`), and another chat, a handoff or a workflow can't read it.
- Later answers in the chat carry a note of the cases, so deleting the first question and answer changes nothing.
- No memory is made or suggested in it, and feedback sent to admins keeps none of its text.

The chat becomes part of the record of each case it searched, and that case's Owner and Admins can read it there. When an answer drew on two cases, or on a case and something else, the rule for [combining a case with other sources](#combining-a-case-with-other-sources) applies to each. Someone who was approved to read the chat for another workspace sees no answer from the first search on.

An answer that searched, and every later answer in that chat, is left out of the index. Otherwise a search would find its own earlier answers.

#### The index

`simplechat-case-conversations-index` is an Azure AI Search index of its own, so a search of documents can't reach a conversation. It is searched by words and by meaning. It doesn't use semantic ranking, because that needs text that can be read back.

- **Creation.** It is created when an admin turns the setting on. If that fails, the setting isn't saved. The Bicep deployment creates it too, for the default embedding model. An empty index of another size is replaced when the setting is turned on.
- **Filling.** A background pass runs every five minutes and indexes conversations that were used. It checks the others once a day, for text that was masked or withdrawn since. Existing conversations are added the same way. A new turn can be searched after the next pass or two.
- **Deleted or emptied.** The first pass that fills an index puts a marker in it. Notes about an index with another marker don't count, so a new index is filled again by itself.
- **Backups.** The index isn't in a Data Management backup or migration. The case records are, and the target fills its own index from them.
- **Another embedding model.** This index has to be empty too before the model can be changed. Turn the setting off first, or the next pass fills it again. Then delete the index, change the model and turn the setting on.
- **Turning it off.** Nobody can search from that moment. The index keeps what it has until someone deletes it in Azure.

A piece of a turn is up to 4,000 bytes. If the embedding model accepts less, only the start of the piece is compared by meaning, and all of it is still found by its words.

Each search writes a `case_conversations_searched` activity record for each workspace, with the words searched, the conversations found and, for a scheduled run, its id. If one can't be saved, nothing is returned.

### API

| Route | Change |
| --- | --- |
| `GET /api/v2/bootstrap` | A group in `scope.groups` has `keeps_case_record: true` when it keeps records |
| `GET /api/v2/bootstrap` | The same group has `case_team_reads: true` while its Owner and Admins can read the record |
| `GET /api/v2/bootstrap` | The same group has `can_search_conversations: true` when the caller is its Owner or an Admin and its conversations can be searched. The agreement is checked when they search |
| `POST /api/chat/stream`, `POST /api/v2/orchestration/plan` | Accept `case_conversation_search: {"group_ids": [...]}` |
| `GET /api/v2/workspaces/group/<group_id>` | `workspace.keeps_case_record`, `workspace.case_team_reads`, and `sections.conversations` while the record can be read |
| `GET /api/workspaces/group/<group_id>/conversation-access/conversations/<conversation_id>` | Without a grant, the open turns of the case record. `access.basis` is `case_record`, and `{"closed_turns": n}` stands where turns are closed |
| `GET /api/workspaces/group/<group_id>/conversation-usage` | Open to the Owner and Admins while the record can be read. With the group conversation list off, it has no titles or counts of other workspaces, and `titles_shown` is `false` |
| `GET /api/conversations/<conversation_id>/case-sources` | The caller's own answers in their own conversation, oldest first. An answer's `search_all` is true while it still covers everything the caller can use. The response's `search_all` says whether a message searched everything without proof of what that was (`used`), and which cases may read that (`agreed_case_ids`) |
| `POST /api/conversations/<conversation_id>/case-sources` | Stores `agreed`, `case_ids`, `sources` and `search_all`. Refused for a conversation that isn't the caller's alone, a workspace they can't use, or a case whose record can't be read. With `search_all`, a case only has to be one they belong to, because its agreement may still be waiting for them |
| The conversation deletes | Allowed in the case above |

### Configuration

`enable_legal_case_records`, off by default. Turning it on needs `enable_legal_workspaces`. While it is off, a chat turn does no extra reads.

`enable_legal_case_conversation_reading`, off by default. Turning it on needs `enable_legal_case_records`. Nothing opens until members accept the agreement again, because its text now says that the Owner and Admins can read.

`enable_case_conversation_search`, off by default. Turning it on needs `enable_legal_case_conversation_reading`, Azure AI Search and an embedding model. With managed identity, SimpleChat needs Search Service Contributor to create the index and Search Index Data Contributor to fill it.

Turning off `enable_legal_case_records` stops copying and keeps the records. Conversations that used a legal workspace then can't be removed, as before.

### Files

- `functions_case_record_policy.py`: which groups keep a record, where it starts, and what a message holds itself
- `functions_case_records.py`: the copy, the end of a turn, the check before a delete, what a package reads, and the background pass
- `functions_case_reading_policy.py`: which turns open. `conversation_opens` alone decides about conversations that began earlier
- `functions_case_reading.py`: what a reader gets, from the copy only
- `functions_case_sources.py`, `route_backend_case_sources.py`: what a member answers before combining a case with other sources
- `functions_case_search_entries.py`: what of a conversation can be found, and which of it the index was given
- `functions_case_conversation_search.py`: the only way to search
- `functions_case_answer_policy.py`: what a chat that searched says about itself, and where it can't be used
- `functions_case_chat_search.py`: a search for one question in chat, and what is saved with its answer
- `functions_orchestration_conversation_searches.py`: the same search as a step of a plan, shared with [searching your own conversations](OWN_CONVERSATION_SEARCH.md)
- `functions_conversation_search_text.py`, `functions_conversation_search_index.py`: the parts both searches share
- `functions_case_search_index.py`, `static/json/ai_search-index-case-conversations.json`: the index and the background pass that fills it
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
- `functional_tests/test_locked_chat_planned_sources.py`: what a planned message in a locked conversation saves and searches, a name outside the lock, and later messages
- `functional_tests/test_v2_case_sources_logic.mjs`: when the question is asked, which answers settle it, and what it names
- `ui_tests/test_v2_case_sources_question.py`: the dialog, what is stored before what is sent, and leaving the chat, light and dark, desktop and phone
- `functional_tests/test_case_conversation_search.py`: who can search, an index that is behind or wrong, what the index is given, and the record of each search
- `functional_tests/test_case_chat_search.py`: a question in chat, what is saved, where the chat is refused, and who can read the answer
- `functional_tests/test_orchestration_case_conversations.py`: when a plan is offered the search, what may read it, what is saved, and a restart
- `functional_tests/test_case_search_index.py`: creating the index, its filters and write lock, filling it, and the copies of its definition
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
- In a conversation that is locked to the case, a search of all documents that is retried or edited in regular chat stays closed, because what it was held to isn't stored. The same goes for a regular message in a conversation that is locked to the case and a public workspace.
- A planned message that is sent before the page has loaded the conversation's lock asks for everything. The server still holds it to the lock, but the message stays closed.
- The server-rendered pages don't show the line in chat or ask the question. Mixed turns sent there stay closed.
- The person who asked can still export or copy their own chat, publish a file from it, or use an agent in it later, which reads the chat's history. That is their own act, as it is with documents.
- Masked or withdrawn text can stay in the index for about a day. A search never returns it.
