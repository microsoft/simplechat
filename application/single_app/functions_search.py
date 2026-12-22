# functions_search.py

import hashlib
import json
import logging
from functions_appinsights import log_event
from document_source_selection import selection_scope_fields, source_union_filter
from functions_document_source_discovery import admit_document_source_selection
from public_chat_scope_state import aggregate_public_workspace_ids, current_public_chat_scope
from types import SimpleNamespace
from typing import List, Dict, Any
from search_scope_utils import (
    VALID_SEARCH_SCOPES as VALID_SEARCH_SCOPES,
    normalize_search_id_list,
    normalize_search_scope,
)
from content_screening.access import (
    PROVENANCE_FIELD,
    assert_document_available,
    assert_evidence_available,
    document_provenance,
    filter_available_results,
)
from config import *
from azure.search.documents.models import VectorizedQuery
from functions_content import *
from functions_embedding_compatibility import (
    REMOTE_OPTIONS,
    active_embedding_profile,
    embedding_query_slot,
    embedding_search_filter,
    read_embedding_settings,
    search_with_embedding_profile,
)
from functions_knowledge_graph_findings import STATUS_CACHED, STATUS_UNAVAILABLE, record_graph_search
from functions_settings import get_settings
from public_source_access import get_public_source_workspace_ids
from utils_cache import (
    generate_search_cache_key,
    get_cached_search_results,
    get_cache_settings,
    cache_search_results,
    DEBUG_ENABLED
)
from functions_debug import *
from functions_service_health import (
    SemanticSearchQuotaExceededError,
    clear_semantic_search_quota_warning,
    is_semantic_search_quota_error,
    record_semantic_search_quota_exceeded,
)

# Names other modules take from this one, through `from functions_search import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "SEARCH_DEFAULT_TOP_N",
    "SEARCH_MAX_TOP_N",
    "hybrid_search",
    "normalize_search_top_n",
]


logger = logging.getLogger(__name__)


def _query_log_context(query):
    """Return non-sensitive query metadata for search diagnostics."""
    query_text = str(query or "")
    query_hash = hashlib.sha256(query_text.encode("utf-8")).hexdigest()[:12] if query_text else ""
    return len(query_text), query_hash


SEARCH_DEFAULT_TOP_N = 12
SEARCH_MAX_TOP_N = 500
BASE_SEARCH_SELECT_FIELDS = [
    "id",
    "document_id",
    "chunk_text",
    "chunk_id",
    "file_name",
    "version",
    "chunk_sequence",
    "upload_date",
    "document_classification",
    "document_tags",
    "page_number",
    "author",
    "chunk_keywords",
    "title",
    "chunk_summary",
]
SEARCH_SELECT_FIELDS_BY_SCOPE = {
    "personal": BASE_SEARCH_SELECT_FIELDS + ["user_id"],
    "group": BASE_SEARCH_SELECT_FIELDS + ["group_id"],
    "public": BASE_SEARCH_SELECT_FIELDS + ["public_workspace_id"],
}


def normalize_search_top_n(top_n, default_top_n=SEARCH_DEFAULT_TOP_N, max_top_n=SEARCH_MAX_TOP_N):
    """Return a bounded integer top-N value for search-style operations."""
    try:
        normalized_top_n = int(top_n)
    except (TypeError, ValueError):
        return default_top_n

    if normalized_top_n < 1:
        return default_top_n

    return min(normalized_top_n, max_top_n)


def _resolve_public_workspace_ids_for_search(
    user_id,
    active_public_workspace_id=None,
    enforce_public_workspace_visibility=True,
):
    aggregate_ids = aggregate_public_workspace_ids(user_id)
    if aggregate_ids is not None:
        requested_ids = normalize_search_id_list(active_public_workspace_id)
        return [value for value in aggregate_ids if not requested_ids or value in requested_ids]
    requested_workspace_ids = normalize_search_id_list(active_public_workspace_id)
    if requested_workspace_ids and not enforce_public_workspace_visibility:
        return requested_workspace_ids

    visible_workspace_ids = normalize_search_id_list(
        get_public_source_workspace_ids(user_id) or []
    )
    if requested_workspace_ids:
        visible_workspace_id_set = set(visible_workspace_ids)
        return [
            workspace_id
            for workspace_id in requested_workspace_ids
            if workspace_id in visible_workspace_id_set
        ]
    return visible_workspace_ids


def _build_public_workspace_filter_clause(public_workspace_ids):
    if not public_workspace_ids:
        return None
    workspace_conditions = " or ".join([
        _build_odata_eq("public_workspace_id", workspace_id)
        for workspace_id in public_workspace_ids
    ])
    return f"({workspace_conditions})"


def _normalize_document_filter_mode(document_filter_mode):
    normalized_mode = str(document_filter_mode or "intersection").strip().lower()
    if normalized_mode in {"union", "or", "additive"}:
        return "union"
    return "intersection"


