# Legal Hold

## Overview

A legal hold on a group workspace keeps the group, its documents, prompts and agent memory, and the conversations that used its documents. While it is active, people, retention and file sync can't delete them.

**Version implemented: 1.0.357.** Documents, prompts, agent memory and the group added in 1.0.361.

**Dependencies:** the workspace conversation usage index ([WORKSPACE_CONVERSATION_USAGE_INDEX.md](WORKSPACE_CONVERSATION_USAGE_INDEX.md)), Azure Cosmos DB.

## Technical specifications

### What is held

A conversation is held when the usage index lists it for a held group, or when the conversation itself names the group. The second rule covers a conversation the index has not reached. It can hold one that never read a document.

A shared conversation and its hidden source count as one conversation.

A document is held, with all its versions, when any of these is true:

- it belongs to a held group
- it is shared with a held group, even though another group owns it
- it was uploaded in a held conversation, whichever workspace it was saved to

A held group's prompts, its agent memory and the group itself are also held.

### What is refused

| Action | Result |
| --- | --- |
| Delete a conversation | 409, code `conversation_retained` |
| Delete several | Held ones are listed in `failures`; the rest are deleted |
| Delete a message or a thread | 409, code `conversation_retained` |
| Delete a shared conversation or message | 409, before participants are told it is gone |
| Delete a document or one of its versions | 409, code `item_retained` |
| Delete several documents | Held ones are listed in `errors`; the rest are deleted |
| Reject or cancel a generated file waiting for approval | 409, code `item_retained`, because it would delete the file. It can still be approved. |
| Delete a prompt or an agent memory | 409, code `item_retained` |
| Delete the group, or all its documents | 409 when asked for. A deletion approved before the hold does not run. |
| Retention | Conversations and documents are kept and checked again on the next run |
| File sync, when a file is gone from its source | The document is kept and the file is marked missing. A later run deletes it if the hold has ended. |
| Delete a sync source together with its files | Refused, and the source is kept |

The text a person sees says their organization is keeping the item. It does not mention a hold, a group or a case.

If the hold can't be checked, the delete is refused with a 503. The application still removes its own unfinished work, such as an answer canceled while it was being written or an upload that was never queued. Extracting a document again replaces its search entries and keeps the file.

### Record

The hold is stored on the group document as `lifecycle.hold`: `active`, `reason`, `case_number`, `placed_at` and `placed_by`. It is separate from the group's status. Placing one writes a `legal_hold_placed` activity record.

### API

| Route | Access |
| --- | --- |
| `GET`, `POST /api/groups/<group_id>/legal-hold` | The group's Owner and Admins |
| `GET`, `POST /api/v2/control-center/groups/<group_id>/legal-hold` | Control Center administrators |

`POST` takes `reason` (required) and `case_number`. The response has the `hold` and `past_conversations_read`, which is false until past conversations have been read once.

### Configuration

`enable_legal_hold`, off by default. It needs `enable_workspace_conversation_usage_index`. Neither can be turned off while a group is on hold. While legal hold is off, deletes do no extra reads.

### Files

- `functions_legal_hold.py`: the rules, the check and placing a hold
- `route_backend_legal_hold.py`: the API
- `route_backend_conversations.py`, `functions_collaboration.py`, `route_backend_collaboration.py`, `functions_retention_policy.py`: the conversation deletes that check it
- `functions_documents.py`, `functions_file_sync.py`, `functions_prompts.py`, `semantic_kernel_fact_memory_store.py`, `functions_artifact_publication.py`, `functions_group_document_publication.py`, `content_screening/document_scans.py`: the document, prompt and memory deletes that check it
- `route_backend_groups.py`, `route_backend_control_center.py`: deleting a group or all its documents

## Usage

1. Turn on **Record which conversations use workspace documents** and let **Past conversations** complete.
2. Turn on **Legal hold on group workspaces**.
3. Place the hold with a reason and, if there is one, a case number.

## Testing and validation

- `functional_tests/test_legal_hold.py`: the rules, failures, settings, and a list of every delete of conversation data. A new delete fails the test until it checks for a hold or is recorded as an exception.
- `functional_tests/test_legal_hold_routes.py`: who can read and place a hold
- `functional_tests/test_legal_hold_delete_routes.py`: the real delete routes refuse a held conversation and change nothing
- `functional_tests/test_legal_hold_group_data.py`: the real document, prompt, memory, retention, file sync and group deletes keep held data, and a list of every delete of group data

### Limitations

- A document in a personal workspace, a public workspace or another group is not held because a held conversation used it. It is held only when it is shared with the held group or was uploaded in the conversation.
- Editing a document's details, a prompt or an agent memory is not blocked, and neither is ending a share.
- A hold can't be released yet. Releasing one needs two people.
- Changing or hiding a message is not blocked.
- A document used in a turn that is still running is held once that turn ends, unless the conversation names the group.
