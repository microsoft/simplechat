# Conversation Content Access

## Overview

In a group workspace, an Owner or Admin can be given approved access to read a conversation that used the group's documents. Access needs two people: the one who reads, and a different one who approved. It is read-only, ends by itself, can be revoked, and every conversation opened is recorded.

This version has the access record, the check, the read API and the screen that shows a conversation. Asking for access and approving it are not part of it yet, so nobody can be given access.

**Version implemented: 1.0.357**

**Dependencies:** the workspace conversation usage index ([WORKSPACE_CONVERSATION_USAGE_INDEX.md](WORKSPACE_CONVERSATION_USAGE_INDEX.md)) with the group conversation list turned on, Azure Cosmos DB.

## Technical specifications

### The check

`resolve_conversation_content_access` decides every read. It reads each condition again every time, so a change counts from the next read.

| Condition | When it isn't met |
| --- | --- |
| The workspace is a group, and all three settings are on | 404 |
| The reader is the group's Owner or an Admin now | 403 |
| The usage index lists the conversation for the group | 404 |
| The reader has an active grant that covers the conversation, approved by someone else, that has not ended | 403 |
| The conversation has not been deleted | 410 |
| Every check could be completed | 503 |

The functions that let someone send in, edit, delete, fork, export or join a conversation don't know about grants. A test lists the modules that may use them.

### The grant

Grants are kept in the `conversation_access_grants` container, partitioned by workspace. A grant holds the reader, the approver, the approval it came from, the reason, a case number, what it covers and its dates.

- It covers up to 200 chosen conversations, or every conversation listed for the group up to a set time.
- It ends on its own date, or sooner if **Longest access (days)** is lowered.
- One approval creates one grant.
- When a reader who is no longer an Owner or Admin tries to use a grant, it ends for good.
- Grants are kept after they end, as a record.

### What a reader sees

| Content | Shown |
| --- | --- |
| Messages | The text, who wrote it and when |
| Masked text | Not shown. A **masked** label stands where the text was, and a message that is hidden in full keeps its place |
| Attached files and images | The name of an upload. Never the content |
| Citations to the group's documents | Title, file name and place in the file |
| Citations to documents from other workspaces | "A document from another workspace", in the citation list and in the answer's citation markers |
| Web citations | Title and link |
| Tool calls | The tool's name and whether it worked. Not what was sent or returned |
| Microsoft 365 citations | "A Microsoft 365 item" |
| Deleted messages, replaced attempts, reasoning steps | Not shown |

An answer's own words are shown as they are, so they can describe a document from another workspace. Set **What approved readers see** to *Only turns that used this group's documents* to leave out turns with no citation to the group's documents. The number left out is shown.

A conversation longer than 5,000 messages is cut, and the response says so.

### The screen

In a group's **Conversations** list, **Read** appears on each conversation the person has access to, with the date the access ends. It opens the conversation in the page, in place of the list. Control Center and personal and public workspaces never offer it.

- Messages are laid out like the chat. The title and the time left stay in view while they scroll, and the time left changes color on the last day.
- **Your access** beside the messages shows when the access ends, whose conversation it is, the reason, the case number, who approved it, and how much is not shown. On a narrow page or a phone it is above the messages, and **Show details** opens the rest.
- **Back to conversations** and the browser's Back button return to the list as it was. The list is not read again.
- The screen keeps its own copy of the conversation and does not use the chat page's state, so nothing that acts on an open chat can act on it.
- Charts and diagrams have no Edit or download. Image proposals can't be approved. Checklists can't be ticked.
- Images in an answer are named and clips stay links. Neither is loaded, so opening a conversation sends nothing to other sites.
- Citations in the text don't open. The sources under an answer link to the group's documents.
- Opening a conversation reads it once, so it is recorded once. When the access ends, the conversation is removed from the screen.

While the setting is on, the notice on the group's page and in chat says that an owner or admin can read a conversation only if a different person approves, and for a limited time.

### API

| Route | Returns |
| --- | --- |
| `GET /api/workspaces/group/<group_id>/conversation-access/grants` | The caller's own grants in the group that still work |
| `GET /api/workspaces/group/<group_id>/conversation-access/conversations/<conversation_id>` | One conversation |

There are no other methods. Responses are not cached.

### Records

| Activity type | Written when |
| --- | --- |
| `conversation_content_viewed` | A conversation is read. If this can't be saved, the conversation is not returned |
| `conversation_access_granted` | A grant is created |
| `conversation_access_revoked` | A grant is revoked |
| `conversation_access_ended` | A grant ends because the reader no longer runs the group |

They appear in Control Center's Activity Logs with the people, the conversation and the case number, never message text. They are not in the group's own Activity section, because the person whose conversation was read can be one of the group's Admins.

### Configuration

| Setting | Default |
| --- | --- |
| `enable_workspace_conversation_access_requests` | Off. Needs `enable_group_workspace_conversation_visibility` |
| `conversation_access_max_days` | 30, from 1 to 365 |
| `conversation_access_content_scope` | `whole`, or `workspace_turns` |

Turning the first setting off stops all reading at once. Grants keep running and work again if it is turned back on before they end.

### Files

- `functions_conversation_access.py`: the grant, its dates and the check
- `functions_conversation_access_view.py`: what a reader sees
- `route_backend_conversation_access.py`: the API
- `v2_ui/src/lib/conversationAccess.ts`, `v2_ui/src/components/workspace/GrantedConversationViewer.tsx`: the screen
- `v2_ui/src/components/chat/readOnlyMessage.ts`: tells charts, diagrams and other message parts that they can only be read

## Testing and validation

- `functional_tests/test_conversation_access_check.py`: each condition, ending, revoking and creating a grant
- `functional_tests/test_conversation_access_view.py`: what is shown and what is not
- `functional_tests/test_conversation_access_routes.py`: recording, refusals, and that nothing else uses a grant
- `functional_tests/test_v2_conversation_access_logic.mjs`: where reading is offered, how long is left and what the notices say
- `ui_tests/test_v2_conversation_access_viewer.py`: the screen, including that it edits, downloads and loads nothing

### Limitations

- Public and personal workspaces list conversations but never show their content.
- A reader who loses the role and gets it back without trying to read in between keeps the grant until it ends.
- A grant doesn't stop a conversation from being deleted. Place a [legal hold](LEGAL_HOLD.md) for that.
- The archived copy of a deleted conversation can't be read through a grant.
- A personal conversation that is shared later needs a new approval.
