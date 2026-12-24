# functions_workflow_assist_operations.py
"""
Handles, the model's view of a draft, and the operations the AI workflow assistant may apply.

Version: 0.261.208
Implemented in: 0.261.208

The model never sees a raw document, reference, agent, endpoint, task, node or rule ID (roadmap
gotcha 28). Everything it may name has a request-local handle: ``task_N``, ``node_N``, ``agent_N``,
``model_N``, ``alert_N``, ``doc_N`` and ``ref_N``, plus the alias of each shared reference. The
server maps handles back and refuses anything else.

The model answers with a closed JSON envelope. Its operations come from a fixed allowlist, and each
one is checked against its own schema before anything is applied. ``apply_assist_operations`` then
applies them to a deep copy of the editor draft, structurally and without normalization, so the
candidate differs from the draft only where an operation changed it (gotcha 25).

Every error message here is server-authored. None echoes model output, a handle the model sent,
or document text, because the messages feed the correction round and the logs.

It imports nothing that reaches Azure, so it loads cheaply in tests and in the assistant core.
"""

import copy
import json
import re
import uuid

from jsonschema import Draft202012Validator
from functions_assist_diagnostics import ASSIST_DIAGNOSTIC_LIMIT

from functions_workflow_alert_authoring import alert_rule_properties
from functions_workflow_alerts import normalize_alert_rule, normalize_alert_flag
from functions_workflow_assist_editor import (
    WORKFLOW_ALIAS_PATTERN,
    WORKFLOW_REFERENCE_SCOPES,
    WORKFLOW_SCHEDULE_DAYS,
    WORKFLOW_SCHEDULE_FREQUENCIES,
    WORKFLOW_SCHEDULE_UNITS,
    create_workflow_task,
    index_workflow_flow,
    js_trim,
    js_truthy,
    safe_workflow_alias,
    same_editor_value,
    workflow_alert_config,
    workflow_schedule_for_editor,
)
from functions_workflow_assist_steps import StepOperations, flow_steps_view, repeat_round_limit, step_operation_schemas
from functions_workflow_definitions import WorkflowAlertValidationError, WorkflowPublicValidationError
from functions_workflow_configuration import (
    WORKFLOW_CAPABILITY_IDS, WORKFLOW_VISUAL_REQUIREMENTS, WorkflowConfigurationError,
    normalize_chat_execution, normalize_results_delivery,
)
from functions_workflow_document_selection import (
    FILE_TYPES, MAX_RECENT_WINDOW_MINUTES, filter_schema, normalize_document_selection,
)
from functions_workflow_merge_schema import workflow_merge_options_schema
from functions_workflow_schedules import (
    normalize_workflow_calendar_draft,
    enforce_workflow_schedule_minimum,
    normalize_workflow_schedule,
    workflow_schedule_minimum_applies,
    workflow_schedule_timezones,
)


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

ASSIST_MAX_TASKS = 100
ASSIST_MAX_REFERENCES = 100
ASSIST_MAX_OPERATIONS = 64
ASSIST_MAX_TARGET_DOCUMENTS = 50
ASSIST_REPLY_MAX_LENGTH = 1500
ASSIST_WORKFLOW_NAME_MAX_LENGTH = 200
ASSIST_WORKFLOW_DESCRIPTION_MAX_LENGTH = 4000
ASSIST_TASK_NAME_MAX_LENGTH = 120
ASSIST_TASK_INSTRUCTIONS_MAX_LENGTH = 12000
ASSIST_ALERT_MAX_RULES = 20
ASSIST_ALERT_NAME_MAX_LENGTH = 120
ASSIST_ALERT_VALUE_MAX_LENGTH = 400
ASSIST_ALERT_MAX_VALUES = 25
ASSIST_ALERT_REGEX_MAX_LENGTH = 200
ASSIST_ALERT_PROMPT_MAX_LENGTH = 2000
ASSIST_ALERT_FIELD_MAX_LENGTH = 256
ASSIST_TIMEZONE_MAX_LENGTH = 64
ASSIST_REFERENCE_ID_MAX_LENGTH = 128
ASSIST_ALIAS_MAX_LENGTH = 64
# A known ID shorter than this is too generic to recognize inside a label.
ASSIST_MIN_SCRUBBED_ID_LENGTH = 8
ASSIST_SCRUB_PREFIX_LENGTH = 24

ASSIST_OUTCOMES = ('changed', 'explained', 'question')
ASSIST_ALERT_SEVERITIES = ('info', 'low', 'medium', 'high', 'critical')
ASSIST_ALERT_DELIVERIES = ('default', 'notify_only', 'popup')
ASSIST_ALERT_SCOPES = ('final', 'any_task', 'task')
ASSIST_ALERT_PRIORITIES = ('low', 'medium', 'high')
ASSIST_ALERT_CONDITIONS = (
    'run_status', 'task_status', 'text_match', 'record_value', 'file_sync', 'model_evaluation', 'agent_signal', 'no_output',
)
ASSIST_ALERT_RUN_STATUSES = ('completed', 'failed', 'cancelled', 'completed_with_task_errors')
ASSIST_ALERT_TASK_STATUSES = ('succeeded', 'failed')
ASSIST_ALERT_TEXT_MODES = ('contains_any', 'contains_all', 'not_contains', 'regex')
# Conditions that read run-level facts. The editor resets their scope to final when one is chosen
# (WORKFLOW_ALERT_SCOPELESS_CONDITIONS in workflowAlerts.ts), so the assistant only writes final.
ASSIST_SCOPELESS_CONDITIONS = frozenset({'run_status', 'file_sync', 'agent_signal'})

HANDLE_PATTERN = r'^[A-Za-z][A-Za-z0-9_-]{0,63}$'
TASK_HANDLE_PATTERN = r'^(task|new)_[1-9][0-9]{0,2}$'
NEW_TASK_KEY_PATTERN = r'^new_[1-9][0-9]{0,2}$'
TASK_POSITION_PATTERN = r'^((task|new)_[1-9][0-9]{0,2}|start)$'
AGENT_HANDLE_PATTERN = r'^agent_[1-9][0-9]{0,3}$'
MODEL_HANDLE_PATTERN = r'^model_[1-9][0-9]{0,3}$'
WORKFLOW_MODEL_HANDLE_PATTERN = r'^(model_[1-9][0-9]{0,3}|default_model)$'
ALERT_HANDLE_PATTERN = r'^alert_[1-9][0-9]?$'
TIME_OF_DAY_PATTERN = r'^([01][0-9]|2[0-3]):[0-5][0-9]$'
TEXT_PATTERN = r'\S'
_HANDLE_PATTERNS = frozenset({
    HANDLE_PATTERN, TASK_HANDLE_PATTERN, NEW_TASK_KEY_PATTERN, TASK_POSITION_PATTERN, AGENT_HANDLE_PATTERN,
    MODEL_HANDLE_PATTERN, WORKFLOW_MODEL_HANDLE_PATTERN, ALERT_HANDLE_PATTERN,
})

# A user's reference alias that looks like a server handle is shown under a server handle instead.
_RESERVED_HANDLE = re.compile(r'(?:task|new|node|ref|doc|conv|conv_ref|agent|model|alert|shared|recipient)_[0-9]+|default_model', re.IGNORECASE)
# C0 controls other than tab, line feed and carriage return, plus DEL.
_CONTROL_CHARACTERS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_LINE_BREAKS = re.compile(r'[\r\n\u0085\u2028\u2029]')


class AssistApplyError(Exception):
    """The model's operations cannot be applied. ``messages`` are server-authored and content-free."""

    def __init__(self, messages, *, diagnostics=()):
        self.messages = [str(message) for message in messages]
        self.diagnostics = list(diagnostics)[:ASSIST_DIAGNOSTIC_LIMIT]
        super().__init__('; '.join(self.messages))


class _OperationError(Exception):
    def __init__(self, message, rule='operation_invalid'):
        super().__init__(message)
        self.message = message
        self.rule = rule


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _string(value):
    return value if isinstance(value, str) else ''


def model_text(value, label, max_length, *, multiline=False, required=True):
    """Check one piece of model-written text and return it trimmed, or raise ``_OperationError``."""
    if not isinstance(value, str):
        raise _OperationError(f'{label} must be text.', 'text_invalid')
    text = js_trim(value)
    if required and not text:
        raise _OperationError(f'{label} must not be blank.', 'required_value')
    if len(text) > max_length:
        raise _OperationError(f'{label} must be {max_length} characters or fewer.', 'text_too_long')
    if _CONTROL_CHARACTERS.search(text):
        raise _OperationError(f'{label} must not contain control characters.', 'text_invalid')
    if not multiline and _LINE_BREAKS.search(text):
        raise _OperationError(f'{label} must be a single line.', 'text_multiline')
    return text


def clean_reply(value):
    """The model's reply as display text: control characters other than line breaks and tabs removed."""
    return js_trim(_CONTROL_CHARACTERS.sub('', _string(value)))


def _list_of_strings(value):
    if isinstance(value, str):
        return [value] if value else []
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str) and item]


def collect_known_ids(*values, exclude_keys=('model_id',)):
    """Every string held under an ``id``, ``*_id`` or ``*_ids`` key, for recognizing IDs in labels.

    Model IDs are deployment names the model may see, so they are skipped.
    """
    found = set()
    stack = list(values)
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, item in node.items():
                if isinstance(item, (dict, list)):
                    stack.append(item)
                if not isinstance(key, str) or key in exclude_keys:
                    continue
                if key == 'id' or key.endswith('_id') or key.endswith('_ids'):
                    if isinstance(item, str) and item:
                        found.add(item)
                    elif isinstance(item, list):
                        found.update(entry for entry in item if isinstance(entry, str) and entry)
        elif isinstance(node, list):
            stack.extend(node)
    return found


class IdMatcher:
    """Recognizes a known ID, or a sanitized or truncated form of one, inside free text."""

    def __init__(self, known_ids):
        needles = set()
        for identifier in known_ids:
            if not isinstance(identifier, str) or len(identifier) < ASSIST_MIN_SCRUBBED_ID_LENGTH:
                continue
            sanitized = re.sub(r'[^A-Za-z0-9_-]+', '_', identifier)
            for form in (identifier, sanitized):
                needles.add(form.casefold())
                if len(form) > ASSIST_SCRUB_PREFIX_LENGTH:
                    needles.add(form[:ASSIST_SCRUB_PREFIX_LENGTH].casefold())
        self._needles = sorted(needles, key=len, reverse=True)

    def contains_id(self, text):
        folded = _string(text).casefold()
        return any(needle in folded for needle in self._needles)


# ---------------------------------------------------------------------------
# Document identities
# ---------------------------------------------------------------------------
# An identity is ``(scope_type, scope_id, document_id)`` with a personal scope keyed by the owner's
# user ID. A document whose scope cannot be known is ``('unknown', '', document_id)``: the model may
# see it, but the assistant cannot place it anywhere else.

UNKNOWN_SCOPE = 'unknown'


def reference_identity(reference, user_id):
    """The identity of a ``reference_inputs`` entry, scoped as the editor would save it."""
    scope_type = reference.get('scope_type')
    scope_type = scope_type if isinstance(scope_type, str) and scope_type in WORKFLOW_REFERENCE_SCOPES else 'personal'
    scope_id = user_id if scope_type == 'personal' else _string(reference.get('scope_id'))
    return (scope_type, scope_id, _string(reference.get('document_id')))


def _action_scope(action, user_id):
    """The scope every document of a ``document_action`` shares, or ``None`` when it is unknown.

    ``evidenceFromAction`` reads the first group or public workspace ID; with more than one, which
    document belongs to which is unknown, so the assistant treats the scope as unknown.
    """
    scope_type = action.get('doc_scope')
    if scope_type == 'personal':
        return ('personal', user_id)
    if scope_type not in ('group', 'public'):
        return None
    field = 'active_group_ids' if scope_type == 'group' else 'active_public_workspace_id'
    raw = action.get(field)
    if not isinstance(raw, list):
        return None
    scope_ids = [item for item in raw if isinstance(item, str) and item]
    if len(set(scope_ids)) != 1:
        return None
    return (scope_type, scope_ids[0])


def action_document_identities(action, user_id):
    """The identities of a ``document_action``'s selected documents, in order and without repeats."""
    if not isinstance(action, dict):
        return []
    if isinstance(action.get('document_sources'), list):
        return [(source['scope_type'], source.get('scope_id') or user_id, source['document_id'])
                for source in action['document_sources']]
    document_ids = action.get('document_ids')
    if not isinstance(document_ids, list):
        return []
    scope = _action_scope(action, user_id)
    identities = []
    for document_id in document_ids:
        if not isinstance(document_id, str) or not document_id:
            continue
        identity = (scope[0], scope[1], document_id) if scope else (UNKNOWN_SCOPE, '', document_id)
        if identity not in identities:
            identities.append(identity)
    return identities


def document_action_mode(action):
    """``actionMode`` (WorkflowTaskFields.tsx): how the editor presents a task's document action."""
    if not isinstance(action, dict) or action.get('type') == 'none':
        return 'none'
    action_type = action.get('type')
    if action_type == 'analyze':
        return 'current_item' if action.get('target_mode') == 'current_item' else 'analyze'
    if action_type == 'comparison':
        return 'comparison'
    if action_type == 'search':
        document_ids = action.get('document_ids')
        return 'search_selected' if action.get('search_mode') == 'selected' or isinstance(document_ids, list) and document_ids else 'search_relevance'
    if action_type in ('merge', 'choose'):
        return action_type
    return 'preserve'


def _selection_scope(identities):
    """``documentActionScope`` over identities."""
    scope_types = {identity[0] for identity in identities}
    group_ids = []
    public_ids = []
    for scope_type, scope_id, _document_id in identities:
        target = group_ids if scope_type == 'group' else public_ids if scope_type == 'public' else None
        if target is not None and scope_id and scope_id not in target:
            target.append(scope_id)
    doc_scope = identities[0][0] if len(scope_types) == 1 and identities else 'all'
    return doc_scope, group_ids, public_ids


