# functions_mixed_source_orchestration.py
"""Authorization-safe source manifest and evidence contracts for mixed sources."""

import json
import logging
import math
import os
import time
import uuid

from functions_workspace_artifacts import is_artifact_document
from content_screening.access import (
    PROVENANCE_FIELD,
    assert_document_available,
    assert_evidence_available,
    document_provenance,
    get_available_blob_reference,
    raise_source_authority_error,
    strict_source_authority_enabled,
)
from content_screening.contracts import SCREENING_FIELD, ScreeningError, SourceAuthorityUnverifiedError
from functions_analysis_source_contract import (
    SOURCE_SCOPES,
    SOURCE_SCOPE_CHAT,
    SOURCE_SCOPE_GROUP,
    SOURCE_SCOPE_PERSONAL,
    SOURCE_SCOPE_PUBLIC,
)
from functions_call_outcomes import cited_action_key
from functions_document_citations import build_inline_citation_marker, resolve_citation_location
from functions_m365_citations import M365_ANSWER_STYLE_INSTRUCTIONS
from functions_evidence_status import build_mixed_source_evidence_status

def log_event(*args, **kwargs):
    """Lazily resolve telemetry logging to avoid module-level import cycles."""
    try:
        from functions_appinsights import log_event as _log_event_impl
    except ImportError:
        from single_app.functions_appinsights import log_event as _log_event_impl
    return _log_event_impl(*args, **kwargs)


SOURCE_KIND_TABULAR = "tabular"
SOURCE_KIND_NARRATIVE = "narrative"
SOURCE_KIND_XML_SCHEMA = "xml_schema"
SOURCE_KIND_UNSUPPORTED = "unsupported"
SOURCE_KIND_UNRESOLVED = "unresolved"
SOURCE_KINDS = frozenset({
    SOURCE_KIND_TABULAR,
    SOURCE_KIND_NARRATIVE,
    SOURCE_KIND_XML_SCHEMA,
    SOURCE_KIND_UNSUPPORTED,
    SOURCE_KIND_UNRESOLVED,
})


AUTHORIZATION_STATUS_AUTHORIZED = "authorized"
AUTHORIZATION_STATUS_UNRESOLVED = "unresolved"
SOURCE_MANIFEST_MAX_SOURCES = 100
SOURCE_TITLE_MAX_LENGTH = 160
SOURCE_ABSTRACT_MAX_LENGTH = 400

SELECTION_MODE_SELECTED = "selected"
SELECTION_MODE_ALL = "all"
SELECTION_MODE_HISTORY = "history"
SELECTION_MODE_RELEVANCE = "relevance"
SELECTION_MODES = frozenset({
    SELECTION_MODE_SELECTED,
    SELECTION_MODE_ALL,
    SELECTION_MODE_HISTORY,
    SELECTION_MODE_RELEVANCE,
})

TABULAR_SOURCE_EXTENSIONS = frozenset({".csv", ".xls", ".xlsx", ".xlsm"})
XML_SCHEMA_SOURCE_EXTENSIONS = frozenset({".xsd"})
NARRATIVE_SOURCE_EXTENSIONS = frozenset({
    ".txt", ".doc", ".docm", ".docx", ".dotx", ".html", ".htm", ".md", ".markdown",
    ".json", ".geojson", ".kml", ".kmz", ".gpx", ".gpkg", ".zip", ".xml", ".yaml", ".yml", ".log", ".pdf", ".ppt", ".pptx", ".potx",
    ".msg", ".vsdx", ".one", ".onepkg", ".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif",
    ".heif", ".heic", ".3ga", ".aac", ".ac3", ".aif", ".aifc", ".aiff",
    ".amr", ".ape", ".au", ".caf", ".dts", ".f4a", ".flac", ".m4a",
    ".m4b", ".m4r", ".mka", ".mp2", ".mp3", ".mpa", ".oga", ".ogg",
    ".opus", ".spx", ".wav", ".weba", ".wma", ".wv", ".mp4", ".mov",
    ".avi", ".mkv", ".flv", ".mxf", ".gxf", ".ts", ".ps", ".3gp",
    ".3gpp", ".mpg", ".wmv", ".asf", ".m4v", ".isma", ".ismv",
    ".dvr-ms", ".webm", ".mpeg",
})

EVIDENCE_ENGINE_TABULAR_TOOLS = "tabular_tools"
EVIDENCE_ENGINE_DOCUMENT_ANALYSIS = "document_analysis"
EVIDENCE_ENGINE_HYBRID_SEARCH = "hybrid_search"
EVIDENCE_ENGINES = frozenset({
    EVIDENCE_ENGINE_TABULAR_TOOLS,
    EVIDENCE_ENGINE_DOCUMENT_ANALYSIS,
    EVIDENCE_ENGINE_HYBRID_SEARCH,
})

EVIDENCE_STATUS_COMPLETED = "completed"
EVIDENCE_STATUS_PENDING = "pending"
EVIDENCE_STATUS_PARTIAL = "partial"
EVIDENCE_STATUS_FAILED = "failed"
EVIDENCE_STATUS_SKIPPED = "skipped"
EVIDENCE_STATUS_CANCELED = "canceled"
EVIDENCE_STATUSES = frozenset({
    EVIDENCE_STATUS_COMPLETED,
    EVIDENCE_STATUS_PENDING,
    EVIDENCE_STATUS_PARTIAL,
    EVIDENCE_STATUS_FAILED,
    EVIDENCE_STATUS_SKIPPED,
    EVIDENCE_STATUS_CANCELED,
})

EVIDENCE_ENVELOPE_MAX_BYTES = 65536
# Narrative Analyze summaries carry the only copy of document detail (no separate durable
# artifact channel like tabular exports have), so this must stay well below EVIDENCE_ENVELOPE_MAX_BYTES.
EVIDENCE_SUMMARY_MAX_BYTES = 16384
EVIDENCE_ERROR_MAX_BYTES = 1024
EVIDENCE_LIST_MAX_ITEMS = 10
EVIDENCE_ITEM_MAX_BYTES = 1536
EVIDENCE_COVERAGE_MAX_BYTES = 4096
EVIDENCE_JSON_MAX_DEPTH = 4
EVIDENCE_JSON_MAX_COLLECTION_ITEMS = 20
EVIDENCE_JSON_MAX_STRING_BYTES = 1024
# Typed counts of what the envelope's size bounds did to this hand-off copy. They describe the
# packet, not the read behind it: a completed search or table step whose packet was bounded is
# still a completed read (see docs/explanation/fixes/FOLLOW_UP_SOURCE_REREAD_FIX.md).
EVIDENCE_ENVELOPE_BOUNDS_FIELD = "envelope_bounds"
EVIDENCE_ENVELOPE_BOUND_COUNT_KEYS = ("values_shortened", "items_omitted")
# Raised alongside EVIDENCE_SUMMARY_MAX_BYTES so a handful of narrative sources at the new
# per-summary cap do not immediately fall back to the 512-byte-per-summary compaction path.
MIXED_SOURCE_HANDOFF_MAX_BYTES = 131072
MIXED_SOURCE_HANDOFF_MAX_ENVELOPES = 20
MIXED_SOURCE_MODES = frozenset({"chat", "search", "analyze", "compare"})
MIXED_SOURCE_TERMINAL_REASON_MAX_BYTES = 128
MIXED_SOURCE_TELEMETRY_EVENTS = frozenset({
    "authorization_failure",
    "background_export",
    "cancellation",
    "continuity",
    "native_execution",
    "reduction",
    "terminal_coverage",
})
MIXED_SOURCE_TELEMETRY_METRICS = frozenset({
    "artifact_count",
    "authorization_failure_count",
    "background_export_count",
    "cancellation_count",
    "canceled_source_count",
    "citation_count",
    "completed_source_count",
    "completion_tokens",
    "duplicate_evidence_count",
    "engine_call_count",
    "evidence_omitted_count",
    "failed_source_count",
    "history_envelope_bounded_source_count",
    "history_rerun_count",
    "history_reuse_count",
    "history_source_count",
    "latency_ms",
    "missing_coverage_violation_count",
    "model_request_count",
    "narrative_source_count",
    "partial_failure_count",
    "partial_source_count",
    "pending_source_count",
    "prompt_tokens",
    "request_count",
    "skipped_source_count",
    "successful_source_count",
    "tabular_source_count",
    "token_request_count",
    "total_source_count",
    "total_tokens",
    "unexpected_evidence_count",
    "unsupported_source_count",
    "unresolved_source_count",
    "xml_schema_source_count",
})
MIXED_SOURCE_TELEMETRY_DIMENSIONS = frozenset({
    "cancellation_phase",
    "continuity_decision",
    "outcome_status",
    "selection_mode",
})


class MixedSourceCancellationError(RuntimeError):
    """Stop mixed-source work without converting cancellation into source failure."""

    def __init__(self, phase="unknown"):
        self.phase = str(phase or "unknown").strip().lower() or "unknown"
        super().__init__(f"Mixed-source execution canceled during {self.phase}.")


class MixedSourceFinalizationError(RuntimeError):
    """Prevent publication when a fresh manifest no longer matches execution evidence."""

    def __init__(self, reason):
        self.reason = str(reason or "finalization_failed").strip().lower()
        super().__init__("Mixed-source evidence changed or became unavailable before publication.")


def normalize_mixed_source_correlation_id(request_correlation_id=None):
    """Return an internal UUID correlation value without trusting caller-shaped text."""
    try:
        return str(uuid.UUID(str(request_correlation_id or "").strip()))
    except (TypeError, ValueError, AttributeError):
        return str(uuid.uuid4())


def raise_if_mixed_source_cancelled(
    cancel_requested,
    phase,
    request_correlation_id=None,
):
    """Raise the shared cancellation signal when an optional predicate is set."""
    if cancel_requested is None:
        return
    if not callable(cancel_requested):
        raise TypeError("cancel_requested must be callable")
    if not cancel_requested():
        return

    normalized_phase = str(phase or "unknown").strip().lower() or "unknown"
    log_event(
        "[MIXED_SOURCE_LIFECYCLE] Execution canceled.",
        extra={
            "request_correlation_id": normalize_mixed_source_correlation_id(
                request_correlation_id
            ),
            "cancellation_phase": normalized_phase,
        },
        level=logging.INFO,
    )
    raise MixedSourceCancellationError(normalized_phase)


