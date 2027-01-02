# functions_case_search_index.py
"""The Azure AI Search index of legal workspaces' conversations, and the background pass that fills it.

It is an index of its own, which only this module writes and queries, so a search of documents can't reach
a conversation. ``functions_conversation_search_index`` makes, asks and changes it. It hands back ids and
versions, never text: ``functions_case_conversation_search`` builds what a person sees from the case's record.
"""

import logging
import random
import time

from functions_appinsights import log_event
from functions_case_reading_policy import case_search_enabled, case_team_may_search
from functions_case_records import list_legal_groups
from functions_case_search_entries import conversations_to_index, count_waiting, index_case_conversation
from functions_conversation_access import read_case_usage
from functions_conversation_search_index import (
    AzureConversationIndex, any_of, conversation_index_errors, ready_index, utc,
)
from functions_search_indexes import CASE_CONVERSATIONS_INDEX
from functions_settings import get_settings

# With this many in a row, something is wrong with the service and not with a conversation.
FAILURES_IN_A_ROW = 5


def case_search_index_errors(updates, current_settings):
    """Create the index when searching is being turned on. A field error when that fails, so it stays off."""
    return conversation_index_errors(CASE_CONVERSATIONS_INDEX, updates, current_settings)


class AzureCaseSearchIndex(AzureConversationIndex):
    """``CaseSearchIndex`` in Azure AI Search."""

    place = CASE_CONVERSATIONS_INDEX
    select = ("id", "group_id", "conversation_id", "content_version")

    def find(self, group_ids, query, *, limit, filters):
        if not group_ids:
            raise ValueError("A search has to name its workspaces.")
        return self._find(query, limit=limit, conditions=(
            any_of("group_id", group_ids),
            any_of("author_id", filters.author_ids) if filters.author_ids else "",
            any_of("conversation_id", filters.conversation_ids) if filters.conversation_ids else "",
            f"turn_at ge {utc(filters.after)}" if filters.after else "",
            f"turn_at lt {utc(filters.before)}" if filters.before else "",
        ))

    def document(self, entry):
        return {
            "id": entry.id, "group_id": entry.group_id, "conversation_id": entry.conversation_id,
            "turn_message_id": entry.turn_message_id, "sequence": entry.sequence, "turn_at": utc(entry.turn_at),
            "author_id": entry.author_id, "content": entry.content, "content_version": entry.content_version,
        }


# ---------------------------------------------------------------------------
# Background pass
# ---------------------------------------------------------------------------

def run_case_search_pass_once(budget_seconds=240):
    """Index the case conversations that changed. Returns whether more is waiting."""
    settings = get_settings()
    if not case_search_enabled(settings):
        return False
    groups = [group for group in list_legal_groups() if case_team_may_search(group, settings)]
    if not groups:
        return False
    deadline = time.monotonic() + budget_seconds
    index = AzureCaseSearchIndex()
    generation = ready_index(index, settings)
    waiting = [
        (group, conversation_id, header) for group in groups
        for conversation_id, header in conversations_to_index(group, settings, generation)
    ]
    # So that one that can't be indexed, or a very large case, doesn't keep the others waiting.
    random.shuffle(waiting)
    indexed = failed = in_a_row = 0
    more = False
    for group, conversation_id, header in waiting:
        if time.monotonic() >= deadline:
            more = indexed > 0
            break
        if not case_team_may_search(group, get_settings()):
            continue
        try:
            index_case_conversation(group, read_case_usage(group["id"], conversation_id), header, index, generation)
            indexed, in_a_row = indexed + 1, 0
        except Exception as error:  # noqa: BLE001 - it stays noted as waiting, and the next pass tries again
            failed, in_a_row = failed + 1, in_a_row + 1
            log_event(
                "[CASE_SEARCH] A conversation could not be indexed.",
                extra={"group_id": group["id"], "conversation_id": conversation_id, "error_type": type(error).__name__},
                level=logging.WARNING,
            )
            if in_a_row == FAILURES_IN_A_ROW:
                break
    if indexed or failed:
        log_event(
            "[CASE_SEARCH] A background pass finished.",
            extra={"indexed": indexed, "failed": failed, "waiting": len(waiting) - indexed - failed}, level=logging.INFO,
        )
    return more


def case_index_progress(generation):
    """How full the index is, for the admin page."""
    settings = get_settings()
    counts = [count_waiting(group["id"], generation) for group in list_legal_groups() if case_team_may_search(group, settings)]
    waiting = sum(count for _total, count in counts)
    return {"conversations": sum(total for total, _waiting in counts) - waiting, "waiting": waiting, "filled": waiting == 0}