def document_action_from_selection(action_type, identities, *, relevance=False, analysis_mode='combined'):
    """``documentActionFromSelection`` for known-scope identities."""
    if action_type == 'search' and relevance:
        return {
            'type': 'search', 'doc_scope': 'all', 'active_group_ids': [], 'active_public_workspace_id': [],
            'document_ids': [], 'target_mode': 'selected', 'analysis_mode': analysis_mode,
        }
    doc_scope, group_ids, public_ids = _selection_scope(identities)
    return {
        'type': action_type, 'doc_scope': doc_scope, 'active_group_ids': group_ids,
        'active_public_workspace_id': public_ids, 'document_ids': [identity[2] for identity in identities],
        'target_mode': 'selected', 'analysis_mode': analysis_mode,
        **({'search_mode': 'selected'} if action_type == 'search' else {}),
    }


def comparison_action_from_selection(left, right):
    """``comparisonActionFromSelection`` for known-scope identities."""
    identities = [left, *right]
    doc_scope, group_ids, public_ids = _selection_scope(identities)
    return {
        'type': 'comparison', 'doc_scope': doc_scope, 'active_group_ids': group_ids,
        'active_public_workspace_id': public_ids, 'document_ids': [identity[2] for identity in identities],
        'target_mode': 'selected', 'analysis_mode': 'combined', 'left_document_id': left[2],
        'right_document_ids': [identity[2] for identity in right],
    }


# ---------------------------------------------------------------------------
# Handles
# ---------------------------------------------------------------------------

