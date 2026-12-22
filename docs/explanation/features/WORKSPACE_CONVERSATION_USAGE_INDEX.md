# Workspace Conversation Usage Index

**Version implemented:** 1.0.339

## Overview

Records, for each workspace, which conversations used its documents: who, when, the conversation title and which documents. It never stores message text. Teams that use a group workspace as a case or investigation repository need this list for audit and retention, and later features (a Conversations tab, legal hold, workspace archive) read it.

This version adds the index, the settings and the read APIs. There is no page for it yet, and conversations from before the index was turned on are not listed.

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

An item outlives its conversation. Deleting a conversation sets `conversation_state` to `archived`, `deleted` or `retention_deleted`.

### API

| Route | Who can read it |
| --- | --- |
| `GET /api/workspaces/<scope_type>/<scope_id>/conversation-usage` | Personal: that person. Group and public: Owner and Admins |
| `GET /api/v2/control-center/workspaces/<scope_type>/<scope_id>/conversation-usage` | Control Center administrators |

`scope_type` is `personal`, `group` or `public`. Filters: `page`, `page_size` (up to 100), `user_id`, `document_id`, `state`, `search` (title), `date_from` and `date_to` (`YYYY-MM-DD`, UTC). If a conversation also used other workspaces, only their number is returned.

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
- `route_backend_workspace_conversation_usage.py`: the two routes
- `functions_search.py`, `functions_search_service.py`: report the documents they return
- `functions_orchestration_executor.py`, `functions_workflow_runner.py`: open a scope for each run
- `route_backend_conversations.py`, `functions_retention_policy.py`, `functions_collaboration.py`: change the state when a conversation is deleted

## Usage

1. Tell people that workspace owners will be able to see that their conversations used a workspace.
2. Turn on **Record which conversations use workspace documents**.
3. Turn on the list for the kinds of workspace that need it.

## Testing and validation

- `functional_tests/test_workspace_conversation_usage_index.py`: collecting, sharing, nested runs, concurrent writers, failures, deletion and listing
- `functional_tests/test_workspace_conversation_usage_call_sites.py`: fails when a new search, read or delete path is added without a decision about the index
- `functional_tests/test_workspace_conversation_usage_routes.py`: roles, settings and filters

### Known limitations

- Conversations from before the index was turned on are not listed.
- Conversations deleted while the index is off keep their last recorded state.
- Turning the index on adds a few Cosmos DB requests to each turn that uses workspace documents. The cost has not been measured on a deployment yet.
