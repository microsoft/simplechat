# Legal Hold

## Overview

A legal hold on a group workspace keeps the group, its documents, prompts, agent memory, follow-ups and monitoring findings, and the conversations that used its documents. While it is active, people, retention and file sync can't delete them.

**Version implemented: 1.0.357.** Documents, prompts, agent memory and the group added in 1.0.361. Releasing a hold added in 1.0.366. Follow-ups added in 1.0.467. Monitoring findings added in 1.0.472.

**Dependencies:** the workspace conversation usage index ([WORKSPACE_CONVERSATION_USAGE_INDEX.md](WORKSPACE_CONVERSATION_USAGE_INDEX.md)), Azure Cosmos DB.

## Technical specifications

### What is held

A conversation is held when the usage index lists it for a held group, or when the conversation itself names the group. The second rule covers a conversation the index has not reached. It can hold one that never read a document.

A shared conversation and its hidden source count as one conversation.

A document is held, with all its versions, when any of these is true:

- it belongs to a held group
- it is shared with a held group, even though another group owns it
- it was uploaded in a held conversation, whichever workspace it was saved to

A held group's prompts, its agent memory, its follow-ups, its monitoring findings and the group itself are also held. Nobody can delete a single follow-up or finding, on hold or not, so what a hold prevents is deleting them with the group.

### What is refused

| Action | Result |
| --- | --- |
| Delete a conversation | 409, code `conversation_retained`, unless every group that holds it is a legal workspace with a complete [case record](LEGAL_CASE_RECORDS.md) |
| Delete several | Held ones are listed in `failures`; the rest are deleted |
| Delete a message or a thread | 409, code `conversation_retained` |
| Delete a shared conversation or message | 409, before participants are told it is gone |
| Delete a document or one of its versions | 409, code `item_retained` |
| Delete several documents | Held ones are listed in `errors`; the rest are deleted |
| Reject or cancel a generated file waiting for approval | 409, code `item_retained`, because it would delete the file. It can still be approved. |
| Delete a prompt or an agent memory | 409, code `item_retained` |
| Delete the group, or all its documents | 409 when asked for. A deletion approved before the hold does not run. |
| Delete a group that owns a document shared with a held group | Refused, so the document keeps its group. |
| Retention | Conversations and documents are kept and checked again on the next run. The exception for case records applies here too |
| File sync, when a file is gone from its source | The document is kept and the file is marked missing. A later run deletes it if the hold has ended. |
| Delete a sync source together with its files | Refused, and the source is kept |

The text a person sees says their organization is keeping the item. It does not mention a hold, a group or a case.

If the hold can't be checked, the delete is refused with a 503. The application still removes its own unfinished work, such as an answer canceled while it was being written or an upload that was never queued. Extracting a document again replaces its search entries and keeps the file.

### Record

The hold is stored on the group document as `lifecycle.hold`: `active`, `reason`, `case_number`, `placed_at` and `placed_by`. It is separate from the group's status. Placing one writes a `legal_hold_placed` activity record.

### Releasing a hold

One person asks, and a different person approves.

| Step | Who |
| --- | --- |
| Ask, with a reason | The group's Owner or an Admin, or a Control Center administrator |
| Approve or deny | Another current Owner or Admin of the group, or a platform admin. Never the person who asked, whatever roles they have |
| Cancel | The person who asked |

- Who can approve is read from the group when the decision is made. An Admin who was removed after the request can't approve it, and one who was added can.
- A decision is saved only if nobody decided first, so a release runs once.
- A request is for the hold that was active when it was made. If that hold was released and another placed, approving the request changes nothing and the request is marked failed.
- A request expires after three days. The record is kept.
- A group can have one open request at a time.
- The hold of a [legal workspace](LEGAL_WORKSPACES.md) can't be released. Asking is refused with a 409, and approving an earlier request changes nothing.

A released hold moves to `lifecycle.hold_history` with the reason, who asked, who approved and when. It also writes a `legal_hold_released` activity record. Nothing is deleted when a hold ends: retention and people can delete the material from then on.

### Deleting one held item

An item that should not be in the group, such as a file uploaded by mistake, can be deleted while the hold stays. The same people ask and approve as for a release, and never the same person.

- It covers a document the group owns, with all its versions, a prompt, or an agent memory. The approval is for that item only.
- It is refused while the group is archived or being archived, both when someone asks and when an earlier request is approved.
- Nothing is deleted, and the request is marked failed, when the document has a different set of versions than when it was requested, the prompt or memory was edited, the hold was released or replaced, or another group's hold also covers the document.
- For a document that came from file sync, the remote file is ignored from then on, so it does not come back.
- A `held_item_deleted` activity record keeps the item's name, type, ID and versions, both people, the reason and the case number. The approval request is kept too.
- The delete is permanent. There is no recovery period.
- Conversations are not changed. What an answer quoted from the item stays in the conversation, and in the copy a legal workspace keeps (see [LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md)).

### API