def _rows(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def is_structured_draft(draft):
    """Whether a draft is a v3 flow, which the assistant may not restructure."""
    version = draft.get('definition_version') if isinstance(draft, dict) else None
    return _is_int(version) and version == 3 or isinstance(version, float) and version == 3.0


def _agent_key(agent):
    return (
        _string(agent.get('id')), agent.get('is_global') is True, agent.get('is_group') is True,
        _string(agent.get('group_id')),
    )


def request_document_identity(reference, user_id):
    """The identity of a `#` document authorized by ``resolve_scope_references``."""
    scope = reference.get('scope') if isinstance(reference.get('scope'), dict) else {}
    scope_type = scope.get('kind')
    scope_id = user_id if scope_type == 'personal' else _string(scope.get('id'))
    return (scope_type, scope_id, _string(reference.get('id')))


class AssistHandles:
    """Request-local handles for everything the model may name, and the maps back to IDs.

    ``draft`` is the parsed editor draft, ``options`` the editor options for the caller
    (``get_workflow_editor_options``), and ``request_documents`` the `#` documents
    ``resolve_scope_references`` authorized for this request, in request order. Handles are
    only meaningful within one request.
    """

    def __init__(self, draft, *, user_id, options=None, request_documents=(), request_conversations=()):
        self.user_id = user_id
        self.options = options if isinstance(options, dict) else {}
        self.structured = is_structured_draft(draft)
        request_documents = [item for item in request_documents if isinstance(item, dict)]
        request_conversations = [item for item in request_conversations if isinstance(item, dict)]
        self.matcher = IdMatcher(
            collect_known_ids(draft, self.options, request_documents, request_conversations) | {user_id}
        )
        self._by_handle = {}
        self.recipients = []
        delivery_options = self.options.get('results_delivery') or {}
        for position, recipient in enumerate(_rows(delivery_options.get('recipient_choices')), start=1):
            if not _string(recipient.get('id')):
                continue
            handle = f'recipient_{position}'
            self.recipients.append((handle, recipient))
            self._register(handle, ('recipient', recipient))
        self.workspaces = []
        self.workspace_handles = {}
        for position, workspace in enumerate(self.options.get('document_workspaces', [
            {'scope_type': 'personal', 'name': 'My workspace'},
        ]), start=1):
            handle = f'workspace_{position}'
            self.workspaces.append((handle, workspace))
            self.workspace_handles[(workspace['scope_type'], workspace.get('scope_id') or '')] = handle
            self._register(handle, ('workspace', workspace))

        self.task_handles = {}
        for position, task in enumerate(_rows(draft.get('tasks')), start=1):
            handle = f'task_{position}'
            self.task_handles[task['id']] = handle
            self._register(handle, ('task', task['id']))

        self.flow_index = index_workflow_flow(draft) if self.structured else None
        self.node_handles = {}
        for position, node_id in enumerate((self.flow_index or {}).get('order') or (), start=1):
            handle = f'node_{position}'
            self.node_handles[node_id] = handle
            self._register(handle, ('node', node_id))

        self.agents = []
        self.agent_handles = {}
        for position, agent in enumerate(_rows(self.options.get('agents')), start=1):
            if not _string(agent.get('id')):
                continue
            handle = f'agent_{position}'
            self.agents.append((handle, agent))
            self.agent_handles.setdefault(_agent_key(agent), handle)
            self._register(handle, ('agent', agent))

        self.models = []
        self.model_handles = {}
        for position, model in enumerate(_rows(self.options.get('models')), start=1):
            if not _string(model.get('endpoint_id')) or not _string(model.get('model_id')):
                continue
            handle = f'model_{position}'
            self.models.append((handle, model))
            self.model_handles.setdefault((
                model['endpoint_id'], model['model_id'],
                _string(model.get('scope_type')), _string(model.get('scope_id')),
            ), handle)
            self._register(handle, ('model', model))
        default_model = self.options.get('default_model')
        self.default_model = default_model if isinstance(default_model, dict) and default_model.get('valid') is True else None
        if self.default_model is not None:
            self._register('default_model', ('default_model', self.default_model))

        self.alert_handles = []
        for position, _rule in enumerate(workflow_alert_config(draft)['alert_rules'], start=1):
            handle = f'alert_{position}'
            self.alert_handles.append(handle)
            self._register(handle, ('alert', position - 1))

        # References show under their alias when it is safe to show, else as shared_N.
        self.reference_handles = {}
        self.reference_names = {}
        self.documents = {}
        self.identity_handles = {}
        references = _rows(draft.get('reference_inputs'))
        folded_aliases = {}
        for reference in references:
            name = reference.get('name')
            if isinstance(name, str):
                folded_aliases[name.casefold()] = folded_aliases.get(name.casefold(), 0) + 1
        for position, reference in enumerate(references, start=1):
            name = reference.get('name')
            safe = (
                isinstance(name, str) and WORKFLOW_ALIAS_PATTERN.fullmatch(name)
                and not _RESERVED_HANDLE.fullmatch(name) and name.casefold() not in _RESERVED_WORDS
                and folded_aliases.get(name.casefold()) == 1 and not self.matcher.contains_id(name)
            )
            handle = name if safe else f'shared_{position}'
            if handle.casefold() in self._by_handle:
                handle = f'shared_{position}'
            identity = reference_identity(reference, user_id)
            self.reference_handles[reference['id']] = handle
            self.reference_names[reference['id']] = name if safe else f'Shared document {position}'
            self._register(handle, ('reference', reference['id']))
            self.documents[handle] = {'identity': identity, 'label': self.reference_names[reference['id']]}
            self.identity_handles.setdefault(identity, handle)

        # Documents already targeted by a task's document action, where no reference names them.
        position = 0
        for task in _rows(draft.get('tasks')):
            for identity in action_document_identities(task.get('document_action'), user_id):
                if identity in self.identity_handles:
                    continue
                position += 1
                handle = f'doc_{position}'
                self._register(handle, ('document', identity))
                self.documents[handle] = {'identity': identity, 'label': f'Document {position}'}
                self.identity_handles[identity] = handle

        # The request's `#` documents, which the caller may read now.
        self.request_handles = []
        position = 0
        for reference in request_documents:
            identity = request_document_identity(reference, user_id)
            label = sanitize_label(reference.get('label'))
            handle = self.identity_handles.get(identity)
            if handle is None:
                position += 1
                handle = f'ref_{position}'
                self._register(handle, ('document', identity))
                self.documents[handle] = {'identity': identity, 'label': ''}
                self.identity_handles[identity] = handle
            entry = self.documents[handle]
            entry['requested'] = True
            if label and not self.matcher.contains_id(label):
                entry['file_label'] = label
            if handle not in self.request_handles:
                self.request_handles.append(handle)
        for handle in self.request_handles:
            entry = self.documents[handle]
            if not entry['label']:
                entry['label'] = entry.get('file_label') or f'Attached document {self.request_handles.index(handle) + 1}'

        self.conversation_reference_handles = {}
        self.conversation_reference_names = {}
        self.conversations = {}
        self.conversation_id_handles = {}
        conv_inputs = _rows(draft.get('conversation_reference_inputs'))
        for position, entry in enumerate(conv_inputs, start=1):
            ref_id = _string(entry.get('reference_id'))
            if not ref_id:
                continue
            name = entry.get('name')
            safe = (
                isinstance(name, str) and WORKFLOW_ALIAS_PATTERN.fullmatch(name)
                and not _RESERVED_HANDLE.fullmatch(name) and name.casefold() not in _RESERVED_WORDS
                and not self.matcher.contains_id(name) and name.casefold() not in self._by_handle
            )
            handle = name if safe else f'conv_ref_{position}'
            if handle.casefold() in self._by_handle:
                handle = f'conv_ref_{position}'
            self.conversation_reference_handles[ref_id] = handle
            self.conversation_reference_names[ref_id] = name if safe else f'Conversation reference {position}'
            self._register(handle, ('conversation_reference', ref_id))
            conv_refs = _rows(entry.get('conversation_references'))
            first_id = _string(conv_refs[0].get('id')) if conv_refs else ''
            self.conversations[handle] = {
                'reference_id': ref_id, 'conversation_id': first_id,
                'label': self.conversation_reference_names[ref_id],
            }
            if first_id:
                self.conversation_id_handles.setdefault(first_id, handle)

        self.request_conversation_handles = []
        conv_position = 0
        for conv in request_conversations:
            conv_id = _string(conv.get('id'))
            if not conv_id:
                continue
            label = sanitize_label(conv.get('title') or conv.get('label'))
            handle = self.conversation_id_handles.get(conv_id)
            if handle is None:
                conv_position += 1
                handle = f'conv_{conv_position}'
                self._register(handle, ('conversation', conv_id))
                self.conversations[handle] = {
                    'conversation_id': conv_id,
                    'message_ids': list(conv.get('message_ids') or []),
                    'label': '',
                }
                self.conversation_id_handles[conv_id] = handle
            entry = self.conversations[handle]
            entry['requested'] = True
            if label and not self.matcher.contains_id(label):
                entry['title_label'] = label
            if handle not in self.request_conversation_handles:
                self.request_conversation_handles.append(handle)
        for handle in self.request_conversation_handles:
            entry = self.conversations[handle]
            if not entry.get('label'):
                entry['label'] = entry.get('title_label') or (
                    f'Attached conversation {self.request_conversation_handles.index(handle) + 1}'
                )

    def _register(self, handle, target):
        self._by_handle[handle.casefold()] = target

    def resolve(self, handle):
        """``(kind, value)`` for a handle the model sent, or ``None``."""
        if not isinstance(handle, str):
            return None
        return self._by_handle.get(handle.casefold())

    def agent_label(self, agent, position):
        label = _string(agent.get('display_name')) or _string(agent.get('name'))
        label = sanitize_label(label)
        return label if label and not self.matcher.contains_id(label) else f'Agent {position}'

    def model_label(self, model, position):
        label = sanitize_label(model.get('label'))
        return label if label and not self.matcher.contains_id(label) else f'Model {position}'

    def agent_handle(self, agent):
        return self.agent_handles.get(_agent_key(agent)) if isinstance(agent, dict) else None

    def model_handle(self, endpoint_id, model_id, scope_type='', scope_id=''):
        key = (_string(endpoint_id), _string(model_id), _string(scope_type), _string(scope_id))
        exact = self.model_handles.get(key)
        if exact:
            return exact
        if scope_type or scope_id:
            return None
        matches = [
            handle for candidate, handle in self.model_handles.items()
            if candidate[:2] == key[:2]
        ]
        return matches[0] if len(matches) == 1 else None


_RESERVED_WORDS = frozenset({'start', 'all', 'none', 'auto', 'selected', 'tasks', 'relevance'})
_LABEL_CONTROL = re.compile('[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]')


def sanitize_label(value, limit=200):
    """A display label as plain single-line text, bounded."""
    if not isinstance(value, str):
        return ''
    text = js_trim(_LABEL_CONTROL.sub(' ', value))
    text = re.sub(r'\s+', ' ', text)
    return text[:limit].rstrip()


# ---------------------------------------------------------------------------
# The model's view of the draft
# ---------------------------------------------------------------------------

_ALERT_CONDITION_KEYS = (
    'type', 'statuses', 'mode', 'pattern', 'values', 'case_sensitive', 'outcome', 'prompt', 'signal_name', 'min_severity',
    'field', 'operator', 'value',
)


def file_sync_supplies_analyze_targets(draft):
    """``workflowFileSyncProvidesAnalyzeTargets``: File Sync hands Analyze its changed documents."""
    config = draft.get('file_sync') if isinstance(draft, dict) else None
    return isinstance(config, dict) and config.get('enabled') is True and config.get('use_changed_documents') is not False


def alert_rule_enabled(rule):
    """``workflowAlertRuleEnabled``."""
    if 'enabled' not in rule:
        return True
    value = rule['enabled']
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


def _trigger_view(draft):
    trigger_type = draft.get('trigger_type')
    if trigger_type == 'file_sync':
        return {'type': 'file_sync', 'editable': False}
    if trigger_type != 'interval':
        return {'type': 'manual'}
    schedule = workflow_schedule_for_editor(draft.get('schedule'))
    if schedule is None:
        return {'type': 'unsupported', 'editable': False}
    if schedule.get('kind') == 'calendar':
        view = {'type': 'calendar', 'frequency': schedule['frequency'], 'time_of_day': schedule['time_of_day'],
                'timezone': schedule['timezone']}
        if schedule['frequency'] == 'weekly':
            view['days_of_week'] = schedule['days_of_week']
        if schedule['frequency'] == 'monthly':
            view['day_of_month'] = schedule['day_of_month']
        return view
    return {'type': 'interval', 'unit': schedule['unit'], 'value': schedule['value']}


def _workflow_runner_view(draft, handles):
    if draft.get('runner_type') == 'agent':
        return {'type': 'agent', 'agent': handles.agent_handle(draft.get('selected_agent'))}
    endpoint_id = _string(draft.get('model_endpoint_id'))
    model_id = _string(draft.get('model_id'))
    if not endpoint_id and not model_id:
        return {'type': 'model', 'model': 'default_model'}
    return {
        'type': 'model',
        'model': handles.model_handle(
            endpoint_id, model_id,
            draft.get('model_scope_type'), draft.get('model_scope_id'),
        ),
    }


def _task_runner_view(runner, handles):
    runner = runner if isinstance(runner, dict) else {}
    runner_type = runner.get('type')
    if runner_type == 'agent':
        return {'type': 'agent', 'agent': handles.agent_handle(runner.get('selected_agent'))}
    if runner_type == 'model':
        return {
            'type': 'model',
            'model': handles.model_handle(
                runner.get('model_endpoint_id'), runner.get('model_id'),
                runner.get('model_scope_type'), runner.get('model_scope_id'),
            ),
        }
    return {'type': 'inherit'}


def _document_handles(handles, identities):
    return [handles.identity_handles.get(identity) for identity in identities]


def _document_target_view(task, handles, user_id, changed_files):
    action = task.get('document_action')
    if isinstance(action, dict) and action.get('target_mode') == 'recent':
        selection = action.get('document_selection')
        scopes = selection.get('scopes', []) if isinstance(selection, dict) else []
        workspaces = [handles.workspace_handles.get((scope['scope_type'], scope.get('scope_id') or '')) for scope in scopes]
        return {
            'action': action.get('type'), 'target_mode': 'recent',
            'recent_window_minutes': action.get('recent_window_minutes'), 'workspaces': workspaces,
            **({'window': dict(selection['window'])} if isinstance(selection, dict) and selection.get('window') else {}),
            'filters': copy.deepcopy(selection.get('filters')) if isinstance(selection, dict) else None,
            'on_empty': selection.get('on_empty') if isinstance(selection, dict) else 'error',
            'time_basis': selection.get('time_basis', 'added_or_updated') if isinstance(selection, dict) else 'added_or_updated',
            **{key: action[key] for key in ('merge_kind', 'output_format', 'output_file_name', 'merge_options') if key in action},
            'analysis_mode': action.get('analysis_mode', 'combined'), 'editable': all(workspaces) if scopes else True,
        }
    mode = document_action_mode(action)
    if mode == 'none':
        return None
    if mode == 'current_item':
        return {'action': 'current_loop_document', 'editable': False}
    if mode == 'preserve':
        return {'action': 'advanced', 'editable': False}
    identities = action_document_identities(action, user_id)
    analysis_mode = action.get('analysis_mode') if action.get('analysis_mode') in ('combined', 'per_document') else 'combined'
    if mode == 'comparison':
        # splitComparisonEvidence: the named left document, else the first; the named right
        # documents, else every other document.
        left_id = action.get('left_document_id')
        right_ids = [item for item in action.get('right_document_ids') or [] if isinstance(item, str)] \
            if isinstance(action.get('right_document_ids'), list) else []
        left = next((item for item in identities if item[2] == left_id), identities[0] if identities else None)
        if right_ids:
            right = [item for item in identities if item[2] in right_ids]
        else:
            right = [item for item in identities if left is None or item[2] != left[2]]
        return {
            'action': 'comparison',
            'left': handles.identity_handles.get(left) if left else None,
            'right': _document_handles(handles, right),
        }
    if mode == 'search_relevance':
        return {'action': 'search', 'search_mode': 'relevance', 'analysis_mode': analysis_mode,
                'workspaces': [handles.workspace_handles.get((source['scope_type'], source.get('scope_id') or ''))
                               for source in action.get('relevance_scopes', [])]}
    view = {
        'action': mode if mode in ('analyze', 'merge', 'choose') else 'search',
        'documents': _document_handles(handles, identities),
        'analysis_mode': analysis_mode,
        **{key: action[key] for key in ('target_mode', 'merge_kind', 'output_format', 'output_file_name', 'merge_options') if key in action},
    }
    if mode == 'search_selected':
        view['search_mode'] = 'selected'
    if mode == 'analyze' and not identities and changed_files:
        view['documents_from'] = 'file_sync_changed_documents'
    return view


def _task_view(task, handles, draft, changed_files):
    user_id = handles.user_id
    view = {
        'task': handles.task_handles[task['id']],
        'name': _string(task.get('name')),
        'instructions': _string(task.get('instructions')),
        'chat_execution': copy.deepcopy(task.get('chat_execution')),
        'effective_chat_execution': copy.deepcopy(task.get('chat_execution', draft.get('chat_execution'))),
    }
    publication = js_truthy(task.get('publication'))
    if publication:
        view['publication'] = True
    else:
        view['runner'] = _task_runner_view(task.get('runner'), handles)
    if handles.structured:
        view['inputs'] = 'flow'
    else:
        inputs = task.get('inputs')
        if inputs is None:
            view['inputs'] = 'auto'
        elif isinstance(inputs, list) and not inputs:
            view['inputs'] = 'none'
        else:
            view['inputs'] = [
                {'from': handles.task_handles.get(entry.get('task_id')), 'output': _string(entry.get('output')) or 'text'}
                for entry in _rows(inputs)
            ]
    reference_ids = task.get('reference_ids')
    if reference_ids is None:
        view['references'] = 'all'
    elif isinstance(reference_ids, list) and not reference_ids:
        view['references'] = 'none'
    else:
        view['references'] = [
            handles.reference_handles[item] for item in reference_ids
            if isinstance(item, str) and item in handles.reference_handles
        ]
    if 'conversation_reference_ids' in task:
        conv_ids = task.get('conversation_reference_ids')
        if isinstance(conv_ids, list) and not conv_ids:
            view['conversation_references'] = 'none'
        elif isinstance(conv_ids, list):
            view['conversation_references'] = [
                handles.conversation_reference_handles[item] for item in conv_ids
                if isinstance(item, str) and item in handles.conversation_reference_handles
            ]
    if not publication:
        view['document_target'] = _document_target_view(task, handles, user_id, changed_files)
    approval = task.get('approval')
    if isinstance(approval, dict) and approval.get('required') is True:
        view['approval_required'] = True
    if handles.flow_index:
        node_id = handles.flow_index['task_nodes'].get(task['id'])
        if node_id is not None:
            view['flow_node'] = handles.node_handles.get(node_id)
    return view


def _alert_rule_view(rule, handle, handles):
    scope = rule.get('scope') if isinstance(rule.get('scope'), dict) else {}
    scope_view = {'type': scope.get('type') if scope.get('type') in ASSIST_ALERT_SCOPES else 'final'}
    if scope_view['type'] == 'task':
        scope_view['task'] = handles.task_handles.get(scope.get('task_id'))
    condition = rule.get('condition') if isinstance(rule.get('condition'), dict) else {}
    return {
        'rule': handle,
        'name': _string(rule.get('name')),
        'enabled': alert_rule_enabled(rule),
        'severity': _string(rule.get('severity')) or 'medium',
        'delivery': _string(rule.get('delivery')) or 'default',
        'require_acknowledgment': normalize_alert_flag(rule.get('require_acknowledgment')),
        'sound': _string(rule.get('sound')) or 'off',
        'size': _string(rule.get('size')) or 'small',
        'scope': scope_view,
        'condition': {key: copy.deepcopy(condition[key]) for key in _ALERT_CONDITION_KEYS if key in condition},
    }


def build_draft_view(draft, handles):
    """The draft as the model sees it: handles in every structural slot, and no raw IDs."""
    changed_files = file_sync_supplies_analyze_targets(draft)
    alerts = workflow_alert_config(draft)
    view = {
        'format': 'flow' if handles.structured else 'tasks',
        'name': _string(draft.get('name')),
        'description': _string(draft.get('description')),
        'scope': 'group' if draft.get('group_id') else 'personal',
        'chat_execution': copy.deepcopy(draft.get('chat_execution')),
        'legacy_chat_capabilities_enabled': draft.get('chat_capabilities_enabled') is True,
        'runner': _workflow_runner_view(draft, handles),
        'trigger': _trigger_view(draft),
        'alerts': {
            'mode': alerts['alert_mode'],
            'priority': alerts['alert_priority'],
            'rules': [
                _alert_rule_view(rule, handles.alert_handles[index], handles)
                for index, rule in enumerate(alerts['alert_rules'])
                if isinstance(rule, dict) and index < len(handles.alert_handles)
            ],
        },
        'run_as_configured': bool(_string(draft.get('m365_run_as_user_id'))),
        'shared_references': [
            {'reference': handles.reference_handles[reference['id']], 'name': handles.reference_names[reference['id']]}
            for reference in _rows(draft.get('reference_inputs'))
        ],
        'tasks': [_task_view(task, handles, draft, changed_files) for task in _rows(draft.get('tasks'))],
    }
    delivery = draft.get('results_delivery')
    if isinstance(delivery, dict):
        recipient_handles = {recipient['id']: handle for handle, recipient in handles.recipients}
        view['results_delivery'] = {
            key: copy.deepcopy(delivery[key])
            for key in ('version', 'mode', 'conversation_type', 'all_group_members') if key in delivery
        }
        view['results_delivery']['recipients'] = [
            recipient_handles.get(identity, 'unavailable_recipient')
            for identity in delivery.get('recipient_ids') or []
        ]
    if handles.flow_index:
        view['flow'] = flow_steps_view(draft, handles)
    documents = []
    for handle, entry in handles.documents.items():
        if handle in handles.reference_handles.values():
            continue
        documents.append({'document': handle, 'label': entry['label'], 'placeable': entry['identity'][0] != UNKNOWN_SCOPE})
    view['task_documents'] = [item for item in documents if not handles.documents[item['document']].get('requested')]
    view['attached_documents'] = [
        {'document': handle, 'label': handles.documents[handle].get('file_label') or handles.documents[handle]['label']}
        for handle in handles.request_handles
    ]
    if draft.get('conversation_reference_inputs') or handles.request_conversation_handles:
        view['conversation_references'] = [
            {
                'reference': handles.conversation_reference_handles[entry['reference_id']],
                'name': handles.conversation_reference_names[entry['reference_id']],
            }
            for entry in _rows(draft.get('conversation_reference_inputs'))
            if entry.get('reference_id') in handles.conversation_reference_handles
        ]
        view['attached_conversations'] = [
            {
                'conversation': handle,
                'label': handles.conversations[handle].get('title_label') or handles.conversations[handle]['label'],
            }
            for handle in handles.request_conversation_handles
        ]
    return view


def build_options_view(handles):
    """The agents, models and limits the caller may choose from, by handle."""
    options = handles.options
    schedule = options.get('schedule') if isinstance(options.get('schedule'), dict) else {}
    view = {
        'document_workspaces': [
            {'workspace': handle, 'scope_type': workspace['scope_type'],
             'label': sanitize_label(workspace.get('name') or 'Workspace')}
            for handle, workspace in handles.workspaces
        ],
        'document_selection': {
            'maximum_window_minutes': MAX_RECENT_WINDOW_MINUTES,
            'file_types': list(FILE_TYPES), 'maximum_conditions': 32, 'maximum_depth': 4,
            'time_bases': {'added': 'Current record upload_date', 'added_or_updated': 'Cosmos metadata last modified time'},
        },
        'agents': [
            {
                'agent': handle, 'label': handles.agent_label(agent, position),
                'scope': 'global' if agent.get('is_global') is True else 'group' if agent.get('is_group') is True else 'personal',
                'loop_eligible': agent.get('loop_eligible') is True,
            }
            for position, (handle, agent) in enumerate(handles.agents, start=1)
        ],
        'models': [
            {'model': handle, 'label': handles.model_label(model, position), 'loop_eligible': model.get('loop_eligible') is True}
            for position, (handle, model) in enumerate(handles.models, start=1)
        ],
        'default_model': (
            {'model': 'default_model', 'loop_eligible': handles.default_model.get('loop_eligible') is True}
            if handles.default_model is not None else None
        ),
        'max_tasks': assist_max_tasks(options),
        'max_repeat_rounds': repeat_round_limit(options) or 0,
        'minimum_interval_seconds': schedule.get('min_interval_seconds') if _is_int(schedule.get('min_interval_seconds')) else 0,
    }
    execution = options.get('chat_execution') or {}
    view['chat_execution'] = {
        key: copy.deepcopy(execution.get(key) or [])
        for key in ('modes', 'capabilities', 'visual_requirements')
    }
    delivery = options.get('results_delivery') or {}
    view['results_delivery'] = {
        'modes': copy.deepcopy(delivery.get('modes') or []),
        'conversation_types': copy.deepcopy(delivery.get('conversation_types') or []),
        'allow_all_group_members': delivery.get('allow_all_group_members') is True,
        'recipients': [
            {'recipient': handle, 'label': sanitize_label(recipient.get('label'))}
            for handle, recipient in handles.recipients
        ],
    }
    return view


def assist_max_tasks(options):
    limit = options.get('max_tasks') if isinstance(options, dict) else None
    return min(ASSIST_MAX_TASKS, limit) if _is_int(limit) and limit > 0 else ASSIST_MAX_TASKS


# ---------------------------------------------------------------------------
# Output schema
# ---------------------------------------------------------------------------

def _str(max_length, *, min_length=1, pattern=TEXT_PATTERN):
    schema = {'type': 'string', 'minLength': min_length, 'maxLength': max_length}
    if pattern and min_length:
        schema['pattern'] = pattern
    return schema


def _handle(pattern=HANDLE_PATTERN):
    return {'type': 'string', 'pattern': pattern}


def _handles(max_items, pattern=HANDLE_PATTERN):
    return {'type': 'array', 'minItems': 1, 'maxItems': max_items, 'uniqueItems': True, 'items': _handle(pattern)}


def _when(field, value, then):
    return {'if': {'required': [field], 'properties': {field: {'const': value}}}, 'then': then}


def _forbid(*fields):
    return {'not': {'anyOf': [{'required': [field]} for field in fields]}} if len(fields) > 1 else {'not': {'required': [fields[0]]}}


def _operation(name, properties=None, required=(), all_of=()):
    schema = {
        'type': 'object',
        'additionalProperties': False,
        'required': ['op', *required],
        'properties': {'op': {'const': name}, **(properties or {})},
    }
    if all_of:
        schema['allOf'] = list(all_of)
    return schema


_TASK = _handle(TASK_HANDLE_PATTERN)
_CHAT_EXECUTION_PROPERTIES = {
    'mode': {'enum': ['orchestration', 'selected', 'off']},
    'required_capabilities': {
        'type': 'array', 'maxItems': 32, 'uniqueItems': True,
        'items': {'enum': list(WORKFLOW_CAPABILITY_IDS)},
    },
    'visual_requirements': {
        'type': 'array', 'maxItems': 3, 'uniqueItems': True,
        'items': {'enum': list(WORKFLOW_VISUAL_REQUIREMENTS)},
    },
}
_CHAT_EXECUTION_REQUIRED_SELECTIONS = [
    {'properties': {'required_capabilities': {'minItems': 1}}},
    {'properties': {'visual_requirements': {'minItems': 1}}},
]
_CHAT_EXECUTION_RULES = [
    _when('mode', 'selected', {'anyOf': _CHAT_EXECUTION_REQUIRED_SELECTIONS}),
    {
        'if': {'required': ['mode'], 'properties': {'mode': {'enum': ['orchestration', 'off']}}},
        'then': {'properties': {
            'required_capabilities': {'maxItems': 0}, 'visual_requirements': {'maxItems': 0},
        }},
    },
]
OPERATION_SCHEMAS = {
    'set_workflow_chat_execution': _operation(
        'set_workflow_chat_execution', _CHAT_EXECUTION_PROPERTIES,
        ['mode', 'required_capabilities', 'visual_requirements'], _CHAT_EXECUTION_RULES,
    ),
    'set_task_chat_execution': _operation(
        'set_task_chat_execution', {'task': _TASK, **_CHAT_EXECUTION_PROPERTIES},
        ['task', 'mode', 'required_capabilities', 'visual_requirements'], _CHAT_EXECUTION_RULES,
    ),
    'inherit_task_chat_execution': _operation('inherit_task_chat_execution', {'task': _TASK}, ['task']),
    'set_results_delivery': _operation('set_results_delivery', {
        'mode': {'enum': ['history', 'conversation', 'task']},
        'conversation_type': {'enum': ['personal', 'shared', 'group', 'group_shared']},
    }, ['mode', 'conversation_type']),
    'set_results_recipients': _operation('set_results_recipients', {
        'recipients': {'type': 'array', 'maxItems': 100, 'uniqueItems': True,
                       'items': _handle('^recipient_[1-9][0-9]*$')},
    }, ['recipients']),
    'set_results_all_group_members': _operation('set_results_all_group_members', {
        'enabled': {'type': 'boolean'},
    }, ['enabled']),
    'set_name': _operation('set_name', {'name': _str(ASSIST_WORKFLOW_NAME_MAX_LENGTH)}, ['name']),
    'set_description': _operation(
        'set_description', {'description': _str(ASSIST_WORKFLOW_DESCRIPTION_MAX_LENGTH, min_length=0)}, ['description'],
    ),
    'set_trigger_manual': _operation('set_trigger_manual'),
    'set_schedule_interval': _operation('set_schedule_interval', {
        'unit': {'enum': list(WORKFLOW_SCHEDULE_UNITS)},
        'value': {'type': 'integer', 'minimum': 1, 'maximum': 59},
    }, ['unit', 'value'], [
        _when('unit', 'hours', {'properties': {'value': {'maximum': 24}}}),
    ]),
    'set_schedule_calendar': _operation('set_schedule_calendar', {
        'frequency': {'enum': list(WORKFLOW_SCHEDULE_FREQUENCIES)},
        'days_of_week': {'type': 'array', 'minItems': 1, 'maxItems': 7, 'uniqueItems': True,
                         'items': {'enum': list(WORKFLOW_SCHEDULE_DAYS)}},
        'day_of_month': {'type': 'integer', 'minimum': 1, 'maximum': 31},
        'time_of_day': {'type': 'string', 'anyOf': [{'pattern': TIME_OF_DAY_PATTERN}, {'const': ''}]},
        'timezone': _str(ASSIST_TIMEZONE_MAX_LENGTH),
    }, ['frequency', 'time_of_day'], [
        _when('frequency', 'weekly', {'required': ['days_of_week'], **_forbid('day_of_month')}),
        _when('frequency', 'monthly', {'required': ['day_of_month'], **_forbid('days_of_week')}),
        {'if': {'required': ['frequency'], 'properties': {'frequency': {'enum': ['daily', 'weekdays']}}},
         'then': _forbid('days_of_week', 'day_of_month')},
    ]),
    'set_alert_mode': _operation('set_alert_mode', {
        'mode': {'enum': ['off', 'every_run', 'rules']},
        'priority': {'enum': list(ASSIST_ALERT_PRIORITIES)},
    }, ['mode'], [
        {'if': {'required': ['mode'], 'properties': {'mode': {'not': {'const': 'every_run'}}}}, 'then': _forbid('priority')},
    ]),
    'add_alert_rule': _operation(
        'add_alert_rule', alert_rule_properties(_TASK), ['severity', 'condition'],
    ),
    'update_alert_rule': _operation('update_alert_rule', {
        'rule': _handle(ALERT_HANDLE_PATTERN), **alert_rule_properties(_TASK),
    }, ['rule'], [{'anyOf': [{'required': [field]} for field in alert_rule_properties(_TASK)]}]),
    'remove_alert_rule': _operation('remove_alert_rule', {'rule': _handle(ALERT_HANDLE_PATTERN)}, ['rule']),
    'set_workflow_runner': _operation('set_workflow_runner', {
        'runner': {'enum': ['agent', 'model']},
        'agent': _handle(AGENT_HANDLE_PATTERN),
        'model': _handle(WORKFLOW_MODEL_HANDLE_PATTERN),
    }, ['runner'], [
        _when('runner', 'agent', {'required': ['agent'], **_forbid('model')}),
        _when('runner', 'model', {'required': ['model'], **_forbid('agent')}),
    ]),
    'set_task_runner': _operation('set_task_runner', {
        'task': _TASK,
        'runner': {'enum': ['inherit', 'agent', 'model']},
        'agent': _handle(AGENT_HANDLE_PATTERN),
        'model': _handle(MODEL_HANDLE_PATTERN),
    }, ['task', 'runner'], [
        _when('runner', 'inherit', _forbid('agent', 'model')),
        _when('runner', 'agent', {'required': ['agent'], **_forbid('model')}),
        _when('runner', 'model', {'required': ['model'], **_forbid('agent')}),
    ]),
    'add_task': _operation('add_task', {
        'key': _handle(NEW_TASK_KEY_PATTERN),
        'name': _str(ASSIST_TASK_NAME_MAX_LENGTH),
        'instructions': _str(ASSIST_TASK_INSTRUCTIONS_MAX_LENGTH),
        'after': _handle(TASK_POSITION_PATTERN),
    }, ['key', 'name', 'instructions']),
    'remove_task': _operation('remove_task', {'task': _TASK}, ['task']),
    'move_task': _operation('move_task', {'task': _TASK, 'after': _handle(TASK_POSITION_PATTERN)}, ['task', 'after']),
    'set_task_name': _operation('set_task_name', {'task': _TASK, 'name': _str(ASSIST_TASK_NAME_MAX_LENGTH)}, ['task', 'name']),
    'set_task_instructions': _operation('set_task_instructions', {
        'task': _TASK, 'instructions': _str(ASSIST_TASK_INSTRUCTIONS_MAX_LENGTH),
    }, ['task', 'instructions']),
    'set_task_inputs': _operation('set_task_inputs', {
        'task': _TASK,
        'mode': {'enum': ['auto', 'none', 'tasks']},
        'from': _handles(ASSIST_MAX_TASKS, TASK_HANDLE_PATTERN),
    }, ['task', 'mode'], [
        _when('mode', 'tasks', {'required': ['from']}),
        {'if': {'required': ['mode'], 'properties': {'mode': {'not': {'const': 'tasks'}}}}, 'then': _forbid('from')},
    ]),
    'bind_reference': _operation('bind_reference', {
        'document': _handle(),
        'tasks': {'oneOf': [{'const': 'all'}, _handles(ASSIST_MAX_TASKS, TASK_HANDLE_PATTERN)]},
    }, ['document', 'tasks']),
    'set_task_references': _operation('set_task_references', {
        'task': _TASK,
        'mode': {'enum': ['all', 'none', 'selected']},
        'references': _handles(ASSIST_MAX_REFERENCES),
    }, ['task', 'mode'], [
        _when('mode', 'selected', {'required': ['references']}),
        {'if': {'required': ['mode'], 'properties': {'mode': {'not': {'const': 'selected'}}}}, 'then': _forbid('references')},
    ]),
    'unbind_reference': _operation('unbind_reference', {'reference': _handle()}, ['reference']),
    'bind_conversation_reference': _operation('bind_conversation_reference', {
        'conversation': _handle(),
        'tasks': {'oneOf': [{'const': 'all'}, _handles(ASSIST_MAX_TASKS, TASK_HANDLE_PATTERN)]},
    }, ['conversation', 'tasks']),
    'set_task_conversation_references': _operation('set_task_conversation_references', {
        'task': _TASK,
        'mode': {'enum': ['all', 'none', 'selected']},
        'references': _handles(5),
    }, ['task', 'mode'], [
        _when('mode', 'selected', {'required': ['references']}),
        {'if': {'required': ['mode'], 'properties': {'mode': {'not': {'const': 'selected'}}}}, 'then': _forbid('references')},
    ]),
    'unbind_conversation_reference': _operation('unbind_conversation_reference', {'reference': _handle()}, ['reference']),
    'set_task_document_target': _operation('set_task_document_target', {
        'task': _TASK,
        'action': {'enum': ['analyze', 'search', 'comparison', 'merge', 'choose']},
        'documents': _handles(ASSIST_MAX_TARGET_DOCUMENTS),
        'left': _handle(),
        'right': _handles(ASSIST_MAX_TARGET_DOCUMENTS - 1),
        'search_mode': {'enum': ['selected', 'relevance']},
        'analysis_mode': {'enum': ['combined', 'per_document']},
        'merge_kind': {'enum': ['tabular', 'workbook', 'pdf', 'docx', 'pptx']},
        'output_format': {'enum': ['csv', 'xlsx', 'pdf', 'docx', 'pptx']},
        'output_file_name': _str(100),
    }, ['task', 'action'], [
        _when('action', 'comparison', {'required': ['left', 'right'], **_forbid('documents', 'search_mode', 'analysis_mode')}),
        _when('action', 'analyze', {'required': ['documents'], **_forbid('left', 'right', 'search_mode')}),
        _when('action', 'search', _forbid('left', 'right')),
        _when('action', 'merge', {'required': ['documents', 'merge_kind', 'output_format'], **_forbid('left', 'right', 'search_mode')}),
        _when('action', 'choose', {'required': ['documents'], **_forbid('left', 'right', 'search_mode')}),
        {'if': {'required': ['action', 'search_mode'], 'properties': {'action': {'const': 'search'}, 'search_mode': {'const': 'relevance'}}},
         'then': _forbid('documents')},
        {'if': {'required': ['action'], 'properties': {'action': {'const': 'search'}},
                'not': {'required': ['search_mode'], 'properties': {'search_mode': {'const': 'relevance'}}}},
         'then': {'required': ['documents']}},
    ]),
    'clear_task_document_target': _operation('clear_task_document_target', {'task': _TASK}, ['task']),
    'set_task_document_scope': _operation('set_task_document_scope', {
        'task': _TASK, 'action': {'enum': ['analyze', 'search', 'merge']},
        'target_mode': {'enum': ['all', 'relevance', 'changed']},
        'workspaces': {'type': 'array', 'minItems': 1, 'maxItems': 20, 'uniqueItems': True,
                       'items': {'type': 'string', 'pattern': '^workspace_[1-9][0-9]*$'}},
        'merge_kind': {'enum': ['tabular', 'workbook', 'pdf', 'docx', 'pptx']},
        'output_format': {'enum': ['csv', 'xlsx', 'pdf', 'docx', 'pptx']},
    }, ['task', 'action', 'target_mode', 'workspaces'], [
        _when('action', 'search', {'properties': {'target_mode': {'const': 'relevance'}}}),
        _when('action', 'analyze', {'properties': {'target_mode': {'const': 'all'}}}),
        _when('action', 'merge', {'required': ['merge_kind', 'output_format'],
                                'properties': {'target_mode': {'enum': ['all', 'changed']}}}),
    ]),
    'set_task_merge_options': _operation('set_task_merge_options', {
        'task': _TASK, 'merge_options': workflow_merge_options_schema(),
        'output_file_name': _str(100, min_length=0),
    }, ['task', 'merge_options']),
    'set_task_document_selection': _operation('set_task_document_selection', {
        'task': _TASK, 'action': {'enum': ['analyze', 'search', 'comparison', 'merge', 'choose']},
        'workspaces': {'type': 'array', 'minItems': 1, 'maxItems': 20, 'uniqueItems': True,
                       'items': {'type': 'string', 'pattern': '^workspace_[1-9][0-9]*$'}},
        'recent_window_minutes': {'type': 'integer', 'minimum': 1, 'maximum': MAX_RECENT_WINDOW_MINUTES},
        'filters': filter_schema(), 'on_empty': {'enum': ['report', 'error']},
        'analysis_mode': {'enum': ['combined', 'per_document']},
        'time_basis': {'enum': ['added', 'added_or_updated']},
        'merge_kind': {'enum': ['tabular', 'workbook', 'pdf', 'docx', 'pptx']},
        'output_format': {'enum': ['csv', 'xlsx', 'pdf', 'docx', 'pptx']},
        'output_file_name': _str(100),
    }, ['task', 'action', 'workspaces', 'recent_window_minutes', 'filters', 'on_empty']),
    'update_task_document_window': _operation('update_task_document_window', {
        'task': _TASK,
        'recent_window_minutes': {'type': 'integer', 'minimum': 1, 'maximum': MAX_RECENT_WINDOW_MINUTES},
    }, ['task', 'recent_window_minutes']),
    'replace_task_document_filter': _operation('replace_task_document_filter', {
        'task': _TASK, 'path': {'type': 'array', 'maxItems': 3, 'items': {'type': 'integer', 'minimum': 0, 'maximum': 31}},
        'filter': filter_schema(depth=1),
    }, ['task', 'path', 'filter']),
}
OPERATION_SCHEMAS.update(step_operation_schemas(
    ASSIST_TASK_NAME_MAX_LENGTH, ASSIST_TASK_INSTRUCTIONS_MAX_LENGTH, HANDLE_PATTERN, ASSIST_MAX_TARGET_DOCUMENTS,
))
OPERATION_NAMES = tuple(OPERATION_SCHEMAS)

ENVELOPE_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['outcome', 'reply'],
    'properties': {
        'outcome': {'enum': list(ASSIST_OUTCOMES)},
        'reply': {'type': 'string', 'minLength': 1, 'maxLength': ASSIST_REPLY_MAX_LENGTH, 'pattern': TEXT_PATTERN},
        'operations': {
            'type': 'array', 'maxItems': ASSIST_MAX_OPERATIONS,
            'items': {'type': 'object', 'required': ['op'], 'properties': {'op': {'enum': list(OPERATION_NAMES)}}},
        },
        'email_tasks': _handles(ASSIST_MAX_TASKS, TASK_HANDLE_PATTERN) | {'minItems': 0},
        'authoring_complete': {'type': 'boolean'},
        'clarification': {
            'type': 'object', 'additionalProperties': False, 'required': ['question', 'fields'],
            'properties': {
                'question': {'type': 'string', 'minLength': 1, 'maxLength': 400, 'pattern': TEXT_PATTERN},
                'fields': {'type': 'array', 'minItems': 1, 'maxItems': 6, 'uniqueItems': True,
                           'items': {'enum': ['schedule_time', 'lookback', 'workspace', 'task', 'filter', 'runner',
                                              'recipient']}},
            },
        },
    },
    'allOf': [
        {'if': {'properties': {'outcome': {'const': 'changed'}}},
         'then': {'required': ['operations'], 'properties': {'operations': {'minItems': 1}}},
         'else': {'properties': {'operations': {'maxItems': 0}, 'email_tasks': {'maxItems': 0}}}},
    ],
}