def emit_mixed_source_telemetry(
    settings,
    event_name,
    mode,
    request_correlation_id=None,
    metrics=None,
    dimensions=None,
):
    """Emit only allowlisted aggregate lifecycle telemetry when explicitly enabled."""
    if not bool((settings or {}).get("enable_mixed_source_development_telemetry", False)):
        return False

    normalized_event_name = str(event_name or "").strip().lower()
    normalized_mode = str(mode or "").strip().lower()
    if normalized_event_name not in MIXED_SOURCE_TELEMETRY_EVENTS:
        raise ValueError(f"Unsupported mixed-source telemetry event: {normalized_event_name}")
    if normalized_mode not in MIXED_SOURCE_MODES:
        raise ValueError(f"Unsupported mixed-source telemetry mode: {normalized_mode}")

    metrics = metrics if isinstance(metrics, dict) else {}
    dimensions = dimensions if isinstance(dimensions, dict) else {}
    unknown_metrics = set(metrics) - MIXED_SOURCE_TELEMETRY_METRICS
    unknown_dimensions = set(dimensions) - MIXED_SOURCE_TELEMETRY_DIMENSIONS
    if unknown_metrics or unknown_dimensions:
        raise ValueError("Mixed-source telemetry contains non-allowlisted fields")

    extra = {
        "request_correlation_id": normalize_mixed_source_correlation_id(
            request_correlation_id
        ),
        "event_name": normalized_event_name,
        "mode": normalized_mode,
    }
    for field_name, raw_value in metrics.items():
        if isinstance(raw_value, bool):
            metric_value = int(raw_value)
        elif isinstance(raw_value, (int, float)) and math.isfinite(raw_value):
            metric_value = max(0, raw_value)
        else:
            raise ValueError("Mixed-source telemetry metrics must be finite numbers")
        extra[field_name] = metric_value
    for field_name, raw_value in dimensions.items():
        extra[field_name] = _truncate_utf8(
            str(raw_value or "").strip().lower(),
            64,
        )

    log_event(
        "[MIXED_SOURCE_TELEMETRY] Aggregate lifecycle metrics.",
        extra=extra,
        level=logging.INFO,
    )
    return True


def emit_mixed_source_coverage_telemetry(
    settings,
    mode,
    coverage,
    request_correlation_id=None,
):
    """Emit terminal status and source-kind counts derived from the bounded ledger."""
    coverage = coverage if isinstance(coverage, dict) else {}
    terminal_ledger = [
        entry
        for entry in list(coverage.get("terminal_ledger") or [])
        if isinstance(entry, dict)
    ]
    source_kind_counts = {source_kind: 0 for source_kind in SOURCE_KINDS}
    for entry in terminal_ledger:
        source_kind = str(entry.get("source_kind") or "").strip().lower()
        if source_kind in source_kind_counts:
            source_kind_counts[source_kind] += 1

    requested_source_count = coverage.get("requested_source_count", 0)
    successful_source_count = coverage.get("successful_source_count", 0)
    pending_source_count = coverage.get("pending_source_count", 0)
    canceled_source_count = coverage.get("canceled_source_count", 0)
    outcome_status = EVIDENCE_STATUS_COMPLETED
    if pending_source_count:
        outcome_status = EVIDENCE_STATUS_PENDING
    elif canceled_source_count and canceled_source_count == requested_source_count:
        outcome_status = EVIDENCE_STATUS_CANCELED
    elif successful_source_count == 0 and requested_source_count:
        outcome_status = EVIDENCE_STATUS_FAILED
    elif coverage.get("partial_coverage"):
        outcome_status = EVIDENCE_STATUS_PARTIAL
    return emit_mixed_source_telemetry(
        settings,
        "terminal_coverage",
        mode,
        request_correlation_id=request_correlation_id,
        metrics={
            "total_source_count": coverage.get("requested_source_count", 0),
            "completed_source_count": coverage.get("completed_source_count", 0),
            "pending_source_count": coverage.get("pending_source_count", 0),
            "partial_source_count": coverage.get("partial_source_count", 0),
            "failed_source_count": coverage.get("failed_source_count", 0),
            "skipped_source_count": coverage.get("skipped_source_count", 0),
            "canceled_source_count": coverage.get("canceled_source_count", 0),
            "successful_source_count": coverage.get("successful_source_count", 0),
            "tabular_source_count": source_kind_counts[SOURCE_KIND_TABULAR],
            "narrative_source_count": source_kind_counts[SOURCE_KIND_NARRATIVE],
            "xml_schema_source_count": source_kind_counts[SOURCE_KIND_XML_SCHEMA],
            "unsupported_source_count": source_kind_counts[SOURCE_KIND_UNSUPPORTED],
            "unresolved_source_count": source_kind_counts[SOURCE_KIND_UNRESOLVED],
            "missing_coverage_violation_count": coverage.get(
                "missing_coverage_violation_count",
                0,
            ),
            "duplicate_evidence_count": coverage.get("duplicate_evidence_count", 0),
            "unexpected_evidence_count": coverage.get("unexpected_evidence_count", 0),
            "evidence_omitted_count": coverage.get("evidence_omitted_count", 0),
            "partial_failure_count": int(bool(coverage.get("partial_coverage"))),
        },
        dimensions={
            "selection_mode": coverage.get("selection_mode") or "selected",
            "outcome_status": outcome_status,
        },
    )


def normalize_selection_mode(selection_mode, default=SELECTION_MODE_SELECTED):
    """Return a supported selection mode or raise for an invalid explicit value."""
    normalized_default = str(default or "").strip().lower()
    if normalized_default not in SELECTION_MODES:
        raise ValueError("Invalid default selection_mode")

    normalized_mode = str(selection_mode or "").strip().lower()
    if not normalized_mode:
        return normalized_default
    if normalized_mode not in SELECTION_MODES:
        raise ValueError(
            f"selection_mode must be one of: {', '.join(sorted(SELECTION_MODES))}"
        )
    return normalized_mode


def normalize_document_context_request(
    selection_mode=None,
    selected_document_ids=None,
    document_context_requested=None,
    hybrid_search=False,
):
    """Validate the Phase 2 request contract and derive effective context intent."""
    normalized_document_ids = []
    seen_document_ids = set()
    for document_id in _normalize_identifier_list(selected_document_ids):
        if document_id == "all" or document_id in seen_document_ids:
            continue
        seen_document_ids.add(document_id)
        normalized_document_ids.append(document_id)

    normalized_hybrid_search = _normalize_boolean(
        hybrid_search,
        field_name="hybrid_search",
    )
    normalized_context_requested = _normalize_optional_boolean(
        document_context_requested,
        field_name="document_context_requested",
    )
    has_explicit_selection_mode = str(selection_mode or "").strip() != ""

    if normalized_document_ids:
        normalized_selection_mode = normalize_selection_mode(
            selection_mode,
            default=SELECTION_MODE_SELECTED,
        )
        if normalized_selection_mode != SELECTION_MODE_SELECTED:
            raise ValueError(
                "selection_mode must be selected when selected_document_ids are provided"
            )
        normalized_context_requested = True
    elif has_explicit_selection_mode:
        normalized_selection_mode = normalize_selection_mode(selection_mode)
        if normalized_selection_mode == SELECTION_MODE_SELECTED:
            raise ValueError(
                "selection_mode selected requires at least one selected_document_id"
            )
        if (
            normalized_selection_mode in {SELECTION_MODE_ALL, SELECTION_MODE_RELEVANCE}
            and normalized_context_requested is None
        ):
            normalized_context_requested = True
    elif normalized_context_requested is True or normalized_hybrid_search:
        normalized_selection_mode = SELECTION_MODE_RELEVANCE
        normalized_context_requested = True
    else:
        normalized_selection_mode = None
        normalized_context_requested = False

    return {
        "selection_mode": normalized_selection_mode,
        "selected_document_ids": normalized_document_ids,
        "document_context_requested": bool(normalized_context_requested),
        "hybrid_search": normalized_hybrid_search,
        "explicit_selection": bool(normalized_document_ids),
    }


def should_run_tabular_evidence(user_question, has_narrative_sources=False):
    """Return whether an in-scope tabular source should be computed for this question.

    Evidence gathering is additive. When an authorized tabular source is in scope the
    tabular engine runs unless the question unambiguously targets a narrative artifact,
    because deciding which evidence is relevant belongs to the synthesis step rather
    than to this gate. Indexed tabular chunks carry only a truncated schema preview, so
    skipping computation leaves the model with a handful of preview rows that can never
    support a numeric conclusion.
    """
    normalized_question = " ".join(str(user_question or "").strip().lower().split())
    if not normalized_question:
        return True

    tabular_markers = (
        "calculate", "calculation", "count", "average", "mean", "median",
        "minimum", "maximum", "total", "sum", "percentage", "percent",
        "rows", "columns", "spreadsheet", "workbook", "worksheet", "sheet",
        "csv", "xlsx", "xls", "table", "tabular", "data set", "dataset",
        "trend", "group by", "how many", "highest", "lowest",
    )
    collective_markers = (
        "both files", "both documents", "all files", "all documents",
        "all selected", "each file", "each document", "each source",
        "across the files", "across the documents", "across the sources",
        "mixed sources",
    )
    # Only artifact markers suppress computation. Topic words such as "report" or
    # "policy" describe subject matter, not which engine can answer, and previously
    # suppressed computation over spreadsheets that held the requested values.
    narrative_artifact_markers = (
        "pdf", "docx", "word document", "presentation", "powerpoint",
        "paragraph", "section",
    )

    if any(marker in normalized_question for marker in tabular_markers):
        return True
    if any(marker in normalized_question for marker in collective_markers):
        return True
    if has_narrative_sources and any(
        marker in normalized_question for marker in narrative_artifact_markers
    ):
        return False
    return True


def build_tabular_file_contexts_from_manifest(tabular_sources):
    """Build canonical per-file contexts for the existing tabular runner."""
    contexts = []
    seen_source_identities = set()
    for raw_source in list(tabular_sources or []):
        source = raw_source if isinstance(raw_source, dict) else {}
        if (
            source.get("authorization_status") != AUTHORIZATION_STATUS_AUTHORIZED
            or source.get("source_kind") != SOURCE_KIND_TABULAR
        ):
            continue

        document_id = str(source.get("document_id") or "").strip()
        file_name = str(source.get("file_name") or "").strip()
        scope = str(source.get("scope") or "").strip().lower()
        if not document_id or not file_name or scope not in SOURCE_SCOPES:
            continue
        source_hint = "workspace" if scope == SOURCE_SCOPE_PERSONAL else scope
        source_identity = (
            document_id,
            source_hint,
            str(source.get("scope_id") or "").strip(),
        )
        if source_identity in seen_source_identities:
            continue
        seen_source_identities.add(source_identity)
        contexts.append({
            "document_id": document_id,
            "file_name": file_name,
            "source_hint": source_hint,
            "scope": scope,
            "scope_id": source.get("scope_id"),
            "source_version": source.get("source_version"),
            "group_id": source.get("group_id"),
            "public_workspace_id": source.get("public_workspace_id"),
            "conversation_id": source.get("conversation_id"),
            "storage_locator": dict(source.get("storage_locator") or {}),
        })
    return contexts


