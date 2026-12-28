# functions_case_search_index.py
"""The Azure AI Search index of legal workspaces' conversations, and the background pass that fills it.

It is an index of its own, which only this module writes and queries, so a search of documents can't reach
a conversation. It hands back ids and versions, never text: the text in it is searchable but not
retrievable, and ``functions_case_conversation_search`` builds what a person sees from the case's record.
That is also why it has no semantic ranking, which works only on text that can be retrieved.

Everything in it can be made again from the case records. So it isn't in a backup, and an index that was
deleted or emptied is filled again by itself: the first pass that fills one puts a marker in it, and what
was noted about an index with another marker, or none, doesn't count.
"""

import json
import logging
import os
import random
import time
import uuid
from datetime import timezone

from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.search.documents.indexes.models import SearchIndex
from azure.search.documents.models import VectorizedQuery

from config import CLIENTS, cosmos_data_management_jobs_container
from functions_ai_connections import AIConnectionError
from functions_appinsights import log_event
from functions_case_reading_policy import CASE_SEARCH_ENABLED_SETTING, case_search_enabled, case_team_may_search
from functions_case_records import list_legal_groups
from functions_case_search_entries import conversations_to_index, index_case_conversation, shorten_text
from functions_content import generate_embedding, generate_embeddings_batch
from functions_conversation_access import read_case_usage
from functions_data_management_search_write_fence import (
    DataManagementSearchWriteGateError, hold_data_management_search_write_slot,
)
from functions_embedding_compatibility import (
    REMOTE_OPTIONS, active_embedding_profile, build_embedding_index_schema, embedding_index_maintenance,
    embedding_search_filter, get_embedding_search_index_client, prepare_embedding_search_documents,
    read_embedding_settings, record_embedding_index_schema, search_with_embedding_profile,
    validate_embedding_index_schema,
)
from functions_embedding_profile import EMBEDDING_VECTOR_PROFILE_KEY
from functions_settings import get_settings

INDEX_NAME = "simplechat-case-conversations-index"
CLIENT_KEY = "search_client_case_conversations"
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "json", "ai_search-index-case-conversations.json")
# An item without a group, so no search finds it.
MARKER_ID = "index-generation"

SAVE_BATCH = 16
REMOVE_BATCH = 500
# With this many in a row, something is wrong with the service and not with a conversation.
FAILURES_IN_A_ROW = 5


class CaseSearchIndexError(RuntimeError):
    """Azure AI Search didn't confirm every change it was given."""


# ---------------------------------------------------------------------------
# The index itself
# ---------------------------------------------------------------------------

def _create(client, definition, settings):
    try:
        with embedding_index_maintenance(settings):
            return client.create_index(SearchIndex.deserialize(definition))
    except ResourceExistsError:
        return client.get_index(INDEX_NAME)


def _is_empty(client):
    with client.get_search_client(INDEX_NAME) as entries:
        return entries.get_document_count(**REMOTE_OPTIONS) == 0


def create_case_search_index(settings):
    """Return the index, made now if there is none. Raises when it is missing or made for other embeddings."""
    # Without an embedding model, the size of its vectors isn't known.
    active_embedding_profile(settings)
    with open(SCHEMA_PATH, encoding="utf-8") as file:
        definition = build_embedding_index_schema(json.load(file), settings)
    client = get_embedding_search_index_client(settings)
    if client is None:
        raise AIConnectionError("AI Search is not configured.")
    with client:
        try:
            index = client.get_index(INDEX_NAME)
        except ResourceNotFoundError:
            index = _create(client, definition, settings)
        try:
            validate_embedding_index_schema(index, definition)
        except AIConnectionError:
            # A deployer makes it for the default embedding model. Nothing is lost while it is still empty.
            if not _is_empty(client):
                raise
            with embedding_index_maintenance(settings):
                client.delete_index(INDEX_NAME)
            index = _create(client, definition, settings)
            validate_embedding_index_schema(index, definition)
    return index


def case_search_index_errors(updates, current_settings):
    """Create the index when searching is being turned on. A field error when that fails, so it stays off."""
    current_settings = current_settings or {}
    if updates.get(CASE_SEARCH_ENABLED_SETTING) is not True or current_settings.get(CASE_SEARCH_ENABLED_SETTING) is True:
        return {}
    try:
        create_case_search_index({**current_settings, **updates})
        return {}
    except (AIConnectionError, AzureError, DataManagementSearchWriteGateError, OSError, ValueError) as error:
        code = getattr(error, "code", None)
        log_event(
            "[CASE_SEARCH] The search index could not be created, so searching stays off.",
            extra={"error_type": type(error).__name__, "error_code": code if isinstance(code, str) else None},
            level=logging.WARNING,
        )
    if code == "embedding_dimensions_mismatch":
        return {CASE_SEARCH_ENABLED_SETTING: (
            f"The search index {INDEX_NAME} was made for a different embedding model. Delete it in Azure AI "
            "Search, then turn this on again and a new one will be created."
        )}
    return {CASE_SEARCH_ENABLED_SETTING: (
        "The search index couldn't be created. Check that Azure AI Search and an embedding model are set up "
        "and that SimpleChat may create indexes, then try again."
    )}


