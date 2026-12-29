# functions_turn_follow_through.py
"""What follows an answer: suggested follow-up questions and offered memory changes.

One model call after the answer is final, shared by normal chat and orchestrated turns. It
reads the exchange, the person's saved memories and, for an orchestrated turn, the work the
plan did, and returns:

- up to four follow-up questions, each a message the person could send next;
- memory changes: an addition, or an update or removal of a named saved memory.

A memory change is always an offer (from 1.0.421), also when the message asks to remember
something. The pass only reads the saved memories: nothing the model returns can write, change
or remove one. ``decide_memory_change`` does, when the person presses Save, Forget or Undo.
Workflows made from chat follow the same rule: the plan proposes and the person's action writes.

The model is told what it is shown as typed facts: whether the answer's text is an excerpt, the
files the answer has, and the cards on it that have their own buttons. Each caller reads a file's
state and a card's buttons from the function that decides what the reply and the card show.

Every reply is checked against a closed set of typed findings; when the reply has any, it goes
back to the model once with them, and whatever is still invalid after that is left out and logged.

The result is kept on the assistant message as ``metadata.follow_through``, so both chat
interfaces read it from the message they already receive.
"""

import json
import logging
import time
import uuid
from datetime import datetime, timezone

from functions_appinsights import log_event


FOLLOW_THROUGH_METADATA_KEY = 'follow_through'
FOLLOW_THROUGH_VERSION = 1

MAX_FOLLOW_UPS = 4
MAX_FOLLOW_UP_CHARS = 200
MAX_MEMORY_CHANGES = 3
MAX_MEMORY_VALUE_CHARS = 500
MAX_SAVED_MEMORIES_SHOWN = 60
MAX_SAVED_MEMORY_CHARS = 400
# A longer answer is shown as an excerpt, and the input says so. The limit stays small because no
# context size can be relied on: an administrator may deploy a model with any context, some models
# in the catalog state none, and the tokens in a character depend on the answer's language.
MAX_ANSWER_CHARS = 8000
MAX_USER_MESSAGE_CHARS = 4000
MAX_RECENT_USER_MESSAGES = 6
MAX_RECENT_USER_MESSAGE_CHARS = 400
MAX_WORK_SUMMARY_CHARS = 4000
MAX_FILES_SHOWN = 20
MAX_FILE_NAME_CHARS = 200
FOLLOW_THROUGH_REPLY_TOKENS = 1200
FOLLOW_THROUGH_TIMEOUT_SECONDS = 30
FOLLOW_THROUGH_CORRECTIONS = 1

MEMORY_ACTIONS = ('add', 'update', 'remove')
MEMORY_TYPES = ('fact', 'instruction')
FOLLOW_UP_BASES = ('answer', 'memory')

# The state of a file the answer has or owed, as the input gives it.
FILE_READY = 'ready'
FILE_BEING_PREPARED = 'being_prepared'
FILE_NOT_MADE = 'not_made'
# Made, but the person's access to it could not be confirmed, so the reply does not offer it.
FILE_UNAVAILABLE = 'unavailable'

# The cards on an answer that carry their own buttons, as the input gives them.
OPEN_ACTION_WORKFLOW_PROPOSAL = 'workflow_proposal'
OPEN_ACTION_WORKFLOW_CHANGE = 'workflow_change'
OPEN_ACTION_WORKFLOW_HANDOFF = 'workflow_handoff'
OPEN_ACTION_M365_APPROVAL = 'm365_approval'
OPEN_ACTION_FORM = 'form'
OPEN_ACTION_SIGN_IN = 'sign_in'
OPEN_ACTION_KINDS = (
    OPEN_ACTION_WORKFLOW_PROPOSAL, OPEN_ACTION_WORKFLOW_CHANGE, OPEN_ACTION_WORKFLOW_HANDOFF,
    OPEN_ACTION_M365_APPROVAL, OPEN_ACTION_FORM, OPEN_ACTION_SIGN_IN,
)

STATUS_SAVED = 'saved'
STATUS_SUGGESTED = 'suggested'
STATUS_DISMISSED = 'dismissed'
STATUS_UNDONE = 'undone'

