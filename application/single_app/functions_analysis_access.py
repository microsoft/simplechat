# functions_analysis_access.py
"""Source checks for Analyze inputs.

Only reading a document as an input checks it. A saved or generated result takes its access
from the conversation, workflow or run that holds it, and keeps its sources as provenance.
The saved source identities, and the error raised when an analysis can't be used, live in
``functions_analysis_source_contract``; this module passes them on.
"""

from collections import defaultdict

from content_screening.access import raise_source_authority_error, strict_source_authority_enabled
from content_screening.contracts import SourceAuthorityUnverifiedError

from functions_analysis_source_contract import (
    ANALYSIS_SOURCE_ACCESS_VERSION,
    ANALYSIS_UNAVAILABLE_SOURCE,
    ANALYSIS_UNAVAILABLE_CONTAINER,
    ANALYSIS_UNAVAILABLE_SAVED_RESULT,
    ANALYSIS_SOURCE_UNAVAILABLE_CODES,
    ANALYSIS_CONTAINER_UNAVAILABLE_CODES,
    ANALYSIS_SAVED_RESULT_UNAVAILABLE_CODES,
    ANALYSIS_UNAVAILABLE_MESSAGES,
    analysis_unavailable_family,
    AnalysisResultUnavailable,
    analysis_source_snapshot,
    build_analysis_access,
)
from functions_mixed_source_orchestration import (
    AUTHORIZATION_STATUS_AUTHORIZED,
    SOURCE_MANIFEST_MAX_SOURCES,
    compare_reauthorized_source_manifests,
    resolve_authorized_source_manifest,
)


__all__ = [
    "ANALYSIS_CONTAINER_UNAVAILABLE_CODES",
    "ANALYSIS_SAVED_RESULT_UNAVAILABLE_CODES",
    "ANALYSIS_SOURCE_ACCESS_VERSION",
    "ANALYSIS_SOURCE_UNAVAILABLE_CODES",
    "ANALYSIS_UNAVAILABLE_CONTAINER",
    "ANALYSIS_UNAVAILABLE_MESSAGES",
    "ANALYSIS_UNAVAILABLE_SAVED_RESULT",
    "ANALYSIS_UNAVAILABLE_SOURCE",
    "AnalysisResultUnavailable",
    "analysis_source_snapshot",
    "analysis_unavailable_family",
    "authorize_analysis_sources",
    "build_analysis_access",
    "resolve_analysis_source_manifest",
]


def resolve_analysis_source_manifest(document_ids, user_id, *, resolver=None, **context):
    """Resolve a complete Analyze selection using the existing bounded resolver."""
    if (
        not isinstance(document_ids, (list, tuple))
        or not document_ids
        or any(not isinstance(value, str) or not value.strip() for value in document_ids)
    ):
        raise ValueError("Analysis requires a nonempty list of source identifiers.")
    if resolver is not None and not callable(resolver):
        raise TypeError("The analysis source resolver must be callable.")
    normalized_ids = list(dict.fromkeys(value.strip() for value in document_ids))
    resolve = resolver or resolve_authorized_source_manifest
    manifest = []
    for offset in range(0, len(normalized_ids), SOURCE_MANIFEST_MAX_SOURCES):
        batch = normalized_ids[offset:offset + SOURCE_MANIFEST_MAX_SOURCES]
        resolved = resolve(batch, user_id=user_id, **context)
        if (
            not isinstance(resolved, list)
            or any(not isinstance(source, dict) for source in resolved)
            or [source.get("document_id") for source in resolved] != batch
        ):
            if strict_source_authority_enabled():
                raise_source_authority_error(SourceAuthorityUnverifiedError())
            # The current source lookup itself failed: an input read, not a saved manifest.
            raise AnalysisResultUnavailable("analysis_source_manifest_invalid", family=ANALYSIS_UNAVAILABLE_SOURCE)
        if strict_source_authority_enabled():
            for source in resolved:
                if source.get("authorization_status") not in {"authorized", "unresolved"}:
                    raise_source_authority_error(SourceAuthorityUnverifiedError())
                if source["authorization_status"] == "authorized":
                    try:
                        analysis_source_snapshot([source])
                    except AnalysisResultUnavailable:
                        raise_source_authority_error(SourceAuthorityUnverifiedError())
        manifest.extend(resolved)
    return manifest


def authorize_analysis_sources(user_id, sources, *, require_snapshot=False, resolver=None):
    """Authorize every contributor; a saved permission is never sufficient."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise AnalysisResultUnavailable("analysis_source_unavailable")
    snapshots = analysis_source_snapshot(sources)
    if not snapshots:
        raise AnalysisResultUnavailable("analysis_source_manifest_missing")

    groups = defaultdict(list)
    for snapshot in snapshots:
        groups[(snapshot["scope"], snapshot["scope_id"])].append(snapshot)

    changed = False
    for (scope, scope_id), original in groups.items():
        fresh = resolve_analysis_source_manifest(
            [source["document_id"] for source in original],
            user_id.strip(),
            resolver=resolver,
            doc_scope="all" if scope == "chat" else scope,
            active_group_ids=[scope_id] if scope == "group" else [],
            active_public_workspace_ids=[scope_id] if scope == "public" else [],
            conversation_id=scope_id if scope == "chat" else None,
        )
        comparison = compare_reauthorized_source_manifests(
            [{**source, "authorization_status": AUTHORIZATION_STATUS_AUTHORIZED} for source in original],
            fresh,
        )
        if comparison["authorization_failure_count"]:
            raise AnalysisResultUnavailable("analysis_source_unavailable")
        fresh_by_id = {source["document_id"]: source for source in fresh}
        for source in original:
            current = fresh_by_id[source["document_id"]]
            version_changed = (
                source["source_version"] != current.get("source_version")
                or source["source_revision"] != current.get("source_revision")
            )
            changed = changed or version_changed
            if require_snapshot and (
                version_changed
                or (source["source_version"] is None and not source["source_revision"])
            ):
                raise AnalysisResultUnavailable("analysis_source_snapshot_changed")
    return {"source_count": len(snapshots), "source_snapshot_changed": changed}
