# functions_held_item_delete.py
"""Delete one item a group's legal hold covers, while the hold stays.

An Owner or Admin of the group, or a Control Center administrator, asks. A different person
approves (``functions_approvals``). The items are a document the group owns, with every version, a
prompt, or an agent memory.

Left out on purpose:

- A document another group owns: that group decides.
- A conversation: it belongs to the person who had it, so a group Admin must not be able to ask.
- Anything in a group that is archived or being archived: its package has to match what is kept.

The request names the item as it was when someone asked. When it is carried out, all of it is
checked again: the same hold is active, the item is unchanged, no other hold covers it, and the
group is not archived.
"""

from functions_documents import (
    _get_document_family_items_from_document, delete_document_revision,
)
from functions_file_sync import FILE_SYNC_SCOPE_GROUP, apply_synced_document_delete_action
from functions_group import find_group_by_id
from functions_legal_hold import (
    ItemHeldError, LegalHoldConflictError, active_hold, approved_item_delete, assert_document_deletable,
    assert_group_editable,
)
from functions_prompts import delete_prompt_doc, get_prompt_doc
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError
from semantic_kernel_fact_memory_store import FactMemoryStore
from utils_cache import invalidate_group_search_cache


ITEM_DOCUMENT = 'document'
ITEM_PROMPT = 'prompt'
ITEM_MEMORY = 'memory'
ITEM_TYPES = (ITEM_DOCUMENT, ITEM_PROMPT, ITEM_MEMORY)
TITLE_MAX_LENGTH = 200


def _text(value):
    return str(value or '').strip()


def _group_document_versions(group_id, document_id):
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_group_documents_container
    try:
        document = cosmos_group_documents_container.read_item(item=document_id, partition_key=document_id)
    except CosmosResourceNotFoundError:
        return []
    if document.get('group_id') != group_id:
        return []
    return _get_document_family_items_from_document(document, user_id=None, group_id=group_id)


def _read_item(group_id, item_type, item_id):
    """Return the item's title, its records and what tells one state of it from another."""
    if item_type == ITEM_DOCUMENT:
        records = _group_document_versions(group_id, item_id)
        title = next((record.get('file_name') for record in records if record.get('id') == item_id), '')
        # Tags and other details can change while the request waits. A new version is new material.
        state = [{'id': _text(record.get('id')), 'version': record.get('version')} for record in records]
    elif item_type == ITEM_PROMPT:
        record = get_prompt_doc(None, item_id, 'group_prompt', group_id=group_id)
        records, title = [record] if record else [], (record or {}).get('name')
        state = [{'id': item_id, 'updated_at': (record or {}).get('updated_at')}]
    elif item_type == ITEM_MEMORY:
        record = FactMemoryStore().get_fact_item(group_id, item_id)
        if record and record.get('scope_type') != 'group':
            record = None
        records, title = [record] if record else [], (record or {}).get('value')
        state = [{'id': item_id, 'updated_at': (record or {}).get('updated_at')}]
    else:
        raise PublicValueError('Choose a document, prompt or agent memory.')
    if not records:
        raise PublicLookupError('This item was not found in the group.')
    return _text(title)[:TITLE_MAX_LENGTH], records, sorted(state, key=lambda entry: entry['id'])


def _assert_no_other_hold(group_id, item_type, records):
    """Only a document can be shared, so only a document can be under a second hold."""
    if item_type != ITEM_DOCUMENT:
        return
    with approved_item_delete(group_id, [record['id'] for record in records]):
        try:
            for record in records:
                assert_document_deletable(record)
        except ItemHeldError:
            raise LegalHoldConflictError('Another legal hold also covers this document, so it can\'t be deleted.') from None


def describe_held_item(group_id, item_type, item_id):
    """What a request to delete this item is for. Refuses an item nobody may ask to delete."""
    group_id, item_type, item_id = _text(group_id), _text(item_type), _text(item_id)
    if not item_id:
        raise PublicValueError('Choose the item to delete.')
    assert_group_editable(group_id)
    hold = active_hold(find_group_by_id(group_id))
    if not hold:
        raise LegalHoldConflictError('This group is not on legal hold, so no approval is needed.')
    title, records, state = _read_item(group_id, item_type, item_id)
    _assert_no_other_hold(group_id, item_type, records)
    return {
        'item_type': item_type, 'item_id': item_id, 'item_title': title, 'item_state': state,
        'hold_placed_at': _text(hold.get('placed_at')), 'case_number': _text(hold.get('case_number')),
    }


def delete_held_item(approval):
    """Carry out an approved request, and return what it was for."""
    requester_id, approver_id = _text(approval.get('requester_id')), _text(approval.get('approved_by_id'))
    if approval.get('status') != 'approved' or not approver_id or approver_id == requester_id:
        raise PublicPermissionError('A second person has to approve deleting a held item.')
    group_id = _text(approval.get('group_id'))
    asked = approval.get('metadata') or {}
    now = describe_held_item(group_id, asked.get('item_type'), asked.get('item_id'))
    if not now['hold_placed_at'] or now['hold_placed_at'] != asked.get('hold_placed_at'):
        raise LegalHoldConflictError('The legal hold changed since this was requested, so nothing was deleted.')
    if now['item_state'] != asked.get('item_state'):
        raise LegalHoldConflictError('The item changed since this was requested, so nothing was deleted.')

    item_type, item_id = now['item_type'], now['item_id']
    with approved_item_delete(group_id, [entry['id'] for entry in now['item_state']]):
        if item_type == ITEM_DOCUMENT:
            # Without this, file sync would bring the document back.
            apply_synced_document_delete_action(
                FILE_SYNC_SCOPE_GROUP, item_id, approver_id, 'ignore_remote', group_id=group_id,
            )
            delete_document_revision(approver_id, item_id, delete_mode='all_versions', group_id=group_id)
            invalidate_group_search_cache(group_id)
            deleted = True
        elif item_type == ITEM_PROMPT:
            deleted = delete_prompt_doc(None, item_id, group_id=group_id)
        else:
            deleted = FactMemoryStore().delete_fact(group_id, item_id)
    if not deleted:
        raise PublicLookupError('This item was already gone.')
    return now
