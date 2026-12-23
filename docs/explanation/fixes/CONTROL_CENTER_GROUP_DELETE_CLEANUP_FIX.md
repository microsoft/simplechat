# Control Center Group Delete Cleanup Fix

Fixed/Implemented in version: **1.0.368**

The application version is recorded in `application/single_app/config.py`.

## Issue

Two approved Control Center actions left a group's data behind and reported the wrong outcome.

| Approved action | What happened |
| --- | --- |
| **Delete all documents** | Each document was deleted, but its search index entries stayed. The result and the activity record said 0 documents were deleted. |
| **Delete group** | The same for its documents. The group's legacy conversations and messages stayed too, and the result said the group was completely deleted. |

## Root cause

- `_execute_delete_documents` removed the search entries and counted the document only when
  `delete_document` returned a success value. `delete_document` returns nothing and raises when it fails,
  so neither ever happened. A test that mocked it to return `{"success": True}` hid this.
- `_execute_delete_group` deleted legacy conversations and messages with the group id as the partition
  key. `config.py` partitions `group_conversations` by `/id` and `group_messages` by `/conversation_id`,
  so Cosmos DB found no item to delete. The error went only to the debug output.
- Messages were looked up by `group_id`. Every other reader of `group_messages` finds them by
  `conversation_id`. No current code writes these legacy records, so a `group_id` on them cannot be relied on.

## Technical changes

| File | Change |
| --- | --- |
| `application/single_app/route_backend_control_center.py` | `_execute_delete_documents` removes the search entries of every document it deletes. `_execute_delete_group` uses a new helper, `_delete_legacy_group_conversations`, which finds messages through their conversation and deletes each item with its own partition key. |
| `functional_tests/test_m365_conversation_lifecycle.py` | The `delete_document` mock returns nothing, as the real function does, and a failed document cleanup must be reported. |

A conversation is kept when one of its messages could not be deleted. Messages that carry the group's id
but whose conversation no longer exists are deleted as well, unless a legal hold covers them.

### What is reported

- The result is a success only when everything was removed. Otherwise the approval is marked failed, and
  its message says how much remains, for example `Deleted 3 of 5 documents. Could not be deleted: 2.`
- The `group_documents_deletion` activity record adds `documents_failed`,
  `documents_search_cleanup_failed`, and up to 100 ids of each.
- The `group_deletion` activity record adds the number of conversations and messages deleted and failed.
- Each failure is logged to Application Insights with its document, conversation or message id.

As before, the group itself is deleted even when some of its data could not be. The result now says so.

### Legal hold

- The group is checked before anything changes, and again after its documents are deleted. The group record
  is deleted only if it has not changed since that second check.
- A document or conversation that a hold covers is kept whole: a document keeps its search entries, and a
  conversation keeps its messages. The result says `Kept by your organization`, and the activity record
  counts it in `documents_kept`, `conversations_kept` or `messages_kept`, apart from the failures.
- Messages whose conversation no longer exists are checked under that conversation's id and under the
  shared conversation it became.
- When a hold can't be checked, the item is kept and counted as a failure.

## Data left by earlier versions

Upgrading does not remove what earlier versions left:

- **Search entries** of group documents deleted through these two actions remain in the group index. Broad
  search checks each hit against its document record and drops hits whose record is gone, so they are not
  shown there. They still hold the document text, use index storage, and can take up places among the hits
  the index returns.
- **Legacy conversations and messages** of groups deleted through **Delete group** remain in
  `group_conversations` and `group_messages`.

There is no cleanup for either in this version.

## Validation

`functional_tests/test_control_center_group_delete_cleanup.py` runs the real functions against containers
that enforce the partition keys declared in `config.py`, and a `delete_document` that returns nothing. It
covers complete deletion, a document that cannot be deleted, search entries that cannot be removed, a
message that cannot be deleted, legal holds on documents, conversations and messages, and the activity
record for each. Before the fix, six of the first seven tests failed on version 1.0.337; the other checks
that the real `delete_document` still returns nothing.
