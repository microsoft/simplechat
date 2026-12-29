# functions_workflow_tagging_access.py
"""Who and what a tagging task may tag, and how it reads and tags one document.

A task tags only its workflow's own workspace: a personal workflow its owner's documents, a group
workflow that group's. A group workflow runs as the person saved on it. That person has to be an Owner,
Admin or DocumentManager when a run starts and before each batch of documents. When they no longer are,
the run stops and the Owner and Admins are told once. They are told again when it stops after it could tag again.
"""

import logging
from urllib.parse import quote

from content_screening.access import assert_document_available
from content_screening.contracts import ScreeningConflictError, ScreeningError
from functions_activity_logging import log_document_metadata_update_transaction
from functions_appinsights import log_event
from functions_document_status import is_document_processing_failure
from functions_document_tag_sources import workflow_tags
from functions_document_tagging import save_document_tags
from functions_documents import (
    get_document_record, get_ordered_document_chunks, get_workspace_tag_definitions, get_workspace_tags,
)
from functions_group import find_group_by_id, get_user_role_in_group
from functions_group_document_access import GroupDocumentReadError, read_group_document_record
from functions_group_document_management import update_group_document_metadata
from functions_group_document_policy import GROUP_DOCUMENT_MANAGER_ROLES, group_document_management_operations
from functions_notifications import create_notification
from functions_settings import get_settings
from functions_workflow_tag_creation import new_tags_for_run, new_tags_refusal, workspace_tag_names
from functions_workflow_tagging import DocumentFailed, DocumentSkipped, TaggingBlocked
from functions_workflow_tagging_policy import (
    BLOCKED_AGREEMENT, BLOCKED_ARCHIVED, BLOCKED_ARCHIVING, BLOCKED_MESSAGES, BLOCKED_MESSAGES_FOR_AUTHOR,
    BLOCKED_NEW_TAGS_OFF, BLOCKED_NO_TAGS, BLOCKED_NO_WORKSPACE, BLOCKED_OFF, BLOCKED_PERMISSION, BLOCKED_READ_ONLY,
    NEW_TAGS_REFUSED_MESSAGES, TaggingContractError, is_tagging_action, tagging_enabled, tagging_tasks,
)
from functions_workspace_agreement_policy import WorkspaceAgreementError
from functions_workspace_agreement import require_workspace_agreement
from functions_workspace_archive_state import archive_unfinished, group_archive
from utils_cache import invalidate_personal_search_cache

NOTIFICATION_TYPE = 'workflow_tagging'
OPENING_MAX_CHARACTERS = 12_000


def _group_id(workflow):
    return str((workflow or {}).get('group_id') or '').strip()


# ---------------------------------------------------------------------------
# Whether a run may tag
# ---------------------------------------------------------------------------

def tagging_refusal(workflow, *, settings=None):
    """Why this workflow may not tag documents now, or ``None``."""
    settings = settings or get_settings()
    if not tagging_enabled(settings):
        return BLOCKED_OFF
    group_id = _group_id(workflow)
    return _group_refusal(group_id, str(workflow.get('user_id') or ''), settings) if group_id else None


def _group_refusal(group_id, user_id, settings):
    group = find_group_by_id(group_id)
    if not group:
        return BLOCKED_NO_WORKSPACE
    if group_archive(group):
        return BLOCKED_ARCHIVING if archive_unfinished(group) else BLOCKED_ARCHIVED
    role = get_user_role_in_group(group, user_id)
    if role not in GROUP_DOCUMENT_MANAGER_ROLES:
        return BLOCKED_PERMISSION
    try:
        require_workspace_agreement(group, user_id, 'upload')
    except WorkspaceAgreementError:
        return BLOCKED_AGREEMENT
    if 'tag_documents' not in group_document_management_operations(group, role, settings, download_enabled=False):
        return BLOCKED_READ_ONLY
    return None


def blocked_reason_is_gone(workflow, code):
    """Whether a stop that people were told about is over, so that the next one has to be told again."""
    if tagging_refusal(workflow):
        return False
    # Having no tags to add doesn't come from the check above, so each task has to have some again.
    return code not in (BLOCKED_NO_TAGS, BLOCKED_NEW_TAGS_OFF) or all(
        _has_tags_to_add(workflow, task, action['tagging']) for task, action in tagging_tasks(workflow)
    )


def _has_tags_to_add(workflow, task, tagging):
    if existing_tags(workflow, tagging['tags']):
        return True
    if not tagging.get('new_tags_per_run'):
        return False
    new = new_tags_for_run(workflow, task_id=(task or {}).get('id'), run_id=None)
    return not new['refused'] or bool(new['made'])


