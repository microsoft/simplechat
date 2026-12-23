# Workspace Conversation Usage Index

**Version implemented:** 1.0.339. Past conversations added in 1.0.354. Conversations section, export and notices added in 1.0.356

## Overview

Records, for each workspace, which conversations used its documents: who, when, the conversation title and which documents. It never stores message text. Teams that use a group workspace as a case or investigation repository need this list for audit and retention, and later features (legal hold, workspace archive) read it.

The new interface shows the list in a **Conversations** section. The classic interface does not have it.

**Dependencies:** Azure Cosmos DB, workspace search.

## Technical specifications

### Architecture

Documents are retrieved through two layers, `hybrid_search()` and the document reads in `functions_search_service.py`. Both report the documents they return to `functions_workspace_conversation_usage.py`, which collects them in memory and writes once when the turn ends.

| Where the turn runs | How its conversation is known | When it is written |
| --- | --- | --- |
| Chat, document actions, agents | `g.conversation_id` | When the Flask app context closes |
| Orchestration run | `workspace_usage_scope` in the executor | When the run ends |
| Workflow run | `workspace_usage_scope` in the workflow runner | When the run ends |

- The planner's candidate search is not use. A step that reads a document is.
- A workflow started from an orchestrated chat is recorded for the workflow's conversation and for the chat.
- A shared conversation is listed as itself, not as the hidden conversation its AI turns run in.
- A workflow run without a conversation is recorded under its run ID.
- A failed write is logged with `[WORKSPACE_CONVERSATION_USAGE]` and never fails the turn.

### Shared documents

A document shared into another workspace is recorded for both: the workspace that owns it (`relation: owner`) and the one it was reached through (`relation: shared`).

### Storage

Container `workspace_conversation_usage`, partition key `/scope_key` (for example `group:<group id>`), one item per workspace and conversation. Writes use an ETag guard, because parallel runs can record for one conversation at once. An item lists the 500 most recently used documents and counts all of them. The container is part of Data Management backups.

`first_used_at` is when the first document was retrieved, inside the turn (from 1.0.402; before that, when the turn ended).

An item outlives its conversation. Deleting a conversation sets `conversation_state` to `archived`, `deleted` or `retention_deleted`.

### Past conversations

When the index is turned on, a background task adds conversations from before that (`functions_workspace_conversation_usage_backfill.py`, 1.0.354). It reads these in turn:

| Source | Listed as |
| --- | --- |
| Personal, group and shared conversations | `active` |
| Archived copies | `archived` |
| Deletion entries in the activity log | `archived`, `deleted` or `retention_deleted` |

- **Evidence:** only a conversation's saved document tags and source references count. Its context and its lock do not, because a group agent puts its group there without reading any of the group's documents.
- **What an added entry shows:** `backfilled: true`, no turn counts, and the conversation's own dates. For a conversation the recorder already listed, only missing documents are added.
- **Pages:** the task reads 100 records at a time and saves its place, so a restart carries on. One instance runs it at a time.
- **Daily pass:** 24 hours after a pass finishes, the next one reads only what changed since that pass started. It adds use that was not recorded, updates renamed titles, and marks conversations deleted while the index was off.
- **Failures:** a record that cannot be added is counted, logged with `[WORKSPACE_CONVERSATION_USAGE]` and skipped.

### API

| Route | Who can read it |
| --- | --- |
| `GET /api/workspaces/<scope_type>/<scope_id>/conversation-usage` | Personal: that person. Group and public: Owner and Admins |
| `GET /api/v2/control-center/workspaces/<scope_type>/<scope_id>/conversation-usage` | Control Center administrators |
| `GET /api/v2/admin/conversation-usage/backfill` | Admins: progress and counts per source |
| `POST /api/v2/admin/conversation-usage/backfill` | Admins: read all history again |

Both lists have an `/export.csv` beside them with the same access and filters, without the paging.

`scope_type` is `personal`, `group` or `public`. Filters: `page`, `page_size` (up to 100), `user_id`, `document_id`, `state`, `search` (title), `date_from` and `date_to` (`YYYY-MM-DD`, UTC). If a conversation also used other workspaces, only their number is returned.

