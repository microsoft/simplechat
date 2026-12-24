# functions_legal_hold.py
"""Legal hold on a group workspace: what is held, and whether it may be deleted.

A hold is stored on the group as ``lifecycle.hold``. While it is active, none of this can be
deleted by a person, by retention or by file sync: the group, its documents and their versions,
its prompts, its agent memory, and the conversations that used its documents.

A document is held when it belongs to a held group, is shared with one, or was uploaded in a held
conversation. A conversation is held when either is true:

- the usage index lists it for the held group, or
- the conversation itself names the group. This covers one the index has not reached yet. It can
  hold a conversation that never read a document, which is the safe side to be wrong on.

Nothing here runs unless legal hold is turned on in Admin Settings, and neither it nor the usage
index can be turned off while a hold is active. When it is on and the check can't be completed, the
delete is refused: a delete can be tried again, and destroyed evidence can't be brought back.

A legal workspace can keep its own copy of the conversations that use it (``functions_case_records``).
Then the person who had a conversation may remove it from their list, once every workspace that holds
it is a legal one whose copy is complete. ``assert_conversation_removable`` is that check, and only
code that removes a whole conversation may call it. Deleting one message, or a document uploaded in
the conversation, is refused as before.

One person can place a hold. Releasing one takes a request and a different person's approval
(``functions_approvals``). A released hold stays on the group in ``lifecycle.hold_history``. The hold
of a legal workspace can't be released while the workspace is legal, whether or not new legal
workspaces are turned on.

One held item can also be deleted while the hold stays, with the same two people
(``functions_held_item_delete``). ``approved_item_delete`` is the only way past these checks, and it
does not open a group that is archived or being archived.

A group that is being archived is kept in the same way until its archive is finished or stopped,
whether or not legal hold is turned on, so nothing can disappear while its package is built.

The application removing its own unfinished work, such as an answer that was canceled while it was
being written, is not a deletion by a person or by retention and is not checked.

``config`` is loaded inside functions, as in ``functions_workspace_conversation_usage``. So are
``functions_group`` and ``functions_case_records``: every module that deletes documents loads the
check, and few need them.
"""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone

from functions_appinsights import log_event
from functions_case_record_policy import case_records_enabled
from functions_legal_workspace_policy import is_legal_workspace
from functions_settings import get_settings
from functions_workspace_conversation_usage import USAGE_INDEX_ENABLED_SETTING, usage_scope_key
from functions_workspace_archive_state import (
    UNFINISHED_STATES, archive_unfinished, group_archive, workspace_archive_enabled,
)
from public_errors import PublicError, PublicLookupError, PublicPermissionError, PublicValueError


LEGAL_HOLD_ENABLED_SETTING = 'enable_legal_hold'
HOLD_REASON_MAX_LENGTH = 1000
HOLD_CASE_NUMBER_MAX_LENGTH = 100
# The one group and the item ids an approved delete is removing right now, in this context only.
_APPROVED_DELETE = ContextVar('legal_hold_approved_delete', default=None)
_CONVERSATION_LINKS = (
    'id', 'collaboration_conversation_id', 'source_conversation_id', 'legacy_source_conversation_id',
)


class LegalHoldRefusal(PublicPermissionError):
    """A delete was refused. ``str(error)``, ``code`` and ``status_code`` are safe to return."""

    status_code = 409
    code = 'item_retained'


class ConversationHeldError(LegalHoldRefusal):
    """The conversation is held. The message does not say by whom or for which matter."""

    code = 'conversation_retained'

    def __init__(self, message='Your organization is keeping this conversation, so it can\'t be deleted.'):
        super().__init__(message)


class ConversationFilesHeldError(ConversationHeldError):
    """Only the conversation's files keep it from being removed: the workspace's copy has none."""

    def __init__(self):
        super().__init__(
            'Your organization is keeping this conversation. Its files and saved results aren\'t in the '
            'workspace\'s record, so it can\'t be deleted.',
        )


class ItemHeldError(LegalHoldRefusal):
    """A document, prompt, memory or group is held. The message does not say why."""

    def __init__(self):
        super().__init__('Your organization is keeping this, so it can\'t be deleted.')