_ENVELOPE_VALIDATOR = Draft202012Validator(ENVELOPE_SCHEMA)
_OPERATION_VALIDATORS = {name: Draft202012Validator(schema) for name, schema in OPERATION_SCHEMAS.items()}
_MAX_SCHEMA_ERRORS = 12
_TYPE_NAMES = {'string': 'text', 'integer': 'a whole number', 'array': 'a list', 'object': 'an object', 'boolean': 'true or false'}


def operation_schema_catalog():
    """The allowlist as the system message shows it: each operation's JSON schema."""
    return copy.deepcopy(OPERATION_SCHEMAS)


def _field_path(error):
    parts = [str(part) if isinstance(part, str) else f'[{part}]' for part in error.absolute_path]
    text = ''
    for part in parts:
        text = f'{text}{part}' if part.startswith('[') or not text else f'{text}.{part}'
    return text


def _schema_error_message(error):
    """A message built only from the schema and the instance's schema-defined keys: never its values."""
    field = _field_path(error)
    subject = f'Field {field}' if field else 'The value'
    keyword = error.validator
    value = error.validator_value
    if keyword == 'required':
        instance = error.instance if isinstance(error.instance, dict) else {}
        missing = [name for name in value if name not in instance]
        names = ', '.join(missing) or 'a required field'
        return f'{subject} is missing {names}.'
    if keyword == 'additionalProperties':
        allowed = ', '.join(sorted(error.schema.get('properties') or {}))
        return f'{subject} has a field it does not accept. Use only: {allowed}.'
    if keyword == 'not':
        inner = value.get('anyOf') if isinstance(value, dict) else None
        names = [item['required'][0] for item in inner] if isinstance(inner, list) else (value.get('required') or [])
        return f'{subject} must not include {", ".join(names)} with these choices.'
    if keyword == 'enum':
        return f'{subject} must be one of: {", ".join(str(item) for item in value)}.'
    if keyword == 'const':
        return f'{subject} must be {value}.'
    if keyword == 'type':
        return f'{subject} must be {_TYPE_NAMES.get(value, value)}.'
    if keyword == 'pattern':
        if value == TEXT_PATTERN:
            return f'{subject} must not be blank.'
        if value == TIME_OF_DAY_PATTERN:
            return f'{subject} must be a 24-hour time such as 07:00.'
        if value in _HANDLE_PATTERNS:
            return f'{subject} must be a handle from the draft or choices.'
        return f'{subject} has an invalid format.'
    if keyword in ('minLength', 'maxLength'):
        return f'{subject} must be {"at least" if keyword == "minLength" else "at most"} {value} characters.'
    if keyword in ('minItems', 'maxItems'):
        if keyword == 'maxItems' and value == 0 and field in ('required_capabilities', 'visual_requirements'):
            return 'Orchestration and off modes require empty required_capabilities and visual_requirements lists.'
        return f'{subject} must have {"at least" if keyword == "minItems" else "at most"} {value} items.'
    if keyword == 'uniqueItems':
        return f'{subject} must not repeat an item.'
    if keyword in ('minimum', 'maximum'):
        return f'{subject} must be {"at least" if keyword == "minimum" else "at most"} {value}.'
    if keyword == 'oneOf':
        return f'{subject} must be "all" or a list of task handles.'
    if keyword == 'anyOf' and value == _CHAT_EXECUTION_REQUIRED_SELECTIONS:
        return 'Selected mode requires at least one required capability or visual requirement.'
    return f'{subject} is not valid.'