def _combine_odata_filters(*filter_clauses):
    normalized_clauses = [str(clause).strip() for clause in filter_clauses if str(clause or "").strip()]
    return " and ".join(normalized_clauses)


def _build_document_content_filter(doc_id_filter, tags_filter_clause, document_filter_mode="intersection"):
    if doc_id_filter and tags_filter_clause:
        if _normalize_document_filter_mode(document_filter_mode) == "union":
            return f"({doc_id_filter} or ({tags_filter_clause}))"
        return f"{doc_id_filter} and {tags_filter_clause}"
    return doc_id_filter or tags_filter_clause or ""


def get_search_select_fields(scope_name):
    return SEARCH_SELECT_FIELDS_BY_SCOPE.get(scope_name, SEARCH_SELECT_FIELDS_BY_SCOPE["personal"])


def get_search_result_scope(result_item):
    if result_item.get("public_workspace_id"):
        return "public"
    if result_item.get("group_id"):
        return "group"
    return "personal"


def get_search_result_scope_id(result_item):
    return (
        result_item.get("public_workspace_id")
        or result_item.get("group_id")
        or result_item.get("user_id")
    )


def normalize_scores(results: List[Dict[str, Any]], index_name: str = "unknown") -> List[Dict[str, Any]]:
    """
    Normalize search scores to [0, 1] range using min-max normalization.

    This ensures scores from different indexes (user, group, public) are comparable
    when merged together. Without normalization, scores from indexes with different
    document counts or characteristics may not be directly comparable.

    Args:
        results: List of search results with 'score' field
        index_name: Name of the index for debug logging

    Returns:
        Same results list with normalized scores (original score preserved)
    """
    if not results or len(results) == 0:
        debug_print(f"No results to normalize from {index_name}", "NORMALIZE")
        return results

    scores = [r['score'] for r in results]
    min_score = min(scores)
    max_score = max(scores)
    score_range = max_score - min_score if max_score > min_score else 1.0

    debug_print(
        f"Score distribution BEFORE normalization ({index_name})",
        "NORMALIZE",
        index=index_name,
        count=len(results),
        min=f"{min_score:.4f}",
        max=f"{max_score:.4f}",
        range=f"{score_range:.4f}"
    )

    # Apply min-max normalization
    for r in results:
        original_score = r['score']
        normalized_score = (original_score - min_score) / score_range if score_range > 0 else 0.5

        # Store both scores for transparency
        r['original_score'] = original_score
        r['original_index'] = index_name
        r['score'] = normalized_score

    # Log normalized distribution
    normalized_scores = [r['score'] for r in results]
    debug_print(
        f"Score distribution AFTER normalization ({index_name})",
        "NORMALIZE",
        index=index_name,
        count=len(results),
        min=f"{min(normalized_scores):.4f}",
        max=f"{max(normalized_scores):.4f}"
    )

    return results

def build_tags_filter(tags_filter):
    """
    Build OData filter clause for tags.
    tags_filter: List of tag names (already normalized)
    Returns: String like "document_tags/any(t: t eq 'tag1') and ..." or empty string

    Tags are validated to contain only [a-z0-9_-] characters before
    being interpolated into the OData expression.
    """
    if not tags_filter or not isinstance(tags_filter, list) or len(tags_filter) == 0:
        return ""

    from functions_document_tag_filters import sanitize_tags_for_filter
    safe_tags = sanitize_tags_for_filter(tags_filter)

    if not safe_tags:
        return ""

    tag_conditions = [f"document_tags/any(t: t eq '{tag}')" for tag in safe_tags]
    return " and ".join(tag_conditions)


def _escape_odata_literal(value: Any) -> str:
    """Escape a value for safe inclusion inside an OData single-quoted literal."""
    return str(value or "").replace("'", "''")


def _build_odata_eq(field_name: str, value: Any) -> str:
    """Build a simple equality clause with an escaped OData literal."""
    return f"{field_name} eq '{_escape_odata_literal(value)}'"


def _build_odata_any_eq(collection_field: str, iterator_name: str, value: Any) -> str:
    """Build an OData any(...) equality clause with an escaped literal."""
    escaped_value = _escape_odata_literal(value)
    return f"{collection_field}/any({iterator_name}: {iterator_name} eq '{escaped_value}')"


DOCUMENT_QUERY_CANDIDATE_WINDOW = 1000


