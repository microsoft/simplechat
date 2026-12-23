# functions_knowledge_graph_queue.py
"""What the rest of the app calls when something a knowledge graph depends on changes.

Each ``notify_*`` function records a durable job and returns. None of them raises: a document
operation must never fail because of the graph, so a failure is logged.

``functions_documents`` calls this module, so nothing here may import it, not even inside a
function. The worker that runs the jobs is ``functions_knowledge_graph_jobs.py``.
"""

import functools
import logging
import os
from datetime import datetime, timezone

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import (
    AUDIO_EXTENSIONS,
    BASE_ALLOWED_EXTENSIONS,
    DOCUMENT_EXTENSIONS,
    EMAIL_EXTENSIONS,
    IMAGE_EXTENSIONS,
    ONENOTE_EXTENSIONS,
    SCHEMA_EXTENSIONS,
    TABULAR_EXTENSIONS,
    VIDEO_EXTENSIONS,
    VISIO_EXTENSIONS,
    cosmos_group_documents_container,
    cosmos_public_documents_container,
    cosmos_user_documents_container,
)
from functions_appinsights import log_event
from functions_knowledge_graph_settings import is_knowledge_graph_enabled_for_scope
from functions_knowledge_graph_sources import REASON_TYPE_NOT_HELD
from functions_knowledge_graph_store import (
    JOB_BACKFILL_SCOPE,
    JOB_BUILD_VERSION,
    JOB_EXTRACT_SOURCE,
    JOB_RELEASE_SCOPE,
    JOB_SCAN_SOURCES,
    SOURCE_CONVERSATION,
    SOURCE_GENERATED_FILE,
    SOURCE_MEMORY,
    build_content_source_id,
    build_knowledge_graph_scope_key,
    delete_content_extractions,
    delete_graph_job,
    delete_source_extractions,
    is_document_source,
    list_failed_graph_jobs,
    list_source_jobs,
    queue_graph_job,
)


GRAPH_STATUS_NOT_INCLUDED = "not_included"
GRAPH_STATUS_QUEUED = "queued"
GRAPH_STATUS_EXTRACTING = "extracting"
GRAPH_STATUS_EXTRACTED = "extracted"
GRAPH_STATUS_IN_GRAPH = "in_graph"
GRAPH_STATUS_FAILED = "failed"

# A file type nobody has added here is left out rather than guessed at.
GRAPH_DOCUMENT_EXTENSIONS = frozenset(
    BASE_ALLOWED_EXTENSIONS | DOCUMENT_EXTENSIONS | EMAIL_EXTENSIONS | ONENOTE_EXTENSIONS | VISIO_EXTENSIONS
    | IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | VIDEO_EXTENSIONS | SCHEMA_EXTENSIONS | TABULAR_EXTENSIONS
)

# Document fields that become part of the graph without a model call.
GRAPH_METADATA_FIELDS = (
    "title", "authors", "abstract", "keywords", "publication_date", "organization",
    "document_classification", "tags", "file_name",
)

# A burst of changes, such as a bulk tag edit, becomes one build.
BUILD_DELAY_SECONDS = 60

_DOCUMENT_CONTAINERS = {
    "personal": cosmos_user_documents_container,
    "group": cosmos_group_documents_container,
    "public": cosmos_public_documents_container,
}


def get_document_container(scope_type):
    return _DOCUMENT_CONTAINERS[scope_type]


def _extension(file_name):
    return os.path.splitext(str(file_name or ""))[1].lower().lstrip(".")


def is_graph_document_type(file_name):
    """Whether the graph can hold this file's content today."""
    return _extension(file_name) in GRAPH_DOCUMENT_EXTENSIONS


def is_graph_tabular_type(file_name):
    """Whether the file is read as tables (``functions_knowledge_graph_tabular_jobs``), not as text."""
    return _extension(file_name) in TABULAR_EXTENSIONS


def get_document_scope(document):
    """Return ``(scope_type, scope_id)`` of the workspace that owns a document.

    Public and group records can also carry a user id, the uploader, so it decides last.
    """
    for scope_type, field in (("public", "public_workspace_id"), ("group", "group_id"), ("personal", "user_id")):
        if document.get(field):
            return scope_type, document[field]
    return None, None


def set_document_graph_status(scope_type, document_id, status, *, error=None, reason=None, **fields):
    """Write a document's ``graph_*`` fields and nothing else. Returns False when it is gone.

    ``reason`` says why a file is not included; like ``error``, any other status clears it.

    A patch, not ``update_document``: that moves ``last_updated``, which retention counts from,
    and rewrites the whole record.
    """
    values = {
        "graph_status": status, "graph_error": error, "graph_reason": reason,
        "graph_updated_at": datetime.now(timezone.utc).isoformat(), **fields,
    }
    try:
        get_document_container(scope_type).patch_item(
            item=document_id, partition_key=document_id,
            patch_operations=[{"op": "set", "path": f"/{name}", "value": value} for name, value in values.items()],
        )
    except CosmosResourceNotFoundError:
        return False
    return True


