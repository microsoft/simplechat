# functions_own_chat_search_state.py
"""What is stored about the search of people's own chats: what the index holds, and how far it is filled.

One container, partitioned by id, with three kinds of item. None of them holds text from a chat.

- ``chat|<id>``: the entries the index was given for a chat, when, and the groups the chat used.
- ``groups|<id>``: the groups a chat's turns used since this search was turned on. It is apart from the chat
  itself, because the chat's own record is saved as a whole at many places and could lose it.
- ``pass``: up to when the background pass has seen changes, and how far back it has added older chats.

A chat that changed, was deleted or couldn't be indexed has an empty ``indexed_at``, which makes the next
pass look at it.
"""

import logging
from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError

from functions_appinsights import log_event

OWN_CHAT_SEARCH_ENABLED_SETTING = "enable_own_conversation_search"
CHAT, GROUPS, PASS = "chat", "groups", "pass"
READ_BATCH = 200


def own_chat_search_enabled(settings):
    return (settings or {}).get(OWN_CHAT_SEARCH_ENABLED_SETTING) is True


def _container():
    # Loaded here, as in functions_case_records, so that this module loads without the application's clients.
    from config import cosmos_own_conversation_search_container
    return cosmos_own_conversation_search_container


def _item_id(kind, value):
    return f"{kind}|{value}"


def _read(item_id):
    try:
        return dict(_container().read_item(item=item_id, partition_key=item_id))
    except CosmosResourceNotFoundError:
        return None


def _query(query, **parameters):
    return list(_container().query_items(
        query=query, parameters=[{"name": f"@{name}", "value": value} for name, value in parameters.items()],
        enable_cross_partition_query=True,
    ))


# ---------------------------------------------------------------------------
# Chats
# ---------------------------------------------------------------------------

def read_chat_state(conversation_id):
    """What was noted about this chat's entries, or a new note that says there are none."""
    return _read(_item_id(CHAT, conversation_id)) or {
        "id": _item_id(CHAT, conversation_id), "type": CHAT, "conversation_id": conversation_id, "entries": {},
        "group_ids": [],
    }


def save_chat_state(state):
    """Save the note and return it. Raises when someone else saved it since it was read."""
    from azure.core import MatchConditions
    if "_etag" not in state:
        return dict(_container().create_item(body=state))
    return dict(_container().replace_item(
        item=state["id"], body=state, etag=state["_etag"], match_condition=MatchConditions.IfNotModified,
    ))


def _delete(item_id):
    try:
        _container().delete_item(item=item_id, partition_key=item_id)
    except CosmosResourceNotFoundError:
        return


def forget_chat(conversation_id):
    """Remove the note about a chat, once the index holds nothing of it. The groups it used are still true."""
    _delete(_item_id(CHAT, conversation_id))


def note_chat_deleted(conversation_id):
    """Have the next pass take a deleted chat out of the index. Never raises."""
    note_chat_to_check(conversation_id)
    try:
        _delete(_item_id(GROUPS, conversation_id))
    except Exception as error:  # noqa: BLE001 - it names groups and no text, and the chat is gone
        _log_not_noted("groups", conversation_id, error)


def read_chat_progress(conversation_ids):
    """``{chat id: note}`` for the chats that have one, without the list of their entries."""
    conversation_ids, found = list(conversation_ids), {}
    for start in range(0, len(conversation_ids), READ_BATCH):
        for row in _query(
            "SELECT c.conversation_id, c.finished, c.generation, c.indexed_at, c.group_ids FROM c "
            "WHERE c.type = @type AND ARRAY_CONTAINS(@conversation_ids, c.conversation_id)",
            type=CHAT, conversation_ids=conversation_ids[start:start + READ_BATCH],
        ):
            found[row["conversation_id"]] = row
    return found


def chats_to_look_at():
    """The ids of chats that changed, were deleted or couldn't be indexed."""
    return _query(
        "SELECT VALUE c.conversation_id FROM c WHERE c.type = @type AND c.indexed_at = @indexed_at",
        type=CHAT, indexed_at="",
    )


def chats_compared_before(time, most):
    """The ids of up to this many chats whose entries were last compared with the chat before this time."""
    return _query(
        f"SELECT TOP {int(most)} VALUE c.conversation_id FROM c "
        "WHERE c.type = @type AND c.indexed_at > @indexed_at AND c.indexed_at < @before",
        type=CHAT, indexed_at="", before=time.isoformat(),
    )