class LegalHoldUnavailableError(LegalHoldRefusal):
    """The check could not be completed, so nothing may be deleted."""

    status_code = 503
    code = 'conversation_retention_unavailable'

    def __init__(self):
        super().__init__('This can\'t be deleted right now. Try again later.')


class GroupArchivedError(LegalHoldRefusal):
    """The group is archived or being archived, so what it holds can't be changed."""

    code = 'group_archived'

    def __init__(self):
        super().__init__('This group is archived or being archived, so it can\'t be changed.')


class GroupArchiveUnavailableError(LegalHoldRefusal):
    """The check could not be completed, so nothing may be changed."""

    status_code = 503
    code = 'group_archive_unavailable'

    def __init__(self):
        super().__init__('This can\'t be changed right now. Try again later.')


class LegalHoldConflictError(PublicError):
    """The group's hold is not in the state the change needs."""


def _text(value):
    return str(value or '').strip()


def legal_hold_enabled(settings):
    return (settings or {}).get(LEGAL_HOLD_ENABLED_SETTING) is True


def active_hold(group):
    """The group's active hold, or None."""
    lifecycle = (group or {}).get('lifecycle')
    hold = lifecycle.get('hold') if isinstance(lifecycle, dict) else None
    return hold if isinstance(hold, dict) and hold.get('active') is True else None


def list_held_group_ids():
    """The ids of every group with an active hold or an unfinished archive. Raises when they can't be read."""
    from config import cosmos_groups_container
    return {
        _text(group_id) for group_id in cosmos_groups_container.query_items(
            query=(
                'SELECT VALUE c.id FROM c WHERE c.lifecycle.hold.active = true '
                'OR ARRAY_CONTAINS(@unfinished, c.lifecycle.archive.state)'
            ),
            parameters=[{'name': '@unfinished', 'value': list(UNFINISHED_STATES)}],
            enable_cross_partition_query=True,
        )
    }


@contextmanager
def approved_item_delete(group_id, item_ids):
    """Let one group's hold lose these items while the block runs.

    Only for carrying out a request two people agreed to. Another group's hold still applies, and so
    does the group's own archive, even one that starts while the block runs. Work handed to another
    thread is not covered.
    """
    token = _APPROVED_DELETE.set((_text(group_id), frozenset(_text(item_id) for item_id in item_ids) - {''}))
    try:
        yield
    finally:
        _APPROVED_DELETE.reset(token)


def _without_approved(held_group_ids, item_id):
    """The held groups that still count for this item."""
    group_id, item_ids = _APPROVED_DELETE.get() or ('', frozenset())
    if _text(item_id) not in item_ids or group_id not in held_group_ids:
        return held_group_ids
    # The list doesn't say why a group is on it. Two people agreed to pass its hold, not its archive.
    assert_group_editable(group_id)
    return held_group_ids - {group_id}


def _groups_named_by(conversation):
    """Every group the conversation itself names."""
    scope = conversation.get('scope')
    named = {_text(conversation.get('group_id')), _text(scope.get('group_id')) if isinstance(scope, dict) else ''}
    for entry in conversation.get('context') or []:
        if isinstance(entry, dict) and entry.get('scope') == 'group':
            named.add(_text(entry.get('id')))
    return named - {''}


def _linked_ids(conversation):
    """A shared conversation and its hidden source are one conversation, listed under the shared id."""
    return sorted({_text(conversation.get(name)) for name in _CONVERSATION_LINKS} - {''})


def conversation_is_held(conversation, held_group_ids):
    """Whether one of ``held_group_ids`` holds the conversation. Raises when the index can't be read."""
    if not held_group_ids:
        return False
    if _groups_named_by(conversation) & held_group_ids:
        return True
    from config import cosmos_workspace_conversation_usage_container
    return any(True for _ in cosmos_workspace_conversation_usage_container.query_items(
        query=(
            'SELECT TOP 1 VALUE c.id FROM c WHERE ARRAY_CONTAINS(@conversation_ids, c.conversation_id) '
            'AND ARRAY_CONTAINS(@scope_keys, c.scope_key)'
        ),
        parameters=[
            {'name': '@conversation_ids', 'value': _linked_ids(conversation)},
            {'name': '@scope_keys', 'value': [usage_scope_key('group', group_id) for group_id in sorted(held_group_ids)]},
        ],
        enable_cross_partition_query=True,
    ))


