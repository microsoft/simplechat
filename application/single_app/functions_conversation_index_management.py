# functions_conversation_index_management.py
"""What an admin can do with the search indexes of conversations: see how full one is, create it and refill it.

Their content can be made again at any time, and a background pass does that. So after one is created or gets
a field it didn't have, it is marked as new, and the pass gives it every conversation again.
"""

import logging

from azure.core.exceptions import AzureError

from functions_ai_connections import AIConnectionError
from functions_appinsights import log_event
from functions_case_reading_policy import case_search_enabled
from functions_case_search_index import AzureCaseSearchIndex, case_index_progress
from functions_conversation_search_index import ConversationIndexError, create_conversation_index
from functions_data_management_search_write_fence import DataManagementSearchWriteGateError
from functions_embedding_compatibility import record_embedding_index_schema
from functions_own_chat_index import AzureOwnChatIndex, own_chat_index_progress
from functions_own_chat_search_state import own_chat_search_enabled
from functions_search_indexes import CASE_CONVERSATIONS_INDEX, OWN_CONVERSATIONS_INDEX

# Whether the search is on, the index, and how full it is.
_SEARCHES = {
    CASE_CONVERSATIONS_INDEX.type: (case_search_enabled, AzureCaseSearchIndex, case_index_progress),
    OWN_CONVERSATIONS_INDEX.type: (own_chat_search_enabled, AzureOwnChatIndex, own_chat_index_progress),
}


def is_conversation_index(managed):
    return managed.type in _SEARCHES


def is_index_in_use(managed, settings):
    """Whether anything needs this index now. Until then a missing one is no problem."""
    return not is_conversation_index(managed) or _SEARCHES[managed.type][0](settings)


def read_index_progress(managed):
    """How much of what it should have is in the index, or ``None`` when that can't be told now."""
    _is_on, index, progress = _SEARCHES[managed.type]
    try:
        return progress(index().generation())
    except Exception as error:  # noqa: BLE001 - only shown beside the check, which has its own answer
        log_event(
            "[CONVERSATION_SEARCH] How full a conversation index is could not be read.",
            extra=_failure(managed, error), level=logging.WARNING,
        )
        return None


def refill_index(managed):
    """Have the background pass give the index everything again. Returns whether it will."""
    try:
        _SEARCHES[managed.type][1]().start_generation()
        return True
    except (AIConnectionError, AzureError, ConversationIndexError, DataManagementSearchWriteGateError) as error:
        log_event(
            "[CONVERSATION_SEARCH] A conversation index could not be marked to be filled again.",
            extra=_failure(managed, error), level=logging.WARNING,
        )
        return False


def create_managed_conversation_index(managed, settings):
    """Create the index with the checks and the write lock of its search, and have it filled."""
    index = create_conversation_index(managed, settings)
    record_embedding_index_schema(index, settings)
    return index, refill_index(managed)


def _failure(managed, error):
    return {"index_name": managed.name, "error_type": type(error).__name__}