def mark_document_not_held(scope_type, document_id, reason=REASON_TYPE_NOT_HELD):
    """``graph_version`` goes too: the next build would otherwise write the status again, without the reason."""
    set_document_graph_status(
        scope_type, document_id, GRAPH_STATUS_NOT_INCLUDED, reason=reason, graph_version=None,
    )


def clear_document_graph_status(scope_type, document_id):
    """Have a file say nothing about a graph, as in a workspace that never had one.

    ``graph_updated_at`` stays, and tells that something may have been read from the file.
    """
    set_document_graph_status(scope_type, document_id, None, graph_version=None)


def _never_fails(function):
    @functools.wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception as error:
            log_event(
                "[KNOWLEDGE_GRAPH] A change could not be queued for the knowledge graph.",
                extra={"operation": function.__name__, "error_type": type(error).__name__},
                level=logging.ERROR,
            )
            return None

    return call


def queue_graph_build(scope_key, requested_by=None, delay_seconds=BUILD_DELAY_SECONDS):
    return queue_graph_job(
        scope_key, JOB_BUILD_VERSION, requested_by=requested_by, delay_seconds=delay_seconds,
    )


def queue_document_extraction(scope_type, scope_id, document_id, requested_by=None):
    """Queue one document. The job is recorded first, so a shown "queued" always has a job."""
    queue_graph_job(
        build_knowledge_graph_scope_key(scope_type, scope_id), JOB_EXTRACT_SOURCE,
        source_type="document", source_id=document_id, requested_by=requested_by,
    )
    set_document_graph_status(scope_type, document_id, GRAPH_STATUS_QUEUED)


def queue_scope_backfill(scope_key, requested_by=None):
    """Queue the documents a workspace already has. Clearing their status must not follow it."""
    delete_graph_job(scope_key, JOB_RELEASE_SCOPE)
    return queue_graph_job(scope_key, JOB_BACKFILL_SCOPE, requested_by=requested_by)


def request_graph_rebuild(scope_type, scope_id, requested_by=None):
    """Read again what could not be read and build a new version now. Returns how many files that is.

    Without ``requested_by`` each job keeps the person it ran for. An application administrator
    asks that way, because a file is read as that person and an administrator may not open it.
    """
    scope_key, documents = build_knowledge_graph_scope_key(scope_type, scope_id), 0
    for job in list_failed_graph_jobs(scope_key):
        if job["job_type"] in (JOB_BACKFILL_SCOPE, JOB_SCAN_SOURCES):
            queue_graph_job(scope_key, job["job_type"], requested_by=requested_by)
        elif job["job_type"] == JOB_EXTRACT_SOURCE and is_document_source(job["source_id"]):
            queue_document_extraction(scope_type, scope_id, job["source_id"], requested_by=requested_by)
            documents += 1
        elif job["job_type"] == JOB_EXTRACT_SOURCE:
            # Read as its owner, whoever asks.
            queue_graph_job(
                scope_key, JOB_EXTRACT_SOURCE, source_type=job["source_type"], source_id=job["source_id"],
            )
    queue_graph_build(scope_key, requested_by, delay_seconds=0)
    return documents


@_never_fails
def notify_document_ready(document_id, user_id, *, file_name, group_id=None, public_workspace_id=None):
    """A document's chunks were written: a new upload, a new revision, or an extraction again.

    Also for an older revision that became the current one because the newer was deleted.
    """
    scope_type, scope_id = get_document_scope(
        {"public_workspace_id": public_workspace_id, "group_id": group_id, "user_id": user_id}
    )
    if not document_id or not is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        return
    if is_graph_document_type(file_name):
        queue_document_extraction(scope_type, scope_id, document_id, requested_by=user_id)
        return
    mark_document_not_held(scope_type, document_id)
    # A new revision may have replaced one that is in the graph.
    queue_graph_build(build_knowledge_graph_scope_key(scope_type, scope_id), requested_by=user_id)


@_never_fails
def notify_document_deleted(document, user_id=None):
    """A document record was deleted; ``document`` is what it was.

    What the model read from it is deleted even while the graph is off, because it is the
    document's content.
    """
    scope_type, scope_id = get_document_scope(document)
    # Not graph_status: that is cleared while the graph is off, and what was read is still stored.
    if not document.get("graph_updated_at") or not scope_type:
        return
    scope_key = build_knowledge_graph_scope_key(scope_type, scope_id)
    # The job goes first: a worker that loses its job deletes what it saved after this.
    delete_graph_job(scope_key, JOB_EXTRACT_SOURCE, document["id"])
    delete_source_extractions(document["id"])
    if is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        queue_graph_build(scope_key, requested_by=user_id)


@_never_fails
def notify_document_metadata_changed(before, after, user_id=None):
    """A saved document may have new tags, classification or metadata; no model call is needed."""
    if after.get("graph_status") not in (GRAPH_STATUS_EXTRACTED, GRAPH_STATUS_IN_GRAPH):
        return  # Not in a graph, or an extraction that ends in a build is already under way.
    if all(before.get(field) == after.get(field) for field in GRAPH_METADATA_FIELDS):
        return
    scope_type, scope_id = get_document_scope(after)
    if is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        queue_graph_build(build_knowledge_graph_scope_key(scope_type, scope_id), requested_by=user_id)


