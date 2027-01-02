# functions_case_reading.py
"""What the Owner and Admins of a legal workspace see of a conversation in its case record.

Everything comes from the case's own copy, never from a member's conversation. Which turns open is
decided by ``functions_case_reading_policy``; each message is then built by the same function as in the
two-person view, so masks, attached files, tool calls and other workspaces' documents are treated alike.

A turn that stays closed is only counted, at the place where it is. The answer doesn't say why: the
reason could tell what else the person had used. For the same reason the title, which is made from
what was said, is left out unless the whole conversation is open.
"""

from dataclasses import dataclass
from datetime import datetime

from functions_case_answer_policy import searched_cases
from functions_case_reading_policy import readable_turns, writers_of
from functions_case_record_policy import parse_time
from functions_case_records import load_case_conversation
from functions_chat_retry import order_retry_messages
from functions_conversation_access import (
    BASIS_CASE, ConversationAccessNotFoundError, ConversationAccessUnavailableError,
)
from functions_conversation_access_view import (
    CONTENT_SCOPE_WORKSPACE_TURNS, MAX_MESSAGES_PER_VIEW, SHOWN_ROLES, WorkspaceDocuments, is_current_message,
    public_message,
)
from functions_message_deletion import exclude_soft_deleted_messages
from functions_orchestration_attempts import exclude_superseded_orchestration_attempts
from functions_workspace_agreement import told_at
from functions_workspace_agreement_policy import CASE_READING_AVAILABLE, CASE_TEAM_READS_CONVERSATIONS


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _is_removed(message, originals):
    """Whether an answer was withdrawn. A shared one is a copy, and the original says so."""
    metadata = _mapping(message.get('metadata'))
    if not metadata.get('content_moderation'):
        return False
    source_id = metadata.get('source_message_id')
    source = originals.get(source_id) if source_id else message
    return source is None or bool(_mapping(_mapping(source.get('metadata')).get('content_moderation')).get('removed'))


def shown_messages(messages):
    """What of a stored conversation is shown at all, in order: no deleted, replaced or helper messages."""
    current = [
        message for message in exclude_soft_deleted_messages(messages)
        if is_current_message(message) and message.get('role') in SHOWN_ROLES
    ]
    return exclude_superseded_orchestration_attempts(order_retry_messages(current))


@dataclass(frozen=True)
class CaseTurn:
    """One turn of a case's conversation. ``messages`` is ``None`` while it is closed."""

    author_id: str
    started_at: datetime
    messages: list = None
    # Whether it may repeat other conversations of a case, because one was searched by then.
    repeats_cases: bool = False


@dataclass(frozen=True)
class CaseView:
    """What the case team may see of one conversation, turn by turn."""

    turns: list
    title: str
    owner_user_id: str


def open_case_conversation(group, usage):
    """Work out what of a conversation is open and build it, from the case's own copy.

    ``None`` when the case has no copy to show. This doesn't check who is asking: a caller has to do that
    first. Reading and searching both use it, so a search can't return what a reader wouldn't see.
    """
    if not CASE_READING_AVAILABLE:
        raise ConversationAccessUnavailableError()
    record = load_case_conversation(group, usage['conversation_id'], usage)
    if record is None:
        return None
    shown = next((
        entry for entry in record.conversations if entry['case_record']['store'] == record.shown_store
    ), {})
    if not record.shared and shown.get('collaboration_conversation_id'):
        # Shared since: it is listed and read under the shared conversation, which knows who wrote what.
        return None

    earlier = _mapping(record.earlier)
    messages = record.stores.get(record.shown_store) or []
    people = {
        *writers_of(messages, shared=record.shared, owner_user_id=record.owner_user_id), *(earlier.get('writers') or []),
    } - {''}
    # Raises when it can't be read, which refuses the whole read.
    told = {
        person: parse_time(told_at(group['id'], person, CASE_TEAM_READS_CONVERSATIONS)) for person in people
    }
    decided = readable_turns(record, told)
    if decided is None:
        raise ConversationAccessUnavailableError()

    place = {message['id']: index for index, (turn, _open) in enumerate(decided) for message in turn.messages}
    by_turn = {}
    for message in shown_messages(messages):
        by_turn.setdefault(place[message['id']], []).append(message)

    originals = {
        message['id']: message for name, messages in record.stores.items() if name != record.shown_store
        for message in messages
    }
    first_search = next((
        index for index, (turn, _open) in enumerate(decided)
        if any(searched_cases(message) != frozenset() for message in turn.messages)
    ), len(decided))
    documents = WorkspaceDocuments(usage)
    owner_name = str(usage.get('user_display_name') or '')
    turns = []
    for index in sorted(by_turn):
        turn, is_open = decided[index]
        turns.append(CaseTurn(turn.author, turn.started_at, [
            public_message(
                {**message, 'access_unavailable': True} if _is_removed(message, originals) else message,
                owner_name, documents,
            ) for message in by_turn[index]
        ] if is_open else None, repeats_cases=index >= first_search))
    began = parse_time(earlier.get('started_at'))
    is_whole = bool(
        turns and all(turn.messages is not None for turn in turns)
        and began and record.since and began >= record.since
    )
    return CaseView(turns, str(shown.get('title') or '') if is_whole else '', record.owner_user_id)


def read_case_conversation(access):
    """Return the open turns of a conversation that ``resolve_conversation_content_access`` allowed."""
    if access.get('basis') != BASIS_CASE:
        raise ConversationAccessUnavailableError()
    usage = access['usage']
    view = open_case_conversation(access['group'], usage)
    if view is None:
        raise ConversationAccessNotFoundError()
    entries, closed_count, message_count, truncated = [], 0, 0, False
    for turn in view.turns:
        if turn.messages is None:
            closed_count += 1
            if entries and 'closed_turns' in entries[-1]:
                entries[-1]['closed_turns'] += 1
            else:
                entries.append({'closed_turns': 1})
            continue
        if message_count + len(turn.messages) > MAX_MESSAGES_PER_VIEW:
            truncated = True
            break
        message_count += len(turn.messages)
        entries.extend(turn.messages)
    return {
        'conversation': {
            'id': usage['conversation_id'], 'kind': usage.get('conversation_kind'), 'title': view.title,
            'owner': {
                'id': view.owner_user_id, 'display_name': str(usage.get('user_display_name') or ''),
                'email': str(usage.get('user_email') or ''),
            },
        },
        'access': {
            'basis': BASIS_CASE, 'grant_id': None, 'expires_at': None,
            # Whether the two-person request can be used for what stays closed.
            'can_ask': bool(closed_count and access.get('can_ask')),
        },
        'content_scope': CONTENT_SCOPE_WORKSPACE_TURNS,
        'messages': entries, 'message_count': message_count,
        'closed_turn_count': closed_count, 'truncated': truncated,
    }