### Conversations section

| Where | Who sees it |
| --- | --- |
| Personal workspace > Manage > Conversations | That person |
| Group workspace > Manage > Conversations | Owner and Admins, in every group status |
| Public workspace > Manage > Conversations | Owner and Admins, in every workspace status |
| Control Center > Groups or Public Workspaces > details > Conversations | Control Center administrators, once the index is on |

The server reports the section only while its list is turned on, so nothing about it shows until then. Filters apply when they are submitted, so one search is one activity record.

### Export

One row per conversation, newest use first, up to 10,000. The last row says so when the export stopped at that limit or could not finish. Cells that a spreadsheet would run as a formula are written as text.

### Access records

Every view and export is written to the activity log as `conversation_list_viewed` or `conversation_list_exported`, with the reader, the workspace, the filters and whether it was opened from Control Center. The record is written first. If it can't be saved, the request is refused with a 503. The workspace's own Activity section shows these too; one made by an administrator from outside the workspace is shown as **System**.

### Notices

While a list is on, the shared workspace's overview says that its owner and admins can list conversations. In chat, a notice above the message box names who can list the conversation when documents are in scope. It can be dismissed for the browser session.

### Configuration

Admin Settings > Data Lifecycle > Archiving > Conversation Archiving in the new interface, all off by default. The classic page does not show them:

| Setting | Effect |
| --- | --- |
| `enable_workspace_conversation_usage_index` | Records use. Control Center administrators can read it |
| `enable_personal_workspace_conversation_visibility` | People can list conversations for their personal workspace |
| `enable_group_workspace_conversation_visibility` | Group Owners and Admins can list conversations |
| `enable_public_workspace_conversation_visibility` | Public workspace Owners and Admins can list conversations |

### File structure

- `functions_workspace_conversation_usage.py`: collecting, writing, state changes and listing
- `functions_workspace_conversation_usage_backfill.py`: past conversations and the daily pass
- `background_tasks.py`: runs the backfill
- `route_backend_workspace_conversation_usage.py`: the routes
- `v2_ui/src/components/workspace/ConversationUsageList.tsx`, `ConversationUsageNotice.tsx`: the list and the notices
- `v2_ui/src/components/admin/ConversationUsageBackfillPanel.tsx`: progress of adding past conversations
- `functions_search.py`, `functions_search_service.py`: report the documents they return
- `functions_orchestration_executor.py`, `functions_workflow_runner.py`: open a scope for each run
- `route_backend_conversations.py`, `functions_retention_policy.py`, `functions_collaboration.py`: change the state when a conversation is deleted

## Usage

1. Turn on **Record which conversations use workspace documents**.
2. Follow **Past conversations** below it until its status is completed.
3. Turn on the list for the kinds of workspace that need it. People see the notices from then on.

## Testing and validation

- `functional_tests/test_workspace_conversation_usage_index.py`: collecting, sharing, nested runs, concurrent writers, failures, deletion and listing
- `functional_tests/test_workspace_conversation_usage_call_sites.py`: fails when a new search, read or delete path is added without a decision about the index
- `functional_tests/test_workspace_conversation_usage_backfill.py`: sources, evidence, restarts, repeats and the daily pass
- `functional_tests/test_workspace_conversation_usage_routes.py`: roles, settings, filters, exports and access records
- `functional_tests/test_v2_conversation_usage_logic.mjs`: routes, links and notices in the interface
- `ui_tests/test_v2_conversation_usage.py`: the section, Control Center tab and notices in a browser

### Known limitations

- A past conversation is listed only if it saved document tags or source references. Older conversations without them are not found.
- A past conversation that used a shared document is listed for the workspace saved with the document. The workspace it was reached through was not saved.
- A conversation deleted before the index was turned on is found only while its activity log entry or archived copy is kept.
- Turning the index on adds a few Cosmos DB requests to each turn that uses workspace documents. The first pass over past conversations also reads every saved conversation once. Neither cost has been measured on a deployment yet.
