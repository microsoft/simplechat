# functions_conversation_access_view.py
"""What a person with a grant sees of a conversation: its messages and citations, and nothing else.

Every message is built field by field, so a field added to stored messages is not shown by
accident. Nothing here writes, and nothing is read with the reader's own access: the steps the chat
page runs for its owner (attached workspace files, Microsoft 365 cards, retry recovery) are left out
on purpose.

- Attached files and images are named, never shown. They belong to the person who had the
  conversation, not to the group whose documents gave the approval.
- A document from another workspace is not named, in the citations or in the citation markers
  inside an answer.
- A tool call shows its name and result status, not what was sent or returned.
- Text that was masked stays masked. A marker shows where it was.

``config``, and the modules that open storage when they are imported, are loaded inside functions.
"""

import re

from collaboration_models import is_shared_conversation_backing
from functions_call_outcomes import recorded_outcome
from functions_case_answer_policy import CASE_CITATIONS, searched_cases
from functions_chat_retry import order_retry_messages
from functions_citation_tracking import (
    get_message_reference_citation_buckets,
    get_message_source_citation_buckets,
)
from functions_conversation_access import ConversationAccessDeletedError, ConversationAccessNotFoundError
from functions_message_block_revisions import resolve_block_sources_in_content
from functions_message_deletion import exclude_soft_deleted_messages
from functions_orchestration_attempts import exclude_superseded_orchestration_attempts
from functions_own_chat_answer_policy import OWN_CHAT_CITATIONS, used_own_chats, used_shared_chats
from functions_workspace_conversation_usage import USAGE_KIND_COLLABORATION


CONTENT_SCOPE_SETTING = 'conversation_access_content_scope'
CONTENT_SCOPE_WHOLE = 'whole'
CONTENT_SCOPE_WORKSPACE_TURNS = 'workspace_turns'
MAX_MESSAGES_PER_VIEW = 5000
OTHER_WORKSPACE_LABEL = 'A document from another workspace'
M365_LABEL = 'A Microsoft 365 item'
CASE_CONVERSATION_LABEL = 'A conversation in this workspace'
OWN_CONVERSATION_LABEL = 'Another conversation of this person'
BLOCKED_MESSAGE = 'This message was blocked by content safety.'
UNAVAILABLE_MESSAGE = 'This message is not available.'
# Stands where masked text was. v2_ui/src/lib/conversationAccess.ts draws it.
MASKED_MARKER = '\u27e6masked\u27e7'
SHOWN_ROLES = ('user', 'assistant', 'file', 'image', 'safety')

# The markers an answer carries for its citations, as v2_ui/src/lib/citations.ts reads them. Here the
# trailing ids are optional, because a marker that lost them still names the file.
_SOURCE_MARKER = re.compile(
    r'\(Source:\s*((?:(?!\(Source:).)+?),\s*(?:Pages?|Sheets?|Location|Worksheet cell):\s*'
    r'(?:(?!\(Source:).)+?\)[ \t]*((?:\[#[^\]]*\][ \t]*)*)',
    re.IGNORECASE,
)
# The same marker without a place in the file. Read after the full form, which can hold brackets.
_BARE_SOURCE_MARKER = re.compile(r'\(Source:\s*([^\n]+?)\)(?=[\s,;:\[]|\.(?:\s|$)|$)', re.IGNORECASE)
_ID_MARKER = re.compile(r'[ \t]*\[#([^\]]*)\]')
_RAW_ID_MARKER = re.compile(
    r'[ \t]*[\u3010\[]\s*#?[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}_[^\u3011\]]{1,400}[\u3011\]]', re.IGNORECASE,
)


def _text(value):
    return str(value or '').strip()


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _web_url(value):
    url = _text(value)
    return url if url.lower().startswith(('https://', 'http://')) else ''


class WorkspaceDocuments:
    """Which cited documents belong to the workspace the grant is for."""

    def __init__(self, usage):
        self.group_id = _text(usage.get('scope_id'))
        self.document_ids = {_text(entry.get('document_id')) for entry in usage.get('documents') or []} - {''}

    def document_id(self, citation):
        return _text(citation.get('document_id')) or _text(citation.get('citation_id')).rpartition('_')[0]

    def includes(self, citation):
        return isinstance(citation, dict) and (
            _text(citation.get('group_id')) == self.group_id
            or self.document_id(citation) in self.document_ids
        )


