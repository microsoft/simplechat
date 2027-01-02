# functions_own_chat_answer_policy.py
"""Which messages were made by searching a person's own chats, and what has to be known about them later.

The chats searched are the ones the person asking is in, and some of them are shared with others. So an
answer can hold what other people wrote, in a chat that is the person's alone. They may read it there, and
share that chat like any other. What is noted here is for people who weren't in either chat, such as those
who read feedback, and so that the person can be told where an answer came from before they share it.

This module is pure: it reads only the messages and requests it is given.
"""

import re
from dataclasses import dataclass

from public_error_types import PublicValueError

# The request field, the note in a message's metadata, and the name of the planned step.
OWN_CHAT_SEARCH = "own_conversation_search"
OWN_CHAT_CITATIONS = "own_conversation_citations"
CITATION_ID = re.compile(r"chat-[0-9a-f]{16}")
# In a note, or on a chat used as a reference: whether what was given to the model came from a shared chat.
FROM_SHARED = "from_shared_chats"

MAX_GROUPS = 20
MAX_NAMED_CHATS = 50

NOT_KEPT = "Not kept, because answers in this chat used chats that are shared with other people."


def _mapping(value):
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class OwnChatChoice:
    """Which of the person's chats a question is asked of. A chat named in two ways is searched once."""

    everything: bool = False
    group_ids: tuple = ()
    conversation_ids: tuple = ()

    def __bool__(self):
        return bool(self.everything or self.group_ids or self.conversation_ids)

    def as_use(self):
        """What the question's metadata says from before the search on. A request says it the same way."""
        return {OWN_CHAT_SEARCH: {
            "all": self.everything, "group_ids": list(self.group_ids), "conversation_ids": list(self.conversation_ids),
        }} if self else {}


def _ids(value, most, problem):
    if not isinstance(value, list) or not all(isinstance(entry, str) and entry.strip() for entry in value):
        raise PublicValueError("Choose which of your conversations to search.")
    ids = tuple(dict.fromkeys(entry.strip() for entry in value))
    if len(ids) > most:
        raise PublicValueError(problem)
    return ids


def requested_own_chats(value):
    """The choice a request makes, which is empty when it makes none. Refuses anything that can't be read."""
    if value is None:
        return OwnChatChoice()
    if not isinstance(value, dict) or set(value) - {"all", "group_ids", "conversation_ids"} \
            or type(value.get("all", False)) is not bool:
        raise PublicValueError("Choose which of your conversations to search.")
    choice = OwnChatChoice(
        value.get("all", False),
        _ids(value.get("group_ids", []), MAX_GROUPS, f"Choose the conversations of up to {MAX_GROUPS} workspaces at a time."),
        _ids(value.get("conversation_ids", []), MAX_NAMED_CHATS, f"Choose up to {MAX_NAMED_CHATS} conversations at a time."),
    )
    if not choice:
        raise PublicValueError("Choose which of your conversations to search.")
    return choice


def noted_choice(metadata):
    """The request a question was asked with, from its metadata, or ``None``."""
    noted = _mapping(_mapping(metadata).get(OWN_CHAT_SEARCH))
    return {name: noted[name] for name in ("all", "group_ids", "conversation_ids") if name in noted} or None


def used_own_chats(message):
    """Whether this message searched the person's own chats, or is an answer made from them."""
    message = _mapping(message)
    return bool(_mapping(message.get("metadata")).get(OWN_CHAT_SEARCH) is not None or message.get(OWN_CHAT_CITATIONS))


def used_shared_chats(message):
    """Whether a message can repeat what other people wrote in a chat shared with them.

    An answer that searched and doesn't say counts as one that did. A question only names what to search.
    """
    metadata = _mapping(_mapping(message).get("metadata"))
    references = metadata.get("conversation_references")
    if any(_mapping(entry).get(FROM_SHARED) for entry in (references if isinstance(references, list) else [])):
        return True
    if not used_own_chats(message):
        return False
    shared = _mapping(metadata.get(OWN_CHAT_SEARCH)).get(FROM_SHARED)
    return shared is True or (shared is None and message.get("role") != "user")


def repeats_shared_chats(messages, evidence=None):
    """Whether these messages, or what was found for the one being written, can hold what other people wrote."""
    return bool(getattr(evidence, "use", {}).get(FROM_SHARED)) or any(used_shared_chats(message) for message in messages or [])


def carry_shared_chats(message, earlier):
    """Note on an answer that what it was written from used shared chats. Deleting that one doesn't undo it."""
    if any(used_shared_chats(entry) for entry in earlier):
        message.setdefault("metadata", {}).setdefault(OWN_CHAT_SEARCH, {})[FROM_SHARED] = True
    return message
