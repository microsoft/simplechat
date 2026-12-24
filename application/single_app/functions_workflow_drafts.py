# functions_workflow_drafts.py
"""Workflow draft service: validate, build and create workflows proposed from chat.

Chat orchestration proposes a workflow as a *blueprint*: a small, closed JSON document with a
name, a trigger, one to five tasks, alert preferences and a Run as choice. This module

* validates a blueprint against a closed JSON Schema (Draft 2020-12) that names no destinations,
  endpoints, URLs, deployments, models, secrets or raw document ids. Documents, agents and File
  Sync sources are request-local *handles*: the caller maps each handle to a record the server
  already authorized, and a handle the caller did not map is an error;
* maps a valid blueprint to a version 2 task-based workflow payload, deterministically: the same
  blueprint, handles and proposal always produce the same definition;
* dry-runs that payload through the same build step a save uses, returning the normalized
  workflow document or stable, repairable errors. A dry run writes nothing: no workflow record,
  no conversation, no notification and no blob, Key Vault or Microsoft 365 call. It needs no
  Flask request or application context, so it can run on an executor thread; identity, roles
  and settings are passed in;
* creates the accepted workflow at most once per proposal, under an id derived from the user and
  the proposal, with server-only ``origin`` provenance and the per-user cap on workflows created
  from chat.

Every error is ``{'code', 'message', 'path'}``: a stable machine code, a bounded message built
only from fixed text and schema limits, never from caller input, and an RFC 6901 JSON pointer
into the blueprint or payload. Two failures raise instead, because no repair can fix them: a
malformed handle map or origin (``ValueError``, a caller bug) and a misconfigured administrator
limit (``WorkflowLoopLimitError``, a server fault).
"""

import copy
import json
import logging
import re
import uuid
from datetime import datetime, timezone

from jsonschema import Draft202012Validator
from functions_workflow_merge_schema import workflow_merge_options_schema as _merge_options_schema

from content_screening.contracts import DocumentHeldError
from functions_appinsights import log_event
from functions_document_actions import (
    DOCUMENT_ACTION_TYPE_ANALYZE,
    DOCUMENT_ACTION_TYPE_MERGE,
    MERGE_KIND_OPTION_KEYS,
    MERGE_KIND_OUTPUT_FORMATS,
    MERGE_KIND_TABULAR,
    MERGE_KINDS_AVAILABLE,
    get_enabled_document_action_types,
    is_document_action_enabled,
    normalize_document_action_config,
)
from functions_file_sync import (
    FILE_SYNC_SCOPE_GROUP,
    FILE_SYNC_SCOPE_PERSONAL,
    FILE_SYNC_SCOPE_PUBLIC,
    get_authorized_sync_source,
    is_file_sync_enabled_for_group,
    is_file_sync_enabled_for_public_workspace,
    is_file_sync_enabled_for_user,
)
from functions_group_workflows import build_group_workflow_document
from functions_m365_enterprise import M365_SOURCE_ORDER
from functions_orchestration_workflow_availability import (
    WORKFLOW_OPERATION_CREATE,
    workflow_finding_text,
    workflow_operation_findings,
)
from functions_personal_workflows import (
    WORKFLOW_FILE_SYNC_MAX_SOURCES,
    build_personal_workflow_document,
    count_personal_orchestration_workflows,
    create_personal_workflow_if_absent,
    get_personal_workflow,
    get_workflow_max_tasks,
    normalize_personal_workflow_task_runner,
    resolve_personal_workflow_agent_type,
    revise_personal_workflow,
)
from functions_settings import is_user_workflows_enabled_for_user, read_user_settings_snapshot
from functions_source_review import has_url_access_app_role, is_url_access_enabled_for_user
from functions_workflow_bindings import authorize_workflow_reference
from functions_workflow_alert_authoring import alert_rule_properties
from functions_workflow_alerts import (
    WORKFLOW_ALERT_MAX_RULES,
    describe_alert_condition,
    normalize_alert_rule,
    resolve_alert_delivery,
)
from functions_workflow_definitions import (
    WorkflowAlertValidationError,
    WorkflowCadenceError,
    WorkflowDefinitionConflict,
    WorkflowDefinitionError,
    WorkflowPublicValidationError,
    WorkflowSourceUnavailableError,
    existing_server_created_workflow,
    normalize_workflow_origin,
    workflow_definition_for_editor,
    workflow_definition_revision,
)
from functions_workflow_handoff_builder import (
    HANDOFF_CONTENT_MAX_LENGTH,
    HANDOFF_HANDLE_KINDS,
    HANDOFF_LOOP_SOURCE_DOCUMENTS,
    HANDOFF_LOOP_SOURCE_QUERY,
    HANDOFF_LOOP_SOURCES,
    HANDOFF_MAX_DOCUMENTS,
    HANDOFF_MAX_LOOP_ITEMS,
    HANDOFF_MAX_OUTPUTS,
    HANDOFF_MAX_SCOPES,
    HANDOFF_OUTPUT_FROM_REVIEWS,
    HANDOFF_MAX_TAGS,
    HANDOFF_SCOPE_TYPES,
    HANDOFF_SELECTION_ALL,
    HANDOFF_SELECTION_BEST,
    HANDOFF_SELECTION_MODES,
    HANDOFF_TAG_MAX_LENGTH,
    HANDOFF_TASK_COUNT,
    build_handoff_definition,
    handoff_disclosure,
    handoff_effective_loop_limit,
    handoff_handle_uses,
    handoff_loop_bound,
    handoff_loop_preview,
    HANDOFF_OUTPUT_SOURCES,
    handoff_output_task_count,
)
from functions_workflow_limits import (
    WorkflowLoopLimitError,
    get_chat_orchestration_max_workflows_per_user,
    get_orchestration_workflow_min_interval_seconds,
)
from functions_workflow_schedules import (
    SCHEDULE_TIMEZONE_ERROR,
    WORKFLOW_SCHEDULE_DAYS,
    WORKFLOW_SCHEDULE_FREQUENCIES,
    enforce_orchestration_workflow_cadence,
    normalize_workflow_schedule,
)


WORKFLOW_BLUEPRINT_SCHEMA_ID = 'urn:simplechat:workflow-blueprint:1'
# Namespace for every id this module derives, so a proposal always maps to the same workflow.
WORKFLOW_DRAFT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, 'urn:simplechat:workflow-drafts')
WORKFLOW_ORIGIN_SOURCE_ORCHESTRATION = 'orchestration'

BLUEPRINT_MAX_TASKS = 5
# Serialized as UTF-8, so a blueprint in any script still fits at its full field limits.
BLUEPRINT_MAX_BYTES = 131072
BLUEPRINT_MAX_DEPTH = 16
BLUEPRINT_NAME_MAX_LENGTH = 120
BLUEPRINT_DESCRIPTION_MAX_LENGTH = 1000
BLUEPRINT_TASK_TITLE_MAX_LENGTH = 120
BLUEPRINT_TASK_INSTRUCTIONS_MAX_LENGTH = 4000
BLUEPRINT_TASK_MAX_INPUTS = 10
BLUEPRINT_MAX_SOURCES = WORKFLOW_FILE_SYNC_MAX_SOURCES
BLUEPRINT_TIMEZONE_MAX_LENGTH = 64
BLUEPRINT_MAX_HANDLES = 100
BLUEPRINT_HANDLE_PATTERN = r'^[a-z][a-z0-9_-]{0,63}$'
BLUEPRINT_TIME_PATTERN = r'^([01][0-9]|2[0-3]):[0-5][0-9]$'
BLUEPRINT_TEXT_PATTERN = r'\S'
BLUEPRINT_TRIGGER_TYPES = ('manual', 'calendar', 'interval', 'file_sync')
BLUEPRINT_INTERVAL_UNITS = ('minutes', 'hours')
BLUEPRINT_RUNNER_TYPES = ('agent', 'model')
BLUEPRINT_ALERT_MODES = ('every_run', 'failures_only')
BLUEPRINT_ALERT_SEVERITIES = ('info', 'low')
BLUEPRINT_RUN_AS = ('self', 'none')
BLUEPRINT_SCOPE_TYPES = (FILE_SYNC_SCOPE_PERSONAL, FILE_SYNC_SCOPE_GROUP, FILE_SYNC_SCOPE_PUBLIC)
BLUEPRINT_HANDLE_KINDS = ('documents', 'agents', 'sources')
# Where a merge task's files come from: its inputs, a sync, or the user's personal workspace.
BLUEPRINT_MERGE_FILES = ('inputs', 'changed', 'all', 'recent')
BLUEPRINT_MERGE_FILE_NAME_MAX_LENGTH = 100

DRAFT_MAX_ERRORS = 10
DRAFT_MESSAGE_MAX_LENGTH = 240
DRAFT_HANDLE_ID_MAX_LENGTH = 128
DRAFT_DOCUMENT_ID_MAX_LENGTH = 256

DRAFT_DEFAULT_ERROR_MESSAGE = 'The workflow draft is not valid.'
DRAFT_ERROR_MESSAGES = {
    'blueprint_invalid': 'The workflow blueprint is not valid.',
    'unsupported_field': 'This field is not supported. Remove it.',
    'too_many_tasks': 'This workflow has more tasks than allowed.',
    'trigger_invalid': 'The workflow trigger is not valid.',
    'cadence_below_minimum': 'Workflows created from chat cannot run this often.',
    'quota_exceeded': 'The limit on workflows created from chat is reached.',
    'agent_unavailable': 'This agent is not available to you. Choose another agent, or use the default model.',
    'reference_unknown': 'This handle does not name anything provided with this request.',
    'reference_unauthorized': 'This document is not available to you.',
    'file_sync_source_unavailable': 'This File Sync source is not available to you.',
    'workflow_conflict': 'A different workflow already uses this id.',
    'workflows_unavailable': 'Personal workflows are not available for this account.',
    'handoff_agent_unsupported': 'This agent cannot run hand-off tasks. Choose a local agent, or use the default model.',
    'handoff_analyze_unavailable': 'Document analysis is turned off, so this work cannot be handed off.',
    'handoff_edit_invalid': 'A hand-off must stay a manual, durable workflow and cannot use Microsoft 365 Run as.',
    'handoff_kind_mismatch': 'A different workflow already uses this id.',
    'handoff_limit_changed': 'The document limit changed since this hand-off was prepared. Ask again.',
    'handoff_loop_limit': 'This hand-off covers more documents than one run allows.',
    'handoff_unavailable': 'Workflows here cannot have the two tasks a hand-off needs.',
    'handoff_output_invalid': 'This file cannot be made with these options.',
    'handoff_output_instructions': 'Give a written file its instructions, and a file made from the reviews none.',
    'handoff_output_limit': 'Workflows here cannot have the tasks these files need.',
    'handoff_output_profile_unsupported': 'A hand-off cannot make a file with this format and profile.',
    'scope_unavailable': 'This workspace is not available to you.',
    'merge_unavailable': 'File merging is turned off by an administrator. Remove merge from this task.',
    'merge_inputs_required': 'A merge of input documents needs at least two input documents, in merge order.',
    'merge_trigger_required': 'Merging the files a sync changed needs a File Sync trigger.',
    'merge_runner_invalid': 'A merge task merges files with code, so it has no agent runner. Remove the runner.',
    'web_access_runner_invalid': (
        'Only a task on the default model reads the web through web_access. Remove web_access from an '
        'agent or merge task.'
    ),
    'web_access_unavailable': 'Web search or reading linked pages is not available to you for workflows.',
    'm365_sources_runner_invalid': (
        'Only a task on the default model reads Microsoft 365 through m365_sources. '
        'Remove m365_sources from an agent or merge task.'
    ),
    'merge_options_invalid': (
        'These merge options cannot be used: each kind takes only its own options ('
        + '; '.join(
            f"{kind} takes {', '.join(MERGE_KIND_OPTION_KEYS[kind])}"
            for kind in MERGE_KINDS_AVAILABLE if kind != MERGE_KIND_TABULAR
        )
        + '), mapped needs columns, key_columns needs dedupe_columns, a sheet name cannot be combined '
        'with all sheets, and a column is named once.'
    ),
    'merge_format_invalid': 'Choose an output_format this merge kind creates: ' + '; '.join(
        f"{kind} creates {' or '.join(MERGE_KIND_OUTPUT_FORMATS[kind])}" for kind in MERGE_KINDS_AVAILABLE
    ) + '.',
}
DRAFT_UNAVAILABLE_REFERENCE_MESSAGE = 'A document or source in this blueprint is not available to you.'
DRAFT_HANDLE_MAP_ERROR = 'The workflow draft handle map is malformed.'
DRAFT_URL_ACCESS_MESSAGE = 'URL Access is not available for workflows created from chat. Turn it off.'
# The web kinds a blueprint task may require (from 1.0.320), the chat capabilities of the same ids.
# A literal like BLUEPRINT_MAX_TASKS, so the draft service does not import the registry; a test
# keeps it equal to functions_orchestration_registry.WORKFLOW_WEB_TASK_KINDS.
BLUEPRINT_WEB_ACCESS_KINDS = ('web_search', 'url_fetch')
BLUEPRINT_URL_FETCH_KIND = 'url_fetch'
# The save route sets these from the user's roles; the runner trusts them, so no caller may supply them.
URL_ACCESS_AUTHORIZATION_FIELDS = ('url_access_authorized', 'url_access_authorized_by', 'url_access_authorized_at')

_HANDLE_RE = re.compile(BLUEPRINT_HANDLE_PATTERN)
_SAFE_PATH_KEY_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

def json_pointer(parts):
    """Return the RFC 6901 pointer for a sequence of object keys and array indexes; root is ''."""
    return ''.join('/' + str(part).replace('~', '~0').replace('/', '~1') for part in parts)


def _bounded_message(message):
    text = ' '.join(str(message or '').split())
    if len(text) > DRAFT_MESSAGE_MAX_LENGTH:
        text = text[:DRAFT_MESSAGE_MAX_LENGTH - 3].rstrip() + '...'
    return text


def draft_error(code, path='', message=None):
    """Build one draft error: a stable code, a bounded message and a JSON pointer.

    ``path`` is a pointer string or a sequence of keys and indexes. Without a message, the code's
    default message is used. Callers pass only fixed text or reviewed public messages.
    """
    code = str(code or 'blueprint_invalid')
    text = _bounded_message(message) if message else ''
    return {
        'code': code,
        'message': text or DRAFT_ERROR_MESSAGES.get(code, DRAFT_DEFAULT_ERROR_MESSAGE),
        'path': path if isinstance(path, str) else json_pointer(path),
    }


def _pointer_sort_key(path):
    if not path:
        return ()
    key = []
    for part in path[1:].split('/'):
        part = part.replace('~1', '/').replace('~0', '~')
        # Array indexes sort numerically and before object keys, so /tasks/2 precedes /tasks/10.
        key.append((0, int(part), '') if part.isascii() and part.isdigit() else (1, 0, part))
    return tuple(key)


