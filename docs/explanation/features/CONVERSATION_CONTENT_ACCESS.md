# Conversation Content Access

## Overview

In a group workspace, an Owner or Admin can be given approved access to read a conversation that used the group's documents. Access needs two people: the one who reads, and a different one who approved. It is read-only, ends by itself, can be revoked, and every conversation opened is recorded.

A legal workspace can also let its Owner and Admins read its own copy of some conversations without a request. See [LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md#reading). This page is about the approved access, which works there too.

An Owner or Admin asks in the group's **Conversations** list. The request is decided on the **Approvals** page.

**Version implemented: 1.0.375**

**Dependencies:** the workspace conversation usage index ([WORKSPACE_CONVERSATION_USAGE_INDEX.md](WORKSPACE_CONVERSATION_USAGE_INDEX.md)) with the group conversation list turned on, Azure Cosmos DB.

## Technical specifications

### The request

A request is an approval of type `view_workspace_conversations`. It names what it covers, a reason, an optional case number and a number of days, up to **Longest access (days)**. It gives no access.

| Rule | Detail |
| --- | --- |
| Who can ask | The group's Owner or an Admin who has accepted the group's current [workspace agreement](WORKSPACE_AGREEMENTS.md), if it asks before opening |
| What for | Up to 200 chosen conversations, or every conversation listed when the request is made. The server sets that time |
| Who can approve | A different Owner or Admin of the group, or a platform administrator, by `conversation_access_second_approver`. With `group`, a platform administrator can approve when nobody in the group can |
| Who never sees or decides it | A person whose own conversation it covers: the owner, anyone who asked in it and used the group's documents, and anyone taking part in a shared one. This holds whatever roles they have, and covers the request, its notification and the access it leads to |
| How long it waits | Three days. It is kept as a record |
| Repeats | The same person can't ask for the same conversations while a request waits |

Who runs the group is read when someone looks or decides. Two people deciding at once can't both count.

Approving creates one grant. Before that, the application checks again that the feature is on, the conversations still exist, the person who asked still runs the group, and the approver has not joined one of the conversations. If one of these fails, nothing is given, the request is marked failed and the approver sees why. If **Longest access (days)** was lowered since, the access is shortened to it.

**Telling people.** `conversation_access_notify_owner` decides whether everyone in the conversations gets a notification that an Owner or Admin was approved to read, and until when. It doesn't name the reader. With `approver_decides`, the approver has to choose **Tell them** or **Don't tell them** before approving in the new interface, and reads the exact notification. A request approved outside the new interface, where there is no choice, tells people. With `always` or `never`, one line says so instead. When the only person in the conversations is the one asking, there is nobody to tell.

**Ending access.** The reader, the approver, the group's Owner and Admins, and platform administrators can end it. It works while the feature is off, and without accepting the group's agreement. A changed agreement pauses reading until the reader accepts it, and the grant keeps running.

**The screens.** Each conversation in the group's list says what the person can do with it: **Ask to read**, **Waiting for approval** with a link to their request, **Read** with the time left, or why it can't be read. **Ask to read** puts it in **Your request**, beside the list or below it where there is no room. Another person's waiting request is listed there too, and doesn't stop someone from asking for the same conversation. **Who can read** lists the access given, with its reason and approver.

The approval's page says who wants to read how many conversations and why, until when access would last if approved now, and what the reader can and can't do.

### The check

`resolve_conversation_content_access` decides every read. It reads each condition again every time, so a change counts from the next read.

| Condition | When it isn't met |
| --- | --- |
| The workspace is a group, and all three settings are on | 404 |
| The reader is the group's Owner or an Admin now | 403 |
| The reader has accepted the group's current agreement, if it asks before opening | 403 `workspace_agreement_required` |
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
| Answers made from the person's other conversations, and later answers there | "This message is not available." Those conversations weren't part of the approval |
| Deleted messages, replaced attempts, reasoning steps | Not shown |

An answer's own words are shown as they are, so they can describe a document from another workspace. Set **What approved readers see** to *Only turns that used this group's documents* to leave out turns with no citation to the group's documents. The number left out is shown.

A conversation longer than 5,000 messages is cut, and the response says so.

### The screen

In a group's **Conversations** list, **Read** appears on each conversation the person has access to, with the time left. It opens the conversation in the page, in place of the list. Control Center and personal and public workspaces never offer it.

- Messages are laid out like the chat. The title and the time left stay in view while they scroll, and the time left changes color on the last day.
- **Your access** beside the messages shows when the access ends, whose conversation it is, the reason, the case number, who approved it, and how much is not shown. On a narrow page or a phone it is above the messages, and **Show details** opens the rest. The reader can end their access there.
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
| `GET /api/workspaces/group/<group_id>/conversation-access` | What can be asked for, the requests that wait with the conversations each covers, and the newest 100 grants, for the group's Owner and Admins |
| `POST /api/workspaces/group/<group_id>/conversation-access/requests` | The new request. Body: `coverage`, `justification`, `case_number`, `days` |
| `POST /api/workspaces/group/<group_id>/conversation-access/grants/<grant_id>/end` | The ended grant |

A request is decided with `POST /api/approvals/<id>/approve` or `/deny`. `approve` takes `notify_owner`. `GET /api/approvals/<id>` adds `conversation_access` with the notification rule, the grant and, while the request waits, `if_approved`: how long access would last if approved now and the notification people would get.

No route changes a conversation. Responses of the routes above are not cached.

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
| `conversation_access_second_approver` | `either`, `group` or `platform` |
| `conversation_access_notify_owner` | `approver_decides`, `always` or `never` |

Turning the first setting off stops all reading at once. Grants keep running and work again if it is turned back on before they end.

### Files

- `functions_conversation_access.py`: the grant, its dates and the check
- `functions_conversation_access_view.py`: what a reader sees
- `route_backend_conversation_access.py`: the read API
- `functions_conversation_access_review.py`: who may see and decide a request, including the rule that hides it from the person it is about
- `functions_conversation_access_requests.py`, `route_backend_conversation_access_requests.py`: asking, carrying out an approval and ending access
- `v2_ui/src/components/workspace/ConversationAccessPanel.tsx`, `v2_ui/src/components/approvals/ConversationAccessDetails.tsx`: the request and approval screens
- `v2_ui/src/lib/conversationAccess.ts`, `v2_ui/src/components/workspace/GrantedConversationViewer.tsx`: the screen
- `v2_ui/src/components/chat/readOnlyMessage.ts`: tells charts, diagrams and other message parts that they can only be read

## Testing and validation

- `functional_tests/test_conversation_access_check.py`: each condition, ending, revoking and creating a grant
- `functional_tests/test_conversation_access_view.py`: what is shown and what is not
- `functional_tests/test_conversation_access_routes.py`: recording, refusals, the group's agreement, and that nothing else uses a grant
- `functional_tests/test_conversation_access_requests.py`: asking, who sees and decides a request, carrying it out, telling people, ending access, and where the group's agreement is asked
- `functional_tests/test_v2_conversation_access_logic.mjs`: where reading is offered, how long is left and what the notices say
- `ui_tests/test_v2_conversation_access_viewer.py`: the screen, including that it edits, downloads and loads nothing
- `ui_tests/test_v2_conversation_access_requests.py`: choosing, asking, approving and ending in the new interface

### Limitations

- A conversation someone can already read can't be chosen for a new request until that access ends. Asking for every conversation includes it.
- Public and personal workspaces list conversations but never show their content.
- A reader who loses the role and gets it back without trying to read in between keeps the grant until it ends.
- A grant doesn't stop a conversation from being deleted. Place a [legal hold](LEGAL_HOLD.md) for that.
- The archived copy of a deleted conversation can't be read through a grant.
- A personal conversation that is shared later needs a new approval.
- Someone who joins a shared conversation after the approval is not told, and is not kept from seeing the access.
- Activity Logs in Control Center show the access to every Control Center administrator, including one whose conversation it covers.