def classify_source_kind(file_name, document_item=None):
    """Classify a resolved source by native capability without reading its content."""
    if is_artifact_document(document_item):
        # A map is read through its text summary, whatever its title looks like.
        return SOURCE_KIND_NARRATIVE
    normalized_file_name = str(file_name or "").strip()
    extension = os.path.splitext(normalized_file_name)[1].lower()
    if extension in TABULAR_SOURCE_EXTENSIONS:
        return SOURCE_KIND_TABULAR
    if extension in XML_SCHEMA_SOURCE_EXTENSIONS:
        return SOURCE_KIND_XML_SCHEMA
    if extension in NARRATIVE_SOURCE_EXTENSIONS:
        return SOURCE_KIND_NARRATIVE

    document_item = document_item if isinstance(document_item, dict) else {}
    if any(
        document_item.get(field_name)
        for field_name in (
            "num_file_chunks",
            "comparison_text",
            "extracted_text",
            "vision_analysis",
        )
    ):
        return SOURCE_KIND_NARRATIVE
    return SOURCE_KIND_UNSUPPORTED


def _normalize_document_id(requested_source):
    if isinstance(requested_source, dict):
        requested_source = requested_source.get("document_id") or requested_source.get("id")
    return str(requested_source or "").strip()


def _normalize_identifier_list(values):
    if values is None:
        return []
    if isinstance(values, (str, int)):
        values = [values]
    return [
        normalized_value
        for normalized_value in (
            str(value or "").strip()
            for value in list(values)
        )
        if normalized_value
    ]


def _normalize_boolean(value, field_name):
    if isinstance(value, bool):
        return value
    if value in (None, ""):
        return False
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized_value = value.strip().lower()
        if normalized_value in {"true", "1"}:
            return True
        if normalized_value in {"false", "0"}:
            return False
    raise ValueError(f"{field_name} must be a boolean")


def _normalize_optional_boolean(value, field_name):
    if value is None or value == "":
        return None
    return _normalize_boolean(value, field_name=field_name)


def _stored_text(value, limit):
    """A stored metadata string, bounded, or None when the record holds no text."""
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text[:limit] or None


def _safe_file_name(file_name):
    return str(file_name or "").replace("\\", "/").split("/")[-1].strip()


def _unresolved_manifest_entry(document_id):
    return {
        "document_id": document_id,
        "display_name": None,
        "file_name": None,
        "title": None,
        "abstract": None,
        "extension": None,
        "source_kind": SOURCE_KIND_UNRESOLVED,
        "scope": None,
        "scope_id": None,
        "group_id": None,
        "public_workspace_id": None,
        "conversation_id": None,
        "source_version": None,
        "storage_locator": None,
        "authorization_status": AUTHORIZATION_STATUS_UNRESOLVED,
    }


def _build_authorized_manifest_entry(document_id, user_id, document_context):
    if strict_source_authority_enabled():
        if document_context is None:
            raise PermissionError("Source not found or access denied.")
        if (
            not isinstance(document_context, dict) or not isinstance(document_context.get("document"), dict)
            or document_context["document"].get("id") != document_id
            or document_context.get("scope") not in SOURCE_SCOPES
        ):
            raise_source_authority_error(SourceAuthorityUnverifiedError(), reason="manifest_context_invalid")
    if not isinstance(document_context, dict):
        return _unresolved_manifest_entry(document_id)

    document_item = document_context.get("document")
    if not isinstance(document_item, dict):
        return _unresolved_manifest_entry(document_id)

    resolved_document_id = str(document_item.get("id") or "").strip()
    if resolved_document_id != document_id:
        return _unresolved_manifest_entry(document_id)

    scope = str(document_context.get("scope") or "").strip().lower()
    if scope not in SOURCE_SCOPES:
        return _unresolved_manifest_entry(document_id)

    group_id = None
    public_workspace_id = None
    conversation_id = str(
        document_context.get("conversation_id")
        or document_item.get("conversation_id")
        or ""
    ).strip() or None

    if scope == SOURCE_SCOPE_PERSONAL:
        scope_id = str(document_item.get("user_id") or user_id or "").strip()
        if scope_id != str(user_id or "").strip() and not any(
            str(shared_entry or "").strip() == f"{user_id},approved"
            for shared_entry in document_item.get("shared_user_ids", []) or []
        ):
            return _unresolved_manifest_entry(document_id)
    elif scope == SOURCE_SCOPE_GROUP:
        group_id = str(document_context.get("group_id") or "").strip() or None
        scope_id = group_id
        document_group_id = str(document_item.get("group_id") or "").strip()
        if document_group_id != group_id and not any(
            str(shared_entry or "").strip() == f"{group_id},approved"
            for shared_entry in document_item.get("shared_group_ids", []) or []
        ):
            return _unresolved_manifest_entry(document_id)
    elif scope == SOURCE_SCOPE_PUBLIC:
        public_workspace_id = str(
            document_context.get("public_workspace_id") or ""
        ).strip() or None
        scope_id = public_workspace_id
    else:
        scope_id = conversation_id

    if not scope_id:
        if strict_source_authority_enabled():
            raise_source_authority_error(SourceAuthorityUnverifiedError(), reason="manifest_scope_missing")
        return _unresolved_manifest_entry(document_id)

    if scope != SOURCE_SCOPE_CHAT:
        document_item = assert_document_available(
            document_item, user_id=user_id, group_id=group_id,
            public_workspace_id=public_workspace_id, purpose="source_manifest",
        )

    file_name = _safe_file_name(
        document_item.get("file_name")
        or document_item.get("filename")
        or document_item.get("title")
    )
    display_name = str(document_item.get("title") or file_name or document_id).strip()
    extension = os.path.splitext(file_name)[1].lower() or None
    source_version = document_item.get("version")
    if source_version is None:
        source_version = document_item.get("source_version")
    source_revision = document_item.get("_etag") or document_item.get("updated_at") or document_item.get("last_updated")
    if strict_source_authority_enabled() and any(
        value is not None and (
            isinstance(value, bool) or not isinstance(value, (str, int, float))
            or (isinstance(value, float) and not math.isfinite(value))
        )
        for value in (source_version, source_revision)
    ):
        raise_source_authority_error(SourceAuthorityUnverifiedError(), reason="manifest_revision_invalid")
    if source_version is not None and not isinstance(source_version, (str, int, float)):
        source_version = str(source_version)

    storage_locator = None
    if scope != SOURCE_SCOPE_CHAT:
        explicit_blob_container = document_item.get("blob_container")
        explicit_blob_path = document_item.get("blob_path") or document_item.get("archived_blob_path")
        try:
            from functions_document_locations import get_document_blob_storage_info

            blob_container, blob_path = get_document_blob_storage_info(
                document_item,
                user_id=(
                    document_item.get("user_id")
                    if scope == SOURCE_SCOPE_PERSONAL
                    else None
                ),
                group_id=(
                    document_item.get("group_id")
                    if scope == SOURCE_SCOPE_GROUP
                    else None
                ),
                public_workspace_id=(
                    document_item.get("public_workspace_id")
                    if scope == SOURCE_SCOPE_PUBLIC
                    else None
                ),
            )
            if SCREENING_FIELD in document_item:
                _, blob_container, blob_path = get_available_blob_reference(
                    document_item, user_id=user_id, group_id=group_id,
                    public_workspace_id=public_workspace_id, purpose="source_manifest",
                )
            if blob_container and blob_path:
                storage_locator = {
                    "container": str(blob_container),
                    "blob_path": str(blob_path),
                }
        except ScreeningError:
            raise
        except Exception as error:
            if strict_source_authority_enabled():
                raise_source_authority_error(error)
            storage_locator = None
        if (
            SCREENING_FIELD not in document_item
            and storage_locator is None and explicit_blob_container and explicit_blob_path
        ):
            storage_locator = {
                "container": str(explicit_blob_container),
                "blob_path": str(explicit_blob_path),
            }

    entry = {
        "document_id": document_id,
        "display_name": display_name,
        "file_name": file_name or None,
        # The document's own stored title and abstract, as its record holds them (from 1.0.100).
        # A request that names a document by what it is ("the reference briefing") can then be
        # matched by the model to a file whose name does not say so (run 19, FEMA-08).
        "title": _stored_text(document_item.get("title"), SOURCE_TITLE_MAX_LENGTH),
        "abstract": _stored_text(document_item.get("abstract"), SOURCE_ABSTRACT_MAX_LENGTH),
        "extension": extension,
        "source_kind": classify_source_kind(file_name, document_item=document_item),
        "scope": scope,
        "scope_id": scope_id,
        "group_id": group_id,
        "public_workspace_id": public_workspace_id,
        "conversation_id": conversation_id,
        "source_version": source_version,
        "source_revision": source_revision,
        "storage_locator": storage_locator,
        "xsd_logical_path": document_item.get("xsd_logical_path"),
        "xsd_schema_status": document_item.get("xsd_schema_status"),
        "xsd_profile": document_item.get("xsd_profile"),
        "xsd_validator_id": document_item.get("xsd_validator_id"),
        "xsd_dialect": document_item.get("xsd_dialect"),
        "xsd_effective_dialect": document_item.get("xsd_effective_dialect"),
        "xsd_target_namespace": document_item.get("xsd_target_namespace"),
        "xsd_sha256": document_item.get("xsd_sha256"),
        "xsd_global_elements": document_item.get("xsd_global_elements"),
        "xsd_global_types": document_item.get("xsd_global_types"),
        "xsd_dependencies": document_item.get("xsd_dependencies"),
        "xsd_dependency_count": document_item.get("xsd_dependency_count"),
        "authorization_status": AUTHORIZATION_STATUS_AUTHORIZED,
    }
    if is_artifact_document(document_item):
        entry["artifact_type"] = document_item.get("artifact_type")
    if scope != SOURCE_SCOPE_CHAT:
        entry[PROVENANCE_FIELD] = document_provenance(document_item)
    return entry


def _default_document_context_batch_resolver(**resolver_arguments):
    # Imported lazily so this contract module remains usable by startup code and isolated tests.
    from functions_search_service import resolve_document_contexts

    resolver_arguments["include_content"] = False
    return resolve_document_contexts(**resolver_arguments)


