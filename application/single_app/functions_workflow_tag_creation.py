# functions_workflow_tag_creation.py
"""Whether workflows may create tags in a workspace, and creating one.

Three switches have to be on: the administrator's, the workspace's and the task's. The workspace's switch
belongs to a group's Owner and Admins, or to a person for their own workspace.

A tag a workflow creates is an ordinary tag. Its definition also says which run of which task created it, so
an interrupted run still knows how many it made, and later runs of the task can choose the tag.
"""

import logging
from datetime import datetime, timezone

from functions_appinsights import log_event
from functions_documents import (
    get_safe_tag_color, get_workspace_tag_definitions, get_workspace_tags, validate_tags,
)
from functions_group import (
    assert_group_role, find_group_by_id, update_group_document_with_etag_guard,
)
from functions_group_document_management import add_workflow_tag_definition
from functions_legal_hold import GroupArchivedError
from functions_settings import SettingsConflictError, get_settings, get_user_settings, update_user_settings
from functions_workflow_tagging import DocumentFailed
from functions_workflow_tagging_policy import NEW_TAGS_ADMINISTRATOR, NEW_TAGS_WORKSPACE, tag_creation_enabled
from functions_workspace_archive_state import group_archive

GROUP_FIELD = 'workflows_can_create_tags'
PERSONAL_SETTING = 'workflowsCanCreateTags'
CHANGE_ROLES = ('Owner', 'Admin')
# The definition of a tag that a workflow created says so here.
CREATED_BY_FIELD = 'created_by_workflow'
WRITE_ATTEMPTS = 3


def _scope(workflow):
    return str(workflow.get('user_id') or ''), str(workflow.get('group_id') or '').strip() or None


# ---------------------------------------------------------------------------
# The workspace's switch
# ---------------------------------------------------------------------------

def workspace_allows_new_tags(user_id, group_id=None):
    if group_id:
        return (find_group_by_id(group_id) or {}).get(GROUP_FIELD) is True
    return (get_user_settings(user_id).get('settings') or {}).get(PERSONAL_SETTING) is True


def set_workspace_allows_new_tags(allowed, *, user_id, group_id=None):
    """Save the switch. Raises ``PermissionError`` or ``LookupError`` when this person may not change it."""
    if not group_id:
        if not update_user_settings(user_id, {PERSONAL_SETTING: allowed}):
            raise RuntimeError('The setting could not be saved.')
        return
    assert_group_role(user_id, group_id, allowed_roles=CHANGE_ROLES)

    def change(group):
        if group_archive(group):
            raise GroupArchivedError()
        group[GROUP_FIELD] = allowed
        group['modifiedDate'] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        return group

    if update_group_document_with_etag_guard(group_id, change, cache_reason=None) is None:
        raise LookupError('Group not found.')


def new_tags_refusal(workflow, *, settings=None):
    """Which switch keeps this workflow from creating tags now, or ``None``."""
    if not tag_creation_enabled(settings or get_settings()):
        return NEW_TAGS_ADMINISTRATOR
    return None if workspace_allows_new_tags(*_scope(workflow)) else NEW_TAGS_WORKSPACE


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

def new_tag_name(value):
    """The name as it would be saved, or ``None`` when it can't be a tag."""
    valid, _message, names = validate_tags([value])
    return names[0] if valid and len(names) == 1 else None


def workspace_tag_names(workflow):
    """Every tag the workspace has, whether it has a definition or is only in use on a document."""
    user_id, group_id = _scope(workflow)
    names = set(get_workspace_tag_definitions(user_id, group_id=group_id))
    return names | {tag['name'] for tag in get_workspace_tags(user_id, group_id=group_id) if tag.get('name')}


def new_tags_for_run(workflow, *, task_id, run_id, settings=None):
    """What a batch of a run needs to know before it may create tags."""
    user_id, group_id = _scope(workflow)
    made = []
    for name, definition in get_workspace_tag_definitions(user_id, group_id=group_id).items():
        created = definition.get(CREATED_BY_FIELD) if isinstance(definition, dict) else None
        if isinstance(created, dict) and (created.get('workflow_id'), created.get('task_id')) == (workflow.get('id'), task_id):
            made.append((definition.get('created_at') or '', name, created.get('run_id') == run_id))
    return {
        'refused': new_tags_refusal(workflow, settings=settings), 'known': sorted(workspace_tag_names(workflow)),
        # Newest first, so those are the ones offered when there are very many.
        'made': [{'name': name, 'in_this_run': this_run} for _at, name, this_run in sorted(made, reverse=True)],
    }


def create_workflow_tag(workflow, name, *, task_id, run_id):
    """Save a new tag in the workspace. Returns ``False`` when it exists by now."""
    user_id, group_id = _scope(workflow)
    definition = {
        'color': get_safe_tag_color(None, name), 'created_at': datetime.now(timezone.utc).isoformat(),
        CREATED_BY_FIELD: {'workflow_id': workflow.get('id'), 'task_id': task_id, 'run_id': run_id},
    }
    if new_tags_refusal(workflow):
        # Somebody turned it off since this batch started. The next batch goes on without new tags.
        raise DocumentFailed('new_tag_not_saved')
    try:
        created = (
            add_workflow_tag_definition(user_id, group_id, name, definition) if group_id
            else _add_personal_definition(user_id, name, definition)
        )
    except Exception as error:
        log_event('[WORKFLOW_TAGGING] A new tag could not be saved', extra={
            'workflow_id': workflow.get('id'), 'group_id': group_id, 'run_id': run_id, 'error_type': type(error).__name__,
        }, level=logging.WARNING, exceptionTraceback=True)
        raise DocumentFailed('new_tag_not_saved') from error
    if created:
        log_event('[WORKFLOW_TAGGING] A workflow created a tag', extra={
            'workflow_id': workflow.get('id'), 'group_id': group_id, 'run_id': run_id,
        })
    return created


def _add_personal_definition(user_id, name, definition):
    for attempt in range(WRITE_ATTEMPTS):
        stored = get_user_settings(user_id)
        definitions = dict((stored.get('settings') or {}).get('tag_definitions') or {})
        personal = dict(definitions.get('personal') or {})
        if name in personal:
            return False
        definitions['personal'] = {**personal, name: definition}
        try:
            if not update_user_settings(user_id, {'tag_definitions': definitions}, expected_etag=stored.get('_etag')):
                raise RuntimeError('The tag could not be saved.')
            return True
        except SettingsConflictError:
            if attempt + 1 == WRITE_ATTEMPTS:
                raise
    return False