def _finalize_errors(errors):
    unique = {}
    for error in errors:
        unique.setdefault((error['path'], error['code'], error['message']), error)
    ordered = sorted(
        unique.values(),
        key=lambda error: (_pointer_sort_key(error['path']), error['code'], error['message']),
    )
    return ordered[:DRAFT_MAX_ERRORS]


def _failure(errors, **extra):
    return {'ok': False, 'workflow': None, **extra, 'errors': _finalize_errors(errors)}


def _success(workflow, **extra):
    return {'ok': True, 'workflow': workflow, **extra, 'errors': []}


# ---------------------------------------------------------------------------
# Handles and derived ids
# ---------------------------------------------------------------------------

def _handle_text(value, max_length, required=True):
    if value is None and not required:
        return ''
    if not isinstance(value, str):
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    text = value.strip()
    if (required and not text) or len(text) > max_length:
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    return text


def _handle_scope_id(entry, scope_type, user_id):
    if scope_type == FILE_SYNC_SCOPE_PERSONAL:
        # A personal handle always belongs to the requesting user, never to another account.
        if entry.get('scope_id') not in (None, '', str(user_id)):
            raise ValueError(DRAFT_HANDLE_MAP_ERROR)
        return str(user_id)
    return _handle_text(entry.get('scope_id'), DRAFT_HANDLE_ID_MAX_LENGTH)


def _normalize_document_handle(entry, user_id):
    if entry.keys() - {'document_id', 'scope_type', 'scope_id'}:
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    scope_type = entry.get('scope_type')
    if scope_type not in BLUEPRINT_SCOPE_TYPES:
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    return {
        'document_id': _handle_text(entry.get('document_id'), DRAFT_DOCUMENT_ID_MAX_LENGTH),
        'scope_type': scope_type,
        'scope_id': _handle_scope_id(entry, scope_type, user_id),
    }


def _normalize_agent_handle(entry, user_id):
    if entry.keys() - {'id', 'name', 'is_global'}:
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    agent = {'id': _handle_text(entry.get('id'), DRAFT_HANDLE_ID_MAX_LENGTH)}
    name = _handle_text(entry.get('name'), DRAFT_HANDLE_ID_MAX_LENGTH, required=False)
    if name:
        agent['name'] = name
    is_global = entry.get('is_global', False)
    if not isinstance(is_global, bool):
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    agent['is_global'] = is_global
    return agent


def _normalize_source_handle(entry, user_id):
    if entry.keys() - {'scope_type', 'scope_id', 'source_id'}:
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    scope_type = entry.get('scope_type')
    if scope_type not in BLUEPRINT_SCOPE_TYPES:
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    return {
        'scope_type': scope_type,
        'scope_id': _handle_scope_id(entry, scope_type, user_id),
        'source_id': _handle_text(entry.get('source_id'), DRAFT_HANDLE_ID_MAX_LENGTH),
    }


_HANDLE_NORMALIZERS = {
    'documents': _normalize_document_handle,
    'agents': _normalize_agent_handle,
    'sources': _normalize_source_handle,
}


def normalize_workflow_draft_handles(handles, *, user_id):
    """Validate the caller's handle map and return a normalized copy.

    ``handles`` maps request-local names to records the caller already chose for this user::

        {'documents': {'q3_report': {'document_id', 'scope_type', 'scope_id'}},
         'agents': {'mail_agent': {'id', 'name', 'is_global'}},
         'sources': {'contracts': {'scope_type', 'scope_id', 'source_id'}}}

    Personal entries always belong to ``user_id``. The map is built by server code, not by a
    model, so a malformed map raises ``ValueError`` instead of returning draft errors. Mapping a
    handle does not authorize it: the dry run checks every mapped record for this user.
    """
    if handles is None:
        handles = {}
    if not isinstance(handles, dict) or handles.keys() - set(BLUEPRINT_HANDLE_KINDS):
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    normalized = {}
    for kind in BLUEPRINT_HANDLE_KINDS:
        entries = handles.get(kind)
        entries = {} if entries is None else entries
        if not isinstance(entries, dict) or len(entries) > BLUEPRINT_MAX_HANDLES:
            raise ValueError(DRAFT_HANDLE_MAP_ERROR)
        normalized[kind] = {}
        for handle, entry in entries.items():
            if not isinstance(handle, str) or not _HANDLE_RE.fullmatch(handle) or not isinstance(entry, dict):
                raise ValueError(DRAFT_HANDLE_MAP_ERROR)
            normalized[kind][handle] = _HANDLE_NORMALIZERS[kind](entry, user_id)
    return normalized


def _required_id(value, label):
    text = str(value or '').strip()
    if not text:
        raise ValueError(f'A {label} is required.')
    return text


def orchestration_workflow_id(user_id, proposal_id):
    """Return the workflow id chat orchestration uses for a proposal.

    The id depends only on the user and the proposal, so accepting the same proposal twice finds
    the first workflow instead of creating a second.
    """
    user_id = _required_id(user_id, 'user id')
    proposal_id = _required_id(proposal_id, 'proposal id')
    return str(uuid.uuid5(WORKFLOW_DRAFT_NAMESPACE, f'orchestration-workflow:{user_id}:{proposal_id}'))


def _derived_id(workflow_id, *parts):
    return str(uuid.uuid5(WORKFLOW_DRAFT_NAMESPACE, ':'.join([workflow_id, *(str(part) for part in parts)])))


# ---------------------------------------------------------------------------
# Blueprint schema
# ---------------------------------------------------------------------------

_CALENDAR_FIELDS = ('frequency', 'days_of_week', 'day_of_month', 'time_of_day', 'timezone')
_INTERVAL_FIELDS = ('unit', 'value')


def _forbid(*fields):
    # ``not: {required: [field]}`` rather than a ``false`` subschema, because jsonschema reports a
    # false subschema at its parent's path, which would hide the field to remove.
    return [{'not': {'required': [field]}} for field in fields]


def _when(field, values, then):
    values = [values] if isinstance(values, str) else list(values)
    condition = {'const': values[0]} if len(values) == 1 else {'enum': values}
    return {'if': {'required': [field], 'properties': {field: condition}}, 'then': then}


def _text_schema(max_length, required_text=True):
    schema = {'type': 'string', 'maxLength': max_length}
    if required_text:
        schema.update({'minLength': 1, 'pattern': BLUEPRINT_TEXT_PATTERN})
    return schema


def _calendar_properties():
    return {
        'frequency': {'enum': list(WORKFLOW_SCHEDULE_FREQUENCIES)},
        'days_of_week': {
            'type': 'array', 'minItems': 1, 'maxItems': len(WORKFLOW_SCHEDULE_DAYS), 'uniqueItems': True,
            'items': {'enum': list(WORKFLOW_SCHEDULE_DAYS)},
        },
        'day_of_month': {'type': 'integer', 'minimum': 1, 'maximum': 31},
        'time_of_day': {'type': 'string', 'pattern': BLUEPRINT_TIME_PATTERN},
        'timezone': {'type': 'string', 'minLength': 1, 'maxLength': BLUEPRINT_TIMEZONE_MAX_LENGTH},
    }


def _interval_properties():
    return {
        'unit': {'enum': list(BLUEPRINT_INTERVAL_UNITS)},
        'value': {'type': 'integer', 'minimum': 1, 'maximum': 59},
    }


def _calendar_rules():
    other_than = lambda frequency: [value for value in WORKFLOW_SCHEDULE_FREQUENCIES if value != frequency]
    return {
        'required': ['frequency', 'time_of_day', 'timezone'],
        'allOf': [
            _when('frequency', 'weekly', {'required': ['days_of_week']}),
            _when('frequency', other_than('weekly'), {'allOf': _forbid('days_of_week')}),
            _when('frequency', 'monthly', {'required': ['day_of_month']}),
            _when('frequency', other_than('monthly'), {'allOf': _forbid('day_of_month')}),
        ],
    }


def _interval_rules():
    return {
        'required': list(_INTERVAL_FIELDS),
        'allOf': [_when('unit', 'hours', {'properties': {'value': {'maximum': 24}}})],
    }


def _only(all_fields, *allowed):
    return _forbid(*[field for field in all_fields if field not in allowed])


def _file_sync_schedule_schema():
    properties = {'kind': {'enum': ['calendar', 'interval']}, **_calendar_properties(), **_interval_properties()}
    fields = tuple(field for field in properties if field != 'kind')
    return {
        'type': 'object',
        'additionalProperties': False,
        'required': ['kind'],
        'properties': properties,
        'allOf': [
            _when('kind', 'calendar', {'allOf': _only(fields, *_CALENDAR_FIELDS) + [_calendar_rules()]}),
            _when('kind', 'interval', {'allOf': _only(fields, *_INTERVAL_FIELDS) + [_interval_rules()]}),
        ],
    }


def _trigger_schema():
    properties = {
        'type': {'enum': list(BLUEPRINT_TRIGGER_TYPES)},
        **_calendar_properties(),
        **_interval_properties(),
        'source_ids': {
            'type': 'array', 'minItems': 1, 'maxItems': BLUEPRINT_MAX_SOURCES, 'uniqueItems': True,
            'items': {'$ref': '#/$defs/handle'},
        },
        'schedule': {'$ref': '#/$defs/file_sync_schedule'},
    }
    fields = tuple(field for field in properties if field != 'type')
    return {
        'type': 'object',
        'additionalProperties': False,
        'required': ['type'],
        'properties': properties,
        'allOf': [
            _when('type', 'manual', {'allOf': _only(fields)}),
            _when('type', 'calendar', {'allOf': _only(fields, *_CALENDAR_FIELDS) + [_calendar_rules()]}),
            _when('type', 'interval', {'allOf': _only(fields, *_INTERVAL_FIELDS) + [_interval_rules()]}),
            _when('type', 'file_sync', {
                'required': ['source_ids', 'schedule'],
                'allOf': _only(fields, 'source_ids', 'schedule'),
            }),
        ],
    }


def _merge_schema():
    return {
        'type': 'object',
        'additionalProperties': False,
        'required': ['files'],
        'description': (
            'Makes this task merge files with code instead of running a model. kind tabular appends the '
            'rows of CSV and Excel files into one CSV or Excel file; workbook puts each CSV or Excel file '
            'on its own sheet of one Excel workbook; pdf joins PDFs, in order, into one PDF; docx appends '
            'Word documents, in order, into one Word document; pptx appends the slides of PowerPoint decks, '
            'in order, into one deck. files: inputs '
            "merges the task's inputs (two or more document handles) in order; changed merges the files a "
            "File Sync trigger added or changed; all merges every matching file in the user's personal "
            'workspace; recent merges those added in the last recent_window_minutes. Rows are appended; '
            'rows are never matched on a key.'
        ),
        'properties': {
            'kind': {'enum': list(MERGE_KINDS_AVAILABLE)},
            'files': {'enum': list(BLUEPRINT_MERGE_FILES)},
            'output_format': {'enum': list(dict.fromkeys(
                output_format for kind in MERGE_KINDS_AVAILABLE for output_format in MERGE_KIND_OUTPUT_FORMATS[kind]
            ))},
            'file_name': _text_schema(BLUEPRINT_MERGE_FILE_NAME_MAX_LENGTH),
            'recent_window_minutes': {'type': 'integer', 'minimum': 1, 'maximum': 1440},
            'options': {'$ref': '#/$defs/merge_options'},
        },
    }


def _build_blueprint_schema():
    return {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        '$id': WORKFLOW_BLUEPRINT_SCHEMA_ID,
        'title': 'Workflow blueprint',
        'description': (
            'A workflow proposed from chat. Documents, agents and File Sync sources are handles '
            'supplied with the request; the blueprint never names ids, models, endpoints or URLs.'
        ),
        'type': 'object',
        'additionalProperties': False,
        'required': ['name', 'trigger', 'tasks'],
        'properties': {
            'name': _text_schema(BLUEPRINT_NAME_MAX_LENGTH),
            'description': _text_schema(BLUEPRINT_DESCRIPTION_MAX_LENGTH, required_text=False),
            'trigger': _trigger_schema(),
            'tasks': {
                'type': 'array', 'minItems': 1, 'maxItems': BLUEPRINT_MAX_TASKS,
                'items': {
                    'type': 'object',
                    'additionalProperties': False,
                    'required': ['title', 'instructions'],
                    'properties': {
                        'title': _text_schema(BLUEPRINT_TASK_TITLE_MAX_LENGTH),
                        'instructions': _text_schema(BLUEPRINT_TASK_INSTRUCTIONS_MAX_LENGTH),
                        'runner': {'$ref': '#/$defs/runner'},
                        'inputs': {
                            'type': 'array', 'maxItems': BLUEPRINT_TASK_MAX_INPUTS, 'uniqueItems': True,
                            'items': {'$ref': '#/$defs/handle'},
                        },
                        'merge': {'$ref': '#/$defs/merge'},
                        # Written by the server from task_actions: the Microsoft 365 sources a
                        # task on the default model reads through Enterprise Connections.
                        'm365_sources': {
                            'type': 'array', 'minItems': 1, 'maxItems': len(M365_SOURCE_ORDER), 'uniqueItems': True,
                            'items': {'enum': list(M365_SOURCE_ORDER)},
                        },
                        # Written by the server from task_actions (from 1.0.320): the web kinds a
                        # task on the default model requires, which it runs through the chat runtime.
                        'web_access': {
                            'type': 'array', 'minItems': 1, 'maxItems': len(BLUEPRINT_WEB_ACCESS_KINDS),
                            'uniqueItems': True, 'items': {'enum': list(BLUEPRINT_WEB_ACCESS_KINDS)},
                        },
                    },
                },
            },
            'alerts': {
                'type': 'object',
                'additionalProperties': False,
                'properties': {
                    'mode': {'enum': [*BLUEPRINT_ALERT_MODES, 'rules']},
                    'severity': {'enum': list(BLUEPRINT_ALERT_SEVERITIES)},
                    'rules': {
                        'type': 'array', 'minItems': 1, 'maxItems': WORKFLOW_ALERT_MAX_RULES,
                        'items': {
                            'type': 'object', 'additionalProperties': False,
                            'required': ['severity', 'condition'],
                            'properties': alert_rule_properties(
                                {'type': 'integer', 'minimum': 1, 'maximum': BLUEPRINT_MAX_TASKS},
                            ),
                        },
                    },
                },
                'allOf': [
                    _when('mode', 'rules', {'required': ['rules'], 'allOf': _forbid('severity')}),
                    {'if': {'not': {'required': ['mode'], 'properties': {'mode': {'const': 'rules'}}}},
                     'then': {'allOf': _forbid('rules')}},
                ],
            },
            'run_as': {'enum': list(BLUEPRINT_RUN_AS)},
            'durable': {'const': True},
        },
        '$defs': {
            # The pattern alone bounds a handle's length.
            'handle': {'type': 'string', 'pattern': BLUEPRINT_HANDLE_PATTERN},
            'runner': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['type'],
                'properties': {
                    'type': {'enum': list(BLUEPRINT_RUNNER_TYPES)},
                    'agent_ref': {'$ref': '#/$defs/handle'},
                },
                'allOf': [
                    _when('type', 'agent', {'required': ['agent_ref']}),
                    _when('type', 'model', {'allOf': _forbid('agent_ref')}),
                ],
            },
            'file_sync_schedule': _file_sync_schedule_schema(),
            'merge': _merge_schema(),
            'merge_options': _merge_options_schema(),
        },
    }


