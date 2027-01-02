# functions_own_chats.py
"""Which chats a person is in right now, and what each of them says.

"Own" means the person can open the chat as one of the people in it: a chat of theirs alone, or a shared one
they joined and haven't left. A group chat that is open to the whole group counts for every current member.
An invitation that wasn't accepted doesn't count. Whether somebody is in a shared chat is decided by the
function that decides whether they can open it.

A shared chat keeps its AI turns in a hidden chat behind it, which is never listed here, so nothing is found
twice. Everyone in a shared chat sees all of it, including what was said before they joined, and a mask there
counts for everyone. The same goes for what is read here.
"""

from dataclasses import dataclass

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from collaboration_models import MEMBERSHIP_STATUS_ACCEPTED
from functions_case_answer_policy import first_case_answer
from functions_case_reading import shown_messages
from functions_conversation_access_view import checked_messages
from functions_conversation_references import is_one_persons_chat
from functions_group import assert_group_role, find_group_by_id
from functions_own_chat_answer_policy import used_shared_chats
from functions_own_chat_search_state import read_used_groups
from functions_workspace_conversation_usage_backfill import read_past_use
from public_errors import PublicError

GROUP_ROLES = ("Owner", "Admin", "DocumentManager", "User")

# What ``is_one_persons_chat`` and the lists here look at. A chat's tags can name hundreds of document pieces.
_LISTED_FIELDS = (
    "c.id, c.user_id, c.title, c.last_updated, c.is_hidden, c.chat_type, c.conversation_kind, c.context, "
    "c.collaboration_conversation_id, c.is_shared, c.shared_with, c.participants, c.group_id, c.public_workspace_id, "
    "c.is_deleted, c.deleted, c.deleted_at, c.scope, c.scope_type, "
    "ARRAY(SELECT VALUE t FROM t IN c.tags WHERE t.category = 'participant') AS tags"
)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


@dataclass(frozen=True)
class OwnChat:
    """A stored chat. ``document`` is the whole record, or only the listed fields when it comes from a list."""

    document: dict
    shared: bool
    hidden: bool = False

    @property
    def id(self):
        return self.document["id"]

    @property
    def title(self):
        return str(self.document.get("title") or "")

    @property
    def updated_at(self):
        return str(self.document.get("updated_at" if self.shared else "last_updated") or "")


# ---------------------------------------------------------------------------
# Which chats
# ---------------------------------------------------------------------------

def _private_chats(user_id):
    from config import cosmos_conversations_container
    return [
        OwnChat(row, shared=False, hidden=row.get("is_hidden") is True)
        for row in cosmos_conversations_container.query_items(
            query=f"SELECT {_LISTED_FIELDS} FROM c WHERE c.user_id = @user_id",
            parameters=[{"name": "@user_id", "value": user_id}], enable_cross_partition_query=True,
        ) if is_one_persons_chat(row, user_id)
    ]


def _shared_chats(user_id):
    from functions_collaboration import (
        list_group_collaboration_conversations_for_user, list_personal_collaboration_conversations_for_user,
    )
    from functions_collaboration_participation import get_collaboration_visibility_mode

    chats, open_groups = [], {}
    for document, state in list_personal_collaboration_conversations_for_user(user_id):
        if _mapping(state).get("membership_status") == MEMBERSHIP_STATUS_ACCEPTED:
            chats.append(OwnChat(document, shared=True, hidden=_mapping(state).get("is_hidden") is True))
    for document, state in list_group_collaboration_conversations_for_user(user_id):
        group_id = str(_mapping(document.get("scope")).get("group_id") or "")
        if group_id not in open_groups:
            # The list leaves out groups the person isn't in. It doesn't look at the workspace's agreement.
            open_groups[group_id] = _may_open_group(user_id, group_id)
        if open_groups[group_id] and (
            get_collaboration_visibility_mode(document) == "group_membership"
            or _mapping(state).get("membership_status") == MEMBERSHIP_STATUS_ACCEPTED
        ):
            chats.append(OwnChat(document, shared=True, hidden=_mapping(state).get("is_hidden") is True))
    return chats


def _may_open_group(user_id, group_id):
    try:
        assert_group_role(user_id, group_id, allowed_roles=GROUP_ROLES, agreement="open")
        return True
    except PublicError as error:
        if getattr(error, "status_code", None) == 503:
            raise
        return False


def chats_of(user_id):
    """``{chat id: OwnChat}`` for every chat this person is in now, hidden ones too, newest first."""
    chats = [*_private_chats(user_id), *_shared_chats(user_id)]
    return {chat.id: chat for chat in sorted(chats, key=lambda chat: chat.updated_at, reverse=True)}


def _read(container, conversation_id):
    try:
        return dict(container.read_item(item=conversation_id, partition_key=conversation_id))
    except CosmosResourceNotFoundError:
        return None


def load_chat(conversation_id):
    """The chat with this id, whoever is in it, or ``None`` when it isn't one that is ever searched.

    The shared chat is looked for first: a hidden record with the same id can hold its plans.
    """
    from config import cosmos_collaboration_conversations_container, cosmos_conversations_container
    from functions_collaboration_participation import is_collaboration_conversation

    shared = _read(cosmos_collaboration_conversations_container, conversation_id)
    if shared is not None:
        return OwnChat(shared, shared=True) if is_collaboration_conversation(shared) else None
    private = _read(cosmos_conversations_container, conversation_id)
    if private is None or not is_one_persons_chat(private, private.get("user_id")):
        return None
    return OwnChat(private, shared=False)