# ---------------------------------------------------------------------------
# Applying operations
# ---------------------------------------------------------------------------

class AssistApplyContext:
    """Facts the operations are applied against, besides the draft and its handles.

    ``time_zone`` is the request's IANA time zone, already validated, or None. ``stored_workflow``
    is the saved record of a saved base, or None for a new draft. The schedule minimum exempts the
    interval it already runs on, and a new reference never reuses one of its reference IDs for a
    different document.
    """

    def __init__(self, *, time_zone=None, stored_workflow=None, audience_instruction=""):
        self.time_zone = time_zone if isinstance(time_zone, str) and time_zone else None
        self.stored_workflow = stored_workflow if isinstance(stored_workflow, dict) else None
        self.audience_instruction = audience_instruction


def _new_uuid():
    return str(uuid.uuid4())


def _same_number(value, expected):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == expected


def _unique_name(base, taken, limit=ASSIST_ALIAS_MAX_LENGTH):
    """``base``, else ``base_2``, ``base_3``… within ``limit``, unused by ``taken`` in any letter case."""
    folded = {name.casefold() for name in taken if isinstance(name, str)}
    if base.casefold() not in folded:
        return base
    counter = 2
    while True:
        suffix = f'_{counter}'
        name = f'{base[:limit - len(suffix)]}{suffix}'
        if name.casefold() not in folded:
            return name
        counter += 1


def _producer_kind(task):
    """``producer.output_contract?.kind ?? 'any'``."""
    contract = task.get('output_contract')
    kind = contract.get('kind') if isinstance(contract, dict) else None
    return 'any' if kind is None else kind


def _is_legacy_binding(value):
    """``isLegacyWorkflowBinding``: a classic task input names the task it reads."""
    return isinstance(value, dict) and 'task_id' in value


def _invalid_input_pairs(workflow):
    """``(consumer, producer)`` pairs whose producer is missing or does not come first."""
    tasks = _rows(workflow.get('tasks'))
    positions = {task.get('id'): index for index, task in enumerate(tasks) if isinstance(task.get('id'), str)}
    pairs = set()
    for index, task in enumerate(tasks):
        inputs = task.get('inputs')
        for binding in inputs if isinstance(inputs, list) else []:
            if not _is_legacy_binding(binding):
                continue
            producer_id = binding.get('task_id')
            producer = positions.get(producer_id) if isinstance(producer_id, str) else None
            if producer is None or producer >= index:
                pairs.add((str(task.get('id')), json.dumps(producer_id, sort_keys=True, default=str)))
    return pairs


