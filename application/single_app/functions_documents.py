# functions_documents.py that has some changes I need to merge into Development

import re
import shutil
import subprocess
import time
import traceback
import zipfile
import hashlib
from functools import partial
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from io import BytesIO
from flask import make_response
from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceExistsError
from azure.storage.blob import ContentSettings
from blob_container_readiness import create_missing_blob_container
from content_screening.contracts import (
    ContentUnit,
    SCREENING_EXEMPTION_FIELD,
    SCREENING_FIELD,
    DocumentHeldError,
    ScreeningConflictError,
    ScreeningError,
    ScreeningValidationError,
    document_is_available,
    is_generated_screening_exempt,
    require_document_available,
    subject_from_document,
)
from content_screening.access import (
    assert_document_available,
    assert_document_chunks_available,
    public_document_payload,
    read_available_document_bytes,
)
from content_screening.extraction import (
    current_extraction,
    is_publication,
)
from content_screening.storage import ScreeningStorage
from content_screening.service import (
    document_requires_screening,
    initial_document_marker,
    prepare_document_deletion,
    prepare_document_upload,
    process_screened_upload,
    reprocess_document,
    validate_screened_metadata_update,
)
from config import *
from functions_appinsights import log_event
from functions_geojson import (
    GeoJsonValidationError,
    build_geojson_chunks,
    load_geojson_file,
    summarize_geojson,
)
from functions_document_status import (
    is_document_processing_complete,
    is_document_processing_failure,
    resolve_metadata_completion_status,
)
from document_chunk_counts import (
    INDEXED_CHUNK_COUNT_VERSION_FIELD,
    begin_chunk_tracking,
    chunk_count_for_response,
    count_indexed_chunks,
    end_chunk_tracking,
    record_chunk_deletions,
    record_chunk_uploads,
    remember_verified_chunk_count,
)
from document_metadata_identity import document_family_identity
from functions_document_provenance import (
    ORIGIN_FIELD_NAMES,
    ORIGIN_KIND_FIELD,
    DocumentOriginError,
    apply_document_provenance,
    remember_document_origin_summary,
    validate_origin,
)
from functions_artifact_publication_readiness import (
    PUBLICATION_BINDING, begin_publication_processing, finish_publication_processing,
)
from functions_ai_connections import require_model_capability
from functions_embedding_compatibility import active_embedding_profile, prepare_embedding_search_documents
from functions_model_capabilities import is_vision_capable_model
from functions_document_access_index import (
    DOCUMENT_ACCESS_SCOPE_GROUP,
    DOCUMENT_ACCESS_SCOPE_PERSONAL,
    DOCUMENT_ACCESS_SCOPE_PUBLIC,
    delete_document_access_index_for_document_fail_open,
    is_document_access_shadow_validation_enabled,
    query_items_with_cosmos_diagnostics,
    sync_document_access_index_for_document_fail_open,
    validate_document_access_index_shadow,
)
from functions_data_management_search_write_fence import (
    DataManagementSearchWritesFrozenError,
    hold_data_management_search_write_slot,
)
from functions_group_document_projection_fence import (
    GROUP_DOCUMENT_PROJECTION_WRITER,
    GroupDocumentProjectionConflict,
    assert_group_document_source_writable,
    hold_group_document_projection,
)
from utils_cache import (
    invalidate_group_search_cache,
    invalidate_personal_search_cache,
    invalidate_public_workspace_search_cache,
)
from functions_visio import build_visio_page_markdown, parse_vsdx_pages
from functions_onenote import ONENOTE_MAX_CHUNKS, OneNoteExtractionError, extract_onenote
from functions_content import *
from functions_office_media import (
    extract_office_embedded_images_with_diagnostics,
    format_word_comment_block,
    strip_appended_word_comments,
)
from functions_accessibility import (
    build_word_chunk_accessibility_items,
    extract_office_accessibility_metadata,
    extract_pdf_accessibility_metadata,
    format_accessibility_metadata_for_chat,
    format_pdf_page_annotation_block,
    format_pptx_comment_block,
)
from functions_excel_accessibility import build_excel_evidence_chunks
from excel_workbook_reader import ExcelWorkbookReader
from functions_excel_inventory import (
    EXCEL_INVENTORY_FIELD,
    clear_excel_inventory_cache,
    persist_excel_inventory,
)
from functions_document_transform_sources import (
    OFFICE_REFERENCE_MIME_TYPES,
    TEMPLATE_EXTENSIONS,
    native_template_pages,
)
from functions_content_understanding import analyze_image_with_content_understanding
from functions_settings import *
from functions_search import *
from functions_logging import *
from functions_authentication import *
from functions_debug import *
from functions_keyvault import SecretReturnType, keyvault_model_endpoint_get_helper
from functions_model_endpoint_identity_header import build_model_endpoint_identity_headers
from functions_model_endpoint_runtime import (
    MODEL_ENDPOINT_PROVIDER_ALLOWLIST,
    build_model_endpoint_sync_chat_client,
    resolve_model_endpoint_from_context,
)
from functions_model_endpoint_urls import routing_schema_version
from functions_xsd_schema import (
    ERR_COMPILE_FAILED,
    ERR_DEPENDENCY_LOCATIONLESS_IMPORT,
    ERR_DEPENDENCY_MISSING,
    ERR_DEPENDENCY_MISSING_LOCATION,
    ERR_DEPENDENCY_NAMESPACE_MISMATCH,
    ERR_DEPENDENCY_UNUSED_SOURCE,
    XSD_DIALECT_ID,
    XSD_PROFILE_ID,
    XSD_VALIDATOR_ID,
    XsdSchemaError,
    build_xsd_generation_guidance,
    compile_xsd_graph,
    inspect_xsd_bytes,
    normalize_xsd_logical_path,
    resolve_xsd_dependency_path,
    summarize_xsd_inspection,
    validate_xml_bytes,
)
from functions_model_endpoint_types import (
    find_enabled_model_endpoint_for_model_name,
    get_model_endpoint_api_type,
    resolve_model_endpoint_request_model,
)
from functions_tabular_csv_query import read_tabular_csv
from model_endpoint_clients import MODEL_ENDPOINT_PROTOCOL_AZURE_OPENAI, infer_model_endpoint_protocol
import azure.cognitiveservices.speech as speechsdk
from functions_route_errors import log_route_exception

_AUDIO_RUNTIME_CAPABILITIES_CACHE = None


class DocumentSearchAclProjectionDeferredError(RuntimeError):
    """Raised when an authorization-reducing Search ACL update must be retried safely."""


class DocumentSearchAclProjectionError(RuntimeError):
    """Raised when a Search ACL update failed, so the access change was not saved."""


class DocumentSearchSyncLeaseLostError(RuntimeError):
    """Raised when another worker took over a document's search metadata sync lease."""


class DocumentMutationPropagationError(RuntimeError):
    """The source changed, but a required downstream projection needs repair."""

    def __init__(self, message, *, deleted_document_ids=(), search_writes_frozen=False):
        super().__init__(message)
        self.deleted_document_ids = list(deleted_document_ids)
        # True when the projection waits only on a Data Management migration's Search write freeze.
        self.search_writes_frozen = bool(search_writes_frozen)


class DocumentRevisionDeleteError(RuntimeError):
    """A revision-family deletion stopped after removing some source records."""

    def __init__(self, deleted_document_ids):
        super().__init__("Some document revisions could not be deleted. Refresh before retrying.")
        self.deleted_document_ids = list(deleted_document_ids)


class XsdIngestionCapabilityError(RuntimeError):
    """Raised when an XSD cannot be accepted without exact-source storage."""

    def __init__(self, public_message, *, code, http_status):
        super().__init__(public_message)
        self.code = code
        self.http_status = http_status


MARKDOWN_ORDERED_DICT_MUTATION_MESSAGE = "OrderedDict mutated during iteration"
MARKDOWN_ORDERED_DICT_RETRY_ATTEMPTS = 2
MARKDOWN_ORDERED_DICT_RETRY_DELAY_SECONDS = 0.5


def _search_indexing_results_succeeded(results):
    """Return whether Azure AI Search acknowledged every requested document mutation."""
    normalized_results = list(results or [])
    return bool(normalized_results) and all(
        bool(
            result.get("succeeded", result.get("status", False))
            if isinstance(result, dict) else
            getattr(result, "succeeded", getattr(result, "status", False))
        )
        for result in normalized_results
    )


def _execute_document_search_write(
    search_client, operation_name, *args, group_id=None, document_id=None, document_version=None, **kwargs,
):
    """Serialize bounded target Search writes with an active Data Management migration fence."""
    kwargs.update({
        "connection_timeout": 30,
        "read_timeout": 30,
        "retry_total": 0,
    })
    documents = kwargs.get("documents")
    if documents is None and args:
        documents = args[0]
    vector_write = operation_name in ("upload_documents", "merge_or_upload_documents") and any(
            isinstance(document, dict) and document.get("embedding") is not None
            for document in documents or []
    )
    slot_options = {}
    if vector_write:
        slot_options["embedding_profile_id"] = next(
            (getattr(document.get("embedding"), "profile_id", None) for document in documents if document.get("embedding") is not None),
            None,
        )
    if group_id is not None and not document_id:
        raise GroupDocumentProjectionConflict("The group projection has no document identity.")
    projection = (
        hold_group_document_projection(
            cosmos_group_documents_container, document_id, group_id,
            expected_version=document_version, log=log_event,
        ) if group_id is not None else nullcontext(None)
    )
    with hold_data_management_search_write_slot(cosmos_data_management_jobs_container, **slot_options):
        if vector_write:
            prepare_embedding_search_documents(search_client, documents)
        with projection as current:
            if current is not None:
                allowed = set(current.get("shared_group_ids") or [])
                for payload in documents or []:
                    if not isinstance(payload, dict):
                        raise GroupDocumentProjectionConflict("The group projection payload is invalid.")
                    if payload.get("document_id", document_id) != document_id:
                        raise GroupDocumentProjectionConflict("The group projection targets another document.")
                    if "shared_group_ids" in payload:
                        payload["shared_group_ids"] = [
                            entry for entry in payload["shared_group_ids"] or [] if entry in allowed
                        ]
                    if current.get("is_current_version") is False and "group_id" in payload:
                        payload["group_id"] = _build_archived_scope_value(group_id)
                        payload["shared_group_ids"] = []
            results = list(getattr(search_client, operation_name)(*args, **kwargs))
            if vector_write:
                record_chunk_uploads(search_client, documents, results)
            if operation_name == "delete_documents":
                record_chunk_deletions(
                    search_client, (document["id"] for document in documents), results,
                )
    if not _search_indexing_results_succeeded(results):
        raise RuntimeError(
            f"Azure AI Search did not acknowledge every {operation_name} document mutation."
        )
    return results

def allowed_file(filename, allowed_extensions=None):
    if not allowed_extensions:
        allowed_extensions = ALLOWED_EXTENSIONS
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in allowed_extensions


def _normalize_model_endpoint_selection(selection):
    if not isinstance(selection, dict):
        selection = {}

    return {
        "endpoint_id": str(selection.get("endpoint_id") or "").strip(),
        "model_id": str(selection.get("model_id") or "").strip(),
        "provider": str(selection.get("provider") or "").strip().lower(),
    }


def _resolve_model_endpoint_authority(auth_settings):
    management_cloud = str(auth_settings.get("management_cloud") or "public").lower()
    if management_cloud == "government":
        return "https://login.microsoftonline.us"
    if management_cloud == "custom":
        custom_authority = auth_settings.get("custom_authority") or ""
        return custom_authority.strip() or None
    return None


def _resolve_model_endpoint_scope(provider, auth_settings, endpoint=None):
    custom_scope = str(auth_settings.get("foundry_scope") or "").strip()
    if custom_scope:
        return custom_scope

    normalized_provider = str(provider or "aoai").lower()
    if normalized_provider not in ("aifoundry", "new_foundry"):
        return cognitive_services_scope

    management_cloud = str(auth_settings.get("management_cloud") or "public").lower()
    if management_cloud in ("government", "usgovernment", "usgov"):
        return "https://ai.azure.us/.default"
    if management_cloud == "china":
        return "https://ai.azure.cn/.default"
    if management_cloud == "germany":
        return "https://ai.azure.de/.default"

    endpoint_value = str(endpoint or "").lower()
    if "azure.us" in endpoint_value:
        return "https://ai.azure.us/.default"
    if "azure.cn" in endpoint_value:
        return "https://ai.azure.cn/.default"
    if "azure.de" in endpoint_value:
        return "https://ai.azure.de/.default"

    return "https://ai.azure.com/.default"


def _build_model_endpoint_client(
    auth_settings,
    provider,
    endpoint,
    api_version,
    deployment_name,
    *,
    api_type='',
    anthropic_version='',
    allow_private_custom_endpoints=False,
    settings=None,
    endpoint_config=None,
    identity_context=None,
    resolved_route=None,
    model_id='',
):
    client, _ = build_model_endpoint_sync_chat_client(
        auth_settings,
        provider,
        endpoint,
        api_version,
        deployment_name=deployment_name,
        api_type=api_type,
        anthropic_version=anthropic_version,
        allow_private_custom_endpoints=allow_private_custom_endpoints,
        allow_insecure_custom_endpoints=(settings or {}).get('allow_insecure_custom_model_endpoints') is True,
        custom_endpoint_ca_bundle_path=str((settings or {}).get('custom_model_endpoint_ca_bundle_path') or ''),
        settings=settings,
        endpoint_config=endpoint_config,
        identity_context=identity_context,
        resolved_route=resolved_route,
        model_id=model_id,
    )
    return client


def _build_model_endpoint_client_for_model(
    settings,
    endpoint_cfg,
    model_id,
    *,
    fallback_endpoint_id='',
    fallback_provider='',
    purpose_label='model',
    identity_context=None,
):
    """Build a sync chat client for one model on a configured AI connection.

    Finds the model by id and re-checks that it may serve chat requests before any of the
    connection's Key Vault secrets are resolved, then validates the provider and connection
    details. ``purpose_label`` names the feature in error messages, which never include secrets.

    Returns ``(client, request_model)``.
    """
    models = endpoint_cfg.get("models", []) or []
    model_cfg = next((m for m in models if m.get("id") == model_id), None)
    if not model_cfg:
        raise LookupError(f"Selected {purpose_label} model could not be found on the endpoint.")
    provider = str(endpoint_cfg.get("provider") or fallback_provider or "aoai").lower()
    require_model_capability(model_cfg, provider=provider)

    resolved_route = None
    if routing_schema_version(endpoint_cfg) == 2:
        identity = (
            identity_context if isinstance(identity_context, dict) else {}
        )
        endpoint_cfg = resolve_model_endpoint_from_context(
            settings,
            {
                "routing_schema_version": 2,
                "scope_type": "global",
                "scope_id": "global",
                "endpoint_id": (
                    endpoint_cfg.get("id") or fallback_endpoint_id
                ),
                "model_id": model_id,
                "user_id": str(identity.get("user_id") or "").strip(),
            },
            authorize=True,
        )
        if not isinstance(endpoint_cfg, dict):
            raise LookupError(
                f"Selected {purpose_label} endpoint could not be authorized."
            )
        resolved_route = endpoint_cfg.get("_resolved_route")
        if not isinstance(resolved_route, dict):
            raise ValueError(
                f"Selected {purpose_label} route could not be resolved."
            )
    else:
        endpoint_cfg = keyvault_model_endpoint_get_helper(
            endpoint_cfg,
            endpoint_cfg.get("id") or fallback_endpoint_id,
            scope="global",
            return_type=SecretReturnType.VALUE,
        )

    connection = endpoint_cfg.get("connection", {}) or {}
    auth_settings = endpoint_cfg.get("auth", {}) or {}
    deployment = (
        resolved_route["request_model"]
        if resolved_route
        else resolve_model_endpoint_request_model(endpoint_cfg, model_cfg)
    )
    endpoint = str(connection.get("endpoint") or "").strip()
    api_version = str(
        resolved_route["api_version"]
        if resolved_route
        else connection.get("openai_api_version")
        or connection.get("api_version")
        or ""
    ).strip()
    api_type = (
        resolved_route["api_type"]
        if resolved_route
        else get_model_endpoint_api_type(endpoint_cfg)
    )
    anthropic_version = str(
        resolved_route["anthropic_version"]
        if resolved_route
        else connection.get("anthropic_version")
        or ""
    ).strip()
    runtime_protocol = (
        resolved_route["protocol"]
        if resolved_route
        else infer_model_endpoint_protocol(
            provider, endpoint, deployment, api_type
        )
    )

    if provider not in MODEL_ENDPOINT_PROVIDER_ALLOWLIST:
        raise ValueError(f"Selected {purpose_label} provider '{provider}' is not supported.")
    if not endpoint or not deployment or (
        runtime_protocol == MODEL_ENDPOINT_PROTOCOL_AZURE_OPENAI and not api_version
    ):
        raise ValueError(f"Selected {purpose_label} endpoint is incomplete.")

    return _build_model_endpoint_client(
        auth_settings,
        provider,
        endpoint,
        api_version,
        deployment,
        api_type=api_type,
        anthropic_version=anthropic_version,
        allow_private_custom_endpoints=bool(
            settings.get("allow_private_custom_model_endpoints", False)
        ),
        settings=settings,
        endpoint_config=endpoint_cfg,
        identity_context=identity_context,
        resolved_route=resolved_route,
        model_id=model_id,
    ), deployment


def resolve_vision_model_endpoint(settings, vision_model):
    """Return the enabled AI connection and model that serve the configured vision model.

    The vision model setting stores a model name and, when configured through V2 Admin
    Settings, a structured ``multimodal_vision_model_selection`` reference. When an explicit
    selection reference matches the active vision model, it resolves that exact connection
    and model (and raises if the selected connection or model is missing or disabled).
    Otherwise, the model name is matched against enabled endpoints and models when
    multi-endpoint models are enabled. Returns ``(endpoint, model)`` from the normalized
    endpoint list, or ``(None, None)`` when the legacy GPT connection should be used instead.
    """
    settings = settings or {}
    if not settings.get("enable_multi_model_endpoints", False):
        return None, None

    requested_name = str(vision_model or "").strip()
    if not requested_name:
        return None, None

    endpoints, _ = normalize_model_endpoints(settings.get("model_endpoints", []) or [])
    selection = _normalize_model_endpoint_selection(
        settings.get("multimodal_vision_model_selection")
    )
    stored_vision_model = str(settings.get("multimodal_vision_model") or "").strip()
    if (
        (selection["endpoint_id"] or selection["model_id"])
        and (not stored_vision_model or requested_name == stored_vision_model)
    ):
        endpoint_cfg = next(
            (e for e in endpoints if e.get("id") == selection["endpoint_id"]),
            None,
        )
        if not endpoint_cfg:
            raise LookupError("Selected vision endpoint could not be found.")
        if not endpoint_cfg.get("enabled", True):
            raise ValueError("Selected vision endpoint is disabled.")
        models = endpoint_cfg.get("models", []) or []
        model_cfg = next(
            (m for m in models if m.get("id") == selection["model_id"]),
            None,
        )
        if not model_cfg:
            raise LookupError("Selected vision model could not be found on the endpoint.")
        if not model_cfg.get("enabled", True):
            raise ValueError("Selected vision model is disabled.")
        return endpoint_cfg, model_cfg

    return find_enabled_model_endpoint_for_model_name(endpoints, requested_name)


def resolve_metadata_extraction_client(settings, identity_context=None):
    """Resolve the metadata extraction chat client and request model from configured settings."""
    selection = _normalize_model_endpoint_selection(settings.get("metadata_extraction_model_selection"))

    if (
        settings.get("enable_multi_model_endpoints", False)
        and (selection["endpoint_id"] or selection["model_id"])
    ):
        endpoints, _ = normalize_model_endpoints(settings.get("model_endpoints", []) or [])
        endpoint_cfg = next((e for e in endpoints if e.get("id") == selection["endpoint_id"]), None)
        if not endpoint_cfg:
            raise LookupError("Selected metadata extraction endpoint could not be found.")
        if not endpoint_cfg.get("enabled", True):
            raise ValueError("Selected metadata extraction endpoint is disabled.")

        return _build_model_endpoint_client_for_model(
            settings,
            endpoint_cfg,
            selection["model_id"],
            fallback_endpoint_id=selection["endpoint_id"],
            purpose_label="metadata extraction",
            identity_context=identity_context,
        )

    gpt_model = settings.get('metadata_extraction_model')
    if not gpt_model:
        raise ValueError("No metadata extraction model is selected.")

    if settings.get("enable_multi_model_endpoints", False):
        endpoints, _ = normalize_model_endpoints(settings.get("model_endpoints", []) or [])
        endpoint_cfg, model_cfg = find_enabled_model_endpoint_for_model_name(endpoints, gpt_model)
        if endpoint_cfg and model_cfg:
            return _build_model_endpoint_client_for_model(
                settings,
                endpoint_cfg,
                model_cfg.get("id"),
                fallback_endpoint_id=str(endpoint_cfg.get("id") or ""),
                purpose_label="metadata extraction",
                identity_context=identity_context,
            )

    extra_headers = build_model_endpoint_identity_headers(settings, identity_context=identity_context)
    if settings.get('enable_gpt_apim', False):
        return AzureOpenAI(
            api_version=settings.get('azure_apim_gpt_api_version'),
            azure_endpoint=settings.get('azure_apim_gpt_endpoint'),
            api_key=settings.get('azure_apim_gpt_subscription_key'),
            default_headers=extra_headers or None,
        ), gpt_model

    if settings.get('azure_openai_gpt_authentication_type') == 'managed_identity':
        token_provider = get_bearer_token_provider(
            DefaultAzureCredential(),
            cognitive_services_scope
        )
        return AzureOpenAI(
            api_version=settings.get('azure_openai_gpt_api_version'),
            azure_endpoint=settings.get('azure_openai_gpt_endpoint'),
            azure_ad_token_provider=token_provider,
            default_headers=extra_headers or None,
        ), gpt_model

    return AzureOpenAI(
        api_version=settings.get('azure_openai_gpt_api_version'),
        azure_endpoint=settings.get('azure_openai_gpt_endpoint'),
        api_key=settings.get('azure_openai_gpt_key'),
        default_headers=extra_headers or None,
    ), gpt_model


_resolve_metadata_extraction_client = resolve_metadata_extraction_client


ARCHIVED_SCOPE_PREFIX = "__archived__::"
CURRENT_ALIAS_BLOB_PATH_MODE = "current_alias"
ARCHIVED_REVISION_BLOB_PATH_MODE = "archived_revision"
CHAT_UPLOAD_WORKSPACE_TAG = "conversations"
TAG_COLOR_PATTERN = re.compile(r'^#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')
DI_SELECTION_MARK_PATTERNS = (
    "Selection marks detected:",
    "\u2612",
    "\u2610",
    ":selected:",
    ":unselected:",
    "selected selection mark",
    "unselected selection mark",
)
DI_MARKDOWN_TABLE_SEPARATOR_PATTERN = re.compile(r'(?m)^\s*\|(?:\s*:?-{3,}:?\s*\|)+\s*$')
DI_MARKDOWN_TABLE_ROW_PATTERN = re.compile(r'(?m)^\s*\|.+\|\s*$')
# Document Intelligence Layout emits figures as markdown <figure> blocks or image tags. Auto mode
# treats them as a signal that Enhanced extraction is worth the extra cost, because Content
# Understanding is the only engine that describes figures.
DI_MARKDOWN_FIGURE_PATTERN = re.compile(r'(<figure\b|</figure>|!\[[^\]]*\]\()', re.IGNORECASE)
# Document Intelligence Layout emits page numbers and page breaks as markdown comments, for example
# <!-- PageNumber="J" -->. They annotate the page rather than carry its text, so an image whose OCR
# output is only these annotations has no text worth indexing on its own. Header and footer comments
# are deliberately not matched, because their quoted values are the recognized text itself.
DI_MARKDOWN_PAGE_ANNOTATION_PATTERN = re.compile(
    r'<!--\s*(?:PageNumber\s*=\s*"[^"]*"|PageBreak)\s*-->',
    re.IGNORECASE,
)
VISION_ANALYSIS_CONTENT_FIELDS = ('description', 'objects', 'text', 'analysis')
# Marks the single chunk saved for an image that has no OCR text but does have an AI vision
# description, so the save loop keeps it and save_chunks indexes the description on its own.
VISION_DESCRIPTION_ONLY_CHUNK_FLAG = 'vision_description_only'
# Budget for image content merged into an existing chunk. The limit is the embedding character
# budget, so a merged chunk can never grow past what the embedding endpoint accepts.
OFFICE_IMAGE_MERGE_MIN_CHAR_LIMIT = 4000
OFFICE_IMAGE_MERGE_FALLBACK_CHAR_LIMIT = int(
    EMBEDDING_CONTEXT_FALLBACK_TOKENS * EMBEDDING_CHUNK_UTILIZATION * EMBEDDING_CHARS_PER_TOKEN
)


def is_pdf_file_name(file_name):
    """Return True when the file name points to a PDF document."""
    return str(file_name or '').lower().endswith('.pdf')


def is_pdf_or_image_file_name(file_name):
    """Return True when the file name points to a PDF or configured image type."""
    normalized_file_name = str(file_name or '').lower()
    if normalized_file_name.endswith('.pdf'):
        return True
    return any(normalized_file_name.endswith(f'.{ext}') for ext in IMAGE_EXTENSIONS)


def _build_document_intelligence_page_range(sample_pages, total_pages=0):
    sample_count = normalize_document_intelligence_auto_sample_pages(sample_pages)
    if total_pages and total_pages > 0:
        sample_count = min(sample_count, total_pages)
    return "1" if sample_count == 1 else f"1-{sample_count}"


def _get_document_intelligence_auto_layout_reason(sampled_pages):
    sampled_text = "\n\n".join(
        str(page.get('content', '') or '')
        for page in sampled_pages or []
        if isinstance(page, dict)
    )
    if not sampled_text.strip():
        return ''

    sampled_text_lower = sampled_text.lower()
    if any(marker.lower() in sampled_text_lower for marker in DI_SELECTION_MARK_PATTERNS):
        return 'selection marks or checkbox states detected in the sampled pages'
    if DI_MARKDOWN_TABLE_ROW_PATTERN.search(sampled_text) and DI_MARKDOWN_TABLE_SEPARATOR_PATTERN.search(sampled_text):
        return 'table structure detected in the sampled pages'
    if DI_MARKDOWN_FIGURE_PATTERN.search(sampled_text):
        return 'figures or images detected in the sampled pages'
    return ''


def _analyze_single_embedded_image(image_path, extraction_engine, image_extraction_mode, settings):
    """Analyze one extracted Office image with the active engine and return its text."""
    if extraction_engine == EXTRACTION_ENGINE_CONTENT_UNDERSTANDING:
        return analyze_image_with_content_understanding(image_path, settings=settings)

    image_pages = extract_content_with_azure_di(image_path, extraction_mode=image_extraction_mode)
    return "\n\n".join(
        str(page.get('content', '') or '').strip()
        for page in image_pages or []
        if isinstance(page, dict) and str(page.get('content', '') or '').strip()
    ).strip()


def _describe_embedded_image_skips(diagnostics):
    """Render skip counts as a short, admin-readable explanation."""
    reasons = diagnostics.get('skipped_reasons') or {}
    if not reasons:
        return ''
    friendly = {
        'below_minimum_pixels': 'too small',
        'below_minimum_bytes': 'too small',
        'duplicate_image': 'duplicates',
        'unsupported_format': 'unsupported format',
        'unreadable_image': 'unreadable',
        'unreadable_or_oversized': 'unreadable or oversized',
        'per_document_cap_reached': 'over the per-document cap',
        'write_failed': 'could not be written',
        'unsafe_entry_name': 'unsafe file name',
    }
    parts = []
    for reason, count in sorted(reasons.items(), key=lambda item: -item[1]):
        label = friendly.get(reason, reason.replace('_', ' '))
        parts.append(f"{count} {label}")
    return ", ".join(parts)


def _build_office_embedded_image_chunks(
    file_path,
    settings,
    update_callback,
    native_media_metadata=None,
):
    """Analyze images embedded in an Office file and return placeable content blocks.

    Neither engine describes figures inside Office files, so the images are pulled out of the
    package and analyzed individually with whichever engine backs the admin's selected mode. Each
    result carries the position metadata needed to merge it back into the chunk it came from,
    rather than being appended to the end of the document.

    Returns ``(image_blocks, analyzed_count, extraction_engine, total_body_words)``.
    """
    if not settings.get('enable_office_embedded_image_analysis', True):
        return [], 0, EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE, 0

    min_pixels = normalize_office_embedded_image_min_pixels(
        settings.get('office_embedded_image_min_pixels')
    )
    max_images = normalize_office_embedded_image_max_per_document(
        settings.get('office_embedded_image_max_per_document')
    )
    if max_images <= 0:
        return [], 0, EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE, 0

    # Embedded images are images, so they follow the image side of the admin's configured mode.
    admin_extraction_mode = get_effective_document_intelligence_pdf_image_extraction_mode(settings)
    image_extraction_mode = 'read' if admin_extraction_mode == 'read' else 'layout'
    extraction_engine, _ = _resolve_extraction_engine_for_mode(image_extraction_mode, settings)

    chunks = []
    analyzed_count = 0
    temp_image_dir = None
    total_body_words = 0

    try:
        temp_image_dir = tempfile.mkdtemp(prefix='office_images_')
        extra_arguments = {"native_media_metadata": native_media_metadata} if native_media_metadata is not None else {}
        embedded_images, image_diagnostics = extract_office_embedded_images_with_diagnostics(
            file_path,
            temp_image_dir,
            min_pixels=min_pixels,
            max_images=max_images,
            **extra_arguments,
        )

        candidate_count = image_diagnostics.get('candidates', 0)
        total_body_words = image_diagnostics.get('total_body_words', 0)
        if not embedded_images:
            # Say so explicitly. Otherwise "no images in this file" and "images found but all
            # skipped" look identical in the workspace log, which is the common confusion.
            if candidate_count:
                skip_summary = _describe_embedded_image_skips(image_diagnostics)
                update_callback(
                    status=(
                        f"Found {candidate_count} embedded image(s), none analyzable"
                        + (f" ({skip_summary})" if skip_summary else "")
                    ),
                    office_embedded_image_count=0,
                    office_embedded_image_candidates=candidate_count,
                    office_embedded_image_skipped=image_diagnostics.get('skipped', 0),
                )
                log_event(
                    f"[OFFICE_EMBEDDED_IMAGES] {os.path.basename(file_path)}: "
                    f"{candidate_count} candidate(s), none analyzable. {image_diagnostics}",
                    level=logging.WARNING,
                )
            else:
                update_callback(
                    status="No embedded images found in this document",
                    office_embedded_image_count=0,
                    office_embedded_image_candidates=0,
                )
            return [], 0, extraction_engine, total_body_words

        engine_label = (
            "Content Understanding"
            if extraction_engine == EXTRACTION_ENGINE_CONTENT_UNDERSTANDING
            else "Document Intelligence"
        )
        total_images = len(embedded_images)
        update_callback(
            status=f"Analyzing {total_images} of {candidate_count} embedded image(s) with {engine_label}..."
        )

        for image_index, embedded_image in enumerate(embedded_images, start=1):
            update_callback(
                status=f"Analyzing embedded image {image_index} of {total_images} with {engine_label}..."
            )
            try:
                analysis_text = _analyze_single_embedded_image(
                    embedded_image['path'],
                    extraction_engine,
                    image_extraction_mode,
                    settings,
                )
            except Exception as image_error:
                if current_extraction() is not None:
                    raise ScreeningError(code="screening_embedded_image_failed") from image_error
                log_event(
                    f"[OFFICE_EMBEDDED_IMAGES] Failed to analyze {embedded_image.get('name')}: {image_error}",
                    level=logging.WARNING,
                )
                analysis_text = ''

            # Text drawn inside a vector diagram is recovered during rasterization, so a figure
            # still contributes searchable labels even when the engine returns nothing.
            embedded_text = str(embedded_image.get('embedded_text') or '').strip()
            body_parts = []
            if analysis_text:
                body_parts.append(analysis_text)
            if embedded_text and embedded_text not in analysis_text:
                body_parts.append(f"Text labels in this figure:\n{embedded_text}")

            if not body_parts:
                continue

            alt_text = str(embedded_image.get('alt_text') or '').strip()
            title_text = str(embedded_image.get('title_text') or '').strip()
            is_decorative = bool(embedded_image.get('is_decorative', False))
            placement = str(embedded_image.get('placement') or 'inline').strip()
            allow_overlap = bool(embedded_image.get('allow_overlap', False))
            a11y_parts = []
            if is_decorative:
                a11y_parts.append("Decorative=true")
            elif alt_text or title_text:
                if alt_text:
                    a11y_parts.append(f'Alt text="{alt_text}"')
                if title_text and title_text != alt_text:
                    a11y_parts.append(f'Title="{title_text}"')
            else:
                a11y_parts.append("Alt text=MISSING")
            a11y_parts.append(
                f"Placement={placement}" + (" (allowOverlap=true)" if allow_overlap else "")
            )
            body_parts.append("Native image accessibility: " + "; ".join(a11y_parts))

            location_label = ''
            slide_number = embedded_image.get('slide_number')
            if slide_number:
                location_label = f" on slide {slide_number}"
            elif embedded_image.get('sheet_name'):
                location_label = f" on worksheet {embedded_image['sheet_name']}"
                if embedded_image.get('cell'):
                    location_label += f" at {embedded_image['cell']}"

            heading = (
                f"### Embedded image {image_index} of {total_images}: "
                f"{embedded_image.get('name')}{location_label}"
            )
            chunks.append({
                'content': f"{heading}\n\n" + "\n\n".join(body_parts),
                'slide_number': embedded_image.get('slide_number'),
                'word_offset': embedded_image.get('word_offset'),
                'position_known': bool(embedded_image.get('position_known')),
                'name': embedded_image.get('name'),
                **({
                    'sheet_name': embedded_image.get('sheet_name'), 'cell': embedded_image.get('cell'),
                    'object_id': embedded_image.get('object_id'), 'media_part': embedded_image.get('media_part'),
                    'placements': embedded_image.get('placements') or [],
                } if native_media_metadata is not None else {}),
            })
            analyzed_count += 1

        if analyzed_count:
            skip_summary = _describe_embedded_image_skips(image_diagnostics)
            update_callback(
                status=(
                    f"Analyzed {analyzed_count} of {candidate_count} embedded image(s) with {engine_label}."
                    + (f" Skipped: {skip_summary}." if skip_summary else "")
                ),
                office_embedded_image_candidates=candidate_count,
                office_embedded_image_skipped=image_diagnostics.get('skipped', 0),
            )
    except Exception as embedded_image_error:
        if current_extraction() is not None:
            log_event(
                "[CONTENT_SCREENING] Embedded image extraction did not complete.",
                extra={"error_type": type(embedded_image_error).__name__},
                level=logging.ERROR,
            )
            raise ScreeningError(code="screening_embedded_image_failed") from embedded_image_error
        log_event(
            f"[OFFICE_EMBEDDED_IMAGES] Embedded image analysis failed for "
            f"{os.path.basename(file_path)}: {embedded_image_error}",
            level=logging.WARNING,
        )
    finally:
        if temp_image_dir and os.path.isdir(temp_image_dir):
            shutil.rmtree(temp_image_dir, ignore_errors=True)

    return chunks, analyzed_count, extraction_engine, total_body_words


def _resolve_embedded_image_chunk_index(image_block, chunks, total_body_words):
    """Return the index of the chunk an embedded image belongs to.

    PowerPoint images carry a slide number, which maps onto the chunk covering that slide. Word
    images carry a word offset, which is mapped proportionally rather than absolutely because the
    extractor's word count will not match the raw document body exactly; a proportional mapping
    keeps images spread across the document instead of clustering them at the front. Images with no
    position at all, which is the case for legacy binary Office formats, anchor to the final chunk
    so no page number is invented beyond the end of the document.
    """
    if not chunks:
        return None

    slide_number = image_block.get('slide_number')
    if slide_number:
        best_index = 0
        for index, chunk in enumerate(chunks):
            try:
                page_number = int(chunk.get('page_number') or 0)
            except (TypeError, ValueError):
                continue
            if page_number <= slide_number:
                best_index = index
        return best_index

    word_offset = image_block.get('word_offset')
    if word_offset is not None and total_body_words > 0:
        relative_position = float(word_offset) / float(total_body_words)
        relative_position = min(max(relative_position, 0.0), 1.0)
        index = int(relative_position * len(chunks))
        return min(index, len(chunks) - 1)

    return len(chunks) - 1


def _merge_embedded_images_into_chunks(final_chunks, image_blocks, total_body_words, settings):
    """Merge analyzed images into the chunk they came from.

    Chunk ids are derived from the page number, so two chunks sharing a page number overwrite each
    other in the search index. Image content is therefore appended to the existing chunk's content
    rather than emitted as a second chunk, which is also what keeps a figure searchable alongside
    the text it belongs to.

    Returns ``(merged_chunks, merged_count, overflow_blocks)``.
    """
    if not image_blocks:
        return final_chunks, 0, []

    merged_chunks = [dict(chunk) for chunk in final_chunks]
    if not merged_chunks:
        return merged_chunks, 0, list(image_blocks)

    try:
        embedding_char_budget = int(get_embedding_safe_chunk_characters(settings))
    except Exception:
        embedding_char_budget = OFFICE_IMAGE_MERGE_FALLBACK_CHAR_LIMIT
    merged_char_limit = max(OFFICE_IMAGE_MERGE_MIN_CHAR_LIMIT, embedding_char_budget)

    merged_count = 0
    overflow_blocks = []

    for image_block in image_blocks:
        content = str(image_block.get('content') or '').strip()
        if not content:
            continue

        target_index = _resolve_embedded_image_chunk_index(image_block, merged_chunks, total_body_words)
        if target_index is None:
            overflow_blocks.append(image_block)
            continue

        target_chunk = merged_chunks[target_index]
        existing_content = str(target_chunk.get('content') or '')

        # Keep merged chunks under the embedding budget; anything that does not fit spills rather
        # than silently producing an oversized chunk.
        if len(existing_content) + len(content) + 2 > merged_char_limit:
            overflow_blocks.append(image_block)
            continue

        target_chunk['content'] = (
            f"{existing_content.rstrip()}\n\n{content}" if existing_content.strip() else content
        )
        merged_count += 1

    return merged_chunks, merged_count, overflow_blocks


def _append_overflow_image_chunks(merged_chunks, overflow_blocks):
    """Append images that could not fit their origin chunk, numbered past the existing chunks."""
    if not overflow_blocks:
        return merged_chunks

    next_page_number = max(
        (int(chunk.get('page_number') or 0) for chunk in merged_chunks),
        default=0,
    ) + 1

    for offset, image_block in enumerate(overflow_blocks):
        content = str(image_block.get('content') or '').strip()
        if not content:
            continue
        merged_chunks.append({
            'page_number': next_page_number + offset,
            'content': content,
        })

    return merged_chunks


def _build_word_comment_chunks(file_path, file_ext=None, update_callback=None):
    """Extract review comments from a Word file and return placeable content blocks.

    Azure Document Intelligence and docx2txt ignore review comments in Word documents, and legacy
    .doc piece tables mix annotation streams with body text unless parsed via the FIB. Extracting
    structured comments with their reading-order word offsets lets the ingestion pipeline merge
    each comment thread into the chunk containing its anchored text.

    Returns ``(comment_blocks, comment_count, total_body_words)``.
    """
    try:
        comments, total_body_words = extract_word_comments(file_path, file_ext)
    except Exception as comment_error:
        if current_extraction() is not None:
            raise ScreeningError(code="screening_word_comment_extraction_failed") from comment_error
        log_event(
            f"[DOCUMENTS] Word comment extraction failed for "
            f"{os.path.basename(str(file_path or ''))}: {comment_error}",
            level=logging.WARNING,
        )
        return [], 0, 0

    if not comments:
        return [], 0, total_body_words

    total_comments = len(comments)
    blocks = []
    for index, comment in enumerate(comments, start=1):
        formatted = format_word_comment_block(comment, index=index, total=total_comments)
        if not formatted:
            continue
        blocks.append({
            'content': formatted,
            'slide_number': None,
            'word_offset': comment.get('word_offset'),
            'position_known': bool(comment.get('position_known')),
            'comment_id': comment.get('id'),
        })

    if blocks and update_callback is not None:
        update_callback(
            status=f"Extracted {len(blocks)} review comment(s) from {os.path.basename(str(file_path or ''))}."
        )

    return blocks, len(blocks), total_body_words


def _append_inline_page_supplements_with_budget(page_content, supplement_blocks, settings):
    """Append inline comment and accessibility blocks to a page/slide within the embedding budget."""
    existing = str(page_content or '').rstrip()
    if not supplement_blocks:
        return existing

    try:
        embedding_char_budget = int(get_embedding_safe_chunk_characters(settings))
    except Exception:
        embedding_char_budget = OFFICE_IMAGE_MERGE_FALLBACK_CHAR_LIMIT
    merged_char_limit = max(OFFICE_IMAGE_MERGE_MIN_CHAR_LIMIT, embedding_char_budget)

    for block in supplement_blocks:
        clean_block = str(block or '').strip()
        if not clean_block:
            continue
        candidate = f"{existing}\n\n{clean_block}" if existing else clean_block
        if len(candidate) <= merged_char_limit:
            existing = candidate
        else:
            remaining = merged_char_limit - len(existing) - 4
            if remaining > 200:
                existing = f"{existing}\n\n{clean_block[:remaining].rstrip()}..."
            break

    return existing


def _enrich_pdf_pages_with_comments_and_accessibility(di_pages, pdf_per_page_details, settings, capture=None):
    """Attach PDF page annotations/comments and per-page tag trees inline to each extracted page."""
    if not di_pages or not isinstance(pdf_per_page_details, dict):
        return di_pages, 0

    enriched_pages = []
    total_annotations = 0
    for page in di_pages:
        page_copy = dict(page)
        page_num = page_copy.get('page_number')
        detail = pdf_per_page_details.get(page_num) if isinstance(page_num, int) else None
        if detail:
            supplements = []
            annots = detail.get('annotations') or []
            total_annots_on_page = len(annots)
            for idx, annot in enumerate(annots, start=1):
                formatted_annot = format_pdf_page_annotation_block(
                    annot, index=idx, total=total_annots_on_page
                )
                if formatted_annot:
                    supplements.append(formatted_annot)
                    total_annotations += 1
                    if capture is not None:
                        capture.add_supplement(formatted_annot, kind="comment", page_number=page_num)

            a11y_block = str(detail.get('formatted_accessibility_block') or '').strip()
            if a11y_block:
                supplements.append(a11y_block)

            if supplements:
                page_copy['content'] = _append_inline_page_supplements_with_budget(
                    page_copy.get('content', ''), supplements, settings
                )
        enriched_pages.append(page_copy)

    return enriched_pages, total_annotations


def _enrich_pptx_slides_with_comments_and_accessibility(di_pages, pptx_per_slide_details, settings, capture=None):
    """Attach PowerPoint slide comments and per-slide accessibility blocks inline to each slide."""
    if not di_pages or not isinstance(pptx_per_slide_details, dict):
        return di_pages, 0

    enriched_slides = []
    total_comments = 0
    for slide in di_pages:
        slide_copy = dict(slide)
        slide_num = slide_copy.get('page_number')
        detail = pptx_per_slide_details.get(slide_num) if isinstance(slide_num, int) else None
        if detail:
            supplements = []
            comments = detail.get('comments') or []
            total_on_slide = len(comments)
            for idx, comment in enumerate(comments, start=1):
                formatted_comment = format_pptx_comment_block(
                    comment, index=idx, total=total_on_slide
                )
                if formatted_comment:
                    supplements.append(formatted_comment)
                    total_comments += 1
                    if capture is not None:
                        capture.add_supplement(formatted_comment, kind="comment", page_number=slide_num)

            a11y_block = str(detail.get('formatted_accessibility_block') or '').strip()
            if a11y_block:
                supplements.append(a11y_block)

            if supplements:
                slide_copy['content'] = _append_inline_page_supplements_with_budget(
                    slide_copy.get('content', ''), supplements, settings
                )
        enriched_slides.append(slide_copy)

    return enriched_slides, total_comments


def _assert_unique_chunk_page_numbers(chunks, document_id):
    """Warn when chunks share a page number, which would overwrite entries in the search index."""
    seen_page_numbers = set()
    duplicates = set()
    for chunk in chunks:
        page_number = chunk.get('page_number')
        if page_number in seen_page_numbers:
            duplicates.add(page_number)
        seen_page_numbers.add(page_number)

    if duplicates:
        log_event(
            f"[OFFICE_EMBEDDED_IMAGES] Duplicate chunk page numbers for document {document_id}: "
            f"{sorted(duplicates)}. Chunk ids are derived from the page number, so these would "
            "overwrite each other in the search index.",
            level=logging.ERROR,
        )
    return not duplicates


def _resolve_extraction_engine_for_mode(extraction_mode, settings):
    """Resolve which engine backs the given extraction mode, plus a human-readable reason."""
    return resolve_extraction_engine_for_mode(extraction_mode, settings)


def _extract_pages_with_extraction_engine(
    file_path,
    extraction_mode,
    extraction_engine,
    settings=None,
    pages=None,
    is_image=False,
):
    """Extract page content with the resolved engine, falling back to Document Intelligence Layout."""
    return extract_content_with_extraction_engine(
        file_path,
        extraction_mode=extraction_mode,
        extraction_engine=extraction_engine,
        settings=settings,
        pages=pages,
        is_image=is_image,
    )


def _resolve_document_intelligence_auto_mode(temp_file_path, is_pdf, is_image, page_count, sample_pages, update_callback):
    if is_image:
        return 'layout', 'image input benefits from Enhanced extraction for figures, spatial structure, and selection marks'

    if not is_pdf:
        return 'read', 'Auto mode is only evaluated for PDFs and images'

    page_range = _build_document_intelligence_page_range(sample_pages, page_count)
    update_callback(status=f"Auto mode sampling PDF pages {page_range} with Enhanced extraction...")

    try:
        sampled_pages = extract_content_with_azure_di(
            temp_file_path,
            extraction_mode='layout',
            pages=page_range
        )
    except Exception as e:
        log_event(f"[DOCUMENT_INTELLIGENCE_AUTO] Layout sampling failed; falling back to Read: {e}", level=logging.WARNING)
        return 'read', 'Layout sampling failed, so Auto fell back to Read'

    layout_reason = _get_document_intelligence_auto_layout_reason(sampled_pages)
    if layout_reason:
        return 'layout', layout_reason

    return 'read', 'no tables or selection marks detected in the sampled pages'


def _get_blob_container_name(group_id=None, public_workspace_id=None):
    if public_workspace_id is not None:
        return storage_account_public_documents_container_name
    if group_id is not None:
        return storage_account_group_documents_container_name
    return storage_account_user_documents_container_name


def _get_document_scope_id(document_item=None, user_id=None, group_id=None, public_workspace_id=None):
    if public_workspace_id is None and document_item is not None:
        public_workspace_id = document_item.get("public_workspace_id")
    if group_id is None and document_item is not None:
        group_id = document_item.get("group_id")
    if user_id is None and document_item is not None:
        user_id = document_item.get("user_id")

    return public_workspace_id or group_id or user_id


def build_current_blob_path(
    blob_filename,
    user_id=None,
    group_id=None,
    public_workspace_id=None,
    xsd_logical_path=None,
):
    scope_id = _get_document_scope_id(
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not scope_id or not blob_filename:
        return None

    if xsd_logical_path:
        logical_path_digest = hashlib.sha256(
            str(xsd_logical_path).encode("utf-8")
        ).hexdigest()[:24]
        safe_blob_filename = secure_filename(
            str(blob_filename).replace("\\", "/").split("/")[-1]
        )
        if not safe_blob_filename:
            safe_blob_filename = "schema.xsd"
        return f"{scope_id}/xsd/{logical_path_digest}/{safe_blob_filename}"

    return f"{scope_id}/{blob_filename}"


def build_archived_blob_path(document_item):
    scope_id = _get_document_scope_id(document_item=document_item)
    revision_family_id = document_item.get("revision_family_id") or document_item.get("id")
    document_id = document_item.get("id")
    file_name = document_item.get("file_name")

    if not scope_id or not revision_family_id or not document_id or not file_name:
        return None

    return f"{scope_id}/{revision_family_id}/{document_id}/{file_name}"


def get_document_blob_storage_info(document_item, user_id=None, group_id=None, public_workspace_id=None, prefer_archived=False):
    if not document_item:
        return None, None

    container_name = document_item.get("blob_container") or _get_blob_container_name(
        group_id=group_id or document_item.get("group_id"),
        public_workspace_id=public_workspace_id or document_item.get("public_workspace_id"),
    )

    archived_blob_path = document_item.get("archived_blob_path")
    blob_path = document_item.get("blob_path")

    if prefer_archived and archived_blob_path:
        return container_name, archived_blob_path

    if blob_path:
        return container_name, blob_path

    if document_item.get("blob_path_mode") == ARCHIVED_REVISION_BLOB_PATH_MODE and archived_blob_path:
        return container_name, archived_blob_path

    return container_name, build_current_blob_path(
        document_item.get("file_name"),
        user_id=user_id or document_item.get("user_id"),
        group_id=group_id or document_item.get("group_id"),
        public_workspace_id=public_workspace_id or document_item.get("public_workspace_id"),
        xsd_logical_path=document_item.get("xsd_logical_path"),
    )


def _sanitize_download_file_name(file_name, fallback='document'):
    normalized_name = str(file_name or '').replace('\\', '/').split('/')[-1].strip()
    safe_name = secure_filename(normalized_name)
    if safe_name:
        return safe_name
    return secure_filename(str(fallback or 'document').strip()) or 'document'


def _get_download_content_type(file_name):
    return mimetypes.guess_type(str(file_name or ''))[0] or 'application/octet-stream'


def _get_document_download_entry(
    document_item, user_id=None, group_id=None, public_workspace_id=None, *, metadata_reader=None,
):
    if not document_item:
        raise FileNotFoundError('Document not found.')

    document_item, file_bytes = read_available_document_bytes(
        document_item, user_id, group_id, public_workspace_id,
        metadata_reader=metadata_reader,
    )

    file_name = _sanitize_download_file_name(
        document_item.get('file_name') or document_item.get('title') or document_item.get('id'),
        fallback=document_item.get('id') or 'document',
    )
    return {
        'file_name': file_name,
        'content_type': _get_download_content_type(file_name),
        'content': file_bytes,
    }


def build_document_download_response(
    document_item, user_id=None, group_id=None, public_workspace_id=None, *, metadata_reader=None,
):
    """Build an attachment response for a single authorized document source file."""
    entry = _get_document_download_entry(
        document_item,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        metadata_reader=metadata_reader,
    )
    response = make_response(entry['content'])
    response.headers['Content-Type'] = entry['content_type']
    response.headers['Content-Disposition'] = f'attachment; filename="{entry["file_name"]}"'
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def build_documents_zip_download_response(
    documents, archive_name, user_id=None, group_id=None, public_workspace_id=None, *, metadata_reader=None,
):
    """Build a ZIP attachment for multiple authorized document source files."""
    buffer = BytesIO()
    used_names = set()
    document_count = 0

    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for document_item in documents or []:
            entry = _get_document_download_entry(
                document_item,
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                metadata_reader=metadata_reader,
            )
            base_name, extension = os.path.splitext(entry['file_name'])
            candidate_name = entry['file_name']
            suffix = 2
            while candidate_name.lower() in used_names:
                candidate_name = f'{base_name or "document"}_{suffix}{extension}'
                suffix += 1
            used_names.add(candidate_name.lower())
            archive.writestr(candidate_name, entry['content'])
            document_count += 1

    if document_count == 0:
        raise FileNotFoundError('No documents were available for download.')

    buffer.seek(0)
    safe_archive_name = _sanitize_download_file_name(archive_name, fallback='documents.zip')
    if not safe_archive_name.lower().endswith('.zip'):
        safe_archive_name = f'{safe_archive_name}.zip'
    response = make_response(buffer.read())
    response.headers['Content-Type'] = 'application/zip'
    response.headers['Content-Disposition'] = f'attachment; filename="{safe_archive_name}"'
    return response


def _has_persisted_blob_reference(document_item):
    if not document_item:
        return False

    if document_item.get("blob_path"):
        return True

    return (
        document_item.get("blob_path_mode") == ARCHIVED_REVISION_BLOB_PATH_MODE
        and bool(document_item.get("archived_blob_path"))
    )


def _normalize_document_enhanced_citations(document_item):
    if not document_item:
        return document_item

    document_item["enhanced_citations"] = _has_persisted_blob_reference(document_item)
    return document_item


def get_document_blob_delete_targets(document_item, user_id=None, group_id=None, public_workspace_id=None):
    targets = []
    seen = set()

    container_name, primary_blob_path = get_document_blob_storage_info(
        document_item,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )

    for blob_path in [primary_blob_path, document_item.get("archived_blob_path")]:
        if not container_name or not blob_path:
            continue

        key = (container_name, blob_path)
        if key in seen:
            continue

        seen.add(key)
        targets.append(key)

    return targets


def _get_blob_service_client():
    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        raise Exception("Blob service client not available or not configured.")
    return blob_service_client


def _ensure_blob_container_ready(blob_service_client, container_name):
    """Create the Enhanced Citations target container on demand if it is missing."""
    create_missing_blob_container(blob_service_client, container_name, log=log_event)
    return blob_service_client.get_container_client(container_name)


def require_xsd_ingestion_capability(
    file_name,
    *,
    user_id=None,
    group_id=None,
    public_workspace_id=None,
    xsd_logical_path=None,
    settings=None,
):
    """Validate the mandatory exact-source storage boundary for an XSD upload."""
    extension = os.path.splitext(str(file_name or ""))[1].lower().lstrip(".")
    if extension not in SCHEMA_EXTENSIONS:
        return None

    normalized_user_id = str(user_id or "").strip()
    normalized_group_id = str(group_id or "").strip() or None
    normalized_public_workspace_id = str(public_workspace_id or "").strip() or None
    if normalized_group_id and normalized_public_workspace_id:
        raise ValueError("An XSD upload must target exactly one workspace")
    if not normalized_user_id:
        raise ValueError("user_id is required for an XSD upload")

    effective_settings = settings if isinstance(settings, dict) else get_settings()
    if not effective_settings.get("enable_enhanced_citations", False):
        raise XsdIngestionCapabilityError(
            "XSD uploads require Enhanced Citations to preserve the complete schema file.",
            code="xsd_requires_enhanced_citations",
            http_status=409,
        )

    container_name = _get_blob_container_name(
        group_id=normalized_group_id,
        public_workspace_id=normalized_public_workspace_id,
    )
    try:
        blob_service_client = _get_blob_service_client()
        _ensure_blob_container_ready(blob_service_client, container_name)
    except Exception as exc:
        log_event(
            "[XSD_INGESTION] Exact-source storage readiness failed.",
            extra={
                "error_type": type(exc).__name__,
                "group_scope": normalized_group_id is not None,
                "public_workspace_scope": normalized_public_workspace_id is not None,
            },
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        raise XsdIngestionCapabilityError(
            "XSD uploads require available Enhanced Citations storage. Please try again later.",
            code="xsd_exact_source_storage_unavailable",
            http_status=503,
        ) from None

    return {
        "container_name": container_name,
        "logical_path": normalize_xsd_logical_path(
            str(file_name or ""),
            xsd_logical_path,
        ),
        "max_file_size_bytes": int(
            effective_settings.get("max_file_size_mb", 16) or 16
        ) * 1024 * 1024,
    }


def _build_immutable_xsd_blob_path(
    file_name,
    document_id,
    user_id=None,
    group_id=None,
    public_workspace_id=None,
    logical_path=None,
):
    scope_id = _get_document_scope_id(
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not scope_id or not document_id:
        raise ValueError("An XSD source requires a workspace scope and document ID.")
    normalized_path = normalize_xsd_logical_path(file_name, logical_path)
    logical_path_digest = hashlib.sha256(normalized_path.encode("utf-8")).hexdigest()[:24]
    safe_file_name = secure_filename(normalized_path.split("/")[-1]) or "schema.xsd"
    return f"{scope_id}/xsd/{logical_path_digest}/{document_id}/{safe_file_name}"


def _persist_xsd_source_before_create(
    source_file_path,
    file_name,
    document_id,
    capability,
    user_id=None,
    group_id=None,
    public_workspace_id=None,
):
    """Validate and persist exact XSD bytes before creating document metadata."""
    if not source_file_path or not os.path.isfile(source_file_path):
        raise XsdIngestionCapabilityError(
            "The XSD source file must be available before the upload can be accepted.",
            code="xsd_source_required",
            http_status=400,
        )

    max_file_size_bytes = int(capability.get("max_file_size_bytes") or 0)
    if max_file_size_bytes and os.path.getsize(source_file_path) > max_file_size_bytes:
        raise XsdIngestionCapabilityError(
            f"XSD file exceeds the maximum allowed size ({max_file_size_bytes / (1024 * 1024):.1f} MB).",
            code="xsd_file_too_large",
            http_status=413,
        )

    with open(source_file_path, "rb") as source_file:
        source_bytes = source_file.read()
    inspection = inspect_xsd_bytes(source_bytes, capability["logical_path"])
    blob_path = _build_immutable_xsd_blob_path(
        file_name,
        document_id,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        logical_path=capability["logical_path"],
    )
    blob_service_client = _get_blob_service_client()
    container_client = _ensure_blob_container_ready(
        blob_service_client,
        capability["container_name"],
    )
    blob_client = container_client.get_blob_client(blob_path)
    created = False
    try:
        blob_client.upload_blob(
            source_bytes,
            overwrite=False,
            metadata={
                "document_id": str(document_id),
                "xsd_sha256": inspection["sha256"],
                "xsd_profile": XSD_PROFILE_ID,
            },
        )
        created = True
    except ResourceExistsError:
        created = False
    try:
        persisted_bytes = bytes(blob_client.download_blob().readall())
        persisted_sha256 = hashlib.sha256(persisted_bytes).hexdigest()
        if (
            persisted_sha256 != inspection["sha256"]
            or len(persisted_bytes) != len(source_bytes)
        ):
            raise XsdIngestionCapabilityError(
                "The XSD source could not be verified after storage.",
                code="xsd_exact_source_verification_failed",
                http_status=503,
            )
        properties = blob_client.get_blob_properties()
    except Exception as exc:
        if created:
            try:
                blob_client.delete_blob()
            except Exception:
                log_event(
                    "[XSD_INGESTION] Failed to clean up an unverified XSD source blob.",
                    extra={"document_id": document_id},
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )
        if isinstance(exc, XsdIngestionCapabilityError):
            raise
        raise XsdIngestionCapabilityError(
            "The XSD source could not be verified after storage.",
            code="xsd_exact_source_verification_failed",
            http_status=503,
        ) from exc

    return {
        "blob_container": capability["container_name"],
        "blob_path": blob_path,
        "blob_etag": str(getattr(properties, "etag", "") or ""),
        "inspection": inspection,
        "created": created,
    }


def _delete_staged_xsd_source(staged_source, document_id):
    if not staged_source or not staged_source.get("created"):
        return
    try:
        _get_blob_service_client().get_blob_client(
            container=staged_source["blob_container"],
            blob=staged_source["blob_path"],
        ).delete_blob()
    except Exception:
        log_event(
            "[XSD_INGESTION] Failed to clean up a staged XSD source after metadata creation failed.",
            extra={"document_id": document_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )


def persist_xsd_source_for_existing_document(
    document_id,
    user_id,
    source_file_path,
    file_name,
    group_id=None,
    public_workspace_id=None,
):
    """Attach a verified immutable XSD source to an authorized document shell."""
    capability = require_xsd_ingestion_capability(
        file_name,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not capability:
        return None

    document_item = get_document_metadata(
        document_id=document_id,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not document_item:
        raise FileNotFoundError("The XSD document metadata could not be loaded.")

    logical_path = normalize_xsd_logical_path(
        file_name,
        document_item.get("xsd_logical_path"),
    )
    capability = dict(capability)
    capability["logical_path"] = logical_path
    staged_source = _persist_xsd_source_before_create(
        source_file_path,
        file_name,
        document_id,
        capability,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    inspection = staged_source["inspection"]
    try:
        update_document(
            document_id=document_id,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
            source_kind="xml_schema",
            document_kind="xml_schema",
            xsd_logical_path=logical_path,
            xsd_revision_identity=document_item.get("xsd_revision_identity") or logical_path,
            xsd_schema_status="validating",
            xsd_profile=XSD_PROFILE_ID,
            xsd_validator_id=XSD_VALIDATOR_ID,
            xsd_dialect=XSD_DIALECT_ID,
            xsd_effective_dialect=XSD_DIALECT_ID,
            xsd_target_namespace=inspection.get("target_namespace"),
            xsd_sha256=inspection.get("sha256"),
            xsd_byte_size=inspection.get("byte_size"),
            xsd_blob_etag=staged_source.get("blob_etag"),
            xsd_author_version=inspection.get("schema_author_version"),
            xsd_global_elements=(inspection.get("global_elements") or [])[:100],
            xsd_global_types=(inspection.get("global_types") or [])[:100],
            xsd_dependencies=(inspection.get("dependencies") or [])[:100],
            xsd_dependency_count=len(inspection.get("dependencies") or []),
            blob_container=staged_source["blob_container"],
            blob_path=staged_source["blob_path"],
            blob_path_mode="xsd_immutable_source_v1",
            source_file_available=True,
            enhanced_citations=True,
        )
    except Exception:
        _delete_staged_xsd_source(staged_source, document_id)
        raise
    return staged_source


def _blob_exists(container_name, blob_path):
    if not container_name or not blob_path:
        return False

    blob_service_client = _get_blob_service_client()
    blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_path)
    return blob_client.exists()


def _copy_blob_to_blob(source_container_name, source_blob_path, destination_container_name, destination_blob_path, overwrite=False):
    if not source_container_name or not source_blob_path:
        raise ValueError("Source blob reference is required")
    if not destination_container_name or not destination_blob_path:
        raise ValueError("Destination blob reference is required")
    if source_container_name == destination_container_name and source_blob_path == destination_blob_path:
        return destination_blob_path

    blob_service_client = _get_blob_service_client()
    source_blob_client = blob_service_client.get_blob_client(container=source_container_name, blob=source_blob_path)
    destination_blob_client = blob_service_client.get_blob_client(container=destination_container_name, blob=destination_blob_path)

    if destination_blob_client.exists() and not overwrite:
        return destination_blob_path
    if not source_blob_client.exists():
        raise FileNotFoundError(f"Source blob not found: {source_container_name}/{source_blob_path}")

    properties = source_blob_client.get_blob_properties()
    source_metadata = dict(properties.metadata) if properties.metadata else None
    temp_file_path = None

    try:
        with tempfile.NamedTemporaryFile(delete=False) as temp_file:
            temp_file_path = temp_file.name
            download_stream = source_blob_client.download_blob()
            for chunk in download_stream.chunks():
                temp_file.write(chunk)

        with open(temp_file_path, "rb") as temp_file_handle:
            destination_blob_client.upload_blob(
                temp_file_handle,
                overwrite=overwrite,
                metadata=source_metadata,
            )
    finally:
        if temp_file_path and os.path.exists(temp_file_path):
            os.remove(temp_file_path)

    return destination_blob_path


def _archive_previous_document_blob(previous_document, user_id=None, group_id=None, public_workspace_id=None):
    if not previous_document:
        return None

    container_name, current_blob_path = get_document_blob_storage_info(
        previous_document,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    archived_blob_path = previous_document.get("archived_blob_path") or build_archived_blob_path(previous_document)

    if not container_name or not archived_blob_path:
        return None

    archived_available = False

    if archived_blob_path == current_blob_path:
        archived_available = _blob_exists(container_name, archived_blob_path)
    elif _blob_exists(container_name, archived_blob_path):
        archived_available = True
    elif current_blob_path and _blob_exists(container_name, current_blob_path):
        _copy_blob_to_blob(
            container_name,
            current_blob_path,
            container_name,
            archived_blob_path,
            overwrite=False,
        )
        archived_available = True

    if not archived_available:
        print(
            f"Warning: Could not archive prior revision blob for document {previous_document.get('id')}"
        )
        return None

    previous_document["blob_container"] = container_name
    previous_document["blob_path"] = archived_blob_path
    previous_document["archived_blob_path"] = archived_blob_path
    previous_document["blob_path_mode"] = ARCHIVED_REVISION_BLOB_PATH_MODE
    return archived_blob_path


def _promote_document_blob_to_current_alias(promoted_document, user_id=None, group_id=None, public_workspace_id=None):
    if not promoted_document:
        return None
    if (
        promoted_document.get("source_kind") == "xml_schema"
        or promoted_document.get("blob_path_mode") == "xsd_immutable_source_v1"
    ):
        return promoted_document.get("blob_path")

    container_name = promoted_document.get("blob_container") or _get_blob_container_name(
        group_id=group_id or promoted_document.get("group_id"),
        public_workspace_id=public_workspace_id or promoted_document.get("public_workspace_id"),
    )
    current_blob_path = build_current_blob_path(
        promoted_document.get("file_name"),
        user_id=user_id or promoted_document.get("user_id"),
        group_id=group_id or promoted_document.get("group_id"),
        public_workspace_id=public_workspace_id or promoted_document.get("public_workspace_id"),
        xsd_logical_path=promoted_document.get("xsd_logical_path"),
    )
    source_blob_path = promoted_document.get("archived_blob_path") or promoted_document.get("blob_path")

    if not container_name or not current_blob_path:
        return None

    if source_blob_path and source_blob_path != current_blob_path and _blob_exists(container_name, source_blob_path):
        _copy_blob_to_blob(
            container_name,
            source_blob_path,
            container_name,
            current_blob_path,
            overwrite=True,
        )
        if not promoted_document.get("archived_blob_path"):
            promoted_document["archived_blob_path"] = source_blob_path

    promoted_document["blob_container"] = container_name
    promoted_document["blob_path"] = current_blob_path
    promoted_document["blob_path_mode"] = CURRENT_ALIAS_BLOB_PATH_MODE
    return current_blob_path


def _safe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _get_documents_container(group_id=None, public_workspace_id=None):
    if public_workspace_id is not None:
        return cosmos_public_documents_container
    if group_id is not None:
        return cosmos_group_documents_container
    return cosmos_user_documents_container


def _get_search_client(group_id=None, public_workspace_id=None):
    if public_workspace_id is not None:
        return CLIENTS["search_client_public"]
    if group_id is not None:
        return CLIENTS["search_client_group"]
    return CLIENTS["search_client_user"]


def _get_document_family_key(document_item):
    return document_family_identity(document_item)


def _document_revision_sort_key(document_item):
    return (
        _safe_int(document_item.get("version")),
        str(document_item.get("upload_date") or ""),
        _safe_int(document_item.get("_ts")),
    )


def _choose_current_document(family_documents):
    explicitly_current = [doc for doc in family_documents if doc.get("is_current_version") is True]
    candidate_pool = explicitly_current if explicitly_current else family_documents
    return max(candidate_pool, key=_document_revision_sort_key)


def select_current_documents(documents):
    families = {}

    for document_item in documents or []:
        family_key = _get_document_family_key(document_item)
        families.setdefault(family_key, []).append(document_item)

    current_documents = []
    for family_documents in families.values():
        current_documents.append(
            _normalize_document_enhanced_citations(_choose_current_document(family_documents))
        )

    return current_documents


def _safe_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# Fields the document lists may be ordered by, split by the type of value they hold.
#
# The split is what makes the sort safe. A document that has never been given a value for
# the sort field still has to compare against one that has, and deriving the fallback from
# the *field* rather than from the value is the only way to guarantee a single comparable
# type: a missing numeric field yielding "" while a present one yields an int raises
# TypeError in Python 3. That hazard is why this was limited to string fields.
#
# `upload_date` is text on purpose. It is stored as ISO 8601, which sorts correctly
# lexicographically, so it needs no parsing to order properly.
NUMERIC_DOCUMENT_SORT_FIELDS = frozenset({
    "_ts",
    "file_size",
    "number_of_pages",
    "version",
})

TEXT_DOCUMENT_SORT_FIELDS = frozenset({
    "file_name",
    "title",
    "upload_date",
    "document_classification",
})

ALLOWED_DOCUMENT_SORT_FIELDS = NUMERIC_DOCUMENT_SORT_FIELDS | TEXT_DOCUMENT_SORT_FIELDS

DEFAULT_DOCUMENT_SORT_FIELD = "_ts"


def sort_documents(documents, sort_by=DEFAULT_DOCUMENT_SORT_FIELD, sort_order="DESC"):
    """Order documents by one field, keeping every sort key a single comparable type.

    An unrecognised field falls back to the default rather than raising, which matches what
    each calling route already does with its own allow-list and hardens the callers that
    pass a field straight through.
    """
    if sort_by not in ALLOWED_DOCUMENT_SORT_FIELDS:
        sort_by = DEFAULT_DOCUMENT_SORT_FIELD

    reverse = str(sort_order).lower() != "asc"
    numeric = sort_by in NUMERIC_DOCUMENT_SORT_FIELDS

    def sort_key(document_item):
        value = document_item.get(sort_by)
        if numeric:
            return _safe_float(value)
        if value is None:
            return ""
        if isinstance(value, str):
            return value.lower()
        return str(value).lower()

    return sorted(documents or [], key=sort_key, reverse=reverse)


def _query_accessible_documents(user_id, group_id=None, public_workspace_id=None, collect_diagnostics=False):
    cosmos_container = _get_documents_container(group_id=group_id, public_workspace_id=public_workspace_id)

    if public_workspace_id is not None:
        query = """
            SELECT *
            FROM c
            WHERE c.public_workspace_id = @public_workspace_id
        """
        parameters = [
            {"name": "@public_workspace_id", "value": public_workspace_id}
        ]
    elif group_id is not None:
        query = """
            SELECT *
            FROM c
            WHERE c.group_id = @group_id
                OR ARRAY_CONTAINS(c.shared_group_ids, @group_id)
                OR EXISTS(SELECT VALUE s FROM s IN c.shared_group_ids WHERE STARTSWITH(s, @group_id_prefix))
        """
        parameters = [
            {"name": "@group_id", "value": group_id},
            {"name": "@group_id_prefix", "value": f"{group_id},"}
        ]
    else:
        query = """
            SELECT *
            FROM c
            WHERE c.user_id = @user_id
                OR ARRAY_CONTAINS(c.shared_user_ids, @user_id)
                OR EXISTS(SELECT VALUE s FROM s IN c.shared_user_ids WHERE STARTSWITH(s, @user_id_prefix))
        """
        parameters = [
            {"name": "@user_id", "value": user_id},
            {"name": "@user_id_prefix", "value": f"{user_id},"}
        ]

    documents, diagnostics = query_items_with_cosmos_diagnostics(
        cosmos_container,
        diagnostics_label='source_documents',
        collect_diagnostics=collect_diagnostics,
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
    )
    if collect_diagnostics:
        return documents, diagnostics
    return documents


def _upsert_document_and_sync_access_index(cosmos_container, document_item, operation, *, strict=False):
    try:
        current_document = cosmos_container.read_item(
            item=document_item["id"], partition_key=document_item["id"],
        )
    except CosmosResourceNotFoundError:
        current_document = None
    coordinated_group = bool(document_item.get("group_id")) and not document_item.get("public_workspace_id")
    if current_document and coordinated_group:
        assert_group_document_source_writable(current_document)
    if (strict or coordinated_group) and current_document is None and document_item.get("_etag"):
        raise ScreeningConflictError()
    if current_document and (strict or coordinated_group or SCREENING_FIELD in current_document):
        expected_etag = document_item.get("_etag")
        if ((strict or coordinated_group) and not expected_etag) or expected_etag != current_document.get("_etag"):
            raise ScreeningConflictError()
        if document_item.get("version") != current_document.get("version"):
            raise ScreeningConflictError()
        if SCREENING_FIELD in current_document:
            document_item = {**document_item, SCREENING_FIELD: current_document[SCREENING_FIELD]}
        persisted_document = cosmos_container.replace_item(
            item=document_item["id"], body=document_item,
            etag=expected_etag, match_condition=MatchConditions.IfNotModified,
        )
    elif current_document is None and (strict or coordinated_group or SCREENING_FIELD in document_item):
        persisted_document = cosmos_container.create_item(document_item)
    else:
        persisted_document = cosmos_container.upsert_item(document_item)
    projection = sync_document_access_index_for_document_fail_open(
        persisted_document if isinstance(persisted_document, dict) else document_item,
        operation=operation,
    )
    if strict and not projection.get("success"):
        raise DocumentMutationPropagationError("Document saved, but its access projection could not be updated.")
    return persisted_document if isinstance(persisted_document, dict) else document_item


def _build_archived_scope_value(scope_value):
    return f"{ARCHIVED_SCOPE_PREFIX}{scope_value}"


def set_document_chunk_visibility(document_item, active=True):
    document_id = document_item.get("id")
    group_id = document_item.get("group_id")
    public_workspace_id = document_item.get("public_workspace_id")
    user_id = document_item.get("user_id")
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    if not document_id:
        return 0

    search_client = _get_search_client(group_id=group_id, public_workspace_id=public_workspace_id)
    chunk_results = list(
        search_client.search(
            search_text="*",
            filter=f"document_id eq '{document_id}'",
        )
    )

    if not chunk_results:
        return 0

    documents_to_update = []
    for chunk_item in chunk_results:
        visibility_update = {"id": chunk_item["id"]}
        if is_public_workspace:
            visibility_update["public_workspace_id"] = public_workspace_id if active else _build_archived_scope_value(public_workspace_id)
        elif is_group:
            visibility_update["group_id"] = group_id if active else _build_archived_scope_value(group_id)
            visibility_update["shared_group_ids"] = document_item.get("shared_group_ids", []) if active else []
        else:
            visibility_update["user_id"] = user_id if active else _build_archived_scope_value(user_id)
            visibility_update["shared_user_ids"] = document_item.get("shared_user_ids", []) if active else []

        documents_to_update.append(visibility_update)

    _execute_document_search_write(
        search_client,
        "merge_documents",
        documents=documents_to_update,
        group_id=group_id if is_group and not is_public_workspace else None,
        document_id=document_id,
        document_version=document_item.get("version"),
    )
    return len(documents_to_update)


def normalize_document_revision_families(user_id, group_id=None, public_workspace_id=None, document_items=None):
    documents = document_items if document_items is not None else _query_accessible_documents(
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    cosmos_container = _get_documents_container(group_id=group_id, public_workspace_id=public_workspace_id)
    families = {}
    changes_made = False

    for document_item in documents:
        family_key = _get_document_family_key(document_item)
        families.setdefault(family_key, []).append(document_item)

    for family_documents in families.values():
        if len(family_documents) <= 1:
            continue

        current_document = _choose_current_document(family_documents)
        revision_family_id = current_document.get("revision_family_id") or current_document.get("id")

        for document_item in family_documents:
            expected_current = document_item.get("id") == current_document.get("id")
            update_occurred = False

            if document_item.get("revision_family_id") != revision_family_id:
                document_item["revision_family_id"] = revision_family_id
                update_occurred = True

            if document_item.get("is_current_version") != expected_current:
                document_item["is_current_version"] = expected_current
                update_occurred = True

            if expected_current:
                if document_item.get("search_visibility_state") == "archived":
                    set_document_chunk_visibility(document_item, active=True)
                    document_item["search_visibility_state"] = "active"
                    update_occurred = True
                elif document_item.get("search_visibility_state") != "active":
                    document_item["search_visibility_state"] = "active"
                    update_occurred = True
            else:
                if document_item.get("search_visibility_state") != "archived":
                    set_document_chunk_visibility(document_item, active=False)
                    document_item["search_visibility_state"] = "archived"
                    update_occurred = True

            if update_occurred:
                _upsert_document_and_sync_access_index(
                    cosmos_container,
                    document_item,
                    operation='document_revision_normalized',
                )
                changes_made = True

    return changes_made


def _get_document_family_items_from_document(document_item, user_id, group_id=None, public_workspace_id=None):
    cosmos_container = _get_documents_container(group_id=group_id, public_workspace_id=public_workspace_id)
    file_name = document_item.get("file_name")
    xsd_revision_identity = (
        document_item.get("xsd_revision_identity")
        if document_item.get("document_kind") == "xml_schema"
        else None
    )

    if public_workspace_id is not None and xsd_revision_identity:
        query = """
            SELECT *
            FROM c
            WHERE c.xsd_revision_identity = @xsd_revision_identity
                AND c.public_workspace_id = @public_workspace_id
        """
        parameters = [
            {"name": "@xsd_revision_identity", "value": xsd_revision_identity},
            {"name": "@public_workspace_id", "value": public_workspace_id},
        ]
    elif public_workspace_id is not None:
        query = """
            SELECT *
            FROM c
            WHERE c.file_name = @file_name
                AND c.public_workspace_id = @public_workspace_id
        """
        parameters = [
            {"name": "@file_name", "value": file_name},
            {"name": "@public_workspace_id", "value": public_workspace_id},
        ]
    elif group_id is not None and xsd_revision_identity:
        owner_group_id = document_item.get("group_id") or group_id
        query = """
            SELECT *
            FROM c
            WHERE c.xsd_revision_identity = @xsd_revision_identity
                AND c.group_id = @group_id
        """
        parameters = [
            {"name": "@xsd_revision_identity", "value": xsd_revision_identity},
            {"name": "@group_id", "value": owner_group_id},
        ]
    elif group_id is not None:
        owner_group_id = document_item.get("group_id") or group_id
        query = """
            SELECT *
            FROM c
            WHERE c.file_name = @file_name
                AND c.group_id = @group_id
        """
        parameters = [
            {"name": "@file_name", "value": file_name},
            {"name": "@group_id", "value": owner_group_id},
        ]
    elif xsd_revision_identity:
        owner_user_id = document_item.get("user_id") or user_id
        query = """
            SELECT *
            FROM c
            WHERE c.xsd_revision_identity = @xsd_revision_identity
                AND c.user_id = @owner_user_id
        """
        parameters = [
            {"name": "@xsd_revision_identity", "value": xsd_revision_identity},
            {"name": "@owner_user_id", "value": owner_user_id},
        ]
    else:
        owner_user_id = document_item.get("user_id") or user_id
        query = """
            SELECT *
            FROM c
            WHERE c.file_name = @file_name
                AND c.user_id = @owner_user_id
        """
        parameters = [
            {"name": "@file_name", "value": file_name},
            {"name": "@owner_user_id", "value": owner_user_id},
        ]

    return list(
        cosmos_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        )
    )


def _build_carried_forward_metadata(document_item, is_group=False):
    carried_forward = {
        "title": document_item.get("title"),
        "abstract": document_item.get("abstract"),
        "keywords": document_item.get("keywords"),
        "publication_date": document_item.get("publication_date"),
        "authors": ensure_list(document_item.get("authors")),
        "document_classification": document_item.get("document_classification", "None"),
        "tags": document_item.get("tags", []),
    }

    if is_group:
        carried_forward["shared_group_ids"] = document_item.get("shared_group_ids", [])
    else:
        carried_forward["shared_user_ids"] = document_item.get("shared_user_ids", [])

    return carried_forward

def create_document(
    file_name,
    user_id,
    document_id,
    num_file_chunks,
    status,
    group_id=None,
    public_workspace_id=None,
    xsd_logical_path=None,
    xsd_family_namespace=None,
    source_file_path=None,
    allow_deferred_xsd_source=False,
    origin=None,
    server_tags=None,
    screening_exemption=None,
):
    """Create or version a document record.

    ``origin``, ``server_tags`` and ``screening_exemption`` are server-only: callers pass them only
    from server-held workflow, chat, or generated-content bindings, never from client input. Each
    version stores only its own origin and exemption.
    """
    if origin is not None:
        # Validated before any earlier revision is archived, so a malformed origin can never
        # leave the document family without a current version.
        origin = validate_origin(origin)
    if screening_exemption is not None and not is_generated_screening_exempt(
        {SCREENING_EXEMPTION_FIELD: screening_exemption}
    ):
        raise ScreeningValidationError("The screening exemption is invalid.")
    current_time = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None
    xsd_capability = require_xsd_ingestion_capability(
        file_name,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        xsd_logical_path=xsd_logical_path,
    )
    normalized_xsd_logical_path = (
        xsd_capability.get("logical_path")
        if xsd_capability
        else None
    )
    normalized_xsd_family_namespace = str(xsd_family_namespace or "").strip()
    xsd_revision_identity = None
    if normalized_xsd_logical_path:
        xsd_revision_identity = (
            f"{normalized_xsd_family_namespace}:{normalized_xsd_logical_path}"
            if normalized_xsd_family_namespace
            else normalized_xsd_logical_path
        )

    # Choose the correct cosmos_container and query parameters
    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
    elif is_group:
        cosmos_container = cosmos_group_documents_container
    else:
        cosmos_container = cosmos_user_documents_container

    if is_public_workspace and xsd_revision_identity:
        query = """
            SELECT *
            FROM c
            WHERE c.xsd_revision_identity = @xsd_revision_identity
                AND c.public_workspace_id = @public_workspace_id
        """
        parameters = [
            {"name": "@xsd_revision_identity", "value": xsd_revision_identity},
            {"name": "@public_workspace_id", "value": public_workspace_id}
        ]
    elif is_public_workspace:
        query = """
            SELECT *
            FROM c
            WHERE c.file_name = @file_name
                AND c.public_workspace_id = @public_workspace_id
        """
        parameters = [
            {"name": "@file_name", "value": file_name},
            {"name": "@public_workspace_id", "value": public_workspace_id}
        ]
    elif is_group and xsd_revision_identity:
        query = """
            SELECT *
            FROM c
            WHERE c.xsd_revision_identity = @xsd_revision_identity
                AND c.group_id = @group_id
        """
        parameters = [
            {"name": "@xsd_revision_identity", "value": xsd_revision_identity},
            {"name": "@group_id", "value": group_id}
        ]
    elif is_group:
        query = """
            SELECT *
            FROM c
            WHERE c.file_name = @file_name
                AND c.group_id = @group_id
        """
        parameters = [
            {"name": "@file_name", "value": file_name},
            {"name": "@group_id", "value": group_id}
        ]
    elif xsd_revision_identity:
        query = """
            SELECT *
            FROM c
            WHERE c.xsd_revision_identity = @xsd_revision_identity
                AND c.user_id = @user_id
        """
        parameters = [
            {"name": "@xsd_revision_identity", "value": xsd_revision_identity},
            {"name": "@user_id", "value": user_id}
        ]
    else:
        query = """
            SELECT *
            FROM c
            WHERE c.file_name = @file_name
                AND c.user_id = @user_id
        """
        parameters = [
            {"name": "@file_name", "value": file_name},
            {"name": "@user_id", "value": user_id}
        ]

    staged_xsd_source = None
    document_persisted = False
    try:
        if xsd_capability and not allow_deferred_xsd_source:
            staged_xsd_source = _persist_xsd_source_before_create(
                source_file_path,
                file_name,
                document_id,
                xsd_capability,
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )

        existing_documents = list(
            cosmos_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )
        existing_documents = sorted(existing_documents, key=_document_revision_sort_key, reverse=True)

        latest_existing_document = existing_documents[0] if existing_documents else None
        revision_family_id = latest_existing_document.get('revision_family_id') if latest_existing_document else None
        revision_family_id = revision_family_id or (latest_existing_document.get('id') if latest_existing_document else document_id)
        version = (_safe_int(latest_existing_document.get('version')) + 1) if latest_existing_document else 1

        if latest_existing_document:
            carried_forward = _build_carried_forward_metadata(
                latest_existing_document,
                is_group=is_group,
            )
        else:
            carried_forward = {
                'title': None,
                'abstract': None,
                'keywords': None,
                'publication_date': None,
                'authors': [],
                'document_classification': 'None',
                'tags': [],
                'shared_group_ids': [] if is_group else None,
                'shared_user_ids': [] if not is_group else None,
            }

        deferred_xsd_archives = []
        for existing_document in existing_documents:
            update_existing_document = False

            if existing_document.get('revision_family_id') != revision_family_id:
                existing_document['revision_family_id'] = revision_family_id
                update_existing_document = True

            if existing_document.get('is_current_version') is not False:
                existing_document['is_current_version'] = False
                update_existing_document = True

            if existing_document.get('search_visibility_state') != 'archived':
                if not xsd_revision_identity:
                    set_document_chunk_visibility(existing_document, active=False)
                existing_document['search_visibility_state'] = 'archived'
                update_existing_document = True

            if update_existing_document and xsd_revision_identity:
                deferred_xsd_archives.append(existing_document)
            elif update_existing_document:
                _upsert_document_and_sync_access_index(
                    cosmos_container,
                    existing_document,
                    operation='document_revision_archived',
                )

        if is_public_workspace:
            document_metadata = {
                "id": document_id,
                "file_name": file_name,
                "num_chunks": 0,
                "number_of_pages": 0,
                "current_file_chunk": 0,
                "num_file_chunks": num_file_chunks,
                "upload_date": current_time,
                "last_updated": current_time,
                "version": version,
                "revision_family_id": revision_family_id,
                "is_current_version": True,
                "search_visibility_state": "active",
                "status": status,
                "percentage_complete": 0,
                "document_classification": carried_forward.get("document_classification", "None"),
                "enhanced_citations": False,
                "type": "document_metadata",
                "public_workspace_id": public_workspace_id,
                "user_id": user_id,
                "blob_container": _get_blob_container_name(public_workspace_id=public_workspace_id),
                "blob_path": None,
                "archived_blob_path": None,
                "blob_path_mode": None,
                "title": carried_forward.get("title"),
                "abstract": carried_forward.get("abstract"),
                "keywords": carried_forward.get("keywords"),
                "publication_date": carried_forward.get("publication_date"),
                "authors": ensure_list(carried_forward.get("authors")),
                "tags": carried_forward.get("tags", [])
            }
        elif is_group:
            document_metadata = {
                "id": document_id,
                "file_name": file_name,
                "num_chunks": 0,
                "number_of_pages": 0,
                "current_file_chunk": 0,
                "num_file_chunks": num_file_chunks,
                "upload_date": current_time,
                "last_updated": current_time,
                "version": version,
                "revision_family_id": revision_family_id,
                "is_current_version": True,
                "search_visibility_state": "active",
                "status": status,
                "percentage_complete": 0,
                "document_classification": carried_forward.get("document_classification", "None"),
                "enhanced_citations": False,
                "type": "document_metadata",
                "group_id": group_id,
                "blob_container": _get_blob_container_name(group_id=group_id),
                "blob_path": None,
                "archived_blob_path": None,
                "blob_path_mode": None,
                "shared_group_ids": carried_forward.get("shared_group_ids", []),
                "title": carried_forward.get("title"),
                "abstract": carried_forward.get("abstract"),
                "keywords": carried_forward.get("keywords"),
                "publication_date": carried_forward.get("publication_date"),
                "authors": ensure_list(carried_forward.get("authors")),
                "tags": carried_forward.get("tags", [])
            }
        else:
            document_metadata = {
                "id": document_id,
                "file_name": file_name,
                "num_chunks": 0,
                "number_of_pages": 0,
                "current_file_chunk": 0,
                "num_file_chunks": num_file_chunks,
                "upload_date": current_time,
                "last_updated": current_time,
                "version": version,
                "revision_family_id": revision_family_id,
                "is_current_version": True,
                "search_visibility_state": "active",
                "status": status,
                "percentage_complete": 0,
                "document_classification": carried_forward.get("document_classification", "None"),
                "enhanced_citations": False,
                "type": "document_metadata",
                "user_id": user_id,
                "blob_container": _get_blob_container_name(),
                "blob_path": None,
                "archived_blob_path": None,
                "blob_path_mode": None,
                "shared_user_ids": carried_forward.get("shared_user_ids", []),
                "embedding_tokens": 0,
                "embedding_model_deployment_name": None,
                "title": carried_forward.get("title"),
                "abstract": carried_forward.get("abstract"),
                "keywords": carried_forward.get("keywords"),
                "publication_date": carried_forward.get("publication_date"),
                "authors": ensure_list(carried_forward.get("authors")),
                "tags": carried_forward.get("tags", [])
            }

        if xsd_revision_identity:
            xsd_inspection = (
                staged_xsd_source.get("inspection")
                if staged_xsd_source
                else {}
            )
            document_metadata.update({
                "document_kind": "xml_schema",
                "source_kind": "xml_schema",
                "xsd_logical_path": normalized_xsd_logical_path,
                "xsd_revision_identity": xsd_revision_identity,
                "xsd_schema_status": "validating",
                "xsd_requested_dialect": "1.0",
                "xsd_effective_dialect": None,
                "xsd_profile": XSD_PROFILE_ID,
                "xsd_validator_id": XSD_VALIDATOR_ID,
                "xsd_dialect": XSD_DIALECT_ID,
                "xsd_target_namespace": xsd_inspection.get("target_namespace"),
                "xsd_sha256": xsd_inspection.get("sha256"),
                "xsd_byte_size": xsd_inspection.get("byte_size"),
                "xsd_author_version": xsd_inspection.get("schema_author_version"),
                "xsd_global_elements": (xsd_inspection.get("global_elements") or [])[:100],
                "xsd_global_types": (xsd_inspection.get("global_types") or [])[:100],
                "xsd_dependencies": (xsd_inspection.get("dependencies") or [])[:100],
                "xsd_dependency_count": len(xsd_inspection.get("dependencies") or []),
            })
            if staged_xsd_source:
                document_metadata.update({
                    "blob_container": staged_xsd_source["blob_container"],
                    "blob_path": staged_xsd_source["blob_path"],
                    "blob_path_mode": "xsd_immutable_source_v1",
                    "source_file_available": True,
                    "enhanced_citations": True,
                    "xsd_blob_etag": staged_xsd_source.get("blob_etag"),
                })
        apply_document_provenance(document_metadata, origin=origin, server_tags=server_tags)
        if screening_exemption is not None:
            # Stored before the marker is chosen, so a generated version is never enrolled.
            document_metadata[SCREENING_EXEMPTION_FIELD] = dict(screening_exemption)
        screening_marker = initial_document_marker(document_metadata)
        if screening_marker is not None:
            document_metadata[SCREENING_FIELD] = screening_marker
            document_metadata["status"] = "Content screening pending"
            document_metadata["user_id"] = user_id

        _upsert_document_and_sync_access_index(
            cosmos_container,
            document_metadata,
            operation='document_created',
        )
        document_persisted = True

        for existing_document in deferred_xsd_archives:
            try:
                set_document_chunk_visibility(existing_document, active=False)
                _upsert_document_and_sync_access_index(
                    cosmos_container,
                    existing_document,
                    operation='document_revision_archived',
                )
            except Exception:
                log_event(
                    "[XSD_INGESTION] The new revision was accepted, but an older revision requires reconciliation.",
                    extra={
                        "document_id": document_id,
                        "previous_document_id": existing_document.get("id"),
                    },
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )

        add_file_task_to_file_processing_log(
            document_id,
            user_id,
            f"Document {file_name} created."
        )

    except Exception as e:
        if staged_xsd_source and not document_persisted:
            _delete_staged_xsd_source(staged_xsd_source, document_id)
        print(f"Error creating document: {e}")
        raise

def get_document_metadata(document_id, user_id, group_id=None, public_workspace_id=None):
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
    elif is_group:
        cosmos_container = cosmos_group_documents_container
    else:
        cosmos_container = cosmos_user_documents_container

    if is_public_workspace:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.public_workspace_id = @public_workspace_id
            ORDER BY c.version DESC
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@public_workspace_id", "value": public_workspace_id}
        ]
    elif is_group:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND (
                    c.group_id = @group_id
                    OR ARRAY_CONTAINS(c.shared_group_ids, @group_id)
                    OR EXISTS(SELECT VALUE s FROM s IN c.shared_group_ids WHERE STARTSWITH(s, @group_id_prefix))
                )
            ORDER BY c.version DESC
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@group_id", "value": group_id},
            {"name": "@group_id_prefix", "value": f"{group_id},"}
        ]
    else:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND (
                    c.user_id = @user_id
                    OR ARRAY_CONTAINS(c.shared_user_ids, @user_id)
                    OR EXISTS(SELECT VALUE s FROM s IN c.shared_user_ids WHERE STARTSWITH(s, @user_id_prefix))
                )
            ORDER BY c.version DESC
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@user_id", "value": user_id},
            {"name": "@user_id_prefix", "value": f"{user_id},"}
        ]

    add_file_task_to_file_processing_log(
        document_id=document_id,
        user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
        content=f"Document metadata lookup started with {len(parameters)} query parameters."
    )
    try:
        document_items = list(
            cosmos_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )
        add_file_task_to_file_processing_log(
            document_id=document_id,
            user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
            content=f"Document metadata lookup returned {len(document_items)} item(s)."
        )
        return _normalize_document_enhanced_citations(document_items[0]) if document_items else None

    except Exception as e:
        print(f"Error retrieving document metadata: {repr(e)}\nTraceback:\n{traceback.format_exc()}")
        return None

def save_video_chunk(
    page_text_content,
    ocr_chunk_text,
    start_time,
    file_name,
    user_id,
    document_id,
    group_id,
    public_workspace_id=None
):
    """
    Saves one 30-second video chunk to the search index, with separate fields for transcript and OCR.
    Video Indexer insights (keywords, labels, topics, audio effects, emotions, sentiments) are
    already appended to page_text_content for searchability.
    The chunk_id is built from document_id and the integer second offset to ensure a valid key.
    """
    capture = current_extraction(document_id)
    if capture is not None:
        capture.add_chunk(
            f"{page_text_content}\n{ocr_chunk_text}".strip(), 0, start_time=start_time,
        )
        return {"staged": True, "staged_units": 1, "total_tokens": 0}
    _require_screening_chunk_write(get_document_metadata(
        document_id, user_id, group_id, public_workspace_id,
    ))
    from functions_debug import debug_print

    debug_print(f"[VIDEO_CHUNK] Saving video chunk for document: {document_id}, start_time: {start_time}")
    debug_print(f"[VIDEO_CHUNK] Transcript length: {len(page_text_content)}, OCR length: {len(ocr_chunk_text)}")

    try:
        current_time = datetime.now(timezone.utc).isoformat()
        is_group = group_id is not None
        is_public_workspace = public_workspace_id is not None

        # Convert start_time "HH:MM:SS.mmm" to integer seconds
        h, m, s = start_time.split(':')
        seconds = int(h) * 3600 + int(m) * 60 + int(float(s))

        debug_print(f"[VIDEO_CHUNK] Converted start_time {start_time} to {seconds} seconds")

        # 1) generate embedding on the transcript text
        try:
            debug_print(f"[VIDEO_CHUNK] Generating embedding for transcript text")
            result = generate_embedding(page_text_content)

            # Handle both tuple (new) and single value (backward compatibility)
            if isinstance(result, tuple):
                embedding, _ = result  # Ignore token_usage for now
            else:
                embedding = result

            debug_print(f"[VIDEO_CHUNK] Embedding generated successfully")
            print(f"[VIDEO_CHUNK] EMBEDDING OK for {document_id}@{start_time}", flush=True)
        except AIConnectionError:
            raise
        except Exception as e:
            debug_print(f"[VIDEO_CHUNK] Embedding generation failed: {str(e)}")
            print(f"[VIDEO_CHUNK] EMBEDDING ERROR for {document_id}@{start_time}: {e}", flush=True)
            return None

        # 2) build chunk document
        try:
            debug_print(f"[VIDEO_CHUNK] Retrieving document metadata")
            if is_public_workspace:
                meta = get_document_metadata(
                    document_id=document_id,
                    user_id=user_id,
                    public_workspace_id=public_workspace_id
                )
            elif is_group:
                meta = get_document_metadata(
                    document_id=document_id,
                    user_id=user_id,
                    group_id=group_id
                )
            else:
                meta = get_document_metadata(
                    document_id=document_id,
                    user_id=user_id
                )
            version = meta.get("version", 1) if meta else 1
            debug_print(f"[VIDEO_CHUNK] Document version: {version}")

            # Use integer seconds to build a safe document key
            chunk_id = f"{document_id}_{seconds}"
            debug_print(f"[VIDEO_CHUNK] Generated chunk ID: {chunk_id}")

            chunk = {
                "id":                   chunk_id,
                "document_id":          document_id,
                "chunk_text":           page_text_content,
                "video_ocr_chunk_text": ocr_chunk_text,
                "embedding":            embedding,
                "file_name":            file_name,
                "start_time":           start_time,
                "chunk_sequence":       seconds,
                "upload_date":          current_time,
                "version":              version,
                "document_tags":        meta.get('tags', []) if meta else []
            }

            if is_public_workspace:
                chunk["public_workspace_id"] = public_workspace_id
                client = CLIENTS["search_client_public"]
                debug_print(f"[VIDEO_CHUNK] Using public search client for public_workspace_id: {public_workspace_id}")
            elif is_group:
                chunk["group_id"] = group_id
                client = CLIENTS["search_client_group"]
                debug_print(f"[VIDEO_CHUNK] Using group search client for group_id: {group_id}")
            else:
                # Get shared_user_ids from document metadata for personal documents
                shared_user_ids = meta.get('shared_user_ids', []) if meta else []
                chunk["user_id"] = user_id
                chunk["shared_user_ids"] = shared_user_ids
                client = CLIENTS["search_client_user"]
                debug_print(f"[VIDEO_CHUNK] Using user search client for user_id: {user_id}, shared_user_ids: {shared_user_ids}")

            debug_print(f"[VIDEO_CHUNK] Built chunk document with ID: {chunk_id}")
            print(f"[VIDEO_CHUNK] CHUNK BUILT {chunk_id}", flush=True)

        except Exception as e:
            debug_print(f"[VIDEO_CHUNK] Error building chunk document: {str(e)}")
            print(f"[VIDEO_CHUNK] CHUNK BUILD ERROR for {document_id}@{start_time}: {e}", flush=True)
            return None

        # 3) upload to search index
        try:
            debug_print(f"[VIDEO_CHUNK] Uploading chunk to search index")
            _execute_document_search_write(
                client,
                "upload_documents",
                documents=[chunk],
                group_id=group_id if is_group and not is_public_workspace else None,
                document_id=document_id,
                document_version=version,
            )
            debug_print(f"[VIDEO_CHUNK] Upload successful for chunk: {chunk_id}")
            print(f"[VIDEO_CHUNK] UPLOAD OK for {chunk_id}", flush=True)
        except AIConnectionError:
            raise
        except Exception as e:
            debug_print(f"[VIDEO_CHUNK] Upload to search index failed: {str(e)}")
            print(f"[VIDEO_CHUNK] UPLOAD ERROR for {chunk_id}: {e}", flush=True)

    except AIConnectionError as exc:
        log_event("[EMBEDDING] Video chunk could not be indexed", extra={"code": exc.code})
        raise
    except Exception as e:
        debug_print(f"[VIDEO_CHUNK] Unexpected error processing chunk: {str(e)}")
        print(f"[VIDEO_CHUNK] UNEXPECTED ERROR for {document_id}@{start_time}: {e}", flush=True)
    return None

def process_video_document(
    document_id,
    user_id,
    temp_file_path,
    original_filename,
    update_callback,
    group_id,
    public_workspace_id=None,
    auto_extract_metadata=True
):
    """
    Processes a video by dividing transcript into 30-second chunks,
    extracting OCR separately, and saving each as a chunk with safe IDs.
    """
    from functions_debug import debug_print

    debug_print(f"[VIDEO_INDEXER] Starting video processing for file: {original_filename}")
    debug_print(f"[VIDEO_INDEXER] Document ID: {document_id}, User ID: {user_id}, Group ID: {group_id}, Public Workspace ID: {public_workspace_id}")
    debug_print(f"[VIDEO_INDEXER] Temp file path: {temp_file_path}")

    def to_seconds(ts: str) -> float:
        parts = ts.split(':')
        parts = [float(p) for p in parts]
        if len(parts) == 3:
            h, m, s = parts
        else:
            h = 0.0
            m, s = parts
        return h * 3600 + m * 60 + s

    settings = get_settings()
    if not settings.get("enable_video_file_support", False):
        debug_print("[VIDEO_INDEXER] Video file support is disabled in settings")
        print("[VIDEO] indexing disabled in settings", flush=True)
        update_callback(status="VIDEO: indexing disabled")
        return 0

    debug_print("[VIDEO_INDEXER] Video file support is enabled, proceeding with indexing")

    if settings.get("enable_enhanced_citations", False):
        debug_print("[VIDEO_INDEXER] Enhanced citations enabled, uploading to blob storage")
        update_callback(status="Uploading video for enhanced citations...")
        try:
            # this helper is already in your file below
            blob_path = upload_to_blob(
                temp_file_path,
                user_id,
                document_id,
                original_filename,
                update_callback,
                group_id,
                public_workspace_id
            )
            debug_print(f"[VIDEO_INDEXER] Blob upload successful: {blob_path}")
            update_callback(status=f"Enhanced citations: video at {blob_path}")
        except Exception as e:
            debug_print(f"[VIDEO_INDEXER] Blob upload failed: {str(e)}")
            print(f"[VIDEO] BLOB UPLOAD ERROR: {e}", flush=True)
            update_callback(status=f"VIDEO: blob upload failed → {e}")

    vi_ep, vi_loc, vi_acc = (
        settings["video_indexer_endpoint"],
        settings["video_indexer_location"],
        settings["video_indexer_account_id"]
    )

    debug_print(f"[VIDEO_INDEXER] Configuration - Endpoint: {vi_ep}, Location: {vi_loc}, Account ID: {vi_acc}")

    # Validate required settings for managed identity authentication
    required_settings = {
        "video_indexer_endpoint": vi_ep,
        "video_indexer_location": vi_loc,
        "video_indexer_account_id": vi_acc,
        "video_indexer_resource_group": settings.get("video_indexer_resource_group"),
        "video_indexer_subscription_id": settings.get("video_indexer_subscription_id"),
        "video_indexer_account_name": settings.get("video_indexer_account_name")
    }

    debug_print(f"[VIDEO_INDEXER] Managed identity authentication requires: endpoint, location, account_id, resource_group, subscription_id, account_name")

    missing_settings = [key for key, value in required_settings.items() if not value]
    if missing_settings:
        debug_print(f"[VIDEO_INDEXER] ERROR: Missing required settings: {missing_settings}")
        update_callback(status=f"VIDEO: missing settings - {', '.join(missing_settings)}")
        return 0

    debug_print("[VIDEO_INDEXER] All required settings are present")

    # 1) Auth
    try:
        debug_print("[VIDEO_INDEXER] Attempting to acquire authentication token")
        token = get_video_indexer_account_token(settings)
        debug_print(f"[VIDEO_INDEXER] Authentication successful, token length: {len(token) if token else 0}")
    except Exception as e:
        debug_print(f"[VIDEO_INDEXER] Authentication failed: {str(e)}")
        print(f"[VIDEO] AUTH ERROR: {e}", flush=True)
        update_callback(status=f"VIDEO: auth failed → {e}")
        return 0

    # 2) Upload video to Indexer
    try:
        url = f"{vi_ep}/{vi_loc}/Accounts/{vi_acc}/Videos"

        # Use the access token in the URL parameters
        headers = {}
        # Request comprehensive indexing including audio transcript
        params = {
            "accessToken": token,
            "name": original_filename,
            "indexingPreset": "Default",  # Includes video + audio insights
            "streamingPreset": "NoStreaming"
        }
        debug_print(f"[VIDEO_INDEXER] Using managed identity access token authentication")

        debug_print(f"[VIDEO_INDEXER] Upload URL: {url}")
        debug_print(f"[VIDEO_INDEXER] Upload params: {params}")
        debug_print(f"[VIDEO_INDEXER] Starting file upload for: {original_filename}")

        with open(temp_file_path, "rb") as f:
            resp = requests.post(url, params=params, headers=headers, files={"file": f})

        debug_print(f"[VIDEO_INDEXER] Upload response status: {resp.status_code}")

        if resp.status_code != 200:
            debug_print(f"[VIDEO_INDEXER] Upload response text: {resp.text}")

        resp.raise_for_status()
        response_data = resp.json()
        debug_print(f"[VIDEO_INDEXER] Upload response keys: {list(response_data.keys())}")

        vid = response_data.get("id")
        if not vid:
            debug_print(f"[VIDEO_INDEXER] ERROR: No video ID in response: {response_data}")
            raise ValueError("no video ID returned")

        debug_print(f"[VIDEO_INDEXER] Upload successful, video ID: {vid}")
        print(f"[VIDEO] UPLOAD OK, videoId={vid}", flush=True)
        update_callback(status=f"VIDEO: uploaded id={vid}")

        try:
            # Update the document's metadata with the video indexer ID
            debug_print(f"[VIDEO_INDEXER] Updating document metadata with video_indexer_id: {vid}")
            update_document(
                document_id=document_id,
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                video_indexer_id=vid
            )
            debug_print(f"[VIDEO_INDEXER] Document metadata updated successfully")
        except Exception as e:
            debug_print(f"[VIDEO_INDEXER] Failed to update document metadata: {str(e)}")
            print(f"[VIDEO] Failed to update document metadata with video_indexer_id: {e}", flush=True)

    except requests.exceptions.RequestException as e:
        debug_print(f"[VIDEO_INDEXER] Upload request failed: {str(e)}")
        if hasattr(e, 'response') and e.response is not None:
            debug_print(f"[VIDEO_INDEXER] Upload error response status: {e.response.status_code}")
            debug_print(f"[VIDEO_INDEXER] Upload error response text: {e.response.text}")
        print(f"[VIDEO] UPLOAD ERROR: {e}", flush=True)
        update_callback(status=f"VIDEO: upload failed → {e}")
        return 0
    except Exception as e:
        debug_print(f"[VIDEO_INDEXER] Upload unexpected error: {str(e)}")
        print(f"[VIDEO] UPLOAD ERROR: {e}", flush=True)
        update_callback(status=f"VIDEO: upload failed → {e}")
        return 0

    # 3) Poll until ready
    # Don't use includeInsights parameter - it filters what's returned. We want everything.
    index_url = (
        f"{vi_ep}/{vi_loc}/Accounts/{vi_acc}/Videos/{vid}/Index"
        f"?accessToken={token}"
    )
    poll_headers = {}
    debug_print(f"[VIDEO_INDEXER] Using managed identity access token for polling")
    debug_print(f"[VIDEO_INDEXER] Requesting full insights (no filtering)")

    debug_print(f"[VIDEO_INDEXER] Index polling URL: {index_url}")
    debug_print(f"[VIDEO_INDEXER] Starting processing polling for video ID: {vid}")

    poll_count = 0
    max_polls = 180  # 90 minutes maximum (30 second intervals)

    while True:
        poll_count += 1
        debug_print(f"[VIDEO_INDEXER] Polling attempt {poll_count}/{max_polls}")

        try:
            r = requests.get(index_url, headers=poll_headers)
            debug_print(f"[VIDEO_INDEXER] Poll response status: {r.status_code}")

            if r.status_code in (401, 404):
                debug_print(f"[VIDEO_INDEXER] Poll returned {r.status_code}, waiting 30s and retrying")
                time.sleep(30)
                continue
            if r.status_code == 429:
                retry_after = int(r.headers.get("Retry-After", 30))
                debug_print(f"[VIDEO_INDEXER] Rate limited, waiting {retry_after}s")
                time.sleep(retry_after)
                continue
            if r.status_code == 504:
                debug_print(f"[VIDEO_INDEXER] Timeout received, waiting 30s and retrying")
                time.sleep(30)
                continue

            r.raise_for_status()
            data = r.json()
            debug_print(f"[VIDEO_INDEXER] Poll response keys: {list(data.keys())}")

        except requests.exceptions.RequestException as e:
            debug_print(f"[VIDEO_INDEXER] Poll request failed: {str(e)}")
            if hasattr(e, 'response') and e.response is not None:
                debug_print(f"[VIDEO_INDEXER] Poll error response status: {e.response.status_code}")
                debug_print(f"[VIDEO_INDEXER] Poll error response text: {e.response.text}")
            if poll_count >= max_polls:
                update_callback(status="VIDEO: polling timeout")
                return 0
            time.sleep(30)
            continue
        except Exception as e:
            debug_print(f"[VIDEO_INDEXER] Poll unexpected error: {str(e)}")
            if poll_count >= max_polls:
                update_callback(status="VIDEO: polling timeout")
                return 0
            time.sleep(30)
            continue

        info = data.get("videos", [{}])[0]
        prog = info.get("processingProgress", "0%").rstrip("%")
        state = info.get("state", "").lower()

        debug_print(f"[VIDEO_INDEXER] Processing progress: {prog}%, State: {state}")
        update_callback(status=f"VIDEO: {prog}%")

        if state == "failed":
            debug_print(f"[VIDEO_INDEXER] Processing failed for video ID: {vid}")
            update_callback(status="VIDEO: indexing failed")
            return 0
        if prog == "100":
            debug_print(f"[VIDEO_INDEXER] Processing completed for video ID: {vid}")
            break

        if poll_count >= max_polls:
            debug_print(f"[VIDEO_INDEXER] Maximum polling attempts reached for video ID: {vid}")
            update_callback(status="VIDEO: processing timeout")
            return 0

        time.sleep(30)

    # 4) Extract transcript & OCR
    debug_print(f"[VIDEO_INDEXER] Starting insights extraction for video ID: {vid}")
    debug_print(f"[VIDEO_INDEXER] Extracting insights from completed video")

    insights = info.get("insights", {})
    if not insights:
        debug_print(f"[VIDEO_INDEXER] ERROR: No insights object in response")
        debug_print(f"[VIDEO_INDEXER] Response info keys: {list(info.keys())}")
        return 0

    # Get video duration from insights (primary) or info (fallback)
    video_duration = insights.get("duration") or info.get("duration", "00:00:00")
    video_duration_seconds = to_seconds(video_duration) if video_duration else 0
    debug_print(f"[VIDEO_INDEXER] Video duration: {video_duration} ({video_duration_seconds} seconds)")

    # Log raw insights JSON for complete visibility (debug only)
    import json
    print(f"\n[VIDEO] ===== RAW INSIGHTS JSON =====", flush=True)
    try:
        insights_json = json.dumps(insights, indent=2, ensure_ascii=False)
        # Truncate if too long (show first 10000 chars)
        if len(insights_json) > 10000:
            print(f"{insights_json[:10000]}\n... (truncated, total length: {len(insights_json)} chars)", flush=True)
        else:
            print(insights_json, flush=True)
    except Exception as e:
        print(f"[VIDEO] Could not serialize insights to JSON: {e}", flush=True)
    print(f"[VIDEO] ===== END RAW INSIGHTS =====\n", flush=True)

    debug_print(f"[VIDEO_INDEXER] Insights keys available: {list(insights.keys())}")
    print(f"[VIDEO] Available insight types: {', '.join(list(insights.keys())[:15])}...", flush=True)

    # Debug: Show sample structures for all insight types
    print(f"\n[VIDEO] ===== SAMPLE DATA STRUCTURES =====", flush=True)

    transcript_data = insights.get("transcript", [])
    if transcript_data:
        print(f"[VIDEO] TRANSCRIPT sample: {transcript_data[0]}", flush=True)

    ocr_data = insights.get("ocr", [])
    if ocr_data:
        print(f"[VIDEO] OCR sample: {ocr_data[0]}", flush=True)

    keywords_data_debug = insights.get("keywords", [])
    if keywords_data_debug:
        print(f"[VIDEO] KEYWORDS sample: {keywords_data_debug[0]}", flush=True)

    labels_data_debug = insights.get("labels", [])
    if labels_data_debug:
        debug_print(f"[VIDEO_INDEXER] LABELS sample: {labels_data_debug[0]}")

    topics_data_debug = insights.get("topics", [])
    if topics_data_debug:
        debug_print(f"[VIDEO_INDEXER] TOPICS sample: {topics_data_debug[0]}")

    audio_effects_data_debug = insights.get("audioEffects", [])
    if audio_effects_data_debug:
        debug_print(f"[VIDEO_INDEXER] AUDIO_EFFECTS sample: {audio_effects_data_debug[0]}")

    emotions_data_debug = insights.get("emotions", [])
    if emotions_data_debug:
        debug_print(f"[VIDEO_INDEXER] EMOTIONS sample: {emotions_data_debug[0]}")

    sentiments_data_debug = insights.get("sentiments", [])
    if sentiments_data_debug:
        debug_print(f"[VIDEO_INDEXER] SENTIMENTS sample: {sentiments_data_debug[0]}")

    scenes_data_debug = insights.get("scenes", [])
    if scenes_data_debug:
        debug_print(f"[VIDEO_INDEXER] SCENES sample: {scenes_data_debug[0]}")

    shots_data_debug = insights.get("shots", [])
    if shots_data_debug:
        debug_print(f"[VIDEO_INDEXER] SHOTS sample: {shots_data_debug[0]}")

    faces_data_debug = insights.get("faces", [])
    if faces_data_debug:
        debug_print(f"[VIDEO_INDEXER] FACES sample: {faces_data_debug[0]}")

    namedLocations_data_debug = insights.get("namedLocations", [])
    if namedLocations_data_debug:
        debug_print(f"[VIDEO_INDEXER] NAMED_LOCATIONS sample: {namedLocations_data_debug[0]}")

    # Check for other potential label sources
    brands_data_debug = insights.get("brands", [])
    if brands_data_debug:
        debug_print(f"[VIDEO_INDEXER] BRANDS sample: {brands_data_debug[0]}")

    visualContentModeration_debug = insights.get("visualContentModeration", [])
    if visualContentModeration_debug:
        debug_print(f"[VIDEO_INDEXER] VISUAL_MODERATION sample: {visualContentModeration_debug[0]}")

    # Show total counts for all available insights
    print(f"[VIDEO] COUNTS:", flush=True)
    for key in insights.keys():
        value = insights.get(key, [])
        if isinstance(value, list):
            print(f"  {key}: {len(value)} items", flush=True)

    print(f"[VIDEO] ===== END SAMPLE DATA =====\n", flush=True)

    transcript = insights.get("transcript", [])
    ocr_blocks = insights.get("ocr", [])
    keywords_data = insights.get("keywords", [])
    labels_data = insights.get("labels", [])
    topics_data = insights.get("topics", [])
    audio_effects_data = insights.get("audioEffects", [])
    emotions_data = insights.get("emotions", [])
    sentiments_data = insights.get("sentiments", [])
    named_people_data = insights.get("namedPeople", [])
    named_locations_data = insights.get("namedLocations", [])
    speakers_data = insights.get("speakers", [])
    detected_objects_data = insights.get("detectedObjects", [])

    debug_print(f"[VIDEO_INDEXER] Transcript segments found: {len(transcript)}")
    debug_print(f"[VIDEO_INDEXER] OCR blocks found: {len(ocr_blocks)}")
    debug_print(f"[VIDEO_INDEXER] Keywords found: {len(keywords_data)}")
    debug_print(f"[VIDEO_INDEXER] Labels found: {len(labels_data)}")
    debug_print(f"[VIDEO_INDEXER] Topics found: {len(topics_data)}")
    debug_print(f"[VIDEO_INDEXER] Audio effects found: {len(audio_effects_data)}")
    debug_print(f"[VIDEO_INDEXER] Emotions found: {len(emotions_data)}")
    debug_print(f"[VIDEO_INDEXER] Sentiments found: {len(sentiments_data)}")
    debug_print(f"[VIDEO_INDEXER] Named people found: {len(named_people_data)}")
    debug_print(f"[VIDEO_INDEXER] Named locations found: {len(named_locations_data)}")
    debug_print(f"[VIDEO_INDEXER] Speakers found: {len(speakers_data)}")
    debug_print(f"[VIDEO_INDEXER] Detected objects found: {len(detected_objects_data)}")
    debug_print(f"[VIDEO_INDEXER] Insights extracted - Transcript: {len(transcript)}, OCR: {len(ocr_blocks)}, Keywords: {len(keywords_data)}, Labels: {len(labels_data)}, Topics: {len(topics_data)}, Audio: {len(audio_effects_data)}, Emotions: {len(emotions_data)}, Sentiments: {len(sentiments_data)}, People: {len(named_people_data)}, Locations: {len(named_locations_data)}, Objects: {len(detected_objects_data)}")

    if len(transcript) == 0:
        debug_print(f"[VIDEO_INDEXER] WARNING: No transcript data available")
        debug_print(f"[VIDEO_INDEXER] Available insights keys: {list(insights.keys())}")

    # Build context lists for transcript and OCR
    speech_context = [
        {"text": seg["text"].strip(), "start": inst["start"]}
        for seg in transcript if seg.get("text", "").strip()
        for inst in seg.get("instances", [])
    ]
    ocr_context = [
        {"text": block["text"].strip(), "start": inst["start"]}
        for block in ocr_blocks if block.get("text", "").strip()
        for inst in block.get("instances", [])
    ]

    # Build context lists for additional insights
    keywords_context = [
        {"text": kw.get("name", ""), "start": inst["start"]}
        for kw in keywords_data if kw.get("name", "").strip()
        for inst in kw.get("instances", [])
    ]
    labels_context = [
        {"text": label.get("name", ""), "start": inst["start"]}
        for label in labels_data if label.get("name", "").strip()
        for inst in label.get("instances", [])
    ]
    topics_context = [
        {"text": topic.get("name", ""), "start": inst["start"]}
        for topic in topics_data if topic.get("name", "").strip()
        for inst in topic.get("instances", [])
    ]
    audio_effects_context = [
        {"text": ae.get("audioEffectType", ""), "start": inst["start"]}
        for ae in audio_effects_data if ae.get("audioEffectType", "").strip()
        for inst in ae.get("instances", [])
    ]
    emotions_context = [
        {"text": emotion.get("type", ""), "start": inst["start"]}
        for emotion in emotions_data if emotion.get("type", "").strip()
        for inst in emotion.get("instances", [])
    ]
    sentiments_context = [
        {"text": sentiment.get("sentimentType", ""), "start": inst["start"]}
        for sentiment in sentiments_data if sentiment.get("sentimentType", "").strip()
        for inst in sentiment.get("instances", [])
    ]
    named_people_context = [
        {"text": person.get("name", ""), "start": inst["start"]}
        for person in named_people_data if person.get("name", "").strip()
        for inst in person.get("instances", [])
    ]
    named_locations_context = [
        {"text": location.get("name", ""), "start": inst["start"]}
        for location in named_locations_data if location.get("name", "").strip()
        for inst in location.get("instances", [])
    ]
    detected_objects_context = [
        {"text": obj.get("type", ""), "start": inst["start"]}
        for obj in detected_objects_data if obj.get("type", "").strip()
        for inst in obj.get("instances", [])
    ]

    debug_print(f"[VIDEO_INDEXER] Speech context items: {len(speech_context)}")
    debug_print(f"[VIDEO_INDEXER] OCR context items: {len(ocr_context)}")
    debug_print(f"[VIDEO_INDEXER] Keywords context items: {len(keywords_context)}")
    debug_print(f"[VIDEO_INDEXER] Labels context items: {len(labels_context)}")
    debug_print(f"[VIDEO_INDEXER] Topics context items: {len(topics_context)}")
    debug_print(f"[VIDEO_INDEXER] Audio effects context items: {len(audio_effects_context)}")
    debug_print(f"[VIDEO_INDEXER] Emotions context items: {len(emotions_context)}")
    debug_print(f"[VIDEO_INDEXER] Sentiments context items: {len(sentiments_context)}")
    debug_print(f"[VIDEO_INDEXER] Named people context items: {len(named_people_context)}")
    debug_print(f"[VIDEO_INDEXER] Named locations context items: {len(named_locations_context)}")
    debug_print(f"[VIDEO_INDEXER] Detected objects context items: {len(detected_objects_context)}")
    debug_print(f"[VIDEO_INDEXER] Context built - Speech: {len(speech_context)}, OCR: {len(ocr_context)}, Keywords: {len(keywords_context)}, Labels: {len(labels_context)}, People: {len(named_people_context)}, Locations: {len(named_locations_context)}, Objects: {len(detected_objects_context)}")

    if len(speech_context) > 0:
        debug_print(f"[VIDEO_INDEXER] First speech item: {speech_context[0]}")

    # Sort all contexts by timestamp
    speech_context.sort(key=lambda x: to_seconds(x["start"]))
    ocr_context.sort(key=lambda x: to_seconds(x["start"]))
    keywords_context.sort(key=lambda x: to_seconds(x["start"]))
    labels_context.sort(key=lambda x: to_seconds(x["start"]))
    topics_context.sort(key=lambda x: to_seconds(x["start"]))
    audio_effects_context.sort(key=lambda x: to_seconds(x["start"]))
    emotions_context.sort(key=lambda x: to_seconds(x["start"]))
    sentiments_context.sort(key=lambda x: to_seconds(x["start"]))
    named_people_context.sort(key=lambda x: to_seconds(x["start"]))
    named_locations_context.sort(key=lambda x: to_seconds(x["start"]))
    detected_objects_context.sort(key=lambda x: to_seconds(x["start"]))

    debug_print(f"[VIDEO_INDEXER] Starting 30-second chunk processing")
    debug_print(f"[VIDEO_INDEXER] Starting time-based chunk processing - Video duration: {video_duration_seconds}s")
    debug_print(f"[VIDEO_INDEXER] Available insights - Speech: {len(speech_context)}, OCR: {len(ocr_context)}, Keywords: {len(keywords_context)}, Labels: {len(labels_context)}")

    # Check if we have any content at all
    total_insights = len(speech_context) + len(ocr_context) + len(keywords_context) + len(labels_context) + len(topics_context) + len(audio_effects_context) + len(emotions_context) + len(sentiments_context) + len(named_people_context) + len(named_locations_context) + len(detected_objects_context)

    if total_insights == 0 and video_duration_seconds == 0:
        debug_print(f"[VIDEO_INDEXER] ERROR: No insights and no duration information available")
        update_callback(status="VIDEO: no data available")
        return 0

    # Use video duration to create time-based chunks, even without speech
    if video_duration_seconds == 0:
        debug_print(f"[VIDEO_INDEXER] WARNING: No video duration available, estimating from insights")
        # Estimate duration from the latest timestamp in any insight
        max_timestamp = 0
        for context_list in [speech_context, ocr_context, keywords_context, labels_context, topics_context, audio_effects_context, emotions_context, sentiments_context, named_people_context, named_locations_context, detected_objects_context]:
            if context_list:
                max_ts = max(to_seconds(item["start"]) for item in context_list)
                max_timestamp = max(max_timestamp, max_ts)
        video_duration_seconds = max_timestamp + 30  # Add buffer
        debug_print(f"[VIDEO_INDEXER] Estimated duration: {video_duration_seconds}s")

    # Create chunks based on time intervals (30 seconds each)
    num_chunks = int(video_duration_seconds / 30) + (1 if video_duration_seconds % 30 > 0 else 0)
    debug_print(f"[VIDEO_INDEXER] Will create {num_chunks} time-based chunks")

    total = 0
    idx_s = 0
    n_s = len(speech_context)
    idx_o = 0
    n_o = len(ocr_context)
    idx_kw = 0
    n_kw = len(keywords_context)
    idx_lbl = 0
    n_lbl = len(labels_context)
    idx_top = 0
    n_top = len(topics_context)
    idx_ae = 0
    n_ae = len(audio_effects_context)
    idx_emo = 0
    n_emo = len(emotions_context)
    idx_sent = 0
    n_sent = len(sentiments_context)
    idx_people = 0
    n_people = len(named_people_context)
    idx_locations = 0
    n_locations = len(named_locations_context)
    idx_objects = 0
    n_objects = len(detected_objects_context)

    # Process chunks in 30-second intervals based on video duration
    for chunk_num in range(num_chunks):
        window_start = chunk_num * 30.0
        window_end = min((chunk_num + 1) * 30.0, video_duration_seconds)

        debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} window: {window_start}s to {window_end}s")

        # Collect speech for this time window
        speech_lines = []
        while idx_s < n_s and to_seconds(speech_context[idx_s]["start"]) < window_end:
            if to_seconds(speech_context[idx_s]["start"]) >= window_start:
                speech_lines.append(speech_context[idx_s]["text"])
            idx_s += 1
            if idx_s < n_s and to_seconds(speech_context[idx_s]["start"]) >= window_end:
                break

        # Reset idx_s if we went past window_end
        while idx_s > 0 and idx_s < n_s and to_seconds(speech_context[idx_s]["start"]) >= window_end:
            idx_s -= 1
        if idx_s < n_s and to_seconds(speech_context[idx_s]["start"]) < window_end:
            idx_s += 1

        debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} speech lines collected: {len(speech_lines)}")

        # Collect OCR for this time window
        ocr_lines = []
        while idx_o < n_o and to_seconds(ocr_context[idx_o]["start"]) < window_end:
            if to_seconds(ocr_context[idx_o]["start"]) >= window_start:
                ocr_lines.append(ocr_context[idx_o]["text"])
            idx_o += 1
            if idx_o < n_o and to_seconds(ocr_context[idx_o]["start"]) >= window_end:
                break

        while idx_o > 0 and idx_o < n_o and to_seconds(ocr_context[idx_o]["start"]) >= window_end:
            idx_o -= 1
        if idx_o < n_o and to_seconds(ocr_context[idx_o]["start"]) < window_end:
            idx_o += 1

        debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} OCR lines collected: {len(ocr_lines)}")

        # Collect keywords for this time window
        chunk_keywords = []
        while idx_kw < n_kw and to_seconds(keywords_context[idx_kw]["start"]) < window_end:
            if to_seconds(keywords_context[idx_kw]["start"]) >= window_start:
                chunk_keywords.append(keywords_context[idx_kw]["text"])
            idx_kw += 1
            if idx_kw < n_kw and to_seconds(keywords_context[idx_kw]["start"]) >= window_end:
                break
        while idx_kw > 0 and idx_kw < n_kw and to_seconds(keywords_context[idx_kw]["start"]) >= window_end:
            idx_kw -= 1
        if idx_kw < n_kw and to_seconds(keywords_context[idx_kw]["start"]) < window_end:
            idx_kw += 1

        # Collect labels for this time window
        chunk_labels = []
        while idx_lbl < n_lbl and to_seconds(labels_context[idx_lbl]["start"]) < window_end:
            if to_seconds(labels_context[idx_lbl]["start"]) >= window_start:
                chunk_labels.append(labels_context[idx_lbl]["text"])
            idx_lbl += 1
            if idx_lbl < n_lbl and to_seconds(labels_context[idx_lbl]["start"]) >= window_end:
                break
        while idx_lbl > 0 and idx_lbl < n_lbl and to_seconds(labels_context[idx_lbl]["start"]) >= window_end:
            idx_lbl -= 1
        if idx_lbl < n_lbl and to_seconds(labels_context[idx_lbl]["start"]) < window_end:
            idx_lbl += 1

        # Collect topics for this time window
        chunk_topics = []
        while idx_top < n_top and to_seconds(topics_context[idx_top]["start"]) < window_end:
            if to_seconds(topics_context[idx_top]["start"]) >= window_start:
                chunk_topics.append(topics_context[idx_top]["text"])
            idx_top += 1
            if idx_top < n_top and to_seconds(topics_context[idx_top]["start"]) >= window_end:
                break
        while idx_top > 0 and idx_top < n_top and to_seconds(topics_context[idx_top]["start"]) >= window_end:
            idx_top -= 1
        if idx_top < n_top and to_seconds(topics_context[idx_top]["start"]) < window_end:
            idx_top += 1

        # Collect audio effects for this time window
        chunk_audio_effects = []
        while idx_ae < n_ae and to_seconds(audio_effects_context[idx_ae]["start"]) < window_end:
            if to_seconds(audio_effects_context[idx_ae]["start"]) >= window_start:
                chunk_audio_effects.append(audio_effects_context[idx_ae]["text"])
            idx_ae += 1
            if idx_ae < n_ae and to_seconds(audio_effects_context[idx_ae]["start"]) >= window_end:
                break
        while idx_ae > 0 and idx_ae < n_ae and to_seconds(audio_effects_context[idx_ae]["start"]) >= window_end:
            idx_ae -= 1
        if idx_ae < n_ae and to_seconds(audio_effects_context[idx_ae]["start"]) < window_end:
            idx_ae += 1

        # Collect emotions for this time window
        chunk_emotions = []
        while idx_emo < n_emo and to_seconds(emotions_context[idx_emo]["start"]) < window_end:
            if to_seconds(emotions_context[idx_emo]["start"]) >= window_start:
                chunk_emotions.append(emotions_context[idx_emo]["text"])
            idx_emo += 1
            if idx_emo < n_emo and to_seconds(emotions_context[idx_emo]["start"]) >= window_end:
                break
        while idx_emo > 0 and idx_emo < n_emo and to_seconds(emotions_context[idx_emo]["start"]) >= window_end:
            idx_emo -= 1
        if idx_emo < n_emo and to_seconds(emotions_context[idx_emo]["start"]) < window_end:
            idx_emo += 1

        # Collect sentiments for this time window
        chunk_sentiments = []
        while idx_sent < n_sent and to_seconds(sentiments_context[idx_sent]["start"]) < window_end:
            if to_seconds(sentiments_context[idx_sent]["start"]) >= window_start:
                chunk_sentiments.append(sentiments_context[idx_sent]["text"])
            idx_sent += 1
            if idx_sent < n_sent and to_seconds(sentiments_context[idx_sent]["start"]) >= window_end:
                break
        while idx_sent > 0 and idx_sent < n_sent and to_seconds(sentiments_context[idx_sent]["start"]) >= window_end:
            idx_sent -= 1
        if idx_sent < n_sent and to_seconds(sentiments_context[idx_sent]["start"]) < window_end:
            idx_sent += 1

        # Collect named people for this time window
        chunk_people = []
        while idx_people < n_people and to_seconds(named_people_context[idx_people]["start"]) < window_end:
            if to_seconds(named_people_context[idx_people]["start"]) >= window_start:
                chunk_people.append(named_people_context[idx_people]["text"])
            idx_people += 1
            if idx_people < n_people and to_seconds(named_people_context[idx_people]["start"]) >= window_end:
                break
        while idx_people > 0 and idx_people < n_people and to_seconds(named_people_context[idx_people]["start"]) >= window_end:
            idx_people -= 1
        if idx_people < n_people and to_seconds(named_people_context[idx_people]["start"]) < window_end:
            idx_people += 1

        # Collect named locations for this time window
        chunk_locations = []
        while idx_locations < n_locations and to_seconds(named_locations_context[idx_locations]["start"]) < window_end:
            if to_seconds(named_locations_context[idx_locations]["start"]) >= window_start:
                chunk_locations.append(named_locations_context[idx_locations]["text"])
            idx_locations += 1
            if idx_locations < n_locations and to_seconds(named_locations_context[idx_locations]["start"]) >= window_end:
                break
        while idx_locations > 0 and idx_locations < n_locations and to_seconds(named_locations_context[idx_locations]["start"]) >= window_end:
            idx_locations -= 1
        if idx_locations < n_locations and to_seconds(named_locations_context[idx_locations]["start"]) < window_end:
            idx_locations += 1

        # Collect detected objects for this time window
        chunk_objects = []
        while idx_objects < n_objects and to_seconds(detected_objects_context[idx_objects]["start"]) < window_end:
            if to_seconds(detected_objects_context[idx_objects]["start"]) >= window_start:
                chunk_objects.append(detected_objects_context[idx_objects]["text"])
            idx_objects += 1
            if idx_objects < n_objects and to_seconds(detected_objects_context[idx_objects]["start"]) >= window_end:
                break
        while idx_objects > 0 and idx_objects < n_objects and to_seconds(detected_objects_context[idx_objects]["start"]) >= window_end:
            idx_objects -= 1
        if idx_objects < n_objects and to_seconds(detected_objects_context[idx_objects]["start"]) < window_end:
            idx_objects += 1

        # Format timestamp as HH:MM:SS
        hours = int(window_start // 3600)
        minutes = int((window_start % 3600) // 60)
        seconds = int(window_start % 60)
        start_ts = f"{hours:02d}:{minutes:02d}:{seconds:02d}.000"

        chunk_text = " ".join(speech_lines).strip()
        ocr_text = " ".join(ocr_lines).strip()

        # Build enhanced chunk text with insights appended
        if chunk_text:
            # Has speech - append insights to it
            insight_parts = []
            if chunk_keywords:
                insight_parts.append(f"Keywords: {', '.join(chunk_keywords)}")
            if chunk_labels:
                insight_parts.append(f"Visual elements: {', '.join(chunk_labels)}")
            if chunk_topics:
                insight_parts.append(f"Topics: {', '.join(chunk_topics)}")
            if chunk_audio_effects:
                insight_parts.append(f"Audio: {', '.join(chunk_audio_effects)}")
            if chunk_emotions:
                insight_parts.append(f"Emotions: {', '.join(chunk_emotions)}")
            if chunk_sentiments:
                insight_parts.append(f"Sentiment: {', '.join(chunk_sentiments)}")
            if chunk_people:
                insight_parts.append(f"People: {', '.join(chunk_people)}")
            if chunk_locations:
                insight_parts.append(f"Locations: {', '.join(chunk_locations)}")
            if chunk_objects:
                insight_parts.append(f"Objects: {', '.join(chunk_objects)}")

            if insight_parts:
                chunk_text = f"{chunk_text}\n\n{' | '.join(insight_parts)}"
                debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} enhanced with {len(insight_parts)} insight types")
        else:
            # No speech - build chunk text from other insights
            insight_parts = []
            if ocr_text:
                insight_parts.append(f"Visual text: {ocr_text}")
            if chunk_keywords:
                insight_parts.append(f"Keywords: {', '.join(chunk_keywords)}")
            if chunk_labels:
                insight_parts.append(f"Visual elements: {', '.join(chunk_labels)}")
            if chunk_topics:
                insight_parts.append(f"Topics: {', '.join(chunk_topics)}")
            if chunk_audio_effects:
                insight_parts.append(f"Audio: {', '.join(chunk_audio_effects)}")
            if chunk_emotions:
                insight_parts.append(f"Emotions: {', '.join(chunk_emotions)}")
            if chunk_sentiments:
                insight_parts.append(f"Sentiment: {', '.join(chunk_sentiments)}")
            if chunk_people:
                insight_parts.append(f"People: {', '.join(chunk_people)}")
            if chunk_locations:
                insight_parts.append(f"Locations: {', '.join(chunk_locations)}")
            if chunk_objects:
                insight_parts.append(f"Objects: {', '.join(chunk_objects)}")

            chunk_text = ". ".join(insight_parts) if insight_parts else "[No content detected]"
            debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} has no speech; insight text length: {len(chunk_text)}")

        debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} at timestamp {start_ts}")
        debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} text length: {len(chunk_text)}, OCR text length: {len(ocr_text)}")
        debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} insights - Keywords: {len(chunk_keywords)}, Labels: {len(chunk_labels)}, Topics: {len(chunk_topics)}, Audio: {len(chunk_audio_effects)}, Emotions: {len(chunk_emotions)}, Sentiments: {len(chunk_sentiments)}, People: {len(chunk_people)}, Locations: {len(chunk_locations)}, Objects: {len(chunk_objects)}")
        debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1}: timestamp={start_ts}, text_len={len(chunk_text)}, ocr_len={len(ocr_text)}, insights={len(chunk_keywords)}kw/{len(chunk_labels)}lbl/{len(chunk_topics)}top")

        # Skip truly empty chunks (no content at all)
        if chunk_text == "[No content detected]" and not any([chunk_keywords, chunk_labels, chunk_topics, chunk_audio_effects, chunk_emotions, chunk_sentiments, chunk_people, chunk_locations, chunk_objects]):
            debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} is completely empty, skipping")
            continue

        update_callback(current_file_chunk=chunk_num+1, status=f"VIDEO: saving chunk @ {start_ts}")

        try:
            debug_print(f"[VIDEO_INDEXER] Calling save_video_chunk for chunk {chunk_num + 1}")
            save_video_chunk(
                page_text_content=chunk_text,
                ocr_chunk_text=ocr_text,
                start_time=start_ts,
                file_name=original_filename,
                user_id=user_id,
                document_id=document_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id
            )
            debug_print(f"[VIDEO_INDEXER] Chunk {chunk_num + 1} saved successfully")
            total += 1
        except Exception as e:
            if current_extraction(document_id) is not None:
                raise ScreeningError(code="screening_video_chunk_failed") from e
            debug_print(f"[VIDEO_INDEXER] Failed to save chunk {chunk_num + 1}: {str(e)}")
            debug_print(f"[VIDEO_INDEXER] Chunk save traceback: {traceback.format_exc()}")

    debug_print(f"[VIDEO_INDEXER] Chunk processing complete - Total chunks saved: {total}")

    # Extract metadata if enabled and chunks were processed
    settings = get_settings()
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if public_workspace_id:
                args["public_workspace_id"] = public_workspace_id
            elif group_id:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)

            if document_metadata:
                update_fields = {k: v for k, v in document_metadata.items() if v is not None and v != ""}
                if update_fields:
                    update_fields['status'] = "Final metadata extracted"
                    update_callback(**update_fields)
                else:
                    update_callback(status="Final metadata extraction yielded no new info")
        except Exception as e:
            print(f"Warning: Error extracting final metadata for video document {document_id}: {str(e)}")
            update_callback(status=f"Processing complete (metadata extraction warning)")

    update_callback(status=f"VIDEO: done, {total} chunks")
    return total

def calculate_processing_percentage(doc_metadata):
    """
    Calculates a simpler, step-based processing percentage based on status
    and page saving progress.

    Args:
        doc_metadata (dict): The current document metadata dictionary.

    Returns:
        int: The calculated percentage (0-100).
    """
    status = doc_metadata.get('status', '')
    if isinstance(status, str):
        status = status.lower()
    elif isinstance(status, bytes):
        status = status.decode('utf-8').lower()
    elif isinstance(status, dict):
        status = json.dumps(status).lower()


    current_pct = doc_metadata.get('percentage_complete', 0)
    estimated_pages = doc_metadata.get('number_of_pages', 0)
    total_chunks_saved = doc_metadata.get('current_file_chunk', 0)

    # --- Final States ---
    if is_document_processing_complete(status) or current_pct == 100:
        # Ensure it stays 100 if it ever reached it
        return 100
    if is_document_processing_failure(status):
        # Keep the last known percentage on error/failure
        return current_pct

    # --- Calculate percentage based on phase/status ---
    calculated_pct = 0

    # Phase 1: Initial steps up to sending to DI
    if "queued" in status:
        calculated_pct = 0

    elif "sending" in status:
        # Explicitly sending data for analysis
        calculated_pct = 5

    # Phase 3: Saving Pages (The main progress happens here: 10% -> 90%)
    elif "saving page" in status or "saving chunk" in status: # Status indicating the loop saving pages is active
        if estimated_pages > 0:
            # Calculate progress ratio (0.0 to 1.0)
            # Ensure saved count doesn't exceed estimate for the ratio
            safe_chunks_saved = min(total_chunks_saved, estimated_pages)
            progress_ratio = safe_chunks_saved / estimated_pages

            # Map the ratio to the percentage range [10, 90]
            # The range covers 80 percentage points (90 - 10)
            calculated_pct = 5 + (progress_ratio * 80)
        else:
            # If page count is unknown, we can't show granular progress.
            # Stay at the beginning of this phase.
            calculated_pct = 5

    # Phase 4: Final Metadata Extraction (Optional, after page saving)
    elif "extracting final metadata" in status:
        # This phase should start after page saving is effectively done (>=90%)
        # Assign a fixed value during this step.
        calculated_pct = 95

    # Default/Fallback: If status doesn't match known phases,
    # use the current percentage. This handles intermediate statuses like
    # "Chunk X/Y saved" which might occur between "saving page" updates.
    else:
        calculated_pct = current_pct


    # --- Final Adjustments ---

    # Cap at 99% - only "Processing Complete" status should trigger 100%
    final_pct = min(int(round(calculated_pct)), 99)

    # Prevent percentage from going down, unless it's due to an error state (handled above)
    # Compare the newly calculated capped percentage with the value read at the function start
    # This ensures progress is monotonic upwards until completion or error.
    return max(final_pct, current_pct)

def update_document(**kwargs):
    """Update a document and its derived search state.

    Metadata mirrored on search chunks (title, authors, file name, classification, tags) is projected
    by a durable background sync: the request is recorded before the save, the save carries the
    request's token, and the save itself does no per-chunk work. Access-control changes are projected
    to the chunks synchronously and fail closed. Non-strict calls return
    {'updated': bool, 'search_sync': {...}}; strict calls return the saved document, or
    (saved document, search_sync) when return_search_sync is set.
    """
    # Screening state and every screening_* field, including the generated-content
    # exemption, are server-managed and set only when a version is created.
    if SCREENING_FIELD in kwargs or any(str(name).startswith("screening_") for name in kwargs):
        raise ScreeningValidationError("Screening state is managed by the review workflow.")
    if any(field_name in kwargs for field_name in ORIGIN_FIELD_NAMES):
        # Origin is written only when a version is created; no update path may set or change it.
        raise DocumentOriginError()
    document_id = kwargs.get('document_id')
    user_id = kwargs.get('user_id')
    group_id = kwargs.get('group_id')
    public_workspace_id = kwargs.get('public_workspace_id')
    strict = kwargs.pop('strict', False)
    expected_etag = kwargs.pop('expected_etag', None)
    operation_guard = kwargs.pop('operation_guard', None)
    num_chunks_increment = kwargs.pop('num_chunks_increment', 0)
    return_search_sync = kwargs.pop('return_search_sync', False)
    if operation_guard is not None:
        operation_guard()

    if not document_id or not user_id:
        # Cannot proceed without these identifiers
        print("Error: document_id and user_id are required for update_document")
        # Depending on context, you might raise an error or return failure
        raise ValueError("document_id and user_id are required")

    current_time = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    # Choose the correct cosmos_container and query parameters
    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
    elif is_group:
        cosmos_container = cosmos_group_documents_container
    else:
        cosmos_container = cosmos_user_documents_container

    if is_public_workspace:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.public_workspace_id = @public_workspace_id
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@public_workspace_id", "value": public_workspace_id}
        ]
    elif is_group:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.group_id = @group_id
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@group_id", "value": group_id}
        ]
    else:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.user_id = @user_id
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@user_id", "value": user_id}
        ]

    add_file_task_to_file_processing_log(
        document_id=document_id,
        user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
        content=f"Query is {query}, parameters are {parameters}."
    )

    try:
        existing_documents = list(
            cosmos_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )

        status = kwargs.get('status', '')

        if status:
            add_file_task_to_file_processing_log(
                document_id=document_id,
                user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
                content=f"Status: {status}"
            )

        if not existing_documents:
            # Log specific error before raising
            log_msg = f"Document {document_id} not found for user {user_id} during update."
            print(log_msg)
            add_file_task_to_file_processing_log(
                document_id=document_id,
                user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
                content=log_msg
            )
            raise CosmosResourceNotFoundError(
                message=f"Document {document_id} not found",
                status=404
            )


        existing_document = existing_documents[0]
        if strict and (not expected_etag or expected_etag != existing_document.get("_etag")):
            raise ScreeningConflictError()
        capture = current_extraction(document_id)
        if capture is not None and getattr(capture, "heartbeat", None) is not None:
            capture.heartbeat()
        marker = existing_document.get(SCREENING_FIELD)
        if marker is not None and not document_is_available(existing_document):
            requested_status = str(kwargs.get("status") or "").lower()
            if is_document_processing_complete(requested_status):
                kwargs["status"] = "Content review required" if marker.get("review_required") else "Content screening pending"
            if kwargs.get("percentage_complete") == 100:
                kwargs["percentage_complete"] = 99
        if (
            marker is not None and capture is None
            and not is_publication(subject_from_document(existing_document), marker.get("scan_id"))
        ):
            # Metadata edits, including model-generated metadata, apply directly and never
            # start a new hold. Only the inspected source format of the file stays fixed.
            validate_screened_metadata_update(existing_document, kwargs)
        original_percentage = existing_document.get('percentage_complete', 0) # Store for comparison
        # update_document only replaces top-level fields, so a shallow copy keeps the stored state.
        original_document = dict(existing_document)
        reconciles_metadata_warning = False
        if "status" not in kwargs and document_is_available(existing_document):
            resolved_status = resolve_metadata_completion_status(
                existing_document.get("status"), kwargs.get("metadata_extraction_status"),
            )
            if resolved_status != existing_document.get("status"):
                kwargs["status"] = resolved_status
                reconciles_metadata_warning = True

        # 2. Apply updates from kwargs
        update_occurred = False
        metadata_fields_requiring_sync = set()
        acl_changes = {}
        document_search_acl_fields = get_document_search_acl_fields(group_id, public_workspace_id)

        if num_chunks_increment > 0:
            current_num_chunks = existing_document.get('num_chunks', 0)
            existing_document['num_chunks'] = current_num_chunks + num_chunks_increment
            update_occurred = True # Incrementing counts as an update
            add_file_task_to_file_processing_log(
                document_id=document_id,
                user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
                content=f"Incrementing num_chunks by {num_chunks_increment} to {existing_document['num_chunks']}"
            )

        for key, value in kwargs.items():
            if strict and key in {'document_id', 'user_id', 'group_id', 'public_workspace_id'}:
                continue
            previous_value = existing_document.get(key)
            if value is not None and previous_value != value:
                # Avoid overwriting num_chunks if it was just incremented
                if key == 'num_chunks' and num_chunks_increment > 0:
                    continue # Skip direct assignment if increment was used
                existing_document[key] = value
                update_occurred = True
                if key in DOCUMENT_SEARCH_METADATA_FIELD_MAP:
                    metadata_fields_requiring_sync.add(key)
                # Project only real access changes; a missing list and an empty list grant the same
                # access, so legacy normalization never waits on (or fails because of) Search.
                if (
                    key in document_search_acl_fields
                    and _normalize_search_acl_entries(previous_value) != _normalize_search_acl_entries(value)
                ):
                    acl_changes[key] = (previous_value, value)

        # 3. If any update happened, handle timestamps and percentage
        if update_occurred:
            existing_document['last_updated'] = current_time

            # Calculate new percentage based on the *updated* existing_document state
            # This now includes the potentially incremented num_chunks
            new_percentage = calculate_processing_percentage(existing_document)

            # Handle final state overrides for percentage

            status_lower = existing_document.get('status', '')
            if isinstance(status_lower, str):
                status_lower = status_lower.lower()
            elif isinstance(status_lower, bytes):
                status_lower = status_lower.decode('utf-8').lower()
            elif isinstance(status_lower, dict):
                status_lower = json.dumps(status_lower).lower()

            if is_document_processing_complete(status_lower):
                new_percentage = 100
            elif is_document_processing_failure(status_lower):
                 pass # Percentage already calculated by helper based on 'failed' status

            # Ensure percentage doesn't decrease (unless reset on failure or hitting 100)
            # Compare against original_percentage fetched *before* any updates in this call
            if new_percentage < original_percentage and new_percentage != 0 and not is_document_processing_failure(status_lower):
                 existing_document['percentage_complete'] = original_percentage
            else:
                 existing_document['percentage_complete'] = new_percentage

        if strict:
            # Retry the requested projections even when a previous attempt committed the source
            # but did not finish downstream: a strict caller's projected fields are re-requested.
            metadata_fields_requiring_sync.update(
                field for field in DOCUMENT_SEARCH_METADATA_FIELD_MAP
                if field in kwargs and kwargs[field] is not None
            )

        # A held screened document has no released chunks; publication rebuilds them from the document.
        releases_chunks = marker is None or document_is_available(existing_document)

        # 4. Project access-control changes that must reach the search chunks before they are saved,
        # so the index never grants access that Cosmos does not record and a revocation is enforced first.
        acl_changes_after_save = {}
        if acl_changes:
            if operation_guard is not None:
                operation_guard()
            acl_changes_after_save = _project_document_acl_before_save(
                cosmos_container,
                existing_document,
                original_document,
                acl_changes,
                user_id,
                group_id=group_id,
                releases_chunks=releases_chunks,
            )
            add_file_task_to_file_processing_log(
                document_id=document_id,
                user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
                content=f"Projected access changes for fields {sorted(acl_changes)} to search chunks before saving."
            )

        # 5. Durably request the chunk metadata projection alongside this save. A background worker
        # merges it into the search chunks, so the save never waits on the document's chunk count.
        search_sync = {'status': DOCUMENT_SEARCH_SYNC_STATUS_NOT_REQUIRED}
        if metadata_fields_requiring_sync and releases_chunks:
            sync_record = request_document_search_metadata_sync(
                document_id,
                metadata_fields_requiring_sync,
                user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            ) or {}
            existing_document[DOCUMENT_SEARCH_SYNC_TOKEN_FIELD] = sync_record.get('latest_request_token')
            search_sync = {
                'status': DOCUMENT_SEARCH_SYNC_STATUS_PENDING,
                'revision': int(sync_record.get('revision') or 0),
                'fields': sorted(metadata_fields_requiring_sync),
            }

        # 6. Save the document. The sync request's token rides in this same save.
        saved_document = None
        if strict:
            if operation_guard is not None:
                operation_guard()
            saved_document = _upsert_document_and_sync_access_index(
                cosmos_container, existing_document, operation='document_updated', strict=True,
            )
        elif update_occurred:
            if operation_guard is not None:
                operation_guard()
            _upsert_document_and_sync_access_index(
                cosmos_container, existing_document, operation='document_updated',
                strict=reconciles_metadata_warning,
            )

        if search_sync['status'] == DOCUMENT_SEARCH_SYNC_STATUS_PENDING:
            schedule_document_search_metadata_sync(
                document_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )
            add_file_task_to_file_processing_log(
                document_id=document_id,
                user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
                content=f"Queued search chunk sync for fields {search_sync['fields']} at revision {search_sync['revision']}."
            )

        # 7. The group projection fence admits new access entries only once Cosmos records them.
        if acl_changes_after_save:
            _project_document_acl_after_save(
                document_id,
                acl_changes_after_save,
                user_id,
                group_id=group_id,
                document_version=existing_document.get('version'),
                releases_chunks=releases_chunks,
            )

        if strict:
            if return_search_sync:
                return saved_document, search_sync
            return saved_document
        return {'updated': update_occurred, 'search_sync': search_sync}

    except CosmosResourceNotFoundError as e:
        # Error already logged where it was first detected
        print(f"Document {document_id} not found or access denied: {e}")
        raise # Re-raise for the caller to handle
    except Exception as e:
        error_msg = f"Error during update_document for {document_id}: {repr(e)}\nTraceback:\n{traceback.format_exc()}"
        print(error_msg)
        add_file_task_to_file_processing_log(
            document_id=document_id,
            user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
            content=error_msg
        )
        raise # Re-raise the original exception

def _require_screening_chunk_write(metadata):
    if metadata and SCREENING_FIELD in metadata:
        marker = metadata.get(SCREENING_FIELD) or {}
        if (
            marker.get("state") != "publishing"
            or not is_publication(subject_from_document(metadata), marker.get("scan_id"))
        ):
            raise DocumentHeldError("Screened content must be published through its review workflow.")
def _is_usable_vision_analysis(vision_analysis):
    """Return True when a vision analysis succeeded and describes something worth indexing."""
    if not isinstance(vision_analysis, dict) or 'error' in vision_analysis:
        return False

    for field_name in VISION_ANALYSIS_CONTENT_FIELDS:
        field_value = vision_analysis.get(field_name)
        if isinstance(field_value, str):
            if field_value.strip():
                return True
        elif field_value:
            return True
    return False


def _format_vision_analysis_block(vision_analysis):
    """Format a vision analysis as the searchable block appended to an image's chunk text.

    Returns an empty string for a missing, failed, or empty analysis, so an error message from
    the vision model is never indexed as if it described the image.
    """
    if not _is_usable_vision_analysis(vision_analysis):
        return ''

    vision_text_parts = ["\n\n=== AI Vision Analysis ==="]
    vision_text_parts.append(f"Model: {vision_analysis.get('model', 'unknown')}")

    if vision_analysis.get('description'):
        vision_text_parts.append(f"\nDescription: {vision_analysis['description']}")

    if vision_analysis.get('objects'):
        objects_list = vision_analysis['objects']
        if isinstance(objects_list, list):
            vision_text_parts.append(f"\nObjects Detected: {', '.join(str(item) for item in objects_list)}")
        else:
            vision_text_parts.append(f"\nObjects Detected: {objects_list}")

    if vision_analysis.get('text'):
        vision_text_parts.append(f"\nVisible Text: {vision_analysis['text']}")

    if vision_analysis.get('analysis'):
        vision_text_parts.append(f"\nContextual Analysis: {vision_analysis['analysis']}")

    return "\n".join(vision_text_parts)


def _append_vision_block_to_chunk_text(chunk_text, vision_text):
    """Append a vision block to chunk text, dropping its leading blank lines when there is no text."""
    chunk_text = chunk_text or ''
    if not vision_text:
        return chunk_text
    if not chunk_text.strip():
        return vision_text.lstrip()
    return chunk_text + vision_text


def _has_indexable_ocr_text(page_content):
    """Return True when OCR output has text beyond Document Intelligence page-number annotations."""
    text_without_annotations = DI_MARKDOWN_PAGE_ANNOTATION_PATTERN.sub('', str(page_content or ''))
    return bool(text_without_annotations.strip())


def save_chunks(page_text_content, page_number, file_name, user_id, document_id, group_id=None, public_workspace_id=None):
    """
    Save a single chunk (one page) at a time:
      - Build the chunk text, appending the document's AI vision analysis when it has one
      - Generate the embedding from that same text
      - Build chunk metadata
      - Upload to Search index

    A chunk with no text to index, and no vision analysis to stand in for it, is not written.
    """
    capture = current_extraction(document_id)
    if capture is not None:
        capture.add_chunk(page_text_content, page_number)
        return {"staged": True, "staged_units": 1, "total_tokens": 0, "prompt_tokens": 0}
    current_time = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    # Choose the correct cosmos_container and query parameters
    if is_public_workspace:
        pass
    elif is_group:
        pass
    else:
        pass

    try:
        # Update document status
        #num_chunks = 1  # because we only have one chunk (page) here
        #status = f"Processing 1 chunk (page {page_number})"
        #update_document(document_id=document_id, user_id=user_id, status=status)

        add_file_task_to_file_processing_log(
            document_id=document_id,
            user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
            content=(
                f"Saving chunk page_number:{page_number}, file_name:{file_name}, "
                f"text_length:{len(page_text_content or '')}, document_id:{document_id}, "
                f"group_scope:{bool(group_id)}, public_workspace_scope:{bool(public_workspace_id)}"
            )
        )

        if is_public_workspace:
            metadata = get_document_metadata(
                document_id=document_id,
                user_id=user_id,
                public_workspace_id=public_workspace_id
            )
        elif is_group:
            metadata = get_document_metadata(
                document_id=document_id,
                user_id=user_id,
                group_id=group_id
            )
        else:
            metadata = get_document_metadata(
                document_id=document_id,
                user_id=user_id
            )

        if not metadata:
            raise ValueError(f"No metadata found for document {document_id} (group: {is_group})")

        version = metadata.get("version") if metadata.get("version") else 1
        if version is None:
            raise ValueError(f"Metadata for document {document_id} missing 'version' field")

    except Exception as e:
        print(f"Error updating document status or retrieving metadata for document {document_id}: {repr(e)}\nTraceback:\n{traceback.format_exc()}")
        raise

    _require_screening_chunk_write(metadata)
    # Build the stored chunk text before embedding it, so an image's vector reflects its AI vision
    # description rather than only whatever OCR text it happened to contain.
    enhanced_chunk_text = page_text_content or ''
    vision_text = _format_vision_analysis_block(metadata.get('vision_analysis'))
    if vision_text:
        enhanced_chunk_text = _append_vision_block_to_chunk_text(enhanced_chunk_text, vision_text)
        debug_print(
            f"[SAVE_CHUNKS] Appended vision analysis for document {document_id}: "
            f"chunk_text length {len(enhanced_chunk_text)} (original: {len(page_text_content or '')}, "
            f"vision: {len(vision_text)})"
        )
    else:
        debug_print(f"[SAVE_CHUNKS] No usable vision analysis found for document {document_id}")

    if not enhanced_chunk_text.strip():
        log_event(
            "[SAVE_CHUNKS] Skipped a chunk with no text or vision description to index.",
            extra={
                "document_id": document_id,
                "page_number": page_number,
                "file_name": file_name,
            },
            level=logging.WARNING
        )
        return None

    # Generate embedding
    try:
        #status = f"Generating embedding for page {page_number}"
        #update_document(document_id=document_id, user_id=user_id, status=status)
        embedding_input = enhanced_chunk_text
        max_embedding_characters = get_embedding_safe_chunk_characters()

        # Processors bound the page text, not the vision block appended to it. When the block
        # alone pushes a page that fits over the budget -- including an image whose only text
        # is its description -- embed the leading part of the stored text instead of refusing
        # a chunk the page itself never made too large. The full text is still stored below.
        page_text = page_text_content or ''
        if (
            vision_text
            and len(embedding_input) > max_embedding_characters
            and len(page_text) <= max_embedding_characters
        ):
            log_event(
                "[SAVE_CHUNKS] The vision description was clamped for embedding only.",
                extra={
                    "document_id": document_id,
                    "page_number": page_number,
                    "original_characters": len(embedding_input),
                    "clamped_characters": max_embedding_characters,
                },
                level=logging.INFO,
                debug_only=True,
            )
            embedding_input = embedding_input[:max_embedding_characters]

        # Last-resort guard. Every processor bounds its own chunks, so reaching this means content
        # tokenized far worse than estimated. Splitting is not an option here because chunk ids are
        # derived from the page number, so a second chunk would overwrite the first in the search
        # index. Only the embedding input is clamped: the full text is still stored below, so the
        # chunk stays readable and citable and only its vector comes from the leading portion.
        if embedding_input and len(embedding_input) > max_embedding_characters:
            if not active_embedding_profile().legacy:
                raise AIConnectionError(
                    "The chunk is too large for the selected embedding model. Reprocess with smaller chunks.",
                    "embedding_input_too_large",
                )
            log_event(
                "Chunk exceeded the embedding character budget and was clamped for embedding only.",
                extra={
                    "document_id": document_id,
                    "page_number": page_number,
                    "file_name": file_name,
                    "original_characters": len(embedding_input),
                    "clamped_characters": max_embedding_characters
                },
                level=logging.WARNING
            )
            embedding_input = embedding_input[:max_embedding_characters]

        embedding, token_usage = generate_embedding(embedding_input)
    except Exception as e:
        print(f"Error generating embedding for page {page_number} of document {document_id}: {e}")
        raise

    # Build chunk document
    try:
        chunk_id = f"{document_id}_{page_number}"
        chunk_keywords = []
        chunk_summary = ""
        author = ensure_list(metadata.get('authors')) if metadata else []
        title = metadata.get('title', '') if metadata else ''
        document_classification = metadata.get('document_classification', 'None') if metadata else 'None'

        if is_public_workspace:
            chunk_document = {
                "id": chunk_id,
                "document_id": document_id,
                "chunk_id": str(page_number),
                "chunk_text": enhanced_chunk_text,
                "embedding": embedding,
                "file_name": file_name,
                "chunk_keywords": chunk_keywords,
                "chunk_summary": chunk_summary,
                "page_number": page_number,
                "author": author,
                "title": title,
                "document_classification": document_classification,
                "document_tags": metadata.get('tags', []),
                "chunk_sequence": page_number,  # or you can keep an incremental idx
                "upload_date": current_time,
                "version": version,
                "public_workspace_id": public_workspace_id
            }
        elif is_group:
            # Get shared_group_ids from document metadata for group documents
            shared_group_ids = metadata.get('shared_group_ids', []) if metadata else []
            chunk_document = {
                "id": chunk_id,
                "document_id": document_id,
                "chunk_id": str(page_number),
                "chunk_text": enhanced_chunk_text,
                "embedding": embedding,
                "file_name": file_name,
                "chunk_keywords": chunk_keywords,
                "chunk_summary": chunk_summary,
                "page_number": page_number,
                "author": author,
                "title": title,
                "document_classification": document_classification,
                "document_tags": metadata.get('tags', []),
                "chunk_sequence": page_number,  # or you can keep an incremental idx
                "upload_date": current_time,
                "version": version,
                "group_id": group_id,
                "shared_group_ids": shared_group_ids
            }
        else:
            # Get shared_user_ids from document metadata for personal documents
            shared_user_ids = metadata.get('shared_user_ids', []) if metadata else []

            chunk_document = {
                "id": chunk_id,
                "document_id": document_id,
                "chunk_id": str(page_number),
                "chunk_text": enhanced_chunk_text,
                "embedding": embedding,
                "file_name": file_name,
                "chunk_keywords": chunk_keywords,
                "chunk_summary": chunk_summary,
                "page_number": page_number,
                "author": author,
                "title": title,
                "document_classification": document_classification,
                "document_tags": metadata.get('tags', []),
                "chunk_sequence": page_number,  # or you can keep an incremental idx
                "upload_date": current_time,
                "version": version,
                "user_id": user_id,
                "shared_user_ids": shared_user_ids
            }
    except Exception as e:
        print(f"Error creating chunk document for page {page_number} of document {document_id}: {e}")
        raise

    # Upload chunk document to Search
    try:
        #status = f"Uploading page {page_number} of document {document_id} to index."
        #update_document(document_id=document_id, user_id=user_id, status=status)

        if is_public_workspace:
            search_client = CLIENTS["search_client_public"]
        elif is_group:
            search_client = CLIENTS["search_client_group"]
        else:
            search_client = CLIENTS["search_client_user"]
        # Upload as a single-document list
        _execute_document_search_write(
            search_client,
            "upload_documents",
            documents=[chunk_document],
            group_id=group_id if is_group and not is_public_workspace else None,
            document_id=document_id,
            document_version=version,
        )

    except Exception as e:
        print(f"Error uploading chunk document for document {document_id}: {e}")
        raise

    # Return token usage information for accumulation
    return token_usage

def save_chunks_batch(chunks_data, user_id, document_id, group_id=None, public_workspace_id=None):
    """
    Save multiple chunks at once using batch embedding and batch AI Search upload.
    Significantly faster than calling save_chunks() per chunk.

    Args:
        chunks_data: list of dicts with keys: page_text_content, page_number, file_name
        user_id: The user ID
        document_id: The document ID
        group_id: Optional group ID for group documents
        public_workspace_id: Optional public workspace ID for public documents

    Returns:
        dict with 'total_tokens', 'prompt_tokens', 'model_deployment_name'
    """
    capture = current_extraction(document_id)
    if capture is not None:
        for chunk in chunks_data:
            capture.add_chunk(chunk["page_text_content"], chunk["page_number"])
        return {"staged": True, "staged_units": len(chunks_data), "total_tokens": 0, "prompt_tokens": 0}
    from functions_content import generate_embeddings_batch

    current_time = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    # Retrieve metadata once for all chunks
    try:
        if is_public_workspace:
            metadata = get_document_metadata(
                document_id=document_id,
                user_id=user_id,
                public_workspace_id=public_workspace_id
            )
        elif is_group:
            metadata = get_document_metadata(
                document_id=document_id,
                user_id=user_id,
                group_id=group_id
            )
        else:
            metadata = get_document_metadata(
                document_id=document_id,
                user_id=user_id
            )

        if not metadata:
            raise ValueError(f"No metadata found for document {document_id}")

        version = metadata.get("version") if metadata.get("version") else 1
    except Exception as e:
        log_event(f"[SAVE_CHUNKS_BATCH] Error retrieving metadata for document {document_id}: {repr(e)}", level=logging.ERROR)
        raise

    _require_screening_chunk_write(metadata)
    # Build every chunk's stored text first and embed that same text, matching save_chunks().
    vision_text = _format_vision_analysis_block(metadata.get('vision_analysis'))
    chunks_to_save = []
    for chunk_info in chunks_data:
        enhanced_chunk_text = _append_vision_block_to_chunk_text(chunk_info['page_text_content'], vision_text)
        if not enhanced_chunk_text.strip():
            log_event(
                "[SAVE_CHUNKS_BATCH] Skipped a chunk with no text or vision description to index.",
                extra={
                    "document_id": document_id,
                    "page_number": chunk_info.get('page_number'),
                    "file_name": chunk_info.get('file_name'),
                },
                level=logging.WARNING
            )
            continue
        chunks_to_save.append((chunk_info, enhanced_chunk_text))

    total_token_usage = {'total_tokens': 0, 'prompt_tokens': 0, 'model_deployment_name': None}
    if not chunks_to_save:
        return total_token_usage

    # Generate all embeddings in batches
    texts = [enhanced_chunk_text for _, enhanced_chunk_text in chunks_to_save]
    try:
        embedding_results = generate_embeddings_batch(texts)
    except Exception as e:
        log_event(f"[SAVE_CHUNKS_BATCH] Error generating batch embeddings for document {document_id}: {e}", level=logging.ERROR)
        raise

    # Build all chunk documents
    chunk_documents = []

    for idx, (chunk_info, enhanced_chunk_text) in enumerate(chunks_to_save):
        embedding, token_usage = embedding_results[idx]
        page_number = chunk_info['page_number']
        file_name = chunk_info['file_name']

        if token_usage:
            total_token_usage['total_tokens'] += token_usage.get('total_tokens', 0)
            total_token_usage['prompt_tokens'] += token_usage.get('prompt_tokens', 0)
            if not total_token_usage['model_deployment_name']:
                total_token_usage['model_deployment_name'] = token_usage.get('model_deployment_name')

        chunk_id = f"{document_id}_{page_number}"

        if is_public_workspace:
            chunk_document = {
                "id": chunk_id,
                "document_id": document_id,
                "chunk_id": str(page_number),
                "chunk_text": enhanced_chunk_text,
                "embedding": embedding,
                "file_name": file_name,
                "chunk_keywords": [],
                "chunk_summary": "",
                "page_number": page_number,
                "author": [],
                "title": "",
                "document_classification": "None",
                "document_tags": metadata.get('tags', []),
                "chunk_sequence": page_number,
                "upload_date": current_time,
                "version": version,
                "public_workspace_id": public_workspace_id
            }
        elif is_group:
            shared_group_ids = metadata.get('shared_group_ids', []) if metadata else []
            chunk_document = {
                "id": chunk_id,
                "document_id": document_id,
                "chunk_id": str(page_number),
                "chunk_text": enhanced_chunk_text,
                "embedding": embedding,
                "file_name": file_name,
                "chunk_keywords": [],
                "chunk_summary": "",
                "page_number": page_number,
                "author": [],
                "title": "",
                "document_classification": "None",
                "document_tags": metadata.get('tags', []),
                "chunk_sequence": page_number,
                "upload_date": current_time,
                "version": version,
                "group_id": group_id,
                "shared_group_ids": shared_group_ids
            }
        else:
            shared_user_ids = metadata.get('shared_user_ids', []) if metadata else []
            chunk_document = {
                "id": chunk_id,
                "document_id": document_id,
                "chunk_id": str(page_number),
                "chunk_text": enhanced_chunk_text,
                "embedding": embedding,
                "file_name": file_name,
                "chunk_keywords": [],
                "chunk_summary": "",
                "page_number": page_number,
                "author": [],
                "title": "",
                "document_classification": "None",
                "document_tags": metadata.get('tags', []),
                "chunk_sequence": page_number,
                "upload_date": current_time,
                "version": version,
                "user_id": user_id,
                "shared_user_ids": shared_user_ids
            }

        chunk_documents.append(chunk_document)

    # Batch upload to AI Search
    try:
        if is_public_workspace:
            search_client = CLIENTS["search_client_public"]
        elif is_group:
            search_client = CLIENTS["search_client_group"]
        else:
            search_client = CLIENTS["search_client_user"]

        # Upload in sub-batches of 32 to avoid request size limits
        upload_batch_size = 32
        for i in range(0, len(chunk_documents), upload_batch_size):
            sub_batch = chunk_documents[i:i + upload_batch_size]
            _execute_document_search_write(
                search_client,
                "upload_documents",
                documents=sub_batch,
                group_id=group_id if is_group and not is_public_workspace else None,
                document_id=document_id,
                document_version=version,
            )

    except Exception as e:
        log_event(f"[SAVE_CHUNKS_BATCH] Error uploading batch to AI Search for document {document_id}: {e}", level=logging.ERROR)
        raise

    return total_token_usage

def get_document_metadata_for_citations(document_id, user_id=None, group_id=None, public_workspace_id=None):
    """
    Retrieve keywords, abstract, vision analysis, and accessibility metadata from a document
    for creating metadata citations and enriching search context.

    Args:
        document_id: The document's unique identifier
        user_id: User ID (for personal documents)
        group_id: Group ID (for group documents)
        public_workspace_id: Public workspace ID (for public documents)

    Returns:
        dict: Dictionary with metadata fields, or None if document not found
    """
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    # Determine the correct container
    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
    elif is_group:
        cosmos_container = cosmos_group_documents_container
    else:
        cosmos_container = cosmos_user_documents_container

    try:
        # Read the document directly by ID
        document_item = cosmos_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        document_item = assert_document_available(document_item, user_id, group_id, public_workspace_id)

        keywords = document_item.get('keywords', [])
        abstract = document_item.get('abstract', '')
        vision_analysis = document_item.get('vision_analysis')
        accessibility_metadata = document_item.get('accessibility_metadata')
        accessibility_summary = (
            format_accessibility_metadata_for_chat(accessibility_metadata)
            if isinstance(accessibility_metadata, dict) and accessibility_metadata
            else ''
        )

        if keywords or abstract or vision_analysis or accessibility_summary:
            return {
                'keywords': keywords if keywords else [],
                'abstract': abstract if abstract else '',
                'vision_analysis': vision_analysis if isinstance(vision_analysis, dict) else None,
                'accessibility_metadata': accessibility_metadata if isinstance(accessibility_metadata, dict) else None,
                'accessibility_summary': accessibility_summary,
                'title': document_item.get('title', ''),
                'authors': document_item.get('authors', []),
                'language': document_item.get('language', ''),
                'file_name': document_item.get('file_name', 'Unknown')
            }

        return None

    except ScreeningError:
        raise
    except Exception as e:
        # Document not found or error reading - return None silently
        # This is expected for documents without metadata
        return None

def get_all_chunks(document_id, user_id, group_id=None, public_workspace_id=None):
    try:
        return get_ordered_document_chunks(
            document_id=document_id,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
    except ScreeningError:
        raise
    except Exception as e:
        print(f"Error retrieving chunks for document {document_id}: {e}")
        raise

def update_chunk_metadata(chunk_id, user_id, group_id=None, public_workspace_id=None, document_id=None, **kwargs):
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    try:
        search_client = CLIENTS["search_client_public"] if is_public_workspace else CLIENTS["search_client_group"] if is_group else CLIENTS["search_client_user"]
        chunk_item = search_client.get_document(key=chunk_id)

        if not chunk_item:
            raise Exception("Chunk not found")

        if is_public_workspace:
            if chunk_item.get('public_workspace_id') != public_workspace_id:
                raise Exception("Unauthorized access to chunk")
        elif is_group:
            if chunk_item.get('group_id') != group_id:
                raise Exception("Unauthorized access to chunk")
        else:
            if chunk_item.get('user_id') != user_id:
                raise Exception("Unauthorized access to chunk")

        if chunk_item.get('document_id') != document_id:
            raise Exception("Chunk does not belong to document")

        # Update only supported fields based on workspace type
        # Personal workspace documents don't have shared_group_ids in search index
        updatable_fields = [
            'chunk_keywords',
            'chunk_summary',
            'author',
            'title',
            'document_classification',
            'document_tags',
            'shared_user_ids'
        ]

        # Only include shared_group_ids for group workspaces where it exists in the schema
        if is_group:
            updatable_fields.append('shared_group_ids')

        metadata_update = {"id": chunk_id}
        for field in updatable_fields:
            if field in kwargs:
                if field == 'author':
                    metadata_update[field] = ensure_list(kwargs[field])
                else:
                    metadata_update[field] = kwargs[field]

        _execute_document_search_write(
            search_client,
            "merge_documents",
            documents=[metadata_update],
            group_id=group_id if is_group and not is_public_workspace else None,
            document_id=document_id,
            document_version=chunk_item.get("version"),
        )

    except Exception as e:
        print(f"Error updating chunk metadata for chunk {chunk_id}: {e}")
        raise


# Search chunk metadata and access-control synchronization.
#
# Document metadata (title, authors, file name, classification, tags) is mirrored onto every AI
# Search chunk. Edits are projected by a background worker so a save never waits on a document's
# chunk count: update_document() records a durable sync request in the settings container before
# it saves the document, and the worker merges only the changed fields into each chunk in batches.
# Access-control lists are different: they are projected synchronously, so the index never grants
# access that Cosmos does not record.
DOCUMENT_SEARCH_SYNC_RECORD_TYPE = 'document_search_metadata_sync'
DOCUMENT_SEARCH_SYNC_SCHEMA_VERSION = 1
# Each sync request gets a unique token, and the document save that goes with it stores the same
# token. A worker treats the save as landed only when the tokens match, so a value left on the
# document by an earlier request can never be mistaken for a newer one.
DOCUMENT_SEARCH_SYNC_TOKEN_FIELD = 'search_metadata_sync_token'
DOCUMENT_SEARCH_SYNC_STATUS_PENDING = 'pending'
DOCUMENT_SEARCH_SYNC_STATUS_SYNCING = 'syncing'
DOCUMENT_SEARCH_SYNC_STATUS_FAILED = 'failed'
DOCUMENT_SEARCH_SYNC_STATUS_NOT_REQUIRED = 'not_required'
DOCUMENT_SEARCH_SYNC_BATCH_SIZE = 500
DOCUMENT_SEARCH_SYNC_MAX_BATCH_SIZE = 1000
DOCUMENT_SEARCH_SYNC_MAX_BATCH_BYTES = 8 * 1024 * 1024
DOCUMENT_SEARCH_SYNC_LEASE_SECONDS = 600
DOCUMENT_SEARCH_SYNC_LEASE_WAIT_SECONDS = 20
DOCUMENT_SEARCH_SYNC_LEASE_POLL_SECONDS = 2
DOCUMENT_SEARCH_SYNC_PENDING_GRACE_SECONDS = 120
DOCUMENT_SEARCH_SYNC_COMMIT_RECHECK_SECONDS = 60
DOCUMENT_SEARCH_SYNC_UNCOMMITTED_INTENT_SECONDS = 600
DOCUMENT_SEARCH_SYNC_MAX_PASSES = 5
DOCUMENT_SEARCH_SYNC_RECORD_WRITE_ATTEMPTS = 8
DOCUMENT_SEARCH_SYNC_RETRY_DELAYS_SECONDS = (60, 300, 900, 3600, 21600)
# Search writes frozen by a Data Management migration are not failures, so they retry on a short
# fixed delay instead of climbing the backoff ladder.
DOCUMENT_SEARCH_SYNC_FROZEN_RETRY_SECONDS = 300
DOCUMENT_SEARCH_SYNC_WORKER_COUNT = 2
DOCUMENT_SEARCH_SYNC_RECONCILE_BATCH_SIZE = 25
DOCUMENT_SEARCH_SYNC_RECONCILE_TIME_BUDGET_SECONDS = 240
# Cosmos document field -> AI Search chunk field for metadata the background sync projects.
DOCUMENT_SEARCH_METADATA_FIELD_MAP = {
    'title': 'title',
    'authors': 'author',
    'file_name': 'file_name',
    'document_classification': 'document_classification',
    'tags': 'document_tags',
}
# Access lists a projection may carry. A projection never rewrites a key or scope field.
DOCUMENT_SEARCH_ACL_INDEX_FIELDS = frozenset({'shared_user_ids', 'shared_group_ids'})
# Cosmos system properties, and the claim the projection fence adds and removes around each fenced
# Search write. Neither is a change to the document.
DOCUMENT_SEARCH_ACL_REBASE_IGNORED_FIELDS = frozenset({
    '_etag', '_ts', '_rid', '_self', '_attachments', GROUP_DOCUMENT_PROJECTION_WRITER,
})
DOCUMENT_SEARCH_ACL_RETRY_AFTER_SECONDS = 150
DOCUMENT_SEARCH_ACL_DEFERRED_MESSAGE = (
    "Document access was not changed because target Search writes are temporarily frozen. "
    "Retry after the migration finishes."
)
DOCUMENT_SEARCH_ACL_FAILED_MESSAGE = (
    "Document access was not changed because the search index could not be updated. Try again."
)
DOCUMENT_SEARCH_ACL_INCOMPLETE_MESSAGE = (
    "The access change was saved, but the search index has not applied it yet. Try again to finish the update."
)
DOCUMENT_SEARCH_ACL_INCOMPLETE_DEFERRED_MESSAGE = (
    "The access change was saved, but target Search writes are temporarily frozen. "
    "Retry after the migration finishes to complete it."
)
DOCUMENT_SEARCH_ACL_CONFLICT_MESSAGE = (
    "The document changed while its access was being updated. Refresh and try again."
)

_document_search_sync_executor = None
_document_search_sync_lock = threading.Lock()
_document_search_sync_queued_records = set()


def _escape_search_filter_literal(value):
    """Escape a value for an OData single-quoted string literal."""
    return str(value or '').replace("'", "''")


def _resolve_document_chunk_scope(user_id, group_id=None, public_workspace_id=None):
    """Return the chunk field and value that scope a document's active search chunks."""
    if public_workspace_id is not None:
        return 'public_workspace_id', public_workspace_id
    if group_id is not None:
        return 'group_id', group_id
    return 'user_id', user_id


def get_document_search_acl_fields(group_id=None, public_workspace_id=None):
    """Return the document fields that control search access for a workspace scope."""
    if public_workspace_id is not None:
        return ()
    if group_id is not None:
        return ('shared_group_ids',)
    return ('shared_user_ids',)


def _normalize_search_acl_entries(value):
    """Return access entries in a comparable form; a missing list and an empty list are the same."""
    if value is None:
        return []
    entries = value if isinstance(value, (list, tuple, set)) else [value]
    return sorted({str(entry).strip() for entry in entries if str(entry or '').strip()})


def _search_acl_grant_entries(value):
    """Return the access entries that let a principal find the document in search.

    Search matches only approved entries. An entry without a status is treated as approved, so
    removing one is never mistaken for a change that revokes nothing.
    """
    return {
        entry for entry in _normalize_search_acl_entries(value)
        if ',' not in entry or entry.endswith(',approved')
    }


def iter_document_chunk_key_pages(
    document_id,
    user_id,
    group_id=None,
    public_workspace_id=None,
    page_size=None,
):
    """Yield ordered pages of the active search chunk keys for one document.

    Pages by key instead of $skip, so a document's chunk count is never capped and merges that run
    between pages cannot move page boundaries. Only the key is selected, so chunk text and
    embeddings are never downloaded. Archived revision chunks carry an archived scope value and are
    excluded on purpose.
    """
    scope_field, scope_value = _resolve_document_chunk_scope(user_id, group_id, public_workspace_id)
    if not document_id or not scope_value:
        raise ValueError("A document id and workspace scope are required to list document chunks.")

    if page_size is None:
        page_size = DOCUMENT_SEARCH_SYNC_BATCH_SIZE
    page_size = max(1, min(int(page_size), DOCUMENT_SEARCH_SYNC_MAX_BATCH_SIZE))
    search_client = _get_search_client(group_id=group_id, public_workspace_id=public_workspace_id)
    base_filter = (
        f"document_id eq '{_escape_search_filter_literal(document_id)}' "
        f"and {scope_field} eq '{_escape_search_filter_literal(scope_value)}'"
    )
    last_key = None
    while True:
        page_filter = base_filter
        if last_key is not None:
            page_filter = f"{base_filter} and id gt '{_escape_search_filter_literal(last_key)}'"
        results = search_client.search(
            search_text='*',
            filter=page_filter,
            select=['id'],
            order_by=['id asc'],
            top=page_size,
        )
        keys = [str(result.get('id')) for result in results if result.get('id')]
        if not keys:
            return
        if last_key is not None and keys[0] <= last_key:
            raise RuntimeError("Search chunk key paging did not advance.")
        yield keys
        if len(keys) < page_size:
            return
        last_key = keys[-1]


def project_fields_to_document_chunks(
    document_id,
    field_values,
    user_id,
    group_id=None,
    public_workspace_id=None,
    batch_size=None,
    before_batch=None,
    document_version=None,
):
    """Merge index fields into every active chunk of one document and return the chunk count.

    Each merge sends only the chunk key and the supplied fields, so embeddings and unrelated chunk
    fields are never read or rewritten, and concurrent projections of other fields cannot be undone.
    A projection carries either mirrored metadata or the workspace's access list, never both. A group
    access list goes through the document's projection fence, which admits only entries the source
    document records. Metadata merges carry no access or scope field, so they skip the fence and
    never write to the document. Every merge holds the Data Management Search write slot. Raises
    when any batch is not fully acknowledged. before_batch runs ahead of each merge, which lets a
    caller confirm it still owns the work.
    """
    if not field_values:
        return 0

    field_names = set(field_values)
    if field_names & DOCUMENT_SEARCH_ACL_INDEX_FIELDS:
        if not field_names <= set(get_document_search_acl_fields(group_id, public_workspace_id)):
            raise ValueError("An access projection may carry only the workspace's access list.")
    elif not field_names <= set(DOCUMENT_SEARCH_METADATA_FIELD_MAP.values()):
        raise ValueError("A metadata projection may carry only mirrored document metadata.")
    fenced_group_id = group_id if 'shared_group_ids' in field_names else None

    if batch_size is None:
        batch_size = DOCUMENT_SEARCH_SYNC_BATCH_SIZE
    action_bytes = len(json.dumps(field_values, default=str).encode('utf-8')) + len(str(document_id)) + 64
    effective_batch_size = max(
        1,
        min(int(batch_size), DOCUMENT_SEARCH_SYNC_MAX_BATCH_SIZE, DOCUMENT_SEARCH_SYNC_MAX_BATCH_BYTES // action_bytes),
    )
    search_client = _get_search_client(group_id=group_id, public_workspace_id=public_workspace_id)
    chunks_updated = 0
    for chunk_keys in iter_document_chunk_key_pages(
        document_id,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        page_size=effective_batch_size,
    ):
        if before_batch is not None:
            before_batch()
        _execute_document_search_write(
            search_client,
            "merge_documents",
            documents=[{'id': chunk_key, **field_values} for chunk_key in chunk_keys],
            group_id=fenced_group_id,
            document_id=document_id,
            document_version=document_version,
        )
        chunks_updated += len(chunk_keys)
    return chunks_updated


def project_document_acl_to_chunks(
    document_id,
    acl_fields,
    user_id,
    group_id=None,
    public_workspace_id=None,
    document_version=None,
):
    """Project access-control fields to every active chunk of a document.

    Raises DocumentSearchAclProjectionDeferredError while target Search writes are frozen and
    DocumentSearchAclProjectionError for any other failure. Both carry fixed messages that are safe
    to show, so a caller never reports an access change that the search index does not enforce.
    """
    if not acl_fields:
        return 0
    try:
        return project_fields_to_document_chunks(
            document_id,
            acl_fields,
            user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
            document_version=document_version,
        )
    except DataManagementSearchWritesFrozenError as exc:
        raise DocumentSearchAclProjectionDeferredError(DOCUMENT_SEARCH_ACL_DEFERRED_MESSAGE) from exc
    except Exception as exc:
        log_event(
            "[DOCUMENT_SEARCH_SYNC] Search access projection failed.",
            extra={
                'document_id': document_id,
                'fields': sorted(acl_fields),
                'group_id': group_id,
                'public_workspace_id': public_workspace_id,
                'error_type': type(exc).__name__,
            },
            level=logging.ERROR,
        )
        raise DocumentSearchAclProjectionError(DOCUMENT_SEARCH_ACL_FAILED_MESSAGE) from exc


def _document_search_acl_incomplete_error(error):
    """Return the error for a saved access change whose search projection has not finished."""
    search_writes_frozen = isinstance(error, DocumentSearchAclProjectionDeferredError)
    return DocumentMutationPropagationError(
        DOCUMENT_SEARCH_ACL_INCOMPLETE_DEFERRED_MESSAGE if search_writes_frozen else DOCUMENT_SEARCH_ACL_INCOMPLETE_MESSAGE,
        search_writes_frozen=search_writes_frozen,
    )


def describe_document_search_acl_error(error):
    """Return (message, status_code, retry_after_seconds) for an access change Search could not apply.

    Returns None for any other error. Every message is fixed, so no exception text reaches a client.
    """
    if isinstance(error, DocumentSearchAclProjectionDeferredError):
        return DOCUMENT_SEARCH_ACL_DEFERRED_MESSAGE, 503, DOCUMENT_SEARCH_ACL_RETRY_AFTER_SECONDS
    if isinstance(error, DocumentSearchAclProjectionError):
        return DOCUMENT_SEARCH_ACL_FAILED_MESSAGE, 500, None
    if isinstance(error, DocumentMutationPropagationError):
        if error.search_writes_frozen:
            return DOCUMENT_SEARCH_ACL_INCOMPLETE_DEFERRED_MESSAGE, 503, DOCUMENT_SEARCH_ACL_RETRY_AFTER_SECONDS
        return DOCUMENT_SEARCH_ACL_INCOMPLETE_MESSAGE, 500, None
    if isinstance(error, ScreeningConflictError):
        return DOCUMENT_SEARCH_ACL_CONFLICT_MESSAGE, 409, None
    return None


def _document_search_acl_comparable_content(document_item):
    """Return a document without Cosmos system properties or the projection fence's claim."""
    return {
        key: value for key, value in (document_item or {}).items()
        if key not in DOCUMENT_SEARCH_ACL_REBASE_IGNORED_FIELDS
    }


def _rebase_document_after_fenced_acl_projection(
    cosmos_container,
    document_item,
    original_document,
    user_id,
    group_id,
):
    """Adopt the etag a fenced access projection left on a document, or refuse a concurrent change.

    The group projection fence claims and releases a marker on the source document, which changes
    its etag, so the save that follows has to read the document again. When anything other than
    Cosmos system properties and the fence's claim changed, another writer won: Search is projected
    back to the access list Cosmos now records, and the update is refused with a conflict.
    """
    document_id = document_item['id']
    current_document = cosmos_container.read_item(item=document_id, partition_key=document_id)
    if (
        _document_search_acl_comparable_content(current_document)
        == _document_search_acl_comparable_content(original_document)
    ):
        document_item['_etag'] = current_document.get('_etag')
        return current_document

    try:
        project_document_acl_to_chunks(
            document_id,
            {'shared_group_ids': list(current_document.get('shared_group_ids') or [])},
            user_id,
            group_id=group_id,
            document_version=current_document.get('version'),
        )
    except (DocumentSearchAclProjectionDeferredError, DocumentSearchAclProjectionError):
        log_event(
            "[DOCUMENT_SEARCH_SYNC] Search access could not be restored after a concurrent document change.",
            extra={'document_id': document_id, 'group_id': group_id},
            level=logging.WARNING,
        )
    raise ScreeningConflictError()


def _project_document_acl_before_save(
    cosmos_container,
    document_item,
    original_document,
    acl_changes,
    user_id,
    group_id=None,
    releases_chunks=True,
):
    """Project the part of an access change that has to reach Search before Cosmos records it.

    Search may only ever hold a subset of what Cosmos records, so removing search access is enforced
    first and fails closed. A personal list has no projection fence, so its new value is projected
    now. The group projection fence admits only entries the document already records, so a group
    list projects its reduced form (the new list without anything it adds) now and the rest after
    the save. Grants reach only released documents; a held document's chunks are rebuilt from the
    document when it is published. Returns the access changes to project after the save.
    """
    after_save = {}
    for field_name, (previous_value, new_value) in acl_changes.items():
        new_entries = list(new_value or [])
        previous_entries = set(_normalize_search_acl_entries(previous_value))
        reduced_entries = [entry for entry in new_entries if str(entry).strip() in previous_entries]
        revokes_access = bool(_search_acl_grant_entries(previous_value) - _search_acl_grant_entries(new_entries))
        if field_name == 'shared_group_ids':
            if revokes_access:
                projected_chunks = project_document_acl_to_chunks(
                    document_item['id'],
                    {field_name: reduced_entries},
                    user_id,
                    group_id=group_id,
                    document_version=document_item.get('version'),
                )
                if projected_chunks:
                    _rebase_document_after_fenced_acl_projection(
                        cosmos_container, document_item, original_document, user_id, group_id,
                    )
            if not revokes_access or (
                _normalize_search_acl_entries(reduced_entries) != _normalize_search_acl_entries(new_entries)
            ):
                after_save[field_name] = (previous_value, new_entries)
        elif releases_chunks:
            project_document_acl_to_chunks(document_item['id'], {field_name: new_entries}, user_id)
        elif revokes_access:
            project_document_acl_to_chunks(document_item['id'], {field_name: reduced_entries}, user_id)
    return after_save


def _project_document_acl_after_save(
    document_id,
    acl_changes,
    user_id,
    group_id=None,
    document_version=None,
    releases_chunks=True,
):
    """Project the rest of a group access change once Cosmos records it.

    The projection fence now admits the new entries. A grant that does not reach Search raises
    DocumentMutationPropagationError so a retry can complete it; entries that grant nothing, such as
    pending shares, are projected best effort.
    """
    for field_name, (previous_value, new_entries) in acl_changes.items():
        grants_access = bool(_search_acl_grant_entries(new_entries) - _search_acl_grant_entries(previous_value))
        if grants_access and not releases_chunks:
            continue
        try:
            project_document_acl_to_chunks(
                document_id,
                {field_name: new_entries},
                user_id,
                group_id=group_id,
                document_version=document_version,
            )
        except (DocumentSearchAclProjectionDeferredError, DocumentSearchAclProjectionError) as exc:
            if grants_access:
                raise _document_search_acl_incomplete_error(exc) from exc
            log_event(
                "[DOCUMENT_SEARCH_SYNC] An access change that grants no search access was not projected; it is saved.",
                extra={'document_id': document_id, 'group_id': group_id, 'error_type': type(exc).__name__},
                level=logging.WARNING,
            )


def reproject_document_search_acl(document_item, user_id, group_id=None):
    """Project a document's recorded access list to its search chunks again.

    Completes an access change that was saved before its search projection finished, such as an
    approval whose projection failed. Grants reach only released documents; a held document's chunks
    are rebuilt from the document when it is published. Raises DocumentMutationPropagationError, with
    search_writes_frozen set while Search writes are frozen, when the projection fails.
    """
    acl_fields = get_document_search_acl_fields(group_id)
    if not acl_fields or not document_is_available(document_item):
        return 0
    try:
        return project_document_acl_to_chunks(
            document_item['id'],
            {field_name: list(document_item.get(field_name) or []) for field_name in acl_fields},
            document_item.get('user_id') or user_id,
            group_id=group_id,
            document_version=document_item.get('version'),
        )
    except (DocumentSearchAclProjectionDeferredError, DocumentSearchAclProjectionError) as exc:
        raise _document_search_acl_incomplete_error(exc) from exc


def build_document_search_metadata_fields(document_item, fields=None):
    """Return the AI Search chunk values for a document's projected metadata fields."""
    requested_fields = DOCUMENT_SEARCH_METADATA_FIELD_MAP if fields is None else fields
    field_values = {}
    for document_field in requested_fields:
        index_field = DOCUMENT_SEARCH_METADATA_FIELD_MAP.get(document_field)
        if not index_field:
            continue
        value = document_item.get(document_field)
        if document_field == 'authors':
            value = ensure_list(value)
        elif document_field == 'tags':
            value = list(value or [])
        elif document_field == 'file_name' and not value:
            continue
        field_values[index_field] = value
    return field_values


def summarize_document_search_sync(search_syncs):
    """Summarize the search sync outcomes of several document saves for one receipt."""
    pending_count = sum(
        1 for search_sync in search_syncs
        if isinstance(search_sync, dict) and search_sync.get('status') == DOCUMENT_SEARCH_SYNC_STATUS_PENDING
    )
    if pending_count:
        return {'status': DOCUMENT_SEARCH_SYNC_STATUS_PENDING, 'document_count': pending_count}
    return {'status': DOCUMENT_SEARCH_SYNC_STATUS_NOT_REQUIRED}


def _document_search_sync_now():
    return datetime.now(timezone.utc)


def _format_document_search_sync_time(value):
    """Format a UTC timestamp at fixed width so stored values sort and compare as strings."""
    return value.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f+00:00')


def _parse_document_search_sync_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _get_document_search_sync_scope_name(group_id=None, public_workspace_id=None):
    if public_workspace_id is not None:
        return 'public'
    if group_id is not None:
        return 'group'
    return 'personal'


def get_document_search_sync_record_id(document_id, group_id=None, public_workspace_id=None):
    """Return the settings-container id of a document's search metadata sync record."""
    scope_name = _get_document_search_sync_scope_name(group_id, public_workspace_id)
    return f"{DOCUMENT_SEARCH_SYNC_RECORD_TYPE}:{scope_name}:{document_id}"


def _document_search_sync_lease_is_active(record, now):
    expires_at = _parse_document_search_sync_time(record.get('lease_expires_at'))
    return bool(record.get('lease_token')) and expires_at is not None and expires_at > now


def _document_search_sync_intent_is_stale(record, now):
    requested_at = _parse_document_search_sync_time(record.get('requested_at'))
    if requested_at is None:
        return True
    return (now - requested_at).total_seconds() >= DOCUMENT_SEARCH_SYNC_UNCOMMITTED_INTENT_SECONDS


def _is_cosmos_write_conflict(exc):
    return getattr(exc, 'status_code', None) in (409, 412)


def _is_cosmos_not_found(exc):
    return isinstance(exc, CosmosResourceNotFoundError) or getattr(exc, 'status_code', None) == 404


def _read_document_search_sync_record(record_id):
    try:
        return cosmos_settings_container.read_item(item=record_id, partition_key=record_id)
    except Exception as exc:
        if _is_cosmos_not_found(exc):
            return None
        raise


def _replace_document_search_sync_record(record):
    return cosmos_settings_container.replace_item(
        item=record['id'],
        body=record,
        etag=record.get('_etag'),
        match_condition=MatchConditions.IfNotModified,
    )


def request_document_search_metadata_sync(document_id, changed_fields, user_id, group_id=None, public_workspace_id=None):
    """Durably record that changed document metadata must be projected to its search chunks.

    Called before the document itself is saved, so a crash between the two writes leaves a pending
    request for the reconciler instead of silently dropping the projection. Every call stores a new
    request token; the caller saves the same token on the document. Returns the record.
    """
    fields = sorted(set(changed_fields or []) & set(DOCUMENT_SEARCH_METADATA_FIELD_MAP))
    if not fields:
        return None

    request_token = uuid.uuid4().hex
    record_id = get_document_search_sync_record_id(document_id, group_id, public_workspace_id)
    for _attempt in range(DOCUMENT_SEARCH_SYNC_RECORD_WRITE_ATTEMPTS):
        now = _document_search_sync_now()
        now_text = _format_document_search_sync_time(now)
        next_attempt_at = _format_document_search_sync_time(
            now + timedelta(seconds=DOCUMENT_SEARCH_SYNC_PENDING_GRACE_SECONDS)
        )
        record = _read_document_search_sync_record(record_id)
        try:
            if record is None:
                return cosmos_settings_container.create_item(body={
                    'id': record_id,
                    'type': DOCUMENT_SEARCH_SYNC_RECORD_TYPE,
                    'schema_version': DOCUMENT_SEARCH_SYNC_SCHEMA_VERSION,
                    'document_id': document_id,
                    'user_id': user_id,
                    'group_id': group_id,
                    'public_workspace_id': public_workspace_id,
                    'revision': 1,
                    'latest_request_token': request_token,
                    'pending_fields': fields,
                    'status': DOCUMENT_SEARCH_SYNC_STATUS_PENDING,
                    'requested_at': now_text,
                    'updated_at': now_text,
                    'next_attempt_at': next_attempt_at,
                    'attempts': 0,
                    'last_error_type': None,
                    'lease_token': None,
                    'lease_expires_at': None,
                })

            record['revision'] = int(record.get('revision') or 0) + 1
            record['latest_request_token'] = request_token
            record['pending_fields'] = sorted(set(record.get('pending_fields') or []) | set(fields))
            record['requested_at'] = now_text
            record['updated_at'] = now_text
            record['attempts'] = 0
            record['last_error_type'] = None
            # A running worker picks up the new revision itself; otherwise the request waits briefly
            # for the immediate in-process sync before the reconciler may claim it.
            if not _document_search_sync_lease_is_active(record, now):
                record['status'] = DOCUMENT_SEARCH_SYNC_STATUS_PENDING
                record['next_attempt_at'] = next_attempt_at
            return _replace_document_search_sync_record(record)
        except Exception as exc:
            # A conflict means another writer changed the record; not-found means a worker finished
            # and removed it after this read. Either way, re-read and try again.
            if not (_is_cosmos_write_conflict(exc) or _is_cosmos_not_found(exc)):
                raise
    raise RuntimeError("Unable to record the document search metadata sync request.")


def _get_document_search_sync_executor():
    global _document_search_sync_executor
    with _document_search_sync_lock:
        if _document_search_sync_executor is None:
            # A small dedicated pool keeps bulk tag operations from crowding out document uploads on
            # the shared Flask executor and bounds this process's Search write pressure.
            _document_search_sync_executor = ThreadPoolExecutor(
                max_workers=DOCUMENT_SEARCH_SYNC_WORKER_COUNT,
                thread_name_prefix='document-search-sync',
            )
        return _document_search_sync_executor


def schedule_document_search_metadata_sync(document_id, group_id=None, public_workspace_id=None):
    """Queue an immediate in-process sync. The reconciler retries anything that does not run here."""
    record_id = get_document_search_sync_record_id(document_id, group_id, public_workspace_id)
    with _document_search_sync_lock:
        if record_id in _document_search_sync_queued_records:
            return True
        _document_search_sync_queued_records.add(record_id)
    try:
        _get_document_search_sync_executor().submit(_run_scheduled_document_search_metadata_sync, record_id)
        return True
    except Exception as exc:
        with _document_search_sync_lock:
            _document_search_sync_queued_records.discard(record_id)
        log_event(
            "[DOCUMENT_SEARCH_SYNC] Unable to queue a search metadata sync; the reconciler will run it.",
            extra={'record_id': record_id, 'error_type': type(exc).__name__},
            level=logging.WARNING,
        )
        return False


def _run_scheduled_document_search_metadata_sync(record_id):
    with _document_search_sync_lock:
        _document_search_sync_queued_records.discard(record_id)
    try:
        run_document_search_metadata_sync(record_id, lease_wait_seconds=DOCUMENT_SEARCH_SYNC_LEASE_WAIT_SECONDS)
    except Exception as exc:
        log_event(
            "[DOCUMENT_SEARCH_SYNC] Search metadata sync stopped unexpectedly; the reconciler will retry it.",
            extra={'record_id': record_id, 'error_type': type(exc).__name__},
            level=logging.ERROR,
            exceptionTraceback=True,
        )


def _acquire_document_search_sync_lease(record_id, lease_wait_seconds=0):
    """Lease a document's sync record, waiting up to lease_wait_seconds for a running sync."""
    deadline = time.monotonic() + max(0, lease_wait_seconds)
    conflicts = 0
    while True:
        record = _read_document_search_sync_record(record_id)
        if record is None:
            return None
        now = _document_search_sync_now()
        if not _document_search_sync_lease_is_active(record, now):
            lease_expires_at = _format_document_search_sync_time(
                now + timedelta(seconds=DOCUMENT_SEARCH_SYNC_LEASE_SECONDS)
            )
            record.update({
                'lease_token': uuid.uuid4().hex,
                'lease_expires_at': lease_expires_at,
                'next_attempt_at': lease_expires_at,
                'status': DOCUMENT_SEARCH_SYNC_STATUS_SYNCING,
                'updated_at': _format_document_search_sync_time(now),
            })
            try:
                return _replace_document_search_sync_record(record)
            except Exception as exc:
                if not (_is_cosmos_write_conflict(exc) or _is_cosmos_not_found(exc)):
                    raise
                conflicts += 1
                if conflicts >= DOCUMENT_SEARCH_SYNC_RECORD_WRITE_ATTEMPTS:
                    return None
                continue
        if time.monotonic() >= deadline:
            return None
        time.sleep(DOCUMENT_SEARCH_SYNC_LEASE_POLL_SECONDS)


def _renew_document_search_sync_lease(record_id, lease_token):
    """Confirm this worker still holds the lease, extending it once half of it has elapsed."""
    for _attempt in range(DOCUMENT_SEARCH_SYNC_RECORD_WRITE_ATTEMPTS):
        record = _read_document_search_sync_record(record_id)
        if record is None or record.get('lease_token') != lease_token:
            raise DocumentSearchSyncLeaseLostError("The document search sync lease was lost.")
        now = _document_search_sync_now()
        expires_at = _parse_document_search_sync_time(record.get('lease_expires_at'))
        if expires_at is not None and (expires_at - now).total_seconds() > DOCUMENT_SEARCH_SYNC_LEASE_SECONDS / 2:
            return record
        lease_expires_at = _format_document_search_sync_time(
            now + timedelta(seconds=DOCUMENT_SEARCH_SYNC_LEASE_SECONDS)
        )
        record.update({
            'lease_expires_at': lease_expires_at,
            'next_attempt_at': lease_expires_at,
            'updated_at': _format_document_search_sync_time(now),
        })
        try:
            return _replace_document_search_sync_record(record)
        except Exception as exc:
            if _is_cosmos_not_found(exc):
                raise DocumentSearchSyncLeaseLostError("The document search sync lease was lost.") from exc
            if not _is_cosmos_write_conflict(exc):
                raise
    raise DocumentSearchSyncLeaseLostError("The document search sync lease could not be renewed.")


def _release_document_search_sync_lease(record_id, lease_token):
    """Hand a still-pending record back to the reconciler without waiting for a retry delay."""
    for _attempt in range(DOCUMENT_SEARCH_SYNC_RECORD_WRITE_ATTEMPTS):
        record = _read_document_search_sync_record(record_id)
        if record is None or record.get('lease_token') != lease_token:
            return
        now_text = _format_document_search_sync_time(_document_search_sync_now())
        record.update({
            'status': DOCUMENT_SEARCH_SYNC_STATUS_PENDING,
            'lease_token': None,
            'lease_expires_at': None,
            'next_attempt_at': now_text,
            'updated_at': now_text,
        })
        try:
            _replace_document_search_sync_record(record)
            return
        except Exception as exc:
            if _is_cosmos_not_found(exc):
                return
            if not _is_cosmos_write_conflict(exc):
                raise


def _record_document_search_sync_failure(record_id, lease_token, error):
    """Release the lease and schedule a retry: a short fixed delay while Search writes are frozen,
    otherwise an increasing backoff."""
    search_writes_frozen = isinstance(error, DataManagementSearchWritesFrozenError)
    for _attempt in range(DOCUMENT_SEARCH_SYNC_RECORD_WRITE_ATTEMPTS):
        record = _read_document_search_sync_record(record_id)
        if record is None or record.get('lease_token') != lease_token:
            return None
        now = _document_search_sync_now()
        attempts = int(record.get('attempts') or 0)
        if search_writes_frozen:
            status = DOCUMENT_SEARCH_SYNC_STATUS_PENDING
            retry_delay_seconds = DOCUMENT_SEARCH_SYNC_FROZEN_RETRY_SECONDS
        else:
            attempts += 1
            status = DOCUMENT_SEARCH_SYNC_STATUS_FAILED
            retry_delays = DOCUMENT_SEARCH_SYNC_RETRY_DELAYS_SECONDS
            retry_delay_seconds = retry_delays[min(attempts, len(retry_delays)) - 1]
        record.update({
            'status': status,
            'attempts': attempts,
            'last_error_type': type(error).__name__,
            'last_failed_at': _format_document_search_sync_time(now),
            'next_attempt_at': _format_document_search_sync_time(now + timedelta(seconds=retry_delay_seconds)),
            'lease_token': None,
            'lease_expires_at': None,
            'updated_at': _format_document_search_sync_time(now),
        })
        try:
            return _replace_document_search_sync_record(record)
        except Exception as exc:
            if _is_cosmos_not_found(exc):
                return None
            if not _is_cosmos_write_conflict(exc):
                raise
    return None


def _complete_document_search_sync_pass(record_id, lease_token, synced_revision, document_committed):
    """Record the outcome of one projection pass.

    Returns ('complete' | 'continue' | 'deferred' | 'lost', record). 'continue' means a newer edit
    arrived during the pass and the worker keeps its lease to project it. 'deferred' means the
    document write for this request has not landed yet, so the request is re-checked shortly.
    """
    for _attempt in range(DOCUMENT_SEARCH_SYNC_RECORD_WRITE_ATTEMPTS):
        record = _read_document_search_sync_record(record_id)
        if record is None:
            return 'complete', None
        if record.get('lease_token') != lease_token:
            return 'lost', record
        now = _document_search_sync_now()
        try:
            if int(record.get('revision') or 0) > synced_revision:
                lease_expires_at = _format_document_search_sync_time(
                    now + timedelta(seconds=DOCUMENT_SEARCH_SYNC_LEASE_SECONDS)
                )
                record.update({
                    'lease_expires_at': lease_expires_at,
                    'next_attempt_at': lease_expires_at,
                    'updated_at': _format_document_search_sync_time(now),
                })
                return 'continue', _replace_document_search_sync_record(record)
            if not document_committed:
                record.update({
                    'status': DOCUMENT_SEARCH_SYNC_STATUS_PENDING,
                    'lease_token': None,
                    'lease_expires_at': None,
                    'next_attempt_at': _format_document_search_sync_time(
                        now + timedelta(seconds=DOCUMENT_SEARCH_SYNC_COMMIT_RECHECK_SECONDS)
                    ),
                    'updated_at': _format_document_search_sync_time(now),
                })
                return 'deferred', _replace_document_search_sync_record(record)
            cosmos_settings_container.delete_item(
                item=record_id,
                partition_key=record_id,
                etag=record.get('_etag'),
                match_condition=MatchConditions.IfNotModified,
            )
            return 'complete', None
        except Exception as exc:
            if _is_cosmos_not_found(exc):
                return 'complete', None
            if not _is_cosmos_write_conflict(exc):
                raise
    raise RuntimeError("Unable to record the document search metadata sync result.")


def _delete_document_search_sync_record(record_id):
    try:
        cosmos_settings_container.delete_item(item=record_id, partition_key=record_id)
    except Exception as exc:
        if not _is_cosmos_not_found(exc):
            raise


def _read_document_for_search_sync(record):
    """Read the document a sync record targets, only while it still belongs to that scope."""
    document_id = record.get('document_id')
    group_id = record.get('group_id')
    public_workspace_id = record.get('public_workspace_id')
    container = _get_documents_container(group_id=group_id, public_workspace_id=public_workspace_id)
    try:
        document_item = container.read_item(item=document_id, partition_key=document_id)
    except Exception as exc:
        if _is_cosmos_not_found(exc):
            return None
        raise
    if public_workspace_id is not None:
        belongs_to_scope = document_item.get('public_workspace_id') == public_workspace_id
    elif group_id is not None:
        belongs_to_scope = document_item.get('group_id') == group_id
    else:
        belongs_to_scope = document_item.get('user_id') == record.get('user_id')
    return document_item if belongs_to_scope else None


def _approved_search_share_principals(entries):
    """Return the users or groups whose approved share lets them find a document in search."""
    principals = []
    for entry in _normalize_search_acl_entries(entries):
        principal, _separator, status = entry.partition(',')
        if principal and status == 'approved':
            principals.append(principal)
    return principals


def _invalidate_document_search_results_cache(document_item, group_id=None, public_workspace_id=None):
    """Drop cached search results that can include a document once a sync has changed its chunks.

    Routes clear the cache when a change is saved, but a search that ran while the sync was still
    merging could otherwise keep serving the old values until its cache entry expires. Recipients of
    approved shares cache their own results, so theirs are cleared too. Best effort.
    """
    try:
        if public_workspace_id is not None:
            invalidate_public_workspace_search_cache(public_workspace_id)
        elif group_id is not None:
            invalidate_group_search_cache(group_id)
            for shared_group_id in _approved_search_share_principals(document_item.get('shared_group_ids')):
                invalidate_group_search_cache(shared_group_id)
        else:
            owner_user_id = document_item.get('user_id')
            if owner_user_id:
                invalidate_personal_search_cache(owner_user_id)
            for shared_user_id in _approved_search_share_principals(document_item.get('shared_user_ids')):
                invalidate_personal_search_cache(shared_user_id)
    except Exception as exc:
        log_event(
            "[DOCUMENT_SEARCH_SYNC] Cached search results were not cleared after a search metadata sync.",
            extra={'document_id': document_item.get('id'), 'error_type': type(exc).__name__},
            level=logging.WARNING,
        )


def run_document_search_metadata_sync(record_id, lease_wait_seconds=0):
    """Project a document's pending metadata to all of its search chunks.

    Serialized per document by a lease on the sync record. Every pass projects the latest saved value
    of each pending field, so a retry also heals chunks a failed pass left behind. A held screened
    document has no released chunks and publication rebuilds them from the document, so it has
    nothing to sync. The worker never writes to the document. Failures are recorded on the record
    with a retry delay. Returns a status summary.
    """
    record = _acquire_document_search_sync_lease(record_id, lease_wait_seconds)
    if record is None:
        return {'status': 'not_started', 'record_id': record_id}

    lease_token = record.get('lease_token')
    document_id = record.get('document_id')
    group_id = record.get('group_id')
    public_workspace_id = record.get('public_workspace_id')
    chunks_updated = 0
    for _pass in range(DOCUMENT_SEARCH_SYNC_MAX_PASSES):
        revision = int(record.get('revision') or 0)
        pending_fields = list(record.get('pending_fields') or [])
        try:
            document_item = _read_document_for_search_sync(record)
            if document_item is None:
                _delete_document_search_sync_record(record_id)
                return {'status': 'document_missing', 'record_id': record_id}

            chunks_updated = 0
            if document_is_available(document_item):
                # Personal chunks are scoped by the owner; group and public chunks by their workspace.
                owner_user_id = document_item.get('user_id') or record.get('user_id')
                chunks_updated = project_fields_to_document_chunks(
                    document_id,
                    build_document_search_metadata_fields(document_item, pending_fields),
                    owner_user_id,
                    group_id=group_id,
                    public_workspace_id=public_workspace_id,
                    before_batch=lambda: _renew_document_search_sync_lease(record_id, lease_token),
                )
                if 'tags' in pending_fields:
                    # Blob tag metadata is informational; this refresh is best effort and never fails the pass.
                    propagate_tags_to_blob_metadata(
                        document_id,
                        document_item.get('tags') or [],
                        owner_user_id,
                        group_id,
                        public_workspace_id,
                    )
                if chunks_updated:
                    _invalidate_document_search_results_cache(
                        document_item,
                        group_id=group_id,
                        public_workspace_id=public_workspace_id,
                    )
        except DocumentSearchSyncLeaseLostError:
            log_event(
                "[DOCUMENT_SEARCH_SYNC] Search metadata sync stopped after another worker took over.",
                extra={'record_id': record_id, 'document_id': document_id},
                level=logging.WARNING,
            )
            return {'status': 'lost', 'record_id': record_id}
        except Exception as exc:
            failure_record = _record_document_search_sync_failure(record_id, lease_token, exc)
            log_event(
                "[DOCUMENT_SEARCH_SYNC] Search metadata sync failed; it will be retried.",
                extra={
                    'record_id': record_id,
                    'document_id': document_id,
                    'fields': pending_fields,
                    'attempts': (failure_record or {}).get('attempts'),
                    'next_attempt_at': (failure_record or {}).get('next_attempt_at'),
                    'error_type': type(exc).__name__,
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )
            return {'status': 'failed', 'record_id': record_id, 'error_type': type(exc).__name__}

        now = _document_search_sync_now()
        # Only the save that carries this request's token proves the projected values are current.
        latest_request_token = record.get('latest_request_token')
        document_committed = (
            bool(latest_request_token)
            and document_item.get(DOCUMENT_SEARCH_SYNC_TOKEN_FIELD) == latest_request_token
        ) or _document_search_sync_intent_is_stale(record, now)
        outcome, next_record = _complete_document_search_sync_pass(
            record_id,
            lease_token,
            revision,
            document_committed,
        )
        if outcome != 'continue':
            return {'status': outcome, 'record_id': record_id, 'chunks_updated': chunks_updated}
        record = next_record

    _release_document_search_sync_lease(record_id, lease_token)
    return {'status': DOCUMENT_SEARCH_SYNC_STATUS_PENDING, 'record_id': record_id, 'chunks_updated': chunks_updated}


def process_due_document_search_metadata_syncs(max_records=None, time_budget_seconds=None):
    """Run search metadata syncs that are due for a retry or were never picked up.

    Used by the background reconciler. Covers syncs whose in-process run failed, never started
    because the process restarted, or lost their lease when a worker stopped mid-sync.
    """
    if max_records is None:
        max_records = DOCUMENT_SEARCH_SYNC_RECONCILE_BATCH_SIZE
    if time_budget_seconds is None:
        time_budget_seconds = DOCUMENT_SEARCH_SYNC_RECONCILE_TIME_BUDGET_SECONDS
    started = time.monotonic()
    due_records = list(cosmos_settings_container.query_items(
        query=(
            'SELECT TOP @limit c.id FROM c '
            'WHERE c.type = @type AND c.next_attempt_at <= @now '
            'ORDER BY c.next_attempt_at ASC'
        ),
        parameters=[
            {'name': '@limit', 'value': int(max_records)},
            {'name': '@type', 'value': DOCUMENT_SEARCH_SYNC_RECORD_TYPE},
            {'name': '@now', 'value': _format_document_search_sync_time(_document_search_sync_now())},
        ],
        enable_cross_partition_query=True,
    ))
    summary = {'due': len(due_records), 'processed': 0, 'complete': 0, 'failed': 0}
    for due_record in due_records:
        if time.monotonic() - started >= time_budget_seconds:
            break
        try:
            result = run_document_search_metadata_sync(due_record.get('id'))
        except Exception as exc:
            log_event(
                "[DOCUMENT_SEARCH_SYNC] Search metadata reconciliation failed for a document.",
                extra={'record_id': due_record.get('id'), 'error_type': type(exc).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            summary['failed'] += 1
            continue
        summary['processed'] += 1
        if result.get('status') == 'complete':
            summary['complete'] += 1
        elif result.get('status') == 'failed':
            summary['failed'] += 1
    return summary


def get_pdf_page_count(pdf_path: str) -> int:
    """
    Returns the total number of pages in the given PDF using PyMuPDF.
    """
    try:
        with fitz.open(pdf_path) as doc:
            return doc.page_count
    except Exception as e:
        print(f"Error reading PDF page count: {e}")
        return 0

def chunk_pdf(input_pdf_path: str, max_pages: int = 500) -> list:
    """
    Splits a PDF into multiple PDFs, each with up to `max_pages` pages,
    using PyMuPDF. Returns a list of file paths for the newly created chunks.
    """
    chunks = []
    try:
        with fitz.open(input_pdf_path) as doc:
            total_pages = doc.page_count
            current_page = 0
            chunk_index = 1

            base_name, ext = os.path.splitext(input_pdf_path)

            # Loop through the PDF in increments of `max_pages`
            while current_page < total_pages:
                end_page = min(current_page + max_pages, total_pages)

                # Create a new, empty document for this chunk
                chunk_doc = fitz.open()

                # Insert the range of pages in one go
                chunk_doc.insert_pdf(doc, from_page=current_page, to_page=end_page - 1)

                chunk_pdf_path = f"{base_name}_chunk_{chunk_index}{ext}"
                chunk_doc.save(chunk_pdf_path)
                chunk_doc.close()

                chunks.append(chunk_pdf_path)

                current_page = end_page
                chunk_index += 1

    except Exception as e:
        print(f"Error chunking PDF: {e}")

    return chunks


def get_document_record(user_id, document_id, group_id=None, public_workspace_id=None):
    """Return a document record when the caller has access to it, otherwise None."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    cosmos_container = _get_documents_container(
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )

    try:
        document_item = cosmos_container.read_item(
            item=document_id,
            partition_key=document_id,
        )
    except CosmosResourceNotFoundError:
        return None
    except Exception as e:
        print(f"Error retrieving document record {document_id}: {e}")
        return None

    if is_public_workspace:
        if document_item.get('public_workspace_id') != public_workspace_id:
            return None
        return _normalize_document_enhanced_citations(document_item)

    if is_group:
        shared_group_ids = document_item.get('shared_group_ids', [])
        if (
            document_item.get('group_id') != group_id
            and not any(str(entry).startswith(f"{group_id},") for entry in shared_group_ids)
        ):
            return None
        return _normalize_document_enhanced_citations(document_item)

    shared_user_ids = document_item.get('shared_user_ids', [])
    if (
        document_item.get('user_id') != user_id
        and not any(str(entry).startswith(f"{user_id},") for entry in shared_user_ids)
    ):
        return None

    return _normalize_document_enhanced_citations(document_item)


def get_ordered_document_chunks(document_id, user_id, group_id=None, public_workspace_id=None, max_chunks=None, *, native_only=False):
    """Return ordered chunk records for a document after access has been verified."""
    document_item = get_document_record(
        user_id=user_id,
        document_id=document_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )

    if not document_item:
        return []

    document_item = assert_document_available(document_item, user_id, group_id, public_workspace_id)

    search_client = _get_search_client(
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    scope_field = 'public_workspace_id' if public_workspace_id is not None else ('group_id' if group_id is not None else 'user_id')
    select_fields = [
        'id',
        'document_id',
        'chunk_text',
        'chunk_id',
        'file_name',
        scope_field,
        'version',
        'chunk_sequence',
        'page_number',
        'upload_date',
        'document_classification',
        'document_tags',
        'author',
        'chunk_keywords',
        'title',
        'chunk_summary',
    ]
    escaped_document_id = str(document_id).replace("'", "''")
    search_kwargs = {
        'search_text': '*',
        'filter': f"document_id eq '{escaped_document_id}'",
        'select': ','.join(select_fields),
    }
    if max_chunks is not None:
        search_kwargs['top'] = max(1, int(max_chunks))
    if native_only:
        search_kwargs.update(search_text='"Excel native inspection"', search_fields=['chunk_text'])

    try:
        results = list(search_client.search(**search_kwargs))
    except Exception as error:
        log_event(
            "[DOCUMENT_METADATA] Document evidence retrieval failed.",
            level=logging.WARNING, extra={"document_id": document_id, "error_type": type(error).__name__},
        )
        raise

    ordered_chunks = []
    for result in results:
        ordered_chunks.append({
            'id': result.get('id'),
            'document_id': result.get('document_id'),
            'chunk_text': result.get('chunk_text', ''),
            'chunk_id': result.get('chunk_id'),
            'file_name': result.get('file_name'),
            'user_id': result.get('user_id') if scope_field == 'user_id' else document_item.get('user_id'),
            'group_id': result.get('group_id') if scope_field == 'group_id' else document_item.get('group_id'),
            'public_workspace_id': result.get('public_workspace_id') if scope_field == 'public_workspace_id' else document_item.get('public_workspace_id'),
            'version': result.get('version'),
            'chunk_sequence': result.get('chunk_sequence', 0),
            'page_number': result.get('page_number'),
            'upload_date': result.get('upload_date'),
            'document_classification': result.get('document_classification'),
            'document_tags': result.get('document_tags', []),
            'author': result.get('author'),
            'chunk_keywords': result.get('chunk_keywords'),
            'title': result.get('title'),
            'chunk_summary': result.get('chunk_summary'),
        })

    ordered_chunks.sort(
        key=lambda chunk: (
            _safe_int(chunk.get('page_number')) if chunk.get('page_number') is not None else 10**9,
            _safe_int(chunk.get('chunk_sequence')),
            str(chunk.get('id') or ''),
        )
    )
    return assert_document_chunks_available(
        ordered_chunks, document_item, user_id, group_id, public_workspace_id,
        expected_chunk_count=document_item.get("num_chunks") if max_chunks is None and not native_only else None,
    )

def get_documents(user_id, group_id=None, public_workspace_id=None):
    try:
        collect_shadow_metrics = is_document_access_shadow_validation_enabled()
        if collect_shadow_metrics:
            documents, source_query_metrics = _query_accessible_documents(
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                collect_diagnostics=True,
            )
        else:
            documents = _query_accessible_documents(
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )
            source_query_metrics = None
        current_documents = sort_documents(select_current_documents(documents))
        source_scope = DOCUMENT_ACCESS_SCOPE_PERSONAL
        shadow_group_ids = None
        if public_workspace_id is not None:
            source_scope = DOCUMENT_ACCESS_SCOPE_PUBLIC
        elif group_id is not None:
            source_scope = DOCUMENT_ACCESS_SCOPE_GROUP
            shadow_group_ids = [group_id]
        validate_document_access_index_shadow(
            current_documents,
            source_scope=source_scope,
            user_id=user_id,
            group_ids=shadow_group_ids,
            public_workspace_id=public_workspace_id,
            source_query_metrics=source_query_metrics,
            context='functions_documents.get_documents',
        )
        return jsonify({"documents": [public_document_payload(item) for item in current_documents]}), 200
    except Exception as e:
        log_route_exception('get_documents', e)
        return jsonify({'error': 'Error retrieving documents.'}), 500


def _indexed_chunk_count_for_document(document):
    scope_field = (
        "public_workspace_id" if document.get("public_workspace_id") is not None
        else "group_id" if document.get("group_id") is not None else "user_id"
    )
    scope_value = document.get(scope_field)
    if document.get("is_current_version") is False or document.get("search_visibility_state") == "archived":
        scope_value = _build_archived_scope_value(scope_value)
    return count_indexed_chunks(
        _get_search_client(
            group_id=document.get("group_id"), public_workspace_id=document.get("public_workspace_id"),
        ),
        document["id"], document.get("version") or 1, scope_field, scope_value,
    )


def _document_with_current_bookkeeping(document):
    """Read-only compatibility for completed records saved before chunk bookkeeping was fixed."""
    if not document_is_available(document):
        return document
    result = dict(document)
    result["status"] = resolve_metadata_completion_status(
        document.get("status"), document.get("metadata_extraction_status"),
    )
    result["num_chunks"] = chunk_count_for_response(document)
    if is_document_processing_complete(result["status"]) and result["num_chunks"] is None:
        count = _indexed_chunk_count_for_document(document)
        result["num_chunks"] = count
        result[INDEXED_CHUNK_COUNT_VERSION_FIELD] = document.get("version") or 1
        remember_verified_chunk_count(document, count)
    return result


def _update_failed_document_chunk_count(document_id, user_id, update_callback, group_id=None, public_workspace_id=None):
    """Keep acknowledged partial indexing visible without hiding the processing failure."""
    try:
        document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
        if document and document_is_available(document):
            update_callback(
                num_chunks=_indexed_chunk_count_for_document(document),
                indexed_chunk_count_version=document.get("version") or 1,
            )
    except Exception as error:
        log_event(
            "[DOCUMENTS] Failed document chunk count could not be reconciled.",
            extra={"document_id": document_id, "error_type": type(error).__name__},
            level=logging.WARNING,
        )


def get_document(user_id, document_id, group_id=None, public_workspace_id=None, include_origin_summary=False):
    try:
        document_record = get_document_record(
            user_id=user_id,
            document_id=document_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )

        if not document_record:
            return jsonify({'error': 'Document not found or access denied'}), 404

        payload = public_document_payload(document_record)
        if is_document_processing_complete(payload.get("status")):
            bookkeeping = _document_with_current_bookkeeping(document_record)
            payload["num_chunks"] = bookkeeping.get("num_chunks")
            payload["status"] = bookkeeping.get("status")
        # Held documents project no origin_kind, so they never resolve an origin summary.
        if include_origin_summary and payload.get(ORIGIN_KIND_FIELD):
            remember_document_origin_summary(user_id, document_record)
        return jsonify(payload), 200

    except Exception as e:
        log_event(
            "[DOCUMENTS] Document details could not be retrieved.",
            extra={"document_id": document_id, "error_type": type(e).__name__},
            level=logging.WARNING,
        )
        return jsonify({'error': 'Unable to retrieve document details.'}), 500

def get_latest_version(document_id, user_id, group_id=None, public_workspace_id=None):
    try:
        target_document = _get_documents_container(
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        ).read_item(item=document_id, partition_key=document_id)
        family_documents = _get_document_family_items_from_document(
            target_document,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
        current_document = _choose_current_document(family_documents)
        return current_document.get('version') if current_document else None
    except Exception as e:
        return None

def get_document_version(user_id, document_id, version, group_id=None, public_workspace_id=None):
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
    elif is_group:
        cosmos_container = cosmos_group_documents_container
    else:
        cosmos_container = cosmos_user_documents_container

    if is_public_workspace:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.version = @version
                AND c.public_workspace_id = @public_workspace_id
            ORDER BY c.version DESC
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@version", "value": version},
            {"name": "@public_workspace_id", "value": public_workspace_id}
        ]
    elif is_group:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.version = @version
                AND (c.group_id = @group_id OR ARRAY_CONTAINS(c.shared_group_ids, @group_id))
            ORDER BY c.version DESC
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@version", "value": version},
            {"name": "@group_id", "value": group_id}
        ]
    else:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.version = @version
                AND (c.user_id = @user_id OR ARRAY_CONTAINS(c.shared_user_ids, @user_id))
            ORDER BY c.version DESC
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@version", "value": version},
            {"name": "@user_id", "value": user_id}
        ]

    try:
        document_results = list(
            cosmos_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )

        if not document_results:
            return jsonify({'error': 'Document version not found'}), 404

        return jsonify(public_document_payload(_normalize_document_enhanced_citations(document_results[0]))), 200

    except Exception as e:
        log_route_exception('get_document_version', e)
        return jsonify({'error': 'Error retrieving document version.'}), 500

def delete_from_blob_storage(
    document_item, user_id=None, group_id=None, public_workspace_id=None, *, strict=False, operation_guard=None,
    persisted_sources_only=False,
):
    """Delete a document from Azure Blob Storage."""

    try:
        if persisted_sources_only and not (
            document_item.get("blob_path") or document_item.get("archived_blob_path")
        ):
            return
        delete_targets = get_document_blob_delete_targets(
            document_item,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
        if persisted_sources_only:
            persisted_paths = {
                path for path in (document_item.get("blob_path"), document_item.get("archived_blob_path"))
                if isinstance(path, str) and path
            }
            delete_targets = [
                (container_name, blob_path) for container_name, blob_path in delete_targets
                if blob_path in persisted_paths
            ]
        if not delete_targets:
            return

        blob_service_client = CLIENTS.get("storage_account_office_docs_client")
        if not blob_service_client:
            if strict and (_has_persisted_blob_reference(document_item) or document_item.get("enhanced_citations")):
                raise RuntimeError("Document source storage is unavailable.")
            if SCREENING_FIELD in document_item:
                raise ScreeningError("The storage connection is required to finish deleting this document.")
            log_event(
                "[DOCUMENT_BLOB_DELETE] Persisted document source could not be deleted because Blob Storage is unavailable.",
                extra={
                    "document_id": document_item.get("id"),
                    "target_count": len(delete_targets),
                },
                level=logging.WARNING,
            )
            return

        for container_name, blob_path in delete_targets:
            blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_path)
            if strict:
                try:
                    properties = blob_client.get_blob_properties()
                except Exception as error:
                    if getattr(error, "status_code", None) == 404:
                        continue
                    raise
                if operation_guard is not None:
                    operation_guard(document_id=document_item["id"])
                current = _get_documents_container(group_id, public_workspace_id).read_item(
                    item=document_item["id"], partition_key=document_item["id"],
                )
                if not document_item.get("_etag") or current.get("_etag") != document_item["_etag"]:
                    raise ScreeningConflictError()
                blob_client.delete_blob(etag=properties.etag, match_condition=MatchConditions.IfNotModified)
                continue
            if blob_client.exists():
                blob_client.delete_blob()
                print(f"Successfully deleted blob at {container_name}/{blob_path}")
            else:
                print(f"No blob found at {container_name}/{blob_path} to delete")

    except Exception as e:
        if strict:
            log_event(
                "[DOCUMENT_BLOB_DELETE] Scoped source deletion failed.",
                extra={"document_id": document_item.get("id"), "exception_type": type(e).__name__},
                level=logging.ERROR,
            )
            raise
        if SCREENING_FIELD in document_item:
            log_event(
                "[CONTENT_SCREENING] Source deletion failed.",
                extra={"document_id": document_item.get("id"), "error_type": type(e).__name__},
                level=logging.ERROR,
            )
            raise ScreeningError(code="screening_source_delete_failed") from e
        print(f"Error deleting document from blob storage: {str(e)}")
        # Don't raise the exception, as we want the Cosmos DB deletion to proceed
        # even if blob deletion fails

def delete_document(
    user_id, document_id, group_id=None, public_workspace_id=None, *,
    strict=False, expected_etag=None, operation_guard=None, persisted_sources_only=False,
):
    """Delete a document from the user's documents in Cosmos DB and blob storage if enhanced citations are enabled."""
    from functions_debug import debug_print

    debug_print(f"[DELETE_DOCUMENT] Starting deletion for document: {document_id}, user: {user_id}, group: {group_id}, public_workspace: {public_workspace_id}")

    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
    elif is_group:
        cosmos_container = cosmos_group_documents_container
    else:
        cosmos_container = cosmos_user_documents_container

    try:
        if operation_guard is not None:
            operation_guard(document_id=document_id)
        document_item = cosmos_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        if is_public_workspace:
            if document_item.get("public_workspace_id") != public_workspace_id:
                raise PermissionError("Document access denied.")
        elif is_group:
            if document_item.get("group_id") != group_id:
                raise PermissionError("Document access denied.")
            assert_group_document_source_writable(document_item)
        elif document_item.get("user_id") != user_id:
            raise PermissionError("Document access denied.")
        if strict and (not expected_etag or document_item.get("_etag") != expected_etag):
            raise ScreeningConflictError()
        if (
            SCREENING_FIELD in document_item or EXCEL_INVENTORY_FIELD in document_item
            or str(document_item.get("file_name") or "").lower().endswith((".xlsx", ".xlsm", ".xls"))
        ):
            prepare_document_deletion(document_item, user_id)
            clear_excel_inventory_cache(subject_from_document(document_item))
            document_item = cosmos_container.read_item(item=document_id, partition_key=document_id)

        # Log document deletion transaction before deletion
        try:
            from functions_activity_logging import log_document_deletion_transaction

            # Determine workspace type
            if public_workspace_id:
                workspace_type = 'public'
            elif group_id:
                workspace_type = 'group'
            else:
                workspace_type = 'personal'

            # Extract file extension from filename
            file_name = document_item.get('file_name', '')
            file_ext = os.path.splitext(file_name)[-1].lower() if file_name else None

            # Log the deletion transaction with document metadata
            log_document_deletion_transaction(
                user_id=user_id,
                document_id=document_id,
                workspace_type=workspace_type,
                file_name="Screened document" if SCREENING_FIELD in document_item else file_name,
                file_type=file_ext,
                page_count=document_item.get('number_of_pages'),
                version=document_item.get('version'),
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                document_metadata=(
                    {"id": document_id, "version": document_item.get("version"), "screened": True}
                    if SCREENING_FIELD in document_item else document_item
                )
            )
        except Exception as log_error:
            print(f"⚠️  Warning: Failed to log document deletion transaction: {log_error}")
            # Don't fail the deletion if logging fails

        # Delete from blob storage
        try:
            if operation_guard is not None:
                operation_guard(document_id=document_id)
            if strict:
                delete_from_blob_storage(
                    document_item, user_id=user_id, group_id=group_id, public_workspace_id=public_workspace_id,
                    strict=True, operation_guard=operation_guard, persisted_sources_only=persisted_sources_only,
                )
            else:
                delete_from_blob_storage(
                    document_item, user_id=user_id, group_id=group_id, public_workspace_id=public_workspace_id,
                )
        except Exception as blob_error:
            if strict or SCREENING_FIELD in document_item:
                raise
            # Log the error but continue with Cosmos DB deletion
            print(f"Error deleting from blob storage (continuing with document deletion): {str(blob_error)}")

        # Then delete from Cosmos DB
        if operation_guard is not None:
            operation_guard(document_id=document_id)
        if SCREENING_FIELD in document_item:
            current_document = cosmos_container.read_item(item=document_id, partition_key=document_id)
            if (
                subject_from_document(current_document) != subject_from_document(document_item)
                or (current_document.get(SCREENING_FIELD) or {}).get("state") != "deleting"
            ):
                raise ScreeningConflictError()
            cosmos_container.delete_item(
                item=document_id, partition_key=document_id,
                etag=current_document["_etag"], match_condition=MatchConditions.IfNotModified,
            )
        elif strict or is_group:
            cosmos_container.delete_item(
                item=document_id, partition_key=document_id,
                etag=expected_etag if strict else document_item["_etag"],
                match_condition=MatchConditions.IfNotModified,
            )
        else:
            cosmos_container.delete_item(
                item=document_id,
                partition_key=document_id
            )
        projection = delete_document_access_index_for_document_fail_open(
            document_item,
            operation='document_deleted',
        )
        if strict and not projection.get("success"):
            raise DocumentMutationPropagationError(
                "Document deleted, but its access projection could not be removed.",
                deleted_document_ids=[document_id],
            )
        if (
            document_item.get("source_kind") == "xml_schema"
            and document_item.get("is_current_version") is not False
        ):
            _revalidate_xsd_workspace_dependents(
                normalize_xsd_logical_path(
                    document_item.get("file_name"),
                    document_item.get("xsd_logical_path"),
                ),
                user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                exclude_document_id=document_id,
            )

    except CosmosResourceNotFoundError:
        raise Exception("Document not found")
    except Exception as e:
        raise


def delete_document_revision(
    user_id, document_id, delete_mode="all_versions", group_id=None, public_workspace_id=None, *,
    family_documents=None, strict=False, operation_guard=None, persisted_sources_only=False,
):
    if delete_mode not in {"all_versions", "current_only"}:
        raise ValueError("Unsupported delete mode")

    cosmos_container = _get_documents_container(group_id=group_id, public_workspace_id=public_workspace_id)
    target_document = cosmos_container.read_item(item=document_id, partition_key=document_id)

    if family_documents is None:
        family_documents = _get_document_family_items_from_document(
            target_document, user_id=user_id, group_id=group_id, public_workspace_id=public_workspace_id,
        )
    if strict:
        scope_field = "public_workspace_id" if public_workspace_id is not None else "group_id" if group_id is not None else "user_id"
        scope_id = public_workspace_id if public_workspace_id is not None else group_id if group_id is not None else user_id
        if (
            target_document.get(scope_field) != scope_id
            or not any(member.get("id") == document_id for member in family_documents)
            or any(
                member.get(scope_field) != scope_id
                or _get_document_family_key(member) != _get_document_family_key(target_document)
                for member in family_documents
            )
        ):
            raise PermissionError("Document access denied.")
        selected_documents = family_documents if delete_mode == "all_versions" else [target_document]
        for member in selected_documents:
            if operation_guard is not None:
                operation_guard(document_id=member["id"])
            fresh = cosmos_container.read_item(item=member["id"], partition_key=member["id"])
            if not member.get("_etag") or fresh.get("_etag") != member["_etag"]:
                raise ScreeningConflictError()
    current_document = _choose_current_document(family_documents)
    target_is_current = current_document and current_document.get('id') == document_id

    if delete_mode == "all_versions":
        deleted_document_ids = []
        for family_document in family_documents:
            try:
                if strict:
                    if operation_guard is not None:
                        operation_guard(document_id=family_document["id"])
                    delete_document_chunks(family_document["id"], group_id=group_id, public_workspace_id=public_workspace_id)
                    delete_document(
                        user_id, family_document["id"], group_id=group_id, public_workspace_id=public_workspace_id,
                        strict=True, expected_etag=family_document.get("_etag"), operation_guard=operation_guard,
                        persisted_sources_only=persisted_sources_only,
                    )
                else:
                    delete_document(
                        user_id=user_id, document_id=family_document['id'],
                        group_id=group_id, public_workspace_id=public_workspace_id,
                    )
                    delete_document_chunks(
                        document_id=family_document['id'], group_id=group_id, public_workspace_id=public_workspace_id,
                    )
            except Exception as error:
                if strict:
                    raise DocumentRevisionDeleteError(
                        [*deleted_document_ids, *getattr(error, "deleted_document_ids", [])],
                    ) from error
                raise
            deleted_document_ids.append(family_document['id'])

        return {
            'deleted_mode': 'all_versions',
            'deleted_document_ids': deleted_document_ids,
            'promoted_document_id': None,
        }

    if strict:
        if operation_guard is not None:
            operation_guard(document_id=document_id)
        delete_document_chunks(document_id, group_id=group_id, public_workspace_id=public_workspace_id)
        delete_document(
            user_id, document_id, group_id=group_id, public_workspace_id=public_workspace_id,
            strict=True, expected_etag=target_document.get("_etag"), operation_guard=operation_guard,
            persisted_sources_only=persisted_sources_only,
        )
    else:
        delete_document(
            user_id=user_id, document_id=document_id, group_id=group_id, public_workspace_id=public_workspace_id,
        )
        delete_document_chunks(document_id=document_id, group_id=group_id, public_workspace_id=public_workspace_id)

    promoted_document_id = None
    if target_is_current:
        remaining_documents = [doc for doc in family_documents if doc.get('id') != document_id]
        if remaining_documents:
            if operation_guard is not None:
                operation_guard()
            promoted_document = _choose_current_document(remaining_documents)
            promoted_document['revision_family_id'] = target_document.get('revision_family_id') or promoted_document.get('revision_family_id') or promoted_document.get('id')
            promoted_document['is_current_version'] = True
            promoted_document['search_visibility_state'] = 'active'
            screened_promotion = strict and SCREENING_FIELD in promoted_document
            promotion_available = not screened_promotion or public_document_payload(promoted_document)[SCREENING_FIELD]["available"]
            if strict:
                try:
                    if not screened_promotion and promoted_document.get("archived_blob_path"):
                        promoted_document["blob_path"] = promoted_document["archived_blob_path"]
                        promoted_document["blob_path_mode"] = ARCHIVED_REVISION_BLOB_PATH_MODE
                    promoted_document = _upsert_document_and_sync_access_index(
                        cosmos_container, promoted_document, operation='document_revision_promoted', strict=True,
                    )
                    if operation_guard is not None:
                        operation_guard()
                    set_document_chunk_visibility(promoted_document, active=promotion_available)
                except Exception as error:
                    raise DocumentRevisionDeleteError([document_id]) from error
            else:
                _promote_document_blob_to_current_alias(
                    promoted_document, user_id=user_id, group_id=group_id, public_workspace_id=public_workspace_id,
                )
                set_document_chunk_visibility(promoted_document, active=True)
                _upsert_document_and_sync_access_index(
                    cosmos_container, promoted_document, operation='document_revision_promoted',
                )
            promoted_document_id = promoted_document.get('id')
            if promoted_document.get("source_kind") == "xml_schema" and promotion_available:
                try:
                    _refresh_xsd_document_schema_state(
                        promoted_document,
                        user_id,
                        group_id=group_id,
                        public_workspace_id=public_workspace_id,
                    )
                except Exception as exc:
                    update_document(
                        document_id=promoted_document_id,
                        user_id=user_id,
                        group_id=group_id,
                        public_workspace_id=public_workspace_id,
                        xsd_schema_status="validation_blocked",
                        xsd_diagnostics=[
                            "The promoted XSD revision could not be revalidated. "
                            "XML generation remains disabled."
                        ],
                    )
                    log_event(
                        "[XSD_INGESTION] Failed to refresh promoted revision.",
                        extra={
                            "document_id": promoted_document_id,
                            "error": str(exc),
                        },
                        level="ERROR",
                    )
                _revalidate_xsd_workspace_dependents(
                    normalize_xsd_logical_path(
                        promoted_document.get("file_name"),
                        promoted_document.get("xsd_logical_path"),
                    ),
                    user_id,
                    group_id=group_id,
                    public_workspace_id=public_workspace_id,
                    exclude_document_id=promoted_document_id,
                )

    return {
        'deleted_mode': 'current_only',
        'deleted_document_ids': [document_id],
        'promoted_document_id': promoted_document_id,
    }


def get_chat_upload_workspace_documents_for_conversation(user_id, conversation_id):
    normalized_conversation_id = str(conversation_id or '').strip()
    if not user_id or not normalized_conversation_id:
        return []

    query = """
        SELECT *
        FROM c
        WHERE c.conversation_id = @conversation_id
            AND c.created_from_chat_upload = true
            AND (
                c.user_id = @user_id
                OR ARRAY_CONTAINS(c.shared_user_ids, @user_id)
                OR ARRAY_CONTAINS(c.shared_user_ids, @user_id_approved)
            )
    """
    parameters = [
        {"name": "@user_id", "value": user_id},
        {"name": "@user_id_approved", "value": f"{user_id},approved"},
        {"name": "@conversation_id", "value": normalized_conversation_id},
    ]

    personal_documents = list(
        cosmos_user_documents_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        )
    )
    for document_item in personal_documents:
        document_item.setdefault('workspace_scope', 'personal')

    group_query = """
        SELECT *
        FROM c
        WHERE c.conversation_id = @conversation_id
            AND c.created_from_chat_upload = true
    """
    group_documents = list(
        cosmos_group_documents_container.query_items(
            query=group_query,
            parameters=[{"name": "@conversation_id", "value": normalized_conversation_id}],
            enable_cross_partition_query=True,
        )
    )
    visible_group_documents = []
    if group_documents:
        try:
            from functions_group import find_group_by_id, get_user_role_in_group

            group_docs_by_id = {}
            for document_item in group_documents:
                group_id = str(document_item.get('group_id') or '').strip()
                if not group_id:
                    continue
                if group_id not in group_docs_by_id:
                    group_docs_by_id[group_id] = find_group_by_id(group_id)
                if get_user_role_in_group(group_docs_by_id.get(group_id), user_id):
                    document_item['workspace_scope'] = 'group'
                    visible_group_documents.append(document_item)
        except Exception as group_visibility_error:
            debug_print(f"[CHAT_UPLOAD_WORKSPACE_CONTEXT] Failed to resolve group chat uploads: {group_visibility_error}")

    documents = personal_documents + visible_group_documents
    return sort_documents(select_current_documents(documents))


def get_chat_upload_workspace_documents_for_collaboration(conversation_doc):
    normalized_collaboration_conversation_id = str((conversation_doc or {}).get('id') or '').strip()
    normalized_source_conversation_id = str((conversation_doc or {}).get('source_conversation_id') or '').strip()
    if not normalized_collaboration_conversation_id and not normalized_source_conversation_id:
        return []

    query = """
        SELECT *
        FROM c
        WHERE c.created_from_chat_upload = true
            AND (
                c.chat_upload_collaboration_conversation_id = @collaboration_conversation_id
                OR c.collaboration_conversation_id = @collaboration_conversation_id
                OR c.conversation_id = @source_conversation_id
            )
    """
    parameters = [
        {"name": "@collaboration_conversation_id", "value": normalized_collaboration_conversation_id},
        {"name": "@source_conversation_id", "value": normalized_source_conversation_id},
    ]

    documents = list(
        cosmos_user_documents_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        )
    )
    return sort_documents(select_current_documents(documents))


def _get_shared_user_entry_user_id(shared_user_entry):
    normalized_entry = str(shared_user_entry or '').strip()
    if not normalized_entry:
        return ''
    return normalized_entry.split(',', 1)[0].strip()


def _merge_approved_shared_user_ids(existing_shared_user_ids, target_user_ids):
    shared_user_ids = []
    entry_indexes_by_user_id = {}
    changed = False

    for shared_user_entry in ensure_list(existing_shared_user_ids):
        normalized_entry = str(shared_user_entry or '').strip()
        shared_user_id = _get_shared_user_entry_user_id(normalized_entry)
        if not shared_user_id:
            continue
        if shared_user_id in entry_indexes_by_user_id:
            changed = True
            continue
        entry_indexes_by_user_id[shared_user_id] = len(shared_user_ids)
        shared_user_ids.append(normalized_entry)

    for target_user_id in target_user_ids:
        normalized_target_user_id = str(target_user_id or '').strip()
        if not normalized_target_user_id:
            continue

        approved_entry = f"{normalized_target_user_id},approved"
        existing_index = entry_indexes_by_user_id.get(normalized_target_user_id)
        if existing_index is None:
            entry_indexes_by_user_id[normalized_target_user_id] = len(shared_user_ids)
            shared_user_ids.append(approved_entry)
            changed = True
            continue

        if shared_user_ids[existing_index] != approved_entry:
            shared_user_ids[existing_index] = approved_entry
            changed = True

    return shared_user_ids, changed


def _remove_shared_user_ids(existing_shared_user_ids, target_user_ids):
    target_user_id_set = {
        str(target_user_id or '').strip()
        for target_user_id in ensure_list(target_user_ids)
        if str(target_user_id or '').strip()
    }
    if not target_user_id_set:
        return ensure_list(existing_shared_user_ids), False

    shared_user_ids = []
    changed = False
    for shared_user_entry in ensure_list(existing_shared_user_ids):
        shared_user_id = _get_shared_user_entry_user_id(shared_user_entry)
        if shared_user_id in target_user_id_set:
            changed = True
            continue
        shared_user_ids.append(str(shared_user_entry or '').strip())

    return shared_user_ids, changed


def sync_chat_upload_workspace_document_sharing_for_collaboration(conversation_doc):
    normalized_collaboration_conversation_id = str((conversation_doc or {}).get('id') or '').strip()
    if not normalized_collaboration_conversation_id:
        return {
            'updated_document_ids': [],
            'affected_user_ids': [],
            'shared_user_ids': [],
            'revoked_user_ids': [],
        }

    accepted_participant_ids = [
        str(participant_user_id or '').strip()
        for participant_user_id in list((conversation_doc or {}).get('accepted_participant_ids', []) or [])
        if str(participant_user_id or '').strip()
    ]
    accepted_participant_id_set = set(accepted_participant_ids)
    normalized_source_conversation_id = str((conversation_doc or {}).get('source_conversation_id') or '').strip()
    current_time = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    updated_document_ids = []
    shared_user_ids = set()
    revoked_user_ids = set()

    for document_item in get_chat_upload_workspace_documents_for_collaboration(conversation_doc):
        document_id = str(document_item.get('id') or '').strip()
        owner_user_id = str(document_item.get('user_id') or '').strip()
        if not document_id or not owner_user_id:
            continue

        target_user_ids = [
            participant_user_id
            for participant_user_id in accepted_participant_ids
            if participant_user_id and participant_user_id != owner_user_id
        ]
        previous_auto_shared_user_ids = {
            str(participant_user_id or '').strip()
            for participant_user_id in ensure_list(document_item.get('chat_upload_auto_shared_user_ids'))
            if str(participant_user_id or '').strip()
        }
        target_user_id_set = set(target_user_ids)
        user_ids_to_revoke = sorted(previous_auto_shared_user_ids - target_user_id_set - {owner_user_id})

        merged_shared_user_ids, share_changed = _merge_approved_shared_user_ids(
            document_item.get('shared_user_ids', []),
            target_user_ids,
        )
        merged_shared_user_ids, revoke_changed = _remove_shared_user_ids(
            merged_shared_user_ids,
            user_ids_to_revoke,
        )

        metadata_changed = False
        metadata_updates = {
            'shared_user_ids': merged_shared_user_ids,
            'chat_upload_collaboration_conversation_id': normalized_collaboration_conversation_id,
            'chat_upload_collaboration_source_conversation_id': normalized_source_conversation_id,
            'chat_upload_auto_shared_user_ids': target_user_ids,
            'chat_upload_last_share_sync_at': current_time,
        }
        for field_name, field_value in metadata_updates.items():
            if document_item.get(field_name) != field_value:
                document_item[field_name] = field_value
                metadata_changed = True

        if not (share_changed or revoke_changed or metadata_changed):
            continue

        document_item['last_updated'] = current_time
        persisted_document = _upsert_document_and_sync_access_index(
            cosmos_user_documents_container,
            document_item,
            operation='chat_upload_collaboration_share_synced',
        )
        try:
            set_document_chunk_visibility(
                persisted_document,
                active=str(persisted_document.get('search_visibility_state') or 'active').strip().lower() != 'archived',
            )
        except Exception as chunk_sync_error:
            log_event(
                f"[CHAT_UPLOAD_COLLABORATION_SHARING] Failed to sync search chunks for document {document_id}: {chunk_sync_error}",
                extra={
                    'document_id': document_id,
                    'collaboration_conversation_id': normalized_collaboration_conversation_id,
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )

        updated_document_ids.append(document_id)
        shared_user_ids.update(target_user_id_set - previous_auto_shared_user_ids)
        revoked_user_ids.update(user_ids_to_revoke)

    affected_user_ids = sorted(
        accepted_participant_id_set
        | shared_user_ids
        | revoked_user_ids
    )
    return {
        'updated_document_ids': updated_document_ids,
        'affected_user_ids': affected_user_ids,
        'shared_user_ids': sorted(shared_user_ids),
        'revoked_user_ids': sorted(revoked_user_ids),
    }


def serialize_chat_upload_workspace_documents_for_conversation(user_id, conversation_id):
    documents = get_chat_upload_workspace_documents_for_conversation(user_id, conversation_id)
    serialized_documents = []

    for document_item in documents:
        shared_user_ids = ensure_list(document_item.get('shared_user_ids'))
        serialized_documents.append({
            'id': document_item.get('id'),
            'file_name': document_item.get('file_name'),
            'title': document_item.get('title'),
            'status': document_item.get('status'),
            'percentage_complete': document_item.get('percentage_complete', 0),
            'number_of_pages': document_item.get('number_of_pages', 0),
            'upload_date': document_item.get('upload_date'),
            'conversation_id': document_item.get('conversation_id'),
            'chat_message_id': document_item.get('chat_message_id'),
            'workspace_scope': document_item.get('workspace_scope') or ('group' if document_item.get('group_id') else 'personal'),
            'group_id': document_item.get('group_id'),
            'group_name': document_item.get('chat_upload_group_name'),
            'tags': ensure_list(document_item.get('tags')),
            'can_delete_with_conversation': document_item.get('chat_upload_delete_with_conversation') is not False,
            'is_shared': len(shared_user_ids) > 0,
        })

    return serialized_documents


def delete_chat_upload_workspace_documents_for_conversation(user_id, conversation_id, selected_document_ids=None):
    documents = get_chat_upload_workspace_documents_for_conversation(user_id, conversation_id)
    selected_document_id_set = {
        str(document_id).strip()
        for document_id in ensure_list(selected_document_ids)
        if str(document_id or '').strip()
    }
    deleted_document_ids = []
    skipped_document_ids = []
    retained_document_ids = []
    failed_documents = []
    processed_families = set()

    if not selected_document_id_set:
        return {
            'deleted_document_ids': [],
            'skipped_document_ids': [],
            'retained_document_ids': [doc.get('id') for doc in documents if doc.get('id')],
            'failed_documents': [],
        }

    for document_item in documents:
        document_id = document_item.get('id')
        if not document_id:
            continue
        normalized_document_id = str(document_id).strip()

        if normalized_document_id not in selected_document_id_set:
            retained_document_ids.append(document_id)
            continue

        family_id = document_item.get('revision_family_id') or document_id
        if family_id in processed_families:
            continue
        processed_families.add(family_id)

        if document_item.get('chat_upload_delete_with_conversation') is False:
            skipped_document_ids.append(document_id)
            continue

        try:
            delete_result = delete_document_revision(
                user_id,
                document_id,
                delete_mode='all_versions',
                group_id=document_item.get('group_id'),
                public_workspace_id=document_item.get('public_workspace_id'),
            )
            deleted_document_ids.extend(delete_result.get('deleted_document_ids', []))
        except Exception as delete_error:
            log_route_exception('delete_chat_upload_workspace_documents_for_conversation', delete_error, extra={'document_id': document_id})
            failed_documents.append({
                'document_id': document_id,
                'error': 'This document could not be deleted.',
            })

    return {
        'deleted_document_ids': deleted_document_ids,
        'skipped_document_ids': skipped_document_ids,
        'retained_document_ids': retained_document_ids,
        'failed_documents': failed_documents,
    }

def delete_document_chunks(document_id, group_id=None, public_workspace_id=None):
    """Delete document chunks from Azure Cognitive Search index."""

    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    try:
        search_client = CLIENTS["search_client_public"] if is_public_workspace else CLIENTS["search_client_group"] if is_group else CLIENTS["search_client_user"]
        results = search_client.search(
            search_text="*",
            filter=f"document_id eq '{document_id}'",
            select=["id"]
        )

        ids_to_delete = [doc['id'] for doc in results]

        if not ids_to_delete:
            return

        documents_to_delete = [{"id": doc_id} for doc_id in ids_to_delete]
        _execute_document_search_write(
            search_client,
            "delete_documents",
            documents=documents_to_delete,
        )
    except Exception as e:
        raise

def delete_document_version_chunks(document_id, version, group_id=None, public_workspace_id=None):
    """Delete document chunks from Azure Cognitive Search index for a specific version."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    search_client = CLIENTS["search_client_public"] if is_public_workspace else CLIENTS["search_client_group"] if is_group else CLIENTS["search_client_user"]

    _execute_document_search_write(
        search_client,
        "delete_documents",
        documents=[
            {"@search.action": "delete", "id": chunk['id']} for chunk in
            search_client.search(
                search_text="*",
                filter=f"document_id eq '{document_id}' and version eq {version}",
                select="id"
            )
        ]
    )

def get_document_versions(user_id, document_id, group_id=None, public_workspace_id=None):
    try:
        cosmos_container = _get_documents_container(group_id=group_id, public_workspace_id=public_workspace_id)
        target_document = cosmos_container.read_item(item=document_id, partition_key=document_id)
        family_documents = _get_document_family_items_from_document(
            target_document,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
        sorted_family = sorted(family_documents, key=_document_revision_sort_key, reverse=True)
        current_document = _choose_current_document(family_documents)
        current_document_id = current_document.get('id') if current_document else None
        revision_family_id = (
            target_document.get('revision_family_id')
            or (current_document.get('revision_family_id') if current_document else None)
            or current_document_id
            or document_id
        )
        return [
            {
                'id': doc.get('id'),
                'file_name': doc.get('file_name'),
                'title': doc.get('title'),
                'version': doc.get('version'),
                'upload_date': doc.get('upload_date'),
                'revision_family_id': doc.get('revision_family_id') or revision_family_id,
                'is_current_version': doc.get('id') == current_document_id,
            }
            for doc in sorted_family
        ]

    except Exception as e:
        return []

def detect_doc_type(document_id, user_id=None):
    """
    Check Cosmos to see if this doc belongs to the user's docs (has user_id),
    the group's docs (has group_id), or public workspace docs (has public_workspace_id).
    Returns one of: "personal", "group", "public", or None if not found.
    Optionally checks if user_id matches (for user docs).
    """

    try:
        doc_item = cosmos_user_documents_container.read_item(
            document_id,
            partition_key=document_id
        )
        if user_id and doc_item.get('user_id') != user_id:
            pass
        else:
            return "personal", doc_item['user_id']
    except Exception:
        pass  # Not a personal document; check group and public documents below.

    try:
        group_doc_item = cosmos_group_documents_container.read_item(
            document_id,
            partition_key=document_id
        )
        return "group", group_doc_item['group_id']
    except Exception:
        pass  # Not a group document; try the public workspaces next.

    try:
        public_doc_item = cosmos_public_documents_container.read_item(
            document_id,
            partition_key=document_id
        )
        return "public", public_doc_item['public_workspace_id']
    except Exception:
        pass  # Not a public document either; the caller gets no workspace.

    return None

def _update_document_for_job(*, operation_guard=None, safe_errors=False, **arguments):
    status = arguments.get("status")
    if safe_errors and is_document_processing_failure(status):
        arguments["status"] = "Document processing failed. Contact an administrator if the problem persists."
    if operation_guard is None:
        return update_document(**arguments)
    document = operation_guard()
    return update_document(
        **arguments, strict=True, expected_etag=document.get("_etag"), operation_guard=operation_guard,
    )


def process_metadata_extraction_background(
    document_id, user_id, group_id=None, public_workspace_id=None, *, operation_guard=None, safe_errors=False,
):
    """Analyze metadata without changing the indexed content's readiness."""
    update_doc = update_document if operation_guard is None and not safe_errors else partial(
        _update_document_for_job, operation_guard=operation_guard, safe_errors=safe_errors,
    )
    scope = _build_document_scope_args(
        document_id, user_id, group_id=group_id, public_workspace_id=public_workspace_id,
    )
    try:
        if not get_settings().get("enable_extract_meta_data", False):
            update_doc(**scope, metadata_extraction_status="disabled")
            return
        update_doc(**scope, metadata_extraction_status="running")
        metadata = extract_document_metadata(
            **scope, operation_guard=operation_guard, safe_errors=safe_errors,
        )
        updates = {
            key: value for key, value in (metadata or {}).items()
            if not is_effectively_empty(value)
        }
        saved = update_doc(
            **scope, **updates, metadata_extraction_status="succeeded" if updates else "empty",
        )
        if safe_errors and isinstance(saved, dict) and SCREENING_FIELD in saved and not document_is_available(saved):
            return
    except Exception as error:
        log_event(
            "[DOCUMENT_METADATA_EXTRACTION] Metadata analysis failed.",
            extra={**scope, "error_type": type(error).__name__}, level=logging.WARNING,
        )
        # The guarded write rechecks scope/version; a revoked job must not persist even its failure.
        update_doc(**scope, metadata_extraction_status="failed")
        if safe_errors:
            raise RuntimeError("Metadata analysis failed.") from error

def extract_document_metadata(
    document_id, user_id, group_id=None, public_workspace_id=None, *, operation_guard=None, safe_errors=False,
):
    """
    Extract metadata from a document stored in Cosmos DB.
    This function is called in the background after the document is uploaded.
    It retrieves the document from Cosmos DB, extracts metadata, and performs
    content safety checks.
    """

    if operation_guard is not None:
        operation_guard()
    update_doc = update_document if operation_guard is None and not safe_errors else partial(
        _update_document_for_job, operation_guard=operation_guard, safe_errors=safe_errors,
    )
    screening_document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
    if screening_document and SCREENING_FIELD in screening_document:
        require_document_available(screening_document)
    settings = get_settings()

    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
    elif is_group:
        cosmos_container = cosmos_group_documents_container
    else:
        cosmos_container = cosmos_user_documents_container

    add_file_task_to_file_processing_log(
        document_id=document_id,
        user_id=public_workspace_id if is_public_workspace else (group_id if is_group else user_id),
        content=f"Querying metadata for document {document_id} and user {user_id}"
    )

    # Example structure for reference
    meta_data_example = {
        "title": "Title here",
        "authors": ["Author 1", "Author 2"],
        "organization": "Organization if identified",
        "publication_date": "MM/YYYY if identified",
        "keywords": ["keyword1", "keyword2", "keyword3", "keyword4", "keyword5"],
        "abstract": "two sentence abstract"
    }

    # Pre-initialize metadata dictionary
    meta_data = {
        "title": "",
        "authors": [],
        "organization": "",
        "publication_date": "",
        "keywords": [],
        "abstract": ""
    }

    if is_public_workspace:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.public_workspace_id = @public_workspace_id
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@public_workspace_id", "value": public_workspace_id}
        ]
    elif is_group:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.group_id = @group_id
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@group_id", "value": group_id}
        ]
    else:
        query = """
            SELECT *
            FROM c
            WHERE c.id = @document_id
                AND c.user_id = @user_id
        """
        parameters = [
            {"name": "@document_id", "value": document_id},
            {"name": "@user_id", "value": user_id}
        ]

    # --- Step 1: Retrieve document from Cosmos ---
    try:
        document_items = list(
            cosmos_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )

        args = {
            "document_id": document_id,
            "user_id": user_id,
            "metadata_extraction_status": "running",
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        update_doc(**args)


        add_file_task_to_file_processing_log(
            document_id=document_id,
            user_id=group_id if is_group else user_id,
            content=f"Retrieved {len(document_items)} metadata record(s) for document {document_id}"
        )
    except Exception:
        raise

    if not document_items:
        return None

    document_metadata = document_items[0]

    # --- Step 2: Populate meta_data from DB ---
    # Convert the DB fields to the correct structure
    if "title" in document_metadata:
        meta_data["title"] = document_metadata["title"]
    if "authors" in document_metadata:
        meta_data["authors"] = ensure_list(document_metadata["authors"])
    if "organization" in document_metadata:
        meta_data["organization"] = document_metadata["organization"]
    if "publication_date" in document_metadata:
        meta_data["publication_date"] = document_metadata["publication_date"]
    if "keywords" in document_metadata:
        meta_data["keywords"] = ensure_list(document_metadata["keywords"])
    if "abstract" in document_metadata:
        meta_data["abstract"] = document_metadata["abstract"]

    add_file_task_to_file_processing_log(
        document_id=document_id,
        user_id=group_id if is_group else user_id,
        content=f"Read existing metadata fields for document {document_id}"
    )

    args = {
        "document_id": document_id,
        "user_id": user_id,
        "metadata_extraction_status": "running",
    }

    if is_public_workspace:
        args["public_workspace_id"] = public_workspace_id
    elif is_group:
        args["group_id"] = group_id

    update_doc(**args)


    # --- Step 3: Content Safety Check (if enabled) ---
    if settings.get('enable_content_safety') and "content_safety_client" in CLIENTS:
        content_safety_client = CLIENTS["content_safety_client"]
        blocked = False
        block_reasons = []
        triggered_categories = []
        blocklist_matches = []

        try:
            request_obj = AnalyzeTextOptions(text=json.dumps(meta_data))
            cs_response = content_safety_client.analyze_text(request_obj)

            max_severity = 0
            for cat_result in cs_response.categories_analysis:
                triggered_categories.append({
                    "category": cat_result.category,
                    "severity": cat_result.severity
                })
                if cat_result.severity > max_severity:
                    max_severity = cat_result.severity

            if cs_response.blocklists_match:
                for match in cs_response.blocklists_match:
                    blocklist_matches.append({
                        "blocklistName": match.blocklist_name,
                        "blocklistItemId": match.blocklist_item_id,
                        "blocklistItemText": match.blocklist_item_text
                    })

            if max_severity >= 4:
                blocked = True
                block_reasons.append("Max severity >= 4")
            if blocklist_matches:
                blocked = True
                block_reasons.append("Blocklist match")

            if blocked:
                add_file_task_to_file_processing_log(
                    document_id=document_id,
                    user_id=group_id if is_group else user_id,
                    content=f"Blocked document metadata: {document_metadata}, reasons: {block_reasons}"
                )
                print(f"Blocked document metadata: {document_metadata}\nReasons: {block_reasons}")
                return None

        except Exception as e:
            add_file_task_to_file_processing_log(
                document_id=document_id,
                user_id=group_id if is_group else user_id,
                content=f"Error checking content safety for document metadata: {e}"
            )
            print(f"Error checking content safety for document metadata: {e}")

    # --- Step 4: Hybrid Search ---
    try:
        workspace_flag = (
            "enable_public_workspaces" if is_public_workspace
            else "enable_group_workspaces" if is_group else "enable_user_workspace"
        )
        if settings.get(workspace_flag, False):
            add_file_task_to_file_processing_log(
                document_id=document_id,
                user_id=group_id if is_group else user_id,
                content=f"Processing Hybrid search for document {document_id} using {len(meta_data or {})} metadata fields."
            )

            args = {
                "document_id": document_id,
                "user_id": user_id,
                "metadata_extraction_status": "running",
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            update_doc(**args)


            if group_id is not None:
                document_scope, scope_id = "group", group_id
            elif public_workspace_id is not None:
                document_scope, scope_id = "public", public_workspace_id
            else:
                document_scope, scope_id = detect_doc_type(document_id, user_id)

            if document_scope == "personal":
                search_results = hybrid_search(
                    json.dumps(meta_data),
                    user_id,
                    document_id=document_id,
                    top_n=50,
                    doc_scope=document_scope
                )
            elif document_scope == "group":
                search_results = hybrid_search(
                    json.dumps(meta_data),
                    user_id,
                    document_id=document_id,
                    top_n=50,
                    doc_scope=document_scope,
                    active_group_id=scope_id
                )
            elif document_scope == "public":
                search_results = hybrid_search(
                    json.dumps(meta_data),
                    user_id,
                    document_id=document_id,
                    top_n=50,
                    doc_scope=document_scope,
                    active_public_workspace_id=scope_id
                )
            else:
                # If document scope is not detected, but we know it's a public workspace document
                # (since we're in this function with public_workspace_id), use public scope
                if is_public_workspace:
                    search_results = hybrid_search(
                        json.dumps(meta_data),
                        user_id,
                        document_id=document_id,
                        top_n=50,
                        doc_scope="public",
                        active_public_workspace_id=public_workspace_id
                    )
                else:
                    search_results = "No Hybrid results"

        else:
            search_results = "No Hybrid results"
    except Exception:
        raise

    if not search_results or search_results == "No Hybrid results":
        raise RuntimeError("No indexed content is available for metadata analysis.")

    # --- Step 5: Prepare GPT Client ---
    if operation_guard is not None:
        operation_guard()
    try:
        gpt_client, gpt_model = _resolve_metadata_extraction_client(
            settings,
            identity_context={'user_id': user_id},
        )
    except Exception:
        raise

    # --- Step 6: GPT Prompt and JSON Parsing ---
    if screening_document and SCREENING_FIELD in screening_document:
        require_document_available(get_document_metadata(document_id, user_id, group_id, public_workspace_id))
    try:
        add_file_task_to_file_processing_log(
            document_id=document_id,
            user_id=group_id if is_group else user_id,
            content=f"Sending search results to AI to generate metadata {document_id}"
        )
        messages = [
            {
                "role": "system",
                "content": "You are an AI assistant that extracts metadata. Return valid JSON."
            },
            {
                "role": "user",
                "content": (
                    f"Search results from AI search index:\n{search_results}\n\n"
                    f"Current known metadata:\n{json.dumps(meta_data, indent=2)}\n\n"
                    f"Desired metadata structure:\n{json.dumps(meta_data_example, indent=2)}\n\n"
                    f"Please attempt to fill in any missing, or empty values."
                    f" Leave unknown fields empty. Do not invent authors, dates, or organizations."
                    f"If generating keywords, please create 5-10 keywords."
                    f"Return only JSON."
                )
            }
        ]

        response = gpt_client.chat.completions.create(
            model=gpt_model,
            messages=messages
        )

    except Exception:
        raise

    if screening_document and SCREENING_FIELD in screening_document:
        require_document_available(get_document_metadata(document_id, user_id, group_id, public_workspace_id))

    if not response:
        raise RuntimeError("Metadata generation returned no response.")

    response_content = response.choices[0].message.content
    add_file_task_to_file_processing_log(
        document_id=document_id,
        user_id=group_id if is_group else user_id,
        content=f"Received metadata response for document {document_id}, characters={len(response_content or '')}"
    )

    # --- Step 7: Clean and parse the GPT JSON output ---
    try:
        add_file_task_to_file_processing_log(
            document_id=document_id,
            user_id=group_id if is_group else user_id,
            content=f"Decoding JSON from GPT response for document {document_id}"
        )

        cleaned_str = clean_json_codeFence(response_content)

        add_file_task_to_file_processing_log(
            document_id=document_id,
            user_id=group_id if is_group else user_id,
            content=f"Prepared metadata JSON for document {document_id}, characters={len(cleaned_str)}"
        )

        gpt_output = json.loads(cleaned_str)
        if not isinstance(gpt_output, dict):
            raise ValueError("Metadata generation did not return an object.")
        for key in ("title", "organization", "publication_date", "abstract"):
            if gpt_output.get(key) is not None and not isinstance(gpt_output[key], str):
                raise ValueError("Metadata generation returned an invalid text field.")
        for key in ("authors", "keywords"):
            value = gpt_output.get(key)
            if value is not None and not (
                isinstance(value, str)
                or isinstance(value, list) and all(isinstance(item, str) for item in value)
            ):
                raise ValueError("Metadata generation returned an invalid list field.")
        if not any(not is_effectively_empty(gpt_output.get(key)) for key in meta_data):
            return None

        add_file_task_to_file_processing_log(
            document_id=document_id,
            user_id=group_id if is_group else user_id,
            content=f"Decoded metadata JSON for document {document_id}"
        )

        # Ensure authors and keywords are always lists
        gpt_output["authors"] = ensure_list(gpt_output.get("authors", []))
        gpt_output["keywords"] = ensure_list(gpt_output.get("keywords", []))

    except (json.JSONDecodeError, TypeError):
        raise

    # --- Step 8: Merge GPT Output with Existing Metadata ---
    #
    # If the DB’s version is effectively empty/worthless, then overwrite
    # with the GPT’s version if GPT has something non-empty.
    # Otherwise keep the DB’s version.
    #

    # Title
    if is_effectively_empty(meta_data["title"]):
        meta_data["title"] = gpt_output.get("title", meta_data["title"])

    # Authors
    if is_effectively_empty(meta_data["authors"]):
        meta_data["authors"] = gpt_output["authors"]

    # Organization
    if is_effectively_empty(meta_data["organization"]):
        meta_data["organization"] = gpt_output.get("organization", meta_data["organization"])

    # Publication Date
    if is_effectively_empty(meta_data["publication_date"]):
        meta_data["publication_date"] = gpt_output.get("publication_date", meta_data["publication_date"])

    # Keywords
    if is_effectively_empty(meta_data["keywords"]):
        meta_data["keywords"] = gpt_output["keywords"]

    # Abstract
    if is_effectively_empty(meta_data["abstract"]):
        meta_data["abstract"] = gpt_output.get("abstract", meta_data["abstract"])

    add_file_task_to_file_processing_log(
        document_id=document_id,
        user_id=group_id if is_group else user_id,
        content=f"Metadata analysis completed for document {document_id}"
    )

    args = {
        "document_id": document_id,
        "user_id": user_id,
        "metadata_extraction_status": "running",
    }

    if is_public_workspace:
        args["public_workspace_id"] = public_workspace_id
    elif is_group:
        args["group_id"] = group_id

    update_doc(**args)


    return meta_data

def clean_json_codeFence(response_content: str) -> str:
    """
    Removes leading and trailing triple-backticks (```) or ```json
    from a string so that it can be parsed as JSON.
    """
    # Remove any ```json or ``` (with optional whitespace/newlines) at the start
    cleaned = re.sub(r"(?s)^```(?:json)?\s*", "", response_content.strip())
    # Remove trailing ``` on its own line or at the end
    cleaned = re.sub(r"```$", "", cleaned.strip())
    return cleaned.strip()

def ensure_list(value, delimiters=r"[;,]"):
    """
    Ensures the provided value is returned as a list of non-empty strings.
    - If `value` is a list/tuple/set, items are normalized one by one.
    - If `value` is a string, it is split on the given delimiters.
    - If `value` is any other scalar, it is coerced to a single string item.
    - Null and blank items are removed.
    """
    if value is None:
        return []

    if isinstance(value, str):
        raw_items = re.split(delimiters, value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = [value]

    items = []
    for raw_item in raw_items:
        if raw_item is None:
            continue

        normalized_item = raw_item if isinstance(raw_item, str) else str(raw_item)
        normalized_item = normalized_item.strip()
        if normalized_item:
            items.append(normalized_item)

    return items

def is_effectively_empty(value):
    """
    Returns True if the value is 'worthless' or empty.
    - For a string: empty or just whitespace
    - For a list: empty OR all empty strings
    - For None: obviously empty
    - For other types: not considered here, but you can extend as needed
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()  # '' or whitespace is empty
    if isinstance(value, list):
        # Example: [] or [''] or [' ', ''] is empty
        # If *every* item is effectively empty as a string, treat as empty
        if len(value) == 0:
            return True
        return all(not item.strip() for item in value if isinstance(item, str))
    return False

def estimate_word_count(text):
    """Estimates the number of words in a string."""
    if not text:
        return 0
    return len(text.split())

def analyze_image_with_vision_model(image_path, user_id, document_id, settings):
    """
    Analyze image using GPT-4 Vision or similar multimodal model.

    Args:
        image_path: Path to image file
        user_id: User ID for logging
        document_id: Document ID for tracking
        settings: Application settings

    Returns:
        dict: {
            'description': 'AI-generated image description',
            'objects': ['list', 'of', 'detected', 'objects'],
            'text': 'any text visible in image',
            'analysis': 'detailed analysis'
        } or None if vision analysis is disabled or fails
    """
    debug_print(f"[VISION_ANALYSIS_V2] Function entry - document_id: {document_id}, user_id: {user_id}")


    try:
        # Convert image to base64
        with open(image_path, 'rb') as img_file:
            image_bytes = img_file.read()
            base64_image = base64.b64encode(image_bytes).decode('utf-8')

        image_size = len(image_bytes)
        base64_size = len(base64_image)
        debug_print(f"[VISION_ANALYSIS] Image conversion for {document_id}:")
        debug_print(f"  Image path: {image_path}")
        debug_print(f"  Original size: {image_size:,} bytes ({image_size / 1024 / 1024:.2f} MB)")
        debug_print(f"  Base64 size: {base64_size:,} characters")

        # Determine image mime type
        mime_type = mimetypes.guess_type(image_path)[0] or 'image/jpeg'
        debug_print(f"  MIME type: {mime_type}")

        # Get vision model settings
        vision_model = settings.get('multimodal_vision_model', 'gpt-4o')
        debug_print(f"[VISION_ANALYSIS] Vision model selected: {vision_model}")

        if not vision_model:
            print(f"Warning: Multi-modal vision enabled but no model selected")
            return None

        # The setting stores only a model name. With multi-endpoint models enabled, route the call
        # through the AI connection that hosts that model; otherwise use the legacy GPT connection.
        request_model = vision_model
        vision_endpoint_cfg, vision_model_cfg = resolve_vision_model_endpoint(settings, vision_model)
        if vision_endpoint_cfg and vision_model_cfg:
            # Chat support is re-checked when the client is built; image input is checked here
            # against the connection's own record, which is what the admin actually selected.
            if not is_vision_capable_model(vision_model_cfg, vision_endpoint_cfg):
                raise ValueError('The selected vision model must support image input and text responses.')
            gpt_client, request_model = _build_model_endpoint_client_for_model(
                settings,
                vision_endpoint_cfg,
                vision_model_cfg.get('id'),
                fallback_endpoint_id=str(vision_endpoint_cfg.get('id') or ''),
                purpose_label='vision',
                identity_context={'user_id': user_id},
            )
            log_event(
                "[VISION_ANALYSIS] Using the AI connection that hosts the vision model.",
                extra={
                    "document_id": document_id,
                    "vision_model": vision_model,
                    "request_model": request_model,
                    "endpoint_id": vision_endpoint_cfg.get('id'),
                    "endpoint_name": vision_endpoint_cfg.get('name'),
                    "model_id": vision_model_cfg.get('id'),
                    "provider": vision_endpoint_cfg.get('provider'),
                },
            )
        else:
            selected_models = (settings.get('gpt_model') or {}).get('selected') or []
            vision_model_record = next(
                (
                    model for model in selected_models if isinstance(model, dict)
                    and vision_model in (model.get('deploymentName'), model.get('deployment'), model.get('id'))
                ),
                vision_model,
            )
            require_model_capability(vision_model_record)
            if not is_vision_capable_model(vision_model_record):
                raise ValueError('The selected vision model must support image input and text responses.')

            # Initialize client (reuse Chat Model)
            enable_gpt_apim = settings.get('enable_gpt_apim', False)
            debug_print(f"[VISION_ANALYSIS] Using APIM: {enable_gpt_apim}")

            if enable_gpt_apim:
                api_version = settings.get('azure_apim_gpt_api_version')
                endpoint = settings.get('azure_apim_gpt_endpoint')
                debug_print(f"[VISION_ANALYSIS] APIM Configuration:")
                debug_print(f"  Endpoint: {endpoint}")
                debug_print(f"  API Version: {api_version}")

                gpt_client = AzureOpenAI(
                    api_version=api_version,
                    azure_endpoint=endpoint,
                    api_key=settings.get('azure_apim_gpt_subscription_key')
                )
            else:
                # Use managed identity or key
                auth_type = settings.get('azure_openai_gpt_authentication_type', 'key')
                api_version = settings.get('azure_openai_gpt_api_version')
                endpoint = settings.get('azure_openai_gpt_endpoint')

                debug_print(f"[VISION_ANALYSIS] Direct Azure OpenAI Configuration:")
                debug_print(f"  Endpoint: {endpoint}")
                debug_print(f"  API Version: {api_version}")
                debug_print(f"  Auth Type: {auth_type}")

                if auth_type == 'managed_identity':
                    token_provider = get_bearer_token_provider(
                        DefaultAzureCredential(),
                        cognitive_services_scope
                    )
                    gpt_client = AzureOpenAI(
                        api_version=api_version,
                        azure_endpoint=endpoint,
                        azure_ad_token_provider=token_provider
                    )
                else:
                    gpt_client = AzureOpenAI(
                        api_version=api_version,
                        azure_endpoint=endpoint,
                        api_key=settings.get('azure_openai_gpt_key')
                    )

            log_event(
                "[VISION_ANALYSIS] Using the legacy GPT connection for the vision model.",
                extra={
                    "document_id": document_id,
                    "vision_model": vision_model,
                    "connection": "apim" if enable_gpt_apim else "azure_openai",
                    "multi_endpoint_enabled": bool(settings.get('enable_multi_model_endpoints', False)),
                },
            )

        # Create vision prompt
        print(f"Analyzing image with vision model: {vision_model}")

        # Determine which token parameter to use based on model type
        # o-series and gpt-5 models require max_completion_tokens instead of max_tokens
        vision_model_lower = vision_model.lower()

        debug_print(f"[VISION_ANALYSIS] Building API request parameters:")
        debug_print(f"  Model (lowercase): {vision_model_lower}")

        # Check which parameter will be used
        uses_completion_tokens = ('o1' in vision_model_lower or 'o3' in vision_model_lower or 'gpt-5' in vision_model_lower)
        debug_print(f"  Uses max_completion_tokens: {uses_completion_tokens}")
        debug_print(f"  Detection: o1={('o1' in vision_model_lower)}, o3={('o3' in vision_model_lower)}, gpt-5={('gpt-5' in vision_model_lower)}")

        # Build prompt - GPT-5/reasoning models need explicit JSON instruction when using response_format
        if uses_completion_tokens:
            prompt_text = """Analyze this image and respond in JSON format with the following structure:
{
  "description": "A detailed description of what you see in the image",
  "objects": ["list", "of", "objects", "people", "or", "notable", "elements"],
  "text": "Any visible text extracted from the image (OCR)",
  "analysis": "Contextual analysis, insights, or interpretation"
}

Ensure your entire response is valid JSON. Include all four keys even if some are empty strings or empty arrays."""
        else:
            prompt_text = """Analyze this image and provide:
1. A detailed description of what you see
2. List any objects, people, or notable elements
3. Extract any visible text (OCR)
4. Provide contextual analysis or insights

Format your response as JSON with these keys:
{
  "description": "...",
  "objects": ["...", "..."],
  "text": "...",
  "analysis": "..."
}"""

        api_params = {
            "model": request_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": prompt_text
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{mime_type};base64,{base64_image}"
                            }
                        }
                    ]
                }
            ]
        }

        debug_print(f"[VISION_ANALYSIS_V2] ⚡ About to send request to Azure OpenAI with {vision_model}")
        debug_print(f"[VISION_ANALYSIS_V2] ⚡ Using parameter: {'max_completion_tokens' if uses_completion_tokens else 'max_tokens'} = 1000")
        debug_print(f"[VISION_ANALYSIS] Sending request to Azure OpenAI...")
        debug_print(f"  Message content types: text + image_url")
        debug_print(f"  Image data URL prefix: data:{mime_type};base64,... ({base64_size} chars)")

        response = gpt_client.chat.completions.create(**api_params)

        debug_print(f"[VISION_ANALYSIS_V2] ⚡ Response received successfully from {vision_model}")

        debug_print(f"[VISION_ANALYSIS] Response received from {vision_model}")
        debug_print(f"  Response ID: {response.id if hasattr(response, 'id') else 'N/A'}")
        debug_print(f"  Model used: {response.model if hasattr(response, 'model') else 'N/A'}")
        if hasattr(response, 'usage'):
            debug_print(f"  Token usage: prompt={response.usage.prompt_tokens if hasattr(response.usage, 'prompt_tokens') else 'N/A'}, completion={response.usage.completion_tokens if hasattr(response.usage, 'completion_tokens') else 'N/A'}, total={response.usage.total_tokens if hasattr(response.usage, 'total_tokens') else 'N/A'}")

        # Debug the response structure to understand why content might be empty
        debug_print(f"[VISION_ANALYSIS] Response object inspection:")
        debug_print(f"  Response type: {type(response)}")
        debug_print(f"  Has choices: {hasattr(response, 'choices')}")
        if hasattr(response, 'choices') and len(response.choices) > 0:
            debug_print(f"  Number of choices: {len(response.choices)}")
            debug_print(f"  First choice type: {type(response.choices[0])}")
            debug_print(f"  Has message: {hasattr(response.choices[0], 'message')}")
            if hasattr(response.choices[0], 'message'):
                debug_print(f"  Message type: {type(response.choices[0].message)}")
                debug_print(f"  Message content type: {type(response.choices[0].message.content)}")
                debug_print(f"  Message content is None: {response.choices[0].message.content is None}")
                # Check for refusal
                if hasattr(response.choices[0].message, 'refusal'):
                    debug_print(f"  Message refusal: {response.choices[0].message.refusal}")
                # Check finish reason
                if hasattr(response.choices[0], 'finish_reason'):
                    debug_print(f"  Finish reason: {response.choices[0].finish_reason}")

        # Parse response
        content = response.choices[0].message.content

        # Handle None content
        if content is None:
            print(f"[VISION_ANALYSIS_V2] ⚠️ Response content is None!")
            debug_print(f"[VISION_ANALYSIS] ⚠️ Content is None - checking for refusal or error")
            if hasattr(response.choices[0].message, 'refusal') and response.choices[0].message.refusal:
                error_msg = f"Model refused to respond: {response.choices[0].message.refusal}"
            else:
                error_msg = "Model returned empty content with no refusal message"

            return {
                'description': error_msg,
                'error': error_msg,
                'model': vision_model,
                'parse_failed': True
            }

        # Additional debugging for empty string case
        print(f"[VISION_ANALYSIS_V2] Content length: {len(content)}")
        debug_print(f"[VISION_ANALYSIS] Raw response received:")
        debug_print(f"  Length: {len(content)} characters")

        # Check if response looks like JSON
        is_json_like = content.strip().startswith('{') or content.strip().startswith('[')
        has_code_fence = '```' in content
        debug_print(f"  Starts with JSON bracket: {is_json_like}")
        debug_print(f"  Contains code fence: {has_code_fence}")

        # Try to parse as JSON, fallback to raw text
        try:
            # Clean up potential markdown code fences
            debug_print(f"[VISION_ANALYSIS] Attempting to clean JSON code fences...")
            content_cleaned = clean_json_codeFence(content)
            debug_print(f"  Cleaned length: {len(content_cleaned)} characters")
            debug_print(f"  Cleaned first 200 chars: {content_cleaned[:200]}...")

            debug_print(f"[VISION_ANALYSIS] Attempting to parse as JSON...")
            vision_analysis = json.loads(content_cleaned)
            debug_print(f"[VISION_ANALYSIS] ✅ Successfully parsed JSON response!")
            debug_print(f"  JSON keys: {list(vision_analysis.keys())}")

        except Exception as parse_error:
            debug_print(f"[VISION_ANALYSIS] ❌ JSON parsing failed!")
            debug_print(f"  Error type: {type(parse_error).__name__}")
            debug_print(f"  Error message: {str(parse_error)}")
            debug_print(f"  Content that failed to parse (first 1000 chars): {content[:1000]}")
            print(f"Vision response not valid JSON, using raw text")

            vision_analysis = {
                'description': content,
                'raw_response': content,
                'parse_error': str(parse_error),
                'parse_failed': True
            }
            debug_print(f"[VISION_ANALYSIS] Created fallback structure with raw response")

        # Add model info to analysis
        vision_analysis['model'] = vision_model

        debug_print(f"[VISION_ANALYSIS] Final analysis structure for {document_id}:")
        debug_print(f"  Model: {vision_model}")
        debug_print(f"  Has 'description': {'description' in vision_analysis}")
        debug_print(f"  Has 'objects': {'objects' in vision_analysis}")
        debug_print(f"  Has 'text': {'text' in vision_analysis}")
        debug_print(f"  Has 'analysis': {'analysis' in vision_analysis}")

        if 'description' in vision_analysis:
            desc = vision_analysis['description']
            debug_print(f"  Description length: {len(desc)} chars")
            debug_print(f"  Description preview: {desc[:200]}...")

        if 'objects' in vision_analysis:
            objs = vision_analysis['objects']
            debug_print(f"  Objects count: {len(objs) if isinstance(objs, list) else 'not a list'}")
            debug_print(f"  Objects: {objs}")

        if 'text' in vision_analysis:
            txt = vision_analysis['text']
            debug_print(f"  Text length: {len(txt) if txt else 0} chars")
            debug_print(f"  Text preview: {txt[:100] if txt else 'None'}...")

        print(f"Vision analysis completed for document: {document_id}")
        return vision_analysis

    except Exception as e:
        print(f"Error in vision analysis for {document_id}: {str(e)}")
        traceback.print_exc()
        log_event(
            "[VISION_ANALYSIS] Vision analysis failed, so no vision description was produced.",
            extra={
                "document_id": document_id,
                "vision_model": settings.get('multimodal_vision_model') if isinstance(settings, dict) else None,
                "error_type": type(e).__name__,
            },
            level=logging.WARNING,
        )
        return None

def upload_to_blob(temp_file_path, user_id, document_id, blob_filename, update_callback, group_id=None, public_workspace_id=None, mark_enhanced_citations=True):
    """Uploads the file to Azure Blob Storage."""

    capture = current_extraction(document_id)
    if capture is not None:
        update_callback(enhanced_citations=True, status="Source retained privately for content screening")
        return None

    try:
        # The status write changes this record's etag, so it must precede the read that guards the final write.
        update_callback(status=f"Uploading {blob_filename} to Blob Storage...")
        cosmos_container = _get_documents_container(group_id=group_id, public_workspace_id=public_workspace_id)
        current_document = cosmos_container.read_item(item=document_id, partition_key=document_id)
        storage_account_container_name = current_document.get("blob_container") or _get_blob_container_name(
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
        blob_path = build_current_blob_path(
            blob_filename,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
            xsd_logical_path=current_document.get("xsd_logical_path"),
        )

        previous_family_documents = [
            family_document
            for family_document in _get_document_family_items_from_document(
                current_document,
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )
            if family_document.get("id") != document_id
        ]
        previous_document = max(previous_family_documents, key=_document_revision_sort_key) if previous_family_documents else None
        if previous_document:
            archived_blob_path = _archive_previous_document_blob(
                previous_document,
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )
            if archived_blob_path:
                _upsert_document_and_sync_access_index(
                    cosmos_container,
                    previous_document,
                    operation='document_blob_archived',
                )

        blob_service_client = _get_blob_service_client()

        container_client = _ensure_blob_container_ready(blob_service_client, storage_account_container_name)
        blob_client = container_client.get_blob_client(blob_path)

        metadata = {
            "document_id": str(document_id),
            "group_id": str(group_id) if group_id is not None else None,
            "public_workspace_id": str(public_workspace_id) if public_workspace_id is not None else None,
            "user_id": str(user_id) if group_id is None and public_workspace_id is None else None
        }

        metadata = {k: v for k, v in metadata.items() if v is not None}

        content_type = OFFICE_REFERENCE_MIME_TYPES.get(os.path.splitext(blob_filename)[1].lower())
        content_options = {"content_settings": ContentSettings(content_type=content_type)} if content_type else {}
        with open(temp_file_path, "rb") as f:
            blob_client.upload_blob(f, overwrite=True, metadata=metadata, **content_options)

        current_document["blob_container"] = storage_account_container_name
        current_document["blob_path"] = blob_path
        current_document["blob_path_mode"] = CURRENT_ALIAS_BLOB_PATH_MODE
        current_document["source_file_available"] = True
        current_document["enhanced_citations"] = bool(mark_enhanced_citations)
        if current_document.get("archived_blob_path") is None:
            current_document["archived_blob_path"] = None
        _upsert_document_and_sync_access_index(
            cosmos_container,
            current_document,
            operation='document_blob_uploaded',
        )

        print(f"Successfully uploaded {blob_filename} to blob storage at {blob_path}")
        return blob_path

    except Exception as e:
        log_event(
            "[ENHANCED_CITATIONS] Blob upload failed.",
            extra={
                "document_id": document_id,
                "group_scope": group_id is not None,
                "public_workspace_scope": public_workspace_id is not None,
                "error_type": type(e).__name__,
            },
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        raise RuntimeError(f"Error uploading {blob_filename} to Blob Storage.") from e


def _query_current_xsd_documents(
    owner_user_id,
    group_id=None,
    public_workspace_id=None,
):
    """Return current XSD records in the owning workspace only."""
    cosmos_container = _get_documents_container(
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    scope_field = "public_workspace_id" if public_workspace_id is not None else (
        "group_id" if group_id is not None else "user_id"
    )
    scope_value = public_workspace_id or group_id or owner_user_id
    query = f"""
        SELECT *
        FROM c
        WHERE c.{scope_field} = @scope_value
          AND c.source_kind = @source_kind
          AND (NOT IS_DEFINED(c.is_current_version) OR c.is_current_version = true)
    """
    return list(
        cosmos_container.query_items(
            query=query,
            parameters=[
                {"name": "@scope_value", "value": scope_value},
                {"name": "@source_kind", "value": "xml_schema"},
            ],
            enable_cross_partition_query=True,
        )
    )


def _read_verified_xsd_blob(document_item, user_id, group_id=None, public_workspace_id=None):
    """Read one exact XSD source and verify its persisted digest when available."""
    container_name, blob_path = get_document_blob_storage_info(
        document_item,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not container_name or not blob_path:
        raise FileNotFoundError("The exact XSD source file is unavailable.")

    blob_service_client = _get_blob_service_client()
    blob_client = blob_service_client.get_blob_client(
        container=container_name,
        blob=blob_path,
    )
    blob_bytes = bytes(blob_client.download_blob().readall())
    blob_sha256 = hashlib.sha256(blob_bytes).hexdigest()
    expected_sha256 = str(document_item.get("xsd_sha256") or "").strip().lower()
    if expected_sha256 and expected_sha256 != blob_sha256:
        raise RuntimeError("The persisted XSD source digest does not match its document metadata.")

    properties = blob_client.get_blob_properties()
    blob_etag = str(getattr(properties, "etag", "") or "")
    return {
        "bytes": blob_bytes,
        "sha256": blob_sha256,
        "byte_size": len(blob_bytes),
        "blob_container": container_name,
        "blob_path": blob_path,
        "blob_etag": blob_etag,
    }


def _xsd_document_has_approved_scope_access(
    document_item,
    user_id,
    group_id=None,
    public_workspace_id=None,
):
    """Return whether one document is owned by or approved for the active scope."""
    if public_workspace_id is not None:
        return str(document_item.get("public_workspace_id") or "") == str(
            public_workspace_id
        )
    if group_id is not None:
        normalized_group_id = str(group_id)
        if str(document_item.get("group_id") or "") == normalized_group_id:
            return True
        return f"{normalized_group_id},approved" in {
            str(entry or "").strip()
            for entry in document_item.get("shared_group_ids", []) or []
        }

    normalized_user_id = str(user_id)
    if str(document_item.get("user_id") or "") == normalized_user_id:
        return True
    return f"{normalized_user_id},approved" in {
        str(entry or "").strip()
        for entry in document_item.get("shared_user_ids", []) or []
    }


def _require_xsd_request_scope_access(
    user_id,
    group_id=None,
    public_workspace_id=None,
):
    """Recheck that the requester can still enter the selected workspace."""
    if group_id is not None:
        from functions_group import get_user_groups

        if not any(
            str(group.get("id") or "") == str(group_id)
            for group in get_user_groups(user_id) or []
            if isinstance(group, dict)
        ):
            raise PermissionError(
                "The selected group workspace is no longer authorized."
            )
    elif public_workspace_id is not None:
        from functions_public_workspaces import (
            find_public_workspace_by_id,
            is_user_in_public_workspace,
        )

        workspace = find_public_workspace_by_id(public_workspace_id)
        if not workspace or not is_user_in_public_workspace(
            workspace,
            user_id,
        ):
            raise PermissionError(
                "The selected public workspace is no longer authorized."
            )


def _get_authorized_xsd_dependency_document(
    document_item,
    user_id,
    group_id=None,
    public_workspace_id=None,
):
    """Resolve one dependency through the requester's active access scope."""
    authorized_document = get_document_metadata(
        document_id=document_item.get("id"),
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not authorized_document:
        return None
    if str(authorized_document.get("id") or "") != str(
        document_item.get("id") or ""
    ):
        return None
    if authorized_document.get("source_kind") != "xml_schema":
        return None
    if authorized_document.get("is_current_version") is False:
        return None
    if not _xsd_document_has_approved_scope_access(
        authorized_document,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    ):
        return None
    return authorized_document


def _build_xsd_graph_source_record(document_item, logical_path, source_bytes):
    """Build stable, non-secret identity metadata for one compiled graph source."""
    return {
        "document_id": str(document_item.get("id") or ""),
        "logical_path": str(logical_path or ""),
        "sha256": hashlib.sha256(bytes(source_bytes)).hexdigest(),
        "version": str(document_item.get("version") or ""),
        "user_id": str(document_item.get("user_id") or ""),
        "group_id": str(document_item.get("group_id") or ""),
        "public_workspace_id": str(
            document_item.get("public_workspace_id") or ""
        ),
        "is_current_version": document_item.get("is_current_version") is not False,
    }


def _xsd_graph_source_identity(source_records):
    """Return a deterministic identity tuple for a resolved schema graph."""
    identity = []
    for record in source_records or []:
        identity.append((
            str(record.get("logical_path") or ""),
            str(record.get("document_id") or ""),
            str(record.get("sha256") or ""),
            str(record.get("version") or ""),
            str(record.get("user_id") or ""),
            str(record.get("group_id") or ""),
            str(record.get("public_workspace_id") or ""),
            bool(record.get("is_current_version")),
        ))
    return tuple(sorted(identity))


def _compile_xsd_workspace_graph(
    root_document,
    root_bytes,
    user_id,
    group_id=None,
    public_workspace_id=None,
    include_source_manifest=False,
):
    """Resolve a root XSD against exact current sources in the same workspace."""
    root_logical_path = normalize_xsd_logical_path(
        root_document.get("file_name"),
        root_document.get("xsd_logical_path"),
    )
    owner_group_id = (
        root_document.get("group_id") or group_id
        if group_id is not None
        else None
    )
    owner_public_workspace_id = (
        root_document.get("public_workspace_id") or public_workspace_id
        if public_workspace_id is not None
        else None
    )
    owner_user_id = (
        root_document.get("user_id")
        if owner_group_id is None and owner_public_workspace_id is None
        else user_id
    ) or user_id
    workspace_documents = _query_current_xsd_documents(
        owner_user_id,
        group_id=owner_group_id,
        public_workspace_id=owner_public_workspace_id,
    )
    root_is_shared = (
        (
            owner_group_id is not None
            and str(owner_group_id) != str(group_id)
        )
        or (
            owner_public_workspace_id is not None
            and str(owner_public_workspace_id) != str(public_workspace_id)
        )
        or (
            owner_group_id is None
            and owner_public_workspace_id is None
            and str(owner_user_id) != str(user_id)
        )
    )
    documents_by_path = {}
    for document_item in workspace_documents:
        logical_path = normalize_xsd_logical_path(
            document_item.get("file_name"),
            document_item.get("xsd_logical_path"),
        )
        documents_by_path.setdefault(logical_path, []).append(document_item)
    documents_by_path.setdefault(root_logical_path, [])
    if not any(
        str(item.get("id") or "") == str(root_document.get("id") or "")
        for item in documents_by_path[root_logical_path]
    ):
        documents_by_path[root_logical_path].append(root_document)

    sources = {root_logical_path: bytes(root_bytes)}
    source_records = {
        root_logical_path: _build_xsd_graph_source_record(
            root_document,
            root_logical_path,
            root_bytes,
        )
    }
    inspections = {
        root_logical_path: inspect_xsd_bytes(root_bytes, root_logical_path)
    }
    pending = [root_logical_path]
    while pending:
        logical_path = pending.pop()
        inspection = inspections[logical_path]
        for dependency in inspection.get("dependencies") or []:
            schema_location = dependency.get("schema_location")
            if not schema_location:
                continue
            dependency_path = resolve_xsd_dependency_path(
                logical_path,
                schema_location,
            )
            if dependency_path in sources:
                continue
            matching_documents = documents_by_path.get(dependency_path) or []
            if len(matching_documents) != 1:
                if root_is_shared:
                    message = (
                        "A declared XSD dependency is unavailable or ambiguous "
                        "for this request."
                    )
                else:
                    message = (
                        "A declared XSD dependency is ambiguous in this workspace."
                        if len(matching_documents) > 1
                        else "A declared XSD dependency is missing from this workspace."
                    )
                raise XsdSchemaError(
                    ERR_DEPENDENCY_MISSING,
                    message,
                    diagnostics=[dependency_path],
                )
            dependency_document = _get_authorized_xsd_dependency_document(
                matching_documents[0],
                user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )
            if not dependency_document:
                raise XsdSchemaError(
                    ERR_DEPENDENCY_MISSING,
                    (
                        "A declared XSD dependency is unavailable or ambiguous "
                        "for this request."
                    ),
                    diagnostics=[dependency_path],
                )
            dependency_blob = _read_verified_xsd_blob(
                dependency_document,
                dependency_document.get("user_id") or user_id,
                group_id=owner_group_id,
                public_workspace_id=owner_public_workspace_id,
            )
            sources[dependency_path] = dependency_blob["bytes"]
            source_records[dependency_path] = _build_xsd_graph_source_record(
                dependency_document,
                dependency_path,
                dependency_blob["bytes"],
            )
            inspections[dependency_path] = inspect_xsd_bytes(
                dependency_blob["bytes"],
                dependency_path,
            )
            pending.append(dependency_path)

    compiled_graph = compile_xsd_graph(root_logical_path, sources)
    if not include_source_manifest:
        return compiled_graph
    return compiled_graph, [
        source_records[path]
        for path in sorted(source_records)
    ]


def _get_xsd_schema_status(error):
    """Map a profile error to a durable, non-success XSD readiness state."""
    if error.code == ERR_DEPENDENCY_MISSING:
        return "dependencies_unresolved"
    if error.code in {
        ERR_COMPILE_FAILED,
        ERR_DEPENDENCY_LOCATIONLESS_IMPORT,
        ERR_DEPENDENCY_MISSING_LOCATION,
        ERR_DEPENDENCY_NAMESPACE_MISMATCH,
        ERR_DEPENDENCY_UNUSED_SOURCE,
    }:
        return "schema_invalid"
    return "schema_invalid"


def _evaluate_xsd_document_schema(
    document_item,
    source_bytes,
    user_id,
    group_id=None,
    public_workspace_id=None,
):
    """Inspect and compile one current XSD document against its workspace graph."""
    logical_path = normalize_xsd_logical_path(
        document_item.get("file_name"),
        document_item.get("xsd_logical_path"),
    )
    inspection = inspect_xsd_bytes(source_bytes, logical_path)
    schema_status = "ready"
    diagnostics = []
    try:
        _compile_xsd_workspace_graph(
            document_item,
            source_bytes,
            user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
    except XsdSchemaError as exc:
        schema_status = _get_xsd_schema_status(exc)
        diagnostics = [exc.message, *exc.diagnostics]
    except Exception as exc:
        schema_status = "validation_blocked"
        diagnostics = [
            "Schema validation could not complete because an application dependency was unavailable."
        ]
        log_event(
            "[XSD_INGESTION] Workspace graph validation was blocked.",
            extra={
                "document_id": document_item.get("id"),
                "error_type": type(exc).__name__,
            },
            level=logging.ERROR,
            exceptionTraceback=True,
        )

    inspection = dict(inspection)
    inspection["status"] = schema_status
    inspection["diagnostics"] = diagnostics[:20]
    return inspection


def _store_xsd_document_schema_state(
    document_item,
    inspection,
    persisted_source,
    user_id,
    group_id=None,
    public_workspace_id=None,
    mark_processing_complete=False,
):
    """Persist XSD readiness metadata and replace its one searchable summary chunk."""
    document_id = document_item.get("id")
    original_filename = document_item.get("file_name")
    schema_status = inspection["status"]
    diagnostics = list(inspection.get("diagnostics") or [])[:20]

    update_fields = {
        "source_kind": "xml_schema",
        "document_kind": "xml_schema",
        "xsd_logical_path": inspection.get("logical_path"),
        "xsd_schema_status": schema_status,
        "xsd_profile": XSD_PROFILE_ID,
        "xsd_validator_id": XSD_VALIDATOR_ID,
        "xsd_dialect": XSD_DIALECT_ID,
        "xsd_effective_dialect": XSD_DIALECT_ID,
        "xsd_target_namespace": inspection.get("target_namespace"),
        "xsd_sha256": inspection.get("sha256"),
        "xsd_byte_size": inspection.get("byte_size"),
        "xsd_blob_etag": persisted_source.get("blob_etag"),
        "xsd_author_version": inspection.get("schema_author_version"),
        "xsd_global_elements": (inspection.get("global_elements") or [])[:100],
        "xsd_global_types": (inspection.get("global_types") or [])[:100],
        "xsd_dependencies": (inspection.get("dependencies") or [])[:100],
        "xsd_dependency_count": len(inspection.get("dependencies") or []),
        "xsd_diagnostics": diagnostics,
        "xsd_summary_version": 1,
        "num_file_chunks": 1,
    }
    if mark_processing_complete:
        update_fields.update({
            "status": "Indexing XML schema summary...",
            "percentage_complete": 80,
        })
    update_document(
        document_id=document_id,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        **update_fields,
    )
    save_chunks(
        summarize_xsd_inspection(inspection),
        1,
        original_filename,
        user_id,
        document_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if mark_processing_complete:
        update_document(
            document_id=document_id,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
            status="Complete",
            percentage_complete=100,
            num_file_chunks=1,
            xsd_schema_status=schema_status,
        )
    return schema_status


def _refresh_xsd_document_schema_state(
    document_item,
    user_id,
    group_id=None,
    public_workspace_id=None,
):
    """Re-evaluate one stored XSD against the workspace's current graph."""
    persisted_source = _read_verified_xsd_blob(
        document_item,
        document_item.get("user_id") or user_id,
        group_id=(
            document_item.get("group_id")
            if group_id is not None
            else None
        ),
        public_workspace_id=(
            document_item.get("public_workspace_id")
            if public_workspace_id is not None
            else None
        ),
    )
    inspection = _evaluate_xsd_document_schema(
        document_item,
        persisted_source["bytes"],
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    return _store_xsd_document_schema_state(
        document_item,
        inspection,
        persisted_source,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )


def _revalidate_xsd_workspace_dependents(
    changed_logical_path,
    user_id,
    group_id=None,
    public_workspace_id=None,
    exclude_document_id=None,
):
    """Recompile current schemas whose dependency graph reaches a changed path."""
    try:
        normalized_changed_path = normalize_xsd_logical_path(changed_logical_path)
        workspace_documents = _query_current_xsd_documents(
            user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
    except Exception as exc:
        log_event(
            "[XSD_INGESTION] Dependent schema discovery failed.",
            extra={"error_type": type(exc).__name__},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return
    affected_paths = {normalized_changed_path}
    processed_document_ids = (
        {str(exclude_document_id)}
        if exclude_document_id
        else set()
    )

    made_progress = True
    while made_progress:
        made_progress = False
        for document_item in workspace_documents:
            document_id = str(document_item.get("id") or "")
            if not document_id or document_id in processed_document_ids:
                continue
            try:
                logical_path = normalize_xsd_logical_path(
                    document_item.get("file_name"),
                    document_item.get("xsd_logical_path"),
                )
                stored_dependencies = list(
                    document_item.get("xsd_dependencies") or []
                )
                dependency_count = _safe_int(
                    document_item.get("xsd_dependency_count")
                )
                if dependency_count > len(stored_dependencies):
                    dependency_source = _read_verified_xsd_blob(
                        document_item,
                        user_id,
                        group_id=group_id,
                        public_workspace_id=public_workspace_id,
                    )
                    dependency_inspection = inspect_xsd_bytes(
                        dependency_source["bytes"],
                        logical_path,
                    )
                    stored_dependencies = list(
                        dependency_inspection.get("dependencies") or []
                    )
                dependency_paths = set()
                for dependency in stored_dependencies:
                    schema_location = (
                        dependency.get("schema_location")
                        if isinstance(dependency, dict)
                        else None
                    )
                    if not schema_location:
                        continue
                    dependency_paths.add(
                        resolve_xsd_dependency_path(logical_path, schema_location)
                    )
            except Exception as exc:
                processed_document_ids.add(document_id)
                try:
                    update_document(
                        document_id=document_id,
                        user_id=user_id,
                        group_id=group_id,
                        public_workspace_id=public_workspace_id,
                        xsd_schema_status="validation_blocked",
                        xsd_diagnostics=[
                            "XSD dependency discovery could not complete. "
                            "XML generation remains disabled."
                        ],
                    )
                except Exception as update_exc:
                    log_event(
                        "[XSD_INGESTION] Failed to persist blocked dependency state.",
                        extra={
                            "document_id": document_id,
                            "error_type": type(update_exc).__name__,
                        },
                        level=logging.ERROR,
                        exceptionTraceback=True,
                    )
                log_event(
                    "[XSD_INGESTION] Dependent schema edge discovery failed.",
                    extra={
                        "document_id": document_id,
                        "error_type": type(exc).__name__,
                    },
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )
                continue
            if not dependency_paths.intersection(affected_paths):
                continue

            processed_document_ids.add(document_id)
            affected_paths.add(logical_path)
            made_progress = True
            try:
                _refresh_xsd_document_schema_state(
                    document_item,
                    user_id,
                    group_id=group_id,
                    public_workspace_id=public_workspace_id,
                )
            except Exception as exc:
                log_event(
                    "[XSD_INGESTION] Dependent schema revalidation failed.",
                    extra={
                        "document_id": document_id,
                        "error_type": type(exc).__name__,
                    },
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )


def process_xsd(
    document_id,
    user_id,
    temp_file_path,
    original_filename,
    update_callback,
    group_id=None,
    public_workspace_id=None,
):
    """Preserve one exact XSD source and index one bounded metadata summary."""
    require_xsd_ingestion_capability(
        original_filename,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    update_callback(status="Inspecting XML schema...")

    with open(temp_file_path, "rb") as schema_file:
        source_bytes = schema_file.read()

    document_item = get_document_metadata(
        document_id=document_id,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not document_item:
        raise FileNotFoundError("The XSD document metadata could not be loaded.")

    logical_path = normalize_xsd_logical_path(
        original_filename,
        document_item.get("xsd_logical_path"),
    )
    inspection = inspect_xsd_bytes(source_bytes, logical_path)

    if not document_item.get("source_file_available") or not document_item.get("blob_path"):
        upload_to_blob(
            temp_file_path=temp_file_path,
            user_id=user_id,
            document_id=document_id,
            blob_filename=original_filename,
            update_callback=update_callback,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
            mark_enhanced_citations=True,
        )
        document_item = get_document_metadata(
            document_id=document_id,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )

    persisted_source = _read_verified_xsd_blob(
        document_item,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if persisted_source["sha256"] != inspection["sha256"]:
        raise RuntimeError("The persisted XSD source does not match the uploaded file.")

    update_callback(status="Compiling XML schema...")
    inspection = _evaluate_xsd_document_schema(
        document_item,
        persisted_source["bytes"],
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    schema_status = _store_xsd_document_schema_state(
        document_item,
        inspection,
        persisted_source,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        mark_processing_complete=True,
    )
    _revalidate_xsd_workspace_dependents(
        logical_path,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        exclude_document_id=document_id,
    )
    log_event(
        "[XSD_INGESTION] XML schema source preserved and summary indexed.",
        extra={
            "document_id": document_id,
            "schema_status": schema_status,
            "dependency_count": len(inspection.get("dependencies") or []),
        },
    )


def load_xsd_generation_contract(schema_sources, user_id):
    """Load one explicitly authorized ready XSD as an XML output contract."""
    authorized_sources = [
        source
        for source in list(schema_sources or [])
        if isinstance(source, dict)
        and source.get("source_kind") == "xml_schema"
        and source.get("authorization_status") == "authorized"
    ]
    if not authorized_sources:
        return None
    if len(authorized_sources) != 1:
        raise ValueError(
            "Select one root XSD for each XML generation request."
        )

    source = authorized_sources[0]
    if source.get("scope") == "chat":
        raise ValueError(
            "The selected XSD must finish promotion to a workspace before it can govern XML output."
        )

    group_id = source.get("group_id")
    public_workspace_id = source.get("public_workspace_id")
    _require_xsd_request_scope_access(
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    document_item = get_document_metadata(
        document_id=source.get("document_id"),
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not document_item:
        raise PermissionError("The selected XSD is no longer available.")
    if document_item.get("is_current_version") is False:
        raise ValueError(
            "The selected XSD revision is archived. Select the current revision."
        )
    if not _xsd_document_has_approved_scope_access(
        document_item,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    ):
        raise PermissionError("The selected XSD is no longer available.")
    if str(document_item.get("xsd_schema_status") or "") != "ready":
        raise ValueError(
            "The selected XSD is not ready for XML generation. Review its schema status and dependencies."
        )

    persisted_source = _read_verified_xsd_blob(
        document_item,
        document_item.get("user_id") or user_id,
        group_id=(
            document_item.get("group_id")
            if group_id is not None
            else None
        ),
        public_workspace_id=(
            document_item.get("public_workspace_id")
            if public_workspace_id is not None
            else None
        ),
    )
    graph, graph_sources = _compile_xsd_workspace_graph(
        document_item,
        persisted_source["bytes"],
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        include_source_manifest=True,
    )
    root_inspection = graph.inspections.get(graph.root_logical_path) or {}
    root_elements = list(root_inspection.get("global_elements") or [])
    if not root_elements:
        raise ValueError(
            "The selected XSD is a type library and does not declare a global XML root element."
        )
    return {
        "document_id": str(document_item.get("id") or ""),
        "file_name": str(document_item.get("file_name") or "schema.xsd"),
        "logical_path": graph.root_logical_path,
        "target_namespace": root_inspection.get("target_namespace"),
        "root_elements": root_elements,
        "profile_id": graph.profile_id,
        "validator_id": graph.validator_id,
        "guidance": build_xsd_generation_guidance(graph),
        "compiled_graph": graph,
        "authorization_group_id": group_id,
        "authorization_public_workspace_id": public_workspace_id,
        "graph_sources": graph_sources,
    }


def refresh_xsd_generation_contract(contract, user_id):
    """Reauthorize and rebuild an unchanged XSD graph immediately before use."""
    if not isinstance(contract, dict) or not contract.get("document_id"):
        raise ValueError("A valid XSD generation contract is required.")

    group_id = contract.get("authorization_group_id")
    public_workspace_id = contract.get(
        "authorization_public_workspace_id"
    )
    _require_xsd_request_scope_access(
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    root_document = get_document_metadata(
        document_id=contract.get("document_id"),
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not root_document or not _xsd_document_has_approved_scope_access(
        root_document,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    ):
        raise PermissionError(
            "The selected XSD is no longer authorized for this request."
        )
    if root_document.get("is_current_version") is False:
        raise ValueError(
            "The selected XSD changed while XML was being generated."
        )
    if str(root_document.get("xsd_schema_status") or "") != "ready":
        raise ValueError(
            "The selected XSD is no longer ready for XML generation."
        )

    persisted_source = _read_verified_xsd_blob(
        root_document,
        root_document.get("user_id") or user_id,
        group_id=(
            root_document.get("group_id")
            if group_id is not None
            else None
        ),
        public_workspace_id=(
            root_document.get("public_workspace_id")
            if public_workspace_id is not None
            else None
        ),
    )
    graph, graph_sources = _compile_xsd_workspace_graph(
        root_document,
        persisted_source["bytes"],
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        include_source_manifest=True,
    )
    if _xsd_graph_source_identity(graph_sources) != _xsd_graph_source_identity(
        contract.get("graph_sources")
    ):
        raise ValueError(
            "The selected XSD or one of its dependencies changed while XML "
            "was being generated. Retry with the current schema."
        )

    refreshed_contract = dict(contract)
    refreshed_contract.update({
        "compiled_graph": graph,
        "guidance": build_xsd_generation_guidance(graph),
        "graph_sources": graph_sources,
    })
    return refreshed_contract


def validate_xsd_generated_output(xml_bytes, contract):
    """Validate final artifact bytes against the pinned in-memory XSD graph."""
    if not isinstance(contract, dict) or not contract.get("compiled_graph"):
        raise ValueError("A loaded XSD generation contract is required.")
    validation = validate_xml_bytes(
        xml_bytes,
        contract["compiled_graph"],
    )
    if not validation.get("valid"):
        raise ValueError(
            "The generated XML did not satisfy the selected XSD."
        )
    return validation


def process_txt(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """Processes plain text files."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing TXT file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    chunk_config = get_chunk_size_config(get_settings())
    target_words_per_chunk = chunk_config.get('txt', {}).get('value', 400)

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)

    try:
        with open(temp_file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        capture = current_extraction(document_id)
        if capture is not None:
            capture.add_text(content)
        words = content.split()
        num_words = len(words)
        num_chunks_estimated = math.ceil(num_words / target_words_per_chunk)
        update_callback(number_of_pages=num_chunks_estimated) # Use number_of_pages for chunk count

        for i in range(0, num_words, target_words_per_chunk):
            chunk_words = words[i : i + target_words_per_chunk]
            chunk_content = " ".join(chunk_words)
            chunk_index = (i // target_words_per_chunk) + 1

            if chunk_content.strip():
                update_callback(
                    current_file_chunk=chunk_index,
                    status=f"Saving chunk {chunk_index}/{num_chunks_estimated}..."
                )
                args = {
                    "page_text_content": chunk_content,
                    "page_number": chunk_index,
                    "file_name": original_filename,
                    "user_id": user_id,
                    "document_id": document_id
                }

                if is_public_workspace:
                    args["public_workspace_id"] = public_workspace_id
                elif is_group:
                    args["group_id"] = group_id

                token_usage = save_chunks(**args)
                total_chunks_saved += 1

                # Accumulate embedding tokens
                if token_usage:
                    total_embedding_tokens += token_usage.get('total_tokens', 0)
                    if not embedding_model_name:
                        embedding_model_name = token_usage.get('model_deployment_name')

    except Exception as e:
        raise Exception(f"Failed processing TXT file {original_filename}: {e}")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def _process_xml_with_token_usage(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """Processes XML files using RecursiveCharacterTextSplitter for structured content."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing XML file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    # Character-based chunking for XML structure preservation
    chunk_config = get_chunk_size_config(get_settings())
    max_chunk_size_chars = chunk_config.get('xml', {}).get('value', 4000)

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_group:
            args["group_id"] = group_id
        elif is_public_workspace:
            args["public_workspace_id"] = public_workspace_id

        upload_to_blob(**args)

    try:
        # Read XML content
        try:
            with open(temp_file_path, 'r', encoding='utf-8') as f:
                xml_content = f.read()
        except Exception as e:
            raise Exception(f"Error reading XML file {original_filename}: {e}")

        # Use RecursiveCharacterTextSplitter with XML-aware separators
        # This preserves XML structure better than simple word splitting
        xml_splitter = RecursiveCharacterTextSplitter(
            chunk_size=max_chunk_size_chars,
            chunk_overlap=0,
            length_function=len,
            separators=["\n\n", "\n", ">", " ", ""],  # XML-friendly separators
            is_separator_regex=False
        )

        # Split the XML content
        final_chunks = xml_splitter.split_text(xml_content)

        initial_chunk_count = len(final_chunks)
        update_callback(number_of_pages=initial_chunk_count)

        for idx, chunk_content in enumerate(final_chunks, start=1):
            # Skip empty chunks
            if not chunk_content or not chunk_content.strip():
                log_event(
                    '[DOCUMENTS] Skipping empty XML chunk',
                    {
                        'document_id': document_id,
                        'file_name': original_filename,
                        'chunk_index': idx,
                        'chunk_count': initial_chunk_count,
                    },
                    debug_only=True,
                )
                continue

            update_callback(
                current_file_chunk=idx,
                status=f"Saving chunk {idx}/{initial_chunk_count}..."
            )
            args = {
                "page_text_content": chunk_content,
                "page_number": total_chunks_saved + 1,
                "file_name": original_filename,
                "user_id": user_id,
                "document_id": document_id
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            token_usage = save_chunks(**args)
            total_chunks_saved += 1

            # Accumulate embedding tokens
            if token_usage:
                total_embedding_tokens += token_usage.get('total_tokens', 0)
                if not embedding_model_name:
                    embedding_model_name = token_usage.get('model_deployment_name')

        # Final update with actual chunks saved
        if total_chunks_saved != initial_chunk_count:
            update_callback(number_of_pages=total_chunks_saved)
            log_event(
                '[DOCUMENTS] Adjusted XML chunk count after skipping empty chunks',
                {
                    'document_id': document_id,
                    'file_name': original_filename,
                    'initial_chunk_count': initial_chunk_count,
                    'total_chunks_saved': total_chunks_saved,
                },
                debug_only=True,
            )

    except Exception as e:
        log_event(
            '[DOCUMENTS] XML processing failed',
            {
                'document_id': document_id,
                'file_name': original_filename,
                'error_type': type(e).__name__,
                'error': str(e),
            },
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        raise Exception(f"Failed processing XML file {original_filename}: {e}")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_yaml(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """Processes YAML files using RecursiveCharacterTextSplitter for structured content."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing YAML file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    # Character-based chunking for YAML structure preservation
    chunk_config = get_chunk_size_config(get_settings())
    max_chunk_size_chars = chunk_config.get('yaml', {}).get('value', 4000)

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)

    try:
        # Read YAML content
        try:
            with open(temp_file_path, 'r', encoding='utf-8') as f:
                yaml_content = f.read()
        except Exception as e:
            raise Exception(f"Error reading YAML file {original_filename}: {e}")

        # Use RecursiveCharacterTextSplitter with YAML-aware separators
        # This preserves YAML structure better than simple word splitting
        yaml_splitter = RecursiveCharacterTextSplitter(
            chunk_size=max_chunk_size_chars,
            chunk_overlap=0,
            length_function=len,
            separators=["\n\n", "\n", "- ", " ", ""],  # YAML-friendly separators
            is_separator_regex=False
        )

        # Split the YAML content
        final_chunks = yaml_splitter.split_text(yaml_content)

        initial_chunk_count = len(final_chunks)
        update_callback(number_of_pages=initial_chunk_count)

        for idx, chunk_content in enumerate(final_chunks, start=1):
            # Skip empty chunks
            if not chunk_content or not chunk_content.strip():
                print(f"Skipping empty YAML chunk {idx}/{initial_chunk_count}")
                continue

            update_callback(
                current_file_chunk=idx,
                status=f"Saving chunk {idx}/{initial_chunk_count}..."
            )
            args = {
                "page_text_content": chunk_content,
                "page_number": total_chunks_saved + 1,
                "file_name": original_filename,
                "user_id": user_id,
                "document_id": document_id
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            token_usage = save_chunks(**args)
            total_chunks_saved += 1

            # Accumulate embedding tokens
            if token_usage:
                total_embedding_tokens += token_usage.get('total_tokens', 0)
                if not embedding_model_name:
                    embedding_model_name = token_usage.get('model_deployment_name')

        # Final update with actual chunks saved
        if total_chunks_saved != initial_chunk_count:
            update_callback(number_of_pages=total_chunks_saved)
            print(f"Adjusted final chunk count from {initial_chunk_count} to {total_chunks_saved} after skipping empty chunks.")

    except Exception as e:
        print(f"Error during YAML processing for {original_filename}: {type(e).__name__}: {e}")
        raise Exception(f"Failed processing YAML file {original_filename}: {e}")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_log(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """Processes LOG files using line-based chunking to maintain log record integrity."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing LOG file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    chunk_config = get_chunk_size_config(get_settings())
    target_words_per_chunk = chunk_config.get('log', {}).get('value', 1000)  # Word-based chunking for better semantic grouping

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)

    try:
        with open(temp_file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        # Split by lines to maintain log record integrity
        lines = content.splitlines(keepends=True)  # Keep line endings

        if not lines:
            raise Exception(f"LOG file {original_filename} is empty")

        # Chunk by accumulating lines until reaching target word count
        final_chunks = []
        current_chunk_lines = []
        current_chunk_word_count = 0

        for line in lines:
            line_word_count = len(line.split())

            # If adding this line exceeds target AND we already have content
            if current_chunk_word_count + line_word_count > target_words_per_chunk and current_chunk_lines:
                # Finalize current chunk
                final_chunks.append("".join(current_chunk_lines))
                # Start new chunk with current line
                current_chunk_lines = [line]
                current_chunk_word_count = line_word_count
            else:
                # Add line to current chunk
                current_chunk_lines.append(line)
                current_chunk_word_count += line_word_count

        # Add the last remaining chunk if it has content
        if current_chunk_lines:
            final_chunks.append("".join(current_chunk_lines))

        num_chunks = len(final_chunks)
        update_callback(number_of_pages=num_chunks)

        for idx, chunk_content in enumerate(final_chunks, start=1):
            if chunk_content.strip():
                update_callback(
                    current_file_chunk=idx,
                    status=f"Saving chunk {idx}/{num_chunks}..."
                )
                args = {
                    "page_text_content": chunk_content,
                    "page_number": idx,
                    "file_name": original_filename,
                    "user_id": user_id,
                    "document_id": document_id
                }

                if is_public_workspace:
                    args["public_workspace_id"] = public_workspace_id
                elif is_group:
                    args["group_id"] = group_id

                token_usage = save_chunks(**args)
                total_chunks_saved += 1

                # Accumulate embedding tokens
                if token_usage:
                    total_embedding_tokens += token_usage.get('total_tokens', 0)
                    if not embedding_model_name:
                        embedding_model_name = token_usage.get('model_deployment_name')

    except Exception as e:
        raise Exception(f"Failed processing LOG file {original_filename}: {e}")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_xml(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """Processes XML files using the consolidated token-aware XML pipeline."""
    return _process_xml_with_token_usage(
        document_id,
        user_id,
        temp_file_path,
        original_filename,
        enable_enhanced_citations,
        update_callback,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )

def process_yaml(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """Processes YAML files using RecursiveCharacterTextSplitter for structured content."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing YAML file...")
    total_chunks_saved = 0
    # Character-based chunking for YAML structure preservation, capped by embedding context
    chunk_config = get_chunk_size_config(get_settings())
    max_chunk_size_chars = chunk_config.get('yaml', {}).get('value', 4000)

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)

    try:
        # Read YAML content
        try:
            with open(temp_file_path, 'r', encoding='utf-8') as f:
                yaml_content = f.read()
        except Exception as e:
            raise Exception(f"Error reading YAML file {original_filename}: {e}")

        # Use RecursiveCharacterTextSplitter with YAML-aware separators
        # This preserves YAML structure better than simple word splitting
        yaml_splitter = RecursiveCharacterTextSplitter(
            chunk_size=max_chunk_size_chars,
            chunk_overlap=0,
            length_function=len,
            separators=["\n\n", "\n", "- ", " ", ""],  # YAML-friendly separators
            is_separator_regex=False
        )

        # Split the YAML content
        final_chunks = yaml_splitter.split_text(yaml_content)

        initial_chunk_count = len(final_chunks)
        update_callback(number_of_pages=initial_chunk_count)

        for idx, chunk_content in enumerate(final_chunks, start=1):
            # Skip empty chunks
            if not chunk_content or not chunk_content.strip():
                print(f"Skipping empty YAML chunk {idx}/{initial_chunk_count}")
                continue

            update_callback(
                current_file_chunk=idx,
                status=f"Saving chunk {idx}/{initial_chunk_count}..."
            )
            args = {
                "page_text_content": chunk_content,
                "page_number": total_chunks_saved + 1,
                "file_name": original_filename,
                "user_id": user_id,
                "document_id": document_id
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            save_chunks(**args)
            total_chunks_saved += 1

        # Final update with actual chunks saved
        if total_chunks_saved != initial_chunk_count:
            update_callback(number_of_pages=total_chunks_saved)
            print(f"Adjusted final chunk count from {initial_chunk_count} to {total_chunks_saved} after skipping empty chunks.")

    except Exception as e:
        print(f"Error during YAML processing for {original_filename}: {type(e).__name__}: {e}")
        raise Exception(f"Failed processing YAML file {original_filename}: {e}")

    return total_chunks_saved

def process_log(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """Processes LOG files using line-based chunking to maintain log record integrity."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing LOG file...")
    total_chunks_saved = 0
    target_words_per_chunk = 1000  # Word-based chunking for better semantic grouping

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)

    try:
        with open(temp_file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        # Split by lines to maintain log record integrity
        lines = content.splitlines(keepends=True)  # Keep line endings

        if not lines:
            raise Exception(f"LOG file {original_filename} is empty")

        # Chunk by accumulating lines until reaching target word count
        final_chunks = []
        current_chunk_lines = []
        current_chunk_word_count = 0

        for line in lines:
            line_word_count = len(line.split())

            # If adding this line exceeds target AND we already have content
            if current_chunk_word_count + line_word_count > target_words_per_chunk and current_chunk_lines:
                # Finalize current chunk
                final_chunks.append("".join(current_chunk_lines))
                # Start new chunk with current line
                current_chunk_lines = [line]
                current_chunk_word_count = line_word_count
            else:
                # Add line to current chunk
                current_chunk_lines.append(line)
                current_chunk_word_count += line_word_count

        # Add the last remaining chunk if it has content
        if current_chunk_lines:
            final_chunks.append("".join(current_chunk_lines))

        num_chunks = len(final_chunks)
        update_callback(number_of_pages=num_chunks)

        for idx, chunk_content in enumerate(final_chunks, start=1):
            if chunk_content.strip():
                update_callback(
                    current_file_chunk=idx,
                    status=f"Saving chunk {idx}/{num_chunks}..."
                )
                args = {
                    "page_text_content": chunk_content,
                    "page_number": idx,
                    "file_name": original_filename,
                    "user_id": user_id,
                    "document_id": document_id
                }

                if is_public_workspace:
                    args["public_workspace_id"] = public_workspace_id
                elif is_group:
                    args["group_id"] = group_id

                save_chunks(**args)
                total_chunks_saved += 1

    except Exception as e:
        raise Exception(f"Failed processing LOG file {original_filename}: {e}")

    return total_chunks_saved

def process_doc(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """
    Processes legacy .doc files via OLE piece tables and .docm files via docx2txt.
    Note: .docx files still use Document Intelligence for better formatting preservation.
    """
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status=f"Processing {original_filename.split('.')[-1].upper()} file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    settings = get_settings()
    chunk_config = get_chunk_size_config(settings)
    file_ext = os.path.splitext(original_filename)[1].lower().lstrip('.')
    dot_ext = f'.{file_ext}'
    target_words_per_chunk = chunk_config.get(file_ext, {}).get('value', 400)

    office_a11y_meta = None
    office_structural_events = []
    try:
        doc_title, doc_author = extract_word_metadata(temp_file_path, dot_ext)
        doc_authors_list = parse_authors(doc_author)
        office_a11y_meta, office_structural_events = extract_office_accessibility_metadata(
            temp_file_path, dot_ext
        )
        update_fields = {'status': f"Extracted initial metadata for {file_ext.upper()} file"}
        if doc_title or (office_a11y_meta and office_a11y_meta.get('title')):
            update_fields['title'] = doc_title or office_a11y_meta.get('title')
        if doc_authors_list:
            update_fields['authors'] = doc_authors_list
        elif doc_author:
            update_fields['authors'] = [doc_author]
        elif office_a11y_meta and office_a11y_meta.get('authors'):
            update_fields['authors'] = office_a11y_meta.get('authors')
        if office_a11y_meta:
            if office_a11y_meta.get('subject'):
                update_fields['abstract'] = office_a11y_meta['subject']
            if office_a11y_meta.get('keywords'):
                update_fields['keywords'] = office_a11y_meta['keywords']
            if office_a11y_meta.get('language'):
                update_fields['language'] = office_a11y_meta['language']
            update_fields['accessibility_metadata'] = office_a11y_meta
        update_callback(**update_fields)
    except Exception as meta_err:
        log_event(
            f"[DOCUMENT_METADATA] Initial metadata warning in process_doc for {original_filename}: {type(meta_err).__name__}",
            level=logging.WARNING,
            debug_only=True,
        )

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)

    try:
        try:
            text_content = extract_word_text(temp_file_path, dot_ext)
            text_content = strip_appended_word_comments(text_content)
        except Exception as e:
            raise Exception(f"Error extracting text from {original_filename}: {e}")

        if not text_content or not text_content.strip():
            raise Exception(f"No text content extracted from {original_filename}")

        final_chunks_to_save = chunk_word_file_into_pages(
            di_pages=[{"page_number": 1, "content": text_content}],
            chunk_size=target_words_per_chunk,
        )
        if not final_chunks_to_save:
            raise Exception(f"No text content found in {original_filename}")

        capture = current_extraction(document_id)
        comment_blocks, word_comment_count, comment_total_words = _build_word_comment_chunks(
            temp_file_path, dot_ext, update_callback,
        )
        if comment_blocks:
            if capture is not None:
                for comment_block in comment_blocks:
                    capture.add_supplement(comment_block.get("content", ""), kind="comment")
            final_chunks_to_save, merged_comment_count, overflow_comment_blocks = (
                _merge_embedded_images_into_chunks(
                    final_chunks_to_save,
                    comment_blocks,
                    comment_total_words,
                    settings,
                )
            )
            final_chunks_to_save = _append_overflow_image_chunks(
                final_chunks_to_save, overflow_comment_blocks
            )
            _assert_unique_chunk_page_numbers(final_chunks_to_save, document_id)
            update_callback(
                word_comment_count=word_comment_count,
                word_comment_merged=merged_comment_count,
            )

        image_blocks, embedded_image_count, embedded_image_engine, embedded_total_words = (
            _build_office_embedded_image_chunks(temp_file_path, settings, update_callback)
        )
        if image_blocks:
            if capture is not None:
                for image_block in image_blocks:
                    capture.add_supplement(image_block.get("content", ""), kind="figure")
            final_chunks_to_save, merged_image_count, overflow_image_blocks = (
                _merge_embedded_images_into_chunks(
                    final_chunks_to_save,
                    image_blocks,
                    embedded_total_words,
                    settings,
                )
            )
            final_chunks_to_save = _append_overflow_image_chunks(
                final_chunks_to_save, overflow_image_blocks
            )
            _assert_unique_chunk_page_numbers(final_chunks_to_save, document_id)
            update_callback(
                office_embedded_image_count=embedded_image_count,
                office_embedded_image_merged=merged_image_count,
                office_embedded_image_engine=embedded_image_engine,
            )

        if office_a11y_meta and office_structural_events:
            word_a11y_blocks = build_word_chunk_accessibility_items(
                office_a11y_meta, office_structural_events
            )
            if word_a11y_blocks:
                a11y_total_words = (
                    office_a11y_meta.get('total_body_words')
                    or comment_total_words
                    or embedded_total_words
                )
                final_chunks_to_save, _merged_a11y, overflow_a11y = (
                    _merge_embedded_images_into_chunks(
                        final_chunks_to_save,
                        word_a11y_blocks,
                        a11y_total_words,
                        settings,
                    )
                )
                final_chunks_to_save = _append_overflow_image_chunks(
                    final_chunks_to_save, overflow_a11y
                )
                _assert_unique_chunk_page_numbers(final_chunks_to_save, document_id)

        num_chunks = len(final_chunks_to_save)
        update_callback(number_of_pages=num_chunks)

        for idx, chunk_data in enumerate(final_chunks_to_save, start=1):
            chunk_content = str(chunk_data.get("content") or '')
            chunk_page_number = int(chunk_data.get("page_number") or idx)
            if chunk_content.strip():
                update_callback(
                    current_file_chunk=chunk_page_number,
                    status=f"Saving chunk {idx}/{num_chunks}..."
                )
                args = {
                    "page_text_content": chunk_content,
                    "page_number": chunk_page_number,
                    "file_name": original_filename,
                    "user_id": user_id,
                    "document_id": document_id
                }

                if is_public_workspace:
                    args["public_workspace_id"] = public_workspace_id
                elif is_group:
                    args["group_id"] = group_id

                token_usage = save_chunks(**args)
                total_chunks_saved += 1

                if token_usage:
                    total_embedding_tokens += token_usage.get('total_tokens', 0)
                    if not embedding_model_name:
                        embedding_model_name = token_usage.get('model_deployment_name')

    except Exception as e:
        raise Exception(f"Failed processing {original_filename}: {e}")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_msg(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True):
    """Processes Outlook .msg files into searchable plain-text chunks."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing Outlook MSG file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    settings = get_settings()
    chunk_config = get_chunk_size_config(settings)
    target_words_per_chunk = max(1, int(chunk_config.get('msg', {}).get('value', 400)))

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)

    try:
        try:
            text_content = extract_outlook_msg_text(temp_file_path)
        except Exception as e:
            raise Exception(f"Error extracting text from {original_filename}: {e}")

        capture = current_extraction(document_id)
        if capture is not None:
            capture.add_text(text_content, kind="email")
        words = text_content.split()
        if not words:
            raise Exception(f"No text content found in {original_filename}")

        final_chunks = []
        for i in range(0, len(words), target_words_per_chunk):
            chunk_words = words[i:i + target_words_per_chunk]
            chunk_text = " ".join(chunk_words)
            final_chunks.append(chunk_text)

        num_chunks = len(final_chunks)
        update_callback(number_of_pages=num_chunks)

        for idx, chunk_content in enumerate(final_chunks, start=1):
            if chunk_content.strip():
                update_callback(
                    current_file_chunk=idx,
                    status=f"Saving chunk {idx}/{num_chunks}..."
                )
                args = {
                    "page_text_content": chunk_content,
                    "page_number": idx,
                    "file_name": original_filename,
                    "user_id": user_id,
                    "document_id": document_id
                }

                if is_public_workspace:
                    args["public_workspace_id"] = public_workspace_id
                elif is_group:
                    args["group_id"] = group_id

                token_usage = save_chunks(**args)
                total_chunks_saved += 1

                if token_usage:
                    total_embedding_tokens += token_usage.get('total_tokens', 0)
                    if not embedding_model_name:
                        embedding_model_name = token_usage.get('model_deployment_name')

    except Exception as e:
        raise Exception(f"Failed processing Outlook MSG file {original_filename}: {e}")

    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total_chunks_saved > 0:
        _run_final_metadata_extraction(
            document_id,
            user_id,
            total_chunks_saved,
            enable_extract_meta_data,
            update_callback,
            group_id=group_id,
            public_workspace_id=public_workspace_id
        )

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_html(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True):
    """Processes HTML files."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing HTML file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    chunk_config = get_chunk_size_config(get_settings())
    target_chunk_words = chunk_config.get('html', {}).get('value', 1200) # Target size based on requirement
    min_chunk_words = max(1, int(target_chunk_words * 0.5)) # Minimum size based on requirement
    max_chunk_characters = get_embedding_safe_chunk_characters()

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }
        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)

    try:
        # --- CHANGE HERE: Open in binary mode ('rb') ---
        # Let BeautifulSoup handle the decoding based on meta tags or detection
        with open(temp_file_path, 'rb') as f:
            # --- CHANGE HERE: Pass the file object directly to BeautifulSoup ---
            soup = BeautifulSoup(f, 'lxml') # or 'html.parser' if lxml not installed

        # TODO: Advanced Table Handling - (Comment remains valid)
        # ...

        # Now process the soup object as before
        text_content = soup.get_text(separator=" ", strip=True)
        capture = current_extraction(document_id)
        if capture is not None:
            capture.add_text(text_content, kind="html_text")

        # Remainder of the chunking logic stays the same...
        text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=target_chunk_words * 6, # Approximation
            chunk_overlap=target_chunk_words * 0.1 * 6, # 10% overlap approx
            length_function=len,
            is_separator_regex=False,
        )

        initial_chunks = text_splitter.split_text(text_content)

        # Post-processing: Merge small chunks
        final_chunks = []
        buffer_chunk = ""
        for i, chunk in enumerate(initial_chunks):
            current_chunk_text = buffer_chunk + chunk
            current_word_count = estimate_word_count(current_chunk_text)

            if current_word_count >= min_chunk_words or i == len(initial_chunks) - 1:
                if current_chunk_text.strip():
                    final_chunks.append(current_chunk_text)
                buffer_chunk = "" # Reset buffer
            else:
                # Chunk is too small, add to buffer and continue to next chunk
                buffer_chunk = current_chunk_text + " " # Add space between merged chunks

        # Defensive: the splitter above is character-bounded, but merging small chunks can still
        # push one past the embedding context window.
        final_chunks = split_oversized_chunks(final_chunks, max_chunk_characters)

        num_chunks_final = len(final_chunks)
        update_callback(number_of_pages=num_chunks_final) # Use number_of_pages for chunk count

        for idx, chunk_content in enumerate(final_chunks, start=1):
            update_callback(
                current_file_chunk=idx,
                status=f"Saving chunk {idx}/{num_chunks_final}..."
            )
            args = {
                "page_text_content": chunk_content,
                "page_number": idx,
                "file_name": original_filename,
                "user_id": user_id,
                "document_id": document_id
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            token_usage = save_chunks(**args)
            total_chunks_saved += 1

            # Accumulate embedding tokens
            if token_usage:
                total_embedding_tokens += token_usage.get('total_tokens', 0)
                if not embedding_model_name:
                    embedding_model_name = token_usage.get('model_deployment_name')

    except Exception as e:
        # Catch potential BeautifulSoup errors too
        raise Exception(f"Failed processing HTML file {original_filename}: {e}")

    # Extract metadata if enabled and chunks were processed
    settings = get_settings()
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total_chunks_saved > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if public_workspace_id:
                args["public_workspace_id"] = public_workspace_id
            elif group_id:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)

            if document_metadata:
                update_fields = {k: v for k, v in document_metadata.items() if v is not None and v != ""}
                if update_fields:
                    update_fields['status'] = "Final metadata extracted"
                    update_callback(**update_fields)
                else:
                    update_callback(status="Final metadata extraction yielded no new info")
        except Exception as e:
            print(f"Warning: Error extracting final metadata for HTML document {document_id}: {str(e)}")
            update_callback(status=f"Processing complete (metadata extraction warning)")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_md(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True):
    """Processes Markdown files."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing Markdown file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    settings = get_settings()
    chunk_config = get_chunk_size_config(settings)
    target_chunk_words = chunk_config.get('md', {}).get('value', 1200) # Target size based on requirement
    min_chunk_words = max(1, int(target_chunk_words * 0.5)) # Minimum size based on requirement
    max_chunk_characters = get_embedding_safe_chunk_characters(settings)

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_group:
            args["group_id"] = group_id
        elif is_public_workspace:
            args["public_workspace_id"] = public_workspace_id

        upload_to_blob(**args)

    try:
        with open(temp_file_path, 'r', encoding='utf-8') as f:
            md_content = f.read()

        capture = current_extraction(document_id)
        if capture is not None:
            capture.add_text(md_content, kind="markdown")

        headers_to_split_on = [
            ("#", "Header 1"),
            ("##", "Header 2"),
            ("###", "Header 3"),
            ("####", "Header 4"),
            ("#####", "Header 5"),
        ]

        # Use MarkdownHeaderTextSplitter first
        md_splitter = MarkdownHeaderTextSplitter(headers_to_split_on=headers_to_split_on, return_each_line=False)
        md_header_splits = md_splitter.split_text(md_content)

        initial_chunks_content = [doc.page_content for doc in md_header_splits]

        # A header section has no inherent size bound: a heading with no nested subheading yields a
        # section as large as the text under it. Cap each section before merging, otherwise an
        # oversized section is sent to the embedding endpoint whole and fails the entire upload.
        capped_chunks_content = []
        for section_content in initial_chunks_content:
            capped_chunks_content.extend(split_text_by_word_limit(section_content, target_chunk_words))
        initial_chunks_content = capped_chunks_content

        # TODO: Advanced Table/Code Block Handling:
        # - Table header replication requires identifying markdown tables (`|---|`),
        #   detecting splits, and injecting headers.
        # - Code block wrapping requires detecting ``` blocks split across chunks and
        #   adding start/end fences.
        # This requires complex regex or stateful parsing during/after splitting.
        # For now, we focus on the text splitting and minimum size merging.

        # Post-processing: Merge small chunks based on word count
        final_chunks = []
        buffer_chunk = ""
        for i, chunk_text in enumerate(initial_chunks_content):
            current_chunk_text = buffer_chunk + chunk_text # Combine with buffer first
            current_word_count = estimate_word_count(current_chunk_text)

            # Merge if current chunk alone (without buffer) is too small, UNLESS it's the last one
            # Or, more simply, accumulate until the buffer meets the minimum size
            if current_word_count >= min_chunk_words or i == len(initial_chunks_content) - 1:
                 # If the combined chunk meets min size OR it's the last chunk, save it
                if current_chunk_text.strip():
                    final_chunks.append(current_chunk_text)
                buffer_chunk = "" # Reset buffer
            else:
                # Accumulate in buffer if below min size and not the last chunk
                buffer_chunk = current_chunk_text + "\n\n" # Add separator when buffering

        # The merge loop above can still carry a small trailing chunk onto a full one, and word
        # counts cannot predict how badly tables, code fences, or long URLs tokenize. Bound the
        # final list by characters so no chunk can exceed the embedding context window.
        final_chunks = split_oversized_chunks(final_chunks, max_chunk_characters)

        num_chunks_final = len(final_chunks)
        update_callback(number_of_pages=num_chunks_final)

        all_chunks = []
        for chunk_content in final_chunks:
            if not chunk_content or not chunk_content.strip():
                continue
            all_chunks.append({
                "page_text_content": chunk_content,
                "page_number": len(all_chunks) + 1,
                "file_name": original_filename,
            })

        if all_chunks:
            if len(all_chunks) != num_chunks_final:
                num_chunks_final = len(all_chunks)
                update_callback(number_of_pages=num_chunks_final)
            update_callback(
                current_file_chunk=1,
                status=f"Batch saving {num_chunks_final} Markdown chunk(s)..."
            )
            token_usage = save_chunks_batch(
                all_chunks,
                user_id,
                document_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id
            )
            total_chunks_saved = len(all_chunks)

            if token_usage:
                total_embedding_tokens = token_usage.get('total_tokens', 0)
                embedding_model_name = token_usage.get('model_deployment_name')

    except Exception as e:
        raise Exception(f"Failed processing Markdown file {original_filename}: {e}")

    # Extract metadata if enabled and chunks were processed
    settings = get_settings()
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total_chunks_saved > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if public_workspace_id:
                args["public_workspace_id"] = public_workspace_id
            elif group_id:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)

            if document_metadata:
                update_fields = {k: v for k, v in document_metadata.items() if v is not None and v != ""}
                if update_fields:
                    update_fields['status'] = "Final metadata extracted"
                    update_callback(**update_fields)
                else:
                    update_callback(status="Final metadata extraction yielded no new info")
        except Exception as e:
            print(f"Warning: Error extracting final metadata for Markdown document {document_id}: {str(e)}")
            update_callback(status=f"Processing complete (metadata extraction warning)")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_json(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True):
    """Processes JSON files using RecursiveJsonSplitter."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing JSON file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    chunk_config = get_chunk_size_config(get_settings())
    # Reflects character count limit for the splitter
    max_chunk_size_chars = chunk_config.get('json', {}).get('value', 4000)

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_group:
            args["group_id"] = group_id
        elif is_public_workspace:
            args["public_workspace_id"] = public_workspace_id

        upload_to_blob(**args)


    try:
        # Load the JSON data first to ensure it's valid
        try:
            with open(temp_file_path, 'r', encoding='utf-8') as f:
                json_data = json.load(f)
        except json.JSONDecodeError as e:
             raise Exception(f"Invalid JSON structure in {original_filename}: {e}")
        except Exception as e: # Catch other file reading errors
             raise Exception(f"Error reading JSON file {original_filename}: {e}")

        # Initialize the splitter - convert_lists does NOT go here
        json_splitter = RecursiveJsonSplitter(max_chunk_size=max_chunk_size_chars)

        # Perform the splitting using split_json
        # --- CHANGE HERE: Add convert_lists=True to the splitting method call ---
        # This tells the splitter to handle lists by converting them internally during splitting
        final_json_chunks_structured = json_splitter.split_json(
            json_data=json_data,
            convert_lists=True # Use the feature here as per documentation
        )

        # Convert each structured chunk (which are dicts/lists) back into a JSON string for saving
        # Using ensure_ascii=False is safer for preserving original characters if any non-ASCII exist
        final_chunks_text = [json.dumps(chunk, ensure_ascii=False) for chunk in final_json_chunks_structured]

        initial_chunk_count = len(final_chunks_text)
        update_callback(number_of_pages=initial_chunk_count) # Initial estimate

        for idx, chunk_content in enumerate(final_chunks_text, start=1):
            # Skip potentially empty or trivial chunks (e.g., "{}" or "[]" or just "")
            # Stripping allows checking for empty strings potentially generated
            if not chunk_content or chunk_content == '""' or chunk_content == '{}' or chunk_content == '[]' or not chunk_content.strip('{}[]" '):
                print(f"Skipping empty or trivial JSON chunk {idx}/{initial_chunk_count}")
                continue # Skip saving this chunk

            update_callback(
                current_file_chunk=idx, # Use original index for progress display
                # Keep number_of_pages as initial estimate during saving loop
                status=f"Saving chunk {idx}/{initial_chunk_count}..."
            )
            args = {
                "page_text_content": chunk_content,
                "page_number": total_chunks_saved + 1,
                "file_name": original_filename,
                "user_id": user_id,
                "document_id": document_id
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            token_usage = save_chunks(**args)
            total_chunks_saved += 1 # Increment only when a chunk is actually saved

            # Accumulate embedding tokens
            if token_usage:
                total_embedding_tokens += token_usage.get('total_tokens', 0)
                if not embedding_model_name:
                    embedding_model_name = token_usage.get('model_deployment_name')

        # Final update with the actual number of chunks saved
        if total_chunks_saved != initial_chunk_count:
            update_callback(number_of_pages=total_chunks_saved)
            print(f"Adjusted final chunk count from {initial_chunk_count} to {total_chunks_saved} after skipping empty chunks.")


    except Exception as e:
        # Catch errors during loading, splitting, or saving
        # Avoid catching the specific JSONDecodeError again if already handled
        if not isinstance(e, json.JSONDecodeError):
             print(f"Error during JSON processing for {original_filename}: {type(e).__name__}: {e}")
        # Re-raise wrapped exception for the main handler
        raise Exception(f"Failed processing JSON file {original_filename}: {e}")

    # Extract metadata if enabled and chunks were processed
    settings = get_settings()
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total_chunks_saved > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if public_workspace_id:
                args["public_workspace_id"] = public_workspace_id
            elif group_id:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)

            if document_metadata:
                update_fields = {k: v for k, v in document_metadata.items() if v is not None and v != ""}
                if update_fields:
                    update_fields['status'] = "Final metadata extracted"
                    update_callback(**update_fields)
                else:
                    update_callback(status="Final metadata extraction yielded no new info")
        except Exception as e:
            print(f"Warning: Error extracting final metadata for JSON document {document_id}: {str(e)}")
            update_callback(status=f"Processing complete (metadata extraction warning)")

    # Return the count of chunks actually saved
    return total_chunks_saved, total_embedding_tokens, embedding_model_name


def process_geojson(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True):
    """
    Processes GeoJSON (RFC 7946) files.

    The file is validated as a FeatureCollection, Feature or Geometry, then indexed as a file
    summary (geometry types, feature count, bounding box) followed by per-feature records with
    properties and coordinates. With Enhanced Citations the original file is stored unchanged,
    so map tools can read the full geometry. Uses the JSON chunk size setting.
    """
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Validating GeoJSON file...")
    try:
        geojson_data = load_geojson_file(temp_file_path)
    except GeoJsonValidationError as e:
        raise Exception(f"{original_filename} is not valid GeoJSON: {e}")
    except (OSError, UnicodeDecodeError) as e:
        raise Exception(f"Error reading GeoJSON file {original_filename}: {e}")

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_group:
            args["group_id"] = group_id
        elif is_public_workspace:
            args["public_workspace_id"] = public_workspace_id

        upload_to_blob(**args)

    update_callback(status="Processing GeoJSON file...")
    chunk_config = get_chunk_size_config(get_settings())
    max_chunk_size_chars = chunk_config.get('json', {}).get('value', 4000)
    chunks = build_geojson_chunks(geojson_data, original_filename, max_chunk_size_chars)
    summary = summarize_geojson(geojson_data)
    log_event(
        "[GeoJSON] Built index chunks",
        extra={
            "document_id": document_id,
            "root_type": summary["root_type"],
            "feature_count": summary["feature_count"],
            "geometry_type_counts": summary["geometry_type_counts"],
            "vertex_count": summary["vertex_count"],
            "chunk_count": len(chunks),
        },
        level=logging.INFO,
    )

    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    update_callback(number_of_pages=len(chunks))

    for idx, chunk_content in enumerate(chunks, start=1):
        update_callback(
            current_file_chunk=idx,
            status=f"Saving chunk {idx}/{len(chunks)}..."
        )
        args = {
            "page_text_content": chunk_content,
            "page_number": idx,
            "file_name": original_filename,
            "user_id": user_id,
            "document_id": document_id
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        token_usage = save_chunks(**args)
        total_chunks_saved += 1

        if token_usage:
            total_embedding_tokens += token_usage.get('total_tokens', 0)
            if not embedding_model_name:
                embedding_model_name = token_usage.get('model_deployment_name')

    settings = get_settings()
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total_chunks_saved > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if public_workspace_id:
                args["public_workspace_id"] = public_workspace_id
            elif group_id:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)

            if document_metadata:
                update_fields = {k: v for k, v in document_metadata.items() if v is not None and v != ""}
                if update_fields:
                    update_fields['status'] = "Final metadata extracted"
                    update_callback(**update_fields)
                else:
                    update_callback(status="Final metadata extraction yielded no new info")
        except Exception as e:
            log_event(
                f"[GeoJSON] Final metadata extraction failed: {e}",
                extra={"document_id": document_id},
                level=logging.WARNING,
            )
            update_callback(status="Processing complete (metadata extraction warning)")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

TABULAR_SCHEMA_SUMMARY_MAX_SHEETS = 8
TABULAR_SCHEMA_SUMMARY_MAX_COLUMNS = 12
TABULAR_SCHEMA_SUMMARY_MAX_PREVIEW_ROWS = 3
TABULAR_SCHEMA_SUMMARY_MAX_CELL_CHARS = 60


def _compact_tabular_schema_value(value, max_chars=TABULAR_SCHEMA_SUMMARY_MAX_CELL_CHARS):
    text = "" if value is None else str(value)
    text = " ".join(text.split())

    if len(text) <= max_chars:
        return text

    return f"{text[:max_chars - 3]}..."


def _compact_tabular_columns(columns, max_columns=TABULAR_SCHEMA_SUMMARY_MAX_COLUMNS):
    normalized_columns = [
        _compact_tabular_schema_value(column, max_chars=80) or "(blank)"
        for column in columns
    ]
    visible_columns = normalized_columns[:max_columns]
    omitted_count = max(len(normalized_columns) - max_columns, 0)

    if omitted_count:
        visible_columns.append(f"... +{omitted_count} more columns")

    return visible_columns


def _build_compact_tabular_preview(df_preview):
    if df_preview is None or df_preview.empty:
        return "[No preview rows available]"

    preview_df = df_preview.iloc[
        :TABULAR_SCHEMA_SUMMARY_MAX_PREVIEW_ROWS,
        :TABULAR_SCHEMA_SUMMARY_MAX_COLUMNS,
    ].copy()
    preview_df.columns = [
        _compact_tabular_schema_value(column, max_chars=80) or "(blank)"
        for column in preview_df.columns
    ]

    for column in preview_df.columns:
        preview_df[column] = preview_df[column].map(
            _compact_tabular_schema_value
        )

    panalysis_text = preview_df.to_string(index=False)
    omitted_column_count = max(len(df_preview.columns) - TABULAR_SCHEMA_SUMMARY_MAX_COLUMNS, 0)
    if omitted_column_count:
        panalysis_text += (
            f"\n[Preview truncated to the first {TABULAR_SCHEMA_SUMMARY_MAX_COLUMNS} columns; "
            f"{omitted_column_count} additional columns omitted.]"
        )

    return panalysis_text


def _build_minimal_tabular_summary(temp_file_path, original_filename, file_ext):
    plugin_note = "This file is stored in blob storage for detailed analysis via the Tabular Processing plugin."

    if file_ext == '.csv':
        column_summary = "Column discovery unavailable"
        try:
            header_df = read_tabular_csv(temp_file_path, keep_default_na=False, dtype=str, nrows=0)
            compact_columns = _compact_tabular_columns(header_df.columns.tolist())
            if compact_columns:
                column_summary = ", ".join(compact_columns)
        except Exception:
            pass  # Keep the default column summary.

        return (
            f"Tabular data file: {original_filename}\n"
            f"Columns: {column_summary}\n"
            f"{plugin_note}"
        )

    if file_ext in ('.xlsx', '.xls', '.xlsm'):
        sheet_summary = "Sheet discovery unavailable"
        try:
            engine = 'openpyxl' if file_ext in ('.xlsx', '.xlsm') else 'xlrd'
            excel_file = pandas.ExcelFile(temp_file_path, engine=engine)
            visible_sheets = [
                _compact_tabular_schema_value(sheet_name, max_chars=80)
                for sheet_name in excel_file.sheet_names[:TABULAR_SCHEMA_SUMMARY_MAX_SHEETS]
            ]
            omitted_sheet_count = max(len(excel_file.sheet_names) - TABULAR_SCHEMA_SUMMARY_MAX_SHEETS, 0)

            if visible_sheets:
                sheet_summary = ", ".join(visible_sheets)
                if omitted_sheet_count:
                    sheet_summary += f", ... +{omitted_sheet_count} more sheets"
        except Exception:
            pass  # The sheet summary is optional; keep the default.

        return (
            f"Tabular workbook: {original_filename}\n"
            f"Sheets: {sheet_summary}\n"
            f"{plugin_note}"
        )

    return (
        f"Tabular file: {original_filename}\n"
        f"{plugin_note}"
    )


def _build_tabular_schema_summary(temp_file_path, original_filename, file_ext):
    plugin_note = "This file is available for detailed analysis via the Tabular Processing plugin."

    if file_ext == '.csv':
        df_preview = read_tabular_csv(
            temp_file_path,
            keep_default_na=False,
            dtype=str,
            nrows=TABULAR_SCHEMA_SUMMARY_MAX_PREVIEW_ROWS,
        )
        compact_columns = _compact_tabular_columns(df_preview.columns.tolist())
        preview_rows = _build_compact_tabular_preview(df_preview)

        return (
            f"Tabular data file: {original_filename}\n"
            f"Columns ({len(df_preview.columns)}): {', '.join(compact_columns) if compact_columns else 'None'}\n"
            f"Preview (first {min(len(df_preview), TABULAR_SCHEMA_SUMMARY_MAX_PREVIEW_ROWS)} rows):\n{preview_rows}\n\n"
            f"{plugin_note}"
        )

    if file_ext in ('.xlsx', '.xls', '.xlsm'):
        with ExcelWorkbookReader(temp_file_path, extension=file_ext) as reader:
            manifest = reader.build_manifest()
            sheets = manifest["sheets"][:TABULAR_SCHEMA_SUMMARY_MAX_SHEETS]
            tables = [table for sheet in sheets for table in sheet["tables"]][:20]
            previews = reader.read_table_previews(tables, TABULAR_SCHEMA_SUMMARY_MAX_PREVIEW_ROWS)
            workbook_sections = []
            for table in tables:
                columns = [column["name"] for column in table["columns"]]
                df_preview = pandas.DataFrame(
                    [record["values"] for record in previews[table["id"]]], columns=columns,
                )
                compact_columns = _compact_tabular_columns(columns)
                preview_rows = _build_compact_tabular_preview(df_preview)
                workbook_sections.append(
                    f"Sheet: {_compact_tabular_schema_value(table['sheet'], max_chars=80)}\n"
                    f"Table: {_compact_tabular_schema_value(table['name'], max_chars=100)}; "
                    f"table_id={table['id']}; range={table['range']}; "
                    f"header_row={table['header_row']}; header_status={table['header_status']}\n"
                    f"Columns ({len(columns)}): {', '.join(compact_columns) if compact_columns else 'None'}\n"
                    f"Preview (first {len(df_preview)} data rows; not the complete dataset):\n{preview_rows}"
                )
            sheet_summary = ", ".join(
                _compact_tabular_schema_value(sheet["name"], max_chars=80) for sheet in sheets
            )
            omitted = manifest["table_count"] - len(tables)
            return (
                f"Tabular workbook: {original_filename}\n"
                f"Sheets ({manifest['sheet_count']}): {sheet_summary or 'None'}\n"
                f"Tables ({manifest['table_count']}): independent table/range headers; never assume one header per sheet.\n\n"
                + "\n\n".join(workbook_sections)
                + (f"\n\nAdditional tables not shown in this bounded schema preview: {omitted}." if omitted else "")
                + f"\n\n{plugin_note}"
            )

    raise ValueError(f"Unsupported tabular file type: {file_ext}")


def process_single_tabular_sheet(df, document_id, user_id, file_name, update_callback, group_id=None, public_workspace_id=None, page_number_offset=0):
    """Chunks a pandas DataFrame from a CSV or Excel sheet."""

    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    chunk_config = get_chunk_size_config(get_settings())
    _, ext = os.path.splitext(file_name.lower())
    config_key = 'csv' if ext == '.csv' else 'excel'
    target_chunk_size_chars = chunk_config.get(config_key, {}).get('value', 800) # Requirement: "800 size chunk" (assuming characters)

    if df.empty:
        print(f"Skipping empty sheet/file: {file_name}")
        return 0

    # Get header
    header = df.columns.tolist()
    header_string = ",".join(map(str, header)) + "\n" # CSV representation of header

    # Prepare rows as strings (e.g., CSV format)
    rows_as_strings = []
    for _, row in df.iterrows():
        # Convert row to string, handling potential NaNs and types
        row_string = ",".join(map(lambda x: str(x) if pandas.notna(x) else "", row.tolist())) + "\n"
        rows_as_strings.append(row_string)

    # Chunk rows based on character count
    final_chunks_content = []
    current_chunk_rows = []
    current_chunk_char_count = 0

    for row_str in rows_as_strings:
        row_len = len(row_str)
        # If adding the current row exceeds the limit AND the chunk already has content
        if current_chunk_char_count + row_len > target_chunk_size_chars and current_chunk_rows:
            # Finalize the current chunk
            final_chunks_content.append("".join(current_chunk_rows))
            # Start a new chunk with the current row
            current_chunk_rows = [row_str]
            current_chunk_char_count = row_len
        else:
            # Add row to the current chunk
            current_chunk_rows.append(row_str)
            current_chunk_char_count += row_len

    # Add the last remaining chunk if it has content
    if current_chunk_rows:
        final_chunks_content.append("".join(current_chunk_rows))

    num_chunks_final = len(final_chunks_content)
    # Keep workbook segment numbering continuous across sheets and native evidence.
    update_callback(number_of_pages=page_number_offset + num_chunks_final)

    # Save chunks, prepending the header to each — use batch processing for speed
    all_chunks = []
    for idx, chunk_rows_content in enumerate(final_chunks_content, start=1):
        chunk_with_header = header_string + chunk_rows_content
        all_chunks.append({
            "page_text_content": chunk_with_header,
            "page_number": page_number_offset + idx,
            "file_name": file_name
        })

    if all_chunks:
        update_callback(
            current_file_chunk=1,
            status=f"Batch processing {num_chunks_final} chunks from {file_name}..."
        )

        batch_token_usage = save_chunks_batch(
            all_chunks, user_id, document_id,
            group_id=group_id, public_workspace_id=public_workspace_id
        )
        total_chunks_saved = len(all_chunks)
        if batch_token_usage:
            total_embedding_tokens = batch_token_usage.get('total_tokens', 0)
            embedding_model_name = batch_token_usage.get('model_deployment_name')

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def _enrich_excel_image_inventory(file_path, settings, update_callback, metadata, evidence, record_sink):
    if not settings.get("enable_office_embedded_image_analysis", True):
        metadata["image_analysis_summary"] = {"status": "disabled", "analyzed": 0}
        return
    blocks, count, engine, _ = _build_office_embedded_image_chunks(
        file_path, settings, update_callback, native_media_metadata=metadata.get("image_locations") or {},
    )
    metadata["image_analysis_summary"] = {
        "status": "generated" if count else "none_analyzed", "analyzed": count, "engine": engine,
        "limitation": "Missing analysis is not proof of absent images; configured size/format/count limits still apply.",
    }
    remaining = max(0, 1000000 - sum(len(item["content"]) for item in evidence))
    for block in blocks:
        record = {
            "type": "image_analysis", "sheet": block.get("sheet_name") or "(workbook)",
            "cell": block.get("cell"), "object_id": block.get("object_id"),
            "media_part": block.get("media_part"), "placements": block.get("placements") or [],
            "text": block["content"], "analysis_engine": engine,
            "source_kind": "configured_image_analysis_not_saved_alt_text",
        }
        record_sink("image_analyses", record)
        content = f"### Excel native inspection\n{block['content']}"
        if len(content) <= remaining:
            evidence.append({
                "content": content, "sheet_name": record["sheet"], "kind": "image_analyses",
                "location": record.get("cell") or record.get("object_id") or "",
            })
            remaining -= len(content)
        else:
            metadata["coverage_notes"].append("Image-analysis search previews reached their budget; complete generated records remain in the native inventory.")


def _extract_excel_native_inventory(document_id, user_id, temp_file_path, file_ext, group_id=None, public_workspace_id=None, update_callback=None):
    """Keep full native records in revision-private storage, not the parent preview."""
    capture = current_extraction(document_id)
    settings = get_settings()

    def enrich(metadata, evidence, sink):
        _enrich_excel_image_inventory(temp_file_path, settings, update_callback, metadata, evidence, sink)

    if capture is not None:
        if capture.artifact_storage is None:
            raise ScreeningError(code="screening_configuration_required")
        return persist_excel_inventory(
            temp_file_path, file_ext, subject=capture.subject,
            storage=capture.artifact_storage, capture=capture,
            enrich=enrich,
        )
    document = get_document_record(
        user_id, document_id, group_id=group_id, public_workspace_id=public_workspace_id,
    )
    if document is None:
        raise LookupError("Document not found or access denied.")
    client = CLIENTS.get("storage_account_office_docs_client")
    if client is None:
        metadata, evidence = extract_office_accessibility_metadata(temp_file_path, file_ext)
        metadata["inventory_storage"] = {"status": "unavailable", "reason": "native_storage_not_configured"}
        log_event(
            "[DOCUMENT_METADATA] Full Excel inventory storage is not configured.",
            level=logging.WARNING, extra={"document_id": document_id},
        )
        return metadata, evidence, None
    return persist_excel_inventory(
        temp_file_path, file_ext, subject=subject_from_document(document),
        storage=ScreeningStorage(client=client, container_name=storage_account_content_screening_container_name),
        enrich=enrich,
    )


def process_tabular(document_id, user_id, temp_file_path, original_filename, file_ext, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True):
    """Processes CSV, XLSX, or XLS files using pandas."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status=f"Processing Tabular file ({file_ext})...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None

    native_chunks = []
    if file_ext in ('.xlsx', '.xlsm', '.xls'):
        native_metadata, native_evidence, inventory_reference = _extract_excel_native_inventory(
            document_id, user_id, temp_file_path, file_ext,
            group_id=group_id, public_workspace_id=public_workspace_id,
            update_callback=update_callback,
        )
        native_fields = {'accessibility_metadata': native_metadata}
        if inventory_reference is not None:
            native_fields[EXCEL_INVENTORY_FIELD] = inventory_reference
        for field in ('title', 'authors', 'keywords', 'language'):
            if native_metadata.get(field):
                native_fields[field] = native_metadata[field]
        if native_metadata.get('subject'):
            native_fields['abstract'] = native_metadata['subject']
        native_fields['excel_comment_count'] = native_metadata.get('observed_counts', {}).get('comments', 0)
        update_callback(**native_fields)
        native_chunks = build_excel_evidence_chunks(
            native_evidence, original_filename,
            get_embedding_safe_chunk_characters(get_settings()),
        )

    # Upload the original file once if enhanced citations are enabled
    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }
        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)
        update_callback(enhanced_citations=True, status=f"Enhanced citations enabled for {file_ext}")

    # When enhanced citations is on, index a single schema summary chunk
    # instead of row-by-row chunking. The tabular processing plugin handles analysis.
    if enable_enhanced_citations:
        save_args = {
            "page_number": 1,
            "file_name": original_filename,
            "user_id": user_id,
            "document_id": document_id,
        }
        if is_public_workspace:
            save_args["public_workspace_id"] = public_workspace_id
        elif is_group:
            save_args["group_id"] = group_id

        try:
            schema_summary = _build_tabular_schema_summary(
                temp_file_path,
                original_filename,
                file_ext,
            )
            update_callback(number_of_pages=1, status=f"Indexing schema summary for {original_filename}...")
        except Exception as schema_error:
            log_event(
                f"[PROCESS_TABULAR] Error building bounded schema summary for {original_filename}; using compact fallback summary: {schema_error}",
                level=logging.WARNING,
            )
            schema_summary = _build_minimal_tabular_summary(
                temp_file_path,
                original_filename,
                file_ext,
            )
            update_callback(number_of_pages=1, status=f"Indexing compact schema summary for {original_filename}...")

        try:
            save_args["page_text_content"] = schema_summary
            token_usage = save_chunks(**save_args)
        except Exception as schema_index_error:
            minimal_summary = _build_minimal_tabular_summary(
                temp_file_path,
                original_filename,
                file_ext,
            )

            if minimal_summary == schema_summary:
                raise Exception(
                    f"Failed indexing enhanced tabular schema summary for {original_filename}: {schema_index_error}"
                ) from schema_index_error

            log_event(
                f"[PROCESS_TABULAR] Retrying compact schema summary for {original_filename} after schema summary indexing error: {schema_index_error}",
                level=logging.WARNING,
            )
            update_callback(number_of_pages=1, status=f"Retrying compact schema summary for {original_filename}...")

            try:
                save_args["page_text_content"] = minimal_summary
                token_usage = save_chunks(**save_args)
            except Exception as minimal_summary_error:
                raise Exception(
                    f"Failed indexing enhanced tabular summary for {original_filename}: {minimal_summary_error}"
                ) from minimal_summary_error

        total_chunks_saved = 1
        if token_usage:
            total_embedding_tokens = token_usage.get('total_tokens', 0)
            embedding_model_name = token_usage.get('model_deployment_name')

    # Only do row-by-row chunking when enhanced citations is disabled.
    if total_chunks_saved == 0 and not enable_enhanced_citations:
        try:
            if file_ext == '.csv':
                df = read_tabular_csv(
                    temp_file_path,
                    keep_default_na=False,
                    dtype=str
                )
                args = {
                    "df": df,
                    "document_id": document_id,
                    "user_id": user_id,
                    "file_name": original_filename,
                    "update_callback": update_callback
                }

                if is_public_workspace:
                    args["public_workspace_id"] = public_workspace_id
                elif is_group:
                    args["group_id"] = group_id

                result = process_single_tabular_sheet(**args)
                if isinstance(result, tuple) and len(result) == 3:
                    chunks, tokens, model = result
                    total_chunks_saved = chunks
                    total_embedding_tokens += tokens
                    if not embedding_model_name:
                        embedding_model_name = model
                else:
                    total_chunks_saved = result

            elif file_ext in ('.xlsx', '.xls', '.xlsm'):
                excel_file = pandas.ExcelFile(
                    temp_file_path,
                    engine='openpyxl' if file_ext in ('.xlsx', '.xlsm') else 'xlrd'
                )
                sheet_names = excel_file.sheet_names
                base_name, ext = os.path.splitext(original_filename)

                accumulated_total_chunks = 0
                for sheet_name in sheet_names:
                    update_callback(status=f"Processing sheet '{sheet_name}'...")
                    df = excel_file.parse(sheet_name, keep_default_na=False, dtype=str)
                    effective_filename = f"{base_name}-{sheet_name}{ext}" if len(sheet_names) > 1 else original_filename

                    args = {
                        "df": df,
                        "document_id": document_id,
                        "user_id": user_id,
                        "file_name": effective_filename,
                        "update_callback": update_callback,
                        "page_number_offset": accumulated_total_chunks,
                    }

                    if is_public_workspace:
                        args["public_workspace_id"] = public_workspace_id
                    elif is_group:
                        args["group_id"] = group_id

                    result = process_single_tabular_sheet(**args)
                    if isinstance(result, tuple) and len(result) == 3:
                        chunks, tokens, model = result
                        accumulated_total_chunks += chunks
                        total_embedding_tokens += tokens
                        if not embedding_model_name:
                            embedding_model_name = model
                    else:
                        accumulated_total_chunks += result

                total_chunks_saved = accumulated_total_chunks

        except pandas.errors.EmptyDataError:
            log_event(f"[PROCESS_TABULAR] Warning: Tabular file or sheet is empty: {original_filename}", level=logging.WARNING)
            update_callback(status=f"Warning: File/sheet is empty - {original_filename}", number_of_pages=0)
        except Exception as e:
            raise Exception(f"Failed processing Tabular file {original_filename}: {e}")

    if native_chunks:
        scope = {}
        if is_public_workspace:
            scope['public_workspace_id'] = public_workspace_id
        elif is_group:
            scope['group_id'] = group_id
        for text in native_chunks:
            token_usage = save_chunks(
                page_text_content=text,
                page_number=total_chunks_saved + 1,
                file_name=original_filename,
                user_id=user_id,
                document_id=document_id,
                **scope,
            )
            total_chunks_saved += 1
            if token_usage:
                total_embedding_tokens += token_usage.get('total_tokens', 0)
                embedding_model_name = embedding_model_name or token_usage.get('model_deployment_name')
        update_callback(
            number_of_pages=total_chunks_saved,
            num_chunks=total_chunks_saved,
            status="Indexed Excel native inspection evidence",
        )

    settings = get_settings()
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total_chunks_saved > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if public_workspace_id:
                args["public_workspace_id"] = public_workspace_id
            elif group_id:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)

            if document_metadata:
                update_fields = {k: v for k, v in document_metadata.items() if v is not None and v != ""}
                if update_fields:
                    update_fields['status'] = "Final metadata extracted"
                    update_callback(**update_fields)
                else:
                    update_callback(status="Final metadata extraction yielded no new info")
        except Exception as e:
            print(f"Warning: Error extracting final metadata for Tabular document {document_id}: {str(e)}")
            update_callback(status=f"Processing complete (metadata extraction warning)")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_onenote(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True):
    """Index current OneNote typed text without losing page and section context."""
    scope = {}
    if public_workspace_id is not None:
        scope["public_workspace_id"] = public_workspace_id
    elif group_id is not None:
        scope["group_id"] = group_id

    try:
        settings = get_settings()
        max_file_size_bytes = int(settings.get("max_file_size_mb", 16) * 1024 * 1024)
        chunk_config = get_chunk_size_config(settings)
        target_words = chunk_config["txt"]["value"]
        max_characters = get_embedding_safe_chunk_characters(settings)
        update_callback(status="Extracting OneNote typed text and tables...")
        extraction = extract_onenote(
            temp_file_path, max_file_size_bytes, original_filename=original_filename
        )

        chunks = []
        ancestors = []
        previous_section = None
        for source_page_number, page in enumerate(extraction.pages, start=1):
            if previous_section != page.section_path:
                ancestors = []
                previous_section = page.section_path
            while ancestors and ancestors[-1][0] >= page.level:
                ancestors.pop()
            page_title = " ".join(page.title.split()) or "(untitled page)"
            page_titles = [title for _, title in ancestors] + [page_title]
            ancestors.append((page.level, page_title))
            if not page.text.strip():
                continue

            section_label = " / ".join(" ".join(part.split()) for part in page.section_path)
            page_label = " / ".join(page_titles)
            header = (
                f"Section: {section_label}\n"
                f"Page: {page_label}\n"
                f"Source page: {source_page_number}\n\n"
            )
            available_words = target_words - count_words(header)
            available_characters = max_characters - len(header)
            if available_words < 1 or available_characters < 1:
                raise OneNoteExtractionError("limit_exceeded")
            pieces = split_text_by_word_limit(page.text, available_words)
            pieces = split_oversized_chunks(pieces, available_characters)
            for piece in pieces:
                if not piece.strip():
                    continue
                content = f"{header}{piece}"
                if (
                    len(chunks) >= ONENOTE_MAX_CHUNKS
                    or len(content) > max_characters
                    or count_words(content) > target_words
                ):
                    raise OneNoteExtractionError("limit_exceeded")
                chunks.append({
                    "page_text_content": content,
                    "page_number": len(chunks) + 1,
                    "file_name": original_filename,
                })
        if not chunks:
            raise OneNoteExtractionError("no_text")

        # Validate the complete notebook and every chunk before any searchable writes.
        update_callback(
            number_of_pages=len(chunks),
            onenote_source_page_count=len(extraction.pages),
            onenote_section_count=extraction.sections,
            onenote_excluded_content=extraction.excluded_content,
            status="Indexing OneNote typed text; images, handwriting, and attachments excluded",
        )
        if enable_enhanced_citations:
            upload_to_blob(
                temp_file_path=temp_file_path,
                user_id=user_id,
                document_id=document_id,
                blob_filename=original_filename,
                update_callback=update_callback,
                **scope,
            )

        total_chunks_saved = 0
        total_embedding_tokens = 0
        embedding_model_name = None
        for start in range(0, len(chunks), 32):
            batch = chunks[start:start + 32]
            update_callback(
                current_file_chunk=start + 1,
                status=f"Indexing OneNote chunks {start + 1}-{start + len(batch)}/{len(chunks)}...",
            )
            token_usage = save_chunks_batch(batch, user_id, document_id, **scope)
            total_chunks_saved += len(batch)
            if token_usage:
                total_embedding_tokens += token_usage.get("total_tokens", 0)
                if not embedding_model_name:
                    embedding_model_name = token_usage.get("model_deployment_name")
            update_callback(num_chunks=total_chunks_saved, current_file_chunk=total_chunks_saved)

        if auto_extract_metadata:
            _run_final_metadata_extraction(
                document_id,
                user_id,
                total_chunks_saved,
                settings.get("enable_extract_meta_data", False),
                update_callback,
                **scope,
            )
        log_event(
            "[ONENOTE_INGESTION] Indexed OneNote typed content.",
            extra={
                "document_id": document_id,
                "sections": extraction.sections,
                "source_pages": len(extraction.pages),
                "chunks": total_chunks_saved,
                "excluded_content": extraction.excluded_content,
            },
            debug_only=True,
        )
        return total_chunks_saved, total_embedding_tokens, embedding_model_name
    except OneNoteExtractionError as exc:
        log_event(
            "[ONENOTE_INGESTION] OneNote processing could not be completed.",
            extra={"document_id": document_id, "error_code": exc.code},
            level=logging.WARNING,
        )
        raise
    except Exception as exc:
        log_event(
            "[ONENOTE_INGESTION] OneNote indexing failed.",
            extra={"document_id": document_id, "error_type": type(exc).__name__},
            level=logging.ERROR,
        )
        raise OneNoteExtractionError("indexing_failed") from exc


def process_visio(document_id, user_id, temp_file_path, original_filename, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True):
    """Processes Visio VSDX files as one searchable chunk per page."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    update_callback(status="Processing Visio file...")
    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None

    if enable_enhanced_citations:
        args = {
            "temp_file_path": temp_file_path,
            "user_id": user_id,
            "document_id": document_id,
            "blob_filename": original_filename,
            "update_callback": update_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        upload_to_blob(**args)
        update_callback(enhanced_citations=True, status="Enhanced citations enabled for Visio file")

    try:
        pages = parse_vsdx_pages(temp_file_path)
    except Exception as parse_error:
        raise Exception(f"Failed parsing Visio file {original_filename}: {parse_error}") from parse_error

    if not pages:
        update_callback(number_of_pages=0, status="Processing complete - no Visio pages found")
        return total_chunks_saved, total_embedding_tokens, embedding_model_name

    all_chunks = []
    for page in pages:
        all_chunks.append({
            "page_text_content": build_visio_page_markdown(original_filename, page),
            "page_number": page.get("page_number") or len(all_chunks) + 1,
            "file_name": original_filename,
        })

    update_callback(
        number_of_pages=len(all_chunks),
        current_file_chunk=1,
        status=f"Indexing {len(all_chunks)} Visio page(s)..."
    )

    batch_token_usage = save_chunks_batch(
        all_chunks,
        user_id,
        document_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id
    )
    total_chunks_saved = len(all_chunks)
    if batch_token_usage:
        total_embedding_tokens = batch_token_usage.get('total_tokens', 0)
        embedding_model_name = batch_token_usage.get('model_deployment_name')

    settings = get_settings()
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total_chunks_saved > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if public_workspace_id:
                args["public_workspace_id"] = public_workspace_id
            elif group_id:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)
            if document_metadata:
                update_fields = {key: value for key, value in document_metadata.items() if value is not None and value != ""}
                if update_fields:
                    update_fields['status'] = "Final metadata extracted"
                    update_callback(**update_fields)
                else:
                    update_callback(status="Final metadata extraction yielded no new info")
        except Exception as metadata_error:
            log_event(
                f"[PROCESS_VISIO] Error extracting final metadata for Visio document {document_id}: {metadata_error}",
                level=logging.WARNING,
            )
            update_callback(status="Processing complete (metadata extraction warning)")

    return total_chunks_saved, total_embedding_tokens, embedding_model_name

def process_office_template(document_id, user_id, temp_file_path, original_filename, file_ext, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None):
    """Retain validated native templates even when there is no narrative to index."""
    with open(temp_file_path, "rb") as source:
        pages, supplemental, structure = native_template_pages(source.read(), file_ext)
    capture = current_extraction(document_id)
    if capture is not None:
        capture.add_text(
            json.dumps(structure, sort_keys=True), kind="metadata",
        )
        # The structure is a screening-only unit and must never become synthetic RAG text.
        capture.units[-1] = ContentUnit(
            "office-template-structure", json.dumps(structure, sort_keys=True),
            {"kind": "metadata", "field": "office_template_structure"},
        )
        capture.add_pages(pages, kind="slide" if file_ext == ".potx" else "page")
        for position, text in enumerate(supplemental, start=1):
            capture.add_supplement(text, kind="metadata")
            capture.supplemental_units[-1] = ContentUnit(
                f"office-template-package-{position}", text,
                {"kind": "metadata", "field": "office_template_package_text"},
            )
    upload_to_blob(
        temp_file_path, user_id, document_id, original_filename, update_callback,
        group_id=group_id, public_workspace_id=public_workspace_id,
        mark_enhanced_citations=enable_enhanced_citations,
    )
    chunks = [page for page in pages if page["content"].strip()]
    settings = get_settings()
    template_a11y_meta, template_structural_details = extract_office_accessibility_metadata(
        temp_file_path, file_ext,
    )
    if file_ext == ".dotx":
        chunk_config = get_chunk_size_config(settings)
        chunks = chunk_word_file_into_pages(
            di_pages=chunks, chunk_size=chunk_config.get("docx", {}).get("value", WORD_CHUNK_SIZE),
        )
        comment_blocks, _comment_count, comment_total_words = _build_word_comment_chunks(
            temp_file_path, file_ext, update_callback,
        )
        if comment_blocks:
            chunks, _merged_comments, comment_overflow = _merge_embedded_images_into_chunks(
                chunks, comment_blocks, comment_total_words, settings,
            )
            chunks = _append_overflow_image_chunks(chunks, comment_overflow)
            _assert_unique_chunk_page_numbers(chunks, document_id)
        if template_a11y_meta and template_structural_details:
            dotx_a11y_blocks = build_word_chunk_accessibility_items(
                template_a11y_meta, template_structural_details,
            )
            if dotx_a11y_blocks:
                chunks, _merged_a11y, a11y_overflow = _merge_embedded_images_into_chunks(
                    chunks,
                    dotx_a11y_blocks,
                    template_a11y_meta.get('total_body_words') or comment_total_words,
                    settings,
                )
                chunks = _append_overflow_image_chunks(chunks, a11y_overflow)
                _assert_unique_chunk_page_numbers(chunks, document_id)
    image_blocks, _image_count, _image_engine, total_body_words = _build_office_embedded_image_chunks(
        temp_file_path, settings, update_callback,
    )
    if image_blocks:
        if capture is not None:
            for image_block in image_blocks:
                capture.add_supplement(image_block.get("content", ""), kind="figure")
        chunks, _merged, overflow = _merge_embedded_images_into_chunks(
            chunks, image_blocks, total_body_words, settings,
        )
        chunks = _append_overflow_image_chunks(chunks, overflow)
        _assert_unique_chunk_page_numbers(chunks, document_id)
    total_tokens, model_name = 0, None
    for page in chunks:
        saved = save_chunks(
            document_id=document_id, user_id=user_id, page_text_content=page["content"],
            page_number=page["page_number"], file_name=original_filename,
            group_id=group_id, public_workspace_id=public_workspace_id,
        )
        if isinstance(saved, dict):
            total_tokens += saved.get("total_tokens", 0) or 0
            model_name = saved.get("model_deployment_name") or model_name
    template_update_fields = {
        "office_template_structure": structure,
        "number_of_pages": len(chunks),
        "status": "Native Office template retained" if chunks else "Native Office template retained - no narrative content indexed",
    }
    if template_a11y_meta:
        template_update_fields["accessibility_metadata"] = template_a11y_meta
        if template_a11y_meta.get("language"):
            template_update_fields["language"] = template_a11y_meta["language"]
    update_callback(**template_update_fields)
    return len(chunks), total_tokens, model_name


def retain_pdf_image_source_without_enhanced_citations(temp_file_path, user_id, document_id, original_filename, update_callback, group_id=None, public_workspace_id=None):
    """Keep a PDF or image source copy when Enhanced Citations is off, if storage is available.

    The copy only lets the document switch between Standard and Enhanced extraction later
    (validate_document_reprocess_source). It is optional: with Enhanced Citations off, startup does
    not create the Blob client, so the upload goes on without a copy instead of failing.
    Returns the stored blob path, or None when no copy was kept.
    """
    if current_extraction(document_id) is None and not CLIENTS.get("storage_account_office_docs_client"):
        log_event(
            "[ENHANCED_CITATIONS] Source copy skipped for a PDF or image upload: Enhanced Citations is off and no Blob Storage client is configured.",
            extra={
                "document_id": document_id,
                "group_scope": group_id is not None,
                "public_workspace_scope": public_workspace_id is not None,
            },
            level=logging.INFO,
        )
        update_callback(status="Enhanced citations disabled; source file not retained")
        return None

    return upload_to_blob(
        temp_file_path=temp_file_path,
        user_id=user_id,
        document_id=document_id,
        blob_filename=original_filename,
        update_callback=update_callback,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        mark_enhanced_citations=False,
    )


def process_di_document(document_id, user_id, temp_file_path, original_filename, file_ext, enable_enhanced_citations, update_callback, group_id=None, public_workspace_id=None, auto_extract_metadata=True, extraction_mode_override=None):
    """Processes documents supported by Azure Document Intelligence (PDF, Word, PPT, Image)."""
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    # --- Token tracking initialization ---
    total_embedding_tokens = 0
    embedding_model_name = None

    # --- Extracted Metadata logic ---
    doc_title, doc_author, doc_subject, doc_keywords = '', '', None, None
    doc_authors_list = []
    page_count = 0 # For PDF pre-check

    is_pdf = file_ext == '.pdf'
    is_word = file_ext in ('.docx', '.doc', '.docm')
    is_legacy_doc = file_ext == '.doc'
    is_ppt = file_ext in ('.pptx', '.ppt')
    is_legacy_ppt = file_ext == '.ppt'
    is_image = file_ext in tuple('.' + ext for ext in IMAGE_EXTENSIONS)

    pdf_accessibility_meta = None
    pdf_per_page_details = {}
    office_accessibility_meta = None
    office_structural_details = None

    try:
        if is_pdf:
            doc_title, doc_author, doc_subject, doc_keywords = extract_pdf_metadata(temp_file_path)
            doc_authors_list = parse_authors(doc_author)
            page_count = get_pdf_page_count(temp_file_path)
            pdf_accessibility_meta, pdf_per_page_details = extract_pdf_accessibility_metadata(temp_file_path)
        elif is_word:
            doc_title, doc_author = extract_word_metadata(temp_file_path, file_ext)
            doc_authors_list = parse_authors(doc_author)
            office_accessibility_meta, office_structural_details = extract_office_accessibility_metadata(
                temp_file_path, file_ext
            )
            if isinstance(office_accessibility_meta, dict):
                if not doc_subject and office_accessibility_meta.get('subject'):
                    doc_subject = office_accessibility_meta.get('subject')
                if not doc_keywords and office_accessibility_meta.get('keywords'):
                    doc_keywords = office_accessibility_meta.get('keywords')
        elif is_ppt:
            doc_title, doc_author, doc_subject, doc_keywords = extract_presentation_metadata(temp_file_path, file_ext)
            doc_authors_list = parse_authors(doc_author)
            office_accessibility_meta, office_structural_details = extract_office_accessibility_metadata(
                temp_file_path, file_ext
            )

        update_fields = {'status': "Extracted initial metadata"}
        if doc_title: update_fields['title'] = doc_title
        if doc_authors_list: update_fields['authors'] = doc_authors_list
        elif doc_author: update_fields['authors'] = [doc_author]
        if doc_subject: update_fields['abstract'] = doc_subject
        if doc_keywords: update_fields['keywords'] = doc_keywords
        if isinstance(pdf_accessibility_meta, dict):
            update_fields['accessibility_metadata'] = pdf_accessibility_meta
            if pdf_accessibility_meta.get('language'):
                update_fields['language'] = pdf_accessibility_meta['language']
        elif isinstance(office_accessibility_meta, dict):
            update_fields['accessibility_metadata'] = office_accessibility_meta
            if office_accessibility_meta.get('language'):
                update_fields['language'] = office_accessibility_meta['language']
        update_callback(**update_fields)

    except Exception as e:
        print(f"Warning: Failed to extract initial metadata for {original_filename}: {e}")
        # Continue processing even if metadata fails

    # --- Extraction Engine Resolution ---
    # Standard extraction is always Document Intelligence prebuilt-read. Enhanced prefers Content
    # Understanding, falling back to Document Intelligence prebuilt-layout when it is unavailable.
    settings = get_settings() # Assuming get_settings is accessible
    chunk_config = get_chunk_size_config(settings)
    enhanced_extraction_enabled = is_enhanced_extraction_enabled(settings)
    document_intelligence_extraction_mode = 'read'
    document_intelligence_requested_mode = 'read'
    document_intelligence_auto_sample_pages = get_document_intelligence_auto_sample_pages(settings)
    document_intelligence_auto_reason = ''
    extraction_engine = EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE
    extraction_engine_reason = ''
    if is_pdf or is_image:
        if extraction_mode_override:
            document_intelligence_requested_mode = normalize_document_intelligence_manual_extraction_mode(extraction_mode_override)
        else:
            document_intelligence_requested_mode = get_effective_document_intelligence_pdf_image_extraction_mode(settings)

        if document_intelligence_requested_mode != 'read' and not enhanced_extraction_enabled:
            document_intelligence_requested_mode = 'read'
            extraction_engine_reason = 'Enhanced extraction is disabled, so Standard extraction was used'

        if document_intelligence_requested_mode == 'auto':
            document_intelligence_extraction_mode, document_intelligence_auto_reason = _resolve_document_intelligence_auto_mode(
                temp_file_path=temp_file_path,
                is_pdf=is_pdf,
                is_image=is_image,
                page_count=page_count,
                sample_pages=document_intelligence_auto_sample_pages,
                update_callback=update_callback,
            )
        else:
            document_intelligence_extraction_mode = document_intelligence_requested_mode
            document_intelligence_auto_reason = ''

        resolved_engine, resolved_engine_reason = _resolve_extraction_engine_for_mode(
            document_intelligence_extraction_mode,
            settings,
        )
        extraction_engine = resolved_engine
        extraction_engine_reason = resolved_engine_reason or extraction_engine_reason

        update_callback(
            document_intelligence_extraction_mode=document_intelligence_extraction_mode,
            document_intelligence_extraction_mode_requested=document_intelligence_requested_mode,
            document_intelligence_auto_sample_pages=document_intelligence_auto_sample_pages,
            document_intelligence_auto_reason=document_intelligence_auto_reason,
            extraction_engine=extraction_engine,
            extraction_engine_reason=extraction_engine_reason,
        )

    di_limit_bytes = 500 * 1024 * 1024
    di_page_limit = 2000
    file_size = os.path.getsize(temp_file_path)

    file_paths_to_process = [temp_file_path]
    needs_pdf_file_chunking = False
    use_enhanced_citations_di = False # Specific flag for DI types

    if enable_enhanced_citations:
        # Enhanced citations involve blob link for PDF, PPT, Word, Image in this flow
        use_enhanced_citations_di = True
        update_callback(enhanced_citations=True, status=f"Enhanced citations enabled for {file_ext}")
        # Check if PDF needs *file-level* chunking before DI/Upload
        if is_pdf and (file_size > di_limit_bytes or (page_count > 0 and page_count > di_page_limit)):
            needs_pdf_file_chunking = True
    else:
        update_callback(enhanced_citations=False, status="Enhanced citations disabled")

        if is_pdf or is_image:
            retain_pdf_image_source_without_enhanced_citations(
                temp_file_path=temp_file_path,
                user_id=user_id,
                document_id=document_id,
                original_filename=original_filename,
                update_callback=update_callback,
                group_id=group_id if is_group and not is_public_workspace else None,
                public_workspace_id=public_workspace_id if is_public_workspace else None,
            )

    if needs_pdf_file_chunking:
        try:
            update_callback(status="Chunking large PDF file...")
            pdf_chunk_max_pages = di_page_limit // 4 if di_page_limit > 4 else 500
            file_paths_to_process = chunk_pdf(temp_file_path, max_pages=pdf_chunk_max_pages)
            if not file_paths_to_process:
                raise Exception("PDF chunking failed to produce output files.")
            if os.path.exists(temp_file_path): os.remove(temp_file_path) # Remove original large PDF
            print(f"Successfully chunked large PDF into {len(file_paths_to_process)} files.")
        except Exception as e:
            raise Exception(f"Failed to chunk PDF file: {str(e)}")

    num_file_chunks = len(file_paths_to_process)
    update_callback(num_file_chunks=num_file_chunks, status=f"Processing {original_filename} in {num_file_chunks} file chunk(s)")

    total_final_chunks_processed = 0
    # Only this run's vision analysis may stand in for missing OCR text. A reprocessed document can
    # still carry an older analysis on its record, which must not be indexed on its own.
    vision_analysis_usable = False
    for idx, chunk_path in enumerate(file_paths_to_process, start=1):
        chunk_base_name, chunk_ext_loop = os.path.splitext(original_filename)
        chunk_effective_filename = original_filename
        if num_file_chunks > 1:
            chunk_effective_filename = f"{chunk_base_name}_chunk_{idx}{chunk_ext_loop}"
        print(f"Processing DI file chunk {idx}/{num_file_chunks}: {chunk_effective_filename}")

        update_callback(status=f"Processing file chunk {idx}/{num_file_chunks}: {chunk_effective_filename}")

        # Upload to Blob (if enhanced citations enabled for these types)
        if use_enhanced_citations_di:
            args = {
                "temp_file_path": temp_file_path,
                "user_id": user_id,
                "document_id": document_id,
                "blob_filename": chunk_effective_filename,
                "update_callback": update_callback
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            upload_to_blob(**args)

        di_extracted_pages = []
        if is_legacy_doc:
            update_callback(status=f"Extracting legacy Word content from {chunk_effective_filename}...")
            try:
                extracted_text = extract_word_text(chunk_path, file_ext)
                extracted_text = strip_appended_word_comments(extracted_text)
                if extracted_text and extracted_text.strip():
                    di_extracted_pages = [{
                        "page_number": 1,
                        "content": extracted_text,
                    }]
                    update_callback(number_of_pages=1, status=f"Extracted legacy Word content from {chunk_effective_filename}.")
                else:
                    print(f"Warning: Legacy Word extractor returned no content for {chunk_effective_filename}.")
                    update_callback(number_of_pages=0, status=f"Legacy Word extractor found no content in {chunk_effective_filename}.")
            except Exception as e:
                raise Exception(f"Error extracting content from {chunk_effective_filename} with the legacy Word extractor: {str(e)}")
        elif is_legacy_ppt:
            update_callback(status=f"Extracting legacy PowerPoint content from {chunk_effective_filename}...")
            try:
                di_extracted_pages = extract_legacy_ppt_pages(chunk_path)
                total_slides = len(di_extracted_pages)
                update_callback(number_of_pages=total_slides, status=f"Extracted legacy PowerPoint content from {chunk_effective_filename}.")
            except Exception as e:
                raise Exception(f"Error extracting content from {chunk_effective_filename} with the legacy PowerPoint extractor: {str(e)}")
        else:
            # Send chunk to the resolved extraction engine
            engine_label = (
                "Azure AI Content Understanding"
                if extraction_engine == EXTRACTION_ENGINE_CONTENT_UNDERSTANDING
                else "Azure Document Intelligence"
            )
            update_callback(status=f"Sending {chunk_effective_filename} to {engine_label}...")
            try:
                di_extracted_pages, engine_used, engine_fallback_reason = _extract_pages_with_extraction_engine(
                    chunk_path,
                    extraction_mode=document_intelligence_extraction_mode,
                    extraction_engine=extraction_engine,
                    settings=settings,
                    is_image=is_image,
                )
                if engine_fallback_reason:
                    extraction_engine = engine_used
                    extraction_engine_reason = engine_fallback_reason
                    update_callback(
                        extraction_engine=engine_used,
                        extraction_engine_reason=engine_fallback_reason,
                    )

                num_di_pages = len(di_extracted_pages)
                conceptual_pages = num_di_pages if not is_image else 1 # Image is one conceptual item

                if not di_extracted_pages and not is_image:
                    print(f"Warning: {engine_label} returned no content pages for {chunk_effective_filename}.")
                    status_msg = f"{engine_label} found no content in {chunk_effective_filename}."
                    # Update page count to 0 if nothing found, otherwise keep previous estimate or conceptual count
                    update_callback(number_of_pages=0 if idx == num_file_chunks else conceptual_pages, status=status_msg)
                elif not di_extracted_pages and is_image:
                    print(f"Info: {engine_label} processed image {chunk_effective_filename}, but extracted no text.")
                    update_callback(number_of_pages=conceptual_pages, status=f"Processed image {chunk_effective_filename} (no text found).")
                else:
                     update_callback(number_of_pages=conceptual_pages, status=f"Received {num_di_pages} content page(s)/slide(s) from {engine_label} for {chunk_effective_filename}.")

            except Exception as e:
                raise Exception(f"Error extracting content from {chunk_effective_filename} with {engine_label}: {str(e)}")

        capture = current_extraction(document_id)
        if capture is not None and not is_legacy_doc:
            capture.add_pages(di_extracted_pages, kind="slide" if is_ppt else "page")

        # --- Multi-Modal Vision Analysis (for images only) - Must happen BEFORE save_chunks ---
        if is_image and enable_enhanced_citations and idx == 1:  # Only run once for first chunk
            enable_multimodal_vision = settings.get('enable_multimodal_vision', False)
            if enable_multimodal_vision:
                try:
                    update_callback(status="Performing AI vision analysis...")

                    vision_analysis = analyze_image_with_vision_model(
                        chunk_path,
                        user_id,
                        document_id,
                        settings
                    )

                    if vision_analysis:
                        print(f"Vision analysis completed for image: {chunk_effective_filename}")

                        # Update document with vision analysis results BEFORE saving chunks
                        # This allows save_chunks() to append vision data to chunk_text for AI Search
                        update_fields = {
                            'vision_analysis': vision_analysis,
                            'vision_description': vision_analysis.get('description', ''),
                            'vision_objects': vision_analysis.get('objects', []),
                            'vision_extracted_text': vision_analysis.get('text', ''),
                            'status': "AI vision analysis completed"
                        }
                        update_callback(**update_fields)
                        vision_analysis_usable = _is_usable_vision_analysis(vision_analysis)
                        print(f"Vision analysis saved to document metadata and will be appended to chunk_text for AI Search indexing")
                    else:
                        print(f"Vision analysis returned no results for: {chunk_effective_filename}")
                        update_callback(status="Vision analysis completed (no results)")

                except Exception as e:
                    if capture is not None:
                        raise ScreeningError(code="screening_vision_extraction_failed") from e
                    print(f"Warning: Error in vision analysis for {document_id}: {str(e)}")
                    traceback.print_exc()
                    # Don't fail the whole process, just update status
                    update_callback(status=f"Processing continues (vision analysis warning)")

        # Content Chunking Strategy (Word needs specific handling)
        final_chunks_to_save = []
        if is_word:
            update_callback(status=f"Chunking Word content from {chunk_effective_filename}...")
            try:
                word_key = 'docx' if file_ext == '.docx' else 'doc'
                target_word_chunk = chunk_config.get(word_key, {}).get('value', WORD_CHUNK_SIZE)
                final_chunks_to_save = chunk_word_file_into_pages(
                    di_pages=di_extracted_pages,
                    chunk_size=target_word_chunk
                )
                num_final_chunks = len(final_chunks_to_save)
                # Update number_of_pages again for Word to reflect final chunk count
                update_callback(number_of_pages=num_final_chunks, status=f"Created {num_final_chunks} content chunks for {chunk_effective_filename}.")
            except Exception as e:
                 raise Exception(f"Error chunking Word content for {chunk_effective_filename}: {str(e)}")
        elif is_pdf or is_ppt:
            if is_pdf:
                chunk_pdf_details = pdf_per_page_details
                if chunk_path != temp_file_path:
                    _, chunk_pdf_details = extract_pdf_accessibility_metadata(chunk_path)
                di_extracted_pages, pdf_comment_count = _enrich_pdf_pages_with_comments_and_accessibility(
                    di_extracted_pages,
                    chunk_pdf_details,
                    settings,
                    capture=capture,
                )
                if pdf_comment_count:
                    update_callback(pdf_comment_count=pdf_comment_count)
            elif is_ppt and file_ext == '.pptx' and isinstance(office_structural_details, dict):
                di_extracted_pages, pptx_comment_count = _enrich_pptx_slides_with_comments_and_accessibility(
                    di_extracted_pages,
                    office_structural_details,
                    settings,
                    capture=capture,
                )
                if pptx_comment_count:
                    update_callback(pptx_comment_count=pptx_comment_count)

            target_key = 'pdf' if is_pdf else 'pptx'
            try:
                target_size = int(chunk_config.get(target_key, {}).get('value', 1))
            except Exception:
                target_size = 1
            target_size = max(1, target_size)

            if target_size == 1:
                final_chunks_to_save = di_extracted_pages # Use DI pages/slides directly
            else:
                final_chunks_to_save = []
                for start in range(0, len(di_extracted_pages), target_size):
                    slice_pages = di_extracted_pages[start:start + target_size]
                    combined_content = "\n\n".join([page.get('content', '') or '' for page in slice_pages]).strip()
                    if not combined_content:
                        continue
                    first_page_number = slice_pages[0].get('page_number', start + 1)
                    final_chunks_to_save.append({
                        "page_number": first_page_number,
                        "content": combined_content
                    })

                update_callback(
                    number_of_pages=len(final_chunks_to_save),
                    status=f"Grouped {len(final_chunks_to_save)} chunk(s) for {chunk_effective_filename} using {target_size} page(s)/slide(s) per chunk."
                )
        elif is_image:
            # Keep only pages with real OCR text. Layout can annotate a photo with nothing but a
            # stray page-number comment, which would otherwise become the image's only chunk.
            image_text_pages = [
                page for page in di_extracted_pages
                if isinstance(page, dict) and _has_indexable_ocr_text(page.get('content'))
            ]
            if image_text_pages:
                if 'page_number' not in image_text_pages[0]:
                    image_text_pages[0]['page_number'] = 1
                final_chunks_to_save = image_text_pages
            elif vision_analysis_usable:
                # No OCR text, but the vision model described the image, so index that description
                # on its own. save_chunks() appends and embeds the stored vision analysis.
                final_chunks_to_save = [{
                    'page_number': 1,
                    'content': '',
                    VISION_DESCRIPTION_ONLY_CHUNK_FLAG: True,
                }]
                log_event(
                    "[VISION_ANALYSIS] Image had no OCR text, so its AI vision description was indexed on its own.",
                    extra={
                        "document_id": document_id,
                        "file_name": chunk_effective_filename,
                        "ocr_page_count": len(di_extracted_pages),
                    },
                )
                update_callback(
                    number_of_pages=1,
                    status=f"No text found in image {chunk_effective_filename}; indexing its AI vision description."
                )
            else:
                final_chunks_to_save = [] # No text extracted and no vision description to index

        # --- Word review comment extraction (DOCX/DOC/DOCM) ---
        # Document Intelligence and docx2txt omit Word margin comments, so comments are extracted
        # from the package/OLE stream and merged into the chunk containing their anchored text.
        if is_word:
            comment_blocks, word_comment_count, comment_total_words = _build_word_comment_chunks(
                chunk_path,
                file_ext,
                update_callback,
            )
            if comment_blocks:
                if capture is not None:
                    for comment_block in comment_blocks:
                        capture.add_supplement(comment_block.get("content", ""), kind="comment")
                final_chunks_to_save, merged_comment_count, overflow_comment_blocks = (
                    _merge_embedded_images_into_chunks(
                        final_chunks_to_save,
                        comment_blocks,
                        comment_total_words,
                        settings,
                    )
                )
                final_chunks_to_save = _append_overflow_image_chunks(
                    final_chunks_to_save, overflow_comment_blocks
                )
                _assert_unique_chunk_page_numbers(final_chunks_to_save, document_id)
                update_callback(
                    number_of_pages=len(final_chunks_to_save),
                    word_comment_count=word_comment_count,
                    word_comment_merged=merged_comment_count,
                )

        # --- Embedded Office image analysis (DOCX/DOC/PPTX/PPT) ---
        # Neither extraction engine describes figures inside Office files, so embedded images are
        # analyzed separately and merged back into the chunk they came from. Merging rather than
        # appending keeps a figure searchable alongside its surrounding text, and avoids inventing
        # page numbers past the end of the document.
        if is_word or is_ppt:
            image_blocks, embedded_image_count, embedded_image_engine, embedded_total_words = (
                _build_office_embedded_image_chunks(
                    chunk_path,
                    settings,
                    update_callback,
                )
            )

            if image_blocks:
                if capture is not None:
                    for image_block in image_blocks:
                        capture.add_supplement(image_block.get("content", ""), kind="figure")
                final_chunks_to_save, merged_image_count, overflow_image_blocks = (
                    _merge_embedded_images_into_chunks(
                        final_chunks_to_save,
                        image_blocks,
                        embedded_total_words,
                        settings,
                    )
                )
                final_chunks_to_save = _append_overflow_image_chunks(
                    final_chunks_to_save, overflow_image_blocks
                )
                _assert_unique_chunk_page_numbers(final_chunks_to_save, document_id)

                update_callback(
                    number_of_pages=len(final_chunks_to_save),
                    office_embedded_image_count=embedded_image_count,
                    office_embedded_image_merged=merged_image_count,
                    office_embedded_image_engine=embedded_image_engine,
                )
                if overflow_image_blocks:
                    update_callback(
                        status=(
                            f"Merged {merged_image_count} embedded image(s) into their source "
                            f"chunk; {len(overflow_image_blocks)} exceeded the chunk size budget "
                            "and were appended."
                        )
                    )
                else:
                    update_callback(
                        status=f"Merged {merged_image_count} embedded image(s) into their source chunk."
                    )

        # --- Word native accessibility & structural section blocks (DOCX/DOCM) ---
        if is_word and isinstance(office_accessibility_meta, dict) and isinstance(office_structural_details, list) and office_structural_details:
            word_a11y_blocks = build_word_chunk_accessibility_items(
                office_accessibility_meta,
                office_structural_details,
            )
            if word_a11y_blocks:
                a11y_total_words = office_accessibility_meta.get('total_body_words') or 0
                final_chunks_to_save, _merged_a11y_count, overflow_a11y_blocks = (
                    _merge_embedded_images_into_chunks(
                        final_chunks_to_save,
                        word_a11y_blocks,
                        a11y_total_words,
                        settings,
                    )
                )
                final_chunks_to_save = _append_overflow_image_chunks(
                    final_chunks_to_save, overflow_a11y_blocks
                )
                _assert_unique_chunk_page_numbers(final_chunks_to_save, document_id)
                update_callback(number_of_pages=len(final_chunks_to_save))

        # Save Final Chunks to Search Index
        num_final_chunks = len(final_chunks_to_save)
        if not final_chunks_to_save:
            print(f"Info: No final content chunks to save for {chunk_effective_filename}.")
        else:
            update_callback(status=f"Saving {num_final_chunks} content chunk(s) for {chunk_effective_filename}...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            doc_metadata_temp = get_document_metadata(**args)

            estimated_total_items = doc_metadata_temp.get('number_of_pages', num_final_chunks) if doc_metadata_temp else num_final_chunks

            try:
                for i, chunk_data in enumerate(final_chunks_to_save):
                    chunk_index = chunk_data.get("page_number", i + 1) # Ensure page number exists
                    chunk_content = chunk_data.get("content", "")

                    # A description-only image chunk has no OCR text by design; save_chunks()
                    # supplies its text from the stored vision analysis.
                    if not chunk_content.strip() and not chunk_data.get(VISION_DESCRIPTION_ONLY_CHUNK_FLAG):
                        print(f"Skipping empty chunk index {chunk_index} for {chunk_effective_filename}.")
                        continue

                    update_callback(
                        current_file_chunk=int(chunk_index),
                        number_of_pages=estimated_total_items,
                        status=f"Saving page/chunk {chunk_index}/{estimated_total_items} of {chunk_effective_filename}..."
                    )

                    args = {
                        "page_text_content": chunk_content,
                        "page_number": chunk_index,
                        "file_name": chunk_effective_filename,
                        "user_id": user_id,
                        "document_id": document_id
                    }

                    if is_public_workspace:
                        args["public_workspace_id"] = public_workspace_id
                    elif is_group:
                        args["group_id"] = group_id

                    token_usage = save_chunks(**args)

                    # Accumulate embedding tokens
                    if token_usage:
                        total_embedding_tokens += token_usage.get('total_tokens', 0)
                        if not embedding_model_name:
                            embedding_model_name = token_usage.get('model_deployment_name')

                    total_final_chunks_processed += 1
                print(f"Saved {num_final_chunks} content chunk(s) from {chunk_effective_filename}.")
            except Exception as e:
                raise Exception(f"Error saving extracted content chunk index {chunk_index} for {chunk_effective_filename}: {repr(e)}\nTraceback:\n{traceback.format_exc()}")

        # Clean up local file chunk (if it's not the original temp file)
        if chunk_path != temp_file_path and os.path.exists(chunk_path):
            try:
                os.remove(chunk_path)
                print(f"Cleaned up temporary chunk file: {chunk_path}")
            except Exception as cleanup_e:
                print(f"Warning: Failed to clean up temp chunk file {chunk_path}: {cleanup_e}")

    # --- Final Metadata Extraction (Optional, moved outside loop) ---
    settings = get_settings() # Re-get in case it changed? Or pass it down.
    enable_extract_meta_data = settings.get('enable_extract_meta_data')
    if auto_extract_metadata and enable_extract_meta_data and total_final_chunks_processed > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if is_public_workspace:
                args["public_workspace_id"] = public_workspace_id
            elif is_group:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)

            update_fields = {k: v for k, v in document_metadata.items() if v is not None and v != ""}
            if update_fields:
                 update_fields['status'] = "Final metadata extracted"
                 update_callback(**update_fields)
            else:
                 update_callback(status="Final metadata extraction yielded no new info")
        except Exception as e:
            print(f"Warning: Error extracting final metadata for {document_id}: {str(e)}")
            # Don't fail the whole proc, total_embedding_tokens, embedding_model_nameess, just update status
            update_callback(status=f"Processing complete (metadata extraction warning)")

    # Note: Vision analysis now happens BEFORE save_chunks (moved earlier in the flow)
    # This ensures vision_analysis is available in metadata when chunks are being saved

    return total_final_chunks_processed, total_embedding_tokens, embedding_model_name


def validate_document_reprocess_source(document_item, user_id=None, group_id=None, public_workspace_id=None):
    """Validate that a PDF or image has a stored source blob available for extraction changes."""
    if not document_item:
        return False, "Document not found."

    if not is_pdf_or_image_file_name(document_item.get('file_name')):
        return False, "Only PDF and image documents can change extraction between Standard and Enhanced."

    container_name, blob_path = get_document_blob_storage_info(
        document_item,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not container_name or not blob_path:
        return False, "Source file is unavailable. Re-upload this document before changing extraction."

    try:
        if not _blob_exists(container_name, blob_path):
            return False, "Stored source file was not found in Blob Storage. Re-upload this document before changing extraction."
    except Exception as e:
        return False, f"Unable to validate stored source file: {str(e)}"

    return True, ""


def _download_document_source_to_temp_file(document_item, user_id=None, group_id=None, public_workspace_id=None):
    container_name, blob_path = get_document_blob_storage_info(
        document_item,
        user_id=user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not container_name or not blob_path:
        raise FileNotFoundError("Source file is unavailable.")

    file_suffix = os.path.splitext(str(document_item.get('file_name') or ''))[-1].lower() or '.pdf'

    blob_service_client = _get_blob_service_client()
    blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_path)
    temp_file_path = None

    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=file_suffix) as temp_file:
            temp_file_path = temp_file.name
            download_stream = blob_client.download_blob()
            for chunk in download_stream.chunks():
                temp_file.write(chunk)
        return temp_file_path
    except Exception:
        if temp_file_path and os.path.exists(temp_file_path):
            os.remove(temp_file_path)
        raise


def process_document_reprocess_extraction_background(
    document_id, user_id, target_extraction_mode, group_id=None, public_workspace_id=None, *,
    operation_guard=None, safe_errors=False,
):
    """Extract a stored PDF or image again with an explicit Standard/Enhanced mode."""
    if operation_guard is not None:
        operation_guard()
    document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
    if document_requires_screening(document, get_settings()):
        return reprocess_document(
            subject_from_document(document), user_id,
            normalize_document_intelligence_manual_extraction_mode(target_extraction_mode),
        )
    return _process_document_reprocess_extraction_background_impl(
        document_id, user_id, target_extraction_mode,
        group_id=group_id, public_workspace_id=public_workspace_id,
        operation_guard=operation_guard, safe_errors=safe_errors,
    )


def _process_document_reprocess_extraction_background_impl(
    document_id, user_id, target_extraction_mode, group_id=None, public_workspace_id=None, *,
    operation_guard=None, safe_errors=False,
):
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None
    target_mode = normalize_document_intelligence_manual_extraction_mode(target_extraction_mode)
    target_mode_label = "Enhanced" if target_mode == "layout" else "Standard"
    temp_file_path = None

    def update_doc_callback(**kwargs):
        args = {
            "document_id": document_id,
            "user_id": user_id,
            **kwargs,
        }
        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id
        if operation_guard is not None or safe_errors:
            _update_document_for_job(**args, operation_guard=operation_guard, safe_errors=safe_errors)
        else:
            update_document(**args)

    chunk_tracking_token = begin_chunk_tracking()
    try:
        document_item = get_document_metadata(
            document_id=document_id,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
        is_valid, validation_message = validate_document_reprocess_source(
            document_item,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
        if not is_valid:
            raise ValueError(validation_message)

        original_filename = document_item.get('file_name') or f'{document_id}.pdf'
        source_file_ext = os.path.splitext(original_filename)[-1].lower() or '.pdf'
        target_engine, target_engine_reason = _resolve_extraction_engine_for_mode(target_mode, get_settings())
        target_engine_label = (
            "Content Understanding"
            if target_engine == EXTRACTION_ENGINE_CONTENT_UNDERSTANDING
            else "Document Intelligence"
        )
        update_doc_callback(
            status=f"Queued to extract again with {target_mode_label}",
            percentage_complete=0,
            current_file_chunk=0,
            num_chunks=0,
            indexed_chunk_count_version=0,
            number_of_pages=0,
            document_intelligence_extraction_mode=target_mode,
            document_intelligence_extraction_mode_requested=target_mode,
            document_intelligence_auto_sample_pages=get_document_intelligence_auto_sample_pages(get_settings()),
            document_intelligence_auto_reason='Manual extraction change requested',
            extraction_engine=target_engine,
            extraction_engine_reason=target_engine_reason,
        )

        temp_file_path = _download_document_source_to_temp_file(
            document_item,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )

        update_doc_callback(status=f"Deleting existing chunks before extracting again with {target_mode_label}...")
        delete_document_chunks(document_id, group_id=group_id, public_workspace_id=public_workspace_id)

        update_doc_callback(status=f"Extracting again with {target_engine_label} {target_mode_label}...")
        result = process_di_document(
            document_id=document_id,
            user_id=user_id,
            temp_file_path=temp_file_path,
            original_filename=original_filename,
            file_ext=source_file_ext,
            enable_enhanced_citations=bool(document_item.get('enhanced_citations')),
            update_callback=update_doc_callback,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
            auto_extract_metadata=False,
            extraction_mode_override=target_mode,
        )
        if isinstance(result, tuple) and len(result) == 3:
            total_chunks_saved, total_embedding_tokens, embedding_model_name = result
        else:
            total_chunks_saved = result
            total_embedding_tokens = 0
            embedding_model_name = None

        total_chunks_saved = _indexed_chunk_count_for_document(document_item)
        final_update_args = {
            "num_chunks": total_chunks_saved,
            "indexed_chunk_count_version": document_item.get("version") or 1,
            "number_of_pages": total_chunks_saved,
            "status": _resolve_processing_complete_status(total_chunks_saved, source_file_ext, tuple('.' + ext for ext in IMAGE_EXTENSIONS), tuple('.' + ext for ext in TABULAR_EXTENSIONS), 'disabled'),
            "percentage_complete": 100,
            "current_file_chunk": None,
        }
        if total_embedding_tokens > 0:
            final_update_args["embedding_tokens"] = total_embedding_tokens
        if embedding_model_name:
            final_update_args["embedding_model_deployment_name"] = embedding_model_name
        update_doc_callback(**final_update_args)

        print(f"Document {document_id} extracted again successfully with {target_engine_label} {target_mode}.")
    except Exception as e:
        print(f"Error extracting document {document_id} again: {repr(e)}\nTraceback:\n{traceback.format_exc()}")
        _update_failed_document_chunk_count(
            document_id, user_id, update_doc_callback, group_id=group_id, public_workspace_id=public_workspace_id,
        )
        try:
            update_doc_callback(
                status=f"Error changing extraction: {str(e)}",
                percentage_complete=0,
            )
        except Exception as update_error:
            print(f"Failed to update extraction change error status for {document_id}: {update_error}")
        if safe_errors:
            raise
    finally:
        end_chunk_tracking(chunk_tracking_token)
        if temp_file_path and os.path.exists(temp_file_path):
            try:
                os.remove(temp_file_path)
            except Exception as cleanup_error:
                print(f"Warning: Failed to clean up reprocess temp file {temp_file_path}: {cleanup_error}")

def _get_content_type(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    mapping = {
        '.3ga': 'audio/3gpp',
        '.aac': 'audio/aac',
        '.ac3': 'audio/ac3',
        '.aif': 'audio/aiff',
        '.aifc': 'audio/aiff',
        '.aiff': 'audio/aiff',
        '.amr': 'audio/amr',
        '.ape': 'audio/x-ape',
        '.au': 'audio/basic',
        '.caf': 'audio/x-caf',
        '.dts': 'audio/vnd.dts',
        '.f4a': 'audio/mp4',
        '.flac': 'audio/flac',
        '.m4a': 'audio/mp4',
        '.m4b': 'audio/mp4',
        '.m4r': 'audio/mp4',
        '.mka': 'audio/x-matroska',
        '.mp2': 'audio/mpeg',
        '.mp3': 'audio/mpeg',
        '.mpa': 'audio/mpeg',
        '.mp4': 'audio/mp4',
        '.oga': 'audio/ogg',
        '.ogg': 'audio/ogg',
        '.opus': 'audio/opus',
        '.spx': 'audio/ogg',
        '.wav': 'audio/wav',
        '.weba': 'audio/webm',
        '.wma': 'audio/x-ms-wma',
        '.wv': 'audio/x-wavpack'
    }
    return mapping.get(ext, 'application/octet-stream')


def get_audio_runtime_capabilities(force_refresh: bool = False):
    """Return cached runtime support details for audio upload transcoding."""
    global _AUDIO_RUNTIME_CAPABILITIES_CACHE
    if _AUDIO_RUNTIME_CAPABILITIES_CACHE is not None and not force_refresh:
        return dict(_AUDIO_RUNTIME_CAPABILITIES_CACHE)

    supported_extensions = sorted(f'.{extension}' for extension in AUDIO_EXTENSIONS)
    source_extensions = sorted(
        f'.{extension}'
        for extension in AUDIO_FAST_TRANSCRIPTION_SOURCE_EXTENSIONS
        if extension in AUDIO_EXTENSIONS
    )
    ffmpeg_path = shutil.which('ffmpeg') or ''
    ffprobe_path = shutil.which('ffprobe') or ''

    capabilities = {
        'ffmpeg_available': False,
        'ffprobe_available': bool(ffprobe_path),
        'broad_transcoding_available': False,
        'ffmpeg_path': ffmpeg_path,
        'ffprobe_path': ffprobe_path,
        'ffmpeg_version': '',
        'supported_extensions': supported_extensions,
        'direct_transcription_extensions': source_extensions,
        'recommended_container_packages': ['ffmpeg', 'ffprobe'],
        'message': 'FFmpeg was not found in this app runtime; audio uploads use Azure Speech source-file fallback only.',
    }

    if ffmpeg_path:
        capabilities['ffmpeg_available'] = True
        try:
            ffmpeg_result = subprocess.run(
                [ffmpeg_path, '-hide_banner', '-version'],
                capture_output=True,
                check=True,
                text=True,
                timeout=5,
            )
            version_line = (ffmpeg_result.stdout or '').splitlines()[0] if ffmpeg_result.stdout else ''
            capabilities.update({
                'broad_transcoding_available': True,
                'ffmpeg_version': version_line,
                'message': 'FFmpeg runtime detected; broad audio transcoding is available before Azure Speech transcription.',
            })
        except Exception as runtime_error:
            capabilities['message'] = f"FFmpeg was found, but runtime validation failed: {str(runtime_error)[:220]}"

    _AUDIO_RUNTIME_CAPABILITIES_CACHE = capabilities
    return dict(capabilities)


def peek_audio_runtime_capabilities() -> Dict[str, Any]:
    """Return non-blocking audio-runtime facts for an admin request."""
    global _AUDIO_RUNTIME_CAPABILITIES_CACHE
    if _AUDIO_RUNTIME_CAPABILITIES_CACHE is not None:
        return dict(_AUDIO_RUNTIME_CAPABILITIES_CACHE)

    ffmpeg_path = shutil.which("ffmpeg") or ""
    ffprobe_path = shutil.which("ffprobe") or ""
    return {
        "ffmpeg_available": bool(ffmpeg_path),
        "ffprobe_available": bool(ffprobe_path),
        "broad_transcoding_available": False,
        "ffmpeg_path": ffmpeg_path,
        "ffprobe_path": ffprobe_path,
        "ffmpeg_version": "",
        "supported_extensions": sorted(f".{extension}" for extension in AUDIO_EXTENSIONS),
        "direct_transcription_extensions": sorted(
            f".{extension}"
            for extension in AUDIO_FAST_TRANSCRIPTION_SOURCE_EXTENSIONS
            if extension in AUDIO_EXTENSIONS
        ),
        "recommended_container_packages": ["ffmpeg", "ffprobe"],
        "message": (
            "FFmpeg was found; the runtime probe runs outside the admin settings request."
            if ffmpeg_path
            else "FFmpeg was not found in this app runtime; audio uploads use Azure Speech source-file fallback only."
        ),
    }


def _split_audio_file(input_path: str, chunk_seconds: int = 540) -> List[str]:
    """
    Splits `input_path` into WAV segments of length `chunk_seconds` seconds,
    writing files like input_chunk_000.wav.
    Returns the list of generated WAV chunk file paths.
    Each chunk is re-encoded to PCM WAV (16kHz) for compatibility.
    """
    base, _ = os.path.splitext(input_path)
    pattern = f"{base}_chunk_%03d.wav"

    try:
        (
            ffmpeg_py
            .input(input_path)
            .output(
                pattern,
                acodec='pcm_s16le',
                ar='16000',
                f='segment',
                segment_time=chunk_seconds,
                reset_timestamps=1,
                map='0:a:0',
                ac='1'
            )
            .run(quiet=True, overwrite_output=True)
        )
    except Exception as e:
        print(f"[ERROR] FFmpeg segmentation to WAV failed for '{input_path}': {e}")
        raise RuntimeError(f"Segmentation failed: {e}")

    chunks = sorted(glob.glob(f"{base}_chunk_*.wav"))
    if not chunks:
        print(f"[ERROR] No WAV chunks produced for '{input_path}'.")
        raise RuntimeError(f"No chunks produced by ffmpeg for file '{input_path}'")
    print(f"Produced {len(chunks)} WAV chunks: {chunks}")
    return chunks


def _is_missing_ffmpeg_error(error) -> bool:
    error_text = str(error or '').lower()
    missing_binary_markers = (
        'no such file or directory',
        'the system cannot find the file specified',
        'cannot find the file specified',
        'not recognized as an internal or external command',
    )
    return 'ffmpeg' in error_text and any(marker in error_text for marker in missing_binary_markers)


def _transcribe_audio_with_fast_api(audio_path, upload_filename, content_type, settings, endpoint, locale):
    url = f"{endpoint}/speechtotext/transcriptions:transcribe?api-version=2024-11-15"
    with open(audio_path, 'rb') as audio_f:
        files = {
            'audio': (upload_filename, audio_f, content_type),
            'definition': (None, json.dumps({'locales': [locale]}), 'application/json')
        }
        if settings.get("speech_service_authentication_type") == "managed_identity":
            credential = DefaultAzureCredential()
            token = credential.get_token(cognitive_services_scope)
            headers = {'Authorization': f'Bearer {token.token}'}
        else:
            key = settings.get("speech_service_key", "")
            headers = {'Ocp-Apim-Subscription-Key': key}

        resp = requests.post(url, headers=headers, files=files)
    try:
        resp.raise_for_status()
    except Exception as e:
        print(f"[ERROR] HTTP error for {audio_path}: {e}")
        raise

    result = resp.json()
    phrases = result.get('combinedPhrases', [])
    print(f"[DEBUG] Received {len(phrases)} phrases")
    return [p.get('text', '').strip() for p in phrases if p.get('text')]

# Azure Speech SDK helper to get speech config with fresh token
def _get_speech_config(settings, endpoint: str, locale: str):
    """Get speech config with fresh token"""
    if settings.get("speech_service_authentication_type") == "managed_identity":
        credential = DefaultAzureCredential()
        token = credential.get_token(cognitive_services_scope)
        speech_config = speechsdk.SpeechConfig(endpoint=endpoint)

        # Set the authorization token AFTER creating the config
        speech_config.authorization_token = token.token
    else:
        key = settings.get("speech_service_key", "")
        speech_config = speechsdk.SpeechConfig(endpoint=endpoint, subscription=key)

    speech_config.speech_recognition_language = locale
    print(f"[DEBUG] Speech config obtained successfully", flush=True)
    return speech_config


def get_speech_synthesis_config(settings, endpoint: str, location: str):
    """Get speech synthesis config for either key or managed identity auth."""
    auth_type = settings.get("speech_service_authentication_type")

    if auth_type == "managed_identity":
        resource_id = (settings.get("speech_service_resource_id") or "").strip()
        if not location:
            raise ValueError("Speech service location is required for text-to-speech with managed identity.")
        if not resource_id:
            raise ValueError("Speech service resource ID is required for text-to-speech with managed identity.")
        if AZURE_ENVIRONMENT in ("usgovernment", "custom") and not endpoint:
            raise ValueError("Speech service endpoint is required for text-to-speech in this cloud.")

        credential = DefaultAzureCredential()
        token = credential.get_token(cognitive_services_scope)
        authorization_token = f"aad#{resource_id}#{token.token}"
        if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
            # The SDK's region constructor does not select sovereign-cloud endpoints.
            speech_config = speechsdk.SpeechConfig(endpoint=endpoint)
            speech_config.authorization_token = authorization_token
        else:
            speech_config = speechsdk.SpeechConfig(auth_token=authorization_token, region=location)
    else:
        key = (settings.get("speech_service_key") or "").strip()
        if not endpoint:
            raise ValueError("Speech service endpoint is required for text-to-speech.")
        if not key:
            raise ValueError("Speech service key is required for text-to-speech when using key authentication.")

        speech_config = speechsdk.SpeechConfig(endpoint=endpoint, subscription=key)

    log_event("[TTS] Speech synthesis config obtained successfully.", debug_only=True)
    return speech_config

def process_audio_document(
    document_id: str,
    user_id: str,
    temp_file_path: str,
    original_filename: str,
    update_callback,
    group_id=None,
    public_workspace_id=None,
    auto_extract_metadata=True
) -> int:
    """Transcribe an audio file via Azure Speech, splitting >10 min into WAV chunks."""

    capture = current_extraction(document_id)
    settings = get_settings()
    if settings.get("enable_enhanced_citations", False):
        update_callback(status="Uploading audio for enhanced citations…")
        blob_path = upload_to_blob(
            temp_file_path,
            user_id,
            document_id,
            original_filename,
            update_callback,
            group_id,
            public_workspace_id
        )
        update_callback(status=f"Enhanced citations: audio at {blob_path}")


    # 1) size guard
    file_size = os.path.getsize(temp_file_path)
    print(f"File size: {file_size} bytes")
    if file_size > 300 * 1024 * 1024:
        raise ValueError("Audio exceeds 300 MB limit.")

    # 2) prepare speech configuration
    settings = get_settings()
    endpoint = settings.get("speech_service_endpoint", "").rstrip('/')
    locale = settings.get("speech_service_locale", "en-US")

    # 3) split to WAV chunks unless fast transcription can use the source file directly
    update_callback(status="Preparing audio for transcription…")
    chunk_paths = []
    use_source_audio_for_fast_api = False
    try:
        chunk_paths = _split_audio_file(temp_file_path, chunk_seconds=540)
    except RuntimeError as split_error:
        if AZURE_ENVIRONMENT not in ("usgovernment", "custom") and _is_missing_ffmpeg_error(split_error):
            use_source_audio_for_fast_api = True
            print(
                "[WARNING] FFmpeg executable unavailable; using source audio with Azure Speech fast transcription API."
            )
        else:
            raise

    update_callback(num_file_chunks=1 if use_source_audio_for_fast_api else len(chunk_paths))

    # 4) transcribe audio
    all_phrases: List[str] = []

    # Fast Transcription API not yet available in sovereign clouds, so use SDK
    if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
        for idx, chunk_path in enumerate(chunk_paths, start=1):
            print(f"[DEBUG] Transcribing chunk {idx}: {chunk_path}")

            # Get fresh config (tokens expire after ~1 hour)
            try:
                speech_config = _get_speech_config(settings, endpoint, locale)
            except Exception as e:
                print(f"[ERROR] Failed to get speech config for chunk {idx}: {e}")
                raise RuntimeError(f"Speech configuration failed for chunk {idx}: {e}")

            try:
                audio_config = speechsdk.AudioConfig(filename=chunk_path)
            except Exception as e:
                print(f"[ERROR] Failed to load audio file {chunk_path}: {e}")
                raise RuntimeError(f"Audio file loading failed: {e}")

            try:
                speech_recognizer = speechsdk.SpeechRecognizer(
                    speech_config=speech_config,
                    audio_config=audio_config
                )
            except Exception as e:
                print(f"[ERROR] Failed to create speech recognizer for chunk {idx}: {e}")
                raise RuntimeError(f"Speech recognizer creation failed: {e}")

            # Use continuous recognition instead of recognize_once
            all_results = []
            done = False
            error_occurred = False
            error_message = None

            def stop_cb(evt):
                nonlocal done
                print(f"[DEBUG] Session stopped for chunk {idx}")
                done = True

            def recognized_cb(evt):
                nonlocal error_occurred
                try:
                    if evt.result.reason == speechsdk.ResultReason.RecognizedSpeech:
                        all_results.append(evt.result.text)
                        log_event(
                            "[CONTENT_SCREENING] Speech segment extracted.",
                            extra={"document_id": document_id, "characters": len(evt.result.text)},
                            debug_only=True,
                        )
                    elif evt.result.reason == speechsdk.ResultReason.NoMatch:
                        print(f"[DEBUG] No speech recognized in segment")
                except Exception as e:
                    if capture is not None:
                        error_occurred = True
                        capture.failure_code = "screening_transcript_incomplete"
                        log_event(
                            "[CONTENT_SCREENING] Speech extraction callback failed.",
                            extra={"document_id": document_id, "error_type": type(e).__name__},
                            level=logging.ERROR,
                        )
                        return
                    print(f"[ERROR] Error in recognized callback: {e}")
                    # Don't fail on individual recognition errors

            def canceled_cb(evt):
                nonlocal done, error_occurred, error_message
                print(f"[DEBUG] Recognition canceled for chunk {idx}: {evt.cancellation_details.reason}")

                if evt.cancellation_details.reason == speechsdk.CancellationReason.Error:
                    error_occurred = True
                    error_message = evt.cancellation_details.error_details
                    print(f"[ERROR] Recognition error: {error_message}")
                elif evt.cancellation_details.reason == speechsdk.CancellationReason.EndOfStream:
                    print(f"[DEBUG] End of audio stream reached")

                done = True

            try:
                # Connect callbacks
                speech_recognizer.recognized.connect(recognized_cb)
                speech_recognizer.session_stopped.connect(stop_cb)
                speech_recognizer.canceled.connect(canceled_cb)

                # Start continuous recognition
                print(f"[DEBUG] Starting continuous recognition for chunk {idx}")
                speech_recognizer.start_continuous_recognition()

                # Wait for completion with timeout
                import time
                timeout_seconds = 600  # 10 minutes max per chunk
                start_time = time.time()

                while not done:
                    if time.time() - start_time > timeout_seconds:
                        print(f"[ERROR] Recognition timeout for chunk {idx}")
                        error_occurred = True
                        error_message = f"Recognition timed out after {timeout_seconds} seconds"
                        break
                    time.sleep(0.5)

                # Stop recognition
                try:
                    speech_recognizer.stop_continuous_recognition()
                    print(f"[DEBUG] Stopped continuous recognition for chunk {idx}")
                except Exception as e:
                    print(f"[WARNING] Error stopping recognition for chunk {idx}: {e}")
                    # Continue even if stop fails

                # Check for errors after completion
                if error_occurred:
                    raise RuntimeError(f"Recognition failed for chunk {idx}: {error_message}")

                # Add all recognized phrases to the overall list
                if all_results:
                    all_phrases.extend(all_results)
                    print(f"[DEBUG] Total phrases from chunk {idx}: {len(all_results)}")
                else:
                    print(f"[WARNING] No speech recognized in {chunk_path}")
                    # Continue to next chunk - empty result is not necessarily an error

            except RuntimeError as e:
                # Re-raise runtime errors (these are our custom errors)
                raise
            except Exception as e:
                print(f"[ERROR] Unexpected error during recognition for chunk {idx}: {e}")
                raise RuntimeError(f"Recognition failed unexpectedly for chunk {idx}: {e}")
            finally:
                # Cleanup: disconnect callbacks and dispose recognizer
                try:
                    speech_recognizer.recognized.disconnect_all()
                    speech_recognizer.session_stopped.disconnect_all()
                    speech_recognizer.canceled.disconnect_all()
                except Exception as e:
                    print(f"[WARNING] Error disconnecting callbacks for chunk {idx}: {e}")

            # # Get fresh config (tokens expire after ~1 hour)
            # speech_config = _get_speech_config(settings, endpoint, locale)

            # audio_config = speechsdk.AudioConfig(filename=chunk_path)
            # speech_recognizer = speechsdk.SpeechRecognizer(
            #     speech_config=speech_config,
            #     audio_config=audio_config
            # )

            # result = speech_recognizer.recognize_once()
            # if result.reason == speechsdk.ResultReason.RecognizedSpeech:
            #     print(f"[Debug] Recognized: {result.text}")
            #     all_phrases.append(result.text)
            # elif result.reason == speechsdk.ResultReason.NoMatch:
            #     print(f"[Warning] No speech in {chunk_path}")
            # elif result.reason == speechsdk.ResultReason.Canceled:
            #     print(f"[Error] {result.cancellation_details.reason}: {result.cancellation_details.error_details}")
            #     raise RuntimeError(f"Transcription canceled for {chunk_path}: {result.cancellation_details.error_details}")

    else:
        # Use the fast-transcription API if not in sovereign or custom cloud
        if use_source_audio_for_fast_api:
            update_callback(current_file_chunk=1, status="Transcribing audio with Azure Speech…")
            print(f"[DEBUG] Transcribing source audio: {temp_file_path}")
            all_phrases += _transcribe_audio_with_fast_api(
                temp_file_path,
                original_filename,
                _get_content_type(original_filename or temp_file_path),
                settings,
                endpoint,
                locale
            )
        else:
            for idx, chunk_path in enumerate(chunk_paths, start=1):
                update_callback(current_file_chunk=idx, status=f"Transcribing chunk {idx}/{len(chunk_paths)}…")
                print(f"[DEBUG] Transcribing WAV chunk: {chunk_path}")
                all_phrases += _transcribe_audio_with_fast_api(
                    chunk_path,
                    os.path.basename(chunk_path),
                    'audio/wav',
                    settings,
                    endpoint,
                    locale
                )

    # 5) cleanup WAV chunks
    for p in chunk_paths:
        try:
            os.remove(p)
            print(f"Removed chunk: {p}")
        except Exception as e:
            print(f"[WARNING] Could not remove chunk {p}: {e}")

    # 6) stitch and save transcript chunks
    full_text = ' '.join(all_phrases).strip()
    if capture is not None:
        capture.add_text(full_text, kind="transcript")
    words = full_text.split()
    chunk_settings = get_chunk_size_config(settings)
    chunk_size = chunk_settings.get('transcript', {}).get('value', 400)
    total_pages = max(1, math.ceil(len(words) / chunk_size))
    print(f"Creating {total_pages} transcript pages")

    for i in range(total_pages):
        page_text = ' '.join(words[i*chunk_size:(i+1)*chunk_size])
        update_callback(current_file_chunk=i+1, status=f"Saving transcript chunk {i+1}/{total_pages}…")
        save_chunks(
            page_text_content=page_text,
            page_number=i+1,
            file_name=original_filename,
            user_id=user_id,
            document_id=document_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id
        )

    # Extract metadata if enabled and chunks were processed
    settings = get_settings()
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
    if auto_extract_metadata and enable_extract_meta_data and total_pages > 0:
        try:
            update_callback(status="Extracting final metadata...")
            args = {
                "document_id": document_id,
                "user_id": user_id
            }

            if public_workspace_id:
                args["public_workspace_id"] = public_workspace_id
            elif group_id:
                args["group_id"] = group_id

            document_metadata = extract_document_metadata(**args)

            if document_metadata:
                update_fields = {k: v for k, v in document_metadata.items() if v is not None and v != ""}
                if update_fields:
                    update_fields['status'] = "Final metadata extracted"
                    update_callback(**update_fields)
                else:
                    update_callback(status="Final metadata extraction yielded no new info")
        except Exception as e:
            print(f"Warning: Error extracting final metadata for audio document {document_id}: {str(e)}")
            update_callback(status=f"Processing complete (metadata extraction warning)")
    else:
        update_callback(number_of_pages=total_pages, status="Audio transcription complete", percentage_complete=100, current_file_chunk=None)

    print("[INFO] Audio transcription complete")
    return total_pages

def _build_document_scope_args(document_id, user_id, group_id=None, public_workspace_id=None):
    args = {
        "document_id": document_id,
        "user_id": user_id
    }

    if public_workspace_id:
        args["public_workspace_id"] = public_workspace_id
    elif group_id:
        args["group_id"] = group_id

    return args


def build_chat_upload_workspace_tags(conversation_id):
    return [CHAT_UPLOAD_WORKSPACE_TAG]


def _copy_workspace_upload_source(temp_file_path, original_filename):
    file_ext = os.path.splitext(str(original_filename or ''))[-1]
    suffix = file_ext if file_ext else None
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as workspace_temp_file:
        workspace_temp_file_path = workspace_temp_file.name
    shutil.copyfile(temp_file_path, workspace_temp_file_path)
    return workspace_temp_file_path


def _workspace_file_name_exists(cosmos_container, scope_field, scope_id, file_name):
    query = """
        SELECT TOP 1 VALUE c.id
        FROM c
        WHERE c.file_name = @file_name
            AND c.{scope_field} = @scope_id
    """.format(scope_field=scope_field)
    matches = list(
        cosmos_container.query_items(
            query=query,
            parameters=[
                {"name": "@file_name", "value": file_name},
                {"name": "@scope_id", "value": scope_id},
            ],
            enable_cross_partition_query=True,
        )
    )
    return bool(matches)


def _personal_workspace_file_name_exists(user_id, file_name):
    return _workspace_file_name_exists(
        cosmos_user_documents_container,
        'user_id',
        user_id,
        file_name,
    )


def _group_workspace_file_name_exists(group_id, file_name):
    return _workspace_file_name_exists(
        cosmos_group_documents_container,
        'group_id',
        group_id,
        file_name,
    )


def _resolve_unique_workspace_file_name(file_name_exists_callback, requested_file_name, identity_suffix=None):
    normalized_file_name = str(requested_file_name or '').strip()
    if not normalized_file_name:
        raise ValueError("requested_file_name is required")

    base_name, file_ext = os.path.splitext(normalized_file_name)
    if not base_name:
        base_name = "uploaded-file"

    if not file_name_exists_callback(normalized_file_name):
        return normalized_file_name

    normalized_identity_suffix = str(identity_suffix or '').strip()
    if normalized_identity_suffix:
        identity_candidate = f"{base_name} ({normalized_identity_suffix}){file_ext}"
        if not file_name_exists_callback(identity_candidate):
            return identity_candidate

    for suffix_number in range(1, 1000):
        candidate_file_name = f"{base_name} ({suffix_number}){file_ext}"
        if not file_name_exists_callback(candidate_file_name):
            return candidate_file_name

    fallback_suffix = str(uuid.uuid4())[:8]
    return f"{base_name} ({fallback_suffix}){file_ext}"


def resolve_unique_personal_workspace_file_name(user_id, requested_file_name, identity_suffix=None):
    return _resolve_unique_workspace_file_name(
        lambda candidate_file_name: _personal_workspace_file_name_exists(user_id, candidate_file_name),
        requested_file_name,
        identity_suffix=identity_suffix,
    )


def resolve_unique_group_workspace_file_name(group_id, requested_file_name, identity_suffix=None):
    return _resolve_unique_workspace_file_name(
        lambda candidate_file_name: _group_workspace_file_name_exists(group_id, candidate_file_name),
        requested_file_name,
        identity_suffix=identity_suffix,
    )


def _merge_document_tags(existing_tags, new_tags):
    merged_tags = []
    seen_tags = set()
    for tag in ensure_list(existing_tags) + ensure_list(new_tags):
        normalized_tag = normalize_tag(tag)
        if not normalized_tag or normalized_tag in seen_tags:
            continue
        seen_tags.add(normalized_tag)
        merged_tags.append(normalized_tag)

    is_valid, error_message, normalized_tags = validate_tags(merged_tags)
    if not is_valid:
        raise ValueError(error_message)

    return normalized_tags


def sync_chat_upload_workspace_attachment_status(document_metadata):
    if not isinstance(document_metadata, dict) or not document_metadata.get('created_from_chat_upload'):
        return False

    conversation_id = str(document_metadata.get('conversation_id') or '').strip()
    chat_message_id = str(document_metadata.get('chat_message_id') or '').strip()
    document_id = str(document_metadata.get('id') or '').strip()
    if not conversation_id or not chat_message_id or not document_id:
        return False

    try:
        message_item = cosmos_messages_container.read_item(
            item=chat_message_id,
            partition_key=conversation_id,
        )
        if str(message_item.get('workspace_document_id') or '').strip() != document_id:
            message_attachment = (message_item.get('metadata') or {}).get('workspace_attachment') or {}
            if str(message_attachment.get('document_id') or '').strip() != document_id:
                return False

        message_metadata = message_item.setdefault('metadata', {})
        workspace_attachment = message_metadata.setdefault('workspace_attachment', {})
        group_id = str(
            document_metadata.get('group_id')
            or document_metadata.get('chat_upload_group_id')
            or workspace_attachment.get('group_id')
            or ''
        ).strip()
        group_name = (
            document_metadata.get('chat_upload_group_name')
            or workspace_attachment.get('group_name')
        )
        workspace_scope = 'group' if group_id else 'personal'
        workspace_url = (
            f"/group_workspaces?document_id={document_id}&group_id={group_id}"
            if group_id else f"/workspace?document_id={document_id}"
        )
        workspace_attachment.update({
            'document_id': document_id,
            'file_name': document_metadata.get('file_name'),
            'status': document_metadata.get('status', 'Queued for processing'),
            'percentage_complete': document_metadata.get('percentage_complete', 0),
            'tags': document_metadata.get('tags', []),
            'workspace_url': workspace_url,
            'conversation_url': f"/chats?conversation_id={conversation_id}",
            'scope': workspace_scope,
            'group_id': group_id or None,
            **({'group_name': group_name} if group_name else {}),
            'link_state': document_metadata.get('chat_upload_link_state', 'linked'),
        })
        message_metadata['workspace_attachment'] = workspace_attachment
        message_item['metadata'] = message_metadata
        message_item['workspace_document_id'] = document_id
        message_item['file_content_source'] = 'workspace'
        cosmos_messages_container.upsert_item(message_item)
        return True
    except Exception as sync_error:
        log_event(
            f"[CHAT_UPLOAD] Unable to sync workspace attachment status for document {document_id}: {sync_error}",
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return False


def queue_personal_workspace_upload_from_temp_file(
    *,
    user_id,
    temp_file_path,
    original_filename,
    document_id=None,
    tags=None,
    source_metadata=None,
    copy_source_file=False,
    extraction_mode_override=None,
    ensure_unique_file_name=False,
    unique_file_name_suffix=None,
    origin=None,
):
    if not user_id:
        raise ValueError("user_id is required")
    if not temp_file_path or not os.path.exists(temp_file_path):
        raise ValueError("temp_file_path must point to an existing file")

    safe_original_filename = str(original_filename or '').strip()
    if not safe_original_filename:
        raise ValueError("original_filename is required")
    if not allowed_file(safe_original_filename):
        raise ValueError(f"Unsupported workspace file type for {safe_original_filename}")

    workspace_document_id = document_id or str(uuid.uuid4())
    workspace_file_name = safe_original_filename
    if ensure_unique_file_name:
        workspace_file_name = resolve_unique_personal_workspace_file_name(
            user_id,
            safe_original_filename,
            identity_suffix=unique_file_name_suffix or workspace_document_id[:8],
        )

    workspace_temp_file_path = temp_file_path
    temp_file_queued = False
    document_created = False

    if copy_source_file:
        workspace_temp_file_path = _copy_workspace_upload_source(temp_file_path, workspace_file_name)

    try:
        create_document(
            workspace_file_name,
            user_id,
            workspace_document_id,
            num_file_chunks=0,
            status="Queued for processing",
            source_file_path=workspace_temp_file_path,
            origin=origin,
        )
        document_created = True

        document_metadata = get_document_metadata(workspace_document_id, user_id) or {}
        merged_tags = _merge_document_tags(document_metadata.get('tags', []), tags or [])
        for tag in merged_tags:
            get_or_create_tag_definition(user_id, tag, workspace_type='personal')

        update_fields = {
            **(source_metadata or {}),
            "tags": merged_tags,
            "status": "Queued for processing",
            "percentage_complete": 0,
        }
        if ensure_unique_file_name:
            update_fields["source_original_file_name"] = safe_original_filename
            update_fields["chat_upload_workspace_filename"] = workspace_file_name
        update_document(
            document_id=workspace_document_id,
            user_id=user_id,
            **update_fields
        )

        executor = current_app.extensions.get('executor')
        if not executor:
            executor = getattr(current_app, 'executor', None)
        if not executor:
            raise RuntimeError("Background executor is not configured")

        task_kwargs = {
            'document_id': workspace_document_id,
            'user_id': user_id,
            'temp_file_path': workspace_temp_file_path,
            'original_filename': workspace_file_name,
            'extraction_mode_override': extraction_mode_override,
        }
        if get_settings().get("enable_content_screening") is True:
            prepare_document_upload(**task_kwargs)
        if hasattr(executor, 'submit_stored'):
            executor.submit_stored(
                workspace_document_id,
                process_document_upload_background,
                **task_kwargs,
            )
        elif hasattr(executor, 'submit'):
            executor.submit(
                process_document_upload_background,
                **task_kwargs,
            )
        else:
            raise RuntimeError("Background executor does not support task submission")
        temp_file_queued = True

        try:
            from functions_activity_logging import log_document_upload

            file_size = os.path.getsize(workspace_temp_file_path)
            file_ext = os.path.splitext(workspace_file_name)[-1].lower()
            log_document_upload(
                user_id=user_id,
                document_id=workspace_document_id,
                container_type='personal',
                file_size=file_size,
                file_type=file_ext,
            )
        except Exception as log_error:
            debug_print(f"Activity logging error for chat workspace upload: {log_error}")

        return {
            'document_id': workspace_document_id,
            'file_name': workspace_file_name,
            'original_file_name': safe_original_filename,
            'tags': merged_tags,
            'status': 'Queued for processing',
            'percentage_complete': 0,
        }
    except Exception:
        cleanup_document = (
            get_document_metadata(workspace_document_id, user_id)
            if document_created and not temp_file_queued else None
        )
        if cleanup_document and SCREENING_FIELD not in cleanup_document:
            try:
                cosmos_user_documents_container.delete_item(
                    item=workspace_document_id,
                    partition_key=workspace_document_id,
                )
                delete_document_access_index_for_document_fail_open(
                    {
                        'id': workspace_document_id,
                        'user_id': user_id,
                    },
                    operation='queued_personal_document_cleanup',
                )
            except Exception as cleanup_error:
                debug_print(f"Failed to clean up queued workspace document metadata: {cleanup_error}")
        if workspace_temp_file_path and os.path.exists(workspace_temp_file_path) and not temp_file_queued:
            try:
                os.remove(workspace_temp_file_path)
            except Exception as cleanup_error:
                debug_print(f"Failed to clean up queued workspace temp file: {cleanup_error}")
        raise


def queue_group_workspace_upload_from_temp_file(
    *,
    user_id,
    group_id,
    temp_file_path,
    original_filename,
    document_id=None,
    tags=None,
    source_metadata=None,
    copy_source_file=False,
    extraction_mode_override=None,
    ensure_unique_file_name=False,
    unique_file_name_suffix=None,
    origin=None,
):
    if not user_id:
        raise ValueError("user_id is required")
    if not group_id:
        raise ValueError("group_id is required")
    if not temp_file_path or not os.path.exists(temp_file_path):
        raise ValueError("temp_file_path must point to an existing file")

    safe_original_filename = str(original_filename or '').strip()
    if not safe_original_filename:
        raise ValueError("original_filename is required")
    if not allowed_file(safe_original_filename):
        raise ValueError(f"Unsupported workspace file type for {safe_original_filename}")

    workspace_document_id = document_id or str(uuid.uuid4())
    workspace_file_name = safe_original_filename
    if ensure_unique_file_name:
        workspace_file_name = resolve_unique_group_workspace_file_name(
            group_id,
            safe_original_filename,
            identity_suffix=unique_file_name_suffix or workspace_document_id[:8],
        )

    workspace_temp_file_path = temp_file_path
    temp_file_queued = False
    document_created = False

    if copy_source_file:
        workspace_temp_file_path = _copy_workspace_upload_source(temp_file_path, workspace_file_name)

    try:
        create_document(
            workspace_file_name,
            user_id,
            workspace_document_id,
            num_file_chunks=0,
            status="Queued for processing",
            group_id=group_id,
            source_file_path=workspace_temp_file_path,
            origin=origin,
        )
        document_created = True

        document_metadata = get_document_metadata(workspace_document_id, user_id, group_id=group_id) or {}
        merged_tags = _merge_document_tags(document_metadata.get('tags', []), tags or [])
        for tag in merged_tags:
            get_or_create_tag_definition(
                user_id,
                tag,
                workspace_type='group',
                group_id=group_id,
            )

        update_fields = {
            **(source_metadata or {}),
            "tags": merged_tags,
            "status": "Queued for processing",
            "percentage_complete": 0,
        }
        if ensure_unique_file_name:
            update_fields["source_original_file_name"] = safe_original_filename
            update_fields["chat_upload_workspace_filename"] = workspace_file_name
        update_document(
            document_id=workspace_document_id,
            user_id=user_id,
            group_id=group_id,
            **update_fields,
        )

        executor = current_app.extensions.get('executor')
        if not executor:
            executor = getattr(current_app, 'executor', None)
        if not executor:
            raise RuntimeError("Background executor is not configured")

        task_kwargs = {
            'document_id': workspace_document_id,
            'user_id': user_id,
            'group_id': group_id,
            'temp_file_path': workspace_temp_file_path,
            'original_filename': workspace_file_name,
            'extraction_mode_override': extraction_mode_override,
        }
        if get_settings().get("enable_content_screening") is True:
            prepare_document_upload(**task_kwargs)
        if hasattr(executor, 'submit_stored'):
            executor.submit_stored(
                workspace_document_id,
                process_document_upload_background,
                **task_kwargs,
            )
        elif hasattr(executor, 'submit'):
            executor.submit(
                process_document_upload_background,
                **task_kwargs,
            )
        else:
            raise RuntimeError("Background executor does not support task submission")
        temp_file_queued = True

        try:
            from functions_activity_logging import log_document_upload

            file_size = os.path.getsize(workspace_temp_file_path)
            file_ext = os.path.splitext(workspace_file_name)[-1].lower()
            log_document_upload(
                user_id=user_id,
                document_id=workspace_document_id,
                container_type='group',
                file_size=file_size,
                file_type=file_ext,
            )
        except Exception as log_error:
            debug_print(f"Activity logging error for group chat workspace upload: {log_error}")

        return {
            'document_id': workspace_document_id,
            'file_name': workspace_file_name,
            'original_file_name': safe_original_filename,
            'group_id': group_id,
            'tags': merged_tags,
            'status': 'Queued for processing',
            'percentage_complete': 0,
        }
    except Exception:
        cleanup_document = (
            get_document_metadata(workspace_document_id, user_id, group_id=group_id)
            if document_created and not temp_file_queued else None
        )
        if cleanup_document and SCREENING_FIELD not in cleanup_document:
            try:
                cosmos_group_documents_container.delete_item(
                    item=workspace_document_id,
                    partition_key=workspace_document_id,
                )
                delete_document_access_index_for_document_fail_open(
                    {
                        'id': workspace_document_id,
                        'group_id': group_id,
                    },
                    operation='queued_group_document_cleanup',
                )
            except Exception as cleanup_error:
                debug_print(f"Failed to clean up queued group workspace document metadata: {cleanup_error}")
        if workspace_temp_file_path and os.path.exists(workspace_temp_file_path) and not temp_file_queued:
            try:
                os.remove(workspace_temp_file_path)
            except Exception as cleanup_error:
                debug_print(f"Failed to clean up queued group workspace temp file: {cleanup_error}")
        raise


def _run_final_metadata_extraction(
    document_id, user_id, total_chunks_saved, enable_extract_meta_data, update_callback,
    group_id=None, public_workspace_id=None, *, operation_guard=None, safe_errors=False,
):
    if total_chunks_saved <= 0:
        update_callback(metadata_extraction_status="empty" if enable_extract_meta_data else "disabled")
        return "skipped_no_chunks"

    if not enable_extract_meta_data:
        update_callback(metadata_extraction_status="disabled")
        return "disabled"

    try:
        update_callback(metadata_extraction_status="running")
        args = _build_document_scope_args(
            document_id,
            user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id
        )
        document_metadata = extract_document_metadata(
            **args, operation_guard=operation_guard, safe_errors=safe_errors,
        )

        if not document_metadata:
            update_callback(metadata_extraction_status="empty")
            return "returned_empty"

        update_fields = {
            key: value
            for key, value in document_metadata.items()
            if not is_effectively_empty(value)
        }

        if update_fields:
            update_fields['metadata_extraction_status'] = "succeeded"
            update_callback(**update_fields)
            return "extracted"

        update_callback(metadata_extraction_status="empty")
        return "no_new_info"
    except Exception as metadata_error:
        log_event(
            "[DOCUMENT_METADATA_EXTRACTION] Final metadata analysis failed.",
            extra={
                "document_id": document_id,
                "group_id": group_id,
                "public_workspace_id": public_workspace_id,
                "error_type": type(metadata_error).__name__,
            },
            level=logging.WARNING,
        )
        update_callback(metadata_extraction_status="failed")
        return "warning"


def _resolve_processing_complete_status(total_chunks_saved, file_ext, image_extensions, tabular_extensions, metadata_extraction_result):
    if total_chunks_saved == 0:
        if file_ext in TEMPLATE_EXTENSIONS:
            return "Processing complete - native Office template retained; no narrative content indexed"
        if file_ext in image_extensions:
            return "Processing complete - no text found in image"
        if file_ext in tabular_extensions:
            return "Processing complete - no data rows found or file empty"
        return "Processing complete - no content indexed"

    if metadata_extraction_result == "extracted":
        return "Processing complete - final metadata extracted"
    if metadata_extraction_result == "no_new_info":
        return "Processing complete - metadata extraction yielded no new info"
    if metadata_extraction_result == "returned_empty":
        return "Processing complete (metadata extraction warning)"
    if metadata_extraction_result == "warning":
        return "Processing complete (metadata extraction warning)"

    return "Processing complete"


def _is_markdown_ordered_dict_mutation_error(exc):
    """Return whether Markdown processing hit the transient OrderedDict mutation failure."""
    return MARKDOWN_ORDERED_DICT_MUTATION_MESSAGE in str(exc or "")


def _process_markdown_with_ordered_dict_retry(processor_args, update_callback):
    """Retry Markdown processing when the parser hits a transient OrderedDict mutation."""
    for attempt in range(MARKDOWN_ORDERED_DICT_RETRY_ATTEMPTS + 1):
        try:
            return process_md(**{k: v for k, v in processor_args.items() if k != "file_ext"})
        except Exception as exc:
            if (
                not _is_markdown_ordered_dict_mutation_error(exc) or
                attempt >= MARKDOWN_ORDERED_DICT_RETRY_ATTEMPTS
            ):
                raise

            retry_number = attempt + 1
            original_filename = processor_args.get("original_filename")
            document_id = processor_args.get("document_id")
            log_event(
                "[DOCUMENTS] Retrying Markdown processing after transient OrderedDict mutation.",
                extra={
                    "document_id": document_id,
                    "file_name": original_filename,
                    "retry_number": retry_number,
                    "max_retries": MARKDOWN_ORDERED_DICT_RETRY_ATTEMPTS,
                    "error_type": type(exc).__name__,
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )
            update_callback(
                status=(
                    "Retrying Markdown processing after a transient parser concurrency error "
                    f"({retry_number}/{MARKDOWN_ORDERED_DICT_RETRY_ATTEMPTS})..."
                )
            )
            time.sleep(MARKDOWN_ORDERED_DICT_RETRY_DELAY_SECONDS * retry_number)

    raise RuntimeError("Markdown processing retry loop exited unexpectedly.")


def process_document_upload_background(
    document_id, user_id, temp_file_path, original_filename, group_id=None, public_workspace_id=None,
    extraction_mode_override=None, *, operation_guard=None, safe_errors=False,
):
    """Keep screened intake private until its complete, revision-bound decision."""
    if operation_guard is not None:
        operation_guard()
    document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
    processor = _process_document_upload_background_impl
    if operation_guard is not None or safe_errors:
        processor = partial(processor, operation_guard=operation_guard, safe_errors=safe_errors)
    if document and document.get(PUBLICATION_BINDING):
        try:
            should_process = begin_publication_processing(document, temp_file_path)
        except (AzureError, OSError, ValueError, RuntimeError) as exc:
            log_event(
                "[SIMPLE_CHAT] Publication native processing could not start",
                extra={"document_id": document_id, "error_type": type(exc).__name__}, level=logging.WARNING,
            )
            if temp_file_path and os.path.exists(temp_file_path):
                os.remove(temp_file_path)
            raise
        if not should_process:
            if temp_file_path and os.path.exists(temp_file_path):
                os.remove(temp_file_path)
            return None
    if document_requires_screening(document, get_settings()):
        return process_screened_upload(
            document_id, user_id, temp_file_path, original_filename,
            processor,
            group_id=group_id, public_workspace_id=public_workspace_id,
            extraction_mode_override=extraction_mode_override,
        )
    if operation_guard is not None or safe_errors:
        return processor(
            document_id, user_id, temp_file_path, original_filename,
            group_id=group_id, public_workspace_id=public_workspace_id,
            extraction_mode_override=extraction_mode_override,
        )
    return _process_document_upload_background_impl(
        document_id, user_id, temp_file_path, original_filename,
        group_id=group_id, public_workspace_id=public_workspace_id,
        extraction_mode_override=extraction_mode_override,
    )


def _publish_screened_document(document, units, scan, actor_id, *, storage):
    from content_screening.publication import publish_document

    return publish_document(document, units, scan, actor_id, storage=storage)


def _get_screening_source_bytes(document):
    from content_screening.publication import source_bytes

    return source_bytes(document)


def _get_screening_existing_chunks(document):
    from content_screening.publication import existing_chunks

    return existing_chunks(document)


def _process_document_upload_background_impl(
    document_id, user_id, temp_file_path, original_filename, group_id=None, public_workspace_id=None,
    extraction_mode_override=None, *, operation_guard=None, safe_errors=False,
):
    """
    Main background task dispatcher for document processing.
    Handles various file types with specific chunking and processing logic.
    Integrates enhanced citations (blob upload) for all supported types.
    """
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None
    settings = get_settings()
    enable_enhanced_citations = settings.get('enable_enhanced_citations', False) # Default to False if missing
    enable_extract_meta_data = settings.get('enable_extract_meta_data', False) # Used by DI flow
    max_file_size_bytes = settings.get('max_file_size_mb', 16) * 1024 * 1024

    # Get allowed extensions from config.py to determine which processing function to call
    tabular_extensions = tuple('.' + ext for ext in TABULAR_EXTENSIONS)
    image_extensions = tuple('.' + ext for ext in IMAGE_EXTENSIONS)
    di_supported_extensions = tuple('.' + ext for ext in DOCUMENT_EXTENSIONS | IMAGE_EXTENSIONS)
    video_extensions = tuple('.' + ext for ext in VIDEO_EXTENSIONS)
    audio_extensions = tuple('.' + ext for ext in AUDIO_EXTENSIONS)
    visio_extensions = tuple('.' + ext for ext in VISIO_EXTENSIONS)
    email_extensions = tuple('.' + ext for ext in EMAIL_EXTENSIONS)
    onenote_extensions = tuple('.' + ext for ext in ONENOTE_EXTENSIONS)

    # --- Define update_document callback wrapper ---
    # This makes it easier to pass the update function to helpers without repeating args
    def update_doc_callback(**kwargs):
        args = {
            "document_id": document_id,
            "user_id": user_id,
            **kwargs  # includes any dynamic update fields
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        if operation_guard is not None or safe_errors:
            _update_document_for_job(**args, operation_guard=operation_guard, safe_errors=safe_errors)
        else:
            update_document(**args)


    total_chunks_saved = 0
    total_embedding_tokens = 0
    embedding_model_name = None
    file_ext = '' # Initialize

    chunk_tracking_token = begin_chunk_tracking()
    try:
        # --- 0. Initial Setup & Validation ---
        if not temp_file_path or not os.path.exists(temp_file_path):
             raise FileNotFoundError(f"Temporary file path not found or invalid: {temp_file_path}")

        file_ext = os.path.splitext(original_filename)[-1].lower()
        if not file_ext:
            raise ValueError("Could not determine file extension from original filename.")

        if not allowed_file(original_filename): # Assuming allowed_file checks the extension
             raise ValueError(f"File type {file_ext} is not allowed.")

        file_size = os.path.getsize(temp_file_path)
        if file_size > max_file_size_bytes:
            raise ValueError(f"File exceeds maximum allowed size ({max_file_size_bytes / (1024*1024):.1f} MB).")

        update_doc_callback(
            status=f"Processing file {original_filename}, type: {file_ext}",
            num_file_chunks=1, indexed_chunk_count_version=0,
        )

        # --- 1. Dispatch to appropriate handler based on file type ---
        # Note: .doc uses the shared document pipeline with OLE extraction, while .docm stays on the direct Word-text path.

        is_group = group_id is not None

        args = {
            "document_id": document_id,
            "user_id": user_id,
            "temp_file_path": temp_file_path,
            "original_filename": original_filename,
            "file_ext": file_ext if file_ext in tabular_extensions or file_ext in di_supported_extensions or file_ext == '.doc' else None,
            "enable_enhanced_citations": enable_enhanced_citations,
            "update_callback": update_doc_callback
        }

        if is_public_workspace:
            args["public_workspace_id"] = public_workspace_id
        elif is_group:
            args["group_id"] = group_id

        processor_args_without_auto_metadata = {
            **args,
            "auto_extract_metadata": False
        }

        if file_ext in TEMPLATE_EXTENSIONS:
            total_chunks_saved, total_embedding_tokens, embedding_model_name = process_office_template(
                **args,
            )
        elif file_ext == '.xsd':
            process_xsd(
                document_id=document_id,
                user_id=user_id,
                temp_file_path=temp_file_path,
                original_filename=original_filename,
                update_callback=update_doc_callback,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )
            total_chunks_saved = 1
        elif file_ext == '.txt':
            result = process_txt(**{k: v for k, v in args.items() if k != "file_ext"})
            # Handle tuple return (chunks, tokens, model_name)
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext == '.xml':
            result = process_xml(**{k: v for k, v in args.items() if k != "file_ext"})
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext in ('.yaml', '.yml'):
            result = process_yaml(**{k: v for k, v in args.items() if k != "file_ext"})
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext == '.log':
            result = process_log(**{k: v for k, v in args.items() if k != "file_ext"})
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext == '.docm':
            result = process_doc(**{k: v for k, v in args.items() if k != "file_ext"})
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext == '.html':
            result = process_html(**{k: v for k, v in processor_args_without_auto_metadata.items() if k != "file_ext"})
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext == '.md':
            result = _process_markdown_with_ordered_dict_retry(
                processor_args_without_auto_metadata,
                update_doc_callback,
            )
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext == '.geojson':
            total_chunks_saved, total_embedding_tokens, embedding_model_name = process_geojson(
                **{k: v for k, v in processor_args_without_auto_metadata.items() if k != "file_ext"}
            )
        elif file_ext == '.json':
            result = process_json(**{k: v for k, v in processor_args_without_auto_metadata.items() if k != "file_ext"})
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext in tabular_extensions:
            result = process_tabular(**processor_args_without_auto_metadata)
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext in visio_extensions:
            result = process_visio(**{k: v for k, v in processor_args_without_auto_metadata.items() if k != "file_ext"})
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext in onenote_extensions:
            total_chunks_saved, total_embedding_tokens, embedding_model_name = process_onenote(
                **{k: v for k, v in processor_args_without_auto_metadata.items() if k != "file_ext"}
            )
        elif file_ext in email_extensions:
            result = process_msg(**{k: v for k, v in processor_args_without_auto_metadata.items() if k != "file_ext"})
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        elif file_ext in video_extensions:
            total_chunks_saved = process_video_document(
                document_id=document_id,
                user_id=user_id,
                temp_file_path=temp_file_path,
                original_filename=original_filename,
                update_callback=update_doc_callback,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                auto_extract_metadata=False
            )
        elif file_ext in audio_extensions:
            total_chunks_saved = process_audio_document(
                document_id=document_id,
                user_id=user_id,
                temp_file_path=temp_file_path,
                original_filename=original_filename,
                update_callback=update_doc_callback,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                auto_extract_metadata=False
            )
        elif file_ext in di_supported_extensions or file_ext == '.doc':
            result = process_di_document(
                **processor_args_without_auto_metadata,
                extraction_mode_override=extraction_mode_override
            )
            # Handle tuple return (chunks, tokens, model_name)
            if isinstance(result, tuple) and len(result) == 3:
                total_chunks_saved, total_embedding_tokens, embedding_model_name = result
            else:
                total_chunks_saved = result
        else:
            raise ValueError(f"Unsupported file type for processing: {file_ext}")


        capture = current_extraction(document_id)
        if capture is not None:
            capture.completed = True
            return {"staged_units": capture.staged_count, "indexed_chunks": 0, "scan_id": capture.scan_id}

        indexed_document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
        if not indexed_document:
            raise ValueError("The processed document is no longer available.")
        total_chunks_saved = _indexed_chunk_count_for_document(indexed_document)

        # --- 2. Final Metadata Extraction and Status Update ---
        if file_ext == '.xsd':
            metadata_extraction_result = "disabled"
        else:
            metadata_extraction_result = _run_final_metadata_extraction(
                document_id,
                user_id,
                total_chunks_saved,
                enable_extract_meta_data,
                update_doc_callback,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                operation_guard=operation_guard,
                safe_errors=safe_errors,
            )

        final_status = _resolve_processing_complete_status(
            total_chunks_saved,
            file_ext,
            image_extensions,
            tabular_extensions,
            metadata_extraction_result
        )
        if file_ext in onenote_extensions:
            final_status += " - OneNote typed text only; images, handwriting, and attachments excluded"

        # Final update uses the total chunks saved across all steps/sheets
        # For DI types, number_of_pages might have been updated during DI processing,
        # but let's ensure the final update reflects the *saved* chunk count accurately.
        # Also update embedding token tracking data
        final_update_args = {
             "num_chunks": total_chunks_saved,
             "indexed_chunk_count_version": indexed_document.get("version") or 1,
             "number_of_pages": total_chunks_saved, # Final count of SAVED chunks
             "status": final_status,
             "percentage_complete": 100,
             "current_file_chunk": None # Clear current chunk tracking
        }

        # Add embedding token data if available
        if total_embedding_tokens > 0:
            final_update_args["embedding_tokens"] = total_embedding_tokens
        if embedding_model_name:
            final_update_args["embedding_model_deployment_name"] = embedding_model_name

        update_doc_callback(**final_update_args)

        final_document_metadata = get_document_metadata(
            document_id=document_id,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id
        )
        if final_document_metadata and final_document_metadata.get(PUBLICATION_BINDING):
            finish_publication_processing(final_document_metadata, indexed_chunks=total_chunks_saved)
        sync_chat_upload_workspace_attachment_status(final_document_metadata)

        print(f"Document {document_id} ({original_filename}) processed successfully with {total_chunks_saved} chunks saved and {total_embedding_tokens} embedding tokens used.")

        # Log document creation transaction to activity_logs container
        try:
            from functions_activity_logging import log_document_creation_transaction, log_token_usage

            # Retrieve final document metadata to capture all extracted fields
            doc_metadata = get_document_metadata(
                document_id=document_id,
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id
            )

            # Determine workspace type
            if public_workspace_id:
                workspace_type = 'public'
            elif group_id:
                workspace_type = 'group'
            else:
                workspace_type = 'personal'

            # Log the transaction with all available metadata
            log_document_creation_transaction(
                user_id=user_id,
                document_id=document_id,
                workspace_type=workspace_type,
                file_name=original_filename,
                file_type=file_ext,
                file_size=file_size,
                page_count=total_chunks_saved,
                embedding_tokens=total_embedding_tokens,
                embedding_model=embedding_model_name,
                version=doc_metadata.get('version') if doc_metadata else None,
                author=(
                    doc_metadata.get('author')
                    or ', '.join(ensure_list(doc_metadata.get('authors')))
                    or None
                ) if doc_metadata else None,
                title=doc_metadata.get('title') if doc_metadata else None,
                subject=doc_metadata.get('subject') if doc_metadata else None,
                publication_date=doc_metadata.get('publication_date') if doc_metadata else None,
                keywords=doc_metadata.get('keywords') if doc_metadata else None,
                abstract=doc_metadata.get('abstract') if doc_metadata else None,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
                additional_metadata={
                    'status': final_status,
                    'upload_date': doc_metadata.get('upload_date') if doc_metadata else None,
                    'document_classification': doc_metadata.get('document_classification') if doc_metadata else None
                }
            )

            # Log embedding token usage separately for easy reporting
            if total_embedding_tokens > 0 and embedding_model_name:
                log_token_usage(
                    user_id=user_id,
                    token_type='embedding',
                    total_tokens=total_embedding_tokens,
                    model=embedding_model_name,
                    workspace_type=workspace_type,
                    document_id=document_id,
                    file_name=original_filename,
                    group_id=group_id,
                    public_workspace_id=public_workspace_id,
                    additional_context={
                        'file_type': file_ext,
                        'page_count': total_chunks_saved
                    }
                )

            # Mark document as logged to activity logs to prevent duplicate migration
            try:
                # All document containers use /id as partition key
                if public_workspace_id:
                    doc_container = cosmos_public_documents_container
                elif group_id:
                    doc_container = cosmos_group_documents_container
                else:
                    doc_container = cosmos_user_documents_container

                # All document containers use document_id (/id) as partition key
                partition_key = document_id

                # Read, update, and upsert the document with the flag
                doc_record = doc_container.read_item(item=document_id, partition_key=partition_key)
                doc_record['added_to_activity_log'] = True
                doc_container.upsert_item(doc_record)
                print(f"✅ Set added_to_activity_log flag for document {document_id}")

            except Exception as flag_error:
                print(f"⚠️  Warning: Failed to set added_to_activity_log flag: {flag_error}")
                # Don't fail if flag setting fails

        except Exception as log_error:
            print(f"Error logging document creation transaction: {log_error}")
            # Don't fail the entire process if logging fails

        # Create notification for document processing completion
        try:
            from functions_notifications import create_notification, create_group_notification, create_public_workspace_notification

            notification_title = f"Document ready: {original_filename}"
            notification_message = f"Your document has been processed successfully with {total_chunks_saved} chunks."

            # Determine workspace type and create appropriate notification
            if public_workspace_id:
                # Notification for all public workspace members
                create_public_workspace_notification(
                    public_workspace_id=public_workspace_id,
                    notification_type='document_processing_complete',
                    title=notification_title,
                    message=notification_message,
                    link_url='/public_directory',
                    link_context={
                        'workspace_type': 'public',
                        'public_workspace_id': public_workspace_id,
                        'document_id': document_id
                    },
                    metadata={
                        'document_id': document_id,
                        'file_name': original_filename,
                        'chunks': total_chunks_saved
                    }
                )
                print(f"📢 Created notification for public workspace {public_workspace_id}")

            elif group_id:
                # Notification for all group members - get group name
                from functions_group import find_group_by_id
                group = find_group_by_id(group_id)
                group_name = group.get('name', 'Unknown Group') if group else 'Unknown Group'

                create_group_notification(
                    group_id=group_id,
                    notification_type='document_processing_complete',
                    title=notification_title,
                    message=f"Document uploaded to {group_name} has been processed successfully with {total_chunks_saved} chunks.",
                    link_url='/group_workspaces',
                    link_context={
                        'workspace_type': 'group',
                        'group_id': group_id,
                        'document_id': document_id
                    },
                    metadata={
                        'document_id': document_id,
                        'file_name': original_filename,
                        'chunks': total_chunks_saved,
                        'group_name': group_name,
                        'group_id': group_id
                    }
                )
                print(f"📢 Created notification for group {group_id} ({group_name})")

            else:
                # Personal notification for the uploader
                create_notification(
                    user_id=user_id,
                    notification_type='document_processing_complete',
                    title=notification_title,
                    message=notification_message,
                    link_url='/workspace',
                    link_context={
                        'workspace_type': 'personal',
                        'document_id': document_id
                    },
                    metadata={
                        'document_id': document_id,
                        'file_name': original_filename,
                        'chunks': total_chunks_saved
                    }
                )
                print(f"📢 Created notification for user {user_id}")

        except Exception as notif_error:
            print(f"⚠️  Warning: Failed to create notification: {notif_error}")
            # Don't fail the entire process if notification creation fails
            print(f"⚠️  Warning: Failed to log document creation transaction: {log_error}")
            # Don't fail the document processing if logging fails

    except Exception as e:
        capture = current_extraction(document_id)
        if capture is not None:
            capture.failure_code = getattr(e, "code", "screening_extraction_failed")
            log_event(
                "[CONTENT_SCREENING] Private extraction failed.",
                extra={"document_id": document_id, "error_type": type(e).__name__},
                level=logging.ERROR,
            )
            raise ScreeningError(code=capture.failure_code) from e
        error_msg = f"Processing failed: {str(e)}"
        print(f"Error processing {document_id} ({original_filename}): {error_msg}")
        _update_failed_document_chunk_count(
            document_id, user_id, update_doc_callback, group_id=group_id, public_workspace_id=public_workspace_id,
        )
        # Attempt to update status to Error
        try:
            update_doc_callback(
                status=f"Error: {error_msg[:250]}", # Limit error message length
                percentage_complete=0 # Indicate failure
            )
            failed_document_metadata = get_document_metadata(
                document_id=document_id,
                user_id=user_id,
                group_id=group_id,
                public_workspace_id=public_workspace_id
            )
            if failed_document_metadata and failed_document_metadata.get(PUBLICATION_BINDING):
                finish_publication_processing(failed_document_metadata, failed=True)
            sync_chat_upload_workspace_attachment_status(failed_document_metadata)
        except Exception as update_e:
            print(f"Critical Error: Failed to update document status to error for {document_id}: {update_e}")
        if safe_errors:
            raise

    finally:
        end_chunk_tracking(chunk_tracking_token)
        # --- 3. Cleanup ---
        # Clean up the original temporary file path regardless of success or failure
        if temp_file_path and os.path.exists(temp_file_path):
            try:
                os.remove(temp_file_path)
                print(f"Cleaned up original temporary file: {temp_file_path}")
            except Exception as cleanup_e:
                 print(f"Warning: Failed to clean up original temp file {temp_file_path}: {cleanup_e}")
    return None

def upgrade_legacy_documents(user_id, group_id=None, public_workspace_id=None):
    """
    Finds all user or group docs missing percentage_complete
    and backfills them with the new fields.
    Returns the number of docs updated.
    """
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    # Choose the correct container and query parameters
    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
    elif is_group:
        cosmos_container = cosmos_group_documents_container
    else:
        cosmos_container = cosmos_user_documents_container

    if is_public_workspace:
        query = """
            SELECT *
            FROM c
            WHERE c.public_workspace_id = @owner
              AND NOT IS_DEFINED(c.percentage_complete)
        """
        parameters = [
            {"name": "@owner", "value": public_workspace_id}
        ]
    elif is_group:
        query = """
            SELECT *
            FROM c
            WHERE c.group_id = @owner
              AND NOT IS_DEFINED(c.percentage_complete)
        """
        parameters = [
            {"name": "@owner", "value": group_id}
        ]
    else:
        query = """
            SELECT *
            FROM c
            WHERE c.user_id = @owner
              AND NOT IS_DEFINED(c.percentage_complete)
        """
        parameters = [
            {"name": "@owner", "value": user_id}
        ]

    # Fetch all legacy docs
    legacy_docs = list(
        cosmos_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True
        )
    )

    for doc in legacy_docs:
        # Build the patch arguments
        # Always include document_id first
        if is_group:
            # Group document
            update_document(
                document_id=doc["id"],
                group_id=group_id,
                user_id=user_id,
                status="Processing complete",
                percentage_complete=100,
                num_chunks=doc.get("number_of_pages", doc.get("num_chunks", 1)),
                number_of_pages=doc.get("number_of_pages", doc.get("num_chunks", 1)),
                current_file_chunk=doc.get("num_chunks", 1),
                num_file_chunks=1,
                enhanced_citations=False,
                document_classification="None",
                title="",
                authors=[],
                organization="",
                publication_date="",
                keywords=[],
                abstract="",
                shared_group_ids=[]
            )
        else:
            # Personal document
            update_document(
                document_id=doc["id"],
                user_id=user_id,
                status="Processing complete",
                percentage_complete=100,
                num_chunks=doc.get("number_of_pages", doc.get("num_chunks", 1)),
                number_of_pages=doc.get("number_of_pages", doc.get("num_chunks", 1)),
                current_file_chunk=doc.get("num_chunks", 1),
                num_file_chunks=1,
                enhanced_citations=False,
                document_classification="None",
                title="",
                authors=[],
                organization="",
                publication_date="",
                keywords=[],
                abstract="",
                shared_user_ids=[]
            )

    return len(legacy_docs)

def share_document_with_user(document_id, owner_user_id, target_user_id):
    """
    Share a personal document with another user by adding them to shared_user_ids as 'oid,not_approved'.
    Only the document owner can share documents.
    Returns True if successful, False if document not found or access denied.
    """
    try:
        # Get the document to verify ownership and current state
        document_item = cosmos_user_documents_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        # Verify the requesting user is the owner
        if document_item.get('user_id') != owner_user_id:
            raise Exception("Only document owner can share documents")

        # Initialize shared_user_ids if it doesn't exist
        shared_user_ids = document_item.get('shared_user_ids', [])

        # Check if already shared (by OID, regardless of approval status)
        already_shared = any(entry.startswith(f"{target_user_id},") for entry in shared_user_ids)
        if not already_shared:
            shared_user_ids.append(f"{target_user_id},not_approved")
            document_item['shared_user_ids'] = shared_user_ids
            document_item['last_updated'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

            # Update the document
            _upsert_document_and_sync_access_index(
                cosmos_user_documents_container,
                document_item,
                operation='document_shared_with_user',
            )

            # A pending share grants no search access yet, so projecting it is best effort. The
            # approval projects the whole list again before it is saved.
            try:
                project_fields_to_document_chunks(
                    document_id,
                    {'shared_user_ids': shared_user_ids},
                    owner_user_id,
                )
            except Exception as e:
                log_event(
                    "[DOCUMENT_SEARCH_SYNC] Projecting a pending share to search chunks failed; the share is saved.",
                    extra={'document_id': document_id, 'error_type': type(e).__name__},
                    level=logging.WARNING,
                )

            return True

        return True  # Already shared

    except CosmosResourceNotFoundError:
        return False
    except Exception as e:
        print(f"Error sharing document {document_id}: {e}")
        return False

def unshare_document_from_user(document_id, owner_user_id, target_user_id):
    """
    Remove a user from a document's shared_user_ids list.
    Only the document owner can unshare documents, OR users can remove themselves.
    Returns True if successful, False if document not found or access denied.
    """
    try:
        # Get the document to verify ownership and current state
        document_item = cosmos_user_documents_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        # Verify the requesting user is the owner OR the user is removing themselves
        actual_owner_id = document_item.get('user_id')
        is_owner = actual_owner_id == owner_user_id
        is_self_removal = owner_user_id == target_user_id

        if not is_owner and not is_self_removal:
            raise Exception("Only document owner can unshare documents, or users can remove themselves")

        # Get current shared_user_ids
        shared_user_ids = document_item.get('shared_user_ids', [])

        # Remove all entries for the target user (by oid prefix)
        new_shared_user_ids = [entry for entry in shared_user_ids if not entry.startswith(f"{target_user_id},")]
        if len(new_shared_user_ids) != len(shared_user_ids):
            # A revoked user must never retain search access after the API reports success.
            # Update every chunk projection before committing the authoritative Cosmos ACL.
            project_document_acl_to_chunks(
                document_id,
                {'shared_user_ids': new_shared_user_ids},
                actual_owner_id,
            )

            document_item['shared_user_ids'] = new_shared_user_ids
            document_item['last_updated'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            _upsert_document_and_sync_access_index(
                cosmos_user_documents_container,
                document_item,
                operation='document_unshared_from_user',
            )

        return True

    except CosmosResourceNotFoundError:
        return False
    except (DocumentSearchAclProjectionDeferredError, DocumentSearchAclProjectionError):
        raise
    except Exception as e:
        print(f"Error unsharing document {document_id}: {e}")
        return False

def get_shared_users_for_document(document_id, owner_user_id):
    """
    Get the list of users a document is shared with, including approval status.
    Only the document owner can view this information.
    Returns list of dicts: [{'id': oid, 'approval_status': status}, ...] or None if not found/access denied.
    """
    try:
        # Get the document to verify ownership
        document_item = cosmos_user_documents_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        # Verify the requesting user is the owner
        if document_item.get('user_id') != owner_user_id:
            return None

        shared_user_ids = document_item.get('shared_user_ids', [])
        result = []
        for entry in shared_user_ids:
            if ',' in entry:
                oid, status = entry.split(',', 1)
                result.append({'id': oid, 'approval_status': status})
            else:
                result.append({'id': entry, 'approval_status': 'unknown'})
        return result

    except CosmosResourceNotFoundError:
        return None
    except Exception as e:
        print(f"Error getting shared users for document {document_id}: {e}")
        return None

def is_document_shared_with_user(document_id, user_id):
    """
    Check if a document is shared with a specific user (approved only).
    Returns True if the user has access (owner or shared and approved), False otherwise.
    """
    try:
        # Get the document
        document_item = cosmos_user_documents_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        # Check if user is owner
        if document_item.get('user_id') == user_id:
            return True

        # Check if user is in shared list with approved status
        shared_user_ids = document_item.get('shared_user_ids', [])
        return any(entry == f"{user_id},approved" for entry in shared_user_ids)

    except CosmosResourceNotFoundError:
        return False
    except Exception as e:
        print(f"Error checking document access for {document_id}: {e}")
        return False

def get_documents_shared_with_user(user_id):
    """
    Get all documents that are shared with a specific user (not owned by them, and approved).
    Returns list of document metadata or empty list.
    """
    try:
        # Since we can't filter on substring in ARRAY_CONTAINS, fetch all docs and filter in Python
        query = """
            SELECT *
            FROM c
            WHERE c.user_id != @user_id
        """
        parameters = [
            {"name": "@user_id", "value": user_id}
        ]

        documents = list(
            cosmos_user_documents_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )

        # Only include docs where shared_user_ids contains "{user_id},approved"
        filtered_docs = []
        for doc in documents:
            shared_user_ids = doc.get('shared_user_ids', [])
            if any(entry == f"{user_id},approved" for entry in shared_user_ids):
                filtered_docs.append(doc)

        # Get latest versions only
        latest_documents = {}
        for doc in filtered_docs:
            file_name = doc['file_name']
            if file_name not in latest_documents or doc['version'] > latest_documents[file_name]['version']:
                latest_documents[file_name] = doc

        return list(latest_documents.values())

    except Exception as e:
        print(f"Error getting documents shared with user {user_id}: {e}")
        return []

def share_document_with_group(document_id, owner_group_id, target_group_id):
    """
    Share a group document with another group by adding them to shared_group_ids.
    Only the document owning group can share documents.
    Returns True if successful, False if document not found or access denied.
    """
    try:
        # Get the document to verify ownership and current state
        document_item = cosmos_group_documents_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        # Verify the requesting group is the owner
        if document_item.get('group_id') != owner_group_id:
            raise Exception("Only document owning group can share documents")

        # Initialize shared_group_ids if it doesn't exist
        shared_group_ids = document_item.get('shared_group_ids', [])

        # Check if already shared (by group OID, regardless of approval status)
        already_shared = any(entry.startswith(f"{target_group_id},") for entry in shared_group_ids)
        if not already_shared:
            shared_group_ids.append(f"{target_group_id},not_approved")
            document_item['shared_group_ids'] = shared_group_ids
            document_item['last_updated'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

            # Update the document
            _upsert_document_and_sync_access_index(
                cosmos_group_documents_container,
                document_item,
                operation='document_shared_with_group',
            )
            return True

        return True  # Already shared

    except CosmosResourceNotFoundError:
        return False
    except Exception as e:
        print(f"Error sharing document {document_id} with group: {e}")
        return False

def unshare_document_from_group(document_id, owner_group_id, target_group_id):
    """
    Remove a group from a document's shared_group_ids list.
    Only the document owning group can unshare documents.
    Returns True if successful, False if document not found or access denied.
    """
    try:
        # Get the document to verify ownership and current state
        document_item = cosmos_group_documents_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        # Verify the requesting group is the owner
        if document_item.get('group_id') != owner_group_id:
            raise Exception("Only document owning group can unshare documents")

        # Get current shared_group_ids
        shared_group_ids = document_item.get('shared_group_ids', [])

        # Remove target group if they are in the list
        # Remove all entries for the target group (by oid prefix)
        new_shared_group_ids = [entry for entry in shared_group_ids if not entry.startswith(f"{target_group_id},")]
        if len(new_shared_group_ids) != len(shared_group_ids):
            document_item['shared_group_ids'] = new_shared_group_ids
            document_item['last_updated'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

            # Update the document
            _upsert_document_and_sync_access_index(
                cosmos_group_documents_container,
                document_item,
                operation='document_unshared_from_group',
            )

        return True

    except CosmosResourceNotFoundError:
        return False
    except Exception as e:
        print(f"Error unsharing document {document_id} from group: {e}")
        return False

def get_shared_groups_for_document(document_id, owner_group_id):
    """
    Get the list of groups a document is shared with.
    Only the document owning group can view this information.
    Returns list of group IDs or None if document not found or access denied.
    """
    try:
        # Get the document to verify ownership
        document_item = cosmos_group_documents_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        # Verify the requesting group is the owner
        if document_item.get('group_id') != owner_group_id:
            return None

        return document_item.get('shared_group_ids', [])

    except CosmosResourceNotFoundError:
        return None
    except Exception as e:
        print(f"Error getting shared groups for document {document_id}: {e}")
        return None

def is_document_shared_with_group(document_id, group_id):
    """
    Check if a document is shared with a specific group.
    Returns True if the group has access (owner or shared), False otherwise.
    """
    try:
        # Get the document
        document_item = cosmos_group_documents_container.read_item(
            item=document_id,
            partition_key=document_id
        )

        # Check if group is owner
        if document_item.get('group_id') == group_id:
            return True

        # Check if group is in shared list
        shared_group_ids = document_item.get('shared_group_ids', [])

        # Only allow access if group is owner or in shared_group_ids as approved
        return any(entry == f"{group_id},approved" for entry in shared_group_ids)

    except CosmosResourceNotFoundError:
        return False
    except Exception as e:
        print(f"Error checking document access for group {group_id} on document {document_id}: {e}")
        return False

def get_documents_shared_with_group(group_id):
    """
    Get all documents that are shared with a specific group (not owned by them).
    Returns list of document metadata or empty list.
    """
    try:
        query = """
            SELECT *
            FROM c
            WHERE (
                    ARRAY_CONTAINS(c.shared_group_ids, @group_id)
                    OR ARRAY_CONTAINS(c.shared_group_ids, @group_id_approved)
                )
                AND c.group_id != @group_id
        """
        parameters = [
            {"name": "@group_id", "value": group_id},
            {"name": "@group_id_approved", "value": f"{group_id},approved"}
        ]

        documents = list(
            cosmos_group_documents_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )

        # Get latest versions only
        latest_documents = {}
        for doc in documents:
            file_name = doc['file_name']
            if file_name not in latest_documents or doc['version'] > latest_documents[file_name]['version']:
                latest_documents[file_name] = doc

        return list(latest_documents.values())

    except Exception as e:
        print(f"Error getting documents shared with group {group_id}: {e}")
        return []


# ============= TAG MANAGEMENT FUNCTIONS =============

def normalize_tag(tag):
    """
    Normalize a tag by trimming whitespace and converting to lowercase.
    Returns normalized tag string.
    """
    if not isinstance(tag, str):
        return ""
    return tag.strip().lower()


def validate_tags(tags):
    """
    Validate an array of tags.
    Returns (is_valid, error_message, normalized_tags)

    Rules:
    - Max 50 characters per tag
    - Alphanumeric + hyphens/underscores only
    - No empty tags
    - Case-insensitive uniqueness
    """
    if not isinstance(tags, list):
        return False, "Tags must be an array", []

    normalized = []
    seen = set()

    for tag in tags:
        if not isinstance(tag, str):
            return False, "All tags must be strings", []

        normalized_tag = normalize_tag(tag)

        if not normalized_tag:
            continue  # Skip empty tags

        if len(normalized_tag) > 50:
            return False, f"Tag '{normalized_tag}' exceeds 50 characters", []

        # Check alphanumeric + hyphens/underscores
        import re
        if not re.match(r'^[a-z0-9_-]+$', normalized_tag):
            return False, f"Tag '{normalized_tag}' contains invalid characters (only alphanumeric, hyphens, and underscores allowed)", []

        # Check for duplicates
        if normalized_tag in seen:
            continue  # Skip duplicate

        seen.add(normalized_tag)
        normalized.append(normalized_tag)

    return True, None, normalized


def sanitize_tags_for_filter(raw_tags):
    """
    Sanitize and validate tags for use in filter/query operations.
    Silently skips invalid tags since they can never match stored tags.

    Args:
        raw_tags: Either a comma-separated string or a list of strings
    Returns:
        List of valid, normalized tag strings matching ^[a-z0-9_-]+$
    """
    import re

    if isinstance(raw_tags, str):
        candidates = [t.strip() for t in raw_tags.split(',') if t.strip()]
    elif isinstance(raw_tags, list):
        candidates = [t for t in raw_tags if isinstance(t, str)]
    else:
        return []

    valid_tags = []
    seen = set()

    for tag in candidates:
        normalized = normalize_tag(tag)
        if not normalized:
            continue
        if not re.match(r'^[a-z0-9_-]+$', normalized):
            continue
        if len(normalized) > 50:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        valid_tags.append(normalized)

    return valid_tags


def normalize_tag_color(color):
    """
    Normalize a tag color to a canonical 6-digit lowercase hex code.
    Returns None for invalid values.
    """
    if not isinstance(color, str):
        return None

    normalized_color = color.strip()
    if not normalized_color:
        return None

    if not TAG_COLOR_PATTERN.fullmatch(normalized_color):
        return None

    if not normalized_color.startswith('#'):
        normalized_color = f'#{normalized_color}'

    if len(normalized_color) == 4:
        normalized_color = '#' + ''.join(component * 2 for component in normalized_color[1:])

    return normalized_color.lower()


def get_safe_tag_color(color, tag_name):
    """
    Return a normalized tag color or the deterministic default for the tag.
    """
    normalized_color = normalize_tag_color(color)
    if normalized_color:
        return normalized_color

    safe_tag_name = normalize_tag(tag_name) or str(tag_name or '')
    return get_default_tag_color(safe_tag_name)


def validate_tag_color(color, tag_name):
    """
    Validate a requested tag color.
    Returns (is_valid, error_message, normalized_color).
    Missing colors resolve to the deterministic default for the tag.
    """
    if color is None:
        return True, None, get_safe_tag_color(None, tag_name)

    normalized_color = normalize_tag_color(color)
    if not normalized_color:
        return False, 'Tag color must be a valid 3- or 6-digit hex color', None

    return True, None, normalized_color


def get_workspace_tag_definitions(user_id, group_id=None, public_workspace_id=None):
    """Return tag definition metadata for a personal, group, or public workspace."""
    # Local imports avoid circular initialization with workspace/settings helpers.
    if public_workspace_id is not None:
        from functions_public_workspaces import find_public_workspace_by_id
        ws_doc = find_public_workspace_by_id(public_workspace_id)
        workspace_tag_defs = (ws_doc or {}).get('tag_definitions', {})
    elif group_id is not None:
        from functions_group import find_group_by_id
        group_doc = find_group_by_id(group_id)
        workspace_tag_defs = (group_doc or {}).get('tag_definitions', {})
    else:
        from functions_settings import get_user_settings
        user_settings = get_user_settings(user_id)
        settings_dict = user_settings.get('settings', {})
        tag_definitions = settings_dict.get('tag_definitions', {})
        workspace_tag_defs = tag_definitions.get('personal', {})

    return workspace_tag_defs if isinstance(workspace_tag_defs, dict) else {}


def build_workspace_tags_from_counts(tag_counts, user_id, group_id=None, public_workspace_id=None):
    """
    Merge normalized tag counts with workspace tag definitions and safe colors.
    Returns: [{'name': 'tag1', 'count': 5, 'color': '#3b82f6'}, ...]
    """
    normalized_counts = {}
    for tag_name, count in (tag_counts or {}).items():
        normalized_tag = normalize_tag(tag_name)
        if not normalized_tag:
            continue
        try:
            normalized_count = int(count or 0)
        except (TypeError, ValueError):
            normalized_count = 0
        normalized_counts[normalized_tag] = normalized_counts.get(normalized_tag, 0) + normalized_count

    workspace_tag_defs = get_workspace_tag_definitions(
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )

    results = []
    for tag_name, count in normalized_counts.items():
        tag_def = workspace_tag_defs.get(tag_name, {})
        if not isinstance(tag_def, dict):
            tag_def = {}
        results.append({
            'name': tag_name,
            'count': count,
            'color': get_safe_tag_color(tag_def.get('color'), tag_name)
        })

    for tag_name, tag_def in workspace_tag_defs.items():
        normalized_tag = normalize_tag(tag_name)
        if not normalized_tag or normalized_tag in normalized_counts:
            continue
        if not isinstance(tag_def, dict):
            tag_def = {}
        results.append({
            'name': normalized_tag,
            'count': 0,
            'color': get_safe_tag_color(tag_def.get('color'), tag_name)
        })

    results.sort(key=lambda x: (-x['count'], x['name']))
    return results


def get_workspace_tags(user_id, group_id=None, public_workspace_id=None):
    """
    Get all unique tags used in a workspace with document counts.
    Returns: [{'name': 'tag1', 'count': 5, 'color': '#3b82f6'}, ...]
    """
    is_group = group_id is not None
    is_public_workspace = public_workspace_id is not None

    # Choose the correct container
    if is_public_workspace:
        cosmos_container = cosmos_public_documents_container
        partition_key = public_workspace_id
    elif is_group:
        cosmos_container = cosmos_group_documents_container
        partition_key = group_id
    else:
        cosmos_container = cosmos_user_documents_container
        partition_key = user_id

    try:
        # Query documents with enough metadata to collapse revisions to the current version.
        if is_public_workspace:
            query = """
                SELECT c.id, c.file_name, c.version, c._ts, c.upload_date, c.tags, c.revision_family_id, c.is_current_version
                FROM c
                WHERE c.public_workspace_id = @partition_key
                    AND IS_DEFINED(c.tags)
                    AND ARRAY_LENGTH(c.tags) > 0
            """
        elif is_group:
            query = """
                SELECT c.id, c.file_name, c.version, c._ts, c.upload_date, c.tags, c.revision_family_id, c.is_current_version, c.group_id
                FROM c
                WHERE c.group_id = @partition_key
                    AND IS_DEFINED(c.tags)
                    AND ARRAY_LENGTH(c.tags) > 0
            """
        else:
            query = """
                SELECT c.id, c.file_name, c.version, c._ts, c.upload_date, c.tags, c.revision_family_id, c.is_current_version, c.user_id
                FROM c
                WHERE c.user_id = @partition_key
                    AND IS_DEFINED(c.tags)
                    AND ARRAY_LENGTH(c.tags) > 0
            """

        parameters = [{"name": "@partition_key", "value": partition_key}]

        documents = list(
            cosmos_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )

        documents = select_current_documents(documents)

        # Count tag occurrences on current revisions only.
        tag_counts = {}
        for doc in documents:
            for tag in doc.get('tags', []):
                normalized_tag = normalize_tag(tag)
                if normalized_tag:
                    tag_counts[normalized_tag] = tag_counts.get(normalized_tag, 0) + 1

        return build_workspace_tags_from_counts(
            tag_counts,
            user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )

    except Exception as e:
        print(f"Error getting workspace tags: {e}")
        return []


def get_default_tag_color(tag_name):
    """
    Generate a consistent color for a tag based on its name.
    Uses a predefined color palette and hashes the tag name.
    """
    color_palette = [
        '#3b82f6',  # blue
        '#10b981',  # green
        '#f59e0b',  # amber
        '#ef4444',  # red
        '#8b5cf6',  # purple
        '#ec4899',  # pink
        '#06b6d4',  # cyan
        '#84cc16',  # lime
        '#f97316',  # orange
        '#6366f1',  # indigo
    ]

    # Simple hash function to pick color consistently
    hash_val = sum(ord(c) for c in tag_name)
    color_index = hash_val % len(color_palette)
    return color_palette[color_index]


class _GroupTagDefinitionPresent(Exception):
    """The group's current copy already has the definition; carries it, so nothing is written."""

    def __init__(self, definition):
        super().__init__("The group already has this tag definition.")
        self.definition = definition


class _PublicTagDefinitionPresent(Exception):
    """The public workspace's current copy already has the definition; carries it, so nothing is written."""

    def __init__(self, definition):
        super().__init__("The public workspace already has this tag definition.")
        self.definition = definition


def get_or_create_tag_definition(user_id, tag_name, workspace_type='personal', color=None, group_id=None, public_workspace_id=None):
    """
    Get or create a tag definition.
    For personal: stored in user settings.
    For group: stored on the group Cosmos record.
    For public: stored on the public workspace Cosmos record.

    Args:
        user_id: User ID
        tag_name: Normalized tag name
        workspace_type: 'personal', 'group', or 'public'
        color: Optional hex color code
        group_id: Group ID (required when workspace_type='group')
        public_workspace_id: Public workspace ID (required when workspace_type='public')

    Returns:
        Tag definition dict with color
    """
    from datetime import datetime, timezone

    safe_color = get_safe_tag_color(color, tag_name)

    if workspace_type == 'group' and group_id:
        from functions_group import (
            GroupDocumentWriteConflict,
            find_group_by_id,
            update_group_document_with_etag_guard,
        )
        group_doc = find_group_by_id(group_id)
        if not group_doc:
            return {'color': safe_color}
        tag_defs = group_doc.get('tag_definitions', {})
        if tag_name not in tag_defs:
            # Added to the group's current copy, and only while that copy still lacks it:
            # a definition added meanwhile is kept, not replaced, nothing else on the
            # group is restored from the copy read above, and a group deleted meanwhile
            # is not recreated. A group that keeps changing is left without it; the
            # colour answered is the same either way.
            created_at = datetime.now(timezone.utc).isoformat()

            def add_definition(fresh):
                fresh_defs = fresh.get('tag_definitions') or {}
                if tag_name in fresh_defs:
                    raise _GroupTagDefinitionPresent(fresh_defs[tag_name])
                fresh_defs[tag_name] = {
                    'color': safe_color,
                    'created_at': created_at
                }
                fresh['tag_definitions'] = fresh_defs
                return fresh

            try:
                group_doc = update_group_document_with_etag_guard(group_id, add_definition, cache_reason=None)
            except _GroupTagDefinitionPresent as present:
                group_doc = {'tag_definitions': {tag_name: present.definition}}
            except GroupDocumentWriteConflict:
                log_event(
                    "[CREATE_TAG] A group tag definition was not saved because the group kept changing.",
                    level=logging.WARNING,
                )
                return {'color': safe_color}
            if not group_doc:
                return {'color': safe_color}
            tag_defs = group_doc.get('tag_definitions') or {}
        stored_tag_def = dict(tag_defs[tag_name])
        stored_tag_def['color'] = get_safe_tag_color(stored_tag_def.get('color'), tag_name)
        return stored_tag_def
    elif workspace_type == 'public' and public_workspace_id:
        from functions_public_workspaces import (
            PublicWorkspaceDocumentWriteConflict,
            find_public_workspace_by_id,
            update_public_workspace_document_with_etag_guard,
        )
        ws_doc = find_public_workspace_by_id(public_workspace_id)
        if not ws_doc:
            return {'color': safe_color}
        tag_defs = ws_doc.get('tag_definitions', {})
        if tag_name not in tag_defs:
            # Added to the workspace's current copy, and only while that copy still lacks
            # it: a definition added meanwhile is kept, not replaced, nothing else on the
            # workspace is restored from the copy read above, and a workspace deleted
            # meanwhile is not recreated. A workspace that keeps changing is left without
            # it; the colour answered is the same either way.
            created_at = datetime.now(timezone.utc).isoformat()

            def add_definition(fresh):
                fresh_defs = fresh.get('tag_definitions') or {}
                if tag_name in fresh_defs:
                    raise _PublicTagDefinitionPresent(fresh_defs[tag_name])
                fresh_defs[tag_name] = {
                    'color': safe_color,
                    'created_at': created_at
                }
                fresh['tag_definitions'] = fresh_defs
                return fresh

            try:
                ws_doc = update_public_workspace_document_with_etag_guard(
                    public_workspace_id, add_definition, cache_reason=None
                )
            except _PublicTagDefinitionPresent as present:
                ws_doc = {'tag_definitions': {tag_name: present.definition}}
            except PublicWorkspaceDocumentWriteConflict:
                log_event(
                    "[PUBLIC_DOCUMENTS] A public workspace tag definition was not saved because the workspace kept changing.",
                    level=logging.WARNING,
                )
                return {'color': safe_color}
            if not ws_doc:
                return {'color': safe_color}
            tag_defs = ws_doc.get('tag_definitions') or {}
        stored_tag_def = dict(tag_defs[tag_name])
        stored_tag_def['color'] = get_safe_tag_color(stored_tag_def.get('color'), tag_name)
        return stored_tag_def
    else:
        # Personal: store in user settings
        from functions_settings import get_user_settings, update_user_settings

        user_settings = get_user_settings(user_id)
        settings_dict = user_settings.get('settings', {})
        tag_definitions = settings_dict.get('tag_definitions', {})

        if 'personal' not in tag_definitions:
            tag_definitions['personal'] = {}

        workspace_tags = tag_definitions['personal']

        if tag_name not in workspace_tags:
            workspace_tags[tag_name] = {
                'color': safe_color,
                'created_at': datetime.now(timezone.utc).isoformat()
            }
            update_user_settings(user_id, {'tag_definitions': tag_definitions})

        stored_tag_def = dict(workspace_tags[tag_name])
        stored_tag_def['color'] = get_safe_tag_color(stored_tag_def.get('color'), tag_name)
        return stored_tag_def


def propagate_tags_to_blob_metadata(document_id, tags, user_id, group_id=None, public_workspace_id=None):
    """Mirror a document's tags into its source blob's metadata when enhanced citations is enabled.

    Tags are stored as a comma-separated string. The search metadata sync worker calls this after
    it projects tags to the search chunks. Nothing reads these tags back, so the refresh is best
    effort: it logs a failure and returns False instead of raising. The write is conditioned on the
    blob ETag it just read, so it never overwrites the metadata of a concurrent blob replacement.
    Returns True when the blob metadata was written.
    """
    try:
        settings = get_settings()
        if not settings.get('enable_enhanced_citations', False):
            return False

        if public_workspace_id is not None:
            cosmos_container = cosmos_public_documents_container
        elif group_id is not None:
            cosmos_container = cosmos_group_documents_container
        else:
            cosmos_container = cosmos_user_documents_container

        doc_item = cosmos_container.read_item(document_id, partition_key=document_id)
        if (
            (group_id is not None and doc_item.get("group_id") != group_id)
            or (public_workspace_id is not None and doc_item.get("public_workspace_id") != public_workspace_id)
        ):
            return False
        if SCREENING_FIELD in doc_item:
            # A screened release pins its blob by ETag and content hash. Rewriting the blob's
            # metadata would make the released file unreadable, so tags stay in Cosmos and Search.
            return False
        if not _has_persisted_blob_reference(doc_item) and not doc_item.get("enhanced_citations"):
            return False
        storage_account_container_name, blob_path = get_document_blob_storage_info(
            doc_item,
            user_id=user_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
        blob_service_client = CLIENTS.get("storage_account_office_docs_client")
        if not blob_path or not blob_service_client:
            return False

        blob_client = blob_service_client.get_blob_client(
            container=storage_account_container_name,
            blob=blob_path
        )
        if not blob_client.exists():
            return False

        properties = blob_client.get_blob_properties()
        existing_metadata = dict(properties.metadata) if properties.metadata else {}
        existing_metadata['document_tags'] = ','.join(tags) if tags else ''
        blob_client.set_blob_metadata(
            metadata=existing_metadata, etag=properties.etag, match_condition=MatchConditions.IfNotModified,
        )
        return True

    except Exception as e:
        log_event(
            "[DOCUMENT_SEARCH_SYNC] Document tags were saved, but the source blob's tag metadata was not refreshed.",
            extra={"document_id": document_id, "exception_type": type(e).__name__},
            level=logging.WARNING,
        )
        return False