def resolve_authorized_source_manifest(
    requested_sources,
    user_id,
    selection_mode=SELECTION_MODE_SELECTED,
    conversation_id=None,
    active_group_ids=None,
    active_public_workspace_ids=None,
    doc_scope="all",
    context_resolver=None,
    cancel_requested=None,
    request_correlation_id=None,
):
    """Resolve each unique requested ID once into an ordered, authorized manifest."""
    request_correlation_id = normalize_mixed_source_correlation_id(
        request_correlation_id
    )
    raise_if_mixed_source_cancelled(
        cancel_requested,
        "manifest",
        request_correlation_id=request_correlation_id,
    )
    normalized_selection_mode = normalize_selection_mode(selection_mode)
    normalized_user_id = str(user_id or "").strip()
    if not normalized_user_id:
        raise ValueError("user_id is required")

    if isinstance(requested_sources, (str, int, dict)):
        requested_source_list = [requested_sources]
    else:
        requested_source_list = list(requested_sources or [])
    if len(requested_source_list) > SOURCE_MANIFEST_MAX_SOURCES:
        log_event(
            "[MIXED_SOURCE_MANIFEST] Rejected over-limit source manifest request.",
            extra={
                "selection_mode": normalized_selection_mode,
                "requested_source_count": len(requested_source_list),
                "source_limit": SOURCE_MANIFEST_MAX_SOURCES,
            },
            level=logging.WARNING,
        )
        raise ValueError(
            f"A source manifest supports at most {SOURCE_MANIFEST_MAX_SOURCES} requested sources"
        )

    unique_document_ids = []
    seen_document_ids = set()
    duplicate_ids_removed = 0
    for requested_source in requested_source_list:
        document_id = _normalize_document_id(requested_source)
        if not document_id:
            continue
        if document_id in seen_document_ids:
            duplicate_ids_removed += 1
            continue
        seen_document_ids.add(document_id)
        unique_document_ids.append(document_id)

    if context_resolver is not None and not callable(context_resolver):
        raise TypeError("context_resolver must be callable")

    started_at = time.perf_counter()
    manifest = []
    resolution_error_count = 0
    normalized_active_group_ids = _normalize_identifier_list(active_group_ids)
    normalized_public_workspace_ids = _normalize_identifier_list(
        active_public_workspace_ids
    )
    normalized_conversation_id = str(conversation_id or "").strip() or None
    normalized_doc_scope = str(doc_scope or "all").strip().lower()
    if normalized_doc_scope not in {"all", "personal", "group", "public"}:
        raise ValueError("doc_scope must be all, personal, group, or public")

    resolved_contexts = None
    if context_resolver is None:
        try:
            raise_if_mixed_source_cancelled(
                cancel_requested,
                "manifest",
                request_correlation_id=request_correlation_id,
            )
            resolved_contexts = _default_document_context_batch_resolver(
                document_ids=unique_document_ids,
                user_id=normalized_user_id,
                doc_scope=normalized_doc_scope,
                active_group_ids=normalized_active_group_ids,
                active_public_workspace_id=normalized_public_workspace_ids,
                conversation_id=normalized_conversation_id,
            )
            raise_if_mixed_source_cancelled(
                cancel_requested,
                "manifest",
                request_correlation_id=request_correlation_id,
            )
        except MixedSourceCancellationError:
            raise
        except Exception as error:
            if strict_source_authority_enabled():
                raise_source_authority_error(error)
            resolved_contexts = [None] * len(unique_document_ids)
            resolution_error_count = len(unique_document_ids)
        if (
            not isinstance(resolved_contexts, list)
            or len(resolved_contexts) != len(unique_document_ids)
        ):
            if strict_source_authority_enabled():
                raise_source_authority_error(SourceAuthorityUnverifiedError(), reason="manifest_batch_invalid")
            resolved_contexts = [None] * len(unique_document_ids)
            resolution_error_count = len(unique_document_ids)

    for document_index, document_id in enumerate(unique_document_ids):
        raise_if_mixed_source_cancelled(
            cancel_requested,
            "manifest",
            request_correlation_id=request_correlation_id,
        )
        document_context = None
        if resolved_contexts is not None:
            document_context = resolved_contexts[document_index]
        else:
            try:
                document_context = context_resolver(
                    document_id=document_id,
                    user_id=normalized_user_id,
                    doc_scope=normalized_doc_scope,
                    active_group_ids=normalized_active_group_ids,
                    active_public_workspace_id=normalized_public_workspace_ids,
                    conversation_id=normalized_conversation_id,
                )
                raise_if_mixed_source_cancelled(
                    cancel_requested,
                    "manifest",
                    request_correlation_id=request_correlation_id,
                )
            except MixedSourceCancellationError:
                raise
            except Exception as error:
                if strict_source_authority_enabled():
                    raise_source_authority_error(error)
                resolution_error_count += 1
        if (
            isinstance(document_context, dict)
            and normalized_doc_scope != "all"
            and str(document_context.get("scope") or "").strip().lower()
            != normalized_doc_scope
        ):
            document_context = None
        manifest.append(
            _build_authorized_manifest_entry(
                document_id,
                normalized_user_id,
                document_context,
            )
        )

    source_kind_counts = {source_kind: 0 for source_kind in SOURCE_KINDS}
    scope_distribution = {scope: 0 for scope in SOURCE_SCOPES}
    for entry in manifest:
        source_kind_counts[entry["source_kind"]] += 1
        if entry["scope"] in scope_distribution:
            scope_distribution[entry["scope"]] += 1

    duration_ms = round((time.perf_counter() - started_at) * 1000, 3)
    resolved_source_count = len(manifest) - source_kind_counts[SOURCE_KIND_UNRESOLVED]
    log_event(
        "[MIXED_SOURCE_MANIFEST] Resolved authorized source manifest.",
        extra={
            "selection_mode": normalized_selection_mode,
            "requested_source_count": len(requested_source_list),
            "unique_source_count": len(unique_document_ids),
            "resolved_source_count": resolved_source_count,
            "tabular_source_count": source_kind_counts[SOURCE_KIND_TABULAR],
            "narrative_source_count": source_kind_counts[SOURCE_KIND_NARRATIVE],
            "xml_schema_source_count": source_kind_counts[SOURCE_KIND_XML_SCHEMA],
            "unsupported_source_count": source_kind_counts[SOURCE_KIND_UNSUPPORTED],
            "unresolved_or_unauthorized_count": source_kind_counts[SOURCE_KIND_UNRESOLVED],
            "duplicate_ids_removed": duplicate_ids_removed,
            "resolution_error_count": resolution_error_count,
            "scope_distribution": scope_distribution,
            "manifest_resolution_duration_ms": duration_ms,
            "request_correlation_id": request_correlation_id,
        },
        level=logging.INFO,
    )
    return manifest


def partition_source_manifest(manifest):
    """Partition a manifest by capability while preserving order within each cohort."""
    partitions = {
        "tabular_sources": [],
        "narrative_sources": [],
        "schema_sources": [],
        "unsupported_sources": [],
        "unresolved_sources": [],
    }
    partition_key_by_source_kind = {
        SOURCE_KIND_TABULAR: "tabular_sources",
        SOURCE_KIND_NARRATIVE: "narrative_sources",
        SOURCE_KIND_XML_SCHEMA: "schema_sources",
        SOURCE_KIND_UNSUPPORTED: "unsupported_sources",
        SOURCE_KIND_UNRESOLVED: "unresolved_sources",
    }

    for raw_entry in list(manifest or []):
        entry = raw_entry if isinstance(raw_entry, dict) else {}
        document_id = _normalize_document_id(entry)
        if entry.get("authorization_status") != AUTHORIZATION_STATUS_AUTHORIZED:
            partitions["unresolved_sources"].append(
                _unresolved_manifest_entry(document_id)
            )
            continue

        partition_key = partition_key_by_source_kind.get(
            entry.get("source_kind"),
            "unsupported_sources",
        )
        partitions[partition_key].append(entry)

    return partitions


def _truncate_utf8(value, max_bytes):
    normalized_value = str(value or "")
    encoded_value = normalized_value.encode("utf-8")
    if len(encoded_value) <= max_bytes:
        return normalized_value
    if max_bytes <= 3:
        return encoded_value[:max_bytes].decode("utf-8", errors="ignore")
    return (
        encoded_value[:max_bytes - 3].decode("utf-8", errors="ignore").rstrip()
        + "..."
    )


def _count_envelope_bound(stats, key, amount=1):
    """Add to one typed bound count when the caller is collecting them."""
    if stats is not None and amount:
        stats[key] = int(stats.get(key) or 0) + int(amount)


def _make_json_safe(value, depth=0, stats=None):
    """Return a JSON-safe bounded copy and whether any bound was applied.

    ``stats``, when given, collects typed counts of what was bounded:
    ``values_shortened`` (a string, key or non-JSON value clipped or replaced) and
    ``items_omitted`` (collection members left out past the per-collection limit).
    """
    if value is None or isinstance(value, (bool, int)):
        return value, False
    if isinstance(value, float):
        if math.isfinite(value):
            return value, False
        _count_envelope_bound(stats, "values_shortened")
        return None, True
    if isinstance(value, str):
        bounded_value = _truncate_utf8(value, EVIDENCE_JSON_MAX_STRING_BYTES)
        if bounded_value != value:
            _count_envelope_bound(stats, "values_shortened")
        return bounded_value, bounded_value != value
    if depth >= EVIDENCE_JSON_MAX_DEPTH:
        _count_envelope_bound(stats, "values_shortened")
        return _truncate_utf8(str(value), EVIDENCE_JSON_MAX_STRING_BYTES), True
    if isinstance(value, dict):
        source_items = list(value.items())
        bounded_value = {}
        omitted_count = max(0, len(source_items) - EVIDENCE_JSON_MAX_COLLECTION_ITEMS)
        _count_envelope_bound(stats, "items_omitted", omitted_count)
        was_truncated = omitted_count > 0
        for key, item_value in source_items[:EVIDENCE_JSON_MAX_COLLECTION_ITEMS]:
            normalized_key = _truncate_utf8(key, 128)
            bounded_item, item_was_truncated = _make_json_safe(
                item_value,
                depth + 1,
                stats,
            )
            if (
                not isinstance(key, str)
                or normalized_key != key
                or normalized_key in bounded_value
            ):
                _count_envelope_bound(stats, "values_shortened")
                was_truncated = True
            bounded_value[normalized_key] = bounded_item
            was_truncated = was_truncated or item_was_truncated
        return bounded_value, was_truncated
    if isinstance(value, (list, tuple, set)):
        source_items = list(value)
        bounded_value = []
        omitted_count = max(0, len(source_items) - EVIDENCE_JSON_MAX_COLLECTION_ITEMS)
        _count_envelope_bound(stats, "items_omitted", omitted_count)
        was_truncated = omitted_count > 0
        for item in source_items[:EVIDENCE_JSON_MAX_COLLECTION_ITEMS]:
            bounded_item, item_was_truncated = _make_json_safe(item, depth + 1, stats)
            bounded_value.append(bounded_item)
            was_truncated = was_truncated or item_was_truncated
        return bounded_value, was_truncated
    _count_envelope_bound(stats, "values_shortened")
    return _truncate_utf8(str(value), EVIDENCE_JSON_MAX_STRING_BYTES), True