def open_chat(user_id, conversation_id):
    """The chat as it is stored now if this person is in it at this moment, otherwise ``None``."""
    from functions_collaboration_participation import assert_user_can_view_collaboration_conversation

    chat = load_chat(conversation_id)
    if chat is None:
        return None
    if not chat.shared:
        return chat if chat.document.get("user_id") == user_id else None
    try:
        assert_user_can_view_collaboration_conversation(user_id, chat.document, read_only=True)
    except PublicError as error:
        if getattr(error, "status_code", None) == 503:
            raise
        return None
    return chat


def people_in(chat):
    """The ids of everyone who may be in a chat. Only for deciding whether to index it, never for access."""
    from functions_collaboration_participation import (
        get_collaboration_visibility_mode, is_group_collaboration_conversation,
    )
    if not chat.shared:
        return {chat.document.get("user_id")}
    if is_group_collaboration_conversation(chat.document) \
            and get_collaboration_visibility_mode(chat.document) == "group_membership":
        group = find_group_by_id(str(_mapping(chat.document.get("scope")).get("group_id") or "")) or {}
        return {
            _mapping(group.get("owner")).get("id"), *(user.get("userId") for user in _rows(group.get("users"))),
            *(group.get("admins") or []), *(group.get("documentManagers") or []),
        } - {None}
    return {
        entry.get("user_id") for entry in _rows(chat.document.get("participants"))
        if entry.get("status") == MEMBERSHIP_STATUS_ACCEPTED
    }


# ---------------------------------------------------------------------------
# What a chat says
# ---------------------------------------------------------------------------

def stored_messages(chat):
    """The questions and answers of a chat, oldest first, as they are stored."""
    import config
    container = config.cosmos_collaboration_messages_container if chat.shared else config.cosmos_messages_container
    return list(container.query_items(
        query=(
            "SELECT * FROM c WHERE c.conversation_id = @conversation_id AND ARRAY_CONTAINS(@roles, c.role) "
            "ORDER BY c.timestamp ASC"
        ),
        parameters=[
            {"name": "@conversation_id", "value": chat.id}, {"name": "@roles", "value": ["user", "assistant"]},
        ],
        partition_key=chat.id,
    ))


def _is_withheld(message):
    metadata = _mapping(message.get("metadata"))
    return bool(
        _mapping(metadata.get("chat_content_checks")).get("decision") == "block"
        or _mapping(metadata.get("content_moderation")).get("removed")
    )


def readable_messages(messages, reader=None):
    """What ``reader`` sees of a chat's messages, in order. Empty when the chat repeats a case's conversations.

    Without a reader, an answer made from a saved result is taken as it is stored. Whoever can't open that
    result gets other text at the moment of a search, so what the index has then doesn't match.
    """
    if first_case_answer(messages) is not None:
        return []
    return [
        {**message, "access_unavailable": True} if _is_withheld(message) else message
        for message in checked_messages(shown_messages(messages), reader)
    ]


def holds_others_words(chat, messages):
    """Whether what is found here can be something that other people wrote."""
    return chat.shared or any(used_shared_chats(message) for message in messages)


# ---------------------------------------------------------------------------
# Which groups it used
# ---------------------------------------------------------------------------

def listed_groups(chat):
    """The groups named by a chat's own record, as far as it was read."""
    document = chat.document
    groups = {
        entry.get("id") for name in ("context", "locked_contexts") for entry in _rows(document.get(name))
        if entry.get("scope") == "group"
    }
    groups.add(_mapping(document.get("scope")).get("group_id"))
    for entry in _rows(document.get("used_documents")):
        scope = _mapping(entry.get("scope"))
        if scope.get("type") == "group":
            groups.add(scope.get("id"))
    return {str(group_id) for group_id in groups if group_id}


def _groups_in_usage_index(conversation_id):
    """From the workspace usage index, which is empty unless an admin turned it on."""
    from config import cosmos_workspace_conversation_usage_container
    return set(cosmos_workspace_conversation_usage_container.query_items(
        query=(
            "SELECT VALUE c.scope_id FROM c WHERE c.conversation_id = @conversation_id AND c.scope_type = @scope_type"
        ),
        parameters=[
            {"name": "@conversation_id", "value": conversation_id}, {"name": "@scope_type", "value": "group"},
        ],
        enable_cross_partition_query=True,
    ))


def groups_used(chat, messages):
    """Every group that anything stored shows this chat to have used.

    No single record names them all: the chat's own misses documents that an agent's tools read, and a plan
    saves only what its answer cited. What was copied from another chat counts for the copy too.
    """
    past = read_past_use("conversations", {**chat.document, "collaboration_conversation_id": None}) or {}
    groups = listed_groups(chat) | {scope_id for scope_type, scope_id in past.get("workspaces") or {} if scope_type == "group"}
    for message in messages:
        for name in ("hybrid_citations", "cited_hybrid_citations"):
            groups |= {str(citation["group_id"]) for citation in _rows(message.get(name)) if citation.get("group_id")}
    earlier = (
        _mapping(chat.document.get("forked_from")).get("conversation_id"), chat.document.get("source_conversation_id"),
        chat.document.get("legacy_source_conversation_id"),
    )
    for noted in read_used_groups({chat.id, *(value for value in earlier if value)}).values():
        groups |= set(noted)
    return sorted(groups | _groups_in_usage_index(chat.id))
