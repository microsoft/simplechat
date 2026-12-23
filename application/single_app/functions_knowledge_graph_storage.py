# functions_knowledge_graph_storage.py
"""How much a workspace's knowledge graph stores, and what state it is in, for Control Center.

The figure is cached with the other storage figures, as ``knowledge_graph_size`` in the
``document_metrics`` of a user, group or public workspace record, by the same refresh. The parts
it is made of and the graph's status are cached next to it, as ``knowledge_graph``.
"""

import logging

from functions_appinsights import log_event
from functions_embedding_profile import EMBEDDING_VECTOR_PROFILE_KEY
from functions_knowledge_graph_files import get_knowledge_graph_files
from functions_knowledge_graph_settings import is_knowledge_graph_enabled_for_scope
from functions_knowledge_graph_store import (
    build_knowledge_graph_scope_key,
    get_workspace_graph_summary,
    measure_workspace_graph_storage,
)


# Azure AI Search reports no size per workspace, so the share of the index is estimated, as the
# document indexes are from their pages: the vector, and an allowance for the text and keys.
VECTOR_VALUE_BYTES = 4
INDEX_ENTRY_TEXT_BYTES = 1024
DEFAULT_EMBEDDING_DIMENSIONS = 1536


def _index_entry_bytes(settings):
    dimensions = (settings.get(EMBEDDING_VECTOR_PROFILE_KEY) or {}).get("dimensions") or DEFAULT_EMBEDDING_DIMENSIONS
    return dimensions * VECTOR_VALUE_BYTES + INDEX_ENTRY_TEXT_BYTES


def measure_knowledge_graph(scope_type, scope_id, settings):
    """Measure one workspace's graph. A read that fails is raised, never counted as zero."""
    scope_key = build_knowledge_graph_scope_key(scope_type, scope_id)
    measured = measure_workspace_graph_storage(scope_key)
    blob_size = 0
    if measured["cosmos_bytes"]:
        files = get_knowledge_graph_files(settings)
        blob_size = files.measure_bytes(scope_key) if files else 0
    search_index_size = measured["indexed_entity_count"] * _index_entry_bytes(settings)
    return {
        "enabled": is_knowledge_graph_enabled_for_scope(scope_type, scope_id, settings),
        **measured["summary"],
        "cosmos_size": measured["cosmos_bytes"],
        "blob_size": blob_size,
        "search_index_size": search_index_size,
        "total_size": measured["cosmos_bytes"] + blob_size + search_index_size,
    }


def refresh_knowledge_graph_metrics(activity, scope_type, scope_id, cached_metrics, settings):
    """Put fresh graph figures into ``activity``, or the cached ones when they cannot be read."""
    try:
        graph = measure_knowledge_graph(scope_type, scope_id, settings or {})
    except Exception as error:
        # Any failure here must leave the other storage figures of the refresh intact.
        log_event(
            "[KNOWLEDGE_GRAPH] Graph storage could not be measured. The last figures are kept.",
            extra={"scope_type": scope_type, "error_type": type(error).__name__},
            level=logging.WARNING,
        )
        apply_cached_knowledge_graph_metrics(activity, cached_metrics)
        return
    activity["document_metrics"]["knowledge_graph_size"] = graph["total_size"]
    activity["knowledge_graph"] = graph


def apply_cached_knowledge_graph_metrics(activity, cached_metrics):
    """Put the cached graph figures into ``activity``; a record without any gets 0 and None."""
    cached = cached_metrics if isinstance(cached_metrics, dict) else {}
    sizes = cached.get("document_metrics") or {}
    activity["document_metrics"]["knowledge_graph_size"] = sizes.get("knowledge_graph_size", 0)
    activity["knowledge_graph"] = cached.get("knowledge_graph")


def read_knowledge_graph_overview(scope_type, scope_id, cached_metrics, settings):
    """Return a workspace's current graph status with the cached storage figures, for its details page.

    ``status`` is ``unavailable`` when the current state cannot be read.
    """
    cached = (cached_metrics if isinstance(cached_metrics, dict) else {}).get("knowledge_graph") or {}
    sizes = {name: cached.get(name) for name in ("total_size", "cosmos_size", "blob_size", "search_index_size")}
    try:
        return {
            "enabled": is_knowledge_graph_enabled_for_scope(scope_type, scope_id, settings),
            **get_workspace_graph_summary(build_knowledge_graph_scope_key(scope_type, scope_id)),
            **sizes,
        }
    except Exception as error:
        log_event(
            "[KNOWLEDGE_GRAPH] Graph status could not be read for Control Center.",
            extra={"scope_type": scope_type, "error_type": type(error).__name__},
            level=logging.WARNING,
        )
        return {
            "enabled": None, "status": "unavailable", "published_version": None, "published_at": None,
            "building_version": None, "build": None, **sizes,
        }