class _Applier(StepOperations):
    """Applies operations, in order, to a deep copy of the draft."""

    task_name_limit = ASSIST_TASK_NAME_MAX_LENGTH
    task_instructions_limit = ASSIST_TASK_INSTRUCTIONS_MAX_LENGTH

    def __init__(self, draft, handles, context):
        self.draft = draft
        self.handles = handles
        self.context = context
        self.user_id = handles.user_id
        self.candidate = copy.deepcopy(draft)
        self.structured = handles.structured
        self.max_tasks = assist_max_tasks(handles.options)
        schedule = handles.options.get('schedule') if isinstance(handles.options.get('schedule'), dict) else {}
        minimum = schedule.get('min_interval_seconds')
        self.min_interval_seconds = minimum if _is_int(minimum) and minimum > 0 else 0
        self.new_tasks = {}
        self.added_tasks = []
        self.removed_tasks = set()
        self.touched_tasks = set()
        self.new_references = []
        self.removed_references = []
        self.placed = set()
        self.alert_settings = None
        self.alert_rules = None
        self.added_rules = 0
        self.email_tasks = []
        self._steps_init()

    @staticmethod
    def _error(message, rule='operation_invalid'):
        raise _OperationError(message, rule)

    @staticmethod
    def _clean(value, label, max_length, multiline=False):
        return model_text(value, label, max_length, multiline=multiline)

    # -- lookups ---------------------------------------------------------

    def _tasks(self):
        return self.candidate['tasks']

    def _task_index(self, task_id):
        for index, task in enumerate(self._tasks()):
            if task.get('id') == task_id:
                return index
        return -1

    def _task_id(self, handle):
        if handle.startswith('new_'):
            task_id = self.new_tasks.get(handle)
            if task_id is None:
                raise _OperationError('It names a new task that no earlier add_task created.', 'handle_invalid')
        else:
            target = self.handles.resolve(handle)
            if target is None or target[0] != 'task':
                raise _OperationError('It names a task that is not in the draft.', 'handle_invalid')
            task_id = target[1]
        if task_id in self.removed_tasks:
            raise _OperationError('It names a task that an earlier operation removed.', 'handle_invalid')
        return task_id

    def _task(self, handle):
        task_id = self._task_id(handle)
        index = self._task_index(task_id)
        if index < 0:
            raise _OperationError('It names a task that is not in the draft.', 'handle_invalid')
        return index, self._tasks()[index]

    def _renumber(self):
        # workflowTasksInOrder: renumber only the tasks whose order no longer matches.
        for position, task in enumerate(self._tasks(), start=1):
            if not _same_number(task.get('order'), position):
                task['order'] = position

    def _agent(self, handle):
        target = self.handles.resolve(handle)
        if target is None or target[0] != 'agent':
            raise _OperationError('It names an agent that is not one of the choices.', 'handle_invalid')
        return target[1]

    def _model(self, handle):
        target = self.handles.resolve(handle)
        if handle == 'default_model':
            if target is None:
                raise _OperationError('The default model is not available here. Choose one of the models.', 'handle_invalid')
            return None
        if target is None or target[0] != 'model':
            raise _OperationError('It names a model that is not one of the choices.', 'handle_invalid')
        return target[1]

    def _references(self):
        references = self.candidate.get('reference_inputs')
        if not isinstance(references, list):
            references = []
            self.candidate['reference_inputs'] = references
        return references

    def _reference_by_id(self, reference_id):
        return next((item for item in _rows(self.candidate.get('reference_inputs')) if item.get('id') == reference_id), None)

    def _reference_for_identity(self, identity):
        return next(
            (item for item in _rows(self.candidate.get('reference_inputs'))
             if reference_identity(item, self.user_id) == identity),
            None,
        )

    def _document(self, handle):
        """``(identity, reference or None, label)`` for a document handle the model sent."""
        target = self.handles.resolve(handle)
        if target is None or target[0] not in ('reference', 'document'):
            raise _OperationError('It names a document that is not in the draft or the request.', 'handle_invalid')
        if target[0] == 'reference':
            reference = self._reference_by_id(target[1])
            if reference is None:
                raise _OperationError('It names a shared reference that an earlier operation removed.', 'handle_invalid')
            return reference_identity(reference, self.user_id), reference, ''
        entry = self.handles.documents.get(self.handles.identity_handles.get(target[1])) or {}
        return target[1], self._reference_for_identity(target[1]), entry.get('file_label') or ''

    @staticmethod
    def _known_scope(identity):
        if identity[0] == UNKNOWN_SCOPE:
            raise _OperationError(
                'The workspace of that document is not known, so the assistant cannot place it. '
                'Ask the user to add it with the document picker.', 'document_scope_unknown',
            )
        return identity

    @staticmethod
    def _set(record, field, value):
        if field in record and same_editor_value(record[field], value):
            return False
        record[field] = value
        return True

    # -- workflow ----------------------------------------------------------

    def op_set_name(self, op):
        self._set(self.candidate, 'name', model_text(op['name'], 'The name', ASSIST_WORKFLOW_NAME_MAX_LENGTH))

    def op_set_description(self, op):
        description = model_text(
            op['description'], 'The description', ASSIST_WORKFLOW_DESCRIPTION_MAX_LENGTH, multiline=True, required=False,
        )
        self._set(self.candidate, 'description', description)

    # -- trigger and schedule ---------------------------------------------

    def _check_trigger_editable(self, *, schedule=True):
        trigger_type = self.candidate.get('trigger_type')
        if trigger_type == 'file_sync':
            raise _OperationError('This workflow runs on File Sync changes, which the assistant cannot change yet.',
                                  'protected_workflow')
        if schedule and trigger_type == 'interval' and workflow_schedule_for_editor(self.candidate.get('schedule')) is None:
            raise _OperationError('The current schedule uses options the editor cannot show, so the assistant cannot change it.',
                                  'protected_workflow')

    def _current_calendar_timezone(self):
        schedule = workflow_schedule_for_editor(self.candidate.get('schedule'))
        if schedule and schedule.get('kind') == 'calendar' and schedule['timezone'] in workflow_schedule_timezones():
            return schedule['timezone']
        return None

    def _set_schedule(self, schedule):
        try:
            normalized = normalize_workflow_schedule(schedule)
            if self.min_interval_seconds and workflow_schedule_minimum_applies(normalized, self.context.stored_workflow):
                enforce_workflow_schedule_minimum(normalized, self.min_interval_seconds)
        except WorkflowPublicValidationError as exc:
            # Schedule messages name only fixed limits and choices, never the value sent.
            raise _OperationError(str(exc), 'schedule_invalid') from None
        self._set(self.candidate, 'trigger_type', 'interval')
        self._set(self.candidate, 'schedule', schedule)

    def op_set_trigger_manual(self, op):
        # The trigger select changes only trigger_type and keeps the schedule.
        self._check_trigger_editable(schedule=False)
        self._set(self.candidate, 'trigger_type', 'manual')

    def op_set_schedule_interval(self, op):
        self._check_trigger_editable()
        current = self.candidate.get('schedule')
        shown = workflow_schedule_for_editor(current)
        # The editor edits an interval in place and starts a fresh one when leaving a calendar schedule.
        base = current if isinstance(current, dict) and shown is not None and shown.get('kind') != 'calendar' else {}
        self._set_schedule({**base, 'unit': op['unit'], 'value': op['value']})

    def op_set_schedule_calendar(self, op):
        self._check_trigger_editable()
        if 'timezone' in op:
            timezone = model_text(op['timezone'], 'The time zone', ASSIST_TIMEZONE_MAX_LENGTH)
            if timezone not in workflow_schedule_timezones():
                raise _OperationError('The time zone must be an IANA time zone name, such as America/New_York.', 'schedule_invalid')
        else:
            # changeRepeats keeps a calendar schedule's time zone, else uses the browser's.
            timezone = self._current_calendar_timezone() or self.context.time_zone
            if not timezone:
                raise _OperationError('No time zone is known for this schedule. Ask the user which time zone to use.', 'schedule_invalid')
        frequency = op['frequency']
        days = op.get('days_of_week') or []
        schedule = {
            'kind': 'calendar',
            'frequency': frequency,
            'days_of_week': [day for day in WORKFLOW_SCHEDULE_DAYS if day in days] if frequency == 'weekly' else [],
            'day_of_month': op['day_of_month'] if frequency == 'monthly' else None,
            'time_of_day': op['time_of_day'],
            'timezone': timezone,
        }
        if op['time_of_day'] == '':
            current = workflow_schedule_for_editor(self.candidate.get('schedule'))
            if current and current.get('kind') == 'calendar' and current.get('time_of_day'):
                raise _OperationError('Preserve the existing schedule time unless a replacement time is supplied.')
            normalize_workflow_calendar_draft(schedule)
            self._set(self.candidate, 'trigger_type', 'interval')
            self._set(self.candidate, 'schedule', schedule)
        else:
            self._set_schedule(schedule)

    # -- alerts ------------------------------------------------------------

    def _alerts(self):
        # workflowAlertsEdited: the first alert edit works on all four fields of the resolved config.
        if self.alert_settings is None:
            config = workflow_alert_config(self.candidate)
            self.alert_settings = {
                'alert_mode': config['alert_mode'],
                'alert_priority': config['alert_priority'],
                'alert_evaluation': copy.deepcopy(config['alert_evaluation']),
            }
            self.alert_rules = [(index, copy.deepcopy(rule)) for index, rule in enumerate(config['alert_rules'])]
        return self.alert_settings

    def op_set_alert_mode(self, op):
        settings = self._alerts()
        settings['alert_mode'] = op['mode']
        if 'priority' in op:
            settings['alert_priority'] = op['priority']

    def _alert_condition(self, raw):
        condition_type = raw['type']
        if condition_type in ('run_status', 'task_status'):
            return {'type': condition_type, 'statuses': list(raw['statuses'])}
        if condition_type == 'text_match':
            if raw['mode'] == 'regex':
                pattern = model_text(raw['pattern'], 'The pattern', ASSIST_ALERT_REGEX_MAX_LENGTH)
                return {'type': condition_type, 'mode': 'regex', 'pattern': pattern, 'values': [], 'case_sensitive': False}
            values = []
            for value in raw['values']:
                text = model_text(value, 'Each match value', ASSIST_ALERT_VALUE_MAX_LENGTH)
                if text not in values:
                    values.append(text)
            return {
                'type': condition_type, 'mode': raw['mode'], 'values': values,
                'case_sensitive': raw.get('case_sensitive') is True,
            }
        if condition_type == 'model_evaluation':
            prompt = model_text(raw['prompt'], 'The condition', ASSIST_ALERT_PROMPT_MAX_LENGTH, multiline=True)
            return {'type': condition_type, 'prompt': prompt}
        if condition_type == 'record_value':
            return {
                'type': condition_type,
                'field': model_text(raw['field'], 'The record field', ASSIST_ALERT_FIELD_MAX_LENGTH),
                'operator': raw['operator'], 'value': raw['value'],
            }
        if condition_type == 'file_sync':
            return {'type': condition_type, 'outcome': raw['outcome']}
        if condition_type == 'agent_signal':
            return {
                'type': condition_type,
                'signal_name': model_text(raw.get('signal_name', ''), 'The signal name', ASSIST_ALERT_NAME_MAX_LENGTH,
                                          required=False),
                'min_severity': raw.get('min_severity', 'info'),
            }
        return {'type': condition_type}

    @staticmethod
    def _check_alert_scope(condition, scope):
        if condition['type'] in ASSIST_SCOPELESS_CONDITIONS and scope['type'] != 'final':
            raise _OperationError('Run status, File Sync and agent signal rules watch the whole run, so their scope must be final.',
                                  'alert_scope_invalid')
        if condition['type'] == 'record_value' and scope['type'] != 'task':
            raise _OperationError('A record value rule must be scoped to the task that calculates the records.',
                                  'alert_scope_invalid')

    def op_add_alert_rule(self, op):
        self._alerts()
        condition = self._alert_condition(op['condition'])
        scope = op.get('scope') or {'type': 'final'}
        self._check_alert_scope(condition, scope)
        task_id = self._task_id(scope['task']) if scope['type'] == 'task' else ''
        # newWorkflowAlertRule's shape, with the model's choices.
        self.alert_rules.append((None, {
            'id': _new_uuid(),
            'name': model_text(op.get('name', ''), 'The rule name', ASSIST_ALERT_NAME_MAX_LENGTH, required=False),
            'enabled': op.get('enabled', True),
            'severity': op['severity'],
            'delivery': op.get('delivery', 'default'),
            'scope': {'type': scope['type'], 'task_id': task_id},
            'condition': condition,
            **{key: op[key] for key in ('require_acknowledgment', 'sound', 'size') if key in op},
        }))
        self.added_rules += 1

    def op_update_alert_rule(self, op):
        self._alerts()
        target = self.handles.resolve(op['rule'])
        if target is None or target[0] != 'alert':
            raise _OperationError('It names an alert rule that is not in the draft.', 'handle_invalid')
        rule = next((rule for index, rule in self.alert_rules if index == target[1]), None)
        if rule is None:
            raise _OperationError('It names an alert rule that an earlier operation removed.', 'handle_invalid')
        for key in ('name', 'enabled', 'severity', 'delivery', 'require_acknowledgment', 'sound', 'size'):
            if key in op:
                rule[key] = (
                    model_text(op[key], 'The rule name', ASSIST_ALERT_NAME_MAX_LENGTH, required=False)
                    if key == 'name' else op[key]
                )
        if 'condition' in op:
            rule['condition'] = self._alert_condition(op['condition'])
        if 'scope' in op:
            scope = op['scope']
            rule['scope'] = {'type': scope['type'], 'task_id': self._task_id(scope['task']) if scope['type'] == 'task' else ''}
        self._check_alert_scope(rule['condition'], rule['scope'])

    def op_remove_alert_rule(self, op):
        self._alerts()
        target = self.handles.resolve(op['rule'])
        if target is None or target[0] != 'alert':
            raise _OperationError('It names an alert rule that is not in the draft.', 'handle_invalid')
        for position, (index, _rule) in enumerate(self.alert_rules):
            if index == target[1]:
                del self.alert_rules[position]
                return
        raise _OperationError('It names an alert rule that an earlier operation removed.', 'handle_invalid')

    # -- runners -----------------------------------------------------------

    def _chat_execution(self, op):
        try:
            execution = normalize_chat_execution({
                'version': 1, **{key: op[key] for key in _CHAT_EXECUTION_PROPERTIES},
            })
        except WorkflowConfigurationError as exc:
            raise _OperationError(exc.public_message, 'chat_execution_invalid') from None
        choices = self.handles.options.get('chat_execution') or {}
        for key, selected, rule, label in (
            ('modes', [execution['mode']], 'chat_mode_unavailable', 'chat execution mode'),
            ('capabilities', execution['required_capabilities'], 'chat_capability_unavailable', 'chat capability'),
            ('visual_requirements', execution['visual_requirements'], 'chat_output_unavailable', 'visual output'),
        ):
            available = {item.get('id') for item in _rows(choices.get(key)) if item.get('available') is True}
            if any(identity not in available for identity in selected):
                raise _OperationError(
                    f'The requested {label} is unavailable. Choose an available option or explain the limitation.', rule,
                )
        return execution

    def op_set_workflow_chat_execution(self, op):
        self.candidate['chat_execution'] = self._chat_execution(op)

    def op_set_task_chat_execution(self, op):
        _index, task = self._task(op['task'])
        if js_truthy(task.get('publication')):
            raise _OperationError('A publication task has no chat execution to change.', 'protected_workflow')
        task['chat_execution'] = self._chat_execution(op)
        self.touched_tasks.add(task['id'])

    def op_inherit_task_chat_execution(self, op):
        _index, task = self._task(op['task'])
        if js_truthy(task.get('publication')):
            raise _OperationError('A publication task has no chat execution to change.', 'protected_workflow')
        task.pop('chat_execution', None)
        self.touched_tasks.add(task['id'])

    def _results_delivery(self):
        return self.candidate.setdefault('results_delivery', {
            'version': 1, 'mode': 'history',
            'conversation_type': 'group' if self.candidate.get('group_id') else 'personal',
            'recipient_ids': [], 'all_group_members': False,
        })

    def op_set_results_delivery(self, op):
        choices = self.handles.options.get('results_delivery') or {}
        for key, value in (('modes', op['mode']), ('conversation_types', op['conversation_type'])):
            if value not in {item.get('id') for item in _rows(choices.get(key))}:
                raise _OperationError('The results destination is unavailable in this workflow scope.')
        delivery = self._results_delivery()
        delivery.update(mode=op['mode'], conversation_type=op['conversation_type'])
        if op['mode'] != 'conversation' or op['conversation_type'] in ('personal', 'group'):
            delivery.update(recipient_ids=[], all_group_members=False)

    def op_set_results_recipients(self, op):
        recipients = []
        instruction = self.context.audience_instruction.casefold()
        if op['recipients'] and not instruction:
            raise _OperationError('Ask which people should receive the results before changing the audience.')
        for handle in op['recipients']:
            target = self.handles.resolve(handle)
            if target is None or target[0] != 'recipient':
                raise _OperationError('Choose a recipient from the authorized people choices.', 'handle_invalid')
            label = str(target[1].get('label') or '').casefold()
            emails = re.findall(r'[\w.+-]+@[\w.-]+\.[a-z]{2,}', label)
            names = label.split('(')[0].strip()
            matched_name = next((
                name for name in [names, *names.split()]
                if len(name) > 1 and re.search(rf'(?<!\w){re.escape(name)}(?!\w)', instruction)
            ), None)
            exact_email = any(email in instruction for email in emails)
            if not exact_email:
                matching = [
                    recipient for _handle, recipient in self.handles.recipients
                    if matched_name and matched_name in str(recipient.get('label') or '').casefold().split('(')[0]
                ]
                if len(matching) != 1 or matching[0]['id'] != target[1]['id']:
                    raise _OperationError('The recipient name is missing or ambiguous. Ask for a specific person or email.')
            recipients.append(target[1]['id'])
        self._results_delivery().update(recipient_ids=recipients, all_group_members=False)

    def op_set_results_all_group_members(self, op):
        choices = self.handles.options.get('results_delivery') or {}
        if not self.candidate.get('group_id') or choices.get('allow_all_group_members') is not True:
            raise _OperationError('All group members is available only in this workflow group.')
        if op['enabled'] and not re.search(
            r'\b(?:all|every|whole|entire)\b.{0,35}\b(?:members?|group|team|everyone)\b|\beveryone\b',
            self.context.audience_instruction, re.IGNORECASE,
        ):
            raise _OperationError('Ask whether all current group members should receive the results.')
        self._results_delivery().update(all_group_members=op['enabled'], recipient_ids=[])

    def op_set_workflow_runner(self, op):
        if op['runner'] == 'agent':
            agent = self._agent(op['agent'])
            current = self.candidate.get('selected_agent')
            # The runner select changes only runner_type; the agent picker writes the chosen option.
            if not (isinstance(current, dict) and _agent_key(current) == _agent_key(agent)):
                self.candidate['selected_agent'] = copy.deepcopy(agent)
            self._set(self.candidate, 'runner_type', 'agent')
            return
        model = self._model(op['model'])
        self._set(self.candidate, 'runner_type', 'model')
        self._set(self.candidate, 'model_endpoint_id', '' if model is None else model['endpoint_id'])
        self._set(self.candidate, 'model_id', '' if model is None else model['model_id'])
        self._set(self.candidate, 'model_scope_type', '' if model is None else model.get('scope_type', ''))
        self._set(self.candidate, 'model_scope_id', '' if model is None else model.get('scope_id', ''))

    def op_set_task_runner(self, op):
        _index, task = self._task(op['task'])
        if js_truthy(task.get('publication')):
            raise _OperationError('A publication task has no runner to change.', 'protected_workflow')
        current = task.get('runner') if isinstance(task.get('runner'), dict) else {}
        runner_type = op['runner']
        # TaskRunnerFields writes a fresh runner of the chosen type.
        if runner_type == 'inherit':
            if current.get('type') == 'inherit':
                return
            runner = {'type': 'inherit'}
        elif runner_type == 'agent':
            agent = self._agent(op['agent'])
            selected = current.get('selected_agent')
            if current.get('type') == 'agent' and isinstance(selected, dict) and _agent_key(selected) == _agent_key(agent):
                return
            runner = {'type': 'agent', 'selected_agent': copy.deepcopy(agent)}
        else:
            model = self._model(op['model'])
            if (current.get('type') == 'model' and current.get('model_endpoint_id') == model['endpoint_id']
                    and current.get('model_id') == model['model_id']
                    and current.get('model_scope_type') == model.get('scope_type', '')
                    and current.get('model_scope_id') == model.get('scope_id', '')):
                return
            runner = {
                'type': 'model', 'model_endpoint_id': model['endpoint_id'], 'model_id': model['model_id'],
                'model_scope_type': model.get('scope_type', ''), 'model_scope_id': model.get('scope_id', ''),
            }
        task['runner'] = runner
        self.touched_tasks.add(task['id'])

    # -- tasks -------------------------------------------------------------

    def _refuse_structured(self):
        if self.structured:
            raise _OperationError(
                'This workflow has decisions or loops. Use add_step, move_step and remove_step for its steps.',
                'protected_workflow',
            )

    def _position_after(self, handle, moving_id=None):
        if handle == 'start':
            return 0
        task_id = self._task_id(handle)
        if task_id == moving_id:
            raise _OperationError('A task cannot be placed after itself.', 'task_self_reference')
        index = self._task_index(task_id)
        if index < 0:
            raise _OperationError('It names a task that is not in the draft.', 'handle_invalid')
        return index + 1

    def op_add_task(self, op):
        self._refuse_structured()
        key = op['key']
        if key in self.new_tasks:
            raise _OperationError('Each add_task needs its own key.', 'new_task_key_repeated')
        tasks = self._tasks()
        if len(tasks) >= self.max_tasks:
            raise _OperationError(f'A workflow can have at most {self.max_tasks} tasks.', 'task_limit')
        position = self._position_after(op['after']) if 'after' in op else len(tasks)
        task = create_workflow_task(len(tasks))
        task['id'] = _new_uuid()
        task['name'] = model_text(op['name'], 'The task name', ASSIST_TASK_NAME_MAX_LENGTH)
        task['instructions'] = model_text(
            op['instructions'], 'The instructions', ASSIST_TASK_INSTRUCTIONS_MAX_LENGTH, multiline=True,
        )
        tasks.insert(position, task)
        self._renumber()
        self.new_tasks[key] = task['id']
        self.added_tasks.append(task['id'])
        self.touched_tasks.add(task['id'])

    def op_remove_task(self, op):
        self._refuse_structured()
        index, task = self._task(op['task'])
        tasks = self._tasks()
        if len(tasks) <= 1:
            raise _OperationError('A workflow needs at least one task.', 'task_required')
        if task.get('approval') is not None:
            raise _OperationError('The task has an approval step, which only the user can remove.', 'protected_workflow')
        del tasks[index]
        self._renumber()
        self.removed_tasks.add(task['id'])
        self.touched_tasks.discard(task['id'])
        # A later task's inputs from the removed task go with it.
        for other in tasks:
            inputs = other.get('inputs')
            if isinstance(inputs, list) and any(_is_legacy_binding(item) and item.get('task_id') == task['id'] for item in inputs):
                other['inputs'] = [
                    item for item in inputs if not (_is_legacy_binding(item) and item.get('task_id') == task['id'])
                ]

    def op_move_task(self, op):
        self._refuse_structured()
        index, task = self._task(op['task'])
        target = self._position_after(op['after'], moving_id=task['id'])
        tasks = self._tasks()
        del tasks[index]
        tasks.insert(target - 1 if target > index else target, task)
        self._renumber()

    def op_set_task_name(self, op):
        _index, task = self._task(op['task'])
        self._set(task, 'name', model_text(op['name'], 'The task name', ASSIST_TASK_NAME_MAX_LENGTH))

    def op_set_task_instructions(self, op):
        _index, task = self._task(op['task'])
        instructions = model_text(op['instructions'], 'The instructions', ASSIST_TASK_INSTRUCTIONS_MAX_LENGTH, multiline=True)
        if self._set(task, 'instructions', instructions):
            self.touched_tasks.add(task['id'])

    def op_set_task_inputs(self, op):
        self._refuse_structured()
        _index, task = self._task(op['task'])
        inputs = task.get('inputs')
        mode = op['mode']
        # TaskInputs: automatic removes the field, none is an empty list, and bound tasks are listed.
        if mode == 'auto':
            if inputs is not None:
                del task['inputs']
            return
        if mode == 'none':
            if not (isinstance(inputs, list) and not inputs):
                task['inputs'] = []
            return
        producers = []
        for handle in op['from']:
            producer_id = self._task_id(handle)
            if producer_id == task['id']:
                raise _OperationError('A task cannot take input from itself.', 'task_self_reference')
            if producer_id not in producers:
                producers.append(producer_id)
        existing = [item for item in inputs if _is_legacy_binding(item)] if isinstance(inputs, list) else []
        bindings = [item for item in existing if item.get('task_id') in producers]
        bound = {item.get('task_id') for item in bindings}
        names = [item.get('name') for item in bindings]
        for producer_id in producers:
            if producer_id in bound:
                continue
            producer = self._tasks()[self._task_index(producer_id)]
            # The editor does not keep input names unique; the save requires it, so a repeat gets a suffix.
            name = _unique_name(safe_workflow_alias(producer.get('name'), 'input'), names)
            names.append(name)
            bindings.append({
                'name': name, 'task_id': producer_id, 'output': 'authoritative', 'required': True,
                'expected_kind': _producer_kind(producer),
            })
        if not (isinstance(inputs, list) and same_editor_value(inputs, bindings)):
            task['inputs'] = bindings

    # -- documents ---------------------------------------------------------

    def _new_reference(self, identity, label):
        references = self._references()
        if len(references) >= ASSIST_MAX_REFERENCES:
            raise _OperationError(f'A workflow can have at most {ASSIST_MAX_REFERENCES} shared references.')
        scope_type, scope_id, document_id = identity
        name = _unique_name(safe_workflow_alias(label, 'reference'), [item.get('name') for item in _rows(references)])
        # The picker's ID, unless it is too long or another document already uses it.
        taken = {item.get('id') for item in _rows(references)}
        stored = self.context.stored_workflow or {}
        taken.update(
            item.get('id') for item in _rows(stored.get('reference_inputs'))
            if reference_identity(item, self.user_id) != identity
        )
        reference_id = f'{scope_type}:{scope_id}:{document_id}'
        if len(reference_id) > ASSIST_REFERENCE_ID_MAX_LENGTH or reference_id in taken:
            reference_id = _new_uuid()
        reference = {
            'id': reference_id, 'name': name, 'document_id': document_id, 'scope_type': scope_type, 'scope_id': scope_id,
        }
        references.append(reference)
        self.new_references.append(reference_id)
        return reference

    def op_bind_reference(self, op):
        identity, reference, label = self._document(op['document'])
        created = reference is None
        if created:
            reference = self._new_reference(self._known_scope(identity), label)
        reference_id = reference['id']
        if op['tasks'] == 'all':
            listed = None
        else:
            listed = {self._task_id(handle) for handle in op['tasks']}
        others = [item.get('id') for item in _rows(self.candidate.get('reference_inputs')) if item is not reference]
        for task in self._tasks():
            reference_ids = task.get('reference_ids')
            if listed is None or task['id'] in listed:
                if isinstance(reference_ids, list) and reference_id not in reference_ids:
                    task['reference_ids'] = [*reference_ids, reference_id]
            elif created and reference_ids is None:
                # A task reading every reference keeps reading only the ones it had.
                task['reference_ids'] = list(others)
        self.placed.add(identity)

    def op_set_task_references(self, op):
        _index, task = self._task(op['task'])
        current = task.get('reference_ids')
        mode = op['mode']
        if mode == 'all':
            if 'reference_ids' in task and current is not None:
                del task['reference_ids']
            return
        if mode == 'none':
            if not (isinstance(current, list) and not current):
                task['reference_ids'] = []
            return
        selected = []
        for handle in op['references']:
            identity, reference, _label = self._document(handle)
            if reference is None:
                raise _OperationError('It names a document that is not a shared reference. Use bind_reference first.',
                                      'reference_not_bound')
            if reference['id'] not in selected:
                selected.append(reference['id'])
            self.placed.add(identity)
        if not (isinstance(current, list) and same_editor_value(current, selected)):
            task['reference_ids'] = selected

    def op_unbind_reference(self, op):
        _identity, reference, _label = self._document(op['reference'])
        if reference is None:
            raise _OperationError('It names a document that is not a shared reference.', 'reference_not_bound')
        references = self._references()
        for position, item in enumerate(references):
            if item is reference:
                del references[position]
                break
        for task in self._tasks():
            reference_ids = task.get('reference_ids')
            if isinstance(reference_ids, list) and reference['id'] in reference_ids:
                task['reference_ids'] = [item for item in reference_ids if item != reference['id']]
        self.removed_references.append(reference['id'])

    def _conversation_references(self):
        if self.candidate.get('group_id'):
            raise _OperationError('Conversation references are available only in private personal workflows.', 'protected_workflow')
        references = self.candidate.get('conversation_reference_inputs')
        if not isinstance(references, list):
            references = []
            self.candidate['conversation_reference_inputs'] = references
        return references

    def _conversation_reference_by_id(self, reference_id):
        return next(
            (item for item in _rows(self.candidate.get('conversation_reference_inputs'))
             if item.get('reference_id') == reference_id),
            None,
        )

    def _conversation_reference_for_conversation(self, conversation_id):
        return next(
            (item for item in _rows(self.candidate.get('conversation_reference_inputs'))
             if any(ref.get('id') == conversation_id for ref in _rows(item.get('conversation_references')))),
            None,
        )

    def _conversation_target(self, handle):
        target = self.handles.resolve(handle)
        if target is None or target[0] not in ('conversation_reference', 'conversation'):
            raise _OperationError('It names a conversation that is not in the draft or the request.', 'handle_invalid')
        if target[0] == 'conversation_reference':
            reference = self._conversation_reference_by_id(target[1])
            if reference is None:
                raise _OperationError('It names a conversation reference that an earlier operation removed.', 'handle_invalid')
            conv_refs = _rows(reference.get('conversation_references'))
            conv_id = _string(conv_refs[0].get('id')) if conv_refs else ''
            return conv_id, reference, ''
        conv_id = target[1]
        entry = self.handles.conversations.get(self.handles.conversation_id_handles.get(conv_id)) or {}
        return conv_id, self._conversation_reference_for_conversation(conv_id), entry.get('title_label') or ''

    def _new_conversation_reference(self, conversation_id, label, message_ids=None):
        references = self._conversation_references()
        if len(references) >= 5:
            raise _OperationError('A workflow can have at most 5 conversation reference inputs.')
        name = _unique_name(
            safe_workflow_alias(label, 'conversation'),
            [item.get('name') for item in _rows(references)],
        )
        taken = {item.get('reference_id') for item in _rows(references)}
        reference_id = f'conv:{conversation_id}'
        if len(reference_id) > ASSIST_REFERENCE_ID_MAX_LENGTH or reference_id in taken:
            reference_id = _new_uuid()
        conv_entry = {'kind': 'conversation', 'id': conversation_id}
        if message_ids:
            conv_entry['message_ids'] = list(message_ids)
        reference = {
            'reference_id': reference_id, 'name': name,
            'conversation_references': [conv_entry],
        }
        references.append(reference)
        return reference

    def op_bind_conversation_reference(self, op):
        if self.candidate.get('group_id'):
            raise _OperationError('Conversation references are available only in private personal workflows.', 'protected_workflow')
        conversation_id, reference, label = self._conversation_target(op['conversation'])
        created = reference is None
        if created:
            entry = self.handles.conversations.get(self.handles.conversation_id_handles.get(conversation_id)) or {}
            reference = self._new_conversation_reference(
                conversation_id, label, message_ids=entry.get('message_ids'),
            )
        reference_id = reference['reference_id']
        if op['tasks'] == 'all':
            listed = None
        else:
            listed = {self._task_id(handle) for handle in op['tasks']}
        others = [
            item.get('reference_id') for item in _rows(self.candidate.get('conversation_reference_inputs'))
            if item is not reference
        ]
        for task in self._tasks():
            conv_ids = task.get('conversation_reference_ids')
            if listed is None:
                if isinstance(conv_ids, list) and reference_id not in conv_ids:
                    task['conversation_reference_ids'] = [*conv_ids, reference_id]
            elif task['id'] in listed:
                if conv_ids is None:
                    task['conversation_reference_ids'] = [*others, reference_id]
                elif isinstance(conv_ids, list) and reference_id not in conv_ids:
                    task['conversation_reference_ids'] = [*conv_ids, reference_id]
            elif created and conv_ids is None:
                task['conversation_reference_ids'] = list(others)

    def op_set_task_conversation_references(self, op):
        if self.candidate.get('group_id'):
            raise _OperationError('Conversation references are available only in private personal workflows.', 'protected_workflow')
        _index, task = self._task(op['task'])
        current = task.get('conversation_reference_ids')
        mode = op['mode']
        if mode == 'all':
            if 'conversation_reference_ids' in task and current is not None:
                del task['conversation_reference_ids']
            return
        if mode == 'none':
            if not (isinstance(current, list) and not current):
                task['conversation_reference_ids'] = []
            return
        selected = []
        for handle in op['references']:
            _conv_id, reference, _label = self._conversation_target(handle)
            if reference is None:
                raise _OperationError(
                    'It names a conversation that is not a shared conversation reference. Use bind_conversation_reference first.',
                    'reference_not_bound',
                )
            if reference['reference_id'] not in selected:
                selected.append(reference['reference_id'])
        if not (isinstance(current, list) and same_editor_value(current, selected)):
            task['conversation_reference_ids'] = selected

    def op_unbind_conversation_reference(self, op):
        _conv_id, reference, _label = self._conversation_target(op['reference'])
        if reference is None:
            raise _OperationError('It names a conversation that is not a shared conversation reference.', 'reference_not_bound')
        references = self._conversation_references()
        for position, item in enumerate(references):
            if item is reference:
                del references[position]
                break
        for task in self._tasks():
            conv_ids = task.get('conversation_reference_ids')
            if isinstance(conv_ids, list) and reference['reference_id'] in conv_ids:
                task['conversation_reference_ids'] = [item for item in conv_ids if item != reference['reference_id']]

    def _check_document_target(self, task):
        if js_truthy(task.get('publication')):
            raise _OperationError('A publication task has no document action.', 'protected_workflow')
        mode = document_action_mode(task.get('document_action'))
        if mode == 'current_item':
            raise _OperationError('The task analyzes the current loop document, which only the flow editor changes.',
                                  'protected_workflow')
        if mode == 'preserve':
            raise _OperationError('The task has an advanced document action that the assistant cannot change.',
                                  'protected_workflow')

    def _target_identity(self, handle):
        identity, _reference, _label = self._document(handle)
        return self._known_scope(identity)

    def op_set_task_document_target(self, op):
        _index, task = self._task(op['task'])
        self._check_document_target(task)
        current = task.get('document_action')
        current_mode = current.get('analysis_mode') if isinstance(current, dict) else None
        analysis_mode = op.get('analysis_mode') or (current_mode if current_mode in ('combined', 'per_document') else 'combined')
        action = op['action']
        if action == 'comparison':
            left = self._target_identity(op['left'])
            right = []
            for handle in op['right']:
                identity = self._target_identity(handle)
                if identity == left:
                    raise _OperationError('The left document cannot also be a right document.')
                if identity not in right:
                    right.append(identity)
            new_action = comparison_action_from_selection(left, right)
            placed = [left, *right]
        elif action == 'search' and op.get('search_mode') == 'relevance':
            new_action = document_action_from_selection('search', [], relevance=True, analysis_mode=analysis_mode)
            placed = []
        else:
            placed = []
            for handle in op['documents']:
                identity = self._target_identity(handle)
                if identity not in placed:
                    placed.append(identity)
            new_action = document_action_from_selection(action, placed, analysis_mode=analysis_mode)
            if action in ('merge', 'choose'):
                new_action.update({
                    'type': action, 'target_mode': 'selected',
                    'document_sources': [
                        {'scope_type': kind, **({'scope_id': scope_id} if kind != 'personal' else {}), 'document_id': identity}
                        for kind, scope_id, identity in placed
                    ],
                    **{key: op[key] for key in ('merge_kind', 'output_format', 'output_file_name') if key in op},
                })
        if not (isinstance(current, dict) and same_editor_value(current, new_action)):
            task['document_action'] = new_action
            self.touched_tasks.add(task['id'])
        self.placed.update(placed)

    def op_clear_task_document_target(self, op):
        _index, task = self._task(op['task'])
        self._check_document_target(task)
        if document_action_mode(task.get('document_action')) != 'none':
            task['document_action'] = {'type': 'none'}
            self.touched_tasks.add(task['id'])

    def op_set_task_document_scope(self, op):
        _index, task = self._task(op['task'])
        self._check_document_target(task)
        scopes = []
        for handle in op['workspaces']:
            resolved = self.handles.resolve(handle)
            if resolved is None or resolved[0] != 'workspace':
                raise _OperationError('Choose workspaces from the authorized choices.')
            scopes.append({key: resolved[1][key] for key in ('scope_type', 'scope_id') if key in resolved[1]})
        kinds = {scope['scope_type'] for scope in scopes}
        if op['action'] != 'search' and len(kinds) > 1 and 'personal' not in kinds:
            raise _OperationError('This all-files mode cannot combine group and public sources without My workspace. Use separate tasks.')
        task['document_action'] = {
            'type': op['action'], 'target_mode': 'selected' if op['target_mode'] == 'relevance' else op['target_mode'],
            'doc_scope': next(iter(kinds)) if len(kinds) == 1 else 'all', 'document_ids': [],
            'active_group_ids': [scope['scope_id'] for scope in scopes if scope['scope_type'] == 'group'],
            'active_public_workspace_id': [scope['scope_id'] for scope in scopes if scope['scope_type'] == 'public'],
            **({'relevance_scopes': scopes} if op['action'] == 'search' else {}),
            **{key: op[key] for key in ('merge_kind', 'output_format') if key in op},
        }
        self.touched_tasks.add(task['id'])

    def op_set_task_merge_options(self, op):
        _index, task = self._task(op['task'])
        action = task.get('document_action') or {}
        if action.get('type') not in ('merge', 'choose'):
            raise _OperationError('Set a Merge action or explicit runtime Merge constraints before editing Merge options.')
        options = copy.deepcopy(op['merge_options'])
        if 'column_aliases' in options:
            options['column_aliases'] = {item['column']: item['aliases'] for item in options['column_aliases']}
        action['merge_options'] = options
        if 'output_file_name' in op:
            action['output_file_name'] = op['output_file_name']
        self.touched_tasks.add(task['id'])

    def op_set_task_document_selection(self, op):
        _index, task = self._task(op['task'])
        self._check_document_target(task)
        scopes = []
        for handle in op['workspaces']:
            resolved = self.handles.resolve(handle)
            if resolved is None or resolved[0] != 'workspace':
                raise _OperationError('Choose a workspace from the authorized choices.')
            workspace = resolved[1]
            scopes.append({key: workspace[key] for key in ('scope_type', 'scope_id') if key in workspace})
        try:
            selection = normalize_document_selection({
                'scopes': scopes, 'filters': op['filters'], 'on_empty': op['on_empty'],
                **({'time_basis': op['time_basis']} if 'time_basis' in op else {}),
            })
        except ValueError:
            raise _OperationError('Review the document selector values and regular expression.') from None
        kinds = {scope['scope_type'] for scope in scopes}
        task['document_action'] = {
            'type': op['action'], 'target_mode': 'recent', 'document_ids': [],
            'doc_scope': next(iter(kinds)) if len(kinds) == 1 else 'all',
            'active_group_ids': [scope['scope_id'] for scope in scopes if scope['scope_type'] == 'group'],
            'active_public_workspace_id': [scope['scope_id'] for scope in scopes if scope['scope_type'] == 'public'],
            'recent_window_minutes': op['recent_window_minutes'], 'document_selection': selection,
            'analysis_mode': op.get('analysis_mode', 'combined'),
            **{key: op[key] for key in ('merge_kind', 'output_format', 'output_file_name') if key in op},
        }
        self.touched_tasks.add(task['id'])

    def _selected_action(self, task_handle):
        _index, task = self._task(task_handle)
        self._check_document_target(task)
        action = task.get('document_action')
        if not isinstance(action, dict) or action.get('target_mode') != 'recent' or not action.get('document_selection'):
            raise _OperationError('This task has no guided recent-document selector to update.')
        return task, action

    def op_update_task_document_window(self, op):
        task, action = self._selected_action(op['task'])
        action['recent_window_minutes'] = op['recent_window_minutes']
        if action['document_selection'].pop('window', None) and action['document_selection']['on_empty'] == 'skip_run':
            # A window of minutes is always rolling, and only a since-last-run window can skip the run.
            action['document_selection']['on_empty'] = 'report'
        self.touched_tasks.add(task['id'])

    def op_replace_task_document_filter(self, op):
        task, action = self._selected_action(op['task'])
        parent = action['document_selection']
        key = 'filters'
        for index in op['path']:
            node = parent[key]
            if not isinstance(node, dict) or not isinstance(node.get('conditions'), list) or index >= len(node['conditions']):
                raise _OperationError('Choose a current document filter path from the draft.')
            parent, key = node['conditions'], index
        if not isinstance(parent[key], dict) or 'conditions' in parent[key]:
            raise _OperationError('Replace one metadata condition, not an entire filter group.')
        parent[key] = copy.deepcopy(op['filter'])
        try:
            action['document_selection'] = normalize_document_selection(action['document_selection'])
        except ValueError:
            raise _OperationError('Review the document filter values and regular expression.') from None
        self.touched_tasks.add(task['id'])

    # -- finishing ---------------------------------------------------------

    def finish(self, output):
        """End-of-apply checks, then the alert fields; returns problems as server-authored messages."""
        messages = []
        if self.alert_settings is not None:
            messages.extend(self._finish_alerts())
            rules = [rule for _index, rule in self.alert_rules]
        else:
            rules = workflow_alert_config(self.candidate)['alert_rules']
        if self.removed_tasks and any(self._watches_removed_task(rule) for rule in rules):
            messages.append('An alert rule watches a task that this reply removes. Remove that rule too, or keep the task.')
        if not self.structured and _invalid_input_pairs(self.candidate) - _invalid_input_pairs(self.draft):
            messages.append('A task takes input from a task that is missing or comes after it. Inputs must come from earlier tasks.')
        for handle in output.get('email_tasks') or []:
            try:
                task_id = self._task_id(handle)
            except _OperationError:
                messages.append('email_tasks names a task that is not in the changed workflow.')
                break
            if task_id not in self.email_tasks:
                self.email_tasks.append(task_id)
        return messages

    def _watches_removed_task(self, rule):
        scope = rule.get('scope') if isinstance(rule, dict) else None
        return isinstance(scope, dict) and scope.get('type') == 'task' and scope.get('task_id') in self.removed_tasks

    def _finish_alerts(self):
        settings = self.alert_settings
        rules = [rule for _index, rule in self.alert_rules]
        messages = []
        if self.added_rules and settings['alert_mode'] != 'rules':
            messages.append('Alert rules only send alerts when the alert mode is rules. Set the mode to rules, or leave the rule out.')
        if settings['alert_mode'] == 'every_run' and settings['alert_priority'] == 'none':
            messages.append('Alerts on every run need a priority: low, medium or high.')
        if settings['alert_mode'] == 'rules' and not rules:
            messages.append('The rules alert mode needs at least one alert rule.')
        if len(rules) > ASSIST_ALERT_MAX_RULES:
            messages.append(f'A workflow can have at most {ASSIST_ALERT_MAX_RULES} alert rules.')
        original_rules = workflow_alert_config(self.draft)['alert_rules']
        for index, rule in enumerate(rules):
            original_index = self.alert_rules[index][0]
            if original_index is not None and same_editor_value(rule, original_rules[original_index]):
                continue
            try:
                normalize_alert_rule(
                    rule, task_ids={task['id'] for task in self._tasks()}, index=index,
                    workflow_scope='group' if self.candidate.get('group_id') else 'personal',
                )
            except WorkflowAlertValidationError:
                messages.append(
                    f'Alert rule {index + 1} is invalid. Use pop-up delivery for acknowledgment, sound or size; '
                    'repeat sound requires acknowledgment. Check its condition and task scope too.'
                )
        final = {
            'alert_mode': settings['alert_mode'], 'alert_priority': settings['alert_priority'],
            'alert_rules': rules, 'alert_evaluation': settings['alert_evaluation'],
        }
        # Nothing is written when the alerts end up as they began.
        if not messages and not same_editor_value(final, workflow_alert_config(self.draft)):
            self.candidate.update(copy.deepcopy(final))
        return messages

    def info(self):
        task_order = [task['id'] for task in self._tasks()]
        return {
            'added_tasks': [task_id for task_id in self.added_tasks if task_id not in self.removed_tasks],
            'removed_tasks': [task['id'] for task in _rows(self.draft.get('tasks')) if task.get('id') in self.removed_tasks],
            'touched_tasks': [task_id for task_id in task_order if task_id in self.touched_tasks],
            'new_references': [item for item in self.new_references if item not in self.removed_references],
            'placed_documents': set(self.placed),
            'email_tasks': list(self.email_tasks),
            'converted': self.converted,
        }