| Route | Access |
| --- | --- |
| `GET`, `POST /api/groups/<group_id>/legal-hold` | The group's Owner and Admins |
| `GET`, `POST /api/v2/control-center/groups/<group_id>/legal-hold` | Control Center administrators |
| `POST /api/groups/<group_id>/legal-hold/release-request` | The group's Owner and Admins |
| `POST /api/v2/control-center/groups/<group_id>/legal-hold/release-request` | Control Center administrators |
| `GET /api/groups/<group_id>/legal-hold/history` | The group's Owner and Admins |
| `GET /api/v2/control-center/groups/<group_id>/legal-hold/history` | Control Center administrators |
| `POST /api/groups/<group_id>/legal-hold/item-delete-request` | The group's Owner and Admins |
| `POST /api/v2/control-center/groups/<group_id>/legal-hold/item-delete-request` | Control Center administrators |
| `POST /api/approvals/<id>/approve` or `/deny` | The people who can decide the request |

`POST` takes `reason` (required) and `case_number`. The response has the `hold`, `release_possible`, the open `release_request` if there is one, and `past_conversations_read`, which is false until past conversations have been read once.

An item request takes `item_type` (`document`, `prompt` or `memory`), `item_id` and `reason`. It answers with the `delete_request`.

### Configuration

`enable_legal_hold`, off by default. It needs `enable_workspace_conversation_usage_index`. Neither can be turned off while a group is on hold. While legal hold and archiving are both off, deletes do no extra reads.

Archiving a group places a hold on it when it is approved, if legal hold is on. The same checks also refuse to delete a group, its documents, prompts and agent memory, and the conversations that used its documents while its archive is unfinished, even with legal hold off. See [WORKSPACE_ARCHIVE_PACKAGE.md](WORKSPACE_ARCHIVE_PACKAGE.md).

### Files

- `functions_legal_hold.py`: the rules, the check, and placing and releasing a hold
- `functions_held_item_delete.py`: deleting one held item after approval
- `functions_approvals.py`: the requests, who can decide it, and saving one decision
- `route_backend_legal_hold.py`: the API
- `v2_ui/src/components/workspace/LegalHoldPanel.tsx`, `LegalHoldHistory.tsx`, `AskToDeleteHeldItem.tsx` and `v2_ui/src/lib/legalHold.ts`: the screens
- `route_backend_conversations.py`, `functions_collaboration.py`, `route_backend_collaboration.py`, `functions_retention_policy.py`: the conversation deletes that check it
- `functions_documents.py`, `functions_file_sync.py`, `functions_prompts.py`, `semantic_kernel_fact_memory_store.py`, `functions_artifact_publication.py`, `functions_group_document_publication.py`, `content_screening/document_scans.py`: the document, prompt and memory deletes that check it
- `route_backend_groups.py`, `route_backend_control_center.py`: deleting a group or all its documents
- `functions_follow_ups.py`, `functions_workspace_monitoring.py`: removing a deleted group's follow-ups and monitoring

## Usage

1. Turn on **Record which conversations use workspace documents** and let **Past conversations** complete.
2. Turn on **Legal hold on group workspaces**.
3. In the group, open **Legal hold**. Only its Owner and Admins see it. An administrator can use the group's **Legal hold** tab in Control Center instead. Choose **Place on legal hold** and enter a reason and, if there is one, a case number.
4. To end it, choose **Ask to release the hold** in the same place and enter a reason. Another Owner or Admin, or a platform admin, approves it on the **Approvals** page.
5. To delete one document or prompt while the hold stays, an Owner or Admin selects the item, marked **Kept: legal hold**, chooses **Ask to delete** and enters a reason. Documents are asked for one at a time. The approver sees the item's name.
6. **History** in the same place lists every hold and every request to release one or delete an item, newest first, with who asked, who decided and why. It shows the newest 100 requests.

## Testing and validation

- `functional_tests/test_legal_hold.py`: the rules, failures, settings, and a list of every delete of conversation data. A new delete fails the test until it checks for a hold or is recorded as an exception.
- `functional_tests/test_legal_hold_routes.py`: who can read and place a hold
- `functional_tests/test_legal_hold_release.py`: the real approvals and routes release a hold only with two people
- `functional_tests/test_legal_hold_delete_item.py`: the real approvals, routes and deletes remove one held item only with two people, and nothing else
- `functional_tests/test_legal_hold_delete_routes.py`: the real delete routes refuse a held conversation and change nothing
- `functional_tests/test_legal_hold_group_data.py`: the real document, prompt, memory, retention, file sync and group deletes keep held data, and a list of every delete of group data
- `ui_tests/test_v2_legal_hold.py`: the screens in the group's Legal hold section, Control Center, documents, prompts and Approvals

### Limitations

- A document in a personal workspace, a public workspace or another group is not held because a held conversation used it. It is held only when it is shared with the held group or was uploaded in the conversation.
- Editing a document's details, a prompt or an agent memory is not blocked, and neither is ending a share. An edited follow-up keeps its earlier values in its history.
- A held conversation, or a document another group owns, can't be deleted one at a time. Release the hold first. In a legal workspace, that isn't possible; a conversation it keeps its own copy of can be removed (see [LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md)).
- The screens are in the React interface only. Asking to delete an agent memory, or asking as a Control Center administrator to delete one item, is through the API.
- Changing or hiding a message is not blocked.
- A document used in a turn that is still running is held once that turn ends, unless the conversation names the group.