def iter_document_query_search_pages(
    query, user_id, *, scope_type, scope_id, mode="keyword",
    enable_file_sharing=True, exclude_document_ids=(), check=None,
):
    """Read protected Search pages without changing ordinary chat ranking or caps.

    Keyword queries have no top/chunk ceiling. Hybrid calls expose one provider
    candidate window; callers backfill distinct documents with explicit exclusions.
    Every yielded hit is still a candidate requiring current source authorization
    and active-representation screening.
    """
    if not user_id or not scope_id or scope_type not in {"personal", "group", "public"}:
        raise ValueError("A document query requires an explicit authorized workspace.")
    if mode not in {"keyword", "hybrid"} or not isinstance(query, str) or not query.strip():
        raise ValueError("A document query requires supported content matching.")
    if scope_type == "personal":
        if scope_id != user_id:
            raise PermissionError("Personal queries must use the current user.")
        scope_filter = (
            f"({_build_odata_eq('user_id', user_id)} or "
            f"{_build_odata_any_eq('shared_user_ids', 'u', f'{user_id},approved')})"
            if enable_file_sharing else _build_odata_eq("user_id", user_id)
        )
    elif scope_type == "group":
        scope_filter = (
            f"({_build_odata_eq('group_id', scope_id)} or "
            f"{_build_odata_any_eq('shared_group_ids', 'g', f'{scope_id},approved')})"
        )
    else:
        scope_filter = _build_public_workspace_filter_clause([scope_id])

    exclusions = tuple(dict.fromkeys(exclude_document_ids))
    exclusion_filter = ""
    if exclusions:
        delimiter = next(
            (value for value in ("|", ",", "\u241e") if all(value not in item for item in exclusions)),
            None,
        )
        if delimiter is None:
            exclusion_filter = f"not ({' or '.join(_build_odata_eq('document_id', item) for item in exclusions)})"
        else:
            values = _escape_odata_literal(delimiter.join(exclusions))
            exclusion_filter = f"not search.in(document_id, '{values}', '{delimiter}')"

    if check is not None:
        check()
    embedding_settings = read_embedding_settings()
    profile = active_embedding_profile(embedding_settings)
    client = CLIENTS[{
        "personal": "search_client_user",
        "group": "search_client_group",
        "public": "search_client_public",
    }[scope_type]]
    arguments = {
        **REMOTE_OPTIONS,
        "search_text": query,
        "search_fields": ["chunk_text"],
        "select": get_search_select_fields(scope_type),
        "filter": _combine_odata_filters(
            scope_filter, exclusion_filter,
            embedding_search_filter(client, profile, embedding_settings),
        ),
    }
    if mode == "hybrid":
        embedding = generate_embedding(query, purpose="query", profile=profile)
        if isinstance(embedding, tuple):
            embedding = embedding[0]
        if embedding is None:
            raise RuntimeError("The document query embedding is unavailable.")
        arguments.update({
            "top": DOCUMENT_QUERY_CANDIDATE_WINDOW,
            "vector_queries": [VectorizedQuery(
                vector=embedding, k_nearest_neighbors=DOCUMENT_QUERY_CANDIDATE_WINDOW,
                fields="embedding",
            )],
            "query_type": "semantic",
            "semantic_error_mode": "fail",
            "semantic_configuration_name": {
                "personal": "nexus-user-index-semantic-configuration",
                "group": "nexus-group-index-semantic-configuration",
                "public": "nexus-public-index-semantic-configuration",
            }[scope_type],
        })
    else:
        arguments["query_type"] = "simple"

    try:
        if check is not None:
            check()
        pages = iter(client.search(**arguments).by_page())
        while True:
            if check is not None:
                check()
            with embedding_query_slot(profile.profile_id):
                page = next(pages, None)
                if page is None:
                    if getattr(pages, "continuation_token", None):
                        raise RuntimeError("The document query continuation is incomplete.")
                    return
                rows = list(page)
            if not all(isinstance(row, dict) and row.get("document_id") for row in rows):
                raise RuntimeError("The document query returned invalid candidates.")
            yield rows
    except Exception as error:
        if is_semantic_search_quota_error(error):
            raise SemanticSearchQuotaExceededError() from error
        raise