def _literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def _any_of(field, values):
    return "(" + " or ".join(f"{field} eq {_literal(value)}" for value in sorted(values)) + ")"


def _utc(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _search_filter(group_ids, filters, embedding_filter):
    if not group_ids:
        raise ValueError("A search has to name its workspaces.")
    return " and ".join(part for part in (
        _any_of("group_id", group_ids),
        _any_of("author_id", filters.author_ids) if filters.author_ids else "",
        _any_of("conversation_id", filters.conversation_ids) if filters.conversation_ids else "",
        f"turn_at ge {_utc(filters.after)}" if filters.after else "",
        f"turn_at lt {_utc(filters.before)}" if filters.before else "",
        embedding_filter,
    ) if part)


def _for_embedding(text, profile, purpose):
    """What of a text fits the embedding model. All of it stays searchable by its words."""
    prefix = profile.policy.get(f"{purpose}_prefix") or ""
    return shorten_text(text, profile.policy["max_input_tokens"] - len(prefix.encode("utf-8")))


def _batches(values, size):
    values = list(values)
    return (values[start:start + size] for start in range(0, len(values), size))


class AzureCaseSearchIndex:
    """``CaseSearchIndex`` in Azure AI Search."""

    @property
    def _client(self):
        # Read each time: it is replaced when an admin changes the connection.
        client = CLIENTS.get(CLIENT_KEY)
        if client is None:
            raise AIConnectionError("AI Search is not configured.")
        return client

    def generation(self):
        try:
            return self._client.get_document(
                key=MARKER_ID, selected_fields=["content_version"], **REMOTE_OPTIONS,
            )["content_version"]
        except ResourceNotFoundError:
            return None

    def start_generation(self):
        """Mark an index that has no marker. Nothing noted before counts for it."""
        generation = uuid.uuid4().hex
        self._change("upload_documents", [{"id": MARKER_ID, "content_version": generation}])
        return generation

    def find(self, group_ids, query, *, limit, filters):
        settings = read_embedding_settings()
        profile = active_embedding_profile(settings)
        client = self._client
        vector, _usage = generate_embedding(_for_embedding(query, profile, "query"), purpose="query", profile=profile)
        return search_with_embedding_profile(
            client, profile, search_text=query, search_fields=["content"], query_type="simple",
            vector_queries=[VectorizedQuery(vector=vector, k_nearest_neighbors=limit, fields="embedding")],
            filter=_search_filter(group_ids, filters, embedding_search_filter(client, profile, settings)),
            select=["id", "group_id", "conversation_id", "content_version"], top=limit,
        )

    def save(self, entries):
        profile = active_embedding_profile()
        for batch in _batches(entries, SAVE_BATCH):
            vectors = generate_embeddings_batch(
                [_for_embedding(entry.content, profile, "document") for entry in batch], profile=profile,
            )
            self._change("upload_documents", [{
                "id": entry.id, "group_id": entry.group_id, "conversation_id": entry.conversation_id,
                "turn_message_id": entry.turn_message_id, "sequence": entry.sequence, "turn_at": _utc(entry.turn_at),
                "author_id": entry.author_id, "content": entry.content, "content_version": entry.content_version,
                "embedding": vector,
            } for entry, (vector, _usage) in zip(batch, vectors, strict=True)], profile.profile_id)

    def remove(self, entry_ids):
        for batch in _batches(entry_ids, REMOVE_BATCH):
            self._change("delete_documents", [{"id": entry_id} for entry_id in batch])

    def _change(self, operation, documents, embedding_profile_id=None):
        client = self._client
        # Waits for nothing: while a migration or a change of embedding model runs, this raises.
        with hold_data_management_search_write_slot(
            cosmos_data_management_jobs_container, embedding_profile_id=embedding_profile_id,
        ):
            prepare_embedding_search_documents(client, documents)
            results = list(getattr(client, operation)(documents=documents, **REMOTE_OPTIONS))
        if len(results) != len(documents) or not all(result.succeeded for result in results):
            raise CaseSearchIndexError("Azure AI Search didn't confirm every entry.")


# ---------------------------------------------------------------------------
# Background pass
# ---------------------------------------------------------------------------

def _ready_index(settings):
    """``(index, its marker)``, after making the index and its marker if either is missing."""
    index = AzureCaseSearchIndex()
    generation = index.generation()
    known = ((settings.get(EMBEDDING_VECTOR_PROFILE_KEY) or {}).get("indexes") or {}).get(INDEX_NAME) or {}
    if not generation or not known.get("exists"):
        # Also for an index a deployer made: until its fields are noted, no vector may be written to it.
        record_embedding_index_schema(create_case_search_index(settings), settings)
    return index, generation or index.start_generation()


def run_case_search_pass_once(budget_seconds=240):
    """Index the case conversations that changed. Returns whether more is waiting."""
    settings = get_settings()
    if not case_search_enabled(settings):
        return False
    groups = [group for group in list_legal_groups() if case_team_may_search(group, settings)]
    if not groups:
        return False
    deadline = time.monotonic() + budget_seconds
    index, generation = _ready_index(settings)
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