def apply_assist_operations(draft, output, handles, context):
    """Apply a schema-valid reply's operations to a deep copy of ``draft``.

    Returns ``(candidate, info)``. The candidate is the draft with only the operations' changes:
    it is not normalized, so it differs from the draft exactly where an operation changed it.
    Raises ``AssistApplyError`` with server-authored messages when any operation cannot be
    applied; nothing is applied then.
    """
    applier = _Applier(draft, handles, context)
    messages = []
    diagnostics = []
    for position, operation in enumerate(output.get('operations') or [], start=1):
        name = operation['op']
        try:
            getattr(applier, f'op_{name}')(operation)
        except _OperationError as exc:
            messages.append(f'Operation {position} ({name}): {exc.message}')
            diagnostics.append({'assist_rule': exc.rule, 'operation_index': position, 'assist_operation': name})
            if len(messages) >= _MAX_SCHEMA_ERRORS:
                break
    if not messages:
        messages = applier.finish(output)
        if messages:
            diagnostics.append({'assist_rule': 'candidate_invalid'})
    if not messages and any(operation['op'].startswith('set_results_') for operation in output.get('operations') or []):
        try:
            normalize_results_delivery(
                applier.candidate.get('results_delivery'),
                workflow_scope='group' if draft.get('group_id') else 'personal',
            )
        except ValueError:
            messages.append('Choose a valid results destination and an explicit authorized shared audience.')
            diagnostics.append({'assist_rule': 'candidate_invalid'})
    if messages:
        raise AssistApplyError(messages, diagnostics=diagnostics)
    return applier.candidate, applier.info()


