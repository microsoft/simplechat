# functions_conversation_search_index.py
"""An Azure AI Search index of conversations: making it, asking it and changing it.

``functions_case_search_index`` and ``functions_own_chat_index`` each have one, which
``functions_search_indexes`` names. What is in an index is searchable but not retrievable: a query gives
back ids and versions, and the caller builds what a person sees from the stored conversation. So there is
no semantic ranking, which works only on text that can be retrieved.

Everything in such an index can be made again. So it isn't in a backup, and one that was deleted or emptied
is filled again by itself: the first pass that fills one puts a marker in it, and what was noted about an
index with another marker, or none, doesn't count.
"""

import json
import logging
import uuid
from datetime import timezone

from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.search.documents.indexes.models import SearchIndex
from azure.search.documents.models import VectorizedQuery

from config import CLIENTS, cosmos_data_management_jobs_container
from functions_ai_connections import AIConnectionError
from functions_appinsights import log_event
from functions_content import generate_embedding, generate_embeddings_batch
from functions_conversation_search_text import shorten_text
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

# An item without a conversation, so no search finds it.
MARKER_ID = "index-generation"

SAVE_BATCH = 16
REMOVE_BATCH = 500


class ConversationIndexError(RuntimeError):
    """Azure AI Search didn't confirm every change it was given."""


# ---------------------------------------------------------------------------
# Making it
# ---------------------------------------------------------------------------

def _create(client, place, definition, settings):
    try:
        with embedding_index_maintenance(settings):
            return client.create_index(SearchIndex.deserialize(definition))
    except ResourceExistsError:
        return client.get_index(place.name)


def _is_empty(client, place):
    with client.get_search_client(place.name) as entries:
        return entries.get_document_count(**REMOTE_OPTIONS) == 0


def create_conversation_index(place, settings):
    """Return the index, made now if there is none. Raises when it is missing or made for other embeddings."""
    # Without an embedding model, the size of its vectors isn't known.
    active_embedding_profile(settings)
    with open(place.schema_path, encoding="utf-8") as file:
        definition = build_embedding_index_schema(json.load(file), settings)
    client = get_embedding_search_index_client(settings)
    if client is None:
        raise AIConnectionError("AI Search is not configured.")
    with client:
        try:
            index = client.get_index(place.name)
        except ResourceNotFoundError:
            index = _create(client, place, definition, settings)
        try:
            validate_embedding_index_schema(index, definition)
        except AIConnectionError:
            # A deployer makes it for the default embedding model. Nothing is lost while it is still empty.
            if not _is_empty(client, place):
                raise
            with embedding_index_maintenance(settings):
                client.delete_index(place.name)
            index = _create(client, place, definition, settings)
            validate_embedding_index_schema(index, definition)
    return index


def conversation_index_errors(place, updates, current_settings):
    """Create the index when searching is being turned on. A field error when that fails, so it stays off."""
    current_settings, setting = current_settings or {}, place.setting
    if updates.get(setting) is not True or current_settings.get(setting) is True:
        return {}
    try:
        create_conversation_index(place, {**current_settings, **updates})
        return {}
    except (AIConnectionError, AzureError, DataManagementSearchWriteGateError, OSError, ValueError) as error:
        code = getattr(error, "code", None)
        log_event(
            "[CONVERSATION_SEARCH] The search index could not be created, so searching stays off.",
            extra={
                "index_name": place.name, "error_type": type(error).__name__,
                "error_code": code if isinstance(code, str) else None,
            },
            level=logging.WARNING,
        )
    if code == "embedding_dimensions_mismatch":
        return {setting: (
            f"The search index {place.name} was made for a different embedding model. Delete it in Azure AI "
            "Search, then turn this on again and a new one will be created."
        )}
    return {setting: (
        "The search index couldn't be created. Check that Azure AI Search and an embedding model are set up "
        "and that SimpleChat may create indexes, then try again."
    )}


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def any_of(field, values):
    return "(" + " or ".join(f"{field} eq {literal(value)}" for value in sorted(values)) + ")"


def utc(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _for_embedding(text, profile, purpose):
    """What of a text fits the embedding model. All of it stays searchable by its words."""
    prefix = profile.policy.get(f"{purpose}_prefix") or ""
    return shorten_text(text, profile.policy["max_input_tokens"] - len(prefix.encode("utf-8")))


def batches(values, size):
    values = list(values)
    return (values[start:start + size] for start in range(0, len(values), size))


# ---------------------------------------------------------------------------
# Asking and changing it
# ---------------------------------------------------------------------------

class AzureConversationIndex:
    """A subclass names its ``place``, a ``ManagedSearchIndex``, and the ``select`` fields, and says how an entry is stored."""

    place = None
    select = ()

    def document(self, entry):
        """The fields an entry is stored with, except its vector."""
        raise NotImplementedError

    @property
    def _client(self):
        # Read each time: it is replaced when an admin changes the connection.
        client = CLIENTS.get(self.place.client_key)
        if client is None:
            raise AIConnectionError("AI Search is not configured.")
        return client

    def generation(self):
        """An id made when this index was first filled, or ``None`` while it is new or was emptied."""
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

    def _find(self, query, *, limit, conditions):
        settings = read_embedding_settings()
        profile = active_embedding_profile(settings)
        client = self._client
        vector, _usage = generate_embedding(_for_embedding(query, profile, "query"), purpose="query", profile=profile)
        return search_with_embedding_profile(
            client, profile, search_text=query, search_fields=["content"], query_type="simple",
            vector_queries=[VectorizedQuery(vector=vector, k_nearest_neighbors=limit, fields="embedding")],
            filter=" and ".join(part for part in (
                *conditions, embedding_search_filter(client, profile, settings),
            ) if part),
            select=list(self.select), top=limit,
        )

    def save(self, entries):
        """Add or replace these entries. Raises when one of them wasn't saved."""
        profile = active_embedding_profile()
        for batch in batches(entries, SAVE_BATCH):
            vectors = generate_embeddings_batch(
                [_for_embedding(entry.content, profile, "document") for entry in batch], profile=profile,
            )
            self._change("upload_documents", [
                {**self.document(entry), "embedding": vector}
                for entry, (vector, _usage) in zip(batch, vectors, strict=True)
            ], profile.profile_id)

    def remove(self, entry_ids):
        """Take these entries out. One that isn't there is no error."""
        for batch in batches(entry_ids, REMOVE_BATCH):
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
            raise ConversationIndexError("Azure AI Search didn't confirm every entry.")


def ready_index(index, settings):
    """The index's marker, after making the index and its marker if either is missing."""
    place = index.place
    generation = index.generation()
    known = ((settings.get(EMBEDDING_VECTOR_PROFILE_KEY) or {}).get("indexes") or {}).get(place.name) or {}
    if not generation or not known.get("exists"):
        # Also for an index a deployer made: until its fields are noted, no vector may be written to it.
        record_embedding_index_schema(create_conversation_index(place, settings), settings)
    return generation or index.start_generation()