def _load_messages(container, conversation_id):
    """One more than the limit, so a longer conversation can say it was cut."""
    return list(container.query_items(
        query=(
            'SELECT * FROM c WHERE c.conversation_id = @conversation_id '
            'AND ARRAY_CONTAINS(@roles, c.role) ORDER BY c.timestamp ASC OFFSET 0 LIMIT @limit'
        ),
        parameters=[
            {'name': '@conversation_id', 'value': conversation_id},
            {'name': '@roles', 'value': list(SHOWN_ROLES)},
            {'name': '@limit', 'value': MAX_MESSAGES_PER_VIEW + 1},
        ],
        partition_key=conversation_id,
    ))


def _load_conversation(usage):
    """Return the conversation, its owner's id and its messages."""
    import config
    from azure.cosmos.exceptions import CosmosResourceNotFoundError

    conversation_id = usage['conversation_id']
    shared = usage.get('conversation_kind') == USAGE_KIND_COLLABORATION
    container = config.cosmos_collaboration_conversations_container if shared else config.cosmos_conversations_container
    try:
        conversation = dict(container.read_item(item=conversation_id, partition_key=conversation_id))
    except CosmosResourceNotFoundError:
        raise ConversationAccessDeletedError() from None
    if shared:
        return conversation, _text(conversation.get('created_by_user_id')), _load_messages(
            config.cosmos_collaboration_messages_container, conversation_id,
        )
    # Shared since: it is now listed, and has to be asked for, under the shared conversation.
    if is_shared_conversation_backing(conversation) or _text(conversation.get('collaboration_conversation_id')):
        raise ConversationAccessNotFoundError()
    return conversation, _text(conversation.get('user_id')), _load_messages(
        config.cosmos_messages_container, conversation_id,
    )


def is_current_message(message):
    metadata = _mapping(message.get('metadata'))
    active = _mapping(metadata.get('thread_info')).get('active_thread')
    return metadata.get('is_generated_chat_artifact') is not True and (active is True or active is None)


def display_role(message):
    source_role = _text(_mapping(message.get('metadata')).get('source_role')).lower()
    return source_role if source_role in ('file', 'image', 'safety') else message.get('role')


def checked_messages(messages, owner_user_id):
    """Apply the withholding the owner's own view applies: removed replies and lost results.

    With ``None`` for the reader, a result is left as it is stored, because who may see it depends on who reads.
    """
    from azure.core.exceptions import AzureError
    from content_screening.contracts import ScreeningError
    from functions_chat_checked_history import refresh_checked_message
    from functions_saved_analysis import sanitize_saved_analysis_messages

    checked = []
    for message in messages:
        if _mapping(message.get('metadata')).get('content_moderation'):
            try:
                message = refresh_checked_message(message)
            except (ScreeningError, AzureError):
                message = {**message, 'access_unavailable': True}
        checked.append(message)
    return checked if owner_user_id is None else sanitize_saved_analysis_messages(checked, owner_user_id)


def _mask(content, ranges):
    """Replace each masked passage with a marker, or return ``None`` when a range can't be read.

    A passage that cuts into a citation marker takes the whole marker with it: half of one is no
    longer recognized as naming a document from another workspace.
    """
    try:
        spans = [
            (max(0, int(entry['start'])), min(len(content), int(entry['end'])))
            for entry in ranges
        ]
    except (KeyError, TypeError, ValueError):
        return None
    spans = [span for span in spans if span[0] < span[1]]
    markers = [
        match.span() for pattern in (_SOURCE_MARKER, _BARE_SOURCE_MARKER, _ID_MARKER, _RAW_ID_MARKER)
        for match in pattern.finditer(content)
    ]
    spans.extend([
        marker for marker in markers
        if any(start < marker[1] and marker[0] < end for start, end in spans)
    ])
    parts, position = [], 0
    for start, end in sorted(spans):
        if start >= position:
            parts.extend((content[position:start], MASKED_MARKER))
        position = max(position, end)
    return ''.join((*parts, content[position:]))