def report_blocked(workflow, code, *, stored_code=None, run_id=None, due_at=None):
    """Tell the people who can put it right, once for each stop.

    ``stored_code`` is the stop they were told about and that isn't over yet. A run says which run it is.
    The scheduler has none, and gives the time the run was due: trying the same stop again has the same time.
    """
    log_event('[WORKFLOW_TAGGING] A run was stopped', extra={
        'workflow_id': workflow.get('id'), 'group_id': _group_id(workflow) or None, 'run_id': run_id, 'reason_code': code,
    }, level=logging.WARNING)
    if code == stored_code:
        return
    group_id = _group_id(workflow)
    group = find_group_by_id(group_id) if group_id else None
    if group:
        people = [(group.get('owner') or {}).get('id'), *(group.get('admins') or [])]
        link, context = f'/v2/groups/{quote(group_id, safe="")}/workflows', {'workspace_type': 'group', 'group_id': group_id}
    else:
        people, link, context = [workflow.get('user_id')], '/v2/workspace/workflows', {'workspace_type': 'personal'}
    for user_id in dict.fromkeys(person for person in people if person):
        create_notification(
            user_id=user_id, notification_type=NOTIFICATION_TYPE,
            title=f'"{workflow.get("name") or "A workflow"}" stopped tagging documents',
            message=BLOCKED_MESSAGES[code], link_url=link, link_context=context,
            metadata={'workflow_id': workflow.get('id'), 'reason_code': code, **({'group_id': group_id} if group else {})},
            idempotency_key=f'workflow_tagging:{workflow.get("id")}:{code}:{run_id or due_at or ""}:{user_id}',
        )


# ---------------------------------------------------------------------------
# Whether a workflow may be saved
# ---------------------------------------------------------------------------

def check_tagging_workflow(workflow, *, actor_user_id, existing_workflow=None):
    """Refuse a workflow whose tagging tasks could not run. Does nothing for one that has none."""
    found = tagging_tasks(workflow)
    if not found:
        return
    group_id = _group_id(workflow)
    for _task, action in found:
        scopes = action['document_selection']['scopes']
        own = [{'scope_type': 'group', 'scope_id': group_id}] if group_id else [{'scope_type': 'personal'}]
        if scopes != own:
            raise TaggingContractError(
                'tagging_scope_not_allowed',
                'A group\'s workflow can tag only that group\'s documents.' if group_id else
                'A personal workflow can tag only documents in your own workspace. To tag a group\'s documents, '
                'create the workflow in that group.',
            )
    if group_id:
        code = _group_refusal(group_id, actor_user_id, get_settings())
        if code:
            raise TaggingContractError(code, BLOCKED_MESSAGES_FOR_AUTHOR.get(code, BLOCKED_MESSAGES[code]))
    creates = any(action['tagging']['new_tags_per_run'] for _task, action in found)
    created_before = any((action.get('tagging') or {}).get('new_tags_per_run') for _task, action in tagging_tasks(existing_workflow))
    if creates and not created_before:
        refused = new_tags_refusal(workflow)
        if refused:
            raise TaggingContractError('tagging_new_tags_not_allowed', NEW_TAGS_REFUSED_MESSAGES[refused])
    before = {
        tag for _task, action in tagging_tasks(existing_workflow) for tag in (action.get('tagging') or {}).get('tags') or []
    }
    wanted = [tag for _task, action in found for tag in action['tagging']['tags'] if tag not in before]
    missing = [tag for tag in dict.fromkeys(wanted) if tag not in existing_tags(workflow, wanted)]
    if missing:
        raise TaggingContractError(
            'tagging_tag_unknown',
            f'{missing[0]} is not a tag in this workspace. Create it first, or choose another one.'
            if len(missing) == 1 else
            f'{", ".join(missing[:5])} are not tags in this workspace. Create them first, or choose others.',
        )


def existing_tags(workflow, names):
    """Those of ``names`` that are tags in the workflow's workspace, in the same order."""
    user_id, group_id = str(workflow.get('user_id') or ''), _group_id(workflow) or None
    known = set(get_workspace_tag_definitions(user_id, group_id=group_id))
    if not set(names) <= known:
        # A tag can be in use without a definition of its own.
        known.update(tag.get('name') for tag in get_workspace_tags(user_id, group_id=group_id))
    return [name for name in names if name in known]


# ---------------------------------------------------------------------------
# One document
# ---------------------------------------------------------------------------

def _record(user_id, group_id, document_id):
    if not group_id:
        document = get_document_record(user_id, document_id)
        if document is None:
            raise DocumentFailed('not_read')
        return document
    try:
        return read_group_document_record(document_id)
    except GroupDocumentReadError as error:
        raise DocumentSkipped('not_found') from error


def _readable_document(workflow, document_id):
    """The document when it can be tagged. Raises ``DocumentSkipped`` when it can't."""
    user_id, group_id = str(workflow.get('user_id') or ''), _group_id(workflow)
    document = _record(user_id, group_id, document_id)
    if (document.get('group_id') != group_id) if group_id else (document.get('user_id') != user_id):
        raise DocumentSkipped('not_owned')
    if document.get('is_current_version') is False:
        raise DocumentSkipped('not_current_version')
    if is_document_processing_failure(document.get('status')):
        raise DocumentSkipped('processing_failed')
    progress = document.get('percentage_complete')
    if type(progress) in (int, float) and progress < 100:
        raise DocumentSkipped('still_processing')
    try:
        return assert_document_available(document, user_id=user_id, group_id=group_id or None, purpose='workflow_loop')
    except ScreeningConflictError as error:
        raise DocumentFailed('document_changed') from error
    except (ScreeningError, PermissionError) as error:
        raise DocumentSkipped('not_available') from error