# The closed set of faults a reply can have. Each goes back to the model by code.
FINDING_REPLY_NOT_JSON = 'reply_not_json'
FINDING_TOO_MANY_FOLLOW_UPS = 'too_many_follow_ups'
FINDING_FOLLOW_UP_EMPTY = 'follow_up_empty'
FINDING_FOLLOW_UP_TOO_LONG = 'follow_up_too_long'
FINDING_FOLLOW_UP_BASIS_INVALID = 'follow_up_basis_invalid'
FINDING_FOLLOW_UPS_NOT_ALLOWED = 'follow_ups_not_allowed'
FINDING_TOO_MANY_MEMORY_CHANGES = 'too_many_memory_changes'
FINDING_MEMORY_ACTION_INVALID = 'memory_action_invalid'
FINDING_MEMORY_TYPE_INVALID = 'memory_type_invalid'
FINDING_MEMORY_VALUE_EMPTY = 'memory_value_empty'
FINDING_MEMORY_VALUE_TOO_LONG = 'memory_value_too_long'
FINDING_MEMORY_TARGET_REQUIRED = 'memory_target_required'
FINDING_MEMORY_TARGET_UNKNOWN = 'memory_target_unknown'
FINDING_MEMORY_TARGET_NOT_ALLOWED = 'memory_target_not_allowed'
FINDING_MEMORY_CHANGES_NOT_ALLOWED = 'memory_changes_not_allowed'

FINDING_MESSAGES = {
    FINDING_REPLY_NOT_JSON: 'The reply was not one JSON object in the required shape.',
    FINDING_TOO_MANY_FOLLOW_UPS: f'At most {MAX_FOLLOW_UPS} follow-ups are allowed.',
    FINDING_FOLLOW_UP_EMPTY: 'A follow-up has no text.',
    FINDING_FOLLOW_UP_TOO_LONG: f'A follow-up is longer than {MAX_FOLLOW_UP_CHARS} characters.',
    FINDING_FOLLOW_UP_BASIS_INVALID: f'A follow-up basis must be one of {", ".join(FOLLOW_UP_BASES)}.',
    FINDING_FOLLOW_UPS_NOT_ALLOWED: 'Follow-ups are turned off for this turn; return none.',
    FINDING_TOO_MANY_MEMORY_CHANGES: f'At most {MAX_MEMORY_CHANGES} memory changes are allowed.',
    FINDING_MEMORY_ACTION_INVALID: f'A memory action must be one of {", ".join(MEMORY_ACTIONS)}.',
    FINDING_MEMORY_TYPE_INVALID: f'A memory type must be one of {", ".join(MEMORY_TYPES)}.',
    FINDING_MEMORY_VALUE_EMPTY: 'An add or update has no value.',
    FINDING_MEMORY_VALUE_TOO_LONG: f'A memory value is longer than {MAX_MEMORY_VALUE_CHARS} characters.',
    FINDING_MEMORY_TARGET_REQUIRED: 'An update or remove must name the id of a saved memory.',
    FINDING_MEMORY_TARGET_UNKNOWN: 'An update or remove names an id that is not among the saved memories supplied.',
    FINDING_MEMORY_TARGET_NOT_ALLOWED: 'An add must leave memory_id empty.',
    FINDING_MEMORY_CHANGES_NOT_ALLOWED: 'Memory changes are turned off for this turn; return none.',
}

FOLLOW_THROUGH_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['follow_ups', 'memory_changes'],
    'properties': {
        'follow_ups': {
            'type': 'array',
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['text', 'basis'],
                'properties': {
                    'text': {'type': 'string'},
                    'basis': {'type': 'string', 'enum': list(FOLLOW_UP_BASES)},
                },
            },
        },
        'memory_changes': {
            'type': 'array',
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['action', 'memory_type', 'value', 'memory_id'],
                'properties': {
                    'action': {'type': 'string', 'enum': list(MEMORY_ACTIONS)},
                    'memory_type': {'type': 'string', 'enum': list(MEMORY_TYPES)},
                    'value': {'type': 'string'},
                    'memory_id': {'type': 'string'},
                },
            },
        },
    },
}