def _hide_other_workspaces(content, citations, documents):
    """Replace the citation markers in an answer that name something outside the workspace."""
    shown_ids, shown_names = set(), set()
    for citation in citations:
        if documents.includes(citation):
            shown_ids.add(_text(citation.get('citation_id')).lstrip('#'))
            shown_names.add(_text(citation.get('file_name')).lower())
            shown_names.add(_text(citation.get('title')).lower())
    shown_ids.discard('')
    shown_names.discard('')

    def is_shown(citation_id):
        return citation_id in shown_ids or citation_id.rpartition('_')[0] in documents.document_ids

    def label(ids):
        return f'({M365_LABEL if any(value.startswith("m365-") for value in ids) else OTHER_WORKSPACE_LABEL})'

    def outside_markers(text):
        def bare_source(match):
            name = _text(match.group(1))
            return match.group(0) if _web_url(name) or name.lower() in shown_names else label(())

        def raw_ids(match):
            ids = re.split(r'[;,\s]+', match.group(0).strip(' \t\u3010\u3011[]'))
            return match.group(0) if all(is_shown(value.lstrip('#')) for value in ids if value) else ''

        text = _BARE_SOURCE_MARKER.sub(bare_source, text)
        text = _ID_MARKER.sub(lambda match: match.group(0) if is_shown(_text(match.group(1))) else '', text)
        return _RAW_ID_MARKER.sub(raw_ids, text)

    parts, position = [], 0
    for match in _SOURCE_MARKER.finditer(content):
        name = _text(match.group(1))
        ids = [_text(value) for value in _ID_MARKER.findall(match.group(2))]
        keep = _web_url(name) or (all(map(is_shown, ids)) if ids else name.lower() in shown_names)
        parts.extend((outside_markers(content[position:match.start()]), match.group(0) if keep else label(ids)))
        position = match.end()
    parts.append(outside_markers(content[position:]))
    return ''.join(parts)


def _document_citation(citation, documents):
    if not documents.includes(citation):
        return {'type': 'document', 'in_workspace': False, 'title': OTHER_WORKSPACE_LABEL}
    return {
        'type': 'document', 'in_workspace': True,
        'title': _text(citation.get('title')) or _text(citation.get('file_name')),
        'file_name': _text(citation.get('file_name')),
        'document_id': documents.document_id(citation),
        'citation_id': _text(citation.get('citation_id')),
        'location_label': _text(citation.get('location_label')) or ('Sheet' if citation.get('sheet_name') else 'Page'),
        'location_value': _text(
            citation.get('location_value') or citation.get('sheet_name') or citation.get('page_number')
        ),
        'classification': _text(citation.get('classification')),
    }


def _public_citations(message, documents):
    buckets = get_message_reference_citation_buckets(message)
    citations = [_document_citation(entry, documents) for entry in buckets['hybrid']]
    # Older citations do not say which workspace they came from, so they are not named.
    citations.extend(_document_citation({}, documents) for _entry in buckets['legacy'])
    for entry in buckets['web']:
        url = _web_url(_mapping(entry).get('url'))
        if url:
            citations.append({'type': 'web', 'title': _text(entry.get('title')) or url, 'url': url})
    for entry in buckets['agent']:
        entry = _mapping(entry)
        citations.append({
            'type': 'tool',
            'title': _text(entry.get('tool_name')) or _text(entry.get('function_name')) or 'Tool',
            'outcome': recorded_outcome(entry),
            'success': entry.get('success') if isinstance(entry.get('success'), bool) else None,
        })
    citations.extend({'type': 'm365', 'title': M365_LABEL} for _entry in message.get('m365_citations') or [])
    # Counted, not opened from here: each one has rules of its own for who may read it.
    citations.extend(
        {'type': 'case_conversation', 'title': CASE_CONVERSATION_LABEL}
        for entry in message.get(CASE_CITATIONS) or [] if _mapping(entry).get('cited') is True
    )
    citations.extend(
        {'type': 'own_conversation', 'title': OWN_CONVERSATION_LABEL}
        for entry in message.get(OWN_CHAT_CITATIONS) or [] if _mapping(entry).get('cited') is True
    )
    return citations


