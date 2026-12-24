# Document Provenance and Usage

Implemented in version: **1.0.349**. Adding older conversations: **1.0.475**.

Application version tracking: `application\single_app\config.py`.

Tracking: [#2277](https://github.com/microsoft/simplechat/issues/2277), first of four changes.

## Overview

The V2 document details pane has a **Provenance** section for every personal, group and public
document. It has three parts:

- **Origin**: where the document came from. See [Document provenance](DOCUMENT_PROVENANCE.md).
- **Used in**: the conversations that used it. Each entry shows the conversation's title, how it
  used the document and when it last did, and opens the conversation.
- **Use in a new chat**: starts a chat with the document as its source. It is the pane's **Chat**
  action.

A person sees only the conversations they can open. When a document is shared, the people it is
shared with learn nothing about the owner's conversations: no title, no count and no sign that
other entries exist.

## Dependencies

- The Cosmos DB container `document_usage`. The application creates it at startup, and the Bicep,
  ARM, Terraform and Azure CLI deployers create it too.
- Conversation access rules in `functions_collaboration_participation.py`.
- No new search index field. One admin action, described under
  [Older conversations](#older-conversations).

## Technical specifications

### Architecture

A conversation already lists the documents it used. `document_usage` is the reverse lookup, from a
document to its conversations.

```mermaid
flowchart LR
    A[Answer cites a document] -->|cited| W[functions_document_usage]
    B[Person selects a source] -->|selected| W
    C[File uploaded in chat] -->|attached| W
    W --> U[(document_usage)]
    D[Conversation or document deleted] -->|remove items| U
    U --> R[list_document_usage]
    V[Conversation records] -->|title and access, at read time| R
    R -->|only what this reader can open| P[V2 Provenance section]
```

| File | Role |
| --- | --- |
| `functions_document_usage.py` | Writes, reconciles and deletes items. |
| `functions_document_provenance.py` | `list_document_usage` resolves items for one reader. |
| `route_backend_documents.py`, `route_backend_group_documents.py`, `route_backend_public_document_reads.py` | The read routes. |
| `DocumentDetailsPane.tsx`, `documentProvenance.ts`, `documentReadAdapter.ts` | The V2 section, its rules and its readers. |

### The item

The container is partitioned by document id. There is one item for each document version and
conversation, and the item id is the conversation id.

| Field | Meaning |
| --- | --- |
| `id`, `conversation_id` | The conversation record the use was written on. |
| `document_id` | The document version that was used. |
| `conversation_kind` | `personal`, `workflow`, `collaboration_source` or `collaborative`. |
| `collaboration_conversation_id` | The shared conversation, when this record is its source. |
| `user_id`, `group_id` | The conversation's owner, and its group when it has one. |
| `document_scope` | Workspace type and id of the document, when the citation carries them. |
| `use_kinds` | One or more of `cited`, `selected`, `attached`, `shown` and `edited`. |
| `first_used_at`, `last_used_at` | Times in UTC. |
| `last_message_id` | The latest message that used the document. |
| `schema_version` | `1`. |

Items hold no conversation title, file name or message text. Titles are read when the list is
requested, so a renamed conversation shows its new name.

### When a use is recorded

| Use | Recorded when |
| --- | --- |
| `cited` | An answer that cites the document is saved, in chat, Orchestrate, a workflow or a shared conversation. |
| `selected` | A person sends a question with the document selected as a source. |
| `attached` | A file is uploaded in the chat and saved to a workspace, or the chat picks up such a file for a question. |

From **1.0.367**, a map in Documents has two more uses:

| Use | Recorded when |
| --- | --- |
| `shown` | A person selects the map as a source, so the conversation shows it. |
| `edited` | An agent creates or changes the map in the conversation. |

From **1.0.408**, a saved chart or diagram has the same two, and from **1.0.474** a saved image: `shown` when it is saved from a conversation
or selected as a source there, and `edited` when it is changed from there.

A duplicated map, chart, diagram or image also names the item it was copied from, under **Duplicated from**. See
[Workspace artifacts](WORKSPACE_ARTIFACTS.md).

- Documents that the server adds, such as an agent's assigned knowledge, are not recorded as
  selected. They are recorded as cited if the answer cites them.
- Writes run in the background after the turn's own data is prepared. A failed write is logged with
  ids only and never fails the turn.
- Deleting or retrying a message rebuilds the conversation's cited documents, and the index
  follows. A document that is no longer cited loses its `cited` use.
- Deleting a conversation or a document removes its items. If that removal fails, readers never see
  the leftover items, because an entry is shown only when its conversation can be opened.

### Older conversations

The index starts with version 1.0.349. An older conversation still lists the documents its answers
cited, so an admin can add those once.

```mermaid
stateDiagram-v2
    [*] --> Measured: Check the cost
    Measured --> Running: Add older conversations
    Running --> Stopped: Stop
    Stopped --> Running: Carry on
    Running --> Complete: every conversation read
```

- **Check the cost** counts the conversations and uses, and writes nothing to the index. It shows what the
  count cost, and estimates the run at 10 request units for each use.
- The run works in the background, one use at a time and up to 20 seconds in every pass. It saves its place
  after each page of 50 conversations, so it carries on after a stop or a restart.
- It shows the request units it really used, from the charge Cosmos DB reports.
- A use gets the time of the conversation's last activity. One that is already recorded keeps its time.
- If the database is busy, the page is tried again in a later pass. A use that can't be added for another
  reason is counted and logged with ids only.

| Route | Purpose |
| --- | --- |
| `GET /api/admin/document-usage/backfill` | The last count and the progress. Admins only. |
| `POST /api/admin/document-usage/backfill` | `action` is `measure`, `start` or `stop`. Admins only. |

The state is one item, `document_usage_backfill`, in the `settings` container. The code is in
`functions_document_usage_backfill.py` and `route_backend_document_usage_admin.py`.

### Read routes

| Route | Document access |
| --- | --- |
| `GET /api/documents/<document_id>/usage` | The caller can read the personal document. |
| `GET /api/group_documents/<document_id>/usage?group_id=<group_id>` | The caller can read it in that group. |
| `GET /api/public-workspaces/<workspace_id>/documents/<document_id>/usage` | The caller can read it in that public workspace. |

Each route checks the document first, then checks every conversation against the caller's own access:

| Conversation | Listed when |
| --- | --- |
| Personal, workflow or Orchestrate | The caller owns it. |
| Shared with invited people | The caller accepted the invitation. |
| Shared in a group | The caller holds a role in the group, the group allows chat and, for an invited-only conversation, the caller accepted the invitation. |
| Hidden, deleted or not readable | Never. |

Shared conversations need `enable_collaborative_conversations`. A shared conversation shows once,
however its uses were recorded.

The response is `{document_id, usage: [{title, href, use_kinds, last_used_at}]}`, newest first,
with the group or workspace id on those routes. Uses of every version the caller can read are
included, so a new version keeps the list. A list shows at most 50 conversations.

## Usage

1. Open a workspace in V2 and choose **Documents**.
2. Open a document's details.
3. Under **Provenance**, choose an entry in **Used in** to open that conversation, or choose
   **Use in a new chat**.

To add older conversations, an admin opens the workspace settings in V2, **Personal Workspaces**, **Older
Conversations in Used In**, and selects **Check the cost**, then **Add older conversations**.

## Testing and validation

| Test | Covers |
| --- | --- |
| `functional_tests/test_document_usage_index.py` | Item shape, write points, reconciling, cleanup, access for each kind of conversation and route guards. |
| `functional_tests/test_v2_document_provenance_logic.py` | The V2 rules and readers, run under Node. |
| `ui_tests/test_v2_document_provenance.py` | The Provenance section in the browser. |
| `functional_tests/test_document_usage_backfill.py` | Counting, running, stopping and carrying on, and the reported cost. |
| `ui_tests/test_admin_saved_item_settings.py` | The action on the V2 admin page. |

Performance: recording a use costs one point read and at most one write per document, off the
request thread. Opening a document's details adds a single-partition query for each version, and a
read for each conversation it returns.

## Known limitations

- Conversations from before this version appear after they next use the document, or after an admin adds
  older conversations. Documents that were only selected or attached back then can't be recovered.
- The cost of adding older conversations hasn't been measured on a deployment. The estimate is for small
  items and the default indexing.
- The classic interface does not show the section or the admin action.
- An entry opens the conversation. It does not scroll to the message.