WORKFLOW_BLUEPRINT_SCHEMA = _build_blueprint_schema()
_BLUEPRINT_VALIDATOR = Draft202012Validator(WORKFLOW_BLUEPRINT_SCHEMA)


def workflow_blueprint_schema():
    """Return a copy of the closed blueprint schema, for a planner prompt or documentation."""
    return copy.deepcopy(WORKFLOW_BLUEPRINT_SCHEMA)


_TYPE_WORDS = {
    'object': 'an object', 'array': 'a list', 'string': 'text', 'integer': 'a whole number',
    'number': 'a number', 'boolean': 'true or false', 'null': 'null',
}


def _literal(value):
    return json.dumps(value, ensure_ascii=True)


def _schema_error_code(error, parts):
    if error.validator in ('additionalProperties', 'not') or error.validator is None:
        return 'unsupported_field'
    if error.validator == 'pattern' and error.validator_value == BLUEPRINT_HANDLE_PATTERN:
        return 'reference_unknown'
    if error.validator == 'maxItems' and parts == ['tasks']:
        return 'too_many_tasks'
    if parts and parts[0] == 'trigger':
        return 'trigger_invalid'
    return 'blueprint_invalid'


def _schema_error_details(error, parts):
    """Yield ``(extra path parts, message)`` for one schema error, from schema values only."""
    validator, value, instance = error.validator, error.validator_value, error.instance
    if validator == 'required':
        missing = [field for field in value if isinstance(instance, dict) and field not in instance]
        return [((field,), 'This field is required.') for field in missing] or [((), 'A required field is missing.')]
    if validator == 'additionalProperties':
        known = (error.schema or {}).get('properties') or {}
        extras = sorted(key for key in instance if key not in known) if isinstance(instance, dict) else []
        details = []
        for key in extras:
            if isinstance(key, str) and _SAFE_PATH_KEY_RE.fullmatch(key):
                details.append(((key,), 'This field is not supported. Remove it.'))
            else:
                # Never echo an unusual key; point at its object instead.
                details.append(((), 'This object has a field that is not supported. Remove it.'))
        return details or [((), 'This object has a field that is not supported. Remove it.')]
    if validator == 'not':
        fields = value.get('required') if isinstance(value, dict) else None
        if fields:
            return [((fields[0],), 'This field does not apply here. Remove it.')]
        return [((), 'This field does not apply here. Remove it.')]
    if validator is None:
        return [((), 'This field does not apply here. Remove it.')]
    if validator == 'type':
        types = value if isinstance(value, list) else [value]
        return [((), 'Must be ' + ' or '.join(_TYPE_WORDS.get(name, str(name)) for name in types) + '.')]
    if validator == 'enum':
        return [((), 'Must be one of: ' + ', '.join(_literal(item) for item in value) + '.')]
    if validator == 'const':
        return [((), f'Must be {_literal(value)}.')]
    if validator == 'minLength':
        return [((), 'Must not be empty.' if value == 1 else f'Must be at least {value} characters.')]
    if validator == 'maxLength':
        return [((), f'Must be {value} characters or fewer.')]
    if validator == 'pattern':
        if value == BLUEPRINT_TIME_PATTERN:
            return [((), 'Use 24-hour HH:MM time, such as 08:00.')]
        if value == BLUEPRINT_TEXT_PATTERN:
            return [((), 'Must contain text, not only spaces.')]
        if value == BLUEPRINT_HANDLE_PATTERN:
            return [((), 'This handle is not one provided with this request.')]
        return [((), 'This value has an invalid format.')]
    if validator == 'minItems':
        if parts == ['tasks']:
            return [((), 'Add at least one task.')]
        return [((), 'Must not be empty.' if value == 1 else f'Must have at least {value} items.')]
    if validator == 'maxItems':
        if parts == ['tasks']:
            return [((), f'A workflow created from chat can have up to {value} tasks.')]
        return [((), f'Must have {value} items or fewer.')]
    if validator == 'uniqueItems':
        return [((), 'Must not repeat an item.')]
    if validator == 'minimum':
        return [((), f'Must be at least {value}.')]
    if validator == 'maximum':
        return [((), f'Must be {value} or less.')]
    return [((), 'This value is not valid.')]


def _map_schema_error(error):
    parts = list(error.absolute_path)
    for extra, message in _schema_error_details(error, parts):
        path = parts + list(extra)
        yield draft_error(_schema_error_code(error, path if error.validator == 'required' else parts), path, message)


def _nested_too_deeply(value, limit=BLUEPRINT_MAX_DEPTH):
    stack = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, (dict, list)):
            if depth > limit:
                return True
            stack.extend((child, depth + 1) for child in (node.values() if isinstance(node, dict) else node))
    return False


def _prepare_blueprint(blueprint, *, validator=None, map_error=None):
    """Return ``(blueprint, errors)``: a JSON round-tripped copy of a valid blueprint, or its errors.

    ``validator`` and ``map_error`` default to the workflow blueprint schema; a hand-off passes its own.
    """
    if not isinstance(blueprint, dict):
        return None, [draft_error('blueprint_invalid', '', 'The workflow blueprint must be a JSON object.')]
    try:
        encoded = json.dumps(blueprint, ensure_ascii=False, allow_nan=False)
        size = len(encoded.encode('utf-8'))
    except (TypeError, ValueError, RecursionError):
        # ValueError covers NaN, circular references and unpaired surrogates.
        return None, [draft_error('blueprint_invalid', '', 'The workflow blueprint must contain only JSON values.')]
    if size > BLUEPRINT_MAX_BYTES:
        return None, [draft_error(
            'blueprint_invalid', '', f'The workflow blueprint must be {BLUEPRINT_MAX_BYTES} bytes or smaller.',
        )]
    candidate = json.loads(encoded)
    if _nested_too_deeply(candidate):
        return None, [draft_error('blueprint_invalid', '', 'The workflow blueprint is nested too deeply.')]
    validator = validator or _BLUEPRINT_VALIDATOR
    map_error = map_error or _map_schema_error
    errors = [mapped for error in validator.iter_errors(candidate) for mapped in map_error(error)]
    if not errors and validator is _BLUEPRINT_VALIDATOR:
        errors.extend(_blueprint_alert_errors(candidate))
    return (None, errors) if errors else (candidate, [])


def validate_workflow_blueprint(blueprint):
    """Check a blueprint against the closed schema alone. Returns a list of draft errors, empty when valid.

    This reads nothing: handles, agents, documents, sources, schedules and limits are checked by
    ``dry_run_workflow_blueprint``.
    """
    _prepared, errors = _prepare_blueprint(blueprint)
    return _finalize_errors(errors)


# ---------------------------------------------------------------------------
# Hand-off blueprint schema
# ---------------------------------------------------------------------------

WORKFLOW_HANDOFF_BLUEPRINT_SCHEMA_ID = 'urn:simplechat:workflow-handoff-blueprint:1'
HANDOFF_TASKS_MESSAGE = (
    'A hand-off has exactly two tasks: one that reviews each document and one that writes the report.'
)
HANDOFF_DOCUMENTS_MESSAGE = (
    f'A hand-off can name up to {HANDOFF_MAX_DOCUMENTS} documents. For more, use a workspace query.'
)


def _handoff_handle_list(max_items):
    return {
        'type': 'array', 'minItems': 1, 'maxItems': max_items, 'uniqueItems': True,
        'items': {'$ref': '#/$defs/handle'},
    }


def _handoff_loop_schema():
    return {
        'type': 'object',
        'additionalProperties': False,
        'required': ['source'],
        'properties': {
            'source': {'enum': list(HANDOFF_LOOP_SOURCES)},
            'documents': _handoff_handle_list(HANDOFF_MAX_DOCUMENTS),
            'scopes': _handoff_handle_list(HANDOFF_MAX_SCOPES),
            'tags': {
                'type': 'array', 'minItems': 1, 'maxItems': HANDOFF_MAX_TAGS, 'uniqueItems': True,
                'items': _text_schema(HANDOFF_TAG_MAX_LENGTH),
            },
            'content': _text_schema(HANDOFF_CONTENT_MAX_LENGTH),
            'selection': {'enum': list(HANDOFF_SELECTION_MODES)},
            'count': {'type': 'integer', 'minimum': 1, 'maximum': HANDOFF_MAX_LOOP_ITEMS},
        },
        'allOf': [
            _when('source', HANDOFF_LOOP_SOURCE_DOCUMENTS, {
                'required': ['documents'],
                'allOf': _forbid('scopes', 'tags', 'content', 'selection', 'count'),
            }),
            _when('source', HANDOFF_LOOP_SOURCE_QUERY, {
                'required': ['scopes', 'selection'],
                'allOf': [
                    *_forbid('documents'),
                    _when('selection', HANDOFF_SELECTION_BEST, {'required': ['content', 'count']}),
                    _when('selection', HANDOFF_SELECTION_ALL, {'allOf': _forbid('count')}),
                ],
            }),
        ],
    }


def _handoff_output_schema():
    # The request fields of a chat render_file step, the deliverable it delivers, and the
    # instructions for writing its content (from 1.0.210).
    from functions_generated_export_registry import GENERATED_FILE_EXPORT_REGISTRY

    return {
        'type': 'array', 'minItems': 1, 'maxItems': HANDOFF_MAX_OUTPUTS,
        'items': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['deliverable', 'output_format', 'profile'],
            'properties': {
                'deliverable': {'type': 'string', 'pattern': '^[A-Za-z][A-Za-z0-9_-]{0,63}$'},
                'description': _text_schema(300),
                'output_format': {'enum': [entry.format_id for entry in GENERATED_FILE_EXPORT_REGISTRY]},
                'profile': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'title': _text_schema(200),
                'sheet_name': _text_schema(31),
                'columns': {
                    'type': 'array', 'minItems': 1, 'maxItems': 200, 'uniqueItems': True,
                    'items': _text_schema(256),
                },
                'instructions': _text_schema(BLUEPRINT_TASK_INSTRUCTIONS_MAX_LENGTH),
            },
        },
    }


def _build_handoff_blueprint_schema():
    return {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        '$id': WORKFLOW_HANDOFF_BLUEPRINT_SCHEMA_ID,
        'title': 'Workflow hand-off blueprint',
        'description': (
            'A one-time workflow handed off from chat: a loop over named documents or a workspace '
            'query, a task that reviews each document and a task that writes the report, and '
            'optionally the files the plan declared. Documents, workspaces and agents are handles '
            'supplied with the request; the blueprint never names ids, models, endpoints or URLs.'
        ),
        'type': 'object',
        'additionalProperties': False,
        'required': ['name', 'loop', 'tasks'],
        'properties': {
            'name': _text_schema(BLUEPRINT_NAME_MAX_LENGTH),
            'description': _text_schema(BLUEPRINT_DESCRIPTION_MAX_LENGTH, required_text=False),
            'loop': _handoff_loop_schema(),
            'tasks': {
                'type': 'array', 'minItems': HANDOFF_TASK_COUNT, 'maxItems': HANDOFF_TASK_COUNT,
                'items': {
                    'type': 'object',
                    'additionalProperties': False,
                    'required': ['title', 'instructions'],
                    'properties': {
                        'title': _text_schema(BLUEPRINT_TASK_TITLE_MAX_LENGTH),
                        'instructions': _text_schema(BLUEPRINT_TASK_INSTRUCTIONS_MAX_LENGTH),
                        'runner': {'$ref': '#/$defs/runner'},
                    },
                },
            },
            'outputs': _handoff_output_schema(),
        },
        '$defs': {
            'handle': copy.deepcopy(WORKFLOW_BLUEPRINT_SCHEMA['$defs']['handle']),
            'runner': copy.deepcopy(WORKFLOW_BLUEPRINT_SCHEMA['$defs']['runner']),
        },
    }


WORKFLOW_HANDOFF_BLUEPRINT_SCHEMA = _build_handoff_blueprint_schema()
_HANDOFF_BLUEPRINT_VALIDATOR = Draft202012Validator(WORKFLOW_HANDOFF_BLUEPRINT_SCHEMA)


def workflow_handoff_blueprint_schema():
    """Return a copy of the closed hand-off blueprint schema, for a planner prompt or documentation."""
    return copy.deepcopy(WORKFLOW_HANDOFF_BLUEPRINT_SCHEMA)


def _map_handoff_schema_error(error):
    parts = list(error.absolute_path)
    if parts == ['tasks'] and error.validator in ('minItems', 'maxItems'):
        yield draft_error('blueprint_invalid', parts, HANDOFF_TASKS_MESSAGE)
    elif parts == ['loop', 'documents'] and error.validator == 'maxItems':
        yield draft_error('handoff_loop_limit', parts, HANDOFF_DOCUMENTS_MESSAGE)
    elif parts == ['loop', 'count'] and error.validator == 'maximum':
        yield draft_error(
            'handoff_loop_limit', parts, f'A hand-off can cover up to {HANDOFF_MAX_LOOP_ITEMS:,} documents.',
        )
    else:
        yield from _map_schema_error(error)


def validate_handoff_blueprint(blueprint):
    """Check a hand-off blueprint against its closed schema alone. Returns draft errors, empty when valid.

    This reads nothing: settings, handles, agents, documents and workspaces are checked by
    ``check_handoff_blueprint`` and ``dry_run_handoff_workflow``.
    """
    _prepared, errors = _prepare_blueprint(
        blueprint, validator=_HANDOFF_BLUEPRINT_VALIDATOR, map_error=_map_handoff_schema_error,
    )
    return _finalize_errors(errors)


# ---------------------------------------------------------------------------
# Read-only seams
# ---------------------------------------------------------------------------

def _memoized_user_settings_reader(reader=None):
    """Read each user's settings once per draft, without repairing them, and hand out copies.

    ``get_user_settings`` writes a missing or incomplete settings document back to Cosmos, so a
    dry run reads a snapshot instead.
    """
    source = reader or read_user_settings_snapshot
    cache = {}

    def read(user_id):
        key = str(user_id)
        if key not in cache:
            cache[key] = source(user_id)
        return copy.deepcopy(cache[key])

    return read