@_never_fails
def notify_scope_enabled(scope_type, scope_id, user_id=None):
    """A workspace's graph was turned on: queue the documents it already has."""
    if is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        queue_scope_backfill(build_knowledge_graph_scope_key(scope_type, scope_id), requested_by=user_id)


@_never_fails
def notify_scope_disabled(scope_type, scope_id, user_id=None):
    """A workspace's graph was turned off: its files must stop saying that they are in one.

    The graph itself is kept, so turning it on again reads only what changed.
    """
    queue_graph_job(
        build_knowledge_graph_scope_key(scope_type, scope_id), JOB_RELEASE_SCOPE, requested_by=user_id,
    )


# ---------------------------------------------------------------------------
# Conversations, memories and the other content sources
#
# New and changed ones are found by the scheduled scan (functions_knowledge_graph_jobs.py), so
# only what a person removes is reported here.
# ---------------------------------------------------------------------------

def _forget_content(scope_type, scope_id, source_id, child_prefix=None, user_id=None):
    """Delete what was read from an item, also while the graph is off: it is the item's content."""
    scope_key, forgotten = build_knowledge_graph_scope_key(scope_type, scope_id), 0
    # The jobs go first: a worker that loses its job deletes what it saved after this.
    for job in list_source_jobs(scope_key):
        if job["source_id"] == source_id or (child_prefix and job["source_id"].startswith(child_prefix)):
            delete_graph_job(scope_key, JOB_EXTRACT_SOURCE, job["source_id"])
            forgotten += 1
    forgotten += delete_content_extractions(source_id, child_prefix=child_prefix)
    if forgotten and is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        queue_graph_build(scope_key, requested_by=user_id)


@_never_fails
def notify_conversation_deleted(conversation, user_id=None):
    """A conversation was deleted, by a person or by retention; ``conversation`` is what it was."""
    group_id = (conversation.get("scope") or {}).get("group_id") if not conversation.get("user_id") else None
    scope_type, scope_id = ("group", group_id) if group_id else ("personal", conversation.get("user_id"))
    if not scope_id:
        return  # Shared by invitation between people, so it was in no graph.
    _forget_content(
        scope_type, scope_id, build_content_source_id(SOURCE_CONVERSATION, conversation["id"]),
        # A generated file's message id starts with the id of its conversation.
        child_prefix=build_content_source_id(
            SOURCE_GENERATED_FILE, f"{conversation.get('source_conversation_id') or conversation['id']}_",
        ),
        user_id=user_id,
    )


@_never_fails
def notify_conversation_text_removed(conversation_id, user_id):
    """A message of a person's own conversation was deleted or masked: read the conversation again now."""
    if not is_knowledge_graph_enabled_for_scope("personal", user_id):
        return
    scope_key = build_knowledge_graph_scope_key("personal", user_id)
    source_id = build_content_source_id(SOURCE_CONVERSATION, conversation_id)
    if any(job["source_id"] == source_id for job in list_source_jobs(scope_key)):
        queue_graph_job(
            scope_key, JOB_EXTRACT_SOURCE, source_type=SOURCE_CONVERSATION, source_id=source_id, requested_by=user_id,
        )


@_never_fails
def notify_memory_deleted(user_id, memory_id):
    """A person's memory was deleted."""
    _forget_content("personal", user_id, build_content_source_id(SOURCE_MEMORY, memory_id), user_id=user_id)


@_never_fails
def notify_sources_changed(scope_type, scope_id, user_id=None):
    """What a workspace's graph includes was changed: a kind of source, or a single item."""
    if is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        queue_source_scan(build_knowledge_graph_scope_key(scope_type, scope_id), requested_by=user_id)


def queue_source_scan(scope_key, requested_by=None):
    """Have the worker compare a workspace's content sources with what its graph holds."""
    return queue_graph_job(scope_key, JOB_SCAN_SOURCES, requested_by=requested_by)


__all__ = [
    "BUILD_DELAY_SECONDS", "GRAPH_DOCUMENT_EXTENSIONS", "GRAPH_METADATA_FIELDS",
    "GRAPH_STATUS_EXTRACTED", "GRAPH_STATUS_EXTRACTING", "GRAPH_STATUS_FAILED", "GRAPH_STATUS_IN_GRAPH",
    "GRAPH_STATUS_NOT_INCLUDED", "GRAPH_STATUS_QUEUED", "clear_document_graph_status",
    "get_document_container", "get_document_scope", "is_graph_document_type", "is_graph_tabular_type",
    "mark_document_not_held", "notify_conversation_deleted", "notify_conversation_text_removed",
    "notify_document_deleted", "notify_document_metadata_changed", "notify_document_ready",
    "notify_memory_deleted", "notify_scope_disabled", "notify_scope_enabled", "notify_sources_changed",
    "queue_document_extraction", "queue_graph_build", "queue_scope_backfill", "queue_source_scan",
    "request_graph_rebuild", "set_document_graph_status",
]