def _resolve_search_scope(
    user_id, *, document_id=None, document_ids=None, doc_scope="all", active_group_id=None,
    active_group_ids=None, active_public_workspace_id=None, tags_filter=None,
    document_filter_mode="intersection", enforce_public_workspace_visibility=True,
    document_source_selection=None, document_source_conversation_id=None,
):
    """Work out the workspaces and restrictions of one search, or None when it has no workspace."""
    admitted_sources = None
    if document_source_selection is not None:
        _, admitted_sources = admit_document_source_selection(
            document_source_selection, user_id, conversation_id=document_source_conversation_id,
        )
        projection = selection_scope_fields(admitted_sources)
        doc_scope = projection["doc_scope"]
        active_group_ids = projection["active_group_ids"]
        active_group_id = None
        active_public_workspace_id = projection["active_public_workspace_ids"]
        enforce_public_workspace_visibility = False
        document_id, document_ids, tags_filter = None, [], None
    doc_scope = normalize_search_scope(doc_scope)
    if current_public_chat_scope(user_id):
        doc_scope = "public"
        if not aggregate_public_workspace_ids(user_id):
            return None
    document_ids = normalize_search_id_list(document_ids)
    document_filter_mode = _normalize_document_filter_mode(document_filter_mode)

    # Backwards compat: wrap single group ID into list
    if not active_group_ids and active_group_id:
        active_group_ids = [active_group_id]
    active_public_workspace_ids = _resolve_public_workspace_ids_for_search(
        user_id,
        active_public_workspace_id=active_public_workspace_id,
        enforce_public_workspace_visibility=enforce_public_workspace_visibility,
    )

    # Resolve document_ids from single document_id for backwards compat
    if document_ids and len(document_ids) > 0:
        # Use the list; also set document_id to first for any legacy code paths
        document_id = document_ids[0] if not document_id else document_id
    elif document_id:
        document_ids = [document_id]

    selected_sources = []
    for selected_document_id in document_ids:
        selected_document = assert_document_available(selected_document_id, user_id=user_id, purpose="selection")
        selected_sources.append({PROVENANCE_FIELD: document_provenance(selected_document)})

    scope_requests = []
    if doc_scope in ("all", "personal"):
        scope_requests.append(("personal", user_id, {"user_id": user_id}, {}))
    if doc_scope in ("all", "group"):
        scope_requests.extend(
            ("group", group_id, {"group_ids": [group_id]}, {"group_id": group_id})
            for group_id in active_group_ids or []
        )
    if doc_scope in ("all", "public"):
        scope_requests.extend(
            ("public", workspace_id, {"public_workspace_ids": [workspace_id]}, {"public_workspace_id": workspace_id})
            for workspace_id in active_public_workspace_ids
        )
    return SimpleNamespace(
        doc_scope=doc_scope, document_id=document_id, document_ids=document_ids, tags_filter=tags_filter,
        document_filter_mode=document_filter_mode, group_ids=active_group_ids,
        public_workspace_ids=active_public_workspace_ids, admitted_sources=admitted_sources,
        selected_sources=selected_sources, requests=scope_requests,
    )


def _build_document_ids_filter(document_ids):
    if not document_ids:
        return None
    if len(document_ids) == 1:
        return _build_odata_eq("document_id", document_ids[0])
    conditions = " or ".join([_build_odata_eq("document_id", did) for did in document_ids])
    return f"({conditions})"


def _build_user_access_filter(user_id, enable_file_sharing):
    return (
        f"({_build_odata_eq('user_id', user_id)} or {_build_odata_any_eq('shared_user_ids', 'u', f'{user_id},approved')})"
        if enable_file_sharing else
        _build_odata_eq('user_id', user_id)
    )


def _build_group_access_filter(group_ids):
    if not group_ids:
        return None
    group_conditions = " or ".join([_build_odata_eq("group_id", gid) for gid in group_ids])
    shared_conditions = " or ".join([
        _build_odata_any_eq("shared_group_ids", "g", f"{gid},approved")
        for gid in group_ids
    ])
    return f"({group_conditions} or {shared_conditions})"


CHUNK_READ_BATCH = 100


def _build_odata_in(field_name, values):
    delimiter = next(mark for mark in (",", "|", ";", "~") if not any(mark in value for value in values))
    return f"search.in({field_name}, '{_escape_odata_literal(delimiter.join(values))}', '{delimiter}')"