def _document_resolver(reader, resolve_document=None):
    cache = {}
    visible_workspaces = {}

    def resolve_default(arguments):
        # Search initializes application clients, so import it only when a draft resolves a document.
        from functions_public_workspaces import get_public_source_workspace_ids
        from functions_search_service import resolve_document_context

        options = {}
        if arguments.get('doc_scope') == FILE_SYNC_SCOPE_PUBLIC:
            # The resolver's own visibility lookup can repair the settings document; use the snapshot.
            user_id = str(arguments.get('user_id') or '')
            if user_id not in visible_workspaces:
                visible_workspaces[user_id] = get_public_source_workspace_ids(
                    user_id, user_settings=reader(user_id),
                )
            options['visible_public_workspace_ids'] = list(visible_workspaces[user_id])
        return resolve_document_context(**arguments, **options)

    def resolve(**arguments):
        key = json.dumps(arguments, sort_keys=True, default=str)
        if key not in cache:
            cache[key] = resolve_document(**arguments) if resolve_document is not None else resolve_default(arguments)
        return copy.deepcopy(cache[key])

    return resolve


def read_only_document_resolver(*, user_settings_reader=None, resolve_document=None):
    """Return a memoized document resolver that reads and never writes, for dry runs and creates.

    Pass ``resolve_document`` to wrap another resolver; the default resolves shared documents with
    the search service, applying V2 eligibility or classic curation from a settings snapshot.
    """
    return _document_resolver(_memoized_user_settings_reader(user_settings_reader), resolve_document)


def _draft_seams(user_settings_reader=None, resolve_document=None):
    reader = _memoized_user_settings_reader(user_settings_reader)
    return reader, _document_resolver(reader, resolve_document)


def _project_source(source):
    # The workflow stores only a source's name and type. The full sanitizer would also resolve the
    # source's workspace identity, which can read Key Vault; its name and type are the same.
    source = source if isinstance(source, dict) else {}
    return {'name': source.get('name'), 'source_type': source.get('source_type')}


# ---------------------------------------------------------------------------
# Deterministic builder
# ---------------------------------------------------------------------------

def _calendar_schedule_payload(fields):
    schedule = {
        'kind': 'calendar',
        'frequency': fields['frequency'],
        'time_of_day': fields['time_of_day'],
        'timezone': fields['timezone'],
    }
    if fields['frequency'] == 'weekly':
        schedule['days_of_week'] = list(fields['days_of_week'])
    if fields['frequency'] == 'monthly':
        schedule['day_of_month'] = int(fields['day_of_month'])
    return schedule


def _interval_schedule_payload(fields):
    return {'unit': fields['unit'], 'value': int(fields['value'])}


def _blueprint_schedule(trigger):
    """Return ``(schedule payload, path parts)`` for a scheduled trigger, or ``(None, ())``."""
    if trigger['type'] == 'calendar':
        return _calendar_schedule_payload(trigger), ('trigger',)
    if trigger['type'] == 'interval':
        return _interval_schedule_payload(trigger), ('trigger',)
    if trigger['type'] == 'file_sync':
        schedule = trigger['schedule']
        if schedule['kind'] == 'calendar':
            return _calendar_schedule_payload(schedule), ('trigger', 'schedule')
        return _interval_schedule_payload(schedule), ('trigger', 'schedule')
    return None, ()


def _trigger_fields(trigger, handles):
    schedule, _path = _blueprint_schedule(trigger)
    if trigger['type'] == 'manual':
        return {'trigger_type': 'manual'}
    if trigger['type'] in ('calendar', 'interval'):
        # Calendar schedules are stored under the interval trigger, beside interval schedules.
        return {'trigger_type': 'interval', 'schedule': schedule}
    return {
        'trigger_type': 'file_sync',
        'schedule': schedule,
        'file_sync': {
            'enabled': True,
            'wait_mode': 'complete',
            'continue_mode': 'changed',
            'use_changed_documents': True,
            'sources': [dict(handles['sources'][handle]) for handle in trigger['source_ids']],
        },
    }


def _alert_rule(workflow_id, key, name, severity, statuses):
    return {
        'id': _derived_id(workflow_id, 'alert', key),
        'name': name,
        'enabled': True,
        'severity': severity,
        'delivery': 'notify_only',
        'scope': {'type': 'final', 'task_id': ''},
        'condition': {'type': 'run_status', 'statuses': list(statuses)},
    }


def _blueprint_alert_rules(alerts, workflow_id, task_ids):
    rules = []
    for index, raw in enumerate(alerts['rules']):
        rule = copy.deepcopy(raw)
        scope = rule.get('scope', {'type': 'final'})
        task = scope.get('task')
        if scope['type'] == 'task' and task > len(task_ids):
            raise WorkflowAlertValidationError('The alert scope names a task that is not in the blueprint.')
        if rule['condition']['type'] in ('run_status', 'file_sync', 'agent_signal') and scope['type'] != 'final':
            raise WorkflowAlertValidationError('This alert condition must watch the whole run.')
        rule['scope'] = {
            'type': scope['type'], 'task_id': task_ids[task - 1] if scope['type'] == 'task' else '',
        }
        rule['id'] = _derived_id(workflow_id, 'alert', index)
        rules.append(normalize_alert_rule(rule, task_ids=set(task_ids), index=index, workflow_scope='personal'))
    return rules


def _blueprint_alert_errors(blueprint):
    alerts = blueprint.get('alerts') or {}
    if alerts.get('mode') != 'rules':
        return []
    try:
        _blueprint_alert_rules(alerts, 'validation', [str(index) for index in range(len(blueprint['tasks']))])
    except WorkflowAlertValidationError:
        return [draft_error(
            'blueprint_invalid', ('alerts', 'rules'),
            'Check alert task scopes and conditions. A record_value condition needs the scope of the task that '
            'calculates the records. Acknowledgment, sound and size require pop-up delivery; '
            'repeating sound also requires acknowledgment.',
        )]
    return []


def blueprint_alert_summary(blueprint):
    """Review disclosures from the same native rules used to build the workflow."""
    alerts = blueprint.get('alerts') or {}
    if alerts.get('mode') != 'rules':
        return {'mode': alerts.get('mode') or 'every_run', 'severity': alerts.get('severity') or 'info'}
    tasks = blueprint['tasks']
    rules = _blueprint_alert_rules(alerts, 'summary', [str(index) for index in range(len(tasks))])
    return {'mode': 'rules', 'rules': [{
        'name': rule['name'], 'enabled': rule['enabled'],
        'condition': (
            f"{describe_alert_condition(rule['condition'])} (minimum severity: {rule['condition']['min_severity']})"
            if rule['condition']['type'] == 'agent_signal'
            else f"{describe_alert_condition(rule['condition'])} (case-sensitive)"
            if rule['condition'].get('case_sensitive') else describe_alert_condition(rule['condition'])
        ),
        'scope': (
            tasks[int(rule['scope']['task_id'])]['title'] if rule['scope']['type'] == 'task'
            else 'Any task output' if rule['scope']['type'] == 'any_task' else 'Final output / whole run'
        ),
        'severity': rule['severity'], 'delivery': resolve_alert_delivery(rule['severity'], rule['delivery']),
        'require_acknowledgment': rule.get('require_acknowledgment', False),
        'sound': rule.get('sound', 'off'), 'size': rule.get('size', 'small'),
    } for rule in rules]}


def _alert_fields(alerts, workflow_id, task_ids=()):
    if alerts.get('mode') == 'rules':
        return {
            'alert_mode': 'rules', 'alert_priority': 'none',
            'alert_rules': _blueprint_alert_rules(alerts, workflow_id, task_ids),
            'alert_evaluation': {'on_error': 'skip'},
        }
    # The stored every_run mode always opens a pop-up, so a digest uses rules delivered to the bell.
    rules = []
    if alerts.get('mode', 'every_run') == 'every_run':
        rules.append(_alert_rule(workflow_id, 'completed', 'Run completed', alerts.get('severity', 'info'), ['completed']))
    rules.append(_alert_rule(workflow_id, 'errors', 'Run had errors', 'low', ['failed', 'completed_with_task_errors']))
    return {
        'alert_mode': 'rules',
        'alert_priority': 'none',
        'alert_rules': rules,
        'alert_evaluation': {'on_error': 'skip'},
    }


def _merge_options(options, *, aliases_as_pairs=False):
    """A blueprint's merge options in the stored form: column aliases become a column-to-names map.

    Validation reads the aliases as ordered pairs, so a column named twice is reported rather
    than silently overwritten.
    """
    options = copy.deepcopy(options or {})
    if 'column_aliases' in options:
        pairs = [(entry['column'], list(entry['aliases'])) for entry in options['column_aliases']]
        options['column_aliases'] = pairs if aliases_as_pairs else dict(pairs)
    return options


def _merge_kind(merge):
    return merge.get('kind') or MERGE_KIND_TABULAR


def _merge_document_action(merge, task, handles):
    """The workflow Merge action a blueprint task describes; its files are never reference documents."""
    kind = _merge_kind(merge)
    action = {
        'type': DOCUMENT_ACTION_TYPE_MERGE,
        'merge_kind': kind,
        'output_format': merge.get('output_format') or MERGE_KIND_OUTPUT_FORMATS[kind][0],
        'document_ids': [],
        'active_group_ids': [],
        'active_public_workspace_id': [],
    }
    if merge.get('file_name'):
        action['output_file_name'] = merge['file_name']
    if merge.get('options'):
        action['merge_options'] = _merge_options(merge['options'])
    files = merge['files']
    if files == 'inputs':
        documents = [handles['documents'][handle] for handle in task.get('inputs') or []]
        scopes = {document['scope_type'] for document in documents}
        action.update({
            'target_mode': 'selected',
            'document_ids': [document['document_id'] for document in documents],
            'doc_scope': next(iter(scopes)) if len(scopes) == 1 else 'all',
            'active_group_ids': list(dict.fromkeys(
                document['scope_id'] for document in documents if document['scope_type'] == FILE_SYNC_SCOPE_GROUP
            )),
            'active_public_workspace_id': list(dict.fromkeys(
                document['scope_id'] for document in documents if document['scope_type'] == FILE_SYNC_SCOPE_PUBLIC
            )),
        })
    elif files == 'changed':
        action.update({'target_mode': 'changed', 'doc_scope': 'all'})
    else:
        # A chat-created workflow is personal, so run-time discovery stays in the personal workspace.
        action.update({'target_mode': files, 'doc_scope': FILE_SYNC_SCOPE_PERSONAL})
        if files == 'recent' and merge.get('recent_window_minutes'):
            action['recent_window_minutes'] = merge['recent_window_minutes']
    return action


def _web_access_errors(blueprint):
    """Only a task on the default model reads the web through the chat runtime's own capabilities."""
    return [
        draft_error('web_access_runner_invalid', ('tasks', index, 'web_access'))
        for index, task in enumerate(blueprint['tasks'])
        if task.get('web_access') and ((task.get('runner') or {}).get('type') == 'agent' or task.get('merge'))
    ]


def _reads_linked_pages(blueprint):
    return any(BLUEPRINT_URL_FETCH_KIND in (task.get('web_access') or ()) for task in blueprint['tasks'])


def _payload_web_access_blueprint(payload):
    """An editor payload's tasks as the blueprint shape ``_url_access_grant`` reads.

    A task that requires reading linked pages through its chat execution, or inherits a workflow
    default that does, reads linked pages.
    """
    def required(configuration):
        return list((configuration or {}).get('required_capabilities') or ()) if isinstance(configuration, dict) else []

    default = required(payload.get('chat_execution'))
    tasks = payload.get('tasks') if isinstance(payload.get('tasks'), list) else []
    return {'tasks': [
        {'web_access': required(task.get('chat_execution')) if 'chat_execution' in task else default}
        for task in tasks if isinstance(task, dict)
    ]}


def _url_access_grant(blueprint, *, user_id, settings, user_info):
    """The URL Access grant a workflow that reads linked pages needs, from the accepting user's roles.

    Returns ``(fields, errors)``. The grant is the one the save route writes from the saving user's
    roles (``route_backend_workflows``), and a run restores the URL Access role only from it, so no
    payload may supply it. A user without the role gets no grant: where the role is not required,
    reading linked pages needs none. A workflow that reads no linked page gets no fields, as before.
    """
    if not _reads_linked_pages(blueprint):
        return {}, []
    roles = user_info.get('roles') if isinstance(user_info, dict) else None
    if not is_url_access_enabled_for_user(settings, user_roles=roles):
        return {}, [
            draft_error('web_access_unavailable', ('tasks', index, 'web_access'))
            for index, task in enumerate(blueprint['tasks'])
            if BLUEPRINT_URL_FETCH_KIND in (task.get('web_access') or ())
        ]
    if not has_url_access_app_role(roles):
        return {}, []
    return {
        'url_access_authorized': True,
        'url_access_authorized_by': user_id,
        'url_access_authorized_at': datetime.now(timezone.utc).isoformat(),
    }, []


def _m365_source_errors(blueprint):
    """Only a task on the default model reads Microsoft 365 through the organization's sources."""
    return [
        draft_error('m365_sources_runner_invalid', ('tasks', index, 'm365_sources'))
        for index, task in enumerate(blueprint['tasks'])
        if task.get('m365_sources') and ((task.get('runner') or {}).get('type') == 'agent' or task.get('merge'))
    ]


def _merge_errors(blueprint, settings):
    """Merge task rules that read no storage, so a planner can repair them in one round."""
    errors = []
    merging = [(index, task) for index, task in enumerate(blueprint['tasks']) if task.get('merge')]
    if not merging:
        return errors
    if not is_document_action_enabled(DOCUMENT_ACTION_TYPE_MERGE, settings=settings):
        return [draft_error('merge_unavailable', ('tasks', index, 'merge')) for index, _ in merging]

    for index, task in merging:
        merge = task['merge']
        kind = _merge_kind(merge)
        if (task.get('runner') or {}).get('type') == 'agent':
            errors.append(draft_error('merge_runner_invalid', ('tasks', index, 'runner')))
        if merge['files'] == 'inputs' and len(task.get('inputs') or []) < 2:
            errors.append(draft_error('merge_inputs_required', ('tasks', index, 'inputs')))
        if merge['files'] == 'changed' and blueprint['trigger']['type'] != 'file_sync':
            errors.append(draft_error('merge_trigger_required', ('tasks', index, 'merge', 'files')))
        if merge.get('output_format') and merge['output_format'] not in MERGE_KIND_OUTPUT_FORMATS[kind]:
            errors.append(draft_error('merge_format_invalid', ('tasks', index, 'merge', 'output_format')))
            continue
        try:
            # The save's own rules, including the merge engine's, for this kind of merge.
            normalize_document_action_config(
                {
                    'type': DOCUMENT_ACTION_TYPE_MERGE, 'merge_kind': kind, 'target_mode': 'all',
                    'merge_options': _merge_options(merge.get('options'), aliases_as_pairs=True),
                },
                allowed_action_types={DOCUMENT_ACTION_TYPE_MERGE},
            )
        except ValueError:
            # Engine messages can quote column names from the blueprint; draft errors never echo input.
            errors.append(draft_error('merge_options_invalid', ('tasks', index, 'merge', 'options')))
    return errors