_SCHEMA_DIAGNOSTIC_RULES = {
    'required': 'schema_required', 'additionalProperties': 'schema_additional_properties',
    'not': 'schema_not', 'enum': 'schema_enum', 'const': 'schema_const', 'type': 'schema_type',
    'pattern': 'schema_pattern', 'minLength': 'schema_min_length', 'maxLength': 'schema_max_length',
    'minItems': 'schema_min_items', 'maxItems': 'schema_max_items', 'uniqueItems': 'schema_unique_items',
    'minimum': 'schema_minimum', 'maximum': 'schema_maximum', 'oneOf': 'schema_one_of',
}


def _schema_errors(validator, instance, prefix, diagnostics=None, *, position=0, operation=None):
    errors = sorted(validator.iter_errors(instance), key=lambda item: (list(map(str, item.absolute_path)), item.validator))
    if diagnostics is not None:
        for error in errors[:_MAX_SCHEMA_ERRORS]:
            if len(diagnostics) >= ASSIST_DIAGNOSTIC_LIMIT:
                break
            diagnostics.append({
                'assist_rule': _SCHEMA_DIAGNOSTIC_RULES.get(error.validator, 'schema_invalid'),
                'operation_index': position, 'assist_operation': operation,
            })
    return [f'{prefix}{_schema_error_message(error)}' for error in errors[:_MAX_SCHEMA_ERRORS]]


def validate_assist_output(output, *, diagnostics=None):
    """Schema errors in the model's parsed reply, as server-authored messages; empty when it is valid."""
    if not isinstance(output, dict):
        if diagnostics is not None:
            diagnostics.append({'assist_rule': 'reply_not_object'})
        return ['The reply must be a JSON object.']
    messages = _schema_errors(_ENVELOPE_VALIDATOR, output, '', diagnostics)
    if messages:
        return messages
    for position, operation in enumerate(output.get('operations') or [], start=1):
        name = operation['op']
        prefix = f'Operation {position} ({name}): '
        messages.extend(_schema_errors(_OPERATION_VALIDATORS[name], operation, prefix, diagnostics,
                                       position=position, operation=name))
        if len(messages) >= _MAX_SCHEMA_ERRORS:
            break
    return messages[:_MAX_SCHEMA_ERRORS]