def _chunk_reader(user_id, scope, enable_file_sharing=True):
    """Return a reader of known chunks under exactly the filters a search of ``scope`` applies.

    ``read(scope_type, scope_id, references)`` takes ``(document_id, chunk row id)`` pairs, or
    ``(document_id, None)`` for a document's first chunk, and returns ``{reference: row}`` for
    those the user may read.
    """
    content_filter = _build_document_content_filter(
        _build_document_ids_filter(scope.document_ids), build_tags_filter(scope.tags_filter),
        document_filter_mode=scope.document_filter_mode,
    )
    # A union filter is an "or", which needs its own group beside the filters below.
    content_filter = f"({content_filter})" if content_filter else ""

    def read(scope_type, scope_id, references):
        selection_filter = (
            source_union_filter(scope.admitted_sources, scope_type) if scope.admitted_sources is not None else None
        )
        if selection_filter == "false":
            return {}
        access_filter = {
            "personal": lambda: _build_user_access_filter(user_id, enable_file_sharing),
            "group": lambda: _build_group_access_filter([scope_id]),
            "public": lambda: _build_public_workspace_filter_clause([scope_id]),
        }[scope_type]()
        client = CLIENTS[{
            "personal": "search_client_user", "group": "search_client_group", "public": "search_client_public",
        }[scope_type]]

        def fetch(identity_filter, limit):
            rows = client.search(
                search_text="*", top=limit, select=get_search_select_fields(scope_type),
                filter=_combine_odata_filters(access_filter, content_filter, selection_filter, identity_filter),
                **REMOTE_OPTIONS,
            )
            return extract_search_results(rows, limit)

        chunk_ids = list(dict.fromkeys(chunk_id for _document_id, chunk_id in references if chunk_id))
        first_of = list(dict.fromkeys(document_id for document_id, chunk_id in references if not chunk_id))
        rows = []
        for start in range(0, len(chunk_ids), CHUNK_READ_BATCH):
            batch = chunk_ids[start:start + CHUNK_READ_BATCH]
            rows.extend(fetch(_build_odata_in("id", batch), len(batch)))
        for start in range(0, len(first_of), CHUNK_READ_BATCH):
            batch = first_of[start:start + CHUNK_READ_BATCH]
            # Chunk numbering starts at 0 or 1, depending on the file type.
            rows.extend(fetch(
                f"{_build_odata_in('document_id', batch)} and chunk_sequence le 1", 2 * len(batch),
            ))
        rows = filter_available_results(rows, user_id=user_id)
        by_chunk = {(row["document_id"], row["id"]): row for row in rows}
        first = {}
        for row in sorted(rows, key=lambda item: item["chunk_sequence"] or 0):
            first.setdefault((row["document_id"], None), row)
        # The pair must match: a reused chunk id of another document is not the cited chunk.
        return {
            reference: row for reference in references
            if (row := (by_chunk if reference[1] else first).get(reference)) is not None
        }

    return read


def open_workspace_chunk_reader(user_id, *, enable_file_sharing=True, **scope_arguments):
    """The workspaces a search with these arguments covers, and a reader of their chunks.

    ``scope_arguments`` are those of ``hybrid_search``. Returns ``([(scope_type, scope_id)], read)``.
    """
    scope = _resolve_search_scope(user_id, **scope_arguments)
    if scope is None:
        return [], lambda scope_type, scope_id, references: {}
    return [request[:2] for request in scope.requests], _chunk_reader(user_id, scope, enable_file_sharing)


def _published_graphs(scope_requests):
    """The published graph of each searched workspace, and whether every one could be looked up."""
    settings = get_settings()
    graph_keys, complete = {}, True
    if not isinstance(settings, dict) or not settings.get("enable_knowledge_graph"):
        return graph_keys, complete
    # The graph's storage modules load only where the feature is on.
    from functions_knowledge_graph_retrieval import published_graph_key_for_scope

    for scope_type, scope_id, *_arguments in scope_requests:
        try:
            graph_key = published_graph_key_for_scope(scope_type, scope_id, settings)
        except Exception as error:
            complete = False
            record_graph_search(scope_type, scope_id, None, STATUS_UNAVAILABLE, stage="graph_lookup", error=error)
            continue
        if graph_key:
            graph_keys[(scope_type, scope_id)] = graph_key
    return graph_keys, complete