def _blueprint_payload(blueprint, handles, *, workflow_id, user_id, settings, enabled):
    trigger = blueprint['trigger']
    analyze_changed_documents = (
        trigger['type'] == 'file_sync'
        and DOCUMENT_ACTION_TYPE_ANALYZE in get_enabled_document_action_types(settings=settings)
    )
    references = []
    reference_ids = {}
    tasks = []
    for index, task in enumerate(blueprint['tasks']):
        task_reference_ids = []
        merge = task.get('merge')
        for handle in [] if merge else task.get('inputs') or []:
            if handle not in reference_ids:
                reference_ids[handle] = _derived_id(workflow_id, 'reference', handle)
                references.append({'id': reference_ids[handle], 'name': handle, **handles['documents'][handle]})
            task_reference_ids.append(reference_ids[handle])
        runner = task.get('runner') or {'type': 'model'}
        if runner['type'] == 'agent':
            task_runner = {'type': 'agent', 'selected_agent': dict(handles['agents'][runner['agent_ref']])}
        else:
            # The workflow runs on the default model; a blueprint never names one.
            task_runner = {'type': 'inherit'}
        if merge:
            document_action = _merge_document_action(merge, task, handles)
        elif index == 0 and analyze_changed_documents:
            # The first task of a File Sync workflow analyzes the documents each sync changed.
            document_action = {'type': DOCUMENT_ACTION_TYPE_ANALYZE, 'document_ids': []}
        else:
            document_action = {'type': 'none'}
        tasks.append({
            'id': _derived_id(workflow_id, 'task', index),
            'type': 'instructions',
            'name': task['title'],
            'instructions': task['instructions'],
            'runner': task_runner,
            'document_action': document_action,
            'reference_ids': task_reference_ids,
            **({'m365_sources': list(task['m365_sources'])} if task.get('m365_sources') else {}),
            **({'chat_execution': _web_chat_execution(task['web_access'])} if task.get('web_access') else {}),
        })

    return {
        'name': blueprint['name'],
        'description': blueprint.get('description', ''),
        'definition_version': 2,
        'durable_execution': True,
        'runner_type': 'model',
        'model_endpoint_id': '',
        'model_id': '',
        'chat_capabilities_enabled': False,
        'error_handling': {'strategy': 'halt', 'retry_count': 0},
        'is_enabled': bool(enabled),
        'tasks': tasks,
        'reference_inputs': references,
        **_trigger_fields(trigger, handles),
        **_alert_fields(blueprint.get('alerts') or {}, workflow_id, [task['id'] for task in tasks]),
        'm365_run_as_user_id': str(user_id) if blueprint.get('run_as') == 'self' else '',
    }


def _web_chat_execution(kinds):
    """A task that reads the web runs through the chat runtime with those capabilities required.

    ``selected`` mode is a positive requirement: a run in which a required capability is
    unavailable or fails does not succeed with an answer the model wrote without it.
    """
    return {
        'version': 1, 'mode': 'selected',
        'required_capabilities': [kind for kind in BLUEPRINT_WEB_ACCESS_KINDS if kind in kinds],
        'visual_requirements': [],
    }


def _handle_uses(blueprint):
    """Return where each handle is used: ``{kind: {handle: [path parts, ...]}}``, in blueprint order."""
    uses = {kind: {} for kind in BLUEPRINT_HANDLE_KINDS}
    for index, task in enumerate(blueprint['tasks']):
        for position, handle in enumerate(task.get('inputs') or []):
            uses['documents'].setdefault(handle, []).append(('tasks', index, 'inputs', position))
        runner = task.get('runner') or {}
        if runner.get('type') == 'agent':
            uses['agents'].setdefault(runner['agent_ref'], []).append(('tasks', index, 'runner', 'agent_ref'))
    trigger = blueprint['trigger']
    if trigger['type'] == 'file_sync':
        for position, handle in enumerate(trigger['source_ids']):
            uses['sources'].setdefault(handle, []).append(('trigger', 'source_ids', position))
    return uses


_UNKNOWN_HANDLE_MESSAGES = {
    'documents': 'No document was provided for this handle.',
    'agents': 'No agent was provided for this handle.',
    'sources': 'No File Sync source was provided for this handle.',
}


def _unknown_handle_errors(blueprint, handles):
    errors = []
    for kind, uses in _handle_uses(blueprint).items():
        for handle, paths in uses.items():
            if handle not in handles[kind]:
                errors.extend(draft_error('reference_unknown', path, _UNKNOWN_HANDLE_MESSAGES[kind]) for path in paths)
    return errors


def build_workflow_blueprint_payload(blueprint, handles, *, workflow_id, user_id, settings, enabled=False):
    """Map a valid blueprint to the version 2 workflow payload a save accepts.

    Deterministic: task, reference and alert rule ids derive from ``workflow_id``, so the same
    blueprint, handles and workflow id always give the same payload. It reads only ``settings``
    and authorizes nothing; ``dry_run_workflow_blueprint`` authorizes the result. Raises
    ``ValueError`` for a blueprint that fails the schema or names a handle not in ``handles``.
    """
    user_id = _required_id(user_id, 'user id')
    prepared, errors = _prepare_blueprint(blueprint)
    if errors:
        raise ValueError('The workflow blueprint is not valid.')
    normalized_handles = normalize_workflow_draft_handles(handles, user_id=user_id)
    if _unknown_handle_errors(prepared, normalized_handles):
        raise ValueError('The workflow blueprint names a handle that was not provided.')
    return _blueprint_payload(
        prepared, normalized_handles, workflow_id=str(uuid.UUID(str(workflow_id))),
        user_id=user_id, settings=settings, enabled=enabled,
    )


# ---------------------------------------------------------------------------
# Draft checks
# ---------------------------------------------------------------------------

def _required_settings(settings):
    # Without settings, the helpers below would load them, and loading settings can write defaults.
    if not isinstance(settings, dict) or not settings:
        raise ValueError('Pass the application settings to a workflow draft.')
    return settings


def _workflows_available(settings, user_info):
    # Chat orchestration reaches this service without the save routes' decorators, so it applies
    # their personal workflow gate itself: allow_user_workflows, and the WorkflowUser role if required.
    return is_user_workflows_enabled_for_user(settings, user_roles=(user_info or {}).get('roles'))


def _schedule_errors(trigger, settings):
    schedule, parts = _blueprint_schedule(trigger)
    if schedule is None:
        return []
    try:
        normalized = normalize_workflow_schedule(schedule)
    except WorkflowPublicValidationError as exc:
        if exc.public_message == SCHEDULE_TIMEZONE_ERROR:
            return [draft_error('trigger_invalid', parts + ('timezone',), exc.public_message)]
        return [draft_error('trigger_invalid', parts, exc.public_message)]
    try:
        enforce_orchestration_workflow_cadence(normalized, get_orchestration_workflow_min_interval_seconds(settings))
    except WorkflowCadenceError as exc:
        return [draft_error('cadence_below_minimum', parts, exc.public_message)]
    return []


def _agent_errors(uses, handles, *, user_id, settings, reader):
    errors = []
    for handle, paths in uses['agents'].items():
        try:
            # The same resolution a save applies: an enabled personal agent, or a merged global one.
            normalize_personal_workflow_task_runner(
                user_id, {'type': 'agent', 'selected_agent': dict(handles['agents'][handle])}, settings, reader,
            )
        except ValueError:
            errors.extend(draft_error('agent_unavailable', path) for path in paths)
    return errors


def _document_errors(uses, handles, *, user_id, resolver):
    errors = []
    for handle, paths in uses['documents'].items():
        reference = {'id': 'draft-reference', 'name': handle, **handles['documents'][handle]}
        try:
            authorize_workflow_reference(
                {'user_id': user_id}, reference, actor_user_id=user_id, resolve_document=resolver,
            )
        except (ValueError, PermissionError, LookupError, DocumentHeldError):
            errors.extend(draft_error('reference_unauthorized', path) for path in paths)
    return errors


def _file_sync_enabled_for(source, settings, user_id, user_info):
    if source['scope_type'] == FILE_SYNC_SCOPE_PERSONAL:
        return is_file_sync_enabled_for_user(settings, user_id, user_info=user_info)
    if source['scope_type'] == FILE_SYNC_SCOPE_GROUP:
        return is_file_sync_enabled_for_group(settings, source['scope_id'], user_info=user_info)
    return is_file_sync_enabled_for_public_workspace(settings, source['scope_id'], user_info=user_info)


def _source_errors(uses, handles, *, user_id, settings, user_info):
    errors = []
    for handle, paths in uses['sources'].items():
        source = handles['sources'][handle]
        try:
            if not _file_sync_enabled_for(source, settings, user_id, user_info):
                raise PermissionError('File Sync is not enabled for this source.')
            get_authorized_sync_source(source['scope_type'], source['source_id'], user_id, scope_id=source['scope_id'])
        except (LookupError, PermissionError, ValueError):
            errors.extend(draft_error('file_sync_source_unavailable', path) for path in paths)
    return errors


def check_orchestration_workflow_quota(user_id, settings):
    """Return a ``quota_exceeded`` draft error when the user has reached the cap, else ``None``.

    The cap counts the user's workflows that chat orchestration created and that are not being
    deleted. Two accepts at the same moment can both pass, so the cap can be exceeded by the number
    of concurrent accepts. A failed count raises, so the cap fails closed. The error carries the
    typed ``finding`` it was decided by, with both numbers (from 1.0.377).
    """
    user_id = _required_id(user_id, 'user id')
    limit = get_chat_orchestration_max_workflows_per_user(_required_settings(settings))
    findings = workflow_operation_findings(WORKFLOW_OPERATION_CREATE, {
        'quota_used': count_personal_orchestration_workflows(user_id, WORKFLOW_ORIGIN_SOURCE_ORCHESTRATION),
        'quota_limit': limit,
    })
    if not findings:
        return None
    return {**draft_error('quota_exceeded', '', workflow_finding_text(findings[0])), 'finding': findings[0]}


def _checked_blueprint(user_id, blueprint, handles, *, workflow_id, settings, user_info, enabled, check_quota,
                       reader, resolver):
    """Return ``(payload, errors)``: the payload for a blueprint that passes every draft check."""
    handles = normalize_workflow_draft_handles(handles, user_id=user_id)
    if check_quota:
        # Before the schema, so a user at the cap is not asked to repair a blueprint that cannot be created.
        quota_error = check_orchestration_workflow_quota(user_id, settings)
        if quota_error:
            return None, [quota_error]
    prepared, errors = _prepare_blueprint(blueprint)
    if errors:
        return None, errors
    task_limit = min(BLUEPRINT_MAX_TASKS, get_workflow_max_tasks(settings))
    if len(prepared['tasks']) > task_limit:
        return None, [draft_error('too_many_tasks', ('tasks',), f'This workflow can have up to {task_limit} tasks.')]
    errors = _unknown_handle_errors(prepared, handles)
    if errors:
        return None, errors
    uses = _handle_uses(prepared)
    # Collected together, so one repair round can fix every problem at once.
    errors = [
        *_schedule_errors(prepared['trigger'], settings),
        *_merge_errors(prepared, settings),
        *_m365_source_errors(prepared),
        *_web_access_errors(prepared),
        *_agent_errors(uses, handles, user_id=user_id, settings=settings, reader=reader),
        *_document_errors(uses, handles, user_id=user_id, resolver=resolver),
        *_source_errors(uses, handles, user_id=user_id, settings=settings, user_info=user_info),
    ]
    grant, grant_errors = ({}, []) if errors else _url_access_grant(
        prepared, user_id=user_id, settings=settings, user_info=user_info,
    )
    errors.extend(grant_errors)
    if errors:
        return None, errors
    payload = _blueprint_payload(
        prepared, handles, workflow_id=workflow_id, user_id=user_id, settings=settings, enabled=enabled,
    )
    return {**payload, **grant}, []


def check_workflow_blueprint(blueprint, *, settings, handle_names=None):
    """Check a blueprint against every draft rule that reads nothing, and return ``(blueprint, errors)``.

    The rules are the closed schema, the task limit and the schedule, including the floor on how
    often a workflow created from chat may run, and, when ``handle_names`` maps each handle kind
    (``agents``, ``documents``, ``sources``) to the handles offered with the request, that every
    handle the blueprint names is one of them. It returns a JSON round-tripped copy of a blueprint
    that passes and ``[]``, or ``None`` and up to ten draft errors. It reads no storage, so a
    planner can call it while it validates a plan; the quota, and whether each agent, document and
    File Sync source is still available to the user, are checked by ``dry_run_workflow_blueprint``.
    """
    settings = _required_settings(settings)
    prepared, errors = _prepare_blueprint(blueprint)
    if errors:
        return None, _finalize_errors(errors)
    task_limit = min(BLUEPRINT_MAX_TASKS, get_workflow_max_tasks(settings))
    if len(prepared['tasks']) > task_limit:
        return None, [draft_error('too_many_tasks', ('tasks',), f'This workflow can have up to {task_limit} tasks.')]
    errors = list(_schedule_errors(prepared['trigger'], settings))
    errors.extend(_merge_errors(prepared, settings))
    errors.extend(_m365_source_errors(prepared))
    errors.extend(_web_access_errors(prepared))
    if handle_names is not None:
        names = {kind: set(handle_names.get(kind) or ()) for kind in BLUEPRINT_HANDLE_KINDS}
        errors = [*_unknown_handle_errors(prepared, names), *errors]
    if errors:
        return None, _finalize_errors(errors)
    return prepared, []


def _blueprint_build_errors(exc):
    """Map a build failure after the draft checks passed, which is rare, to a draft error."""
    if isinstance(exc, WorkflowCadenceError):
        return [draft_error('cadence_below_minimum', ('trigger',), exc.public_message)]
    if isinstance(exc, WorkflowSourceUnavailableError):
        return [draft_error('file_sync_source_unavailable', ('trigger', 'source_ids'))]
    if isinstance(exc, WorkflowDefinitionConflict):
        return [draft_error('workflow_conflict', '', exc.public_message)]
    if isinstance(exc, (WorkflowPublicValidationError, WorkflowDefinitionError)):
        return [draft_error('blueprint_invalid', '', exc.public_message)]
    if isinstance(exc, (PermissionError, LookupError, DocumentHeldError)):
        return [draft_error('reference_unauthorized', '', DRAFT_UNAVAILABLE_REFERENCE_MESSAGE)]
    return [draft_error('blueprint_invalid')]


def _log_draft_outcome(operation, user_id, result):
    # Codes only: never the blueprint, its text or the documents it names.
    log_event(
        f'[WorkflowDrafts] {operation} {"accepted" if result["ok"] else "rejected"}',
        extra={
            'operation': operation,
            'user_id': user_id,
            'workflow_id': (result.get('workflow') or {}).get('id', ''),
            'created': bool(result.get('created')),
            'error_codes': sorted({error['code'] for error in result['errors']}),
        },
        level=logging.INFO,
    )
    return result


