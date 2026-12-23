# functions_conversation_send_contract.py
"""The typed conversation reference and conversation send inputs, and when a lookup is allowed.

Workflow definitions, the orchestration plan schema and the conversation capabilities all read a
conversation send the same way, so the contract lives below all three.
"""

from functions_conversation_references import (
    ConversationReferenceError, normalize_conversation_references, reference_identifier,
)


CONVERSATION_REFERENCE_SCHEMA = {
    'type': 'array', 'maxItems': 5,
    'items': {
        'type': 'object', 'additionalProperties': False,
        'properties': {
            'kind': {'type': 'string', 'enum': ['conversation']},
            'id': {'type': 'string', 'minLength': 1, 'maxLength': 200},
            'message_ids': {'type': 'array', 'maxItems': 20, 'items': {'type': 'string'}},
        },
        'required': ['kind', 'id'],
    },
}
CONVERSATION_SEND_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'destination_conversation_id': {'type': 'string', 'minLength': 1, 'maxLength': 200},
        'instruction': {'type': 'string', 'minLength': 1, 'maxLength': 8000},
        'conversation_references': CONVERSATION_REFERENCE_SCHEMA,
    },
    'required': ['destination_conversation_id', 'instruction'],
}


def normalize_conversation_send(value):
    if type(value) is not dict or value.keys() - set(CONVERSATION_SEND_SCHEMA['properties']):
        raise ConversationReferenceError(public_message='Invalid conversation send configuration.')
    destination = reference_identifier(value.get('destination_conversation_id'))
    instruction = value.get('instruction')
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 8000:
        raise ConversationReferenceError(public_message='A conversation send needs an instruction of at most 8000 characters.')
    return {
        'destination_conversation_id': destination,
        'instruction': instruction.strip(),
        'conversation_references': normalize_conversation_references(value.get('conversation_references')),
    }


def conversation_request_allowed(context):
    """Only the current user's request, never retrieved source prose, opts into lookup."""
    message = str((context or {}).get('user_message') or '').lower()
    return bool((context or {}).get('conversation_references')) or any(
        word in message for word in ('conversation', 'previous chat', 'earlier chat', 'other chat')
    )