def _refuse_when_held(is_held, refusal, **identifiers):
    """Raise ``refusal`` when ``is_held()``. A check that fails refuses the delete too."""
    settings = get_settings()
    if not legal_hold_enabled(settings) and not workspace_archive_enabled(settings):
        return
    try:
        held = is_held()
    except LegalHoldRefusal:
        raise
    except Exception as error:
        log_event(
            '[LEGAL_HOLD] A delete was refused because the hold could not be checked.',
            extra={**identifiers, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        raise LegalHoldUnavailableError() from error
    if held:
        raise refusal()


def assert_conversation_deletable(conversation):
    """Refuse to delete a held conversation or anything in it. Call before changing anything."""
    conversation = conversation or {}
    _refuse_when_held(
        lambda: conversation_is_held(conversation, list_held_group_ids()), ConversationHeldError,
        conversation_id=_text(conversation.get('id')),
    )


def assert_conversation_removable(conversation):
    """Refuse to remove a whole conversation while a workspace that holds it has no copy of its own.

    Call before changing anything. It brings each case record up to date first, so the copy is
    complete when the original goes.
    """
    conversation = conversation or {}
    if not case_records_enabled(get_settings()):
        assert_conversation_deletable(conversation)
        return
    needs_files = []

    def is_held():
        held_group_ids = list_held_group_ids()
        if not conversation_is_held(conversation, held_group_ids):
            return False
        from functions_case_records import HAS_FILES, why_cases_still_need
        reason = why_cases_still_need(
            _linked_ids(conversation), held_group_ids, _groups_named_by(conversation) & held_group_ids,
        )
        needs_files.append(reason == HAS_FILES)
        return bool(reason)

    _refuse_when_held(
        is_held, lambda: ConversationFilesHeldError() if any(needs_files) else ConversationHeldError(),
        conversation_id=_text(conversation.get('id')),
    )


def _stored_conversation(conversation_id):
    """The personal or shared conversation with this id, or only its id when it has no record."""
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_collaboration_conversations_container, cosmos_conversations_container
    for container in (cosmos_conversations_container, cosmos_collaboration_conversations_container):
        try:
            # bac-check: ignore reviewed: used only to refuse a delete, and never returned.
            return container.read_item(item=conversation_id, partition_key=conversation_id)
        except CosmosResourceNotFoundError:
            continue
    return {'id': conversation_id}


def _document_is_held(document, held_group_ids=None):
    # ``held_group_ids`` is read here unless the caller already has it.
    # A share is stored as "<group id>,<status>".
    groups = {_text(document.get('group_id'))} | {
        _text(entry).split(',', 1)[0].strip() for entry in document.get('shared_group_ids') or []
    }
    groups.discard('')
    conversation_id = _text(document.get('conversation_id')) if document.get('created_from_chat_upload') else ''
    if not groups and not conversation_id:
        return False
    if held_group_ids is None:
        held_group_ids = list_held_group_ids()
    held_group_ids = _without_approved(held_group_ids, document.get('id'))
    if groups & held_group_ids:
        return True
    return bool(held_group_ids and conversation_id) and conversation_is_held(
        _stored_conversation(conversation_id), held_group_ids,
    )


def assert_document_deletable(document):
    """Refuse to delete a held document or one of its versions. Call before changing anything."""
    document = document or {}
    _refuse_when_held(lambda: _document_is_held(document), ItemHeldError, document_id=_text(document.get('id')))


def assert_group_data_deletable(group_id, item_id=None):
    """Refuse to delete a held group's prompts, agent memory, or all its documents at once.

    ``item_id`` is the one prompt or memory being deleted. Leave it out for a delete of everything.
    """
    group_id = _text(group_id)
    if group_id:
        _refuse_when_held(lambda: group_id in _without_approved(list_held_group_ids(), item_id), ItemHeldError, group_id=group_id)


def _owns_held_document(group_id):
    """Whether another group's hold covers one of this group's documents."""
    held_group_ids = list_held_group_ids()
    if not held_group_ids:
        return False
    from config import cosmos_group_documents_container
    return any(_document_is_held(document, held_group_ids) for document in cosmos_group_documents_container.query_items(
        query=(
            'SELECT c.id, c.group_id, c.shared_group_ids, c.conversation_id, c.created_from_chat_upload '
            'FROM c WHERE c.group_id = @group_id'
        ),
        parameters=[{'name': '@group_id', 'value': group_id}],
        enable_cross_partition_query=True,
    ))


def assert_group_editable(group_id):
    """Refuse to add or change a document, prompt or memory of an archived group.

    Many callers change a group without checking its status, so the functions that save these
    records call this. Reads nothing while workspace archive is off.
    """
    group_id = _text(group_id)
    if not group_id or not workspace_archive_enabled(get_settings()):
        return
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_groups_container
    try:
        # bac-check: ignore reviewed: used only to refuse a change, and never returned.
        group = cosmos_groups_container.read_item(item=group_id, partition_key=group_id)
    except CosmosResourceNotFoundError:
        return
    except Exception as error:
        log_event(
            '[WORKSPACE_ARCHIVE] A change was refused because the group could not be read.',
            extra={'group_id': group_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        raise GroupArchiveUnavailableError() from error
    if group_archive(group):
        raise GroupArchivedError()


def assert_group_deletable(group_id):
    """Refuse to delete a group that is held or being archived, or one that owns a held document: the
    document would be left without its group. Return the group's ETag, for a delete that fails if a
    hold is placed in between, or None when legal hold and archive are off or the group is gone."""
    group = {}

    def is_held():
        from azure.cosmos.exceptions import CosmosResourceNotFoundError
        from config import cosmos_groups_container
        try:
            group.update(cosmos_groups_container.read_item(item=group_id, partition_key=group_id))
        except CosmosResourceNotFoundError:
            return False
        return active_hold(group) is not None or archive_unfinished(group) or _owns_held_document(group_id)

    _refuse_when_held(is_held, ItemHeldError, group_id=_text(group_id))
    return group.get('_etag')


def new_legal_hold(settings, *, user_id, user_email, user_name, reason, case_number=''):
    """A checked hold that no group has yet."""
    if not legal_hold_enabled(settings):
        raise PublicPermissionError('Legal hold is not turned on.')
    if settings.get(USAGE_INDEX_ENABLED_SETTING) is not True:
        raise PublicPermissionError('Turn on recording of which conversations use workspace documents first.')
    reason, case_number = _text(reason), _text(case_number)
    if not reason:
        raise PublicValueError('Enter a reason for the hold.')
    if len(reason) > HOLD_REASON_MAX_LENGTH or len(case_number) > HOLD_CASE_NUMBER_MAX_LENGTH:
        raise PublicValueError('The reason or case number is too long.')
    return {
        'active': True, 'reason': reason, 'case_number': case_number,
        'placed_at': datetime.now(timezone.utc).isoformat(),
        'placed_by': {'user_id': user_id, 'email': _text(user_email), 'display_name': _text(user_name)},
    }


def with_legal_hold(group, hold):
    """Put the hold on this copy of the group."""
    if active_hold(group):
        raise LegalHoldConflictError('This group is already on legal hold.')
    lifecycle = group.get('lifecycle')
    group['lifecycle'] = {**(lifecycle if isinstance(lifecycle, dict) else {}), 'hold': hold}
    return group


def place_legal_hold(group_id, *, user_id, user_email, user_name, reason, case_number=''):
    """Put a group on hold and return the hold."""
    from functions_group import update_group_document_with_etag_guard
    hold = new_legal_hold(
        get_settings(), user_id=user_id, user_email=user_email, user_name=user_name, reason=reason, case_number=case_number,
    )

    def apply_changes(group):
        return with_legal_hold(group, hold)

    if update_group_document_with_etag_guard(group_id, apply_changes, cache_reason=None) is None:
        raise PublicLookupError('Group not found.')
    return hold


def validate_release_reason(reason):
    """The reason someone gives for asking to release a hold."""
    reason = _text(reason)
    if not reason:
        raise PublicValueError('Enter a reason for releasing the hold.')
    if len(reason) > HOLD_REASON_MAX_LENGTH:
        raise PublicValueError('The reason is too long.')
    return reason


def hold_can_be_released(group):
    """Whether this group has a hold that two people may release."""
    return active_hold(group) is not None and not is_legal_workspace(group)


def assert_hold_releasable(group):
    """Refuse to release a legal workspace's hold, or one that is not there. Return the hold."""
    hold = active_hold(group)
    if not hold:
        raise LegalHoldConflictError('This group is not on legal hold.')
    if not hold_can_be_released(group):
        raise LegalHoldConflictError('This is a legal workspace, so its legal hold can\'t be released.')
    return hold


def release_legal_hold(approval):
    """Release the hold an approved request names, and return it as it is kept in ``hold_history``.

    The request is for the hold that was active when it was made. If that hold was released and
    another one placed since, nothing changes. Nor does it if the group is a legal workspace by now.
    """
    from functions_group import update_group_document_with_etag_guard
    requester_id, approver_id = _text(approval.get('requester_id')), _text(approval.get('approved_by_id'))
    if approval.get('status') != 'approved' or not approver_id or approver_id == requester_id:
        raise PublicPermissionError('A second person has to approve releasing a hold.')
    placed_at = _text((approval.get('metadata') or {}).get('hold_placed_at'))
    released = {}

    def apply_changes(group):
        hold = active_hold(group)
        if not hold or not placed_at or hold.get('placed_at') != placed_at:
            raise LegalHoldConflictError('This hold was already released or replaced, so nothing was changed.')
        assert_hold_releasable(group)
        released.clear()
        released.update({
            **hold, 'active': False,
            'released_at': _text(approval.get('approved_at')),
            'release_reason': _text(approval.get('reason')),
            'release_request_id': _text(approval.get('id')),
            'release_requested_by': {
                'user_id': requester_id, 'email': _text(approval.get('requester_email')),
                'display_name': _text(approval.get('requester_name')),
            },
            'release_approved_by': {
                'user_id': approver_id, 'email': _text(approval.get('approved_by_email')),
                'display_name': _text(approval.get('approved_by_name')),
            },
        })
        lifecycle = {key: value for key, value in group['lifecycle'].items() if key != 'hold'}
        history = lifecycle.get('hold_history')
        lifecycle['hold_history'] = [*(history if isinstance(history, list) else []), dict(released)]
        group['lifecycle'] = lifecycle
        return group

    if update_group_document_with_etag_guard(approval['group_id'], apply_changes, cache_reason=None) is None:
        raise PublicLookupError('Group not found.')
    return released


def legal_hold_setting_errors(updates, current_settings):
    """Field errors for a settings save that would leave an active hold without its protection."""
    needed = (LEGAL_HOLD_ENABLED_SETTING, USAGE_INDEX_ENABLED_SETTING)
    after = {**(current_settings or {}), **updates}
    errors = {}
    if after.get(LEGAL_HOLD_ENABLED_SETTING) is True and after.get(USAGE_INDEX_ENABLED_SETTING) is not True:
        errors[LEGAL_HOLD_ENABLED_SETTING] = 'Legal hold needs recording of which conversations use workspace documents.'
    turned_off = [
        name for name in needed
        if name in updates and updates[name] is not True and (current_settings or {}).get(name) is True
    ]
    if turned_off and legal_hold_enabled(current_settings):
        try:
            held = bool(list_held_group_ids())
        except Exception as error:
            log_event(
                '[LEGAL_HOLD] Active holds could not be read for a settings change.',
                extra={'error_type': type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
            )
            errors.update({name: 'Active legal holds could not be checked. Try again.' for name in turned_off})
        else:
            if held:
                errors.update({name: 'This can\'t be turned off while a group is on legal hold.' for name in turned_off})
    return errors