def count_indexed_chats(generation):
    """How many chats the index with this marker has in full, as far as they were read."""
    return sum(_query(
        "SELECT VALUE COUNT(1) FROM c WHERE c.type = @type AND c.finished = @finished AND c.generation = @generation",
        type=CHAT, finished=True, generation=generation,
    ))


def note_chat_to_check(conversation_id, *, create=False):
    """Have the next pass look at a chat again, because it changed or is gone. Never raises.

    Nothing happens for a chat that isn't indexed, unless ``create``. Until the pass has run, a search already
    leaves out what the person can't open any more.
    """
    item_id = _item_id(CHAT, conversation_id)
    try:
        _container().patch_item(item=item_id, partition_key=item_id, patch_operations=[
            {"op": "set", "path": "/indexed_at", "value": ""},
        ])
    except CosmosResourceNotFoundError:
        if create:
            _create_quietly({**read_chat_state(conversation_id), "indexed_at": ""})
    except Exception as error:  # noqa: BLE001 - the next comparison finds it too
        _log_not_noted("chat", conversation_id, error)


def _create_quietly(body):
    try:
        _container().create_item(body=body)
    except CosmosResourceExistsError:
        # The pass has just made it, and is looking at the chat now.
        return


def _log_not_noted(what, conversation_id, error):
    log_event(
        "[OWN_CHAT_SEARCH] A change to a chat could not be noted for its search index.",
        extra={"what": what, "conversation_id": conversation_id, "error_type": type(error).__name__},
        level=logging.WARNING,
    )


def note_used_groups(conversation_id, group_ids):
    """Add to the groups a chat used. Never raises. Only while this search is on."""
    group_ids = {str(group_id) for group_id in group_ids if group_id}
    if not conversation_id or not group_ids:
        return
    # Loaded here for the same reason as in _container.
    from functions_settings import get_settings
    try:
        if not own_chat_search_enabled(get_settings()):
            return
        item_id = _item_id(GROUPS, conversation_id)
        known = _read(item_id) or {}
        # Two turns of one chat at the same moment are rare, and the chat's own record names most groups too.
        if not group_ids <= set(known.get("group_ids") or []):
            _container().upsert_item({
                "id": item_id, "type": GROUPS, "conversation_id": conversation_id,
                "group_ids": sorted({*(known.get("group_ids") or []), *group_ids}),
            })
    except Exception as error:  # noqa: BLE001 - a turn never fails over this
        _log_not_noted("groups", conversation_id, error)


def read_used_groups(conversation_ids):
    """``{chat id: [group ids]}`` from what ``note_used_groups`` kept."""
    conversation_ids, found = list(conversation_ids), {}
    for start in range(0, len(conversation_ids), READ_BATCH):
        for row in _query(
            "SELECT c.conversation_id, c.group_ids FROM c WHERE c.type = @type "
            "AND ARRAY_CONTAINS(@conversation_ids, c.conversation_id)",
            type=GROUPS, conversation_ids=conversation_ids[start:start + READ_BATCH],
        ):
            found[row["conversation_id"]] = row.get("group_ids") or []
    return found


# ---------------------------------------------------------------------------
# The pass
# ---------------------------------------------------------------------------

def _save_pass(**values):
    _container().upsert_item({**(_read(PASS) or {"id": PASS, "type": PASS}), **values})


def read_changes_seen_until():
    """The time, in seconds, up to which a pass has seen every changed chat, or ``None``."""
    return (_read(PASS) or {}).get("changes_seen_until")


def save_changes_seen_until(seconds):
    _save_pass(changes_seen_until=seconds)


def read_fill(generation):
    """How far the index with this marker is filled: ``before``, in seconds, and whether that is all of it."""
    fill = (_read(PASS) or {}).get("fill") or {}
    return fill if generation and fill.get("generation") == generation else {"before": None, "done": False}


def save_fill(generation, *, before, done):
    """Every chat last used at ``before`` or later was added, or noted to be looked at."""
    fill = {"generation": generation, "before": before, "done": done}
    _save_pass(fill=fill)
    return fill