def dry_run_workflow_blueprint(user_id, blueprint, handles, *, origin, settings, user_info=None, enabled=False,
                               check_quota=True, resolve_document=None, user_settings_reader=None):
    """Validate a blueprint and build the personal workflow it would create, writing nothing.

    Returns ``{'ok', 'workflow', 'errors'}``: the normalized workflow document, exactly as the
    create would store it, or up to ten draft errors, sorted by path. It creates no workflow or
    conversation, sends no notification and makes no blob, Key Vault or Microsoft 365 call. It
    needs no Flask context, so it can run on an executor thread; pass the application
    ``settings`` and the requesting user's ``user_info`` (their ``roles`` gate personal
    workflows and File Sync).

    ``origin`` is the provenance the create would record; its ``proposal_id`` fixes the workflow
    id. ``resolve_document`` and ``user_settings_reader`` replace the default read-only seams, for
    tests. A malformed ``handles`` map or ``origin`` is a caller bug and raises ``ValueError``.
    """
    user_id = _required_id(user_id, 'user id')
    settings = _required_settings(settings)
    origin = normalize_workflow_origin(origin)
    workflow_id = orchestration_workflow_id(user_id, origin['proposal_id'])
    if not _workflows_available(settings, user_info):
        return _log_draft_outcome('dry_run', user_id, _failure([draft_error('workflows_unavailable')]))

    reader, resolver = _draft_seams(user_settings_reader, resolve_document)
    payload, errors = _checked_blueprint(
        user_id, blueprint, handles, workflow_id=workflow_id, settings=settings, user_info=user_info,
        enabled=enabled, check_quota=check_quota, reader=reader, resolver=resolver,
    )
    if errors:
        return _log_draft_outcome('dry_run', user_id, _failure(errors))
    try:
        workflow, _existing = build_personal_workflow_document(
            user_id, payload, user_id, settings=settings, workflow_id=workflow_id, origin=origin,
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
        )
    except WorkflowLoopLimitError:
        # A misconfigured administrator limit is a server fault, not something a repair can fix.
        raise
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_draft_outcome('dry_run', user_id, _failure(_blueprint_build_errors(exc)))
    return _log_draft_outcome('dry_run', user_id, _success(workflow))


# ---------------------------------------------------------------------------
# Workflow payload dry runs
# ---------------------------------------------------------------------------

def _payload_errors(exc):
    """Map a build failure for an editor payload to a draft error, with the code a save route returns."""
    if isinstance(exc, (WorkflowDefinitionError, WorkflowPublicValidationError)):
        return [draft_error(exc.code, '', exc.public_message)]
    if isinstance(exc, DocumentHeldError):
        return [draft_error('reference_unauthorized', '', DRAFT_UNAVAILABLE_REFERENCE_MESSAGE)]
    if isinstance(exc, LookupError):
        return [draft_error('workflow_unavailable', '', 'This workflow or one of its inputs is no longer available.')]
    if isinstance(exc, PermissionError):
        return [draft_error('not_allowed', '', 'Workflow settings or sources are not allowed for this account.')]
    return [draft_error(
        'invalid_workflow', '', 'Invalid workflow settings. Review the task, runner, trigger, and document inputs.',
    )]


def dry_run_personal_workflow(user_id, workflow_data, *, actor_user_id=None, settings, resolve_document=None,
                              user_settings_reader=None):
    """Build a personal workflow payload exactly as saving it would, writing nothing.

    For an editor's draft: a new workflow, or an update naming an existing one with its
    ``definition_revision``, so a stale draft returns ``workflow_definition_conflict``. Returns
    ``{'ok', 'workflow', 'errors'}``; error codes and messages match what the save route returns.
    Callers authorize the request as the save route does; this checks what the save checks.
    """
    user_id = _required_id(user_id, 'user id')
    settings = _required_settings(settings)
    reader, resolver = _draft_seams(user_settings_reader, resolve_document)
    try:
        workflow, _existing = build_personal_workflow_document(
            user_id, copy.deepcopy(workflow_data), actor_user_id, settings=settings,
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
        )
    except WorkflowLoopLimitError:
        raise
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_draft_outcome('personal_payload_dry_run', user_id, _failure(_payload_errors(exc)))
    return _log_draft_outcome('personal_payload_dry_run', user_id, _success(workflow))


def dry_run_group_workflow(group_id, workflow_data, actor_user_id, *, user_info, settings, resolve_document=None):
    """Build a group workflow payload exactly as saving it would, writing nothing.

    The group counterpart of ``dry_run_personal_workflow``. ``user_info`` is the acting user's
    identity with their ``roles``, which File Sync enablement reads. Callers authorize the
    request, including the actor's group role, as the group save route does.
    """
    group_id = _required_id(group_id, 'group id')
    actor_user_id = _required_id(actor_user_id, 'user id')
    settings = _required_settings(settings)
    _reader, resolver = _draft_seams(None, resolve_document)
    try:
        workflow, _existing = build_group_workflow_document(
            group_id, copy.deepcopy(workflow_data), actor_user_id, user_info=user_info, settings=settings,
            resolve_document=resolver, sanitize_source=_project_source,
        )
    except WorkflowLoopLimitError:
        raise
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_draft_outcome('group_payload_dry_run', actor_user_id, _failure(_payload_errors(exc)))
    return _log_draft_outcome('group_payload_dry_run', actor_user_id, _success(workflow))


# ---------------------------------------------------------------------------
# Creating accepted drafts
# ---------------------------------------------------------------------------

def _requests_url_access(payload):
    """Return whether a payload turns URL Access on, reading the flag as the workflow build does."""
    value = payload.get('url_access_enabled', False)
    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'on'}
    return bool(value)


def _repeated_create(user_id, workflow_id, proposal_id):
    """Return the result for a proposal that was already accepted, or ``None`` for a new one."""
    existing = get_personal_workflow(user_id, workflow_id)
    if not existing:
        return None
    try:
        workflow = existing_server_created_workflow(existing, proposal_id)
    except WorkflowDefinitionConflict as exc:
        return _failure([draft_error('workflow_conflict', '', exc.public_message)], created=False)
    return _success(workflow_definition_for_editor(workflow), created=False)


def create_personal_workflow_from_blueprint(user_id, blueprint, handles, *, origin, settings, user_info=None,
                                            enabled=False, resolve_document=None, user_settings_reader=None):
    """Create the personal workflow a blueprint describes, at most once per proposal.

    Applies every ``dry_run_workflow_blueprint`` check, including the per-user cap, then stores
    the workflow under ``orchestration_workflow_id(user_id, origin['proposal_id'])`` with the
    ``origin`` provenance. Accepting the same proposal again returns the stored workflow with
    ``created`` False, even at the cap. Returns ``{'ok', 'workflow', 'created', 'errors'}``;
    the workflow is paused unless ``enabled``.
    """
    user_id = _required_id(user_id, 'user id')
    settings = _required_settings(settings)
    origin = normalize_workflow_origin(origin)
    workflow_id = orchestration_workflow_id(user_id, origin['proposal_id'])
    normalize_workflow_draft_handles(handles, user_id=user_id)
    if not _workflows_available(settings, user_info):
        return _log_draft_outcome('create', user_id, _failure([draft_error('workflows_unavailable')], created=False))
    repeated = _repeated_create(user_id, workflow_id, origin['proposal_id'])
    if repeated is not None:
        return _log_draft_outcome('create', user_id, repeated)

    reader, resolver = _draft_seams(user_settings_reader, resolve_document)
    payload, errors = _checked_blueprint(
        user_id, blueprint, handles, workflow_id=workflow_id, settings=settings, user_info=user_info,
        enabled=enabled, check_quota=True, reader=reader, resolver=resolver,
    )
    if errors:
        return _log_draft_outcome('create', user_id, _failure(errors, created=False))
    try:
        workflow, created = create_personal_workflow_if_absent(
            user_id, payload, workflow_id=workflow_id, origin=origin, actor_user_id=user_id, settings=settings,
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
        )
    except WorkflowLoopLimitError:
        raise
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_draft_outcome('create', user_id, _failure(_blueprint_build_errors(exc), created=False))
    return _log_draft_outcome(
        'create', user_id, _success(workflow_definition_for_editor(workflow), created=created),
    )


def create_personal_workflow_from_payload(user_id, workflow_data, *, origin, settings, user_info=None,
                                          resolve_document=None, user_settings_reader=None):
    """Create a personal workflow from an editor payload for an accepted proposal, at most once.

    For a proposal the user edited before accepting: the editor's payload is built exactly as a
    save builds it, under the id and ``origin`` a blueprint create would use, so either path
    creates the same workflow once. A payload may omit ``id`` or repeat that derived id; any other
    id is ``workflow_conflict``. The workflow is paused unless the payload enables it. Applies
    the personal workflow gate, the per-user cap and the schedule minimum for workflows created
    from chat. URL Access is refused (``unsupported_field``), and the URL Access authorization
    fields are dropped, because only the server may authorize URL Access from the user's roles.
    From 1.0.320 a task whose chat execution reads linked pages gets that grant here, from
    ``user_info``'s roles. Returns ``{'ok', 'workflow', 'created', 'errors'}``.
    """
    user_id = _required_id(user_id, 'user id')
    settings = _required_settings(settings)
    origin = normalize_workflow_origin(origin)
    workflow_id = orchestration_workflow_id(user_id, origin['proposal_id'])
    payload = copy.deepcopy(workflow_data) if isinstance(workflow_data, dict) else {}
    for field in URL_ACCESS_AUTHORIZATION_FIELDS:
        payload.pop(field, None)
    payload_id = str(payload.pop('id', None) or '').strip()
    if payload_id and payload_id != workflow_id:
        return _log_draft_outcome('create_from_payload', user_id, _failure(
            [draft_error('workflow_conflict', ('id',), 'This draft names a different workflow.')], created=False,
        ))
    payload.setdefault('is_enabled', False)
    if not _workflows_available(settings, user_info):
        return _log_draft_outcome(
            'create_from_payload', user_id, _failure([draft_error('workflows_unavailable')], created=False),
        )
    repeated = _repeated_create(user_id, workflow_id, origin['proposal_id'])
    if repeated is not None:
        return _log_draft_outcome('create_from_payload', user_id, repeated)
    quota_error = check_orchestration_workflow_quota(user_id, settings)
    if quota_error:
        return _log_draft_outcome('create_from_payload', user_id, _failure([quota_error], created=False))
    if _requests_url_access(payload):
        return _log_draft_outcome('create_from_payload', user_id, _failure(
            [draft_error('unsupported_field', ('url_access_enabled',), DRAFT_URL_ACCESS_MESSAGE)], created=False,
        ))
    # A task that reads linked pages gets the grant from the accepting user's roles (from 1.0.320),
    # never from the payload, whose authorization fields were dropped above.
    grant, grant_errors = _url_access_grant(
        _payload_web_access_blueprint(payload), user_id=user_id, settings=settings, user_info=user_info,
    )
    if grant_errors:
        return _log_draft_outcome('create_from_payload', user_id, _failure(grant_errors, created=False))
    payload.update(grant)

    reader, resolver = _draft_seams(user_settings_reader, resolve_document)
    try:
        workflow, created = create_personal_workflow_if_absent(
            user_id, payload, workflow_id=workflow_id, origin=origin, actor_user_id=user_id, settings=settings,
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
        )
    except WorkflowLoopLimitError:
        raise
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_draft_outcome('create_from_payload', user_id, _failure(_payload_errors(exc), created=False))
    return _log_draft_outcome(
        'create_from_payload', user_id, _success(workflow_definition_for_editor(workflow), created=created),
    )


# ---------------------------------------------------------------------------
# Revising a workflow chat created (from 1.0.326)
# ---------------------------------------------------------------------------

def _task_key(task):
    return (str(task.get('name') or ''), str(task.get('instructions') or ''))


def keep_revised_task_ids(payload, stored_tasks, *, workflow_id, revision_proposal_id):
    """Give each revised task the stored id of the task it continues, and remap alert scopes to match.

    Past run step views, task-scoped alert rules and resume-failed retries join on task id, so a
    task the revision keeps must keep its id. A revised task continues the stored task with the
    same name and instructions, else the one with the same name, each stored task at most once.
    Any other task is new: its id derives from the revision proposal, so it never collides with a
    stored id. Changes ``payload`` in place and returns it.
    """
    stored = [task for task in stored_tasks or () if isinstance(task, dict) and task.get('id')]
    used = set()
    chosen = {}
    tasks = payload.get('tasks') or []
    for match in (_task_key, lambda task: _task_key(task)[0]):
        for index, task in enumerate(tasks):
            if index in chosen:
                continue
            found = next(
                (item for item in stored if item['id'] not in used and match(item) == match(task)), None,
            )
            if found is not None:
                chosen[index] = found['id']
                used.add(found['id'])
    id_map = {}
    for index, task in enumerate(tasks):
        new_id = chosen.get(index) or _derived_id(workflow_id, 'task', revision_proposal_id, index)
        id_map[task['id']] = new_id
        task['id'] = new_id
    for rule in payload.get('alert_rules') or ():
        scope = rule.get('scope') if isinstance(rule, dict) else None
        if isinstance(scope, dict) and scope.get('task_id') in id_map:
            scope['task_id'] = id_map[scope['task_id']]
    return payload


def revise_personal_workflow_from_blueprint(user_id, blueprint, handles, *, workflow, revision, settings,
                                            user_info=None, resolve_document=None, user_settings_reader=None):
    """Apply a revision proposal's blueprint to the stored workflow chat created. Returns a draft outcome.

    ``workflow`` is the stored record the revision was proposed against and ``revision`` the
    ``{'proposal_id', 'revised_at', 'definition_revision'}`` of the proposal. The blueprint gets
    every draft check except the per-user cap (nothing is created) and becomes the workflow's
    authored definition under its own id; the save refuses a workflow that changed since the
    revision was proposed, was deleted or has an active run. The enabled state stays as
    stored, URL Access is granted again from ``user_info``'s roles, and tasks the revision keeps keep their ids. Returns
    ``{'ok', 'workflow', 'errors'}``.
    """
    user_id = _required_id(user_id, 'user id')
    settings = _required_settings(settings)
    workflow_id = str(uuid.UUID(str((workflow or {}).get('id'))))
    if not _workflows_available(settings, user_info):
        return _log_draft_outcome('revise', user_id, _failure([draft_error('workflows_unavailable')]))
    if workflow_definition_revision(workflow) != (revision or {}).get('definition_revision'):
        return _log_draft_outcome('revise', user_id, _failure([draft_error(
            'workflow_definition_conflict', '', 'This workflow changed since the change was proposed.',
        )]))
    reader, resolver = _draft_seams(user_settings_reader, resolve_document)
    payload, errors = _checked_blueprint(
        user_id, blueprint, handles, workflow_id=workflow_id, settings=settings, user_info=user_info,
        enabled=workflow.get('is_enabled') is True, check_quota=False, reader=reader, resolver=resolver,
    )
    if errors:
        return _log_draft_outcome('revise', user_id, _failure(errors))
    keep_revised_task_ids(
        payload, workflow.get('tasks'), workflow_id=workflow_id, revision_proposal_id=revision['proposal_id'],
    )
    payload.update({'id': workflow_id, 'definition_revision': revision['definition_revision']})
    # The grant is the applying user's now, or none: never the stored one, which a save would keep.
    payload.setdefault('url_access_authorized', False)
    try:
        saved = revise_personal_workflow(
            user_id, payload, actor_user_id=user_id, settings=settings,
            revision={'proposal_id': revision['proposal_id'], 'revised_at': revision['revised_at']},
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
        )
    except WorkflowLoopLimitError:
        raise
    except WorkflowDefinitionConflict as exc:
        return _log_draft_outcome('revise', user_id, _failure(
            [draft_error(exc.code, '', exc.public_message)],
        ))
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_draft_outcome('revise', user_id, _failure(_blueprint_build_errors(exc)))
    return _log_draft_outcome('revise', user_id, _success(workflow_definition_for_editor(saved)))