def read_for_tagging(workflow, document_id):
    """What the model sees of a document: its details, its tags and the start of its text."""
    user_id, group_id = str(workflow.get('user_id') or ''), _group_id(workflow) or None
    document = _readable_document(workflow, document_id)
    try:
        chunks = get_ordered_document_chunks(document_id, user_id, group_id=group_id)
    except (ScreeningError, PermissionError) as error:
        raise DocumentSkipped('not_available') from error
    except Exception as error:
        _log_document_error('read', workflow, document_id, error)
        raise DocumentFailed('not_read') from error
    text = ''
    for chunk in chunks:
        text += (chunk.get('chunk_text') or '')[:OPENING_MAX_CHARACTERS - len(text)] + '\n'
        if len(text) >= OPENING_MAX_CHARACTERS:
            break
    return {
        'file_name': document.get('file_name') or '', 'title': document.get('title') or '',
        'authors': document.get('authors') or [], 'classification': document.get('document_classification') or '',
        'abstract': document.get('abstract') or '', 'keywords': document.get('keywords') or [],
        'tags_it_already_has': document.get('tags') or [], 'start_of_text': text.strip(),
    }


def add_document_tags(workflow, document_id, tags, why, *, task_id, run_id):
    """Add tags to a document and return those it didn't have. Never removes one."""
    user_id, group_id = str(workflow.get('user_id') or ''), _group_id(workflow)
    change = workflow_tags(tags, workflow_id=workflow.get('id'), task_id=task_id, run_id=run_id, why=why)
    added = []

    def recorded(document):
        changes = change(document)
        before = document.get('tags') or []
        added[:] = [tag for tag in changes.get('tags', before) if tag not in before]
        return changes

    if not recorded(_readable_document(workflow, document_id)):
        return []
    try:
        if group_id:
            update_group_document_metadata(
                user_id, group_id, document_id, {}, operation='tag_documents', tag_change=recorded,
            )
        else:
            _tag_personal_document(user_id, document_id, recorded)
    except DocumentSkipped:
        raise
    except Exception as error:
        code = tagging_refusal(workflow)
        if code:
            raise TaggingBlocked(code) from error
        status = getattr(error, 'status_code', None) or getattr(error, 'code', None)
        if isinstance(error, ScreeningConflictError) or status in (409, 412):
            raise DocumentFailed('document_changed') from error
        if status == 404:
            raise DocumentSkipped('not_found') from error
        _log_document_error('tag', workflow, document_id, error)
        raise DocumentFailed('not_saved') from error
    return list(added)


def _tag_personal_document(user_id, document_id, change):
    saved = save_document_tags(change, document_id=document_id, user_id=user_id)
    if saved is None:
        raise DocumentSkipped('not_found')
    if not saved['changed']:
        return
    invalidate_personal_search_cache(user_id)
    log_document_metadata_update_transaction(
        user_id=user_id, document_id=document_id, workspace_type='personal',
        file_name=saved['document'].get('file_name') or 'Document', updated_fields={'tags': saved['tags']},
        file_type=saved['document'].get('file_type'),
    )


def _log_document_error(stage, workflow, document_id, error):
    log_event('[WORKFLOW_TAGGING] A document could not be finished', extra={
        'stage': stage, 'workflow_id': workflow.get('id'), 'document_id': document_id, 'error_type': type(error).__name__,
    }, level=logging.ERROR, exceptionTraceback=True)


def tagging_run_as(workflow, *, user_id, settings=None):
    """Who a group's tagging workflow runs as, and why it can't run now, for the people who can see it."""
    group = find_group_by_id(_group_id(workflow)) or {}
    runs_as = str(workflow.get('user_id') or '')
    person = next((user for user in group.get('users') or [] if user.get('userId') == runs_as), {})
    owner = group.get('owner') or {}
    name = person.get('displayName') or (owner.get('displayName') if owner.get('id') == runs_as else '') or ''
    blocked = tagging_refusal(workflow, settings=settings)
    return {
        'name': name, 'is_you': runs_as == user_id, 'blocked': blocked, 'message': BLOCKED_MESSAGES.get(blocked, ''),
        # Only a problem with the person is solved by running it as somebody else.
        'can_take_over': runs_as != user_id and blocked in (None, BLOCKED_PERMISSION, BLOCKED_AGREEMENT)
        and _group_refusal(_group_id(workflow), user_id, settings or get_settings()) is None,
    }


def workflow_tags_documents(workflow):
    return any(is_tagging_action(action) for _task, action in tagging_tasks(workflow))
