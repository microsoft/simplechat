# functions_case_answer_policy.py
"""Which messages were made from the conversations of a legal workspace, and where they may not go.

Such an answer repeats what other people said, and so may everything after it in the same chat. The person
who asked may read it. It isn't carried to anyone else, or into another chat where nothing would say any more
where it came from. What the person does with it themselves, such as downloading or copying it, is theirs.

This module is pure: it reads only the messages it is given.
"""

import re

from public_error_types import PublicPermissionError, PublicValueError

# A message that searched the conversations of cases names them in its metadata, and an answer lists the turns
# it was given. The name is also the request field, and the name of the planned step.
CASE_SEARCH_USE = "case_conversation_search"
CASE_CITATIONS = "case_conversation_citations"
CITATION_ID = re.compile(r"case-[0-9a-f]{16}")

MAX_CASES = 5

CANT_SHARE = (
    "This chat has answers made from a legal workspace's conversations, so it can't be shared. "
    "Start a new chat to work on this with others."
)
CANT_REUSE = (
    "That chat has answers made from a legal workspace's conversations, so it can't be used in another chat."
)
NOT_KEPT = "Not kept, because this chat has answers made from a legal workspace's conversations."


class CaseAnswerStaysError(PublicPermissionError):
    """A chat with answers made from case conversations can't be shared."""

    status_code = 403
    code = "case_answers_stay"


def _mapping(value):
    return value if isinstance(value, dict) else {}


def requested_cases(value):
    """The workspaces a request names, or an empty list. Refuses anything that can't be read."""
    if value is None:
        return []
    group_ids = value.get("group_ids") if isinstance(value, dict) and set(value) == {"group_ids"} else None
    if not isinstance(group_ids, list) or not all(isinstance(entry, str) and entry.strip() for entry in group_ids):
        raise PublicValueError("Choose which workspace's conversations to search.")
    group_ids = list(dict.fromkeys(entry.strip() for entry in group_ids))
    if len(group_ids) > MAX_CASES:
        raise PublicValueError(f"Search the conversations of up to {MAX_CASES} workspaces at a time.")
    return group_ids


def case_search_use(group_ids):
    """What the question's metadata says from before the search on. A request names the cases the same way."""
    return {CASE_SEARCH_USE: {"group_ids": list(group_ids)}} if group_ids else {}


def _group_ids(value):
    is_read = isinstance(value, list) and all(isinstance(entry, str) and entry for entry in value)
    return frozenset(value) if is_read else None


def searched_cases(message):
    """The cases whose conversations a message can repeat, or ``None`` when that can't be told.

    Those are the ones it searched, and the ones that earlier answers it was written from had searched.
    """
    noted, cited = _mapping(_mapping(message).get("metadata")).get(CASE_SEARCH_USE), _mapping(message).get(CASE_CITATIONS)
    if noted is None and not cited:
        return frozenset()
    searched, carried = (_group_ids(_mapping(noted).get(name, [])) for name in ("group_ids", "carried_from"))
    if searched is None or carried is None or not searched | carried:
        return None
    if not isinstance(cited or [], list) or any(_mapping(entry).get("group_id") not in searched for entry in cited or []):
        return None
    return searched | carried


def carry_cases(message, earlier):
    """Note on an answer the cases that the messages it was written from had searched.

    The note outlives them: deleting an earlier answer doesn't make this one free to share.
    """
    cases = [searched_cases(entry) for entry in earlier]
    if any(entry != frozenset() for entry in cases):
        noted = message.setdefault("metadata", {}).setdefault(CASE_SEARCH_USE, {})
        # Empty when one can't be told, which ``searched_cases`` answers with ``None``.
        noted["carried_from"] = [] if None in cases else sorted(frozenset().union(*cases))
    return message


def first_case_answer(messages):
    """The place of the first message that can repeat a case's conversations, or ``None``. In the order they were sent."""
    return next((place for place, message in enumerate(messages) if searched_cases(message) != frozenset()), None)


def assert_may_be_shared(messages):
    """Refuse to share a chat in which case conversations were searched."""
    if first_case_answer(messages) is not None:
        raise CaseAnswerStaysError(CANT_SHARE)