def public_message(message, owner_name, documents):
    """One message as a reader sees it. Without ``documents`` the reader may know every document it names."""
    metadata = _mapping(message.get('metadata'))
    role = display_role(message)
    shown = {'id': message.get('id'), 'role': role, 'timestamp': message.get('timestamp')}
    if role in ('file', 'image'):
        uploaded = role == 'file' or metadata.get('is_user_upload') is True
        shown.update({
            'file_name': _text(message.get('filename')) if uploaded else '',
            'uploaded': uploaded, 'content_shown': False,
        })
        return shown
    if role == 'safety':
        return {**shown, 'content': BLOCKED_MESSAGE}
    if role == 'user':
        sender = _mapping(metadata.get('sender'))
        shown['author'] = _text(sender.get('display_name')) or owner_name
    else:
        shown['author'] = _text(message.get('agent_display_name'))
        shown['model'] = _text(message.get('model_deployment_name'))
    if message.get('access_unavailable'):
        return {**shown, 'content': UNAVAILABLE_MESSAGE, 'unavailable': True}
    if metadata.get('masked'):
        return {**shown, 'content': '', 'masked': 'all'}
    content = message.get('content') if isinstance(message.get('content'), str) else ''
    ranges = metadata.get('masked_ranges')
    if ranges:
        # Before anything else changes the text: the ranges are positions in the stored text.
        # Anything but a list can't be read, so it hides the whole message too.
        content = _mask(content, ranges) if isinstance(ranges, list) else None
        if content is None:
            return {**shown, 'content': '', 'masked': 'all'}
        shown['masked'] = 'part'
    content = resolve_block_sources_in_content(message, content)
    if role == 'assistant' and documents is not None:
        cited = get_message_source_citation_buckets(message)['hybrid']
        content = _hide_other_workspaces(content, cited, documents)
        shown['citations'] = _public_citations(message, documents)
    return {**shown, 'content': content}


def split_into_turns(messages):
    """Split into turns: a question and everything up to the next one."""
    turns = []
    for message in messages:
        if not turns or display_role(message) == 'user':
            turns.append([])
        turns[-1].append(message)
    return turns


def _used_workspace(turn, documents):
    return any(
        documents.includes(citation)
        for message in turn for citation in get_message_source_citation_buckets(message)['hybrid']
    )


def content_scope(settings):
    """Whole conversations unless the setting says otherwise. An unknown value is the narrower one."""
    value = (settings or {}).get(CONTENT_SCOPE_SETTING, CONTENT_SCOPE_WHOLE)
    return CONTENT_SCOPE_WHOLE if value == CONTENT_SCOPE_WHOLE else CONTENT_SCOPE_WORKSPACE_TURNS


def _without_other_conversations(messages, usage):
    """Withhold what repeats other conversations: those of another workspace, or the person's other chats.

    Only a case's own team may read the first. The second were approved by nobody, and other people wrote in
    some of them. It is every answer from the first search on, because a later one can repeat an earlier one.
    """
    own = frozenset((_text(usage.get('scope_id')),)) if usage.get('scope_type') == 'group' else frozenset()
    shown, repeats_others = [], False
    for message in messages:
        cases = searched_cases(message)
        repeats_others = repeats_others or cases is None or not cases <= own \
            or used_own_chats(message) or used_shared_chats(message)
        withheld = repeats_others and message.get('role') != 'user'
        shown.append({**message, 'access_unavailable': True} if withheld else message)
    return shown


def read_granted_conversation(access):
    """Return the conversation that ``resolve_conversation_content_access`` allowed."""
    usage = access['usage']
    conversation, owner_user_id, messages = _load_conversation(usage)
    truncated = len(messages) > MAX_MESSAGES_PER_VIEW
    messages = [
        message for message in exclude_soft_deleted_messages(messages[:MAX_MESSAGES_PER_VIEW])
        if is_current_message(message) and message.get('role') in SHOWN_ROLES
    ]
    messages = exclude_superseded_orchestration_attempts(order_retry_messages(messages))
    documents = WorkspaceDocuments(usage)
    scope = content_scope(access['settings'])
    hidden_turns = 0
    if scope == CONTENT_SCOPE_WORKSPACE_TURNS:
        turns = split_into_turns(messages)
        kept = [turn for turn in turns if _used_workspace(turn, documents)]
        hidden_turns = len(turns) - len(kept)
        messages = [message for turn in kept for message in turn]
    messages = _without_other_conversations(messages, usage)
    owner_name = _text(usage.get('user_display_name'))
    grant = access['grant']
    return {
        'conversation': {
            'id': usage['conversation_id'],
            'kind': usage.get('conversation_kind'),
            'title': _text(conversation.get('title')) or _text(usage.get('conversation_title')),
            'owner': {
                'id': owner_user_id, 'display_name': owner_name, 'email': _text(usage.get('user_email')),
            },
        },
        'access': {'grant_id': grant.get('id'), 'expires_at': access['expires_at']},
        'content_scope': scope,
        'other_workspace_count': len(usage.get('other_workspaces') or []),
        'messages': [
            public_message(message, owner_name, documents)
            for message in checked_messages(messages, owner_user_id)
        ],
        'hidden_turn_count': hidden_turns,
        'truncated': truncated,
    }
