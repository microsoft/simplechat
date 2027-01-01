# functions_own_chat_search.py
"""Search the chats a person is in, for that person.

``search_own_chats`` is the only way in. It takes the id of a person and no Flask session.

The index suggests, and the stored chat decides. Every search first works out which chats the person is in at
that moment and asks the index for those only. Each chat that a result comes from is then read again, with the
same check as opening it, and only an entry that still reads exactly as it was indexed is returned. So leaving
a chat, being removed from it or from its group, a new mask and a removed reply all count in the very next
search. An index that is behind or wrong can only make a result go missing.
"""

import logging

from functions_appinsights import log_event
from functions_group import find_group_by_id, get_user_role_in_group
from functions_own_chat_index import chat_entries, is_waiting
from functions_own_chat_search_state import own_chat_search_enabled, read_chat_progress, read_used_groups
from functions_own_chats import (
    chats_of, holds_others_words, listed_groups, open_chat, readable_messages, stored_messages,
)
from functions_settings import get_settings
from public_errors import PublicError, PublicPermissionError, PublicValueError

QUERY_LENGTH = 1000
MAX_RESULTS = 25
DEFAULT_RESULTS = 10
# The index is asked for more than is wanted, because some of it may have changed.
SUGGESTIONS_PER_RESULT = 4
# Each one is read in full to check it.
MAX_CHATS_CHECKED = 30


class OwnChatSearchUnavailableError(PublicError):
    """The search or a check couldn't be completed, so nothing is returned."""

    status_code = 503
    code = "own_chat_search_unavailable"
    message = "Your conversations can't be searched right now. Try again."

    def __init__(self):
        super().__init__(self.message)


class OwnChatSearchRefusedError(PublicPermissionError):
    """This can't be searched, or not from here. The message is for the person asking."""

    status_code = 403
    code = "own_chat_search_refused"


def assert_search_is_on():
    if not own_chat_search_enabled(get_settings()):
        raise OwnChatSearchRefusedError("Searching your own conversations is turned off.")


def _chosen(user_id, choice, chats, generation):
    """``(chats to search, how many of the chosen ones aren't searchable yet, groups the person isn't in)``."""
    progress = read_chat_progress(chats)
    groups = {
        group_id for group_id in choice.group_ids
        if get_user_role_in_group(find_group_by_id(group_id) or {}, user_id)
    }
    noted = read_used_groups(chats) if groups else {}
    chosen, waiting = [], 0
    for chat in chats.values():
        state = progress.get(chat.id)
        is_late = is_waiting(chat, state, generation)
        if chat.id in choice.conversation_ids:
            is_chosen = True
        elif chat.hidden:
            # Left out like in the list of chats, unless the person names it.
            is_chosen = False
        elif choice.everything:
            is_chosen = True
        else:
            used = listed_groups(chat) | set((state or {}).get("group_ids") or []) | set(noted.get(chat.id) or [])
            is_chosen = bool(groups & used)
            if groups and not is_chosen and is_late and not (state or {}).get("group_ids"):
                # Not read yet, so it can't be told whether it used one of them.
                waiting += 1
        if is_chosen:
            chosen.append(chat.id)
            waiting += is_late
    return chosen, waiting, sorted(set(choice.group_ids) - groups)


def _open_entries(user_id, conversation_id):
    """``(chat, its entries by id, whether others wrote in it)`` right now, or ``None`` when that can't be told."""
    try:
        chat = open_chat(user_id, conversation_id)
        if chat is None:
            return None, {}, False
        stored = stored_messages(chat)
        entries = {entry.id: entry for entry in chat_entries(chat.id, readable_messages(stored, user_id))}
        return chat, entries, holds_others_words(chat, stored)
    except Exception as error:  # noqa: BLE001 - what can't be checked isn't returned
        log_event(
            "[OWN_CHAT_SEARCH] A chat could not be checked, so it was left out of a search.",
            extra={"conversation_id": conversation_id, "error_type": type(error).__name__}, level=logging.WARNING,
        )
        return None


def _checked(user_id, suggestions, chosen, limit):
    """``([(chat, entry, others wrote in it)], complete)``: what is unchanged, in the order it came."""
    results, checked, seen = [], {}, set()
    for suggestion in suggestions:
        conversation_id = suggestion.get("conversation_id")
        # The index was asked for these chats only. It isn't trusted to have listened.
        if conversation_id not in chosen or suggestion.get("id") in seen:
            continue
        if conversation_id not in checked:
            if len(checked) == MAX_CHATS_CHECKED:
                continue
            checked[conversation_id] = _open_entries(user_id, conversation_id)
        chat, entries, others = checked[conversation_id] or (None, {}, False)
        entry = entries.get(suggestion.get("id"))
        if entry is None or entry.content_version != suggestion.get("content_version"):
            continue
        seen.add(entry.id)
        results.append((chat, entry, others))
        if len(results) == limit:
            break
    return results, None not in checked.values()


def _search(user_id, choice, query, index, leave_out, limit):
    chats = chats_of(user_id)
    chats.pop(leave_out, None)
    generation = index.generation()
    chosen, waiting, refused = _chosen(user_id, choice, chats, generation)
    # Without a marker the index is new or gone and holds nothing. What is waiting says so.
    suggestions = index.find(chosen, query, limit=limit * SUGGESTIONS_PER_RESULT) if generation and chosen else []
    results, complete = _checked(user_id, suggestions, set(chosen), limit)
    return {
        "results": [{
            "conversation_id": chat.id, "message_id": entry.turn_message_id, "title": chat.title, "text": entry.text,
            "asked_at": entry.asked_at, "author_name": entry.author_name, "shared": chat.shared,
            "others_wrote": others,
        } for chat, entry, others in results],
        "conversations": len(chosen), "not_searchable_yet": waiting, "refused_group_ids": refused,
        "unavailable_count": len(set(choice.conversation_ids) - chats.keys() - {leave_out}),
        "incomplete": not complete,
    }


def search_own_chats(user_id, choice, query, *, index, leave_out=None, limit=DEFAULT_RESULTS):
    """Find turns in the chats that ``user_id`` is in, as far as ``choice`` names them.

    ``leave_out`` is the chat the question is asked in, which the answer already has. ``not_searchable_yet``
    says how many of the chosen chats the index doesn't have in full, ``unavailable_count`` how many named ones
    the person can't open, and ``incomplete`` whether a chat could not be checked and was left out.
    """
    query, user_id = str(query or "").strip(), str(user_id or "").strip()
    if not query or len(query) > QUERY_LENGTH:
        raise PublicValueError(f"Enter what to search for, in up to {QUERY_LENGTH:,} characters.")
    if not user_id or not choice:
        raise ValueError("A search has to say whose chats, and which.")
    assert_search_is_on()
    try:
        return _search(user_id, choice, query, index, leave_out, min(max(int(limit), 1), MAX_RESULTS))
    except Exception as error:
        log_event(
            "[OWN_CHAT_SEARCH] A search could not be completed.",
            extra={"user_id": user_id, "error_type": type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
        )
        raise OwnChatSearchUnavailableError() from error