def _json_size_bytes(value):
    return len(
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )


def _bound_json_value(value, max_bytes, stats=None):
    value_stats = {}
    safe_value, safe_value_was_truncated = _make_json_safe(value, stats=value_stats)
    if _json_size_bytes(safe_value) <= max_bytes:
        for key, amount in value_stats.items():
            _count_envelope_bound(stats, key, amount)
        return safe_value, safe_value_was_truncated

    # The whole value is replaced by a clipped preview: one shortened value.
    _count_envelope_bound(stats, "values_shortened")
    serialized_preview = json.dumps(
        safe_value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    preview_max_bytes = max(16, max_bytes // 3)
    while preview_max_bytes > 0:
        bounded_value = {
            "truncated": True,
            "preview": _truncate_utf8(serialized_preview, preview_max_bytes),
        }
        if _json_size_bytes(bounded_value) <= max_bytes:
            return bounded_value, True
        preview_max_bytes //= 2
    return {"truncated": True}, True


def _bound_json_list(values, stats=None):
    if values is None:
        return [], False
    if not isinstance(values, (list, tuple)):
        raise ValueError("Evidence collection values must be lists")

    source_values = list(values)
    bounded_values = []
    omitted_count = max(0, len(source_values) - EVIDENCE_LIST_MAX_ITEMS)
    _count_envelope_bound(stats, "items_omitted", omitted_count)
    was_truncated = omitted_count > 0
    for value in source_values[:EVIDENCE_LIST_MAX_ITEMS]:
        bounded_value, value_was_truncated = _bound_json_value(
            value,
            EVIDENCE_ITEM_MAX_BYTES,
            stats,
        )
        bounded_values.append(bounded_value)
        was_truncated = was_truncated or value_was_truncated
    return bounded_values, was_truncated


def deduplicate_mixed_source_references(references, reference_type="citation"):
    """Deduplicate structured citations or artifacts while preserving first payloads."""
    normalized_reference_type = str(reference_type or "citation").strip().lower()
    if normalized_reference_type not in {"citation", "artifact"}:
        raise ValueError("reference_type must be citation or artifact")

    deduplicated = []
    seen_keys = set()
    for reference in list(references or []):
        if not isinstance(reference, dict):
            dedupe_key = ("scalar", str(reference))
        elif normalized_reference_type == "artifact":
            identity_value = (
                reference.get("artifact_message_id")
                or reference.get("document_id")
                or reference.get("export_run_id")
            )
            dedupe_key = (
                ("artifact_id", str(identity_value).strip())
                if identity_value
                else (
                    "artifact_location",
                    str(reference.get("file_name") or "").strip(),
                    str(reference.get("output_format") or "").strip().lower(),
                    str(reference.get("capability") or "").strip().lower(),
                )
            )
        else:
            identity_value = (
                reference.get("artifact_id")
                or reference.get("citation_id")
                or reference.get("chunk_id")
            )
            plugin_name = str(reference.get("plugin_name") or "").strip()
            function_name = str(reference.get("function_name") or "").strip()
            tool_name = str(reference.get("tool_name") or "").strip()
            if identity_value:
                dedupe_key = ("citation_id", str(identity_value).strip())
            elif plugin_name or function_name or tool_name:
                tool_arguments = (
                    reference.get("function_arguments")
                    if reference.get("function_arguments") is not None
                    else reference.get("parameters")
                )
                dedupe_key = (
                    "tool_citation",
                    # The same request of two actions of one type is two calls (from 1.0.414).
                    cited_action_key(reference) or "",
                    plugin_name,
                    function_name,
                    tool_name,
                    json.dumps(
                        tool_arguments,
                        allow_nan=False,
                        default=str,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                )
            else:
                dedupe_key = (
                    "citation_location",
                    str(reference.get("document_id") or "").strip(),
                    str(reference.get("file_name") or "").strip(),
                    str(reference.get("page_number") or "").strip(),
                    str(reference.get("chunk_sequence") or "").strip(),
                    str(reference.get("sheet_name") or "").strip(),
                )
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        deduplicated.append(reference)
    return deduplicated


def _merge_envelope_bounds(existing_bounds, added_counts):
    """Return the typed envelope bound counts with ``added_counts`` added.

    A rebuilt envelope (for example when one is serialized) keeps the counts of the
    first build and adds whatever the rebuild bounded on top.
    """
    existing_bounds = existing_bounds if isinstance(existing_bounds, dict) else {}
    added_counts = added_counts if isinstance(added_counts, dict) else {}
    merged_bounds = {}
    for key in EVIDENCE_ENVELOPE_BOUND_COUNT_KEYS:
        existing_value = existing_bounds.get(key)
        existing_count = (
            existing_value
            if isinstance(existing_value, int) and not isinstance(existing_value, bool)
            else 0
        )
        merged_bounds[key] = max(0, existing_count) + int(added_counts.get(key) or 0)
    return merged_bounds


def _build_truncated_coverage(coverage, coverage_was_truncated=False):
    normalized_coverage = dict(coverage or {})
    normalized_coverage["evidence_envelope_truncated"] = True
    if coverage_was_truncated:
        normalized_coverage["coverage_truncated"] = True

    bounded_coverage, additional_truncation = _bound_json_value(
        normalized_coverage,
        EVIDENCE_COVERAGE_MAX_BYTES,
    )
    if additional_truncation:
        return {
            "evidence_envelope_truncated": True,
            "coverage_truncated": True,
        }
    return bounded_coverage


def build_evidence_envelope(
    document_id,
    source_kind,
    engine,
    status,
    summary="",
    evidence=None,
    citations=None,
    generated_artifacts=None,
    coverage=None,
    error=None,
):
    """Build a bounded, JSON-safe evidence envelope for later synthesis phases."""
    normalized_document_id = str(document_id or "").strip()
    if not normalized_document_id:
        raise ValueError("document_id is required")

    normalized_source_kind = str(source_kind or "").strip().lower()
    if normalized_source_kind not in {
        SOURCE_KIND_TABULAR,
        SOURCE_KIND_NARRATIVE,
        SOURCE_KIND_XML_SCHEMA,
    }:
        raise ValueError(
            "Evidence source_kind must be tabular, narrative, or xml_schema"
        )

    normalized_engine = str(engine or "").strip().lower()
    if normalized_engine not in EVIDENCE_ENGINES:
        raise ValueError(f"Unsupported evidence engine: {normalized_engine}")

    normalized_status = str(status or "").strip().lower()
    if normalized_status not in EVIDENCE_STATUSES:
        raise ValueError(f"Unsupported evidence status: {normalized_status}")

    if coverage is not None and not isinstance(coverage, dict):
        raise ValueError("coverage must be a dictionary")

    bound_stats = {}
    bounded_evidence, evidence_was_truncated = _bound_json_list(evidence, bound_stats)
    bounded_citations, citations_were_truncated = _bound_json_list(
        deduplicate_mixed_source_references(citations, reference_type="citation"),
        bound_stats,
    )
    bounded_artifacts, artifacts_were_truncated = _bound_json_list(
        deduplicate_mixed_source_references(generated_artifacts, reference_type="artifact"),
        bound_stats,
    )
    normalized_summary = _truncate_utf8(summary, EVIDENCE_SUMMARY_MAX_BYTES)
    normalized_error = (
        _truncate_utf8(error, EVIDENCE_ERROR_MAX_BYTES)
        if error is not None
        else None
    )
    summary_was_shortened = (
        len(str(summary or "").encode("utf-8")) > EVIDENCE_SUMMARY_MAX_BYTES
    )
    error_was_shortened = (
        error is not None
        and len(str(error).encode("utf-8")) > EVIDENCE_ERROR_MAX_BYTES
    )
    _count_envelope_bound(bound_stats, "values_shortened", int(summary_was_shortened))
    _count_envelope_bound(bound_stats, "values_shortened", int(error_was_shortened))
    bounds_applied = bool(
        evidence_was_truncated
        or citations_were_truncated
        or artifacts_were_truncated
        or summary_was_shortened
        or error_was_shortened
    )
    normalized_coverage = dict(coverage or {})
    if bounds_applied:
        normalized_coverage["evidence_envelope_truncated"] = True
        normalized_coverage[EVIDENCE_ENVELOPE_BOUNDS_FIELD] = _merge_envelope_bounds(
            normalized_coverage.get(EVIDENCE_ENVELOPE_BOUNDS_FIELD),
            bound_stats,
        )
    bounded_coverage, coverage_was_truncated = _bound_json_value(
        normalized_coverage,
        EVIDENCE_COVERAGE_MAX_BYTES,
    )
    if coverage_was_truncated:
        bounded_coverage = _build_truncated_coverage(
            {},
            coverage_was_truncated=True,
        )

    envelope = {
        "document_id": normalized_document_id,
        "source_kind": normalized_source_kind,
        "engine": normalized_engine,
        "status": normalized_status,
        "summary": normalized_summary,
        "evidence": bounded_evidence,
        "citations": bounded_citations,
        "generated_artifacts": bounded_artifacts,
        "coverage": bounded_coverage,
        "error": normalized_error,
    }

    while _json_size_bytes(envelope) > EVIDENCE_ENVELOPE_MAX_BYTES:
        candidate_field = max(
            ("evidence", "citations", "generated_artifacts"),
            key=lambda field_name: len(envelope[field_name]),
        )
        if envelope[candidate_field]:
            envelope[candidate_field].pop()
            popped_coverage = dict(envelope["coverage"])
            popped_coverage[EVIDENCE_ENVELOPE_BOUNDS_FIELD] = _merge_envelope_bounds(
                popped_coverage.get(EVIDENCE_ENVELOPE_BOUNDS_FIELD),
                {"items_omitted": 1},
            )
            envelope["coverage"] = _build_truncated_coverage(popped_coverage)
            continue
        envelope["summary"] = _truncate_utf8(
            envelope["summary"],
            max(128, len(envelope["summary"].encode("utf-8")) // 2),
        )
        if len(envelope["summary"].encode("utf-8")) <= 128:
            raise ValueError("Unable to bound evidence envelope")

    return envelope


def serialize_evidence_envelope(envelope):
    """Validate and serialize a bounded evidence envelope."""
    if not isinstance(envelope, dict):
        raise ValueError("Evidence envelope must be a dictionary")

    required_fields = {
        "document_id",
        "source_kind",
        "engine",
        "status",
        "summary",
        "evidence",
        "citations",
        "generated_artifacts",
        "coverage",
        "error",
    }
    if set(envelope) != required_fields:
        raise ValueError("Evidence envelope fields do not match the contract")

    bounded_envelope = build_evidence_envelope(
        document_id=envelope["document_id"],
        source_kind=envelope["source_kind"],
        engine=envelope["engine"],
        status=envelope["status"],
        summary=envelope["summary"],
        evidence=envelope["evidence"],
        citations=envelope["citations"],
        generated_artifacts=envelope["generated_artifacts"],
        coverage=envelope["coverage"],
        error=envelope["error"],
    )

    serialized_envelope = json.dumps(
        bounded_envelope,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    if len(serialized_envelope.encode("utf-8")) > EVIDENCE_ENVELOPE_MAX_BYTES:
        raise ValueError("Evidence envelope exceeds its serialized size bound")
    return serialized_envelope


def _extract_result_document_id(result):
    if not isinstance(result, dict):
        return ""
    document_id = str(result.get("document_id") or "").strip()
    if document_id:
        return document_id
    raw_id = str(result.get("id") or result.get("citation_id") or "").strip()
    if "_" in raw_id:
        return "_".join(raw_id.split("_")[:-1])
    return raw_id


def _build_envelope_search_citation_entry(result, source):
    result = result if isinstance(result, dict) else {}
    source = source if isinstance(source, dict) else {}
    citation_id = result.get("id") or result.get("chunk_id")
    page_number = result.get("page_number")
    chunk_sequence = result.get("chunk_sequence")
    file_name = str(
        result.get("file_name")
        or source.get("file_name")
        or source.get("display_name")
        or ""
    ).strip()
    entry = {
        "citation_id": citation_id,
        "page_number": page_number,
        "chunk_sequence": chunk_sequence,
    }
    if file_name:
        entry["file_name"] = file_name
    if citation_id:
        location_page = page_number if page_number not in (None, "") else chunk_sequence or 1
        location_label, location_value = resolve_citation_location(
            page_number=location_page,
            chunk_text=result.get("chunk_text"),
            sheet_name=result.get("sheet_name"),
            is_tabular=False,
        )
        inline_marker = build_inline_citation_marker(
            file_name or "Document",
            location_label,
            location_value,
            citation_id,
        )
        if inline_marker:
            entry["citation"] = inline_marker
    return entry


def build_narrative_evidence_envelopes(
    narrative_sources,
    search_results,
    selection_mode,
):
    """Normalize bounded narrative search results into one envelope per source."""
    normalized_selection_mode = normalize_selection_mode(
        selection_mode,
        default=SELECTION_MODE_RELEVANCE,
    )
    results_by_document_id = {}
    for raw_result in list(search_results or []):
        result = raw_result if isinstance(raw_result, dict) else {}
        document_id = _extract_result_document_id(result)
        if not document_id:
            continue
        results_by_document_id.setdefault(document_id, []).append(result)

    envelopes = []
    for source in list(narrative_sources or []):
        source = source if isinstance(source, dict) else {}
        document_id = str(source.get("document_id") or "").strip()
        if not document_id:
            continue
        source_results = results_by_document_id.get(document_id, [])
        evidence = []
        citations = []
        for result in source_results:
            evidence.append({
                "chunk_text": result.get("chunk_text"),
                "page_number": result.get("page_number"),
                "chunk_sequence": result.get("chunk_sequence"),
                "score": result.get("score"),
            })
            citations.append(_build_envelope_search_citation_entry(result, source))

        result_count = len(source_results)
        envelopes.append(build_evidence_envelope(
            document_id=document_id,
            source_kind=SOURCE_KIND_NARRATIVE,
            engine=EVIDENCE_ENGINE_HYBRID_SEARCH,
            status=(
                EVIDENCE_STATUS_COMPLETED
                if result_count
                else EVIDENCE_STATUS_PARTIAL
            ),
            summary=(
                f"Retrieved {result_count} bounded narrative excerpt(s)."
                if result_count
                else "No relevant narrative excerpts were returned."
            ),
            evidence=evidence,
            citations=citations,
            coverage={
                "selection_mode": normalized_selection_mode,
                "terminal": True,
                "result_count": result_count,
                PROVENANCE_FIELD: source.get(PROVENANCE_FIELD),
            },
            error=(
                None
                if result_count
                else "Narrative retrieval returned no relevant excerpts."
            ),
        ))
    return envelopes


def build_schema_summary_evidence_envelopes(
    schema_sources,
    search_results,
    selection_mode,
):
    """Normalize indexed XSD summary results without treating schemas as narrative."""
    normalized_selection_mode = normalize_selection_mode(
        selection_mode,
        default=SELECTION_MODE_RELEVANCE,
    )
    results_by_document_id = {}
    for raw_result in list(search_results or []):
        result = raw_result if isinstance(raw_result, dict) else {}
        document_id = _extract_result_document_id(result)
        if document_id:
            results_by_document_id.setdefault(document_id, []).append(result)

    envelopes = []
    for source in list(schema_sources or []):
        source = source if isinstance(source, dict) else {}
        document_id = str(source.get("document_id") or "").strip()
        if not document_id:
            continue
        source_results = results_by_document_id.get(document_id, [])
        evidence = [
            {
                "chunk_text": result.get("chunk_text"),
                "page_number": result.get("page_number"),
                "chunk_sequence": result.get("chunk_sequence"),
                "score": result.get("score"),
            }
            for result in source_results
        ]
        citations = [
            _build_envelope_search_citation_entry(result, source)
            for result in source_results
        ]
        result_count = len(source_results)
        envelopes.append(build_evidence_envelope(
            document_id=document_id,
            source_kind=SOURCE_KIND_XML_SCHEMA,
            engine=EVIDENCE_ENGINE_HYBRID_SEARCH,
            status=(
                EVIDENCE_STATUS_COMPLETED
                if result_count
                else EVIDENCE_STATUS_PARTIAL
            ),
            summary=(
                f"Retrieved {result_count} bounded XML schema summary result(s)."
                if result_count
                else "No relevant XML schema summary was returned."
            ),
            evidence=evidence,
            citations=citations,
            coverage={
                "selection_mode": normalized_selection_mode,
                "terminal": True,
                "result_count": result_count,
            },
            error=(
                None
                if result_count
                else "XML schema summary retrieval returned no relevant result."
            ),
        ))
    return envelopes


def build_failed_narrative_evidence_envelopes(
    narrative_sources,
    selection_mode,
    reason="narrative_retrieval_failed",
):
    """Build one scrubbed terminal failure for every narrative source in a failed cohort."""
    normalized_selection_mode = normalize_selection_mode(
        selection_mode,
        default=SELECTION_MODE_RELEVANCE,
    )
    normalized_reason = _truncate_utf8(
        str(reason or "narrative_retrieval_failed").strip().lower(),
        MIXED_SOURCE_TERMINAL_REASON_MAX_BYTES,
    )
    envelopes = []
    for source in list(narrative_sources or []):
        source = source if isinstance(source, dict) else {}
        document_id = str(source.get("document_id") or "").strip()
        if not document_id:
            continue
        envelopes.append(build_evidence_envelope(
            document_id=document_id,
            source_kind=SOURCE_KIND_NARRATIVE,
            engine=EVIDENCE_ENGINE_HYBRID_SEARCH,
            status=EVIDENCE_STATUS_FAILED,
            summary="Narrative evidence could not be retrieved for this source.",
            coverage={
                "selection_mode": normalized_selection_mode,
                "terminal": True,
                "reason": normalized_reason,
            },
            error="Narrative retrieval could not be completed.",
        ))
    return envelopes


def execute_tabular_evidence_sources(
    tabular_sources,
    execute_source,
    selection_mode,
    execute=True,
    cancel_requested=None,
    request_correlation_id=None,
    user_id=None,
):
    """Execute the existing tabular runner once per source and record what each read came to.

    ``execute_source`` may return a ``status``: ``pending`` for a source left to a background run,
    ``failed`` for one whose run could not start. Without one the read is completed.
    """
    normalized_selection_mode = normalize_selection_mode(
        selection_mode,
        default=SELECTION_MODE_RELEVANCE,
    )
    request_correlation_id = normalize_mixed_source_correlation_id(
        request_correlation_id
    )
    if execute and not callable(execute_source):
        raise TypeError("execute_source must be callable")

    envelopes = []
    completed_count = 0
    pending_count = 0
    failed_count = 0
    skipped_count = 0
    for raw_source in list(tabular_sources or []):
        raise_if_mixed_source_cancelled(
            cancel_requested,
            "tabular",
            request_correlation_id=request_correlation_id,
        )
        source = raw_source if isinstance(raw_source, dict) else {}
        document_id = str(source.get("document_id") or "").strip()
        if not document_id:
            continue

        if not execute:
            skipped_count += 1
            envelopes.append(build_evidence_envelope(
                document_id=document_id,
                source_kind=SOURCE_KIND_TABULAR,
                engine=EVIDENCE_ENGINE_TABULAR_TOOLS,
                status=EVIDENCE_STATUS_SKIPPED,
                summary=(
                    "Tabular computation was not run for this source, so its full table was "
                    "never read. Any indexed excerpt from this source contains only a "
                    "truncated schema preview of the first few rows. Do not derive counts, "
                    "totals, averages, minimums, maximums, trends, or any other numeric "
                    "conclusion from those preview rows. Call the tabular analysis action if "
                    "values from this source are required."
                ),
                coverage={
                    "selection_mode": normalized_selection_mode,
                    "terminal": True,
                    "reason": "narrative_only_request",
                },
            ))
            continue

        try:
            assert_evidence_available(source, user_id=user_id)
            raw_result = execute_source(source)
            assert_evidence_available(source, user_id=user_id)
            raise_if_mixed_source_cancelled(
                cancel_requested,
                "tabular",
                request_correlation_id=request_correlation_id,
            )
            result = raw_result if isinstance(raw_result, dict) else {}
            summary = str(result.get("summary") or "").strip()
            if not summary:
                raise ValueError("Tabular execution returned no bounded summary")
            status = str(result.get("status") or EVIDENCE_STATUS_COMPLETED).strip().lower()
            if status not in {EVIDENCE_STATUS_COMPLETED, EVIDENCE_STATUS_PENDING, EVIDENCE_STATUS_FAILED}:
                raise ValueError("Tabular execution returned an unsupported status")
            completed_count += status == EVIDENCE_STATUS_COMPLETED
            pending_count += status == EVIDENCE_STATUS_PENDING
            failed_count += status == EVIDENCE_STATUS_FAILED
            envelopes.append(build_evidence_envelope(
                document_id=document_id,
                source_kind=SOURCE_KIND_TABULAR,
                engine=EVIDENCE_ENGINE_TABULAR_TOOLS,
                status=status,
                summary=summary,
                evidence=result.get("evidence"),
                citations=result.get("citations"),
                generated_artifacts=result.get("generated_artifacts"),
                coverage={
                    "selection_mode": normalized_selection_mode,
                    "terminal": status != EVIDENCE_STATUS_PENDING,
                    **dict(result.get("coverage") or {}),
                    PROVENANCE_FIELD: source.get(PROVENANCE_FIELD),
                },
            ))
        except (MixedSourceCancellationError, ScreeningError):
            raise
        except Exception:
            failed_count += 1
            envelopes.append(build_evidence_envelope(
                document_id=document_id,
                source_kind=SOURCE_KIND_TABULAR,
                engine=EVIDENCE_ENGINE_TABULAR_TOOLS,
                status=EVIDENCE_STATUS_FAILED,
                summary="Tabular evidence could not be completed for this source.",
                coverage={
                    "selection_mode": normalized_selection_mode,
                    "terminal": True,
                },
                error="Tabular evidence could not be completed.",
            ))

    log_event(
        "[MIXED_SOURCE_CHAT_SEARCH] Tabular source execution reached terminal coverage.",
        extra={
            "selection_mode": normalized_selection_mode,
            "tabular_candidate_count": len(list(tabular_sources or [])),
            "tabular_completed_count": completed_count,
            "tabular_pending_count": pending_count,
            "tabular_failed_count": failed_count,
            "tabular_skipped_count": skipped_count,
            "request_correlation_id": request_correlation_id,
        },
        level=logging.INFO,
    )
    return envelopes


def _get_terminal_reason(status, source, envelope=None):
    """Return one bounded, non-sensitive reason for a terminal non-success state."""
    envelope = envelope if isinstance(envelope, dict) else {}
    coverage = envelope.get("coverage") if isinstance(envelope.get("coverage"), dict) else {}
    explicit_reason = str(coverage.get("reason") or "").strip().lower()
    if explicit_reason:
        return _truncate_utf8(explicit_reason, MIXED_SOURCE_TERMINAL_REASON_MAX_BYTES)
    if source.get("authorization_status") != AUTHORIZATION_STATUS_AUTHORIZED:
        return "source_unavailable"
    if source.get("source_kind") == SOURCE_KIND_UNSUPPORTED:
        return "unsupported_source"
    if status == EVIDENCE_STATUS_SKIPPED:
        return "bounded_policy_skip"
    if status == EVIDENCE_STATUS_PENDING:
        return "pending_durable_evidence"
    if status == EVIDENCE_STATUS_CANCELED:
        return "durable_work_canceled"
    if status == EVIDENCE_STATUS_PARTIAL:
        return "incomplete_native_coverage"
    if status == EVIDENCE_STATUS_FAILED:
        return "native_execution_failed"
    return None


def build_terminal_coverage_ledger(
    manifest,
    evidence_envelopes,
    max_handoff_envelopes=MIXED_SOURCE_HANDOFF_MAX_ENVELOPES,
):
    """Align one source state and bounded evidence item to each manifest source."""
    manifest_entries = [entry for entry in list(manifest or []) if isinstance(entry, dict)]
    raw_envelopes = [
        envelope
        for envelope in list(evidence_envelopes or [])
        if isinstance(envelope, dict)
    ]
    manifest_document_ids = {
        str(entry.get("document_id") or "").strip()
        for entry in manifest_entries
        if str(entry.get("document_id") or "").strip()
    }
    envelopes_by_document_id = {}
    unexpected_evidence_count = 0
    for envelope in raw_envelopes:
        document_id = str(envelope.get("document_id") or "").strip()
        if not document_id or document_id not in manifest_document_ids:
            unexpected_evidence_count += 1
            continue
        envelopes_by_document_id.setdefault(document_id, []).append(envelope)

    ledger_entries = []
    aligned_envelopes = []
    status_counts = {status: 0 for status in EVIDENCE_STATUSES}
    missing_coverage_violation_count = 0
    duplicate_evidence_count = 0
    evidence_omitted_count = 0

    for request_order, source in enumerate(manifest_entries):
        document_id = str(source.get("document_id") or "").strip()
        source_kind = str(source.get("source_kind") or SOURCE_KIND_UNRESOLVED).strip().lower()
        source_envelopes = envelopes_by_document_id.get(document_id, [])
        envelope = source_envelopes[0] if len(source_envelopes) == 1 else None
        reason = None

        if len(source_envelopes) > 1:
            status = EVIDENCE_STATUS_FAILED
            reason = "duplicate_terminal_evidence"
            duplicate_evidence_count += len(source_envelopes) - 1
            missing_coverage_violation_count += 1
        elif source.get("authorization_status") != AUTHORIZATION_STATUS_AUTHORIZED:
            status = EVIDENCE_STATUS_FAILED
            reason = "source_unavailable"
        elif source_kind == SOURCE_KIND_UNSUPPORTED:
            status = EVIDENCE_STATUS_SKIPPED
            reason = "unsupported_source"
        elif envelope is None:
            status = EVIDENCE_STATUS_FAILED
            reason = "missing_terminal_evidence"
            missing_coverage_violation_count += 1
        elif str(envelope.get("source_kind") or "").strip().lower() != source_kind:
            status = EVIDENCE_STATUS_FAILED
            reason = "evidence_identity_mismatch"
            missing_coverage_violation_count += 1
            envelope = None
        else:
            status = str(envelope.get("status") or "").strip().lower()
            if status not in EVIDENCE_STATUSES:
                status = EVIDENCE_STATUS_FAILED
                reason = "invalid_terminal_status"
                missing_coverage_violation_count += 1
                envelope = None
            else:
                reason = _get_terminal_reason(status, source, envelope=envelope)

        status_counts[status] += 1
        handoff_included = False
        coverage = (
            envelope.get("coverage")
            if isinstance(envelope, dict) and isinstance(envelope.get("coverage"), dict)
            else {}
        )
        generated_artifacts = (
            list(envelope.get("generated_artifacts") or [])
            if isinstance(envelope, dict)
            else []
        )
        generated_reference_present = any(
            isinstance(artifact, dict)
            and str(
                artifact.get("run_id")
                or artifact.get("export_run_id")
                or artifact.get("artifact_id")
                or artifact.get("id")
                or ""
            ).strip()
            for artifact in generated_artifacts
        )
        required_for_composition = coverage.get(
            "required_for_composition",
            source.get("required_for_composition"),
        )
        if required_for_composition is None:
            required_for_composition = bool(
                source.get("authorization_status") == AUTHORIZATION_STATUS_AUTHORIZED
                and source_kind in {SOURCE_KIND_TABULAR, SOURCE_KIND_NARRATIVE}
            )
        if envelope is not None:
            if len(aligned_envelopes) < max(0, int(max_handoff_envelopes)):
                aligned_envelopes.append(envelope)
                handoff_included = True
            else:
                evidence_omitted_count += 1

        source_role = str(
            source.get("comparison_role")
            or source.get("source_role")
            or source.get("role")
            or "selected"
        ).strip().lower() or "selected"
        ledger_entry = {
            "document_id": document_id,
            "scope": source.get("scope"),
            "scope_id": source.get("scope_id"),
            "source_version": source.get("source_version"),
            "source_kind": source_kind,
            "role": source_role,
            "request_order": request_order,
            "status": status,
            "reason": reason,
            "terminal": status != EVIDENCE_STATUS_PENDING,
            "required_for_composition": bool(required_for_composition),
            "native_engine": envelope.get("engine") if isinstance(envelope, dict) else None,
            "execution_contract": coverage.get("execution_contract") or source.get("execution_contract"),
            "generated_reference_present": generated_reference_present,
            "handoff_included": handoff_included,
        }
        ledger_entries.append(ledger_entry)

    partial_coverage = bool(
        status_counts[EVIDENCE_STATUS_PARTIAL]
        or status_counts[EVIDENCE_STATUS_PENDING]
        or status_counts[EVIDENCE_STATUS_CANCELED]
        or status_counts[EVIDENCE_STATUS_FAILED]
        or status_counts[EVIDENCE_STATUS_SKIPPED]
        or missing_coverage_violation_count
        or duplicate_evidence_count
        or unexpected_evidence_count
        or evidence_omitted_count
    )
    return {
        "entries": ledger_entries,
        "evidence_envelopes": aligned_envelopes,
        "requested_source_count": len(manifest_entries),
        "completed_source_count": status_counts[EVIDENCE_STATUS_COMPLETED],
        "pending_source_count": status_counts[EVIDENCE_STATUS_PENDING],
        "partial_source_count": status_counts[EVIDENCE_STATUS_PARTIAL],
        "failed_source_count": status_counts[EVIDENCE_STATUS_FAILED],
        "skipped_source_count": status_counts[EVIDENCE_STATUS_SKIPPED],
        "canceled_source_count": status_counts[EVIDENCE_STATUS_CANCELED],
        "successful_source_count": (
            status_counts[EVIDENCE_STATUS_COMPLETED]
            + status_counts[EVIDENCE_STATUS_PARTIAL]
        ),
        "missing_coverage_violation_count": missing_coverage_violation_count,
        "duplicate_evidence_count": duplicate_evidence_count,
        "unexpected_evidence_count": unexpected_evidence_count,
        "evidence_omitted_count": evidence_omitted_count,
        "partial_coverage": partial_coverage,
    }


def evaluate_mixed_source_mode_outcome(mode, coverage_ledger):
    """Apply the mixed-source reduction policy to one aggregate ledger."""
    normalized_mode = str(mode or "").strip().lower()
    if normalized_mode not in MIXED_SOURCE_MODES:
        raise ValueError(f"Unsupported mixed-source mode: {normalized_mode}")

    coverage_ledger = coverage_ledger if isinstance(coverage_ledger, dict) else {}
    entries = [
        entry
        for entry in list(coverage_ledger.get("entries") or [])
        if isinstance(entry, dict)
    ]
    successful_statuses = {EVIDENCE_STATUS_COMPLETED, EVIDENCE_STATUS_PARTIAL}
    successful_source_count = sum(
        str(entry.get("status") or "").strip().lower() in successful_statuses
        for entry in entries
    )
    pending_source_count = sum(
        str(entry.get("status") or "").strip().lower() == EVIDENCE_STATUS_PENDING
        for entry in entries
    )
    canceled_source_count = sum(
        str(entry.get("status") or "").strip().lower() == EVIDENCE_STATUS_CANCELED
        for entry in entries
    )
    partial_coverage = bool(coverage_ledger.get("partial_coverage"))
    should_reduce = successful_source_count > 0
    reason = None

    if normalized_mode == "compare":
        source_entry = next(
            (
                entry
                for entry in entries
                if str(entry.get("role") or "").strip().lower() in {"left", "source"}
            ),
            entries[0] if entries else None,
        )
        source_succeeded = bool(
            source_entry
            and str(source_entry.get("status") or "").strip().lower() in successful_statuses
        )
        target_entries = [entry for entry in entries if entry is not source_entry]
        successful_target_count = sum(
            str(entry.get("status") or "").strip().lower() in successful_statuses
            for entry in target_entries
        )
        should_reduce = source_succeeded and successful_target_count > 0
        if not source_succeeded:
            reason = "source_preparation_failed"
        elif not successful_target_count:
            reason = "no_target_prepared"
        partial_coverage = partial_coverage or successful_target_count < len(target_entries)

    if pending_source_count:
        should_reduce = False
        reason = "pending_required_evidence"

    all_sources_canceled = bool(canceled_source_count and canceled_source_count == len(entries))

    if not should_reduce:
        status = EVIDENCE_STATUS_FAILED
        reason = reason or (
            "required_evidence_canceled"
            if all_sources_canceled
            else "no_successful_source"
        )
        if pending_source_count:
            status = EVIDENCE_STATUS_PENDING
        elif all_sources_canceled:
            status = EVIDENCE_STATUS_CANCELED
    elif partial_coverage:
        status = EVIDENCE_STATUS_PARTIAL
    else:
        status = EVIDENCE_STATUS_COMPLETED

    return {
        "mode": normalized_mode,
        "status": status,
        "should_reduce": should_reduce,
        "successful_source_count": successful_source_count,
        "pending_source_count": pending_source_count,
        "canceled_source_count": canceled_source_count,
        "partial_coverage": partial_coverage,
        "reason": reason,
    }


def compare_reauthorized_source_manifests(execution_manifest, fresh_manifest):
    """Return aggregate canonical-identity and version differences for authorized sources."""
    fresh_by_document_id = {
        str(source.get("document_id") or "").strip(): source
        for source in list(fresh_manifest or [])
        if isinstance(source, dict) and str(source.get("document_id") or "").strip()
    }
    authorization_failure_count = 0
    source_version_changed_count = 0
    for source in list(execution_manifest or []):
        if (
            not isinstance(source, dict)
            or source.get("authorization_status") != AUTHORIZATION_STATUS_AUTHORIZED
        ):
            continue
        document_id = str(source.get("document_id") or "").strip()
        fresh_source = fresh_by_document_id.get(document_id) or {}
        same_canonical_identity = (
            fresh_source.get("authorization_status") == AUTHORIZATION_STATUS_AUTHORIZED
            and str(fresh_source.get("scope") or "").strip().lower()
            == str(source.get("scope") or "").strip().lower()
            and str(fresh_source.get("scope_id") or "").strip()
            == str(source.get("scope_id") or "").strip()
        )
        if not same_canonical_identity:
            authorization_failure_count += 1
            continue
        prior_version = source.get("source_version")
        fresh_version = fresh_source.get("source_version")
        if prior_version != fresh_version or source.get(PROVENANCE_FIELD) != fresh_source.get(PROVENANCE_FIELD):
            source_version_changed_count += 1
    return {
        "authorization_failure_count": authorization_failure_count,
        "source_version_changed_count": source_version_changed_count,
    }


def build_mixed_source_evidence_handoff(
    manifest,
    evidence_envelopes,
    selection_mode,
    mode=None,
    telemetry_settings=None,
    request_correlation_id=None,
    user_id=None,
    coverage_presentation="prose",
):
    """Build one bounded synthesis handoff from Phase 1 evidence envelopes."""
    normalized_selection_mode = normalize_selection_mode(
        selection_mode,
        default=SELECTION_MODE_RELEVANCE,
    )
    manifest_entries = [entry for entry in list(manifest or []) if isinstance(entry, dict)]
    assert_evidence_available([
        entry for entry in manifest_entries
        if entry.get("authorization_status") == AUTHORIZATION_STATUS_AUTHORIZED
    ], user_id=user_id)
    ledger = build_terminal_coverage_ledger(manifest_entries, evidence_envelopes)
    envelopes = list(ledger["evidence_envelopes"])
    source_coverage = []
    for source_index, (entry, ledger_entry) in enumerate(
        zip(manifest_entries, ledger["entries"]),
        start=1,
    ):
        if entry.get("authorization_status") != AUTHORIZATION_STATUS_AUTHORIZED:
            source_label = f"Unavailable selected source {source_index}"
        elif entry.get("source_kind") == SOURCE_KIND_UNSUPPORTED:
            source_label = str(entry.get("display_name") or f"Unsupported source {source_index}")
        else:
            source_label = str(entry.get("display_name") or f"Source {source_index}")
        source_coverage.append({
            "source": _truncate_utf8(source_label, 128),
            "source_kind": ledger_entry.get("source_kind"),
            "status": ledger_entry.get("status"),
            "reason": ledger_entry.get("reason"),
        })

    coverage = {
        "selection_mode": normalized_selection_mode,
        **{
            key: value
            for key, value in ledger.items()
            if key not in {"entries", "evidence_envelopes"}
        },
        "sources": source_coverage,
        "terminal_ledger": ledger["entries"],
    }
    prompt_terminal_ledger = []
    for entry, ledger_entry in zip(manifest_entries, ledger["entries"]):
        prompt_entry = dict(ledger_entry)
        if entry.get("authorization_status") != AUTHORIZATION_STATUS_AUTHORIZED:
            prompt_entry.update({
                "document_id": None,
                "scope": None,
                "scope_id": None,
                "source_version": None,
            })
        prompt_terminal_ledger.append(prompt_entry)
    prompt_coverage = dict(coverage)
    prompt_coverage["terminal_ledger"] = prompt_terminal_ledger
    payload = {
        "coverage": prompt_coverage,
        "evidence_envelopes": envelopes,
    }
    serialized_payload = json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if len(serialized_payload.encode("utf-8")) > MIXED_SOURCE_HANDOFF_MAX_BYTES:
        payload["evidence_envelopes"] = [
            {
                "document_id": envelope.get("document_id"),
                "source_kind": envelope.get("source_kind"),
                "engine": envelope.get("engine"),
                "status": envelope.get("status"),
                "summary": _truncate_utf8(envelope.get("summary"), 512),
                "coverage": {
                    "selection_mode": (envelope.get("coverage") or {}).get("selection_mode"),
                    "terminal": bool((envelope.get("coverage") or {}).get("terminal")),
                    "result_count": (envelope.get("coverage") or {}).get("result_count"),
                    "tool_call_count": (envelope.get("coverage") or {}).get("tool_call_count"),
                },
            }
            for envelope in envelopes
        ]
        payload["coverage"]["handoff_compacted"] = True
        payload["coverage"]["partial_coverage"] = True
        payload["coverage"]["evidence_compacted_count"] = len(envelopes)
        coverage["handoff_compacted"] = True
        coverage["partial_coverage"] = True
        coverage["evidence_compacted_count"] = len(envelopes)
        serialized_payload = json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if len(serialized_payload.encode("utf-8")) > MIXED_SOURCE_HANDOFF_MAX_BYTES:
        raise ValueError("Mixed-source evidence handoff exceeds its size bound")

    if coverage.get("pending_source_count"):
        partial_coverage_instruction = (
            "State clearly that required source evidence is still pending and do not treat pending sources as completed."
        )
    elif coverage["partial_coverage"]:
        partial_coverage_instruction = (
            "State clearly that source coverage was partial and identify unavailable authorized source labels."
        )
    else:
        partial_coverage_instruction = "Do not claim that selected sources were omitted."
    if coverage_presentation == "status":
        partial_coverage_instruction = (
            "The application shows source coverage separately from your answer. "
            "Do not append a generic Coverage note paragraph. Answer the supported parts concisely. "
            "If a requested fact is not supported, say so plainly without inventing it. "
            "When helpful, suggest the specific kind of document, clarification, time range, "
            "or other authorized source that would address the unanswered part. "
            "Do not claim an unsearched or inaccessible source was checked."
        )
    if mode:
        emit_mixed_source_coverage_telemetry(
            telemetry_settings,
            mode,
            coverage,
            request_correlation_id=request_correlation_id,
        )
    return {
        "role": "system",
        "content": (
            "Use the mixed-source evidence handoff below with the other bounded narrative excerpts "
            "and computed tabular results. Synthesize one answer. Preserve narrative source citations "
            "and tabular tool citations; do not convert computed table facts into unsupported narrative claims. "
            "Copy each citation value written as (Source: <name>, Page|Sheet|Location: <where>) [#<id>] "
            "verbatim right after the claim it supports, and never invent, renumber or alter one. "
            "When selection_mode is selected, current selected-source evidence supersedes prior document "
            "grounding; do not use prior source claims to fill missing current coverage. "
            "This handoff is your starting evidence, not your only means of gathering evidence: if you have "
            "actions available and this handoff does not contain what the question needs, call the appropriate "
            "action to obtain it and reason over the handoff and the action results together before answering. "
            "Never derive numeric conclusions from an indexed preview of a tabular source whose evidence status "
            "is not completed; obtain those values from a computed tabular result instead. "
            f"{M365_ANSWER_STYLE_INSTRUCTIONS} "
            f"{partial_coverage_instruction}\n\n{serialized_payload}"
        ),
        "mixed_source_coverage": coverage,
        "evidence_status": build_mixed_source_evidence_status(
            manifest_entries, ledger["entries"], envelopes,
            partial=bool(coverage.get("partial_coverage")),
        ),
        "evidence_envelopes": list(payload["evidence_envelopes"]),
    }