FOLLOW_THROUGH_INSTRUCTIONS = """You read one finished exchange between a person and an assistant, and say what comes next.
You do not answer the person. Return one JSON object with two lists.

follow_ups: messages the person is likely to want to send next, written in their voice, as
they would type them. Each must be answerable from this conversation, the person's sources or
the work already done, and must move the work forward: a question about something the answer
found, a gap it left, a next step it points to, or something the person regularly asks for, as
their saved memories or recent messages show. Use basis "memory" for one drawn from saved
memories or recent messages, otherwise "answer". Do not repeat what was already answered.
Return none when nothing useful follows.

memory_changes: changes to offer to the person's saved memories. They decide on each one.
- "fact" is a durable detail about the person or their work, recalled when relevant.
- "instruction" is a durable rule for how every future answer should be written.
- action "add" saves a new memory; leave memory_id empty.
- action "update" replaces the value or type of the saved memory whose id you give.
- action "remove" deletes the saved memory whose id you give.
Propose one when the person asks to remember, change or forget something, or for a durable
detail or preference worth keeping beyond this conversation, never for a one-off task detail.
When something new contradicts or refines a saved memory, update that memory rather
than adding another. Never propose a memory that is already saved.

Follow the "allowed" settings in the input: return an empty list for anything not allowed."""


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _clip(value, limit):
    text = ' '.join(str(value or '').split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + '…'


def _new_id():
    return uuid.uuid4().hex[:12]


class FollowThroughOptions:
    """What a turn allows, decided by the administrator, the person and the conversation.

    ``saved_memories`` is whether the saved memories may be read, which a follow-up question can
    draw on whether or not memory changes are offered. An offer needs them too.
    """

    def __init__(self, *, follow_ups=False, memory_suggestions=False, saved_memories=False):
        self.follow_ups = bool(follow_ups)
        self.memory_suggestions = bool(memory_suggestions)
        self.saved_memories = bool(saved_memories) or self.memory_suggestions

    @property
    def any(self):
        return self.follow_ups or self.memory_suggestions

    def as_dict(self):
        return {
            'follow_ups': self.follow_ups,
            'memory_suggestions': self.memory_suggestions,
            'saved_memories': self.saved_memories,
        }


def _person_wants(user_settings, key):
    """A person's own switch. Only a stored false turns it off, as both settings pages read it."""
    return (user_settings if isinstance(user_settings, dict) else {}).get(key, True) is not False


def memory_suggestions_on(settings, user_settings):
    """Whether memory changes are offered to this person, and so whether an offer may be saved."""
    return bool(
        isinstance(settings, dict) and settings.get('enable_memory_suggestions', False)
        and _person_wants(user_settings, 'memorySuggestionsEnabled')
    )


def resolve_follow_through_options(settings, user_settings, *, private_conversation, memory_scope_available):
    """Combine the admin switches, the person's own switches and the conversation.

    Nothing runs in a conversation other people can read: a follow-up there would be sent as
    the requester, and a memory offer would show their memory to others. An admin switch
    that is missing reads as off; get_settings always supplies both, on by default. With memory
    suggestions off, no memory change is offered at all; follow-ups still draw on saved memories.
    """
    settings = settings if isinstance(settings, dict) else {}
    if not private_conversation:
        return FollowThroughOptions()
    memory_enabled = bool(settings.get('enable_fact_memory_plugin', False)) and bool(memory_scope_available)
    return FollowThroughOptions(
        follow_ups=(
            settings.get('enable_suggested_follow_ups', False)
            and _person_wants(user_settings, 'suggestedFollowUpsEnabled')
        ),
        memory_suggestions=memory_enabled and memory_suggestions_on(settings, user_settings),
        saved_memories=memory_enabled,
    )


def _saved_memory_view(saved_memories):
    view = []
    for item in list(saved_memories or [])[:MAX_SAVED_MEMORIES_SHOWN]:
        if not isinstance(item, dict) or not item.get('id'):
            continue
        view.append({
            'id': str(item['id']),
            'memory_type': 'instruction' if item.get('memory_type') == 'instruction' else 'fact',
            'value': _clip(item.get('value'), MAX_SAVED_MEMORY_CHARS),
        })
    return view


def build_follow_through_input(
    *, user_message, answer, saved_memories, options, recent_user_messages=None, work_summary=None,
    files=None, open_actions=None,
):
    """The model's input: the exchange, the saved memories and what this turn allows.

    ``files`` are the answer's files, as ``{'name', 'format', 'state'}`` with a ``FILE_*`` state.
    ``open_actions`` are the ``OPEN_ACTION_*`` kinds of the cards on it with their own buttons.
    A shortened list of files says so, as a shortened answer does.
    """
    answer = str(answer or '')
    files = list(files or [])
    payload = {
        'allowed': {
            'follow_ups': options.follow_ups,
            'memory_changes': options.memory_suggestions,
        },
        'latest_user_message': _clip(user_message, MAX_USER_MESSAGE_CHARS),
        'answer': {
            'text': answer[:MAX_ANSWER_CHARS],
            'text_is_excerpt': len(answer) > MAX_ANSWER_CHARS,
            'total_chars': len(answer),
        },
        'files': [
            {'name': _clip(item.get('name'), MAX_FILE_NAME_CHARS), 'format': str(item.get('format') or ''),
             'state': item.get('state')}
            for item in files[:MAX_FILES_SHOWN]
        ],
        'files_are_excerpt': len(files) > MAX_FILES_SHOWN,
        'total_files': len(files),
        'open_actions': [kind for kind in OPEN_ACTION_KINDS if kind in set(open_actions or ())],
        'recent_user_messages': [
            _clip(message, MAX_RECENT_USER_MESSAGE_CHARS)
            for message in list(recent_user_messages or [])[-MAX_RECENT_USER_MESSAGES:]
            if str(message or '').strip()
        ],
        'saved_memories': _saved_memory_view(saved_memories) if options.saved_memories else [],
    }
    if work_summary:
        payload['work_done'] = _clip(work_summary, MAX_WORK_SUMMARY_CHARS)
    return payload


def validate_follow_through_reply(reply, *, options, saved_memory_ids):
    """Return ``(follow_ups, memory_changes, findings)`` for one parsed reply.

    Valid items are kept; each invalid item adds a finding with its code and position.
    """
    findings = []
    if not isinstance(reply, dict):
        return [], [], [{'code': FINDING_REPLY_NOT_JSON, 'at': ''}]
    raw_follow_ups = reply.get('follow_ups')
    raw_changes = reply.get('memory_changes')
    if not isinstance(raw_follow_ups, list) or not isinstance(raw_changes, list):
        return [], [], [{'code': FINDING_REPLY_NOT_JSON, 'at': ''}]

    follow_ups = []
    if raw_follow_ups and not options.follow_ups:
        findings.append({'code': FINDING_FOLLOW_UPS_NOT_ALLOWED, 'at': 'follow_ups'})
    else:
        if len(raw_follow_ups) > MAX_FOLLOW_UPS:
            findings.append({'code': FINDING_TOO_MANY_FOLLOW_UPS, 'at': 'follow_ups'})
        for index, item in enumerate(raw_follow_ups[:MAX_FOLLOW_UPS]):
            at = f'follow_ups[{index}]'
            if not isinstance(item, dict):
                findings.append({'code': FINDING_REPLY_NOT_JSON, 'at': at})
                continue
            text = ' '.join(str(item.get('text') or '').split())
            basis = item.get('basis')
            if not text:
                findings.append({'code': FINDING_FOLLOW_UP_EMPTY, 'at': at})
            elif len(text) > MAX_FOLLOW_UP_CHARS:
                findings.append({'code': FINDING_FOLLOW_UP_TOO_LONG, 'at': at})
            elif basis not in FOLLOW_UP_BASES:
                findings.append({'code': FINDING_FOLLOW_UP_BASIS_INVALID, 'at': at})
            elif text.lower() not in {entry['text'].lower() for entry in follow_ups}:
                follow_ups.append({'text': text, 'basis': basis})

    changes = []
    if raw_changes and not options.memory_suggestions:
        findings.append({'code': FINDING_MEMORY_CHANGES_NOT_ALLOWED, 'at': 'memory_changes'})
        return follow_ups, [], findings
    if len(raw_changes) > MAX_MEMORY_CHANGES:
        findings.append({'code': FINDING_TOO_MANY_MEMORY_CHANGES, 'at': 'memory_changes'})
    targeted = set()
    for index, item in enumerate(raw_changes[:MAX_MEMORY_CHANGES]):
        at = f'memory_changes[{index}]'
        if not isinstance(item, dict):
            findings.append({'code': FINDING_REPLY_NOT_JSON, 'at': at})
            continue
        action = item.get('action')
        memory_type = item.get('memory_type')
        value = ' '.join(str(item.get('value') or '').split())
        memory_id = str(item.get('memory_id') or '').strip()
        if action not in MEMORY_ACTIONS:
            findings.append({'code': FINDING_MEMORY_ACTION_INVALID, 'at': at})
        elif memory_type not in MEMORY_TYPES:
            findings.append({'code': FINDING_MEMORY_TYPE_INVALID, 'at': at})
        elif action != 'remove' and not value:
            findings.append({'code': FINDING_MEMORY_VALUE_EMPTY, 'at': at})
        elif len(value) > MAX_MEMORY_VALUE_CHARS:
            findings.append({'code': FINDING_MEMORY_VALUE_TOO_LONG, 'at': at})
        elif action == 'add' and memory_id:
            findings.append({'code': FINDING_MEMORY_TARGET_NOT_ALLOWED, 'at': at})
        elif action != 'add' and not memory_id:
            findings.append({'code': FINDING_MEMORY_TARGET_REQUIRED, 'at': at})
        elif action != 'add' and (memory_id not in saved_memory_ids or memory_id in targeted):
            findings.append({'code': FINDING_MEMORY_TARGET_UNKNOWN, 'at': at})
        else:
            if memory_id:
                targeted.add(memory_id)
            changes.append({
                'action': action, 'memory_type': memory_type,
                'value': value if action != 'remove' else '',
                'memory_id': memory_id,
            })
    return follow_ups, changes, findings


def _findings_message(findings):
    lines = ['Your reply had these problems. Return the whole JSON object again with them fixed.']
    for finding in findings:
        where = f' at {finding["at"]}' if finding.get('at') else ''
        lines.append(f'- {finding["code"]}{where}: {FINDING_MESSAGES.get(finding["code"], "")}')
    return '\n'.join(lines)


def _parse_reply(response):
    try:
        return json.loads(response.choices[0].message.content or '')
    except (AttributeError, IndexError, TypeError, ValueError):
        return None


def _usage_dict(response):
    usage = getattr(response, 'usage', None)
    if usage is None:
        return {}
    return {
        'prompt_tokens': getattr(usage, 'prompt_tokens', 0) or 0,
        'completion_tokens': getattr(usage, 'completion_tokens', 0) or 0,
        'total_tokens': getattr(usage, 'total_tokens', 0) or 0,
        'request_count': 1,
    }


def generate_follow_through(
    create_completion, model, *, user_message, answer, saved_memories, options,
    recent_user_messages=None, work_summary=None, files=None, open_actions=None, log_context=None,
):
    """Ask once, and once more with typed findings when the reply has any.

    Returns ``{'follow_ups': [...], 'memory_changes': [...], 'findings': [...], 'usage': {...}}``.
    A failed call returns empty lists: the answer is already delivered and never waits on this.
    """
    result = {'follow_ups': [], 'memory_changes': [], 'findings': [], 'usage': {}}
    if not options.any or not callable(create_completion) or not str(answer or '').strip():
        return result
    log_context = dict(log_context or {})
    saved_memory_ids = {
        str(item.get('id')) for item in saved_memories or [] if isinstance(item, dict) and item.get('id')
    } if options.memory_suggestions else set()
    payload = build_follow_through_input(
        user_message=user_message, answer=answer, saved_memories=saved_memories, options=options,
        recent_user_messages=recent_user_messages, work_summary=work_summary,
        files=files, open_actions=open_actions,
    )
    messages = [
        {'role': 'system', 'content': FOLLOW_THROUGH_INSTRUCTIONS},
        {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
    ]
    started = time.monotonic()
    attempts = 0
    usage_total = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0, 'request_count': 0}
    try:
        while True:
            attempts += 1
            response = create_completion(
                model=model,
                messages=messages,
                response_format={'type': 'json_schema', 'json_schema': {
                    'name': 'follow_through', 'strict': True, 'schema': FOLLOW_THROUGH_SCHEMA,
                }},
                max_completion_tokens=FOLLOW_THROUGH_REPLY_TOKENS,
            )
            for key, value in _usage_dict(response).items():
                usage_total[key] += value
            reply = _parse_reply(response)
            follow_ups, changes, findings = validate_follow_through_reply(
                reply, options=options, saved_memory_ids=saved_memory_ids,
            )
            if not findings or attempts > FOLLOW_THROUGH_CORRECTIONS:
                break
            content = getattr(response.choices[0].message, 'content', '') if response and response.choices else ''
            messages = [
                *messages,
                {'role': 'assistant', 'content': content or ''},
                {'role': 'user', 'content': _findings_message(findings)},
            ]
    except Exception as error:
        log_event(
            '[FOLLOW_THROUGH] The follow-up and memory pass failed; the answer is delivered without it.',
            extra={**log_context, 'error_type': type(error).__name__, 'attempts': attempts},
            level=logging.WARNING,
        )
        # A first reply that arrived was still paid for.
        result['usage'] = usage_total if usage_total['request_count'] else {}
        return result

    result.update(follow_ups=follow_ups, memory_changes=changes, findings=findings, usage=usage_total)
    log_event(
        '[FOLLOW_THROUGH] Generated follow-ups and memory changes.',
        extra={
            **log_context,
            'attempts': attempts,
            'follow_up_count': len(follow_ups),
            'memory_change_count': len(changes),
            'answer_is_excerpt': payload['answer']['text_is_excerpt'],
            'file_count': payload['total_files'],
            'open_action_kinds': payload['open_actions'],
            'finding_codes': sorted({finding['code'] for finding in findings}),
            'elapsed_ms': int((time.monotonic() - started) * 1000),
        },
        level=logging.WARNING if findings else logging.INFO,
    )
    return result


# --- Changing memories, only on the person's decision -------------------------------------------------------------

class MemoryChangeError(ValueError):
    """A memory change that cannot be applied as asked, with a closed code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _apply_change(store, entry, *, conversation_id, value=None):
    """Make one change in the store; return the fields the entry keeps for an undo."""
    scope_type, scope_id = entry['scope_type'], entry['scope_id']
    action = entry['action']
    new_value = ' '.join(str(value if value is not None else entry.get('value') or '').split())
    if action != 'remove' and not new_value:
        raise MemoryChangeError('memory_value_empty')
    if len(new_value) > MAX_MEMORY_VALUE_CHARS:
        raise MemoryChangeError('memory_value_too_long')
    if action == 'add':
        item = store.set_fact(
            scope_type=scope_type, scope_id=scope_id, value=new_value,
            conversation_id=conversation_id, memory_type=entry['memory_type'],
        )
        return {'value': new_value, 'memory_id': item.get('id')}
    existing = store.get_fact_item(scope_id, entry['memory_id'])
    if existing is None or existing.get('scope_type') != scope_type:
        raise MemoryChangeError('memory_target_missing')
    previous = {
        'previous_value': existing.get('value'),
        'previous_memory_type': existing.get('memory_type'),
    }
    if action == 'update':
        store.update_fact(scope_id, entry['memory_id'], value=new_value, memory_type=entry['memory_type'])
        return {**previous, 'value': new_value}
    store.delete_fact(scope_id, entry['memory_id'])
    return previous


def _revert_change(store, entry, *, conversation_id):
    scope_type, scope_id = entry['scope_type'], entry['scope_id']
    action = entry['action']
    if action == 'add':
        store.delete_fact(scope_id, entry['memory_id'])
        return {}
    if action == 'update':
        existing = store.get_fact_item(scope_id, entry['memory_id'])
        if existing is None:
            raise MemoryChangeError('memory_target_missing')
        store.update_fact(
            scope_id, entry['memory_id'],
            value=entry.get('previous_value'), memory_type=entry.get('previous_memory_type') or 'fact',
        )
        return {}
    # A removed memory comes back as a new item with the value and type it had.
    item = store.set_fact(
        scope_type=scope_type, scope_id=scope_id, value=entry.get('previous_value') or '',
        conversation_id=conversation_id, memory_type=entry.get('previous_memory_type') or 'fact',
    )
    return {'memory_id': item.get('id')}


def build_follow_through_metadata(generated, *, saved_memories, scope_type, scope_id):
    """Return ``metadata.follow_through`` for a checked reply, or None when it has nothing.

    Every memory change is an offer. This has no access to the memory store: an update or a
    removal shows the value it was offered against, from ``saved_memories``.
    """
    current = {
        str(item['id']): item for item in saved_memories or [] if isinstance(item, dict) and item.get('id')
    }
    follow_ups = [
        {'id': _new_id(), 'text': item['text'], 'basis': item['basis']}
        for item in generated.get('follow_ups') or []
    ]
    memory = []
    for change in generated.get('memory_changes') or []:
        entry = {
            'id': _new_id(),
            'action': change['action'],
            'memory_type': change['memory_type'],
            'value': change['value'],
            'memory_id': change['memory_id'] or None,
            'scope_type': scope_type,
            'scope_id': scope_id,
            'status': STATUS_SUGGESTED,
            'updated_at': _now_iso(),
        }
        existing = current.get(change['memory_id']) if entry['action'] != 'add' else None
        if existing is not None:
            entry['previous_value'] = existing.get('value')
            entry['previous_memory_type'] = existing.get('memory_type')
        memory.append(entry)
    if not follow_ups and not memory:
        return None
    return {
        'version': FOLLOW_THROUGH_VERSION,
        'follow_ups': follow_ups,
        'memory': memory,
    }


def apply_memory_decision(entry, decision, *, store, conversation_id, value=None):
    """Apply a person's decision on one memory entry; return the updated entry.

    ``decision`` is ``save`` (a suggestion, optionally with an edited value), ``dismiss``
    (a suggestion) or ``undo`` (a saved change). Anything else raises MemoryChangeError.
    """
    entry = dict(entry)
    status = entry.get('status')
    if decision == 'save':
        if status not in (STATUS_SUGGESTED, STATUS_UNDONE):
            raise MemoryChangeError('memory_decision_not_allowed')
        offered_value = entry.get('value')
        entry.update(_apply_change(store, entry, conversation_id=conversation_id, value=value))
        entry['status'] = STATUS_SAVED
        entry['edited'] = value is not None and entry.get('value') != offered_value
    elif decision == 'dismiss':
        if status not in (STATUS_SUGGESTED, STATUS_UNDONE):
            raise MemoryChangeError('memory_decision_not_allowed')
        entry['status'] = STATUS_DISMISSED
    elif decision == 'undo':
        if status != STATUS_SAVED:
            raise MemoryChangeError('memory_decision_not_allowed')
        entry.update(_revert_change(store, entry, conversation_id=conversation_id))
        entry['status'] = STATUS_UNDONE
    else:
        raise MemoryChangeError('memory_decision_invalid')
    entry['updated_at'] = _now_iso()
    return entry


def run_turn_follow_through(
    create_completion, model, *, options, user_message, answer, conversation_id,
    scope_type=None, scope_id=None, store=None, recent_user_messages=None, work_summary=None,
    files=None, open_actions=None, log_context=None,
):
    """The whole pass for one turn: read the saved memories, ask, and return what to offer.

    ``open_actions`` is called here, and returns the kinds of card on the answer that have their
    own buttons. When a card cannot be read the pass is left out: it is never told a guess.

    Returns ``(metadata or None, usage)``. It reads the memory store and never writes to it.
    Never raises: a turn's answer does not depend on it.
    """
    log_context = {**(log_context or {}), 'conversation_id': conversation_id}
    if not options.any:
        return None, {}
    try:
        kinds = open_actions() if open_actions is not None else None
        saved_memories = []
        if options.saved_memories:
            if store is None:
                from semantic_kernel_fact_memory_store import FactMemoryStore

                store = FactMemoryStore()
            saved_memories = store.list_facts(scope_type=scope_type, scope_id=scope_id)
        generated = generate_follow_through(
            create_completion, model, user_message=user_message, answer=answer,
            saved_memories=saved_memories, options=options,
            recent_user_messages=recent_user_messages, work_summary=work_summary,
            files=files, open_actions=kinds, log_context=log_context,
        )
        metadata = build_follow_through_metadata(
            generated, saved_memories=saved_memories, scope_type=scope_type, scope_id=scope_id,
        )
        return metadata, generated.get('usage') or {}
    except Exception as error:
        log_event(
            '[FOLLOW_THROUGH] The follow-up and memory pass could not run; the answer is delivered without it.',
            extra={**log_context, 'error_type': type(error).__name__},
            level=logging.WARNING,
        )
        return None, {}


# --- A person's decision on a memory entry ----------------------------------------------

class MemoryDecisionError(Exception):
    """A decision that cannot be made, with a closed code and an HTTP status."""

    def __init__(self, code, status):
        super().__init__(code)
        self.code = code
        self.status = status


def decide_memory_change(user_id, conversation_id, message_id, change_id, decision, value=None):
    """Save, dismiss or undo one memory entry on the person's own assistant message.

    The conversation must be the person's private one, and the entry's memory scope is
    authorized again before anything is written. The message is replaced only if nobody
    changed it since it was read. Returns ``(entry, follow_through)``.
    """
    # Storage and authorization are resolved when a decision is made, not at import.
    from azure.core import MatchConditions
    from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceNotFoundError

    from config import cosmos_conversations_container, cosmos_messages_container
    from functions_orchestration_memory import OrchestrationMemoryError, validate_memory_context
    from functions_settings import get_settings, get_user_settings
    from semantic_kernel_fact_memory_store import FactMemoryStore

    settings = get_settings()
    if not settings.get('enable_fact_memory_plugin', False):
        raise MemoryDecisionError('memory_disabled', 403)
    if value is not None and not isinstance(value, str):
        raise MemoryDecisionError('memory_value_invalid', 400)
    try:
        conversation = cosmos_conversations_container.read_item(item=conversation_id, partition_key=conversation_id)
        message = cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError as error:
        raise MemoryDecisionError('message_not_found', 404) from error
    if message.get('conversation_id') != conversation_id or message.get('role') != 'assistant':
        raise MemoryDecisionError('message_not_found', 404)
    follow_through = (message.get('metadata') or {}).get(FOLLOW_THROUGH_METADATA_KEY)
    entries = follow_through.get('memory') if isinstance(follow_through, dict) else None
    index = next(
        (position for position, entry in enumerate(entries or [])
         if isinstance(entry, dict) and entry.get('id') == change_id),
        None,
    )
    if index is None:
        raise MemoryDecisionError('memory_change_not_found', 404)
    entry = entries[index]
    try:
        validate_memory_context(
            conversation, user_id, scope={'type': entry.get('scope_type'), 'id': entry.get('scope_id')},
        )
    except OrchestrationMemoryError as error:
        raise MemoryDecisionError(error.code or 'memory_scope_unavailable', 403) from error
    if conversation.get('converted_to_collaboration_at'):
        raise MemoryDecisionError('memory_scope_unavailable', 403)
    if decision == 'save':
        # An offer left on screen from before suggestions were turned off is not saved.
        if not memory_suggestions_on(settings, (get_user_settings(user_id) or {}).get('settings')):
            raise MemoryDecisionError('memory_suggestions_off', 403)
    try:
        updated = apply_memory_decision(
            entry, decision, store=FactMemoryStore(), conversation_id=conversation_id, value=value,
        )
    except MemoryChangeError as error:
        status = 409 if error.code in ('memory_decision_not_allowed', 'memory_target_missing') else 400
        raise MemoryDecisionError(error.code, status) from error
    entries[index] = updated
    try:
        cosmos_messages_container.replace_item(
            item=message_id, body=message, etag=message.get('_etag'),
            match_condition=MatchConditions.IfNotModified,
        )
    except CosmosAccessConditionFailedError as error:
        # The memory itself changed; the message is read again so the person sees the change.
        log_event(
            '[FOLLOW_THROUGH] A memory decision was made but its message changed first.',
            extra={'conversation_id': conversation_id, 'decision': decision},
            level=logging.WARNING,
        )
        raise MemoryDecisionError('message_changed', 409) from error
    log_event(
        '[FOLLOW_THROUGH] Applied a memory decision.',
        extra={
            'conversation_id': conversation_id, 'decision': decision, 'action': updated.get('action'),
            'memory_type': updated.get('memory_type'), 'status': updated.get('status'),
            'edited': bool(updated.get('edited')),
        },
        level=logging.INFO,
    )
    return updated, follow_through