# ---------------------------------------------------------------------------
# Hand-off drafts
# ---------------------------------------------------------------------------
#
# A hand-off is a one-time workflow chat orchestration creates, disabled, for work too large for a
# chat plan. Its blueprint names a loop and two tasks; ``functions_workflow_handoff_builder`` maps
# it to a durable version 3 workflow. These functions apply the draft service's checks to it and
# create it at most once per hand-off, always disabled and always marked one-time.

HANDOFF_SERVER_FIELDS = ('origin', 'one_time', 'conversation_id')
HANDOFF_EDIT_LOOP_MESSAGE = 'A hand-off must keep its For each over named documents or a workspace search.'
_HANDOFF_UNKNOWN_HANDLE_MESSAGES = {
    **_UNKNOWN_HANDLE_MESSAGES,
    'scopes': 'No workspace was provided for this handle.',
}


def _normalize_scope_handle(entry, user_id):
    if entry.keys() - {'scope_type', 'scope_id', 'name'}:
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    scope_type = entry.get('scope_type')
    if scope_type not in HANDOFF_SCOPE_TYPES:
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    scope = {'scope_type': scope_type, 'scope_id': _handle_scope_id(entry, scope_type, user_id)}
    name = _handle_text(entry.get('name'), DRAFT_HANDLE_ID_MAX_LENGTH, required=False)
    if name:
        scope['name'] = name
    return scope


_HANDOFF_HANDLE_NORMALIZERS = {
    'documents': _normalize_document_handle,
    'scopes': _normalize_scope_handle,
    'agents': _normalize_agent_handle,
}


def normalize_handoff_handles(handles, *, user_id):
    """Validate a hand-off's handle map and return a normalized copy.

    The map is built by server code, like ``normalize_workflow_draft_handles``'s, with a
    ``scopes`` kind for the workspaces a query searches::

        {'documents': {'q3_report': {'document_id', 'scope_type', 'scope_id'}},
         'scopes': {'my_workspace': {'scope_type', 'scope_id', 'name'}},
         'agents': {'reviewer': {'id', 'name', 'is_global'}}}

    A malformed map raises ``ValueError``. Mapping a handle does not authorize it.
    """
    if handles is None:
        handles = {}
    if not isinstance(handles, dict) or handles.keys() - set(HANDOFF_HANDLE_KINDS):
        raise ValueError(DRAFT_HANDLE_MAP_ERROR)
    normalized = {}
    for kind in HANDOFF_HANDLE_KINDS:
        entries = handles.get(kind)
        entries = {} if entries is None else entries
        if not isinstance(entries, dict) or len(entries) > BLUEPRINT_MAX_HANDLES:
            raise ValueError(DRAFT_HANDLE_MAP_ERROR)
        normalized[kind] = {}
        for handle, entry in entries.items():
            if not isinstance(handle, str) or not _HANDLE_RE.fullmatch(handle) or not isinstance(entry, dict):
                raise ValueError(DRAFT_HANDLE_MAP_ERROR)
            normalized[kind][handle] = _HANDOFF_HANDLE_NORMALIZERS[kind](entry, user_id)
    return normalized


def _handoff_unknown_handle_errors(blueprint, handle_names):
    errors = []
    for kind, uses in handoff_handle_uses(blueprint).items():
        for handle, paths in uses.items():
            if handle not in handle_names[kind]:
                errors.extend(
                    draft_error('reference_unknown', path, _HANDOFF_UNKNOWN_HANDLE_MESSAGES[kind]) for path in paths
                )
    return errors


def check_handoff_blueprint(blueprint, *, settings, handle_names=None, loop_limit=None):
    """Check a hand-off blueprint against every rule that reads nothing. Returns ``(blueprint, errors)``.

    The rules are the closed hand-off schema, the administrator's task limit (a hand-off needs
    two tasks), document analysis being on, the loop limit, and, when ``handle_names`` maps each
    handle kind to the handles offered with the request, that every handle the blueprint names
    is one of them. ``loop_limit`` is the item limit an earlier dry run disclosed: a query over
    every match keeps it, and a current limit below it is ``handoff_limit_changed``. Returns a
    JSON round-tripped copy of a blueprint that passes and ``[]``, or ``None`` and up to ten draft
    errors. A misconfigured administrator loop limit raises ``WorkflowLoopLimitError``.
    """
    settings = _required_settings(settings)
    if loop_limit is not None and (type(loop_limit) is not int or loop_limit < 1):
        raise ValueError('A hand-off loop limit must be a positive whole number.')
    prepared, errors = _prepare_blueprint(
        blueprint, validator=_HANDOFF_BLUEPRINT_VALIDATOR, map_error=_map_handoff_schema_error,
    )
    if errors:
        return None, _finalize_errors(errors)
    if get_workflow_max_tasks(settings) < HANDOFF_TASK_COUNT:
        return None, [draft_error('handoff_unavailable', ('tasks',))]
    errors = _handoff_output_errors(prepared.get('outputs') or [])
    if errors:
        return None, _finalize_errors(errors)
    needed = HANDOFF_TASK_COUNT + handoff_output_task_count(
        [handoff_output_source(output) for output in prepared.get('outputs') or ()],
    )
    if get_workflow_max_tasks(settings) < needed:
        return None, [draft_error(
            'handoff_output_limit', ('outputs',),
            f'These files need {needed} workflow tasks, and workflows here can have '
            f'{get_workflow_max_tasks(settings)}. Plan fewer files.',
        )]
    if DOCUMENT_ACTION_TYPE_ANALYZE not in get_enabled_document_action_types(settings=settings):
        return None, [draft_error('handoff_analyze_unavailable', ('loop',))]
    limit = handoff_effective_loop_limit(settings)
    if handoff_loop_bound(prepared['loop'], limit if loop_limit is None else loop_limit) > limit:
        if loop_limit is not None:
            return None, [draft_error('handoff_limit_changed', ('loop',))]
        return None, [draft_error(
            'handoff_loop_limit', ('loop',), f'One hand-off can cover up to {limit:,} documents.',
        )]
    if handle_names is not None:
        names = {kind: set(handle_names.get(kind) or ()) for kind in HANDOFF_HANDLE_KINDS}
        errors = _handoff_unknown_handle_errors(prepared, names)
        if errors:
            return None, _finalize_errors(errors)
    return prepared, []


def handoff_output_source(output):
    """How a hand-off output is made: from the reviews, written from them, or written from the report.

    The first node output kind its format and profile read, in the order of
    ``HANDOFF_OUTPUT_SOURCES`` (records, then text, then json); ``None`` when it reads none.
    """
    # The deliverables module reads the export registry, so it loads only for a hand-off with files.
    from functions_workflow_deliverables import workflow_file_input_kinds

    kinds = workflow_file_input_kinds(output.get('output_format'), output.get('profile'))
    return next((kind for kind in HANDOFF_OUTPUT_SOURCES if kind in kinds), None)


def _planned_outputs(prepared):
    """The blueprint with each output's source and format label, which the pure builder reads."""
    outputs = prepared.get('outputs') or []
    if not outputs:
        return prepared
    from functions_workflow_deliverables import workflow_format_label

    return {**prepared, 'outputs': [
        {**output, 'source': handoff_output_source(output), 'format_label': workflow_format_label(output['output_format'])}
        for output in outputs
    ]}


def _handoff_output_errors(outputs):
    """Typed refusals for outputs a hand-off cannot make, each naming what it accepts (from 1.0.210)."""
    if not outputs:
        # A hand-off without files loads none of the file modules.
        return []
    # Both read the export registry, which loads only for a hand-off with files.
    from functions_generated_export_registry import GENERATED_FILE_EXPORT_REGISTRY
    # The error is caught as the file task rules raise it.
    from functions_workflow_file_output import (
        WORKFLOW_FILE_DOCUMENT_PROFILES, WorkflowDefinitionError as FileOutputError,
        normalize_workflow_file_output, workflow_file_source_kind,
    )

    def makeable(output_format, profile):
        # Every profile the run's own results can be read as, from the registry. A structured
        # value is written for its file (``prepared_for``) and held to the profile's own schema
        # and checks, so a profile with a schema of its own, such as a slide deck, is made too
        # (from 1.0.212). Only profiles that read workspace documents are not.
        candidate = {'output_format': output_format, 'profile': profile}
        return handoff_output_source(candidate) is not None and profile not in WORKFLOW_FILE_DOCUMENT_PROFILES

    errors = []
    for index, output in enumerate(outputs):
        path = ('outputs', index)
        if not makeable(output['output_format'], output['profile']):
            entry = next(item for item in GENERATED_FILE_EXPORT_REGISTRY if item.format_id == output['output_format'])
            accepted = [profile.profile for profile in entry.profiles if makeable(entry.format_id, profile.profile)]
            errors.append(draft_error(
                'handoff_output_profile_unsupported', (*path, 'profile'),
                f'A hand-off makes a {entry.format_id} file with profile {" or ".join(accepted)}.'
                if accepted else f'A hand-off cannot make a {entry.format_id} file.',
            ))
            continue
        source = handoff_output_source(output)
        try:
            file_output = normalize_workflow_file_output({
                'deliverable': {'id': output['deliverable'], 'description': output.get('description') or 'file'},
                **{name: output[name] for name in ('output_format', 'profile', 'title', 'sheet_name', 'columns')
                   if name in output},
            })
            workflow_file_source_kind(file_output, source)
        except FileOutputError as exc:
            errors.append(draft_error('handoff_output_invalid', path, exc.public_message))
            continue
        if source == HANDOFF_OUTPUT_FROM_REVIEWS and 'instructions' in output:
            errors.append(draft_error(
                'handoff_output_instructions', (*path, 'instructions'),
                'This file is made from the reviews themselves, one row per record the review task '
                'returns. Remove its instructions and say what each record holds in the review task.',
            ))
        elif source != HANDOFF_OUTPUT_FROM_REVIEWS and not output.get('instructions'):
            errors.append(draft_error(
                'handoff_output_instructions', (*path, 'instructions'),
                'This file is written by its own task. Give it instructions that say what to write.',
            ))
    return errors


def _handoff_agent_errors(uses, handles, *, user_id, settings, reader):
    # A loop task and a saved-record report run only on locally metered models or local agents.
    errors = []
    for handle, paths in uses['agents'].items():
        found = _agent_errors({'agents': {handle: paths}}, handles, user_id=user_id, settings=settings, reader=reader)
        if found:
            errors.extend(found)
            continue
        try:
            agent_type = resolve_personal_workflow_agent_type(user_id, dict(handles['agents'][handle]), settings)
        except ValueError:
            errors.extend(draft_error('agent_unavailable', path) for path in paths)
            continue
        if agent_type != 'local':
            errors.extend(draft_error('handoff_agent_unsupported', path) for path in paths)
    return errors


def _scope_authorizer(authorize_scope):
    if authorize_scope is not None:
        return authorize_scope
    # The workspace stores initialize clients, so they load only when a query names a workspace.
    from functions_workflow_loop_inputs import _default_authorize_scope

    return _default_authorize_scope


def _handoff_scope_allowed(scope, *, user_id, authorize_scope):
    try:
        return authorize_scope(
            {'scope_type': scope['scope_type'], 'scope_id': scope['scope_id']}, actor_user_id=user_id,
        ) is not False
    except Exception:
        return False


def _handoff_scope_errors(uses, handles, *, user_id, authorize_scope):
    if not uses['scopes']:
        return []
    authorize_scope = _scope_authorizer(authorize_scope)
    errors = []
    for handle, paths in uses['scopes'].items():
        if not _handoff_scope_allowed(handles['scopes'][handle], user_id=user_id, authorize_scope=authorize_scope):
            errors.extend(draft_error('scope_unavailable', path) for path in paths)
    return errors


def _checked_handoff(user_id, blueprint, handles, *, settings, loop_limit, reader, resolver, authorize_scope):
    """Return ``(blueprint, handles, N, errors)`` for a hand-off that passes every draft check."""
    handles = normalize_handoff_handles(handles, user_id=user_id)
    prepared, errors = check_handoff_blueprint(
        blueprint, settings=settings, handle_names=handles, loop_limit=loop_limit,
    )
    if errors:
        return None, None, None, errors
    uses = handoff_handle_uses(prepared)
    # Collected together, so one repair round can fix every problem at once.
    errors = [
        *_handoff_agent_errors(uses, handles, user_id=user_id, settings=settings, reader=reader),
        *_document_errors(uses, handles, user_id=user_id, resolver=resolver),
        *_handoff_scope_errors(uses, handles, user_id=user_id, authorize_scope=authorize_scope),
    ]
    if errors:
        return None, None, None, errors
    limit = handoff_effective_loop_limit(settings) if loop_limit is None else loop_limit
    return prepared, handles, handoff_loop_bound(prepared['loop'], limit), []


def _handoff_payload(prepared, handles, *, workflow_id, max_items):
    payload = build_handoff_definition(
        _planned_outputs(prepared), handles, workflow_id=workflow_id, max_items=max_items,
        derived_id=_derived_id, alert_fields=_alert_fields,
    )
    # Always disabled: a hand-off runs once, from its accept, and never on a schedule.
    payload['is_enabled'] = False
    return payload


def _log_handoff_outcome(operation, result):
    # Codes only, and no ids: never the blueprint, its text, or the documents and workspaces it names.
    log_event(
        f'[WorkflowHandoffDrafts] {operation} {"accepted" if result["ok"] else "rejected"}',
        extra={
            'operation': operation,
            'created': bool(result.get('created')),
            'error_codes': sorted({error['code'] for error in result['errors']}),
        },
        level=logging.INFO,
    )
    return result


def is_handoff_workflow(workflow, user_id):
    """Whether ``workflow`` is a one-time workflow chat orchestration created for ``user_id``."""
    workflow = workflow if isinstance(workflow, dict) else {}
    origin = workflow.get('origin') if isinstance(workflow.get('origin'), dict) else {}
    return (
        origin.get('one_time') is True
        and origin.get('source') == WORKFLOW_ORIGIN_SOURCE_ORCHESTRATION
        and bool(user_id)
        and workflow.get('user_id') == user_id
    )


