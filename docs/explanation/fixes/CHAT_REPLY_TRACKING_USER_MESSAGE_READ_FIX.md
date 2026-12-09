# Reply Tracking Reads the User Message Once Fix

Version: 1.0.149
Fixed in: 1.0.149

## Issue

Every chat reply started with a Cosmos read the request did not need. Just before the reply
began, `_initialize_assistant_response_tracking` in `route_backend_chats.py` read the user
message back (`_load_user_message_response_context`) to get the user info, thread ID and
previous thread ID. That was right after the same request had saved or loaded that message.
Each turn paid one more Cosmos point read, and its latency, before the reply could start.

## Root cause

The helper only took IDs, so it read the message to learn what the caller already held. A
failed read was caught and logged, and the turn then went on with no user info.

## Technical details

### Call sites checked

Every caller holds the user message body that Cosmos stores, because it has just written that
body whole or received it from a read or a conditional write:

| Path | Body passed | Why it is the stored body |
|---|---|---|
| Streaming, new turn without a durable attempt | `user_message_doc` | Written whole by `upsert_item`; unchanged until tracking |
| Streaming, new turn with a durable attempt | `user_message_doc` | Returned by `_save_chat_user_metadata`, a conditional write that returns the stored body (including the `thread_info` the attempt saved) |
| Streaming, retry and edit | `user_message_doc` | Returned by `patch_chat_message_metadata`. The later edits to `chat_context` and `conversation_references` do not touch `user_info` or `thread_info` |
| Non-streaming, new turn | `user_message_doc` | Written whole by `upsert_item` |
| Non-streaming, retry and edit | `user_message_doc` | Returned by `_save_chat_user_metadata` |
| Document action, new and retry | `user_message_doc` | Written whole by `upsert_item` (the retry writes the body it read) |
| Saved analysis, new and retry | `user_doc` | Written whole by `upsert_item` (the retry writes the body it read) |
| Workflow-result follow-up | `user_doc` | Written whole by `services.messages.upsert_item` |

The context comes from that body, not from the separate variables a path keeps, because the
variables do not always match what is stored. On a non-streaming retry, the thread ID comes
from the request, while the read returned the stored one. On a saved-analysis retry, the
previous thread ID is the conversation's latest thread, while the read returned the stored
one. Taking the context from the body keeps the read's values on every path, so no path
needs the read.

### Code changes

- `_load_user_message_response_context` is replaced by `_user_message_response_context`, a
  pure function. It uses the stored values first and the caller's values as fallbacks, with
  the same precedence as before: the stored thread ID if present, and the stored previous
  thread ID whenever the key exists, even when it is `None`.
- `_initialize_assistant_response_tracking` takes a required keyword, `stored_user_message`.
  It refuses a body whose `id` is not `user_message_id`.
- All five callers pass their body: four in `route_backend_chats.py` and one in
  `functions_workflow_result_followup.py`.
- `functional_tests/cosmos_response_boundaries.json`: the removed read owner leaves the
  inventory, and the changed module's owners carry its new digest.

### Tests

`functional_tests/test_chat_response_tracking_stored_user_message.py`:

- runs the helpers with a Cosmos container that fails on any use;
- checks stored values, fallbacks and the explicit-`None` previous thread;
- checks that a body for another message is refused;
- checks each caller through the source tree: it must pass a name its own function read
  from Cosmos or wrote whole.

`test_chat_stream_stop_control.py` now checks the pure function on the saved body.

## Impact

One Cosmos point read fewer at the start of every chat reply, whatever the path. Replies
carry the same user info and thread IDs as before.

## Validation

- New test: 9 passed.
- `test_chat_stream_stop_control.py` and the other tests that read these helpers pass.
- Cosmos boundary checker: 0 review gaps.