def hybrid_search(query, user_id, document_id=None, document_ids=None, top_n=12, doc_scope="all", active_group_id=None, active_group_ids=None, active_public_workspace_id=None, enable_file_sharing=True, tags_filter=None, document_filter_mode="intersection", enforce_public_workspace_visibility=True, document_source_selection=None, document_source_conversation_id=None):
    """
    Hybrid search that queries the user doc index, group doc index, or public doc index
    depending on doc type.
    If document_id is None, we just search the user index for the user's docs
    OR you could unify that logic further (maybe search both).
    enable_file_sharing: If False, do not include shared_user_ids in filters.
    tags_filter: Optional list of tag names to filter documents by (AND logic - all tags must match)
    document_ids: Optional list of document IDs to filter by (OR logic - any document matches)
    document_filter_mode: "intersection" keeps document IDs and tags conjunctive; "union" makes them additive
    active_group_ids: Optional list of group IDs for multi-group search (OR logic)
    enforce_public_workspace_visibility: If False, requested public workspace IDs bypass the user's directory-visible preference.

    This function uses document-set-aware caching to ensure consistent results
    across identical queries against the same document set.
    """

    top_n = normalize_search_top_n(top_n)
    scope = _resolve_search_scope(
        user_id, document_id=document_id, document_ids=document_ids, doc_scope=doc_scope,
        active_group_id=active_group_id, active_group_ids=active_group_ids,
        active_public_workspace_id=active_public_workspace_id, tags_filter=tags_filter,
        document_filter_mode=document_filter_mode,
        enforce_public_workspace_visibility=enforce_public_workspace_visibility,
        document_source_selection=document_source_selection,
        document_source_conversation_id=document_source_conversation_id,
    )
    if scope is None:
        return []
    doc_scope, document_id, document_ids = scope.doc_scope, scope.document_id, scope.document_ids
    tags_filter, document_filter_mode = scope.tags_filter, scope.document_filter_mode
    active_group_ids, active_public_workspace_ids = scope.group_ids, scope.public_workspace_ids
    admitted_sources, selected_sources = scope.admitted_sources, scope.selected_sources
    scope_requests = scope.requests

    # DAI and document owners require initialized clients, so bind them at search execution.
    from functions_document_access_index import (
        document_access_normalization_is_cached,
        get_document_access_normalization_context,
        query_document_access_index_fingerprint,
        remember_document_access_normalization,
    )

    doc_id_filter = _build_document_ids_filter(document_ids)
    graph_keys, graphs_complete = _published_graphs(scope_requests)

    embedding_settings = read_embedding_settings()
    embedding_profile = active_embedding_profile(embedding_settings)
    # Profile identity prevents old-model retrieval results from surviving a model change.
    cache_enabled, _cache_ttl = get_cache_settings()
    cache_key = None
    if cache_enabled:
        scope_fingerprints = {}
        for source_scope, scope_id, scope_arguments, _normalization_arguments in scope_requests:
            fingerprint_result = query_document_access_index_fingerprint(source_scope, **scope_arguments)
            if fingerprint_result.get("success"):
                scope_fingerprints[f"{source_scope}:{scope_id}"] = fingerprint_result["fingerprint"]
        cache_key = generate_search_cache_key(
            query=query,
            user_id=user_id,
            document_id=document_id,
            document_ids=document_ids,
            doc_scope=doc_scope,
            active_group_ids=active_group_ids,
            active_public_workspace_id=active_public_workspace_ids,
            top_n=top_n,
            enable_file_sharing=enable_file_sharing,
            tags_filter=tags_filter,
            document_filter_mode=document_filter_mode,
            embedding_profile_id=embedding_profile.profile_id,
            scope_fingerprints=scope_fingerprints,
        )
    if cache_key is not None and admitted_sources is not None:
        identity = json.dumps(sorted(
            (json.dumps(source, sort_keys=True) for source in admitted_sources),
        ), sort_keys=True)
        cache_key = hashlib.sha256(f"{cache_key}:{user_id}:{identity}".encode("utf-8")).hexdigest()
    if not graphs_complete:
        # Results found without a graph that exists are neither reused nor kept.
        cache_key = None
    elif cache_key is not None and graph_keys:
        # A new published version, or turning the graph off, must not return older evidence.
        versions = "|".join(sorted(graph_keys.values()))
        cache_key = hashlib.sha256(f"{cache_key}:graph:{versions}".encode("utf-8")).hexdigest()

    # Check cache first (pass scope parameters for correct partition key)
    cached_results = None
    if cache_key is not None:
        with embedding_query_slot(embedding_profile.profile_id):
            cached_results = get_cached_search_results(
                cache_key,
                user_id,
                doc_scope,
                active_group_ids=active_group_ids,
                active_public_workspace_id=active_public_workspace_ids
            )
    if cached_results is not None:
        query_length, query_hash = _query_log_context(query)
        debug_print(
            "Returning CACHED search results",
            "SEARCH",
            query_length=query_length,
            query_hash=query_hash,
            scope=doc_scope,
            result_count=len(cached_results)
        )
        logger.info("Returning cached search results for query hash %s", query_hash)
        available_cached_results = filter_available_results(cached_results, user_id=user_id, cached=True)
        assert_evidence_available(selected_sources, user_id=user_id)
        if len(available_cached_results) == len(cached_results):
            for (graph_scope, graph_scope_id), graph_key in graph_keys.items():
                record_graph_search(graph_scope, graph_scope_id, graph_key, STATUS_CACHED)
            return available_cached_results

    from functions_document_revisions import normalize_document_revision_families

    for source_scope, _scope_id, scope_arguments, normalization_arguments in scope_requests:
        try:
            normalization_context = get_document_access_normalization_context(source_scope, **scope_arguments)
            if document_access_normalization_is_cached(normalization_context):
                continue
            changed = normalize_document_revision_families(user_id=user_id, **normalization_arguments)
            if changed:
                # Repair can change visibility and invalidate the key sampled before it.
                cache_key = None
            else:
                remembered = remember_document_access_normalization(normalization_context)
                if normalization_context is not None and not remembered:
                    cache_key = None
        except Exception as normalization_error:
            cache_key = None
            log_event(
                '[DOCUMENT_ACCESS_INDEX] Search revision normalization failed; result caching bypassed.',
                extra={'source_scope': source_scope, 'exception_type': type(normalization_error).__name__},
                level=logging.WARNING, exceptionTraceback=True,
            )

    # Cache miss - proceed with search
    query_length, query_hash = _query_log_context(query)
    debug_print(
        "Cache MISS - Executing Azure AI Search",
        "SEARCH",
        query_length=query_length,
        query_hash=query_hash,
        scope=doc_scope,
        top_n=top_n
    )
    logger.info("Cache miss - executing search for query hash %s", query_hash)

    # Unpack tuple from generate_embedding (returns embedding, token_usage)
    result = generate_embedding(query, purpose="query", profile=embedding_profile)
    if result is None:
        assert_evidence_available(selected_sources, user_id=user_id)
        return None

    # Handle both tuple (new) and single value (backward compatibility)
    if isinstance(result, tuple):
        query_embedding, _ = result  # Ignore token_usage for search
    else:
        query_embedding = result

    if query_embedding is None:
        assert_evidence_available(selected_sources, user_id=user_id)
        return None

    search_client_user = CLIENTS['search_client_user']
    search_client_group = CLIENTS['search_client_group']
    search_client_public = CLIENTS['search_client_public']

    vector_query = VectorizedQuery(
        vector=query_embedding,
        k_nearest_neighbors=top_n,
        fields="embedding"
    )

    # Build document/tag content filter. Default behavior remains intersection;
    # Assigned Knowledge passes union so explicit documents add to tag matches.
    tags_filter_clause = build_tags_filter(tags_filter)
    content_filter = _build_document_content_filter(
        doc_id_filter,
        tags_filter_clause,
        document_filter_mode=document_filter_mode,
    )

    user_access_filter = _build_user_access_filter(user_id, enable_file_sharing)
    group_access_filter = _build_group_access_filter(active_group_ids)
    public_workspace_filter = _build_public_workspace_filter_clause(active_public_workspace_ids)

    def _run_scoped_index_queries(*, use_semantic_ranker=True):
        def _search_index(client, scope_filter_clause, scope_name, semantic_config_name):
            selection_filter = source_union_filter(admitted_sources, scope_name) if admitted_sources is not None else None
            if selection_filter == "false":
                return []
            combined_filter = _combine_odata_filters(
                scope_filter_clause, content_filter, selection_filter,
                embedding_search_filter(client, embedding_profile, embedding_settings),
            )
            search_kwargs = {
                "top": top_n,
                "search_text": query,
                "vector_queries": [vector_query],
                "filter": combined_filter,
                "select": get_search_select_fields(scope_name),
            }
            if use_semantic_ranker:
                search_kwargs.update({
                    "query_type": "semantic",
                    "semantic_configuration_name": semantic_config_name,
                    "query_caption": "extractive",
                    "query_answer": "extractive",
                })
            else:
                search_kwargs["query_type"] = "simple"
            return search_with_embedding_profile(
                client, embedding_profile, **search_kwargs
            )

        if doc_scope == "all":
            user_results = _search_index(
                search_client_user,
                user_access_filter,
                "personal",
                "nexus-user-index-semantic-configuration",
            )
            if group_access_filter:
                group_results = _search_index(
                    search_client_group,
                    group_access_filter,
                    "group",
                    "nexus-group-index-semantic-configuration",
                )
            else:
                group_results = []

            if public_workspace_filter:
                public_results = _search_index(
                    search_client_public,
                    public_workspace_filter,
                    "public",
                    "nexus-public-index-semantic-configuration",
                )
            else:
                public_results = []

            user_results_final = extract_search_results(user_results, top_n)
            group_results_final = extract_search_results(group_results, top_n)
            public_results_final = extract_search_results(public_results, top_n)

            debug_print(
                "Extracted raw results from indexes",
                "SEARCH",
                user_count=len(user_results_final),
                group_count=len(group_results_final),
                public_count=len(public_results_final)
            )

            user_results_normalized = normalize_scores(user_results_final, "user_index")
            group_results_normalized = normalize_scores(group_results_final, "group_index")
            public_results_normalized = normalize_scores(public_results_final, "public_index")

            merged_results = user_results_normalized + group_results_normalized + public_results_normalized
            debug_print(
                "Merged results from all indexes",
                "SEARCH",
                total_count=len(merged_results)
            )
            return merged_results

        if doc_scope == "personal":
            user_results = _search_index(
                search_client_user,
                user_access_filter,
                "personal",
                "nexus-user-index-semantic-configuration",
            )
            return extract_search_results(user_results, top_n)

        if doc_scope == "group":
            if not group_access_filter:
                return []
            group_results = _search_index(
                search_client_group,
                group_access_filter,
                "group",
                "nexus-group-index-semantic-configuration",
            )
            return extract_search_results(group_results, top_n)

        if doc_scope == "public":
            if not public_workspace_filter:
                return []
            public_results = _search_index(
                search_client_public,
                public_workspace_filter,
                "public",
                "nexus-public-index-semantic-configuration",
            )
            return extract_search_results(public_results, top_n)

        return []

    semantic_fallback_used = False
    try:
        results = _run_scoped_index_queries(use_semantic_ranker=True)
    except Exception as search_error:
        if is_semantic_search_quota_error(search_error):
            record_semantic_search_quota_exceeded(search_error, source="hybrid_search")
            try:
                results = _run_scoped_index_queries(use_semantic_ranker=False)
                semantic_fallback_used = True
            except Exception:
                raise SemanticSearchQuotaExceededError() from search_error
        else:
            raise

    results = filter_available_results(results, user_id=user_id)

    # Log pre-sort statistics
    if results:
        scores = [r['score'] for r in results]
        debug_print(
            "Results BEFORE final sorting",
            "SORT",
            total_results=len(results),
            min_score=f"{min(scores):.4f}",
            max_score=f"{max(scores):.4f}",
            avg_score=f"{sum(scores)/len(scores):.4f}"
        )

        # Show top 5 results before sorting (for debugging)
        if DEBUG_ENABLED and len(results) > 0:
            import os
            if os.environ.get('DEBUG_SEARCH_CACHE', '0') == '1':
                for i, r in enumerate(results[:5]):
                    debug_print(
                        f"Pre-sort #{i+1}",
                        "SORT",
                        file=r['file_name'][:30],
                        score=f"{r['score']:.4f}",
                        original_score=f"{r.get('original_score', r['score']):.4f}",
                        index=r.get('original_index', 'N/A'),
                        chunk=r['chunk_sequence']
                    )

    # Sort with deterministic tie-breaking to ensure consistent ordering
    # Primary: score (descending)
    # Secondary: file_name (ascending) - ensures consistent order when scores are equal
    # Tertiary: chunk_sequence (ascending) - final tie-breaker for same file
    results = sorted(
        results,
        key=lambda x: (
            -x['score'],           # Negative for descending order
            x['file_name'],        # Alphabetical for tie-breaking
            x['chunk_sequence']    # Chunk order for same file
        )
    )[:top_n]

    # Log post-sort results
    debug_print(
        f"Results AFTER sorting (top {top_n})",
        "SORT",
        final_count=len(results)
    )

    # Show top results after sorting
    if DEBUG_ENABLED and len(results) > 0:
        import os
        if os.environ.get('DEBUG_SEARCH_CACHE', '0') == '1':
            for i, r in enumerate(results[:5]):
                debug_print(
                    f"Final #{i+1}",
                    "SORT",
                    file=r['file_name'][:30],
                    score=f"{r['score']:.4f}",
                    original_score=f"{r.get('original_score', r['score']):.4f}",
                    index=r.get('original_index', 'N/A'),
                    chunk=r['chunk_sequence']
                )

    if graph_keys:
        from functions_knowledge_graph_retrieval import add_graph_evidence

        results, graphs_complete = add_graph_evidence(
            results, query=query, query_vector=query_embedding, graph_keys=graph_keys,
            read_chunks=_chunk_reader(user_id, scope, enable_file_sharing), top_n=top_n,
        )
        if not graphs_complete:
            cache_key = None

    # Cache the results before returning (pass scope parameters for correct partition key)
    if cache_key is not None:
        cache_search_results(
            cache_key,
            results,
            user_id,
            doc_scope,
            active_group_ids=active_group_ids,
            active_public_workspace_id=active_public_workspace_ids
        )

    debug_print(
        "Search complete - returning results",
        "SEARCH",
        query=query[:40],
        final_result_count=len(results)
    )
    if not semantic_fallback_used:
        clear_semantic_search_quota_warning(source="hybrid_search")

    results = filter_available_results(results, user_id=user_id, cached=True)
    assert_evidence_available(selected_sources, user_id=user_id)
    return results

def extract_search_results(paged_results, top_n):
    extracted = []
    for i, r in enumerate(paged_results):
        if i >= top_n:
            break
        result_scope = get_search_result_scope(r)
        extracted.append({
            "id": r["id"],
            "document_id": r.get("document_id"),
            "chunk_text": r["chunk_text"],
            "chunk_id": r["chunk_id"],
            "file_name": r["file_name"],
            "user_id": r.get("user_id"),
            "group_id": r.get("group_id"),
            "public_workspace_id": r.get("public_workspace_id"),
            "scope": result_scope,
            "scope_id": get_search_result_scope_id(r),
            "version": r["version"],
            "chunk_sequence": r["chunk_sequence"],
            "upload_date": r["upload_date"],
            "document_classification": r["document_classification"],
            "document_tags": r.get("document_tags", []),
            "page_number": r["page_number"],
            "author": r["author"],
            "chunk_keywords": r["chunk_keywords"],
            "title": r["title"],
            "chunk_summary": r["chunk_summary"],
            "score": r["@search.score"]
        })
    return extracted