def _handoff_existing_result(user_id, workflow, handoff_id):
    """The result for a hand-off whose workflow id already holds a record."""
    if workflow.get('deleting'):
        return _failure([draft_error('workflow_conflict', '', 'This workflow is being deleted.')], created=False)
    try:
        workflow = existing_server_created_workflow(workflow, handoff_id, one_time=True)
    except WorkflowDefinitionConflict:
        return _failure([draft_error('handoff_kind_mismatch')], created=False)
    if not is_handoff_workflow(workflow, user_id):
        return _failure([draft_error('handoff_kind_mismatch')], created=False)
    return _success(workflow_definition_for_editor(workflow), created=False)


def _repeated_handoff_create(user_id, workflow_id, handoff_id):
    """Return the result for a hand-off that was already created, or ``None`` for a new one."""
    existing = get_personal_workflow(user_id, workflow_id)
    if not existing:
        return None
    return _handoff_existing_result(user_id, existing, handoff_id)


def _handoff_conflict(user_id, workflow_id, handoff_id):
    # A concurrent create or delete won the id. Classify it from the stored record, never from text.
    repeated = _repeated_handoff_create(user_id, workflow_id, handoff_id)
    if repeated is not None:
        return repeated
    return _failure([draft_error('workflow_conflict')], created=False)


def _handoff_created(operation, user_id, workflow, created, handoff_id):
    if not created:
        return _log_handoff_outcome(operation, _handoff_existing_result(user_id, workflow, handoff_id))
    return _log_handoff_outcome(operation, _success(workflow_definition_for_editor(workflow), created=True))


def dry_run_handoff_workflow(user_id, blueprint, handles, *, origin, settings, user_info=None, loop_limit=None,
                             resolve_document=None, user_settings_reader=None, authorize_scope=None):
    """Validate a hand-off blueprint and build the one-time workflow it would create, writing nothing.

    Returns ``{'ok', 'workflow', 'errors', 'disclosure', 'loop_limit'}``: the normalized workflow
    document exactly as the create would store it, what it covers for the hand-off card, and the
    disclosed item limit N; or up to ten draft errors. Like ``dry_run_workflow_blueprint`` it
    needs no Flask context and makes no write, queue or Microsoft 365 call. ``origin``'s
    ``proposal_id`` is the hand-off id, which fixes the workflow id. ``loop_limit`` is the N an
    earlier dry run disclosed, for an accept. ``authorize_scope`` replaces the workspace access
    check, for tests. A malformed ``handles`` map or ``origin`` raises ``ValueError``.
    """
    user_id = _required_id(user_id, 'user id')
    settings = _required_settings(settings)
    origin = normalize_workflow_origin(origin, one_time=True)
    workflow_id = orchestration_workflow_id(user_id, origin['proposal_id'])
    if not _workflows_available(settings, user_info):
        return _log_handoff_outcome(
            'dry_run', _failure([draft_error('workflows_unavailable')], disclosure=None, loop_limit=None),
        )
    reader, resolver = _draft_seams(user_settings_reader, resolve_document)
    prepared, handles, bound, errors = _checked_handoff(
        user_id, blueprint, handles, settings=settings, loop_limit=loop_limit,
        reader=reader, resolver=resolver, authorize_scope=authorize_scope,
    )
    if errors:
        return _log_handoff_outcome('dry_run', _failure(errors, disclosure=None, loop_limit=None))
    try:
        payload = _handoff_payload(prepared, handles, workflow_id=workflow_id, max_items=bound)
        workflow, _existing = build_personal_workflow_document(
            user_id, payload, user_id, settings=settings, workflow_id=workflow_id, origin=origin,
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
            one_time=True,
        )
    except WorkflowLoopLimitError:
        raise
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_handoff_outcome(
            'dry_run', _failure(_blueprint_build_errors(exc), disclosure=None, loop_limit=None),
        )
    return _log_handoff_outcome('dry_run', _success(
        workflow, disclosure=handoff_disclosure(prepared, handles, max_items=bound), loop_limit=bound,
    ))


def create_personal_handoff_workflow(user_id, blueprint, handles, *, origin, settings, user_info=None,
                                     loop_limit=None, resolve_document=None, user_settings_reader=None,
                                     authorize_scope=None):
    """Create the one-time workflow a hand-off describes, disabled, at most once per hand-off.

    Applies every ``dry_run_handoff_workflow`` check, then stores the workflow under
    ``orchestration_workflow_id(user_id, origin['proposal_id'])`` with a one-time ``origin``.
    Hand-offs do not count toward the cap on workflows created from chat. Accepting the same
    hand-off again returns the stored workflow with ``created`` False; a record under that id that
    another proposal or user made is ``handoff_kind_mismatch``. Returns ``{'ok', 'workflow',
    'created', 'errors'}``.
    """
    user_id = _required_id(user_id, 'user id')
    settings = _required_settings(settings)
    origin = normalize_workflow_origin(origin, one_time=True)
    handoff_id = origin['proposal_id']
    workflow_id = orchestration_workflow_id(user_id, handoff_id)
    if not _workflows_available(settings, user_info):
        return _log_handoff_outcome('create', _failure([draft_error('workflows_unavailable')], created=False))
    repeated = _repeated_handoff_create(user_id, workflow_id, handoff_id)
    if repeated is not None:
        return _log_handoff_outcome('create', repeated)

    reader, resolver = _draft_seams(user_settings_reader, resolve_document)
    prepared, handles, bound, errors = _checked_handoff(
        user_id, blueprint, handles, settings=settings, loop_limit=loop_limit,
        reader=reader, resolver=resolver, authorize_scope=authorize_scope,
    )
    if errors:
        return _log_handoff_outcome('create', _failure(errors, created=False))
    try:
        payload = _handoff_payload(prepared, handles, workflow_id=workflow_id, max_items=bound)
        workflow, created = create_personal_workflow_if_absent(
            user_id, payload, workflow_id=workflow_id, origin=origin, actor_user_id=user_id, settings=settings,
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
            one_time=True,
        )
    except WorkflowLoopLimitError:
        raise
    except WorkflowDefinitionConflict:
        return _log_handoff_outcome('create', _handoff_conflict(user_id, workflow_id, handoff_id))
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_handoff_outcome('create', _failure(_blueprint_build_errors(exc), created=False))
    return _handoff_created('create', user_id, workflow, created, handoff_id)


def _handoff_edit_errors(workflow, *, user_id, settings):
    """Refuse an edited hand-off that is no longer a manual, durable, local-runner workflow."""
    errors = []
    if workflow.get('trigger_type') != 'manual':
        errors.append(draft_error('handoff_edit_invalid', ('trigger_type',)))
    if workflow.get('definition_version') != 3 or workflow.get('durable_execution') is not True:
        errors.append(draft_error('handoff_edit_invalid', ('durable_execution',)))
    if workflow.get('m365_run_as_user_id'):
        errors.append(draft_error('handoff_edit_invalid', ('m365_run_as_user_id',)))
    runners = [((), workflow)] if workflow.get('runner_type') == 'agent' else []
    for index, task in enumerate(workflow.get('tasks') or []):
        runner = task.get('runner') if isinstance(task, dict) else None
        if isinstance(runner, dict) and runner.get('type') == 'agent':
            runners.append((('tasks', index, 'runner'), runner))
    for path, runner in runners:
        try:
            agent_type = resolve_personal_workflow_agent_type(user_id, runner.get('selected_agent') or {}, settings)
        except ValueError:
            errors.append(draft_error('agent_unavailable', path))
            continue
        if agent_type != 'local':
            errors.append(draft_error('handoff_agent_unsupported', path))
    return errors


def _flow_loops(value, path):
    """Yield ``(path parts, node)`` for every For each node in a built flow, in document order."""
    if isinstance(value, dict):
        if value.get('kind') == 'for_each' and isinstance(value.get('iterable'), dict):
            yield path, value
        for key, child in value.items():
            yield from _flow_loops(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _flow_loops(child, (*path, index))


def _handoff_edit_loop_errors(workflow, *, user_id, settings, loop_limit, resolver, authorize_scope):
    """Refuse an edited hand-off whose loop is gone, is over the limit, or reads what the user cannot.

    The save itself authorizes no loop source (the runner does, when it reads them), so the
    accept authorizes each named document and each searched workspace again, as it does for the
    blueprint.
    """
    preview = handoff_loop_preview(workflow)
    if preview is None or not isinstance(preview['iterable'], dict) \
            or preview['iterable'].get('kind') not in HANDOFF_LOOP_SOURCES:
        # A hand-off reviews named documents or a workspace query, and nothing else.
        return [draft_error('handoff_edit_invalid', ('flow',), HANDOFF_EDIT_LOOP_MESSAGE)]
    limit = handoff_effective_loop_limit(settings)
    errors = []
    for path, node in _flow_loops(workflow.get('flow'), ('flow',)):
        max_items = node.get('max_items')
        if type(max_items) is int and max_items > limit:
            if loop_limit is not None and max_items <= loop_limit:
                # The edit kept the disclosed N; the administrator lowered the limit since.
                errors.append(draft_error('handoff_limit_changed', (*path, 'max_items')))
            else:
                errors.append(draft_error(
                    'handoff_loop_limit', (*path, 'max_items'), f'One hand-off can cover up to {limit:,} documents.',
                ))
        iterable = node['iterable']
        if iterable.get('kind') == HANDOFF_LOOP_SOURCE_DOCUMENTS:
            for position, document in enumerate(iterable.get('documents') or ()):
                reference = {
                    'id': 'draft-reference',
                    'name': 'document',
                    'document_id': document.get('document_id'),
                    'scope_type': document.get('scope_type'),
                    # The loop schema reads a personal document as the running user's own.
                    'scope_id': document.get('scope_id') or str(user_id),
                }
                try:
                    authorize_workflow_reference(
                        {'user_id': user_id}, reference, actor_user_id=user_id, resolve_document=resolver,
                    )
                except (ValueError, PermissionError, LookupError, DocumentHeldError):
                    errors.append(draft_error('reference_unauthorized', (*path, 'iterable', 'documents', position)))
        elif iterable.get('kind') == HANDOFF_LOOP_SOURCE_QUERY:
            authorize_scope = _scope_authorizer(authorize_scope)
            for position, scope in enumerate(iterable.get('scopes') or ()):
                scope = {'scope_type': scope.get('scope_type'), 'scope_id': scope.get('scope_id') or str(user_id)}
                if not _handoff_scope_allowed(scope, user_id=user_id, authorize_scope=authorize_scope):
                    errors.append(draft_error('scope_unavailable', (*path, 'iterable', 'scopes', position)))
    return errors


def create_personal_handoff_workflow_from_payload(user_id, workflow_data, *, origin, settings, user_info=None,
                                                  loop_limit=None, resolve_document=None, user_settings_reader=None,
                                                  authorize_scope=None):
    """Create a hand-off's one-time workflow from an editor payload, disabled, at most once.

    For a hand-off the user edited before accepting: built exactly as a save builds it, under the
    id and one-time ``origin`` the blueprint create would use. The workflow is always disabled;
    ``origin``, ``one_time`` and ``conversation_id`` in the payload are ignored, and a payload
    ``id`` other than the derived one is ``workflow_conflict``. URL Access is refused
    (``unsupported_field``) and its authorization fields dropped, as for a proposal. The edit
    must keep a manual trigger, durable execution, no Microsoft 365 Run as and the hand-off's
    For each (``handoff_edit_invalid``), and every agent must be local. Every loop must fit the
    hand-off loop limit: ``loop_limit`` is the N the hand-off disclosed, so a loop within it that
    a lowered limit no longer allows is ``handoff_limit_changed``. Each loop document and
    workspace is authorized again (``reference_unauthorized``, ``scope_unavailable``);
    ``authorize_scope`` replaces the workspace access check, for tests. Returns ``{'ok',
    'workflow', 'created', 'errors'}``.
    """
    user_id = _required_id(user_id, 'user id')
    settings = _required_settings(settings)
    if loop_limit is not None and (type(loop_limit) is not int or loop_limit < 1):
        raise ValueError('A hand-off loop limit must be a positive whole number.')
    origin = normalize_workflow_origin(origin, one_time=True)
    handoff_id = origin['proposal_id']
    workflow_id = orchestration_workflow_id(user_id, handoff_id)
    payload = copy.deepcopy(workflow_data) if isinstance(workflow_data, dict) else {}
    for field in (*URL_ACCESS_AUTHORIZATION_FIELDS, *HANDOFF_SERVER_FIELDS):
        payload.pop(field, None)
    payload_id = str(payload.pop('id', None) or '').strip()
    if payload_id and payload_id != workflow_id:
        return _log_handoff_outcome('create_from_payload', _failure(
            [draft_error('workflow_conflict', ('id',), 'This draft names a different workflow.')], created=False,
        ))
    payload['is_enabled'] = False
    if not _workflows_available(settings, user_info):
        return _log_handoff_outcome(
            'create_from_payload', _failure([draft_error('workflows_unavailable')], created=False),
        )
    repeated = _repeated_handoff_create(user_id, workflow_id, handoff_id)
    if repeated is not None:
        return _log_handoff_outcome('create_from_payload', repeated)
    if _requests_url_access(payload):
        return _log_handoff_outcome('create_from_payload', _failure(
            [draft_error('unsupported_field', ('url_access_enabled',), DRAFT_URL_ACCESS_MESSAGE)], created=False,
        ))

    reader, resolver = _draft_seams(user_settings_reader, resolve_document)
    try:
        built, _existing = build_personal_workflow_document(
            user_id, copy.deepcopy(payload), user_id, settings=settings, workflow_id=workflow_id, origin=origin,
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
            one_time=True,
        )
        errors = _handoff_edit_errors(built, user_id=user_id, settings=settings)
        errors.extend(_handoff_edit_loop_errors(
            built, user_id=user_id, settings=settings, loop_limit=loop_limit,
            resolver=resolver, authorize_scope=authorize_scope,
        ))
        if errors:
            return _log_handoff_outcome('create_from_payload', _failure(errors, created=False))
        workflow, created = create_personal_workflow_if_absent(
            user_id, payload, workflow_id=workflow_id, origin=origin, actor_user_id=user_id, settings=settings,
            user_settings_reader=reader, resolve_document=resolver, sanitize_source=_project_source,
            one_time=True,
        )
    except WorkflowLoopLimitError:
        raise
    except WorkflowDefinitionConflict:
        return _log_handoff_outcome('create_from_payload', _handoff_conflict(user_id, workflow_id, handoff_id))
    except (ValueError, PermissionError, LookupError, DocumentHeldError) as exc:
        return _log_handoff_outcome('create_from_payload', _failure(_payload_errors(exc), created=False))
    return _handoff_created('create_from_payload', user_id, workflow, created, handoff_id)
