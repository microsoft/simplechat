# functions_tabular_generated_exports.py
"""Durable background runs for large tabular generated exports."""

import asyncio
from collections import Counter, deque
from copy import deepcopy
import csv
import heapq
import hashlib
import html
import io
import json
import logging
import math
import os
import re
import socket
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape as escape_xml_text

import pandas
from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError
from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError
from flask import current_app, has_app_context
from semantic_kernel.connectors.ai.open_ai.prompt_execution_settings.azure_chat_prompt_execution_settings import AzureChatPromptExecutionSettings
from semantic_kernel.contents.chat_history import ChatHistory as SKChatHistory
from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin
from excel_workbook_reader import EXCEL_WORKBOOK_SCHEMA_VERSION, ExcelWorkbookReader

from blob_container_readiness import (
    BlobContainerUnavailableError,
    STORAGE_FAILURE_CODE,
    STORAGE_FAILURE_MESSAGE,
    write_blob_with_container_recovery,
)
from content_screening.access import (
    PROVENANCE_FIELD,
    assert_blob_available,
    assert_evidence_available,
    current_request_source_provenance,
    guard_chat_service,
)
from content_screening.contracts import ScreeningError
from config import (
    CLIENTS,
    TABULAR_EXTENSIONS,
    cosmos_conversations_container,
    cosmos_orchestration_runs_container,
    cosmos_tabular_export_runs_container,
    storage_account_group_documents_container_name,
    storage_account_personal_chat_container_name,
    storage_account_public_documents_container_name,
    storage_account_user_documents_container_name,
)
from functions_appinsights import log_event
from functions_analysis_deliverables import (
    ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS,
    ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT,
    ANALYSIS_ARTIFACT_ROLE_SUPPORTING_OUTPUT,
    ANALYSIS_DELIVERABLE_MAX_ARTIFACT_ID_LENGTH,
    ANALYSIS_DELIVERABLE_MAX_ARTIFACTS,
    build_analysis_deliverable_contract,
    is_analysis_internal_lineage_field,
    project_structured_deliverable_row,
    validate_analysis_artifact_set,
)
from functions_assistant_table_exports import build_safe_csv_headers, neutralize_csv_spreadsheet_formula
from functions_tabular_transformations import (
    TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC,
    TABULAR_TRANSFORMATION_SPEC_VERSION,
    evaluate_tabular_transformation_row,
    get_tabular_transformation_model_fields,
    is_tabular_transformation_deterministic_only,
    normalize_tabular_transformation_spec,
)
from functions_tabular_csv_query import (
    iter_tabular_csv_query_rows,
    validate_tabular_csv_query_expression,
)
from functions_group import assert_group_role
from functions_generated_file_exports import (
    ASSISTANT_TEXT_SUPPRESSING_FORMATS,
    normalize_generated_output_format,
    serialize_generated_json,
    serialize_generated_xml,
)
from functions_model_budget_runtime import prepare_model_execution_settings
from functions_model_endpoint_validation import model_endpoint_inference_api
from functions_model_capabilities import (
    ModelTokenBudgetError,
    normalize_token_limit,
    project_model_budget_metadata,
    resolve_model_token_budget,
)
from functions_model_endpoint_runtime import (
    build_semantic_kernel_chat_service_for_model,
    resolve_model_endpoint_from_context,
)
from functions_model_endpoint_types import resolve_model_endpoint_request_model
from model_endpoint_clients import (
    MODEL_ENDPOINT_PROTOCOL_ANTHROPIC,
    infer_model_endpoint_protocol,
    resolve_model_inference_endpoint,
)
from public_source_access import get_public_source_workspace_ids
from functions_request_intent import ACTION_BACKGROUND_RUN, ACTION_FILE_EXPORT, enforce_action_permitted
from functions_settings import get_settings
from functions_simplechat_operations import (
    commit_generated_chat_artifact_publication_for_user,
    upload_generated_analysis_artifact_stream_for_user,
)
from functions_tabular_semantic_validation import (
    TABULAR_SEMANTIC_VALIDATION_CONTRACT_VERSION,
    build_safe_semantic_validation_counts,
    verify_and_repair_semantic_rows,
)
from functions_native_tabular_compute import (
    NATIVE_TABULAR_DATA_ONLY,
    NATIVE_TABULAR_RESULT_VERSION,
    authorize_native_compute_owner,
    native_compute_bytes,
    native_compute_job_id,
    validate_native_compute_context,
)


TABULAR_EXPORT_RUN_TYPE = 'tabular_generated_output_run'
TABULAR_EXPORT_CONTRACT_VERSION = 3
TABULAR_GENERATION_CONTRACT_VERSION = 1
TABULAR_RESPONSE_PROTOCOL_OBJECT_V1 = 'object-v1'
TABULAR_RESPONSE_PROTOCOL_COMPACT_ROW_ARRAY_V1 = 'compact-row-array-v1'
TABULAR_RESPONSE_PROTOCOLS = {
    TABULAR_RESPONSE_PROTOCOL_OBJECT_V1,
    TABULAR_RESPONSE_PROTOCOL_COMPACT_ROW_ARRAY_V1,
}
TABULAR_COMPACT_PLAN_HASH_PREFIX_LENGTH = 12
TABULAR_EXECUTOR_MODE_FIXED_WINDOW = 'fixed-window-v1'
TABULAR_EXECUTOR_MODE_ROLLING_POOL = 'rolling-pool-v1'
TABULAR_GENERATION_PLAN_VERSION = 2
TABULAR_GENERATION_PLAN_LEGACY_VERSIONS = {1}
TABULAR_GENERATION_PLAN_PROMPT_VERSION = 'tabular-generation-plan-v2'
TABULAR_GENERATION_PLAN_LEGACY_PROMPT_VERSIONS = {
    1: 'tabular-generation-plan-v1',
}
TABULAR_GENERATION_PLAN_REVIEW_VERSION = 1
TABULAR_GENERATION_PLAN_REVIEW_STATUSES = {'passed', 'failed'}
TABULAR_GENERATION_PLAN_REVIEW_REASON_CODES = {
    'boundary_ambiguous',
    'field_missing',
    'precedence_mismatch',
    'review_passed',
    'rule_missing',
    'unknown_source_field',
    'unrequested_inference',
    'unsupported_rule',
}
TABULAR_GENERATION_PLAN_MAX_REVIEW_REASON_CODES = 20
TABULAR_SEMANTIC_VALIDATION_MODES = {'off', 'shadow', 'active'}
TABULAR_SEMANTIC_DEFAULT_REPAIR_ATTEMPTS = 2
TABULAR_SEMANTIC_DEFAULT_MAX_REPAIR_ROWS = 100
TABULAR_SEMANTIC_MAX_PROMPT_CHARS = 180000
TABULAR_SEMANTIC_CANDIDATE_CHECKPOINT_VERSION = 1
TABULAR_GENERATION_PLAN_DEFAULT_RETRY_ATTEMPTS = 2
TABULAR_GENERATION_PLAN_MAX_SAMPLE_ROWS = 5
TABULAR_GENERATION_PLAN_MAX_COLUMNS = 200
TABULAR_GENERATION_PLAN_MAX_FIELDS = 50
TABULAR_GENERATION_PLAN_MAX_FIELD_NAME_CHARS = 128
TABULAR_GENERATION_PLAN_MAX_FIELD_DESCRIPTION_CHARS = 500
TABULAR_GENERATION_PLAN_MAX_QUESTION_CHARS = 24000
TABULAR_GENERATION_PLAN_MAX_GUIDANCE_CHARS = 200
TABULAR_GENERATION_PLAN_VALUE_TYPES = {
    'array',
    'boolean',
    'integer',
    'number',
    'object',
    'string',
}
TABULAR_ROLLOUT_PLANNER_MODES = {'off', 'shadow', 'active'}
TABULAR_ROLLOUT_HANDOFF_MODES = {'legacy', 'server', 'constrained_model'}
TABULAR_GENERATION_ROLLOUT_DEFAULT_PERCENTAGE = 100
TABULAR_GENERATION_ROLLOUT_BUCKET_COUNT = 100
TABULAR_GENERATION_ROLLOUT_HASH_VERSION = 1
TABULAR_GENERATION_ROLLOUT_COHORT_CANARY = 'canary'
TABULAR_GENERATION_ROLLOUT_COHORT_CONTROL = 'control'
TABULAR_RETRY_MODE_RUN_LEVEL = 'run-level-v1'
TABULAR_RETRY_MODE_INDEPENDENT_BATCH = 'independent-batch-v1'
TABULAR_RUN_TASK_STRUCTURED_EXPORT = 'structured_export'
TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS = 'hierarchical_analysis'
TABULAR_RUN_TASK_COMBINED = 'combined'
TABULAR_RUN_TASK_TYPES = {
    TABULAR_RUN_TASK_STRUCTURED_EXPORT,
    TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS,
    TABULAR_RUN_TASK_COMBINED,
}
TABULAR_RUN_CHUNK_MANIFEST_VERSION = 1
TABULAR_RUN_DEFAULT_CHUNK_MANIFEST_PAGE_SIZE = 250
TABULAR_EXPORT_STATUS_QUEUED = 'queued'
TABULAR_EXPORT_STATUS_RUNNING = 'running'
TABULAR_EXPORT_STATUS_COMPLETED = 'completed'
TABULAR_EXPORT_STATUS_FAILED = 'failed'
TABULAR_EXPORT_STATUS_CANCELED = 'canceled'
TABULAR_EXPORT_TERMINAL_STATUSES = {
    TABULAR_EXPORT_STATUS_COMPLETED,
    TABULAR_EXPORT_STATUS_FAILED,
    TABULAR_EXPORT_STATUS_CANCELED,
}
TABULAR_ARTIFACT_SET_CONTRACT_VERSION = 'tabular-artifact-set-v1'
TABULAR_ARTIFACT_SET_LIFECYCLE_PLANNED = 'planned'
TABULAR_ARTIFACT_SET_LIFECYCLE_GENERATING = 'generating'
TABULAR_ARTIFACT_SET_LIFECYCLE_VALIDATING = 'validating'
TABULAR_ARTIFACT_SET_LIFECYCLE_READY_TO_PUBLISH = 'ready_to_publish'
TABULAR_ARTIFACT_SET_LIFECYCLE_PUBLISHING = 'publishing'
TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED = 'completed'
TABULAR_ARTIFACT_SET_LIFECYCLE_FAILED = 'failed'
TABULAR_ARTIFACT_SET_LIFECYCLE_CANCELED = 'canceled'
TABULAR_ARTIFACT_SET_LIFECYCLE_ROLLBACK_REQUIRED = 'rollback_required'
TABULAR_ARTIFACT_SET_LIFECYCLE_ROLLED_BACK = 'rolled_back'
TABULAR_ARTIFACT_SET_LIFECYCLE_STATES = {
    TABULAR_ARTIFACT_SET_LIFECYCLE_PLANNED,
    TABULAR_ARTIFACT_SET_LIFECYCLE_GENERATING,
    TABULAR_ARTIFACT_SET_LIFECYCLE_VALIDATING,
    TABULAR_ARTIFACT_SET_LIFECYCLE_READY_TO_PUBLISH,
    TABULAR_ARTIFACT_SET_LIFECYCLE_PUBLISHING,
    TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED,
    TABULAR_ARTIFACT_SET_LIFECYCLE_FAILED,
    TABULAR_ARTIFACT_SET_LIFECYCLE_CANCELED,
    TABULAR_ARTIFACT_SET_LIFECYCLE_ROLLBACK_REQUIRED,
    TABULAR_ARTIFACT_SET_LIFECYCLE_ROLLED_BACK,
}
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PLANNED = 'planned'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_GENERATING = 'generating'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED = 'staged'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_VALIDATED = 'validated'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PUBLISHING = 'publishing'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PUBLISHED = 'published'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_FAILED = 'failed'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_CANCELED = 'canceled'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_ROLLED_BACK = 'rolled_back'
TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STATES = {
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PLANNED,
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_GENERATING,
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED,
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_VALIDATED,
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PUBLISHING,
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PUBLISHED,
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_FAILED,
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_CANCELED,
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_ROLLED_BACK,
}
TABULAR_ARTIFACT_MEMBER_PUBLIC_LIFECYCLE_STATES = {
    TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PUBLISHED,
}

TABULAR_EXPORT_DEFAULT_INLINE_MAX_BATCHES = 75
TABULAR_EXPORT_DEFAULT_INLINE_MAX_ROWS = 500
TABULAR_EXPORT_DEFAULT_BATCH_RETRY_ATTEMPTS = 2
TABULAR_EXPORT_DEFAULT_MODEL_VALIDATION_AUTO_RETRIES = 3
TABULAR_EXPORT_DEFAULT_LEASE_SECONDS = 300
TABULAR_EXPORT_DEFAULT_STALE_SECONDS = 900
TABULAR_EXPORT_DEFAULT_SCAN_LIMIT = 5
TABULAR_EXPORT_DEFAULT_MAX_TRANSIENT_FAILURES = 20
TABULAR_EXPORT_DEFAULT_BATCH_CONCURRENCY = 16
TABULAR_EXPORT_HIGH_BATCH_CONCURRENCY = 64
TABULAR_EXPORT_MAX_BATCH_CONCURRENCY = 128
TABULAR_EXPORT_HIGH_CONCURRENCY_BATCH_THRESHOLD = 128
TABULAR_EXPORT_MAX_CONCURRENCY_BATCH_THRESHOLD = 256
TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS = 300
TABULAR_EXPORT_FINAL_SPOOL_MAX_MEMORY_BYTES = 1024 * 1024
TABULAR_EXPORT_DEFAULT_SOURCE_CHUNK_ROWS = 1000
TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_ROWS = 50
TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_CHARS = 60000
TABULAR_EXPORT_DEFAULT_SCHEMA_PROBE_ROWS = 5
TABULAR_EXPORT_MAX_SOURCE_BATCH_ROWS = 500
TABULAR_EXPORT_MAX_SOURCE_BATCH_CHARS = 720000
TABULAR_EXPORT_DEFAULT_CONTEXT_TOKEN_LIMIT = 128000
TABULAR_EXPORT_DEFAULT_OUTPUT_TOKEN_LIMIT = 65536
TABULAR_EXPORT_UNKNOWN_ACCOUNTING_WARNING = (
    'Output-token accounting is unverified for this protocol. Legacy tabular planning '
    'and request ceilings are application policy, not provider capacities or a verified '
    'total-generation reserve.'
)
TABULAR_EXPORT_DEFAULT_INPUT_TOKEN_RATIO = 0.5
TABULAR_EXPORT_LARGE_CONTEXT_INPUT_TOKEN_RATIO = 0.3
TABULAR_EXPORT_DEFAULT_OUTPUT_TOKEN_RATIO = 0.6
TABULAR_EXPORT_LARGE_CONTEXT_TOKEN_THRESHOLD = 500000
TABULAR_EXPORT_INPUT_TOKEN_SOFT_CAP = 180000
TABULAR_EXPORT_PROMPT_TOKEN_RESERVE = 4096
TABULAR_EXPORT_APPROXIMATE_CHARS_PER_TOKEN = 4.0
TABULAR_EXPORT_DEFAULT_OUTPUT_EXPANSION_RATIO = 1.5
TABULAR_EXPORT_MODEL_INPUT_LIMIT_FIELDS = (
    'inputTokenLimit',
    'input_token_limit',
    'maxInputTokens',
    'max_input_tokens',
)
TABULAR_EXPORT_MODEL_CONTEXT_LIMIT_FIELDS = (
    'contextWindow',
    'context_window',
    'maxContextTokens',
    'max_context_tokens',
    'contextLength',
    'context_length',
)
TABULAR_EXPORT_MODEL_OUTPUT_LIMIT_FIELDS = (
    'outputTokenLimit',
    'output_token_limit',
    'maxOutputTokens',
    'max_output_tokens',
)
TABULAR_EXPORT_MODEL_RESPONSE_LIMIT_FIELDS = (
    'responseLength',
    'response_length',
    'maxCompletionTokens',
    'max_completion_tokens',
    'maxTokens',
    'max_tokens',
)
TABULAR_EXPORT_MODEL_LIMIT_CONTAINER_FIELDS = ('tokenLimits', 'token_limits', 'limits')
TABULAR_ANALYSIS_DEFAULT_REDUCE_FAN_IN = 25
TABULAR_ANALYSIS_MAX_REDUCE_FAN_IN = 50
TABULAR_ANALYSIS_SUMMARY_MAX_CHARS = 24000
TABULAR_ANALYSIS_MAX_FINDINGS = 12
TABULAR_ANALYSIS_MAX_NOTABLE_ROWS = 25
TABULAR_ROW_ANALYSIS_MAX_QUESTIONS = 20
TABULAR_ROW_ANALYSIS_ANSWER_ESTIMATED_CHARS = 180
TABULAR_EXPORT_SUMMARY_MAX_FIELDS = 25
TABULAR_EXPORT_SUMMARY_MAX_VALUES_PER_FIELD = 5
TABULAR_EXPORT_SUMMARY_AGGREGATE_MAX_VALUES = 25
TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_ROWS = 10
TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_CHARS = 24000
TABULAR_EXPORT_ARTIFACT_PREVIEW_CELL_MAX_CHARS = 240
TABULAR_EXPORT_PROGRESS_LOG_INTERVAL_SECONDS = 30
TABULAR_GENERATION_DEFAULT_HEARTBEAT_SECONDS = 30
TABULAR_GENERATION_DEFAULT_STALE_SECONDS = 120
TABULAR_GENERATION_DEFAULT_CHECKPOINT_WRITER_CONCURRENCY = 1
TABULAR_GENERATION_CHECKPOINT_HIGH_WATER_MULTIPLIER = 2
TABULAR_GENERATION_DEFAULT_SYSTEMIC_FAILURE_THRESHOLD = 0.5
TABULAR_GENERATION_RETRY_LEDGER_VERSION = 1
TABULAR_GENERATION_RETRY_BASE_DELAY_SECONDS = 15
TABULAR_GENERATION_RETRY_MAX_DELAY_SECONDS = 300
TABULAR_GENERATION_RETRY_MAX_JITTER_SECONDS = 12
TABULAR_EXPORT_SCHEDULER_STATUSES = (
    TABULAR_EXPORT_STATUS_QUEUED,
    TABULAR_EXPORT_STATUS_RUNNING,
    TABULAR_EXPORT_STATUS_FAILED,
)
TABULAR_EXPORT_RETRYABLE_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
TABULAR_EXPORT_RETRYABLE_EXCEPTION_NAMES = {
    'APIConnectionError',
    'APITimeoutError',
    'APIStatusError',
    'InternalServerError',
    'RateLimitError',
    'ServiceRequestError',
    'ServiceResponseError',
    'ServiceResponseTimeoutError',
    'HttpResponseError',
    'TimeoutError',
    'ConnectionError',
}
TABULAR_EXPORT_RETRYABLE_MESSAGE_MARKERS = (
    'api connection error',
    'apiconnectionerror',
    'connection error',
    'connection aborted',
    'connection reset',
    'server disconnected',
    'service unavailable',
    'temporarily unavailable',
    'too many requests',
    'rate limit',
    'timed out',
    'timeout',
    'worker exiting',
    'worker restart',
)
TABULAR_EXPORT_MODEL_VALIDATION_RETRYABLE_MESSAGE_MARKERS = (
    'failed validation',
    'schema mismatch',
    'schema drift',
    'source row token mismatch',
    'did not return the required',
    'returned no content after tool errors',
    'returned no content after workbook tool errors',
    'returned no content',
    'response did not contain valid structured_rows',
    'was not a valid compact json analysis summary',
    'was not a valid json object',
)
TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD = '__simplechat_source_row_number'
TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD = '__simplechat_source_row_identity'
TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD = '__simplechat_source_row_token'
TABULAR_EXPORT_INPUT_ROW_KEY_FIELD = '__simplechat_batch_row_key'
TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD = 'source_row_number'
TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD = 'source_row_identity'
TABULAR_GENERATION_PLAN_RESERVED_FIELDS = {
    TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD,
    TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD,
    TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD,
    TABULAR_EXPORT_INPUT_ROW_KEY_FIELD,
    TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
    TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
}


class TabularExportCanceledError(RuntimeError):
    """Raised when a durable export is canceled between checkpoints."""


class TabularExportLeaseLostError(RuntimeError):
    """Raised when a stale worker no longer owns the durable run claim."""


# Where a run was when it failed (from 1.0.221). Every failed run records one: what it had read,
# what it had produced and what it was committing are not the same failure.
TABULAR_RUN_FAILURE_STAGE_STAGING = 'staging'
TABULAR_RUN_FAILURE_STAGE_GENERATION = 'generation'
TABULAR_RUN_FAILURE_STAGE_COMMIT = 'commit'
TABULAR_RUN_FAILURE_STAGES = frozenset({
    TABULAR_RUN_FAILURE_STAGE_STAGING, TABULAR_RUN_FAILURE_STAGE_GENERATION, TABULAR_RUN_FAILURE_STAGE_COMMIT,
})
# A value of the run's output that its retained result cannot hold, such as a number that is not
# finite (from 1.0.221). Raised where the value is met, with its column, never read from a message.
TABULAR_RUN_OUTPUT_VALUE_NOT_JSON = 'output_value_not_json'
# Every code a failed run can record, with the sentence that describes it. The status page and
# the orchestration bridge read the code; the sentence is the one shown for it.
TABULAR_RUN_FAILURE_MESSAGES = {
    STORAGE_FAILURE_CODE: STORAGE_FAILURE_MESSAGE,
    'artifact_publication_failed': 'The analysis finished, but its downloadable artifact could not be published.',
    'model_deployment_unavailable': (
        'The selected model deployment is unavailable. Select another model or ask an administrator '
        'to verify the model endpoint.'
    ),
    'model_rate_limited': 'The model service is temporarily rate limited. Continue the run after a short wait.',
    'model_timeout': 'The model service did not finish this batch before the processing timeout.',
    'source_access_changed': 'Access to the selected source changed before processing completed.',
    'source_changed': 'The selected source changed during processing. Start a new run against the latest version.',
    'output_validation_failed': 'The generated output did not satisfy the required row and artifact structure.',
    'model_service_interrupted': 'The model service was interrupted while processing the background run.',
    TABULAR_RUN_OUTPUT_VALUE_NOT_JSON: (
        'A value of the table, such as a number that is not finite, cannot be kept as JSON, so no '
        'result was committed.'
    ),
    'background_processing_failed': 'The background analysis could not be completed.',
}


# The stage an exception was raised in, set where the stage is known better than by the caller
# that records the failure: a commit reached from the analysis paths (``_failed_in_stage``).
TABULAR_RUN_FAILURE_STAGE_ATTRIBUTE = 'tabular_run_failure_stage'


def _failed_in_stage(exc, stage):
    """Mark ``exc`` as raised in ``stage`` unless an inner stage already marked it."""
    if getattr(exc, TABULAR_RUN_FAILURE_STAGE_ATTRIBUTE, None) is None:
        try:
            setattr(exc, TABULAR_RUN_FAILURE_STAGE_ATTRIBUTE, stage)
        except AttributeError:
            pass
    return exc


class TabularRunFailure(Exception):
    """A run failure that states its own code and stage where it is raised (from 1.0.221).

    ``column`` is the output column the failure is about, when there is one.
    """

    def __init__(self, failure_code, stage, column=None):
        if failure_code not in TABULAR_RUN_FAILURE_MESSAGES or stage not in TABULAR_RUN_FAILURE_STAGES:
            raise ValueError('A tabular run failure needs a known code and stage.')
        super().__init__(TABULAR_RUN_FAILURE_MESSAGES[failure_code])
        self.failure_code = failure_code
        self.stage = stage
        self.column = str(column)[:200] if column is not None else None
        # The names a caller outside the engine reads a failure by: a closed code and its stage.
        self.code = failure_code
        self.engine_stage = stage


class TabularGenerationPlanError(RuntimeError):
    """Raised when the bounded planner exhausts its allowed attempts."""

    def __init__(self, reason, failed_run=None):
        super().__init__('Tabular generation planner did not produce a valid plan')
        self.reason = str(reason or 'provider_failure')
        self.failed_run = failed_run if isinstance(failed_run, dict) else None


def _now_utc():
    return datetime.now(timezone.utc)


def _now_iso():
    return _now_utc().isoformat()


def _safe_int(value, default=0, minimum=None, maximum=None):
    try:
        parsed_value = int(value)
    except (TypeError, ValueError):
        parsed_value = default

    if minimum is not None:
        parsed_value = max(minimum, parsed_value)
    if maximum is not None:
        parsed_value = min(maximum, parsed_value)
    return parsed_value


def _safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _settings_bool(settings, key, default=False):
    value = (settings or {}).get(key, default)
    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'on'}
    return bool(value)


def _settings_int(settings, key, default, minimum=None, maximum=None):
    return _safe_int((settings or {}).get(key, default), default=default, minimum=minimum, maximum=maximum)


def _settings_float(settings, key, default, minimum=None, maximum=None):
    parsed_value = _safe_float((settings or {}).get(key, default), default=default)
    if minimum is not None:
        parsed_value = max(minimum, parsed_value)
    if maximum is not None:
        parsed_value = min(maximum, parsed_value)
    return parsed_value


def _settings_mode(settings, key, default, allowed_modes):
    normalized_mode = str((settings or {}).get(key, default) or default).strip().lower()
    if normalized_mode in allowed_modes:
        return normalized_mode
    return default


def _is_compact_row_array_protocol(response_protocol):
    return str(response_protocol or '').strip() == TABULAR_RESPONSE_PROTOCOL_COMPACT_ROW_ARRAY_V1


def _select_tabular_response_protocol(rollout_settings, requested_plan_mode, task_type, passthrough_input_rows=False):
    if (
        _settings_bool(rollout_settings, 'enable_tabular_compact_response_protocol', False)
        and str(requested_plan_mode or '').strip().lower() == 'active'
        and _normalize_tabular_run_task_type(task_type) == TABULAR_RUN_TASK_STRUCTURED_EXPORT
        and not passthrough_input_rows
    ):
        return TABULAR_RESPONSE_PROTOCOL_COMPACT_ROW_ARRAY_V1
    return TABULAR_RESPONSE_PROTOCOL_OBJECT_V1


def _canonical_json_bytes(payload):
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(',', ':'),
        sort_keys=True,
    ).encode('utf-8')


def _sha256_json(payload):
    return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


def _hash_tabular_generation_plan(plan):
    canonical_plan = dict(plan or {})
    canonical_plan.pop('plan_hash', None)
    return _sha256_json(canonical_plan)


def _describe_tabular_generation_plan_value(value):
    if value is None:
        return '<null>'
    if isinstance(value, bool):
        return '<boolean>'
    if isinstance(value, int):
        return '<integer>'
    if isinstance(value, float):
        return '<number>'
    if isinstance(value, dict):
        return f'<object:{len(value)} field(s)>'
    if isinstance(value, (list, tuple, set)):
        return f'<array:{len(value)} item(s)>'
    return f'<string:{len(str(value))} char(s)>'


def _infer_tabular_generation_plan_value_type(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return 'boolean'
    if isinstance(value, int):
        return 'integer'
    if isinstance(value, float):
        return 'number'
    if isinstance(value, dict):
        return 'object'
    if isinstance(value, (list, tuple, set)):
        return 'array'
    return 'string'


def _build_tabular_generation_plan_input_contract(sample_rows):
    bounded_rows = list(sample_rows or [])[:TABULAR_GENERATION_PLAN_MAX_SAMPLE_ROWS]
    columns = []
    columns_by_name = {}
    sample_shapes = []
    for row_index, row in enumerate(bounded_rows):
        if not isinstance(row, dict):
            raise ValueError(f'Planner sample row {row_index + 1} is not an object')

        public_row = {
            str(field_name): field_value
            for field_name, field_value in row.items()
            if str(field_name) not in TABULAR_GENERATION_PLAN_RESERVED_FIELDS
        }
        sample_shape = {}
        for field_name, field_value in public_row.items():
            if not field_name or len(field_name) > TABULAR_GENERATION_PLAN_MAX_FIELD_NAME_CHARS:
                raise ValueError('Planner input column name is empty or too long')
            if field_name not in columns_by_name:
                if len(columns) >= TABULAR_GENERATION_PLAN_MAX_COLUMNS:
                    raise ValueError('Planner input column count exceeds the supported limit')
                column = {
                    'name': field_name,
                    'types': [],
                    'nullable': row_index > 0,
                }
                columns.append(column)
                columns_by_name[field_name] = column
            column = columns_by_name[field_name]
            value_type = _infer_tabular_generation_plan_value_type(field_value)
            if value_type and value_type not in column['types']:
                column['types'].append(value_type)
            if field_value is None:
                column['nullable'] = True
            sample_shape[field_name] = _describe_tabular_generation_plan_value(field_value)

        for column in columns:
            if column['name'] not in public_row:
                column['nullable'] = True
        sample_shapes.append(sample_shape)

    if not columns:
        raise ValueError('Planner input schema is empty')
    for column in columns:
        if not column['types']:
            column['types'] = ['string']

    schema_contract = {'columns': columns}
    return {
        'columns': columns,
        'sample_shapes': sample_shapes,
        'sample_row_count': len(sample_shapes),
        'input_schema_hash': _sha256_json(schema_contract),
    }


def _validate_tabular_generation_plan_output_fields(output_fields, allowed_sources=None):
    if not isinstance(output_fields, list) or not output_fields:
        raise ValueError('Planner response must include at least one output field')
    if len(output_fields) > TABULAR_GENERATION_PLAN_MAX_FIELDS:
        raise ValueError('Planner response contains too many output fields')

    normalized_allowed_sources = set(allowed_sources or {'llm'})
    if not normalized_allowed_sources or normalized_allowed_sources - {'llm', 'server'}:
        raise ValueError('Planner output field sources are unsupported')

    normalized_fields = []
    seen_names = set()
    allowed_keys = {'name', 'description', 'type', 'nullable', 'source'}
    reserved_names = {
        field_name.casefold()
        for field_name in TABULAR_GENERATION_PLAN_RESERVED_FIELDS
    }
    for field_index, output_field in enumerate(output_fields, start=1):
        if not isinstance(output_field, dict):
            raise ValueError(f'Planner output field {field_index} is not an object')
        if set(output_field) != allowed_keys:
            raise ValueError(f'Planner output field {field_index} has invalid properties')

        field_name = str(output_field.get('name') or '').strip()
        normalized_name = field_name.casefold()
        if not field_name or len(field_name) > TABULAR_GENERATION_PLAN_MAX_FIELD_NAME_CHARS:
            raise ValueError(f'Planner output field {field_index} has an invalid name')
        if any(ord(character) < 32 for character in field_name):
            raise ValueError(f'Planner output field {field_index} contains control characters')
        if normalized_name in reserved_names:
            raise ValueError(f'Planner output field {field_index} uses a reserved source field')
        if normalized_name in seen_names:
            raise ValueError(f'Planner output field {field_index} duplicates another field')
        seen_names.add(normalized_name)

        field_description = str(output_field.get('description') or '').strip()
        if (
            not field_description
            or len(field_description) > TABULAR_GENERATION_PLAN_MAX_FIELD_DESCRIPTION_CHARS
        ):
            raise ValueError(f'Planner output field {field_index} has an invalid description')
        value_type = str(output_field.get('type') or '').strip().lower()
        if value_type not in TABULAR_GENERATION_PLAN_VALUE_TYPES:
            raise ValueError(f'Planner output field {field_index} has an unsupported type')
        nullable = output_field.get('nullable')
        if not isinstance(nullable, bool):
            raise ValueError(f'Planner output field {field_index} must declare nullability')
        field_source = str(output_field.get('source') or '').strip().lower()
        if field_source not in normalized_allowed_sources:
            raise ValueError(f'Planner output field {field_index} has an unsupported source')

        normalized_fields.append({
            'name': field_name,
            'description': field_description,
            'type': value_type,
            'nullable': nullable,
            'source': field_source,
        })
    return normalized_fields


def _get_tabular_generation_plan_source(run):
    source = (run or {}).get('source_descriptor') or (run or {}).get('source_authorization') or {}
    return {
        'blob_path': str(source.get('blob_path') or '').strip(),
        'blob_etag': str(source.get('blob_etag') or '').strip(),
        'row_count': _safe_int((run or {}).get('row_count'), minimum=0),
    }


def _validate_tabular_generation_plan_field_ownership(output_fields, transformation_spec):
    fields_by_name = {
        str(field.get('name') or '').strip(): field
        for field in list((transformation_spec or {}).get('fields') or [])
        if isinstance(field, dict)
    }
    for output_field in output_fields:
        field_name = output_field['name']
        transformation_field = fields_by_name.get(field_name)
        if not transformation_field:
            raise ValueError(f'Planner transformation ownership is missing field {field_name}')
        expected_source = (
            'server'
            if transformation_field.get('mode') == TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC
            else 'llm'
        )
        if output_field.get('source') != expected_source:
            raise ValueError(f'Planner output field {field_name} has inconsistent transformation ownership')
        transformation_type = str(transformation_field.get('type') or '').strip()
        if transformation_type and transformation_type != output_field.get('type'):
            raise ValueError(f'Planner output field {field_name} has inconsistent transformation type')
        if (
            'nullable' in transformation_field
            and bool(transformation_field.get('nullable')) != output_field.get('nullable')
        ):
            raise ValueError(f'Planner output field {field_name} has inconsistent nullability')


def _build_tabular_generation_plan(run, planner_payload, input_contract, planner_model, created_at=None):
    if not isinstance(planner_payload, dict):
        raise ValueError('Planner response was not a JSON object')
    if set(planner_payload) - {'output_fields', 'output_verbosity', 'transformation_spec'}:
        raise ValueError('Planner response contains unsupported top-level properties')

    planned_fields = _validate_tabular_generation_plan_output_fields(
        planner_payload.get('output_fields'),
        allowed_sources={'llm', 'server'},
    )
    public_output_schema = [field['name'] for field in planned_fields]
    source_schema = [
        str(column.get('name') or '').strip()
        for column in list(input_contract.get('columns') or [])
        if isinstance(column, dict) and str(column.get('name') or '').strip()
    ]
    raw_transformation_spec = planner_payload.get('transformation_spec')
    if not raw_transformation_spec:
        raise ValueError('Planner response requires explicit transformation ownership for every field')
    transformation_spec = normalize_tabular_transformation_spec(
        raw_transformation_spec,
        public_output_schema=public_output_schema,
        source_schema=source_schema,
    )
    _validate_tabular_generation_plan_field_ownership(planned_fields, transformation_spec)
    output_verbosity = str(planner_payload.get('output_verbosity') or '').strip()
    if len(output_verbosity) > TABULAR_GENERATION_PLAN_MAX_GUIDANCE_CHARS:
        raise ValueError('Planner output verbosity guidance is too long')

    output_format = str((run or {}).get('output_format') or '').strip().lower()
    if output_format not in {'csv', 'json', 'xml'}:
        raise ValueError('Planner output format is not supported')
    response_protocol = str(
        (run or {}).get('response_protocol_version') or TABULAR_RESPONSE_PROTOCOL_OBJECT_V1
    ).strip()
    if response_protocol not in TABULAR_RESPONSE_PROTOCOLS:
        raise ValueError('Planner response protocol is not supported')

    batch_budget = (run or {}).get('batch_budget') or {}
    source = _get_tabular_generation_plan_source(run)
    source['input_schema_hash'] = str(input_contract.get('input_schema_hash') or '').strip()
    if not source['input_schema_hash']:
        raise ValueError('Planner input schema hash is missing')

    normalized_planner_model = {
        field_name: str((planner_model or {}).get(field_name) or '').strip()
        for field_name in ('endpoint_id', 'model_id', 'deployment')
    }
    if not any(normalized_planner_model.values()):
        raise ValueError('Planner model identity is missing')

    plan = {
        'version': TABULAR_GENERATION_PLAN_VERSION,
        'run_id': str((run or {}).get('id') or '').strip(),
        'created_at': str(created_at or _now_iso()),
        'source': source,
        'model': normalized_planner_model,
        'request': {
            'question_hash': hashlib.sha256(
                str((run or {}).get('user_question') or '').encode('utf-8')
            ).hexdigest(),
            'output_format': output_format,
        },
        'output_fields': [
            {
                'name': TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
                'description': 'One-based source row order reattached by the server.',
                'type': 'integer',
                'nullable': False,
                'source': 'server',
            },
            {
                'name': TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
                'description': 'Source row identity reattached by the server.',
                'type': 'string',
                'nullable': False,
                'source': 'server',
            },
            *planned_fields,
        ],
        'transformation_spec': transformation_spec,
        'response_protocol': response_protocol,
        'prompt_version': TABULAR_GENERATION_PLAN_PROMPT_VERSION,
        'batch_budget': {
            'max_rows': _safe_int(batch_budget.get('max_rows'), minimum=1),
            'max_chars': _safe_int(batch_budget.get('max_chars'), minimum=1),
            'input_tokens': _safe_int(batch_budget.get('input_token_budget'), minimum=1),
            'output_tokens': _safe_int(batch_budget.get('output_token_budget'), minimum=1),
        },
    }
    if output_verbosity:
        plan['output_verbosity'] = output_verbosity
    if not plan['run_id']:
        raise ValueError('Planner run identity is missing')
    plan['plan_hash'] = _hash_tabular_generation_plan(plan)
    return plan


def _validate_tabular_generation_plan(plan, run, input_schema_hash=None):
    if not isinstance(plan, dict):
        raise ValueError('Stored generation plan is not a JSON object')
    required_keys = {
        'version',
        'run_id',
        'created_at',
        'source',
        'model',
        'request',
        'output_fields',
        'response_protocol',
        'prompt_version',
        'batch_budget',
        'plan_hash',
    }
    plan_version = _safe_int(plan.get('version'))
    legacy_plan = plan_version in TABULAR_GENERATION_PLAN_LEGACY_VERSIONS
    if plan_version != TABULAR_GENERATION_PLAN_VERSION and not legacy_plan:
        raise ValueError('Stored generation plan version is not supported')
    if legacy_plan:
        allowed_keys = required_keys | {'output_verbosity'}
    else:
        required_keys |= {'transformation_spec', 'review'}
        allowed_keys = required_keys | {'output_verbosity'}
    if set(plan) - allowed_keys:
        raise ValueError('Stored generation plan contains unsupported properties')
    if not required_keys.issubset(plan):
        raise ValueError('Stored generation plan is missing required properties')
    if str(plan.get('run_id') or '').strip() != str((run or {}).get('id') or '').strip():
        raise ValueError('Stored generation plan run identity does not match')
    if not str(plan.get('created_at') or '').strip():
        raise ValueError('Stored generation plan creation time is missing')
    expected_hash = _hash_tabular_generation_plan(plan)
    if str(plan.get('plan_hash') or '').strip() != expected_hash:
        raise ValueError('Stored generation plan hash does not match its contents')

    source = plan.get('source')
    if not isinstance(source, dict) or set(source) != {
        'blob_path',
        'blob_etag',
        'row_count',
        'input_schema_hash',
    }:
        raise ValueError('Stored generation plan source contract is invalid')
    expected_source = _get_tabular_generation_plan_source(run)
    for field_name in ('blob_path', 'blob_etag', 'row_count'):
        if source.get(field_name) != expected_source.get(field_name):
            raise ValueError(f'Stored generation plan source {field_name} does not match')
    stored_input_schema_hash = str(source.get('input_schema_hash') or '').strip()
    if not re.fullmatch(r'[0-9a-f]{64}', stored_input_schema_hash):
        raise ValueError('Stored generation plan input schema hash is invalid')
    if input_schema_hash and source.get('input_schema_hash') != input_schema_hash:
        raise ValueError('Stored generation plan input schema hash does not match')

    model_contract = plan.get('model')
    if not isinstance(model_contract, dict) or set(model_contract) != {
        'endpoint_id',
        'model_id',
        'deployment',
    }:
        raise ValueError('Stored generation plan model contract is invalid')
    if not any(str(value or '').strip() for value in model_contract.values()):
        raise ValueError('Stored generation plan model identity is missing')
    if any(len(str(value or '')) > 500 for value in model_contract.values()):
        raise ValueError('Stored generation plan model identity is too long')
    expected_model_contract = (run or {}).get('planner_model')
    if isinstance(expected_model_contract, dict) and any(expected_model_contract.values()):
        normalized_expected_model = {
            field_name: str(expected_model_contract.get(field_name) or '').strip()
            for field_name in ('endpoint_id', 'model_id', 'deployment')
        }
        if model_contract != normalized_expected_model:
            raise ValueError('Stored generation plan model identity does not match')

    request_contract = plan.get('request')
    expected_question_hash = hashlib.sha256(
        str((run or {}).get('user_question') or '').encode('utf-8')
    ).hexdigest()
    if not isinstance(request_contract, dict) or request_contract != {
        'question_hash': expected_question_hash,
        'output_format': str((run or {}).get('output_format') or '').strip().lower(),
    }:
        raise ValueError('Stored generation plan request contract does not match')
    if plan.get('response_protocol') != (
        (run or {}).get('response_protocol_version') or TABULAR_RESPONSE_PROTOCOL_OBJECT_V1
    ):
        raise ValueError('Stored generation plan response protocol does not match')
    expected_prompt_version = (
        TABULAR_GENERATION_PLAN_LEGACY_PROMPT_VERSIONS.get(plan_version)
        if legacy_plan
        else TABULAR_GENERATION_PLAN_PROMPT_VERSION
    )
    if plan.get('prompt_version') != expected_prompt_version:
        raise ValueError('Stored generation plan prompt version does not match')

    stored_batch_budget = plan.get('batch_budget')
    run_batch_budget = (run or {}).get('batch_budget') or {}
    expected_batch_budget = {
        'max_rows': _safe_int(run_batch_budget.get('max_rows'), minimum=1),
        'max_chars': _safe_int(run_batch_budget.get('max_chars'), minimum=1),
        'input_tokens': _safe_int(run_batch_budget.get('input_token_budget'), minimum=1),
        'output_tokens': _safe_int(run_batch_budget.get('output_token_budget'), minimum=1),
    }
    if stored_batch_budget != expected_batch_budget:
        raise ValueError('Stored generation plan batch budget does not match')

    output_verbosity = str(plan.get('output_verbosity') or '').strip()
    if len(output_verbosity) > TABULAR_GENERATION_PLAN_MAX_GUIDANCE_CHARS:
        raise ValueError('Stored generation plan output guidance is too long')

    output_fields = plan.get('output_fields')
    if not isinstance(output_fields, list) or len(output_fields) < 3:
        raise ValueError('Stored generation plan output fields are invalid')
    expected_server_fields = [
        (TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD, 'integer'),
        (TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD, 'string'),
    ]
    for output_field, (expected_name, expected_type) in zip(output_fields[:2], expected_server_fields):
        if not isinstance(output_field, dict) or set(output_field) != {
            'name',
            'description',
            'type',
            'nullable',
            'source',
        }:
            raise ValueError('Stored generation plan server field properties are invalid')
        if output_field.get('name') != expected_name:
            raise ValueError('Stored generation plan server fields are invalid')
        if output_field.get('type') != expected_type or output_field.get('source') != 'server':
            raise ValueError('Stored generation plan server field contract is invalid')
        if output_field.get('nullable') is not False:
            raise ValueError('Stored generation plan server fields cannot be nullable')
        description = str(output_field.get('description') or '').strip()
        if not description or len(description) > TABULAR_GENERATION_PLAN_MAX_FIELD_DESCRIPTION_CHARS:
            raise ValueError('Stored generation plan server field description is invalid')
    normalized_public_fields = _validate_tabular_generation_plan_output_fields(
        output_fields[2:],
        allowed_sources={'llm'} if legacy_plan else {'llm', 'server'},
    )
    if normalized_public_fields != output_fields[2:]:
        raise ValueError('Stored generation plan output fields are not normalized')
    if not legacy_plan:
        public_output_schema = [field['name'] for field in normalized_public_fields]
        normalized_transformation_spec = normalize_tabular_transformation_spec(
            plan.get('transformation_spec'),
            public_output_schema=public_output_schema,
        )
        if normalized_transformation_spec != plan.get('transformation_spec'):
            raise ValueError('Stored generation plan transformation specification is not normalized')
        _validate_tabular_generation_plan_field_ownership(
            normalized_public_fields,
            normalized_transformation_spec,
        )
        normalized_review = _normalize_tabular_generation_plan_review(
            plan.get('review'),
            public_output_schema,
        )
        if normalized_review != plan.get('review'):
            raise ValueError('Stored generation plan review is not normalized')
    return plan


def _get_tabular_generation_plan_output_schema(plan):
    return [
        str(output_field.get('name') or '').strip()
        for output_field in (plan or {}).get('output_fields') or []
        if isinstance(output_field, dict)
    ]


def _get_tabular_generation_plan_llm_fields(plan):
    return [
        output_field
        for output_field in (plan or {}).get('output_fields') or []
        if isinstance(output_field, dict)
        and str(output_field.get('source') or '').strip().lower() == 'llm'
    ]


def _get_tabular_generation_plan_public_fields(plan):
    return [
        output_field
        for output_field in (plan or {}).get('output_fields') or []
        if isinstance(output_field, dict)
        and str(output_field.get('name') or '').strip() not in {
            TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
            TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
        }
    ]


def _normalize_tabular_generation_plan_review(review_payload, expected_fields, reviewer_model=None):
    if not isinstance(review_payload, dict):
        raise ValueError('Generation plan review was not a JSON object')
    payload_keys = {'status', 'represented_fields', 'reason_codes'}
    stored_keys = payload_keys | {'version', 'model'}
    if set(review_payload) not in {frozenset(payload_keys), frozenset(stored_keys)}:
        raise ValueError('Generation plan review contains invalid properties')

    status = str(review_payload.get('status') or '').strip().lower()
    if status not in TABULAR_GENERATION_PLAN_REVIEW_STATUSES:
        raise ValueError('Generation plan review status is unsupported')
    represented_fields = [
        str(field_name or '').strip()
        for field_name in list(review_payload.get('represented_fields') or [])
        if str(field_name or '').strip()
    ]
    if len(represented_fields) != len(set(represented_fields)):
        raise ValueError('Generation plan review contains duplicate represented fields')
    normalized_expected_fields = [str(field_name or '').strip() for field_name in expected_fields]
    if represented_fields != normalized_expected_fields:
        raise ValueError('Generation plan review does not cover every public output field in order')

    reason_codes = [
        str(reason_code or '').strip().lower()
        for reason_code in list(review_payload.get('reason_codes') or [])
        if str(reason_code or '').strip()
    ]
    if len(reason_codes) > TABULAR_GENERATION_PLAN_MAX_REVIEW_REASON_CODES:
        raise ValueError('Generation plan review contains too many reason codes')
    if len(reason_codes) != len(set(reason_codes)):
        raise ValueError('Generation plan review contains duplicate reason codes')
    if set(reason_codes) - TABULAR_GENERATION_PLAN_REVIEW_REASON_CODES:
        raise ValueError('Generation plan review contains an unsupported reason code')
    if status == 'passed' and reason_codes:
        raise ValueError('Passed generation plan review cannot contain failure reasons')
    if status == 'failed' and not reason_codes:
        raise ValueError('Failed generation plan review requires a reason code')

    model_payload = reviewer_model if reviewer_model is not None else review_payload.get('model')
    normalized_model = {
        field_name: str((model_payload or {}).get(field_name) or '').strip()
        for field_name in ('endpoint_id', 'model_id', 'deployment')
    }
    if not any(normalized_model.values()) or any(len(value) > 500 for value in normalized_model.values()):
        raise ValueError('Generation plan review model identity is invalid')
    return {
        'version': TABULAR_GENERATION_PLAN_REVIEW_VERSION,
        'status': status,
        'represented_fields': represented_fields,
        'reason_codes': reason_codes,
        'model': normalized_model,
    }


def _finalize_tabular_generation_plan_review(plan, review_payload, reviewer_model):
    if _safe_int((plan or {}).get('version')) != TABULAR_GENERATION_PLAN_VERSION:
        raise ValueError('Only current generation plans can receive a new review')
    finalized_plan = dict(plan or {})
    finalized_plan.pop('plan_hash', None)
    public_fields = [
        field['name']
        for field in _get_tabular_generation_plan_public_fields(finalized_plan)
    ]
    review = _normalize_tabular_generation_plan_review(
        review_payload,
        public_fields,
        reviewer_model=reviewer_model,
    )
    if review['status'] != 'passed':
        raise ValueError('Generation plan review did not pass')
    finalized_plan['review'] = review
    finalized_plan['plan_hash'] = _hash_tabular_generation_plan(finalized_plan)
    return finalized_plan


def _get_compact_plan_hash_prefix(plan):
    plan_hash = str((plan or {}).get('plan_hash') or '').strip()
    if not plan_hash:
        raise ValueError('Compact response plan hash is missing')
    return plan_hash[:TABULAR_COMPACT_PLAN_HASH_PREFIX_LENGTH]


def _build_compact_batch_row_key(row_index):
    return f'r{_safe_int(row_index, minimum=1)}'


def _build_compact_batch_key_map(source_rows):
    key_map = {}
    ordered_keys = []
    for row_index, source_row in enumerate(source_rows or [], start=1):
        if not isinstance(source_row, dict):
            raise ValueError(f'Source row {row_index} is not an object')
        row_key = _build_compact_batch_row_key(row_index)
        ordered_keys.append(row_key)
        key_map[row_key] = source_row
    return ordered_keys, key_map


def _build_compact_prompt_rows(source_rows):
    prompt_rows = []
    ordered_keys, _ = _build_compact_batch_key_map(source_rows)
    for row_key, source_row in zip(ordered_keys, source_rows or []):
        prompt_row = {
            TABULAR_EXPORT_INPUT_ROW_KEY_FIELD: row_key,
        }
        prompt_row.update({
            str(field_name): field_value
            for field_name, field_value in source_row.items()
            if str(field_name) not in TABULAR_GENERATION_PLAN_RESERVED_FIELDS
        })
        prompt_rows.append(prompt_row)
    return prompt_rows


def _validate_compact_row_field_value(field_contract, field_value, row_key):
    field_name = str((field_contract or {}).get('name') or '').strip()
    field_type = str((field_contract or {}).get('type') or '').strip().lower()
    if field_value is None:
        if field_contract.get('nullable') is True:
            return
        raise ValueError(f'Compact row {row_key} returned null for non-nullable field {field_name}')

    type_matches = (
        (field_type == 'string' and isinstance(field_value, str))
        or (field_type == 'boolean' and isinstance(field_value, bool))
        or (field_type == 'integer' and isinstance(field_value, int) and not isinstance(field_value, bool))
        or (field_type == 'number' and isinstance(field_value, (int, float)) and not isinstance(field_value, bool))
        or (field_type == 'array' and isinstance(field_value, list))
        or (field_type == 'object' and isinstance(field_value, dict))
    )
    if not type_matches:
        raise ValueError(
            f'Compact row {row_key} field {field_name} did not match expected {field_type} value type'
        )


def _parse_compact_row_array_entries(response_content, source_rows, generation_plan):
    if not isinstance(generation_plan, dict):
        raise ValueError('Compact response validation requires an active generation plan')
    payload = _parse_generated_json_object(response_content)
    if not isinstance(payload, dict):
        raise ValueError('Compact response was not a JSON object')
    if set(payload) != {'p', 'rows'}:
        raise ValueError('Compact response contained unsupported top-level properties')

    expected_prefix = _get_compact_plan_hash_prefix(generation_plan)
    if str(payload.get('p') or '').strip() != expected_prefix:
        raise ValueError('Compact response plan hash prefix mismatch')
    compact_rows = payload.get('rows')
    if not isinstance(compact_rows, list):
        raise ValueError('Compact response rows must be an array')

    llm_fields = _get_tabular_generation_plan_llm_fields(generation_plan)
    if not llm_fields:
        raise ValueError('Compact response plan has no LLM output fields')
    expected_width = 1 + len(llm_fields)
    ordered_keys, key_map = _build_compact_batch_key_map(source_rows)
    entries_by_key = {}
    for response_row_index, compact_row in enumerate(compact_rows, start=1):
        if not isinstance(compact_row, list):
            raise ValueError(f'Compact response row {response_row_index} was not an array')
        if len(compact_row) != expected_width:
            raise ValueError(
                f'Compact response row {response_row_index} had {len(compact_row)} value(s); '
                f'expected {expected_width}'
            )
        row_key = str(compact_row[0] or '').strip()
        if row_key not in key_map:
            raise ValueError(f'Compact response included unknown row key {row_key}')
        if row_key in entries_by_key:
            raise ValueError(f'Compact response duplicated row key {row_key}')

        source_row = key_map[row_key]
        generated_entry = {
            TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD: str(
                source_row.get(TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD) or ''
            ).strip(),
        }
        for field_contract, field_value in zip(llm_fields, compact_row[1:]):
            _validate_compact_row_field_value(field_contract, field_value, row_key)
            generated_entry[str(field_contract.get('name') or '').strip()] = field_value
        entries_by_key[row_key] = generated_entry

    missing_keys = [row_key for row_key in ordered_keys if row_key not in entries_by_key]
    if missing_keys:
        raise ValueError(f'Compact response missed row key(s): {missing_keys}')
    return [entries_by_key[row_key] for row_key in ordered_keys]


def _normalize_tabular_generation_rollout_settings(settings):
    settings = settings or {}
    return {
        'tabular_generation_rollout_percentage': _settings_int(
            settings,
            'tabular_generation_rollout_percentage',
            TABULAR_GENERATION_ROLLOUT_DEFAULT_PERCENTAGE,
            minimum=0,
            maximum=100,
        ),
        'tabular_background_handoff_mode': _settings_mode(
            settings,
            'tabular_background_handoff_mode',
            'legacy',
            TABULAR_ROLLOUT_HANDOFF_MODES,
        ),
        'tabular_generation_plan_mode': _settings_mode(
            settings,
            'tabular_generation_plan_mode',
            'shadow',
            TABULAR_ROLLOUT_PLANNER_MODES,
        ),
        'tabular_semantic_validation_mode': _settings_mode(
            settings,
            'tabular_semantic_validation_mode',
            'off',
            TABULAR_SEMANTIC_VALIDATION_MODES,
        ),
        'tabular_semantic_repair_max_attempts': _settings_int(
            settings,
            'tabular_semantic_repair_max_attempts',
            TABULAR_SEMANTIC_DEFAULT_REPAIR_ATTEMPTS,
            minimum=0,
            maximum=5,
        ),
        'tabular_semantic_repair_max_rows': _settings_int(
            settings,
            'tabular_semantic_repair_max_rows',
            TABULAR_SEMANTIC_DEFAULT_MAX_REPAIR_ROWS,
            minimum=1,
            maximum=500,
        ),
        'enable_tabular_generation_plan': _settings_bool(
            settings,
            'enable_tabular_generation_plan',
            True,
        ),
        'enable_tabular_compact_response_protocol': _settings_bool(
            settings,
            'enable_tabular_compact_response_protocol',
            False,
        ),
        'enable_tabular_completion_driven_checkpointing': _settings_bool(
            settings,
            'enable_tabular_completion_driven_checkpointing',
            True,
        ),
        'enable_tabular_rolling_worker_pool': _settings_bool(
            settings,
            'enable_tabular_rolling_worker_pool',
            False,
        ),
        'enable_tabular_independent_batch_retries': _settings_bool(
            settings,
            'enable_tabular_independent_batch_retries',
            False,
        ),
        'enable_tabular_generation_balanced_batches': _settings_bool(
            settings,
            'enable_tabular_generation_balanced_batches',
            True,
        ),
        'tabular_generation_checkpoint_writer_concurrency': _settings_int(
            settings,
            'tabular_generation_checkpoint_writer_concurrency',
            TABULAR_GENERATION_DEFAULT_CHECKPOINT_WRITER_CONCURRENCY,
            minimum=1,
            maximum=16,
        ),
        'tabular_generation_heartbeat_seconds': _settings_int(
            settings,
            'tabular_generation_heartbeat_seconds',
            TABULAR_GENERATION_DEFAULT_HEARTBEAT_SECONDS,
            minimum=5,
            maximum=300,
        ),
        'tabular_generation_stale_seconds': _settings_int(
            settings,
            'tabular_generation_stale_seconds',
            TABULAR_GENERATION_DEFAULT_STALE_SECONDS,
            minimum=60,
            maximum=900,
        ),
        'tabular_generation_systemic_failure_threshold': _settings_float(
            settings,
            'tabular_generation_systemic_failure_threshold',
            TABULAR_GENERATION_DEFAULT_SYSTEMIC_FAILURE_THRESHOLD,
            minimum=0.0,
            maximum=1.0,
        ),
    }


def _get_tabular_generation_rollout_bucket(user_id, conversation_id, run_id):
    assignment_key = ':'.join((
        f'v{TABULAR_GENERATION_ROLLOUT_HASH_VERSION}',
        str(user_id or '').strip(),
        str(conversation_id or '').strip(),
        str(run_id or '').strip(),
    ))
    assignment_digest = hashlib.sha256(assignment_key.encode('utf-8')).digest()
    return int.from_bytes(assignment_digest[:8], byteorder='big') % TABULAR_GENERATION_ROLLOUT_BUCKET_COUNT + 1


def _build_tabular_generation_rollout_assignment(settings, user_id, conversation_id, run_id):
    rollout_settings = _normalize_tabular_generation_rollout_settings(settings)
    rollout_percentage = rollout_settings['tabular_generation_rollout_percentage']
    rollout_bucket = _get_tabular_generation_rollout_bucket(user_id, conversation_id, run_id)
    rollout_cohort = (
        TABULAR_GENERATION_ROLLOUT_COHORT_CANARY
        if rollout_bucket <= rollout_percentage
        else TABULAR_GENERATION_ROLLOUT_COHORT_CONTROL
    )
    if rollout_cohort == TABULAR_GENERATION_ROLLOUT_COHORT_CONTROL:
        rollout_settings.update({
            'tabular_background_handoff_mode': 'legacy',
            'tabular_generation_plan_mode': 'off',
            'tabular_semantic_validation_mode': 'off',
            'enable_tabular_generation_plan': False,
            'enable_tabular_compact_response_protocol': False,
            'enable_tabular_completion_driven_checkpointing': False,
            'enable_tabular_rolling_worker_pool': False,
            'enable_tabular_independent_batch_retries': False,
            'enable_tabular_generation_balanced_batches': False,
        })
    rollout_settings.update({
        'tabular_generation_rollout_bucket': rollout_bucket,
        'tabular_generation_rollout_cohort': rollout_cohort,
        'tabular_generation_rollout_hash_version': TABULAR_GENERATION_ROLLOUT_HASH_VERSION,
    })
    return rollout_settings


def _get_tabular_generation_rollout_settings_for_run(run=None, settings=None):
    rollout_settings = (run or {}).get('generation_rollout_settings') if isinstance(run, dict) else None
    if isinstance(rollout_settings, dict) and rollout_settings:
        normalized_rollout_settings = _normalize_tabular_generation_rollout_settings(rollout_settings)
        if 'tabular_generation_stale_seconds' not in rollout_settings:
            normalized_rollout_settings['tabular_generation_stale_seconds'] = TABULAR_EXPORT_DEFAULT_STALE_SECONDS
        return normalized_rollout_settings
    if isinstance(run, dict):
        return _normalize_tabular_generation_rollout_settings({
            'tabular_generation_rollout_percentage': 0,
            'tabular_background_handoff_mode': 'legacy',
            'tabular_generation_plan_mode': 'off',
            'enable_tabular_generation_plan': False,
            'enable_tabular_compact_response_protocol': False,
            'enable_tabular_completion_driven_checkpointing': False,
            'enable_tabular_rolling_worker_pool': False,
            'enable_tabular_independent_batch_retries': False,
            'enable_tabular_generation_balanced_batches': False,
            'tabular_generation_stale_seconds': TABULAR_EXPORT_DEFAULT_STALE_SECONDS,
        })
    return _normalize_tabular_generation_rollout_settings(settings or {})


def _select_tabular_executor_mode(
    rollout_settings,
    requested_plan_mode,
    task_type,
    passthrough_input_rows=False,
):
    normalized_rollout_settings = _normalize_tabular_generation_rollout_settings(rollout_settings or {})
    normalized_task_type = _normalize_tabular_run_task_type(task_type)
    if (
        normalized_rollout_settings.get('enable_tabular_rolling_worker_pool')
        and normalized_rollout_settings.get('enable_tabular_completion_driven_checkpointing')
        and str(requested_plan_mode or '').strip().lower() == 'active'
        and normalized_task_type == TABULAR_RUN_TASK_STRUCTURED_EXPORT
        and not passthrough_input_rows
    ):
        return TABULAR_EXECUTOR_MODE_ROLLING_POOL
    return TABULAR_EXECUTOR_MODE_FIXED_WINDOW


def _select_tabular_retry_mode(rollout_settings, executor_mode):
    if (
        str(executor_mode or '').strip() == TABULAR_EXECUTOR_MODE_ROLLING_POOL
        and _settings_bool(rollout_settings, 'enable_tabular_independent_batch_retries', False)
    ):
        return TABULAR_RETRY_MODE_INDEPENDENT_BATCH
    return TABULAR_RETRY_MODE_RUN_LEVEL


def _is_rolling_executor_ready(run):
    if str((run or {}).get('executor_mode') or '').strip() != TABULAR_EXECUTOR_MODE_ROLLING_POOL:
        return False
    return (
        _normalize_tabular_run_task_type((run or {}).get('task_type')) == TABULAR_RUN_TASK_STRUCTURED_EXPORT
        and not (run or {}).get('passthrough_input_rows')
        and _get_tabular_generation_plan_mode(run) == 'active'
        and (run or {}).get('plan_status') == 'ready'
        and bool((run or {}).get('plan_blob_path'))
        and bool((run or {}).get('plan_hash'))
        and bool((run or {}).get('output_schema'))
    )


def _downgrade_rolling_executor_to_fixed_window(run, reason):
    if str((run or {}).get('executor_mode') or '').strip() != TABULAR_EXECUTOR_MODE_ROLLING_POOL:
        return run
    now = _now_iso()
    run.update({
        'executor_mode': TABULAR_EXECUTOR_MODE_FIXED_WINDOW,
        'retry_mode': TABULAR_RETRY_MODE_RUN_LEVEL,
        'updated_at': now,
        'last_heartbeat_at': now,
        'last_message': f'Rolling worker pool unavailable; continuing with fixed windows ({reason})',
    })
    return _replace_claimed_run(run)


def _sync_tabular_generation_contract_fields(run):
    if not isinstance(run, dict):
        return run

    batch_count = _safe_int(run.get('batch_count'))
    completed_batches = _safe_int(run.get('completed_batches'))
    processed_rows = _safe_int(run.get('processed_rows'))
    planned_batch_count = _safe_int(run.get('planned_batch_count'))
    if planned_batch_count <= 0 and batch_count:
        planned_batch_count = batch_count

    completed_batch_count = _safe_int(run.get('completed_batch_count'))
    if completed_batch_count <= 0 and completed_batches:
        completed_batch_count = completed_batches

    highest_contiguous_batch = _safe_int(run.get('highest_contiguous_batch'))
    if highest_contiguous_batch <= 0 and completed_batches:
        highest_contiguous_batch = completed_batches

    checkpointed_row_count = _safe_int(run.get('checkpointed_row_count'))
    if checkpointed_row_count <= 0 and processed_rows:
        checkpointed_row_count = processed_rows

    run.setdefault('generation_contract_version', TABULAR_GENERATION_CONTRACT_VERSION)
    run.setdefault('response_protocol_version', TABULAR_RESPONSE_PROTOCOL_OBJECT_V1)
    run.setdefault('executor_mode', TABULAR_EXECUTOR_MODE_FIXED_WINDOW)
    run.setdefault('retry_mode', TABULAR_RETRY_MODE_RUN_LEVEL)
    run.setdefault('plan_blob_path', None)
    run.setdefault('plan_hash', None)
    run['planned_batch_count'] = planned_batch_count
    run['completed_batch_count'] = completed_batch_count
    run['highest_contiguous_batch'] = highest_contiguous_batch
    run['active_batch_count'] = _safe_int(run.get('active_batch_count'))
    run['pending_batch_count'] = _safe_int(run.get('pending_batch_count'))
    run['checkpointing_batch_count'] = _safe_int(run.get('checkpointing_batch_count'))
    run['retry_wait_batch_count'] = _safe_int(run.get('retry_wait_batch_count'))
    run['exhausted_batch_count'] = _safe_int(run.get('exhausted_batch_count'))
    run['systemic_failure_circuit_open'] = bool(run.get('systemic_failure_circuit_open'))
    run.setdefault('systemic_failure_category', None)
    run.setdefault('systemic_failure_signature', None)
    run.setdefault('systemic_failure_opened_at', None)
    run['lineage_schema'] = _get_tabular_run_lineage_schema(run)
    run['public_output_schema'] = _get_tabular_run_public_output_schema(run)
    run['internal_checkpoint_schema'] = _get_tabular_run_internal_checkpoint_schema(run)
    run['checkpointed_row_count'] = checkpointed_row_count
    run.setdefault('generation_started_at', run.get('started_at'))
    run.setdefault('generation_completed_at', None)
    return run


def _get_tabular_run_lineage_schema(run):
    raw_schema = list((run or {}).get('lineage_schema') or [
        TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
        TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
    ])
    normalized_schema = []
    seen_fields = set()
    for field_name in raw_schema:
        normalized_field = str(field_name or '').strip()
        if not normalized_field or normalized_field in seen_fields:
            continue
        if not is_analysis_internal_lineage_field(normalized_field):
            continue
        seen_fields.add(normalized_field)
        normalized_schema.append(normalized_field)
    return normalized_schema or [
        TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
        TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
    ]


def _get_tabular_run_public_output_schema(run):
    raw_public_schema = list((run or {}).get('public_output_schema') or [])
    if not raw_public_schema:
        deliverable_contract = (
            ((run or {}).get('tabular_planner_metadata') or {}).get('deliverable_contract')
            if isinstance((run or {}).get('tabular_planner_metadata'), dict)
            else {}
        )
        raw_public_schema = list((deliverable_contract or {}).get('public_output_schema') or [])
    if not raw_public_schema:
        raw_public_schema = [
            field_name
            for field_name in list((run or {}).get('output_schema') or [])
            if not is_analysis_internal_lineage_field(field_name)
        ]

    normalized_schema = []
    seen_fields = set()
    for field_name in raw_public_schema:
        normalized_field = str(field_name or '').strip()
        if not normalized_field or normalized_field in seen_fields:
            continue
        if is_analysis_internal_lineage_field(normalized_field):
            continue
        seen_fields.add(normalized_field)
        normalized_schema.append(normalized_field)
    return normalized_schema


def _get_tabular_run_internal_checkpoint_schema(run):
    raw_internal_schema = list((run or {}).get('internal_checkpoint_schema') or [])
    if raw_internal_schema:
        return [str(field_name or '').strip() for field_name in raw_internal_schema if str(field_name or '').strip()]
    output_schema = list((run or {}).get('output_schema') or [])
    if output_schema:
        return [str(field_name or '').strip() for field_name in output_schema if str(field_name or '').strip()]
    return _get_tabular_run_lineage_schema(run) + _get_tabular_run_public_output_schema(run)


def _get_tabular_run_transformation_spec(run, public_output_schema=None):
    raw_spec = (run or {}).get('transformation_spec')
    if not raw_spec:
        deliverable_contract = (
            ((run or {}).get('tabular_planner_metadata') or {}).get('deliverable_contract')
            if isinstance((run or {}).get('tabular_planner_metadata'), dict)
            else {}
        )
        raw_spec = (deliverable_contract or {}).get('transformation_spec')
    if not raw_spec:
        return {}
    return normalize_tabular_transformation_spec(
        raw_spec,
        public_output_schema=public_output_schema or _get_tabular_run_public_output_schema(run),
    )


def _get_public_fields_from_output_schema(output_schema):
    return [
        str(field_name or '').strip()
        for field_name in list(output_schema or [])
        if str(field_name or '').strip()
        and not is_analysis_internal_lineage_field(field_name)
    ]


def _get_lineage_fields_from_output_schema(output_schema):
    lineage_fields = [
        str(field_name or '').strip()
        for field_name in list(output_schema or [])
        if str(field_name or '').strip()
        and is_analysis_internal_lineage_field(field_name)
    ]
    return lineage_fields or [
        TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
        TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
    ]


def _build_model_expected_output_schema(expected_output_schema, transformation_spec=None):
    if not transformation_spec:
        return list(expected_output_schema or [])
    public_schema = _get_public_fields_from_output_schema(expected_output_schema)
    if not public_schema:
        return list(expected_output_schema or [])
    model_fields = get_tabular_transformation_model_fields(
        transformation_spec,
        public_output_schema=public_schema,
    )
    return _get_lineage_fields_from_output_schema(expected_output_schema) + model_fields


def _merge_deterministic_transformation_entries(
    source_rows,
    generated_entries,
    expected_output_schema,
    transformation_spec=None,
):
    if not transformation_spec:
        return generated_entries, list(expected_output_schema or [])
    final_output_schema = list(expected_output_schema or [])
    public_schema = _get_public_fields_from_output_schema(final_output_schema)
    if not public_schema:
        return generated_entries, final_output_schema
    normalized_spec = normalize_tabular_transformation_spec(
        transformation_spec,
        public_output_schema=public_schema,
    )
    if not normalized_spec:
        return generated_entries, final_output_schema

    merged_entries = []
    for row_index, (source_row, generated_entry) in enumerate(
        zip(source_rows or [], generated_entries or []),
        start=1,
    ):
        deterministic_values = evaluate_tabular_transformation_row(normalized_spec, source_row)
        merged_entry = {}
        for field_name in final_output_schema:
            if field_name in deterministic_values:
                merged_entry[field_name] = deterministic_values.get(field_name)
            elif field_name in generated_entry:
                merged_entry[field_name] = generated_entry.get(field_name)
            elif is_analysis_internal_lineage_field(field_name):
                merged_entry[field_name] = generated_entry.get(field_name)
            else:
                raise ValueError(
                    f'Deterministic transformation merge missing field {field_name} at row {row_index}'
                )
        merged_entries.append(merged_entry)
    return merged_entries, final_output_schema


def _get_tabular_run_serialized_public_schema(run):
    public_schema = _get_tabular_run_public_output_schema(run)
    if public_schema:
        return public_schema
    return [
        field_name
        for field_name in list((run or {}).get('output_schema') or [])
        if not is_analysis_internal_lineage_field(field_name)
    ]


def _build_generation_progress_contract_fields(run, completed_batches, processed_rows):
    batch_count = _safe_int((run or {}).get('batch_count'))
    normalized_completed_batches = _safe_int(completed_batches)
    normalized_processed_rows = _safe_int(processed_rows)
    planned_batch_count = _safe_int((run or {}).get('planned_batch_count'))
    if planned_batch_count <= 0 and batch_count:
        planned_batch_count = batch_count
    return {
        'planned_batch_count': planned_batch_count,
        'completed_batch_count': normalized_completed_batches,
        'highest_contiguous_batch': normalized_completed_batches,
        'active_batch_count': 0,
        'pending_batch_count': _safe_int((run or {}).get('pending_batch_count')),
        'checkpointing_batch_count': _safe_int((run or {}).get('checkpointing_batch_count')),
        'retry_wait_batch_count': _safe_int((run or {}).get('retry_wait_batch_count')),
        'exhausted_batch_count': _safe_int((run or {}).get('exhausted_batch_count')),
        'checkpointed_row_count': normalized_processed_rows,
    }


def _extract_tabular_response_usage(result):
    def read_usage_value(source, field_names):
        if source is None:
            return None
        for field_name in field_names:
            if isinstance(source, dict):
                value = source.get(field_name)
            else:
                value = getattr(source, field_name, None)
            parsed_value = _safe_int(value, default=0)
            if parsed_value:
                return parsed_value
        return None

    first_message = result[0] if result else None
    usage_sources = []
    for source in (
        getattr(first_message, 'metadata', None),
        getattr(first_message, 'usage', None),
        getattr(getattr(first_message, 'inner_content', None), 'usage', None),
    ):
        if source is not None:
            usage_sources.append(source)
        if isinstance(source, dict):
            for nested_key in ('usage', 'token_usage', 'tokenUsage'):
                nested_source = source.get(nested_key)
                if nested_source is not None:
                    usage_sources.append(nested_source)

    usage = {
        'input_token_count': None,
        'output_token_count': None,
        'total_token_count': None,
    }
    for source in usage_sources:
        if usage['input_token_count'] is None:
            usage['input_token_count'] = read_usage_value(
                source,
                ('prompt_tokens', 'input_tokens', 'promptTokens', 'inputTokens'),
            )
        if usage['output_token_count'] is None:
            usage['output_token_count'] = read_usage_value(
                source,
                ('completion_tokens', 'output_tokens', 'completionTokens', 'outputTokens'),
            )
        if usage['total_token_count'] is None:
            usage['total_token_count'] = read_usage_value(
                source,
                ('total_tokens', 'totalTokens'),
            )
    return usage


def _resolve_tabular_batch_concurrency(settings, batch_count):
    configured_concurrency = (settings or {}).get('tabular_generated_output_batch_concurrency')
    if configured_concurrency not in (None, ''):
        return _safe_int(
            configured_concurrency,
            default=TABULAR_EXPORT_DEFAULT_BATCH_CONCURRENCY,
            minimum=1,
            maximum=TABULAR_EXPORT_MAX_BATCH_CONCURRENCY,
        )

    normalized_batch_count = _safe_int(batch_count, minimum=1)
    if normalized_batch_count <= 4:
        return normalized_batch_count
    if normalized_batch_count < TABULAR_EXPORT_DEFAULT_BATCH_CONCURRENCY:
        return 4
    if normalized_batch_count < TABULAR_EXPORT_HIGH_CONCURRENCY_BATCH_THRESHOLD:
        return TABULAR_EXPORT_DEFAULT_BATCH_CONCURRENCY
    if normalized_batch_count < TABULAR_EXPORT_MAX_CONCURRENCY_BATCH_THRESHOLD:
        return TABULAR_EXPORT_HIGH_BATCH_CONCURRENCY
    return TABULAR_EXPORT_MAX_BATCH_CONCURRENCY


def _normalize_tabular_run_task_type(task_type):
    normalized_task_type = str(task_type or '').strip().lower()
    if normalized_task_type in TABULAR_RUN_TASK_TYPES:
        return normalized_task_type
    return TABULAR_RUN_TASK_STRUCTURED_EXPORT


def _is_tabular_analysis_task(task_type):
    return _normalize_tabular_run_task_type(task_type) in {
        TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS,
        TABULAR_RUN_TASK_COMBINED,
    }


def _is_tabular_combined_task(task_type):
    return _normalize_tabular_run_task_type(task_type) == TABULAR_RUN_TASK_COMBINED


def _resolve_tabular_schema_probe_rows(
    settings,
    requested_plan_mode,
    task_type,
    row_count,
    max_batch_rows,
):
    if str(requested_plan_mode or '').strip().lower() == 'active':
        return 0
    if _normalize_tabular_run_task_type(task_type) not in {
        TABULAR_RUN_TASK_STRUCTURED_EXPORT,
        TABULAR_RUN_TASK_COMBINED,
    }:
        return 0
    return min(
        _settings_int(
            settings or {},
            'tabular_generation_schema_probe_rows',
            TABULAR_EXPORT_DEFAULT_SCHEMA_PROBE_ROWS,
            minimum=1,
            maximum=25,
        ),
        _safe_int(row_count, minimum=0),
        _safe_int(max_batch_rows, minimum=1),
    )


def _estimate_tabular_source_batch_count(row_count, max_batch_rows, schema_probe_rows=0):
    normalized_row_count = _safe_int(row_count, minimum=0)
    normalized_max_batch_rows = _safe_int(max_batch_rows, minimum=1)
    normalized_probe_rows = min(
        _safe_int(schema_probe_rows, minimum=0),
        normalized_row_count,
        normalized_max_batch_rows,
    )
    if normalized_probe_rows and normalized_row_count > normalized_probe_rows:
        return 1 + math.ceil(
            (normalized_row_count - normalized_probe_rows) / normalized_max_batch_rows
        )
    return max(1, math.ceil(normalized_row_count / normalized_max_batch_rows))


def _resolve_tabular_source_batch_capacity(
    max_batch_rows,
    max_batch_chars,
    estimated_serialized_row_chars=0,
):
    normalized_max_batch_rows = _safe_int(max_batch_rows, minimum=1)
    normalized_max_batch_chars = _safe_int(max_batch_chars, minimum=1)
    normalized_estimated_row_chars = _safe_int(
        estimated_serialized_row_chars,
        minimum=0,
    )
    if not normalized_estimated_row_chars:
        return normalized_max_batch_rows
    character_limited_rows = max(
        1,
        normalized_max_batch_chars // normalized_estimated_row_chars,
    )
    return min(normalized_max_batch_rows, character_limited_rows)


def _balance_tabular_source_batch_rows(
    settings,
    row_count,
    max_batch_rows,
    schema_probe_rows=0,
):
    normalized_row_count = _safe_int(row_count, minimum=0)
    normalized_max_batch_rows = _safe_int(max_batch_rows, minimum=1)
    normalized_probe_rows = min(
        _safe_int(schema_probe_rows, minimum=0),
        normalized_row_count,
        normalized_max_batch_rows,
    )
    remaining_rows = max(normalized_row_count - normalized_probe_rows, 0)
    if not remaining_rows or not _settings_bool(
        settings or {},
        'enable_tabular_generation_balanced_batches',
        True,
    ):
        return normalized_max_batch_rows

    unbalanced_batch_count = math.ceil(remaining_rows / normalized_max_batch_rows)
    total_batch_count = unbalanced_batch_count + (1 if normalized_probe_rows else 0)
    batch_concurrency = _resolve_tabular_batch_concurrency(settings or {}, total_batch_count)
    if unbalanced_batch_count <= batch_concurrency or unbalanced_batch_count % batch_concurrency == 0:
        return normalized_max_batch_rows

    concurrency_waves = math.ceil(unbalanced_batch_count / batch_concurrency)
    balanced_batch_count = concurrency_waves * batch_concurrency
    return min(
        normalized_max_batch_rows,
        max(1, math.ceil(remaining_rows / balanced_batch_count)),
    )


def _get_tabular_source_batch_row_limit(source_descriptor, staged_batch_count):
    max_batch_rows = _safe_int(
        (source_descriptor or {}).get('batch_max_rows'),
        default=TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_ROWS,
        minimum=1,
        maximum=TABULAR_EXPORT_MAX_SOURCE_BATCH_ROWS,
    )
    schema_probe_rows = _safe_int(
        (source_descriptor or {}).get('schema_probe_rows'),
        default=0,
        minimum=0,
        maximum=max_batch_rows,
    )
    if schema_probe_rows and _safe_int(staged_batch_count, minimum=0) == 0:
        return schema_probe_rows
    return max_batch_rows


def _iter_exception_chain(exc):
    visited = set()
    pending = [exc]
    while pending:
        current = pending.pop(0)
        if current is None:
            continue
        current_id = id(current)
        if current_id in visited:
            continue
        visited.add(current_id)
        yield current

        for related in (getattr(current, '__cause__', None), getattr(current, '__context__', None)):
            if related is not None:
                pending.append(related)
        for arg in getattr(current, 'args', ()) or ():
            if isinstance(arg, BaseException):
                pending.append(arg)


def _exception_status_code(exc):
    for candidate in _iter_exception_chain(exc):
        status_code = getattr(candidate, 'status_code', None)
        if status_code is None:
            response = getattr(candidate, 'response', None)
            status_code = getattr(response, 'status_code', None) if response is not None else None
        parsed_status_code = _safe_int(status_code, default=0)
        if parsed_status_code:
            return parsed_status_code
    return 0


def _is_retryable_export_error_message(error_message):
    normalized_message = str(error_message or '').lower()
    return any(marker in normalized_message for marker in TABULAR_EXPORT_RETRYABLE_MESSAGE_MARKERS)


def _is_retryable_model_validation_error_message(error_message):
    normalized_message = str(error_message or '').lower()
    return any(
        marker in normalized_message
        for marker in TABULAR_EXPORT_MODEL_VALIDATION_RETRYABLE_MESSAGE_MARKERS
    )


def _is_retryable_export_error(exc):
    status_code = _exception_status_code(exc)
    if status_code in TABULAR_EXPORT_RETRYABLE_STATUS_CODES:
        return True

    for candidate in _iter_exception_chain(exc):
        class_name = candidate.__class__.__name__
        if class_name in TABULAR_EXPORT_RETRYABLE_EXCEPTION_NAMES:
            return True
        if _is_retryable_export_error_message(candidate):
            return True
    return _is_retryable_export_error_message(exc)


def _is_retryable_model_validation_error(exc):
    for candidate in _iter_exception_chain(exc):
        if _is_retryable_model_validation_error_message(candidate):
            return True
    return _is_retryable_model_validation_error_message(exc)


def _sanitize_file_base_name(file_name):
    base_name = os.path.splitext(str(file_name or '').strip())[0]
    normalized_base_name = re.sub(r'[^A-Za-z0-9._-]+', '_', base_name).strip('._')
    return normalized_base_name or 'tabular_output'


def _build_generated_file_name(source_file_name, output_format):
    timestamp_suffix = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    normalized_extension = _normalize_tabular_artifact_format(output_format)
    return f"{_sanitize_file_base_name(source_file_name)}_generated_{timestamp_suffix}.{normalized_extension}"


def _build_row_analysis_file_name(source_file_name):
    timestamp_suffix = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    return f"{_sanitize_file_base_name(source_file_name)}_row_analysis_{timestamp_suffix}.md"


def _build_analysis_file_name(source_file_name):
    timestamp_suffix = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    return f"{_sanitize_file_base_name(source_file_name)}_analysis_{timestamp_suffix}.md"


def _serialize_generated_output_value(value):
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return neutralize_csv_spreadsheet_formula(json.dumps(value, default=str, ensure_ascii=False))
    if hasattr(value, 'isoformat') and not isinstance(value, str):
        try:
            return neutralize_csv_spreadsheet_formula(value.isoformat())
        except TypeError:
            pass
    return neutralize_csv_spreadsheet_formula(value)


def _escape_markdown_text(value):
    """Render untrusted values as literal Markdown text, not active markup."""
    normalized_value = str(value or '').replace('\r\n', '\n').replace('\r', '\n').replace('\t', '    ')
    escaped_lines = []
    for line in normalized_value.split('\n'):
        escaped_line = html.escape(line, quote=False).replace('\\', '\\\\')
        escaped_line = re.sub(r'([`*_[\]{}()#+\-.!|>])', r'\\\1', escaped_line)
        escaped_lines.append(escaped_line)
    return '\n'.join(escaped_lines)


def _sanitize_generated_xml_tag_name(value, fallback_value='Field'):
    normalized_name = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(value or '').strip()).strip('._-')
    if not normalized_name:
        normalized_name = fallback_value
    if not re.match(r'^[A-Za-z_]', normalized_name):
        normalized_name = f'{fallback_value}_{normalized_name}'
    return normalized_name


def _write_generated_xml_row(output_stream, row):
    output_stream.write('  <Row>\n')
    for field_name, field_value in (row or {}).items():
        tag_name = _sanitize_generated_xml_tag_name(field_name)
        serialized_value = _serialize_generated_output_value(field_value)
        output_stream.write(f'    <{tag_name}>{escape_xml_text(serialized_value)}</{tag_name}>\n')
    output_stream.write('  </Row>\n')


def _normalize_source_identity_label(value):
    return re.sub(r'[^a-z0-9]+', '', str(value or '').strip().casefold())


def _select_source_row_identity(row, source_row_number):
    if not isinstance(row, dict):
        return str(source_row_number)

    identity_priorities = (
        'sourceidentity',
        'sourceid',
        'caseid',
        'recordid',
        'rowid',
        'commentid',
        'submissionid',
        'id',
    )
    normalized_values = {}
    for field_name, field_value in row.items():
        if field_name in {
            TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD,
            TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD,
            TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD,
        }:
            continue
        normalized_label = _normalize_source_identity_label(field_name)
        if normalized_label and field_value not in (None, '', [], {}):
            normalized_values.setdefault(normalized_label, field_value)

    for identity_label in identity_priorities:
        identity_value = normalized_values.get(identity_label)
        if identity_value not in (None, '', [], {}):
            return str(identity_value)

    for identity_label, identity_value in normalized_values.items():
        if identity_label.endswith('id') and not isinstance(identity_value, (dict, list, tuple, set)):
            return str(identity_value)

    return str(source_row_number)


def _empty_cell_as_null(value):
    """A source cell as a run holds it: an empty cell is null (from 1.0.221).

    A column read as numbers turns its empty cells into NaN, which is not a JSON value: staged
    with a lenient encoder it was written as a bare ``NaN``, read back as a float, and refused by
    the strict encoder of the retained result after every batch had completed. In run 24 every
    read of a table with one empty numeric cell failed that way (ARMY-10, TRE-14). Only NaN is an
    empty cell; any other number that is not finite is left for the commit to refuse by name.
    """
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, dict):
        return {key: _empty_cell_as_null(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_empty_cell_as_null(item) for item in value]
    return value


def _prepare_tabular_source_rows(rows, start_row=0, token_namespace=''):
    """Number, identify and token every staged row; an empty cell becomes null (from 1.0.221).

    Every operation and both source formats stage their rows through here.
    """
    try:
        normalized_start_row = max(0, int(start_row or 0))
    except (TypeError, ValueError):
        normalized_start_row = 0

    prepared_rows = []
    for row_offset, row in enumerate(rows or []):
        source_row_number = normalized_start_row + row_offset + 1
        prepared_row = _empty_cell_as_null(dict(row) if isinstance(row, dict) else {'value': row})
        prepared_row[TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD] = source_row_number
        prepared_row[TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD] = _select_source_row_identity(
            prepared_row,
            source_row_number,
        )
        token_seed = (
            f'simplechat-tabular-row:{token_namespace}:{source_row_number}:'
            f'{prepared_row[TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD]}'
        )
        prepared_row[TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD] = uuid.uuid5(
            uuid.NAMESPACE_URL,
            token_seed,
        ).hex
        prepared_rows.append(prepared_row)
    return prepared_rows


def _extend_passthrough_output_field_names(field_names, rows):
    """Union already-final passthrough row fields so sparse rows still share one schema."""
    ordered_fields = list(field_names or [])
    seen_fields = set(ordered_fields)
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for field_name in row:
            normalized_field = str(field_name)
            if normalized_field in seen_fields or is_analysis_internal_lineage_field(normalized_field):
                continue
            seen_fields.add(normalized_field)
            ordered_fields.append(normalized_field)
    return ordered_fields


def _align_passthrough_rows_to_output_fields(rows, public_output_fields):
    """Give every passthrough row the same field set before schema validation."""
    aligned_rows = []
    for row in rows or []:
        if not isinstance(row, dict):
            aligned_rows.append(row)
            continue
        aligned_row = {
            TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD: row.get(TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD),
        }
        for field_name in public_output_fields:
            aligned_row[field_name] = row.get(field_name, '')
        aligned_rows.append(aligned_row)
    return aligned_rows


def _normalize_generated_batch_entries(
    source_rows,
    generated_entries,
    expected_output_schema=None,
    require_source_token=True,
):
    source_rows = list(source_rows or [])
    generated_entries = list(generated_entries or [])
    if len(source_rows) != len(generated_entries):
        raise ValueError(
            f'Generated row count {len(generated_entries)} does not match source row count {len(source_rows)}'
        )

    normalized_entries = []
    for row_index, (source_row, generated_entry) in enumerate(zip(source_rows, generated_entries), start=1):
        if not isinstance(source_row, dict):
            raise ValueError(f'Source row {row_index} is not an object')
        if not isinstance(generated_entry, dict):
            raise ValueError(f'Generated row {row_index} is not an object')

        source_row_number = source_row.get(TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD)
        source_row_identity = source_row.get(TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD)
        source_row_token = str(source_row.get(TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD) or '').strip()
        if source_row_number in (None, '') or source_row_identity in (None, ''):
            raise ValueError(f'Source identity is missing for generated row {row_index}')
        generated_row_token = str(
            generated_entry.get(TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD) or ''
        ).strip()
        if require_source_token and (
            not source_row_token
            or generated_row_token != source_row_token
        ):
            raise ValueError(
                f'Generated source row token mismatch at row {row_index}'
            )

        normalized_entry = {
            TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD: source_row_number,
            TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD: str(source_row_identity),
        }
        normalized_entry.update({
            str(field_name): field_value
            for field_name, field_value in generated_entry.items()
            if str(field_name) not in {
                TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD,
                TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD,
                TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD,
                TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
                TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
            }
        })
        normalized_entries.append(normalized_entry)

    output_schema = list(expected_output_schema or [])
    if not output_schema and normalized_entries:
        output_schema = list(normalized_entries[0])

    expected_fields = set(output_schema)
    for row_index, normalized_entry in enumerate(normalized_entries, start=1):
        actual_fields = set(normalized_entry)
        if actual_fields != expected_fields:
            missing_fields = sorted(expected_fields - actual_fields)
            unexpected_fields = sorted(actual_fields - expected_fields)
            raise ValueError(
                f'Generated output schema mismatch at row {row_index}; '
                f'missing={missing_fields}; unexpected={unexpected_fields}'
            )

    ordered_entries = [
        {field_name: entry.get(field_name) for field_name in output_schema}
        for entry in normalized_entries
    ]
    return ordered_entries, output_schema


def _validate_exhaustive_row_analysis_entries(entries, output_schema):
    public_fields = [
        str(field_name or '').strip().lower()
        for field_name in list(output_schema or [])
        if str(field_name or '').strip()
        and not is_analysis_internal_lineage_field(field_name)
    ]
    exact_row_fields = (
        public_fields == ['row_analysis']
        or any(re.fullmatch(r'answer_\d+', field_name) for field_name in public_fields)
    )
    if not exact_row_fields:
        return
    if public_fields != ['row_analysis']:
        expected_fields = [f'answer_{field_index}' for field_index in range(1, len(public_fields) + 1)]
        if public_fields != expected_fields:
            raise ValueError(
                f'Exhaustive row analysis fields must be consecutive answer_1 through answer_N; got {public_fields}'
            )
    for row_index, entry in enumerate(entries or [], start=1):
        for field_name in public_fields:
            if (entry or {}).get(field_name) in (None, '', [], {}):
                raise ValueError(
                    f'Generated exhaustive row analysis left {field_name} empty at row {row_index}'
                )


def _validate_exhaustive_row_analysis_contract(row_analysis_mode, questions, public_output_schema):
    if str(row_analysis_mode or '').strip().lower() != 'exhaustive':
        return
    normalized_questions = [
        str(question or '').strip()
        for question in list(questions or [])[:TABULAR_ROW_ANALYSIS_MAX_QUESTIONS]
        if str(question or '').strip()
    ]
    normalized_public_schema = [
        str(field_name or '').strip().lower()
        for field_name in list(public_output_schema or [])
        if str(field_name or '').strip()
        and not is_analysis_internal_lineage_field(field_name)
    ]
    expected_schema = (
        [f'answer_{question_index}' for question_index in range(1, len(normalized_questions) + 1)]
        if normalized_questions
        else ['row_analysis']
    )
    if normalized_public_schema != expected_schema:
        raise ValueError(
            'Exhaustive row analysis questions do not match the persisted public output schema'
        )


def _generated_entry_has_source_position_conflict(source_row, generated_entry):
    source_row_number = _safe_int(source_row.get(TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD), default=0, minimum=0)
    source_row_identity = str(source_row.get(TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD) or '').strip()

    for row_number_field in (
        TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD,
        TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
    ):
        if row_number_field not in generated_entry or generated_entry.get(row_number_field) in (None, ''):
            continue
        if _safe_int(generated_entry.get(row_number_field), default=-1) != source_row_number:
            return True

    for row_identity_field in (
        TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD,
        TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
    ):
        if row_identity_field not in generated_entry or generated_entry.get(row_identity_field) in (None, ''):
            continue
        if str(generated_entry.get(row_identity_field) or '').strip() != source_row_identity:
            return True

    return False


def _parse_single_nested_csv_generated_entry(generated_entry):
    if not isinstance(generated_entry, dict):
        return None
    csv_payload = generated_entry.get('csv')
    if not isinstance(csv_payload, str) or not csv_payload.strip():
        return None
    allowed_metadata_fields = {
        'csv',
        TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD,
        TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD,
        TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD,
        TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
        TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
    }

    try:
        csv_rows = list(csv.DictReader(io.StringIO(csv_payload.strip())))
    except (csv.Error, TypeError, ValueError):
        return None
    if len(csv_rows) != 1:
        return None
    parsed_row = {
        str(field_name or '').strip(): field_value
        for field_name, field_value in (csv_rows[0] or {}).items()
        if str(field_name or '').strip()
    }
    if not parsed_row:
        return None
    for field_name, field_value in generated_entry.items():
        if field_name in allowed_metadata_fields:
            continue
        if field_name not in parsed_row:
            return None
        if str(parsed_row.get(field_name) or '') != str(field_value or ''):
            return None
    for metadata_field in allowed_metadata_fields - {'csv'}:
        if metadata_field in generated_entry and generated_entry.get(metadata_field) not in (None, ''):
            parsed_row[metadata_field] = generated_entry.get(metadata_field)
    return parsed_row


def _expand_nested_csv_generated_entries(generated_entries):
    expanded_entries = []
    recovered_count = 0
    for generated_entry in generated_entries or []:
        parsed_entry = _parse_single_nested_csv_generated_entry(generated_entry)
        if parsed_entry is None:
            expanded_entries.append(generated_entry)
            continue
        expanded_entries.append(parsed_entry)
        recovered_count += 1
    return expanded_entries, recovered_count


def _normalize_model_generated_batch_entries(
    source_rows,
    generated_entries,
    expected_output_schema=None,
    allow_source_token_recovery=True,
    run_id=None,
    batch_number=None,
):
    generated_entries, nested_csv_recovered_count = _expand_nested_csv_generated_entries(generated_entries)
    if nested_csv_recovered_count:
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Expanded nested CSV model output rows',
            {
                'run_id': run_id,
                'batch_number': batch_number,
                'recovered_row_count': nested_csv_recovered_count,
            },
            level=logging.WARNING,
        )
    try:
        return _normalize_generated_batch_entries(
            source_rows,
            generated_entries,
            expected_output_schema=expected_output_schema,
        )
    except ValueError as exc:
        if (
            not allow_source_token_recovery
            or 'source row token mismatch' not in str(exc).lower()
        ):
            raise
        for source_row, generated_entry in zip(source_rows or [], generated_entries or []):
            if not isinstance(source_row, dict) or not isinstance(generated_entry, dict):
                raise
            if _generated_entry_has_source_position_conflict(source_row, generated_entry):
                raise
        normalized_entries, output_schema = _normalize_generated_batch_entries(
            source_rows,
            generated_entries,
            expected_output_schema=expected_output_schema,
            require_source_token=False,
        )
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Recovered generated batch from source-token echo mismatch',
            {
                'run_id': run_id,
                'batch_number': batch_number,
                'row_count': len(normalized_entries),
                'recovery_reason': 'source_token_echo_mismatch',
            },
            level=logging.WARNING,
        )
        return normalized_entries, output_schema


def _build_generated_batch_summary(entries):
    entries = [entry for entry in (entries or []) if isinstance(entry, dict)]
    summary = {
        'row_count': len(entries),
        'source_row_start': None,
        'source_row_end': None,
        'fields': {},
    }
    if not entries:
        return summary

    summary['source_row_start'] = _safe_int(entries[0].get(TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD)) or None
    summary['source_row_end'] = _safe_int(entries[-1].get(TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD)) or None
    field_names = [
        field_name
        for field_name in entries[0]
        if field_name not in {
            TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
            TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
        }
    ][:TABULAR_EXPORT_SUMMARY_MAX_FIELDS]
    for field_name in field_names:
        populated_count = 0
        value_counts = Counter()
        for entry in entries:
            field_value = entry.get(field_name)
            if field_value in (None, '', [], {}):
                continue
            populated_count += 1
            if isinstance(field_value, (str, int, float, bool)):
                normalized_value = str(field_value).strip()
                if normalized_value and len(normalized_value) <= 100:
                    value_counts[normalized_value] += 1

        summary['fields'][field_name] = {
            'populated_count': populated_count,
            'empty_count': len(entries) - populated_count,
            'top_values': [
                {'value': value, 'count': count}
                for value, count in value_counts.most_common(TABULAR_EXPORT_SUMMARY_MAX_VALUES_PER_FIELD)
            ],
        }
    return summary


def _build_compact_post_run_summary(run):
    batch_count = _safe_int(run.get('batch_count'))
    row_count = _safe_int(run.get('row_count'))
    aggregate_fields = {}
    summarized_batch_count = 0
    for batch_number in range(1, batch_count + 1):
        summary_blob_path = _output_summary_blob_path(
            run.get('user_id'),
            run.get('conversation_id'),
            run.get('id'),
            batch_number,
        )
        if not _blob_exists(summary_blob_path):
            continue
        batch_summary = _download_json_blob(summary_blob_path)
        if not isinstance(batch_summary, dict):
            continue
        summarized_batch_count += 1
        for field_name, field_summary in list((batch_summary.get('fields') or {}).items())[
            :TABULAR_EXPORT_SUMMARY_MAX_FIELDS
        ]:
            aggregate_field = aggregate_fields.setdefault(field_name, {
                'populated_count': 0,
                'empty_count': 0,
                'value_counts': Counter(),
            })
            aggregate_field['populated_count'] += _safe_int(field_summary.get('populated_count'))
            aggregate_field['empty_count'] += _safe_int(field_summary.get('empty_count'))
            for value_summary in field_summary.get('top_values') or []:
                value = str(value_summary.get('value') or '').strip()
                if value:
                    aggregate_field['value_counts'][value] += _safe_int(value_summary.get('count'))
            if len(aggregate_field['value_counts']) > TABULAR_EXPORT_SUMMARY_AGGREGATE_MAX_VALUES * 2:
                aggregate_field['value_counts'] = Counter(dict(
                    aggregate_field['value_counts'].most_common(TABULAR_EXPORT_SUMMARY_AGGREGATE_MAX_VALUES)
                ))

    summary_parts = [
        f'Processed {row_count:,} ordered row(s) across {batch_count:,} checkpointed batch(es).'
    ]
    if aggregate_fields:
        field_names = list(aggregate_fields)[:10]
        summary_parts.append(f"Output fields: {', '.join(field_names)}.")
        completeness_parts = []
        for field_name in field_names[:5]:
            populated_count = aggregate_fields[field_name]['populated_count']
            completeness_percent = round((populated_count / row_count) * 100) if row_count else 0
            completeness_parts.append(f'{field_name} {completeness_percent}% populated')
        if completeness_parts:
            summary_parts.append(f"Completeness: {', '.join(completeness_parts)}.")

        common_value_parts = []
        for field_name in field_names[:5]:
            top_values = aggregate_fields[field_name]['value_counts'].most_common(3)
            if 1 < len(top_values) <= 3:
                rendered_values = ', '.join(f'{value} ({count:,})' for value, count in top_values)
                common_value_parts.append(f'{field_name}: {rendered_values}')
        if common_value_parts:
            summary_parts.append(f"Common values: {'; '.join(common_value_parts)}.")

    if summarized_batch_count != batch_count:
        summary_parts.append(
            f'Batch summaries available for {summarized_batch_count:,} of {batch_count:,} batch(es).'
        )
    return ' '.join(summary_parts)[:2000]


def _build_generated_output_csv(entries):
    ordered_columns = []
    seen_columns = set()
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        for key in entry.keys():
            normalized_key = str(key or '').strip()
            if not normalized_key or normalized_key in seen_columns:
                continue
            seen_columns.add(normalized_key)
            ordered_columns.append(normalized_key)

    if not ordered_columns:
        ordered_columns = ['value']

    safe_ordered_columns = build_safe_csv_headers(ordered_columns)
    output_buffer = io.StringIO()
    writer = csv.DictWriter(output_buffer, fieldnames=safe_ordered_columns)
    writer.writeheader()
    for entry in entries or []:
        serialized_row = {}
        if isinstance(entry, dict):
            for field_name, safe_field_name in zip(ordered_columns, safe_ordered_columns):
                serialized_row[safe_field_name] = _serialize_generated_output_value(entry.get(field_name))
        writer.writerow(serialized_row)
    return output_buffer.getvalue()


def _get_blob_service_client():
    blob_service_client = CLIENTS.get('storage_account_office_docs_client')
    if not blob_service_client:
        raise RuntimeError('Blob storage client not available')
    return blob_service_client


def _input_blob_path(user_id, conversation_id, run_id, batch_number):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/input/batch_{batch_number:06d}.json"


def _input_batches_blob_path(user_id, conversation_id, run_id):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/input/input_batches.json"


def _tabular_generation_plan_blob_path(user_id, conversation_id, run_id, plan_version=None):
    normalized_version = _safe_int(
        plan_version,
        default=TABULAR_GENERATION_PLAN_VERSION,
        minimum=1,
    )
    return (
        f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/plan/"
        f"plan_v{normalized_version}.json"
    )


def _chunk_manifest_blob_prefix(user_id, conversation_id, run_id):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/manifest/chunks/"


def _chunk_manifest_page_blob_path(user_id, conversation_id, run_id, page_number):
    return f"{_chunk_manifest_blob_prefix(user_id, conversation_id, run_id)}page_{page_number:06d}.json"


def _output_blob_path(user_id, conversation_id, run_id, batch_number):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/output/batch_{batch_number:06d}.json"


def _output_blob_prefix(user_id, conversation_id, run_id):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/output/"


def _output_summary_blob_path(user_id, conversation_id, run_id, batch_number):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/summary/batch_{batch_number:06d}.json"


def _semantic_candidate_blob_path(user_id, conversation_id, run_id, batch_number):
    return (
        f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/semantic/candidates/"
        f"batch_{batch_number:06d}.json"
    )


def _retry_blob_path(user_id, conversation_id, run_id, batch_number):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/retry/batch_{batch_number:06d}.json"


def _retry_blob_prefix(user_id, conversation_id, run_id):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/retry/"


def _analysis_chunk_summary_blob_path(user_id, conversation_id, run_id, batch_number):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/analysis/chunks/batch_{batch_number:06d}.json"


def _analysis_reduce_blob_path(user_id, conversation_id, run_id, level_number, node_number):
    return (
        f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/analysis/reduce/"
        f"level_{level_number:03d}/node_{node_number:06d}.json"
    )


def _analysis_final_blob_path(user_id, conversation_id, run_id):
    return f"{user_id}/{conversation_id}/generated/tabular_runs/{run_id}/analysis/final_summary.json"


def _build_chunk_manifest_contract(user_id, conversation_id, run_id, total_chunk_count, row_count=0, page_size=None):
    normalized_total_chunk_count = _safe_int(total_chunk_count, default=0, minimum=0)
    normalized_page_size = _safe_int(
        page_size,
        default=TABULAR_RUN_DEFAULT_CHUNK_MANIFEST_PAGE_SIZE,
        minimum=1,
        maximum=1000,
    )
    page_count = math.ceil(normalized_total_chunk_count / normalized_page_size) if normalized_total_chunk_count else 0
    return {
        'version': TABULAR_RUN_CHUNK_MANIFEST_VERSION,
        'storage': 'blob',
        'container': storage_account_personal_chat_container_name,
        'blob_prefix': _chunk_manifest_blob_prefix(user_id, conversation_id, run_id),
        'page_blob_name_pattern': 'page_{page_number:06d}.json',
        'page_size': normalized_page_size,
        'page_count': page_count,
        'chunk_index_base': 1,
        'total_chunk_count': normalized_total_chunk_count,
        'row_count': _safe_int(row_count, default=0, minimum=0),
    }


def _build_chunk_manifest_entries(
    user_id,
    conversation_id,
    run_id,
    total_chunk_count,
    row_count=0,
    chunk_row_counts=None,
    estimated_rows_per_chunk=None,
    chunk_status='staged',
):
    normalized_total_chunk_count = _safe_int(total_chunk_count, default=0, minimum=0)
    normalized_row_count = _safe_int(row_count, default=0, minimum=0)
    normalized_estimated_rows_per_chunk = _safe_int(estimated_rows_per_chunk, default=0, minimum=0)
    exact_chunk_row_counts = [
        _safe_int(chunk_row_count, default=0, minimum=0)
        for chunk_row_count in (chunk_row_counts or [])
    ]
    entries = []
    next_source_row_number = 1
    for chunk_index in range(1, normalized_total_chunk_count + 1):
        chunk_row_count = 0
        if chunk_index <= len(exact_chunk_row_counts):
            chunk_row_count = exact_chunk_row_counts[chunk_index - 1]
        elif normalized_estimated_rows_per_chunk and normalized_row_count:
            remaining_rows = max(normalized_row_count - next_source_row_number + 1, 0)
            chunk_row_count = min(normalized_estimated_rows_per_chunk, remaining_rows)

        entry = {
            'chunk_index': chunk_index,
            'status': str(chunk_status or 'staged').strip() or 'staged',
            'input_blob_path': _input_blob_path(user_id, conversation_id, run_id, chunk_index),
            'output_blob_path': _output_blob_path(user_id, conversation_id, run_id, chunk_index),
            'summary_blob_path': _output_summary_blob_path(user_id, conversation_id, run_id, chunk_index),
        }
        if chunk_row_count > 0:
            entry.update({
                'source_row_start': next_source_row_number,
                'source_row_end': next_source_row_number + chunk_row_count - 1,
                'row_count': chunk_row_count,
            })
            next_source_row_number += chunk_row_count
        entries.append(entry)
    return entries


def _write_chunk_manifest_pages(user_id, conversation_id, run_id, manifest, chunk_entries):
    page_size = _safe_int(
        (manifest or {}).get('page_size'),
        default=TABULAR_RUN_DEFAULT_CHUNK_MANIFEST_PAGE_SIZE,
        minimum=1,
        maximum=1000,
    )
    total_chunk_count = _safe_int((manifest or {}).get('total_chunk_count'), default=len(chunk_entries), minimum=0)
    page_count = math.ceil(total_chunk_count / page_size) if total_chunk_count else 0
    for page_number in range(1, page_count + 1):
        page_start = (page_number - 1) * page_size
        page_entries = list(chunk_entries[page_start:page_start + page_size])
        page_payload = {
            'version': TABULAR_RUN_CHUNK_MANIFEST_VERSION,
            'run_id': run_id,
            'page_number': page_number,
            'page_count': page_count,
            'page_size': page_size,
            'chunk_index_start': page_start + 1,
            'chunk_index_end': page_start + len(page_entries),
            'chunks': page_entries,
        }
        _upload_json_blob(
            _chunk_manifest_page_blob_path(user_id, conversation_id, run_id, page_number),
            page_payload,
            metadata={
                'run_id': run_id,
                'conversation_id': conversation_id,
                'chunk_manifest': 'true',
                'page_number': page_number,
                'contract_version': TABULAR_EXPORT_CONTRACT_VERSION,
            },
        )


def _write_chunk_manifest_for_run(
    user_id,
    conversation_id,
    run_id,
    total_chunk_count,
    row_count=0,
    chunk_row_counts=None,
    estimated_rows_per_chunk=None,
    chunk_status='staged',
):
    manifest = _build_chunk_manifest_contract(
        user_id,
        conversation_id,
        run_id,
        total_chunk_count,
        row_count=row_count,
    )
    chunk_entries = _build_chunk_manifest_entries(
        user_id,
        conversation_id,
        run_id,
        total_chunk_count,
        row_count=row_count,
        chunk_row_counts=chunk_row_counts,
        estimated_rows_per_chunk=estimated_rows_per_chunk,
        chunk_status=chunk_status,
    )
    _write_chunk_manifest_pages(user_id, conversation_id, run_id, manifest, chunk_entries)
    return manifest


def _upload_json_blob(blob_path, payload, metadata=None, overwrite=True, *, strict=False):
    """Write ``payload`` as JSON. ``strict`` refuses a value that is not JSON, such as NaN.

    Staged source rows are written strictly (from 1.0.221): a staged row is never again a value
    the retained result cannot hold.
    """
    service_client = _get_blob_service_client()
    blob_client = service_client.get_blob_client(
        container=storage_account_personal_chat_container_name,
        blob=blob_path,
    )
    try:
        data = json.dumps(payload, default=str, ensure_ascii=False, allow_nan=not strict).encode('utf-8')
    except ValueError as exc:
        if not strict:
            raise
        # A staged row holds a value that is not JSON: refused by its column, at staging.
        column = next((
            name for row in (payload if isinstance(payload, list) else ()) if isinstance(row, dict)
            for name, value in row.items() if not _native_value_holdable(value)
        ), None)
        raise TabularRunFailure(
            TABULAR_RUN_OUTPUT_VALUE_NOT_JSON, TABULAR_RUN_FAILURE_STAGE_STAGING, column=column,
        ) from exc
    write_blob_with_container_recovery(
        service_client, storage_account_personal_chat_container_name,
        lambda: blob_client.upload_blob(
            data, overwrite=overwrite,
            metadata={str(key): str(value) for key, value in (metadata or {}).items()},
        ),
        log=log_event,
    )


def _download_json_blob(blob_path):
    blob_client = _get_blob_service_client().get_blob_client(
        container=storage_account_personal_chat_container_name,
        blob=blob_path,
    )
    raw_content = blob_client.download_blob().readall()
    if isinstance(raw_content, bytes):
        raw_content = raw_content.decode('utf-8')
    return json.loads(raw_content or 'null')


def _blob_exists(blob_path):
    blob_client = _get_blob_service_client().get_blob_client(
        container=storage_account_personal_chat_container_name,
        blob=blob_path,
    )
    return bool(blob_client.exists())


def _get_blob_metadata(blob_path):
    blob_client = _get_blob_service_client().get_blob_client(
        container=storage_account_personal_chat_container_name,
        blob=blob_path,
    )
    blob_properties = blob_client.get_blob_properties()
    if isinstance(blob_properties, dict):
        metadata = blob_properties.get('metadata') or {}
    else:
        metadata = getattr(blob_properties, 'metadata', {}) or {}
    return {
        str(key).strip().lower(): str(value or '').strip()
        for key, value in metadata.items()
    }


def _get_tabular_generation_plan_source_etag(run):
    source = _get_tabular_generation_plan_source(run)
    return str(source.get('blob_etag') or '').strip().strip('"') or 'unavailable'


def _build_tabular_output_checkpoint_metadata(run, metadata=None):
    checkpoint_metadata = dict(metadata or {})
    if (run or {}).get('execution_policy') == 'data_only':
        context = validate_native_compute_context(run.get('compute_context'))
        checkpoint_metadata.update({
            'compute_request_fingerprint': context['request_fingerprint'],
            'execution_policy': NATIVE_TABULAR_DATA_ONLY,
            'source_etag': _get_tabular_generation_plan_source_etag(run),
        })
    plan_hash = str((run or {}).get('plan_hash') or '').strip()
    if plan_hash:
        checkpoint_metadata.update({
            'plan_hash': plan_hash,
            'source_etag': _get_tabular_generation_plan_source_etag(run),
        })
    return checkpoint_metadata


def _scan_output_checkpoint_batches_for_run(run):
    user_id = str((run or {}).get('user_id') or '').strip()
    conversation_id = str((run or {}).get('conversation_id') or '').strip()
    run_id = str((run or {}).get('id') or '').strip()
    batch_count = _safe_int((run or {}).get('batch_count'), default=0, minimum=0)
    if not user_id or not conversation_id or not run_id or batch_count <= 0:
        return set()

    output_prefix = _output_blob_prefix(user_id, conversation_id, run_id)
    container_client = _get_blob_service_client().get_container_client(
        storage_account_personal_chat_container_name,
    )
    output_batch_numbers = set()
    for blob_properties in container_client.list_blobs(name_starts_with=output_prefix):
        if isinstance(blob_properties, dict):
            blob_name = str(blob_properties.get('name') or '').strip()
        else:
            blob_name = str(getattr(blob_properties, 'name', '') or '').strip()
        if not blob_name.startswith(output_prefix):
            continue
        suffix = blob_name[len(output_prefix):]
        match = re.fullmatch(r'batch_(\d{6})\.json', suffix)
        if not match:
            continue
        batch_number = _safe_int(match.group(1), default=0, minimum=0)
        if 1 <= batch_number <= batch_count:
            output_batch_numbers.add(batch_number)
    return output_batch_numbers


def _validate_tabular_output_checkpoint_metadata(run, blob_path, batch_number):
    if (run or {}).get('execution_policy') == 'data_only':
        context = validate_native_compute_context(run.get('compute_context'))
        metadata = _get_blob_metadata(blob_path)
        if (
            metadata.get('compute_request_fingerprint') != context['request_fingerprint']
            or metadata.get('execution_policy') != NATIVE_TABULAR_DATA_ONLY
            or metadata.get('source_etag') != _get_tabular_generation_plan_source_etag(run)
        ):
            raise ValueError('Native computation checkpoint identity does not match.')
    expected_plan_hash = str((run or {}).get('plan_hash') or '').strip()
    if not expected_plan_hash:
        return
    metadata = _get_blob_metadata(blob_path)
    if metadata.get('plan_hash') != expected_plan_hash:
        raise ValueError(f'Output checkpoint {batch_number} plan hash does not match')
    expected_source_etag = _get_tabular_generation_plan_source_etag(run)
    if metadata.get('source_etag') != expected_source_etag:
        raise ValueError(f'Output checkpoint {batch_number} source ETag does not match')


def _load_tabular_batch_retry_records_for_run(run, completed_batches=None):
    user_id = str((run or {}).get('user_id') or '').strip()
    conversation_id = str((run or {}).get('conversation_id') or '').strip()
    run_id = str((run or {}).get('id') or '').strip()
    batch_count = _safe_int((run or {}).get('batch_count'), default=0, minimum=0)
    if not user_id or not conversation_id or not run_id or batch_count <= 0:
        return {}

    completed_batch_numbers = set(completed_batches or set())
    retry_prefix = _retry_blob_prefix(user_id, conversation_id, run_id)
    container_client = _get_blob_service_client().get_container_client(
        storage_account_personal_chat_container_name,
    )
    retry_records = {}
    for blob_properties in container_client.list_blobs(name_starts_with=retry_prefix):
        blob_name = str(
            blob_properties.get('name')
            if isinstance(blob_properties, dict)
            else getattr(blob_properties, 'name', '')
        ).strip()
        if not blob_name.startswith(retry_prefix):
            continue
        suffix = blob_name[len(retry_prefix):]
        match = re.fullmatch(r'batch_(\d{6})\.json', suffix)
        if not match:
            continue
        batch_number = _safe_int(match.group(1), default=0, minimum=0)
        if batch_number < 1 or batch_number > batch_count:
            continue
        if batch_number in completed_batch_numbers:
            _delete_blob_if_exists(blob_name)
            continue
        retry_record = _download_json_blob(blob_name)
        if not isinstance(retry_record, dict):
            continue
        retry_record['batch_number'] = batch_number
        retry_records[batch_number] = retry_record
    return retry_records


def _safe_tabular_batch_error_code(exc):
    status_code = _exception_status_code(exc)
    if status_code:
        return f'http_{status_code}'
    for candidate in _iter_exception_chain(exc):
        class_name = candidate.__class__.__name__
        if class_name:
            return re.sub(r'[^A-Za-z0-9_]+', '_', class_name).strip('_').lower()[:80] or 'error'
    return 'error'


def _classify_tabular_batch_failure(exc):
    status_code = _exception_status_code(exc)
    if status_code == 429:
        return 'rate_limit'
    if status_code in TABULAR_EXPORT_RETRYABLE_STATUS_CODES:
        return 'provider_transient'
    if isinstance(exc, TabularExportLeaseLostError):
        return 'lease_lost'
    if isinstance(exc, PermissionError):
        return 'authorization_lost'

    normalized_message = str(exc or '').strip().lower()
    if 'source csv changed' in normalized_message or 'source etag' in normalized_message:
        return 'source_changed'
    if 'plan hash' in normalized_message or 'generation plan' in normalized_message:
        return 'plan_or_schema_systemic'
    if _is_retryable_model_validation_error(exc):
        return 'model_validation'
    if isinstance(exc, TimeoutError) or 'timeout' in normalized_message or 'timed out' in normalized_message:
        return 'timeout'
    if _is_retryable_export_error(exc):
        return 'connection'
    return 'non_retryable'


def _is_tabular_batch_failure_retryable(category):
    return str(category or '').strip().lower() in {
        'rate_limit',
        'timeout',
        'connection',
        'provider_transient',
        'model_validation',
        'checkpoint_storage',
    }


def _tabular_retry_delay_seconds(batch_number, failure_category, attempt_count):
    bounded_attempt_count = _safe_int(attempt_count, default=1, minimum=1, maximum=10)
    base_delay = min(
        TABULAR_GENERATION_RETRY_MAX_DELAY_SECONDS,
        TABULAR_GENERATION_RETRY_BASE_DELAY_SECONDS * (2 ** (bounded_attempt_count - 1)),
    )
    jitter_key = f'{batch_number}:{failure_category}:{bounded_attempt_count}'
    jitter_hash = hashlib.sha256(jitter_key.encode('utf-8')).hexdigest()
    jitter_seconds = int(jitter_hash[:4], 16) % (TABULAR_GENERATION_RETRY_MAX_JITTER_SECONDS + 1)
    return min(TABULAR_GENERATION_RETRY_MAX_DELAY_SECONDS, base_delay + jitter_seconds)


def _build_tabular_batch_retry_record(
    run,
    batch_number,
    batch_request,
    exc,
    existing_record=None,
    max_attempts=1,
    failure_category=None,
):
    existing_record = existing_record if isinstance(existing_record, dict) else {}
    failure_category = str(failure_category or '').strip().lower() or _classify_tabular_batch_failure(exc)
    existing_attempts_by_category = existing_record.get('attempts_by_category')
    attempts_by_category = dict(existing_attempts_by_category) if isinstance(existing_attempts_by_category, dict) else {}
    attempt_count = _safe_int(attempts_by_category.get(failure_category), default=0, minimum=0) + 1
    attempts_by_category[failure_category] = attempt_count
    bounded_max_attempts = _safe_int(max_attempts, default=1, minimum=1, maximum=10)
    exhausted = (
        not _is_tabular_batch_failure_retryable(failure_category)
        or attempt_count >= bounded_max_attempts
    )
    now = _now_utc()
    next_attempt_at = None
    if not exhausted:
        next_attempt_at = (now + timedelta(
            seconds=_tabular_retry_delay_seconds(batch_number, failure_category, attempt_count)
        )).isoformat()

    rows = (batch_request or {}).get('rows') if isinstance(batch_request, dict) else []
    row_count = len(rows) if isinstance(rows, list) else 0
    first_row_number = None
    last_row_number = None
    if row_count:
        first_row_number = _safe_int(rows[0].get(TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD), default=0, minimum=0)
        last_row_number = _safe_int(rows[-1].get(TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD), default=0, minimum=0)

    return {
        'version': TABULAR_GENERATION_RETRY_LEDGER_VERSION,
        'run_id': str((run or {}).get('id') or '').strip(),
        'batch_number': _safe_int(batch_number, minimum=0),
        'row_count': row_count,
        'first_source_row_number': first_row_number,
        'last_source_row_number': last_row_number,
        'plan_hash': str((run or {}).get('plan_hash') or '').strip()[:64],
        'lease_generation': _safe_int((run or {}).get('lease_generation')),
        'failure_category': failure_category,
        'safe_error_code': _safe_tabular_batch_error_code(exc),
        'attempts_by_category': attempts_by_category,
        'attempt_count': attempt_count,
        'max_attempts': bounded_max_attempts,
        'first_failure_at': existing_record.get('first_failure_at') or now.isoformat(),
        'latest_failure_at': now.isoformat(),
        'next_attempt_at': next_attempt_at,
        'exhausted': exhausted,
        'manual_intervention_required': exhausted,
    }


def _persist_tabular_batch_retry_record(run, retry_record):
    batch_number = _safe_int((retry_record or {}).get('batch_number'), default=0, minimum=0)
    if batch_number <= 0:
        return retry_record
    _upload_json_blob(
        _retry_blob_path(
            run.get('user_id'),
            run.get('conversation_id'),
            run.get('id'),
            batch_number,
        ),
        retry_record,
        metadata={
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'batch_number': batch_number,
            'retry_record': 'true',
            'failure_category': retry_record.get('failure_category'),
            'plan_hash': retry_record.get('plan_hash') or '',
        },
    )
    return retry_record


def _delete_tabular_batch_retry_record(run, batch_number):
    _delete_blob_if_exists(_retry_blob_path(
        run.get('user_id'),
        run.get('conversation_id'),
        run.get('id'),
        batch_number,
    ))


def _is_tabular_batch_retry_due(retry_record):
    if bool((retry_record or {}).get('exhausted')):
        return False
    next_attempt = _parse_iso_datetime((retry_record or {}).get('next_attempt_at'))
    return next_attempt is None or next_attempt <= _now_utc()


def _tabular_batch_retry_heap_item(retry_record):
    next_attempt = _parse_iso_datetime((retry_record or {}).get('next_attempt_at')) or _now_utc()
    return (next_attempt, _safe_int((retry_record or {}).get('batch_number'), default=0, minimum=0))


def _reset_exhausted_tabular_batch_retry_records_for_continue(run, now_iso):
    completed_batches = _scan_output_checkpoint_batches_for_run(run)
    retry_records = _load_tabular_batch_retry_records_for_run(run, completed_batches)
    reset_count = 0
    for batch_number, retry_record in retry_records.items():
        if batch_number in completed_batches or not bool((retry_record or {}).get('exhausted')):
            continue
        retry_record.update({
            'attempts_by_category': {},
            'attempt_count': 0,
            'next_attempt_at': now_iso,
            'exhausted': False,
            'manual_intervention_required': False,
            'manual_continue_reset_at': now_iso,
        })
        _persist_tabular_batch_retry_record(run, retry_record)
        reset_count += 1
    return reset_count


def _delete_blob_if_exists(blob_path):
    blob_client = _get_blob_service_client().get_blob_client(
        container=storage_account_personal_chat_container_name,
        blob=blob_path,
    )
    if blob_client.exists():
        blob_client.delete_blob()


def _authorize_tabular_export_run_conversation(run):
    """The run's conversation is the container for the exports it produces."""
    user_id = str((run or {}).get('user_id') or '').strip()
    conversation_id = str((run or {}).get('conversation_id') or '').strip()
    if not user_id or not conversation_id:
        raise PermissionError('Export run identity is incomplete')

    try:
        conversation = cosmos_conversations_container.read_item(
            item=conversation_id,
            partition_key=conversation_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise PermissionError('Export conversation no longer exists') from exc
    if str(conversation.get('user_id') or '').strip() != user_id:
        raise PermissionError('Export conversation ownership changed')
    return conversation


def _authorize_tabular_export_run_execution(
    run, *, require_current_sources=True, require_active_producer=None,
):
    """Authorize work that still reads the export's source file as an input.

    The sources the originating chat request consumed (``screening_sources``) are
    provenance and are not checked again.
    """
    conversation = _authorize_tabular_export_run_conversation(run)
    user_id = str((run or {}).get('user_id') or '').strip()
    conversation_id = str((run or {}).get('conversation_id') or '').strip()
    if run.get('execution_policy') == 'data_only' or run.get('compute_context') is not None:
        if require_active_producer is None:
            require_active_producer = run.get('status') != 'completed'
        authorize_native_compute_owner(
            run, conversation=conversation,
            read_producer=lambda producer_run_id: cosmos_orchestration_runs_container.read_item(
                item=producer_run_id, partition_key=conversation_id,
            ),
            require_active=require_active_producer,
            require_current_sources=require_current_sources,
        )
        if not require_current_sources and run.get('status') == 'completed':
            # Historical compute readers authorize the current document, not
            # the obsolete blob/provenance used to calculate the saved result.
            return conversation
    elif run.get('execution_policy') not in (None, 'publish'):
        raise ValueError('The native execution policy is invalid.')

    for context_field in ('model_context', 'chunk_model_context'):
        model_context = run.get(context_field)
        if not isinstance(model_context, dict) or model_context.get('routing_schema_version') != 2:
            continue
        context_user_id = str(model_context.get('user_id') or '').strip()
        if context_user_id and context_user_id != user_id:
            raise PermissionError('Export model context ownership changed')
        if model_context.get('scope_type') == 'user' and model_context.get('scope_id') != user_id:
            raise PermissionError('Export model endpoint scope is not authorized')
        run[context_field] = {**model_context, 'user_id': user_id}

    source_authorization = (
        (run or {}).get('source_descriptor')
        or (run or {}).get('source_authorization')
        or {}
    )
    if not source_authorization:
        return conversation

    source = str(source_authorization.get('source') or '').strip().lower()
    container_name = str(source_authorization.get('container') or '').strip()
    blob_path = str(source_authorization.get('blob_path') or '').strip()
    scope_id = str(source_authorization.get('scope_id') or '').strip()
    if not source:
        raise PermissionError('Export source authorization is incomplete')

    if source == 'chat':
        expected_prefix = f'{user_id}/{conversation_id}/'
        authorized = not container_name and not blob_path or (
            container_name == storage_account_personal_chat_container_name
            and blob_path.startswith(expected_prefix)
        )
    elif source == 'workspace':
        expected_prefix = f'{user_id}/'
        authorized = not container_name and not blob_path or (
            container_name == storage_account_user_documents_container_name
            and blob_path.startswith(expected_prefix)
        )
    elif source == 'group':
        if not scope_id:
            raise PermissionError('Export group scope is missing')
        assert_group_role(
            user_id,
            scope_id,
            allowed_roles=('Owner', 'Admin', 'DocumentManager', 'User'),
            agreement='chat',
        )
        authorized = not container_name and not blob_path or (
            container_name == storage_account_group_documents_container_name
            and blob_path.startswith(f'{scope_id}/')
        )
    elif source == 'public':
        if not scope_id:
            raise PermissionError('Export public workspace scope is missing')
        visible_workspace_ids = set(get_public_source_workspace_ids(user_id) or [])
        authorized = scope_id in visible_workspace_ids and (
            not container_name and not blob_path
            or (
                container_name == storage_account_public_documents_container_name
                and blob_path.startswith(f'{scope_id}/')
            )
        )
    else:
        raise PermissionError('Export source type is not supported')

    if not authorized:
        raise PermissionError('Export source is no longer authorized')
    assert_evidence_available(source_authorization, user_id=user_id)
    if container_name and blob_path:
        assert_blob_available(container_name, blob_path, user_id=user_id, purpose="export")
    return conversation


def _get_versioned_source_blob_client(source_descriptor):
    container_name = str((source_descriptor or {}).get('container') or '').strip()
    blob_path = str((source_descriptor or {}).get('blob_path') or '').strip()
    expected_etag = str((source_descriptor or {}).get('blob_etag') or '').strip()
    if not container_name or not blob_path or not expected_etag:
        raise ValueError('Source query descriptor is incomplete')

    blob_client = _get_blob_service_client().get_blob_client(
        container=container_name,
        blob=blob_path,
    )
    blob_properties = blob_client.get_blob_properties()
    current_etag = str(getattr(blob_properties, 'etag', '') or '').strip()
    if isinstance(blob_properties, dict):
        current_etag = current_etag or str(blob_properties.get('etag') or '').strip()
    if current_etag != expected_etag:
        raise ValueError('The tabular source changed after the computation was queued.')
    return blob_client


def _revalidate_tabular_source_version_for_publication(run):
    _authorize_tabular_export_run_execution(run)
    source_descriptor = (
        (run or {}).get('source_descriptor')
        or (run or {}).get('source_authorization')
    )
    if not isinstance(source_descriptor, dict) or not source_descriptor.get('blob_etag'):
        return None
    return _get_versioned_source_blob_client(source_descriptor)


def _clean_generated_json_code_fence(response_content):
    cleaned = str(response_content or '').strip()
    if not cleaned:
        return ''

    cleaned = re.sub(r'(?is)^```(?:json)?\s*', '', cleaned)
    cleaned = re.sub(r'(?is)\s*```$', '', cleaned)
    return cleaned.strip()


def _parse_generated_json_entries(response_content):
    cleaned = _clean_generated_json_code_fence(response_content)
    if not cleaned:
        return None

    decoder = json.JSONDecoder()
    parsed_value = None
    try:
        parsed_value, _ = decoder.raw_decode(cleaned)
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed_value = None

    if parsed_value is None:
        for start_index, character in enumerate(cleaned):
            if character not in '[{':
                continue
            try:
                parsed_value, _ = decoder.raw_decode(cleaned[start_index:])
                break
            except (TypeError, ValueError, json.JSONDecodeError):
                continue

    if isinstance(parsed_value, dict):
        return [parsed_value]
    if isinstance(parsed_value, list) and all(isinstance(item, dict) for item in parsed_value):
        return parsed_value
    return None


def _parse_generated_json_object(response_content):
    parsed_entries = _parse_generated_json_entries(response_content)
    if not parsed_entries or len(parsed_entries) != 1:
        return None
    return parsed_entries[0]


def _dump_generated_output_json(value):
    return json.dumps(value, default=str, ensure_ascii=False, separators=(',', ':'))


def _normalize_analysis_text(value, max_chars=4000):
    normalized_value = re.sub(r'\s+', ' ', str(value or '').strip())
    if len(normalized_value) <= max_chars:
        return normalized_value
    return f"{normalized_value[:max_chars].rstrip()}..."


def _normalize_analysis_findings(value):
    if isinstance(value, str):
        candidates = [value]
    elif isinstance(value, list):
        candidates = value
    else:
        candidates = []

    findings = []
    for candidate in candidates:
        if isinstance(candidate, dict):
            candidate_text = candidate.get('finding') or candidate.get('summary') or candidate.get('text')
        else:
            candidate_text = candidate
        normalized_text = _normalize_analysis_text(candidate_text, max_chars=1200)
        if normalized_text:
            findings.append(normalized_text)
        if len(findings) >= TABULAR_ANALYSIS_MAX_FINDINGS:
            break
    return findings


def _normalize_analysis_counts(value):
    if not isinstance(value, dict):
        return {}
    counts = {}
    for count_key, count_value in value.items():
        normalized_key = _normalize_analysis_text(count_key, max_chars=120)
        if not normalized_key:
            continue
        if isinstance(count_value, (int, float, str, bool)) or count_value is None:
            counts[normalized_key] = count_value
        else:
            counts[normalized_key] = _normalize_analysis_text(count_value, max_chars=500)
    return counts


def _normalize_analysis_notable_rows(value):
    if not isinstance(value, list):
        return []

    notable_rows = []
    for item in value:
        if not isinstance(item, dict):
            continue
        source_row_number = _safe_int(
            item.get('source_row_number')
            or item.get('row_number')
            or item.get('row')
        )
        if source_row_number <= 0:
            continue
        note = _normalize_analysis_text(
            item.get('note')
            or item.get('finding')
            or item.get('reason')
            or item.get('summary'),
            max_chars=1200,
        )
        if not note:
            continue
        notable_rows.append({
            'source_row_number': source_row_number,
            'source_row_identity': _normalize_analysis_text(
                item.get('source_row_identity') or item.get('identity'),
                max_chars=200,
            ),
            'note': note,
        })
        if len(notable_rows) >= TABULAR_ANALYSIS_MAX_NOTABLE_ROWS:
            break
    return notable_rows


def _source_row_bounds_from_rows(source_rows):
    row_numbers = [
        _safe_int(row.get(TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD))
        for row in (source_rows or [])
        if isinstance(row, dict)
    ]
    row_numbers = [row_number for row_number in row_numbers if row_number > 0]
    if not row_numbers:
        return None, None
    return min(row_numbers), max(row_numbers)


def _source_row_bounds_from_summaries(summaries):
    row_starts = []
    row_ends = []
    for summary in summaries or []:
        row_start = _safe_int((summary or {}).get('source_row_start'))
        row_end = _safe_int((summary or {}).get('source_row_end'))
        if row_start > 0:
            row_starts.append(row_start)
        if row_end > 0:
            row_ends.append(row_end)
    if not row_starts or not row_ends:
        return None, None
    return min(row_starts), max(row_ends)


def _normalize_analysis_summary_payload(payload, source_rows=None, child_summaries=None, chunk_number=None, reduce_level=None, reduce_node=None):
    payload = payload if isinstance(payload, dict) else {}
    child_summaries = [summary for summary in (child_summaries or []) if isinstance(summary, dict)]
    source_row_start, source_row_end = _source_row_bounds_from_rows(source_rows)
    if source_row_start is None or source_row_end is None:
        source_row_start, source_row_end = _source_row_bounds_from_summaries(child_summaries)

    row_count = len(source_rows or [])
    if not row_count and child_summaries:
        row_count = sum(_safe_int(summary.get('row_count')) for summary in child_summaries)

    summary_text = _normalize_analysis_text(
        payload.get('summary')
        or payload.get('answer')
        or payload.get('overview'),
        max_chars=TABULAR_ANALYSIS_SUMMARY_MAX_CHARS,
    )
    findings = _normalize_analysis_findings(payload.get('findings'))
    notable_rows = _normalize_analysis_notable_rows(
        payload.get('notable_rows')
        or payload.get('row_references')
        or payload.get('citations')
    )
    counts = _normalize_analysis_counts(payload.get('counts'))
    if not summary_text and findings:
        summary_text = findings[0]
    if not summary_text:
        summary_text = 'No concise summary was returned for this analysis segment.'

    normalized_summary = {
        'summary': summary_text,
        'findings': findings,
        'counts': counts,
        'notable_rows': notable_rows,
        'row_count': row_count,
        'source_row_start': source_row_start,
        'source_row_end': source_row_end,
    }
    if chunk_number is not None:
        normalized_summary.update({
            'kind': 'chunk_summary',
            'chunk_number': _safe_int(chunk_number),
        })
    if reduce_level is not None:
        normalized_summary.update({
            'kind': 'reduce_summary',
            'reduce_level': _safe_int(reduce_level),
            'reduce_node': _safe_int(reduce_node),
            'child_summary_count': len(child_summaries),
        })
    return normalized_summary


def _get_tabular_analysis_reduce_fan_in(settings):
    return _settings_int(
        settings,
        'tabular_hierarchical_analysis_reduce_fan_in',
        TABULAR_ANALYSIS_DEFAULT_REDUCE_FAN_IN,
        minimum=2,
        maximum=TABULAR_ANALYSIS_MAX_REDUCE_FAN_IN,
    )


def _build_analysis_reduce_groups(items, fan_in):
    normalized_fan_in = max(2, _safe_int(fan_in, default=TABULAR_ANALYSIS_DEFAULT_REDUCE_FAN_IN))
    return [
        list(items[index:index + normalized_fan_in])
        for index in range(0, len(items or []), normalized_fan_in)
    ]


def _build_analysis_reduce_plan(summary_count, fan_in):
    remaining_count = _safe_int(summary_count, minimum=0)
    normalized_fan_in = max(2, _safe_int(fan_in, default=TABULAR_ANALYSIS_DEFAULT_REDUCE_FAN_IN))
    level_counts = []
    while remaining_count > 1:
        remaining_count = math.ceil(remaining_count / normalized_fan_in)
        level_counts.append(remaining_count)
    return level_counts


def _build_analysis_chunk_prompt(run, batch_rows, batch_number, batch_count):
    analysis_objective = str(run.get('analysis_objective') or run.get('user_question') or '').strip()
    selected_sheet = str(run.get('selected_sheet') or '').strip()
    selected_sheet_line = f"Worksheet: {selected_sheet}\n" if selected_sheet else ''
    return (
        'Analyze the bounded tabular chunk below for the user.\n\n'
        f'User analytical objective:\n{analysis_objective}\n\n'
        'Return ONLY a valid JSON object with these fields: summary, findings, counts, notable_rows.\n'
        'findings must be an array of concise strings. counts must be an object of useful aggregate counts.\n'
        'notable_rows must be an array of objects with source_row_number, source_row_identity, and note.\n'
        'Use source_row_number and source_row_identity from the input rows for any row references.\n'
        'Do not claim coverage beyond this chunk. Do not include markdown fences.\n\n'
        f"Source file: {run.get('source_file_name') or 'unknown file'}\n"
        f'{selected_sheet_line}'
        f'Chunk: {batch_number}/{batch_count}\n\n'
        f'Input rows:\n{_dump_generated_output_json(batch_rows)}'
    )


def _build_combined_chunk_prompt(run, batch_rows, batch_number, batch_count, output_schema=None):
    user_question = str(run.get('user_question') or '').strip()
    analysis_objective = str(run.get('analysis_objective') or user_question).strip()
    source_file_name = str(run.get('source_file_name') or 'unknown file').strip() or 'unknown file'
    selected_sheet = str(run.get('selected_sheet') or '').strip()
    selected_sheet_line = f"Worksheet: {selected_sheet}\n" if selected_sheet else ''
    model_output_schema = [
        field_name
        for field_name in (output_schema or [])
        if field_name not in {
            TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
            TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
        }
    ]
    output_schema_line = (
        f'Use exactly these structured row fields for every object, in this order: '
        f'{json.dumps(model_output_schema, ensure_ascii=False)}.\n'
        if output_schema
        else ''
    )
    answer_field_line = (
        'Fields named answer_N map to the Nth question in the user instructions. '
        'Answer every answer_N field independently and do not combine or omit questions.\n'
        if any(
            re.fullmatch(r'answer_\d+', str(field_name or '').strip().lower())
            for field_name in model_output_schema
        )
        else ''
    )
    return (
        'Transform and analyze the bounded tabular chunk below for the user.\n\n'
        f'User structured-output instructions:\n{user_question}\n\n'
        f'User analytical objective:\n{analysis_objective}\n\n'
        'Return ONLY a valid JSON object with exactly these top-level fields: structured_rows, analysis_summary.\n'
        f'structured_rows must be an array of exactly {len(batch_rows)} object(s), one per input row, in the same order.\n'
        f'{output_schema_line}'
        f'{answer_field_line}'
        f'Each structured row must copy {TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD} exactly from the matching input row. '
        f'Do not include {TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD} or {TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD} in structured rows.\n'
        'Do not drop, merge, summarize, or cap structured rows. If a requested field cannot be derived, include it with null or an empty string.\n'
        'analysis_summary must be an object with summary, findings, counts, and notable_rows. '
        'findings must be an array of concise strings. counts must be an object of useful aggregate counts. '
        'notable_rows must be an array of objects with source_row_number, source_row_identity, and note.\n'
        'Use source_row_number and source_row_identity from the input rows for any row references. '
        'Do not claim coverage beyond this chunk. Do not include markdown fences.\n\n'
        f'Source file: {source_file_name}\n'
        f'{selected_sheet_line}'
        f'Chunk: {batch_number}/{batch_count}\n\n'
        f'Input rows:\n{_dump_generated_output_json(batch_rows)}'
    )


def _normalize_combined_chunk_payload(run, payload, batch_rows, batch_number, expected_output_schema=None):
    if not isinstance(payload, dict):
        raise ValueError('Combined chunk response was not a JSON object')

    structured_rows = (
        payload.get('structured_rows')
        or payload.get('rows')
        or payload.get('entries')
    )
    if not isinstance(structured_rows, list):
        raise ValueError('Combined chunk response did not include structured_rows as an array')
    normalized_entries, output_schema = _normalize_model_generated_batch_entries(
        batch_rows,
        structured_rows,
        expected_output_schema=expected_output_schema,
        run_id=run.get('id'),
        batch_number=batch_number,
    )

    analysis_payload = payload.get('analysis_summary')
    if not isinstance(analysis_payload, dict):
        analysis_payload = {
            field_name: payload.get(field_name)
            for field_name in ('summary', 'findings', 'counts', 'notable_rows')
            if field_name in payload
        }
    analysis_summary = _normalize_analysis_summary_payload(
        analysis_payload,
        source_rows=batch_rows,
        chunk_number=batch_number,
    )
    return normalized_entries, output_schema, analysis_summary


def _build_analysis_reduce_prompt(run, summaries, level_number, node_number, node_count):
    analysis_objective = str(run.get('analysis_objective') or run.get('user_question') or '').strip()
    return (
        'Reduce the bounded tabular analysis summaries below into one higher-level summary.\n\n'
        f'User analytical objective:\n{analysis_objective}\n\n'
        'Return ONLY a valid JSON object with these fields: summary, findings, counts, notable_rows.\n'
        'Preserve row references by carrying forward source_row_number and source_row_identity in notable_rows.\n'
        'Merge duplicate findings, keep the most important evidence, and do not invent rows or counts.\n'
        'Do not include markdown fences.\n\n'
        f'Reduce level: {level_number}; node: {node_number}/{node_count}\n\n'
        f'Input summaries:\n{_dump_generated_output_json(summaries)}'
    )


def _checkpoint_source_input_batch(run, batch_rows, source_scan_row_count):
    _raise_if_tabular_export_canceled(run)
    staged_row_count = _safe_int(run.get('source_staged_rows'))
    batch_number = _safe_int(run.get('source_staged_batches')) + 1
    prepared_rows = _prepare_tabular_source_rows(
        batch_rows,
        start_row=staged_row_count,
        token_namespace=run.get('id'),
    )
    input_blob_path = _input_blob_path(
        run.get('user_id'),
        run.get('conversation_id'),
        run.get('id'),
        batch_number,
    )
    _upload_json_blob(
        input_blob_path,
        prepared_rows,
        metadata={
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'generated_output_input': 'true',
            'batch_number': batch_number,
            'source_query_checkpoint': 'true',
        },
        strict=True,
    )
    _raise_if_tabular_export_canceled(run)

    now = _now_iso()
    run.update({
        'source_staged_rows': staged_row_count + len(prepared_rows),
        'source_staged_batches': batch_number,
        'source_scan_row_count': _safe_int(source_scan_row_count),
        'updated_at': now,
        'last_heartbeat_at': now,
        'last_message': (
            f'Staged source query batch {batch_number} '
            f'with {staged_row_count + len(prepared_rows)} row(s) ready'
        ),
    })
    return _replace_claimed_run(run)


def _iter_excel_table_source_chunks(reader, table, source_chunk_rows, source_row_offset=0):
    """Keep only a bounded table batch, with physical worksheet provenance."""
    columns = [column['name'] for column in table['columns']]
    rows, physical_rows, missing = [], [], {}
    batch_start = source_row_offset

    def build_chunk():
        frame = pandas.DataFrame(
            rows, columns=columns, index=range(batch_start, batch_start + len(rows)),
        )
        frame.attrs.update({
            'excel_table': deepcopy(table), 'excel_tables': [deepcopy(table)],
            'excel_row_numbers': tuple(physical_rows),
            'excel_row_table_ids': (table['id'],) * len(rows),
            'excel_table_ranges': {table['id']: table['range']},
            'excel_missing_formula_caches': deepcopy(missing),
            'excel_index_offset': batch_start,
        })
        return frame

    for physical_row, cells in reader.iter_table_rows(table):
        ordinal = len(rows)
        rows.append(['' if cell['value'] is None else str(cell['value']) for cell in cells])
        physical_rows.append(physical_row)
        for column, cell in zip(columns, cells):
            if cell['value_status'] == 'cache_missing':
                missing.setdefault(column, set()).add(ordinal)
        if len(rows) >= source_chunk_rows:
            yield build_chunk()
            batch_start += len(rows)
            rows, physical_rows, missing = [], [], {}
    if rows:
        yield build_chunk()


def _iter_versioned_tabular_source_rows(
    source_descriptor,
    source_format,
    source_chunk_rows,
    resume_source_row,
    user_id=None,
):
    if type(resume_source_row) is not int or resume_source_row < 0:
        raise ValueError('The source replay cursor is invalid.')
    source_chunk_rows = max(1, min(10000, int(source_chunk_rows or 1)))
    blob_path = str(source_descriptor.get('blob_path') or '').strip()
    container_name = source_descriptor.get('container')
    tabular_plugin = TabularProcessingPlugin(authorized_user_id=user_id)
    tabular_plugin._assert_blob_screening_access(container_name, blob_path)
    assert_evidence_available(source_descriptor, user_id=user_id)

    if source_format == 'csv':
        source_blob_client = _get_versioned_source_blob_client(source_descriptor)
        with tempfile.SpooledTemporaryFile(
            max_size=TABULAR_EXPORT_FINAL_SPOOL_MAX_MEMORY_BYTES,
            mode='w+b',
        ) as source_stream:
            source_blob_client.download_blob(
                etag=source_descriptor.get('blob_etag'),
                match_condition=MatchConditions.IfNotModified,
            ).readinto(source_stream)
            source_stream.seek(0)
            source_rows = iter_tabular_csv_query_rows(
                csv_stream=source_stream,
                query_expression=source_descriptor.get('query_expression'),
                return_columns=source_descriptor.get('return_columns'),
                source_chunk_rows=source_chunk_rows,
                tabular_plugin=tabular_plugin,
                start_source_row=resume_source_row,
            )
            for row_number, row in source_rows:
                yield row_number, row
        tabular_plugin._assert_blob_screening_access(container_name, blob_path)
        _get_versioned_source_blob_client(source_descriptor)
        return

    if (
        type(source_descriptor.get('version')) is not int or source_descriptor.get('version') != 2
        or source_descriptor.get('selection_semantics') != 'excel-tables-v2'
        or source_descriptor.get('workbook_schema_version') != EXCEL_WORKBOOK_SCHEMA_VERSION
    ):
        # A v1 job meant the entire worksheet with row 1 as its header. Table
        # discovery is not an equivalent resume of that historical operation.
        raise ValueError(
            'This queued workbook uses legacy worksheet-header semantics. Start a new computation to select its tables explicitly.'
        )
    selections = source_descriptor.get('table_selections')
    source_row_count = source_descriptor.get('source_row_count')
    sheet_names = source_descriptor.get('sheet_names')
    numeric_scope = source_descriptor.get('numeric_conversion_scope')
    if (
        not isinstance(selections, list) or not isinstance(sheet_names, list) or not sheet_names
        or any(not isinstance(name, str) or not name for name in sheet_names)
        or len(set(sheet_names)) != len(sheet_names)
        or (
            source_descriptor.get('selected_sheet') is not None
            and source_descriptor.get('selected_sheet') not in sheet_names
        )
        or type(source_row_count) is not int or source_row_count < 0
        or resume_source_row > source_row_count
        or any(not isinstance(table, dict) for table in selections)
        or numeric_scope not in ('table', 'sheet')
    ):
        raise ValueError('The saved workbook table selection or replay cursor is invalid.')
    source_blob_client = _get_versioned_source_blob_client(source_descriptor)
    source_bytes = source_blob_client.download_blob(
        etag=source_descriptor.get('blob_etag'), match_condition=MatchConditions.IfNotModified,
    ).readall()
    if hashlib.sha256(source_bytes).hexdigest() != source_descriptor.get('source_sha256'):
        raise ValueError('The saved workbook source identity no longer matches.')
    parsed_return_columns = tabular_plugin._parse_optional_column_list_argument(
        source_descriptor.get('return_columns')
    )
    query = validate_tabular_csv_query_expression(source_descriptor.get('query_expression'))
    with ExcelWorkbookReader(source_bytes, extension=f'.{source_format}') as reader:
        if any(name not in reader.sheet_names for name in sheet_names):
            raise ValueError('The saved workbook worksheet selection is invalid.')
        manifest = reader.build_manifest()
        metadata = {
            'tables': [table for sheet in manifest['sheets'] for table in sheet['tables']],
            'tables_by_sheet': {sheet['name']: sheet['tables'] for sheet in manifest['sheets']},
        }
        resolved_tables = []
        for sheet_name in sheet_names:
            resolved_tables.extend(tabular_plugin._select_excel_tables(
                reader, metadata, sheet_name, source_descriptor.get('table_id'),
                source_descriptor.get('cell_range'), source_descriptor.get('header_row'),
                allow_heterogeneous=True,
            ))
        selected_table = (
            resolved_tables[0]['id'] if len(resolved_tables) == 1 else source_descriptor.get('table_id')
        )
        if (
            resolved_tables != selections or selected_table != source_descriptor.get('selected_table')
            or sum(table['row_count'] for table in resolved_tables) != source_row_count
        ):
            raise ValueError('The saved workbook table, range, or header selection no longer matches.')
        numeric_columns_by_scope = {}
        for table in resolved_tables:
            scope_key = table['sheet'] if numeric_scope == 'sheet' else table['id']
            columns = {column['name'] for column in table['columns']}
            numeric_columns = numeric_columns_by_scope.setdefault(scope_key, set(columns))
            numeric_columns.intersection_update(columns)
            actual_rows = 0
            for source_chunk in _iter_excel_table_source_chunks(reader, table, source_chunk_rows):
                actual_rows += len(source_chunk)
                for column in list(numeric_columns):
                    try:
                        pandas.to_numeric(source_chunk[column])
                    except (ValueError, TypeError):
                        numeric_columns.discard(column)
            if actual_rows != table['row_count']:
                raise ValueError('The saved workbook table row count no longer matches.')
            tabular_plugin._assert_blob_screening_access(container_name, blob_path)
            _get_versioned_source_blob_client(source_descriptor)
        source_row_offset = 0
        for table in resolved_tables:
            scope_key = table['sheet'] if numeric_scope == 'sheet' else table['id']
            numeric_columns = numeric_columns_by_scope[scope_key]
            actual_rows = table['row_count']
            if source_row_offset + actual_rows <= resume_source_row:
                source_row_offset += actual_rows
                continue
            for source_chunk in _iter_excel_table_source_chunks(
                reader, table, source_chunk_rows, source_row_offset,
            ):
                if source_chunk.index[-1] < resume_source_row:
                    continue
                for column in numeric_columns:
                    source_chunk[column] = pandas.to_numeric(source_chunk[column])
                source_chunk = source_chunk.loc[source_chunk.index >= resume_source_row]
                filtered_chunk, _ = tabular_plugin._apply_query_expression_with_fallback(
                    source_chunk, query_expression=query, normalize_match=False,
                )
                selected_columns = [
                    column for column in (parsed_return_columns or list(filtered_chunk.columns))
                    if column in filtered_chunk.columns
                ]
                records = tabular_plugin._build_row_output_records(filtered_chunk, selected_columns)
                tabular_plugin._assert_blob_screening_access(container_name, blob_path)
                assert_evidence_available(source_descriptor, user_id=user_id)
                _get_versioned_source_blob_client(source_descriptor)
                for source_row_index, record in zip(filtered_chunk.index, records):
                    if source_descriptor.get('include_sheet_column') is True:
                        record['_sheet'] = table['sheet']
                    yield int(source_row_index) + 1, record
            source_row_offset += actual_rows
    tabular_plugin._assert_blob_screening_access(container_name, blob_path)
    _get_versioned_source_blob_client(source_descriptor)


def _stage_tabular_generated_output_source(run, settings):
    source_descriptor = run.get('source_descriptor') or {}
    if source_descriptor.get('kind') != 'query_tabular_data':
        raise ValueError('Unsupported generated export source descriptor')
    blob_path = str(source_descriptor.get('blob_path') or '').strip()
    source_format = str(source_descriptor.get('source_format') or '').strip().lower()
    if not source_format:
        source_format = os.path.splitext(blob_path)[1].lower().lstrip('.')
    if source_format not in TABULAR_EXTENSIONS:
        raise ValueError('Source-backed generated exports require a supported tabular source')

    expected_row_count = _safe_int(source_descriptor.get('expected_row_count'))
    if expected_row_count < 0 or (expected_row_count == 0 and run.get('execution_policy') != 'data_only'):
        raise ValueError('Source query descriptor has no expected rows')
    source_chunk_rows = _settings_int(
        settings,
        'tabular_generated_output_source_chunk_rows',
        TABULAR_EXPORT_DEFAULT_SOURCE_CHUNK_ROWS,
        minimum=100,
        maximum=10000,
    )
    max_batch_chars = _safe_int(
        source_descriptor.get('batch_max_chars'),
        default=TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_CHARS,
        minimum=1,
        maximum=TABULAR_EXPORT_MAX_SOURCE_BATCH_CHARS,
    )
    resume_source_row = run.get('source_scan_row_count', 0)
    if (
        type(resume_source_row) is not int or resume_source_row < 0
        or resume_source_row < _safe_int(run.get('source_staged_rows'))
    ):
        raise ValueError('The saved source staging cursor is invalid.')
    if _safe_int(run.get('source_staged_rows')) > expected_row_count:
        raise ValueError('The saved source staging row count is invalid.')
    pending_rows = []
    pending_chars = 0
    last_source_row_number = resume_source_row
    source_rows = _iter_versioned_tabular_source_rows(
        source_descriptor,
        source_format,
        source_chunk_rows,
        resume_source_row,
        user_id=run.get("user_id"),
    )

    for source_row_number, source_row in source_rows:
        if (
            type(source_row_number) is not int or source_row_number <= last_source_row_number
            or not isinstance(source_row, dict)
        ):
            raise ValueError('The source replay returned an invalid or repeated cursor.')
        source_row_text = _dump_generated_output_json(source_row)
        current_batch_row_limit = _get_tabular_source_batch_row_limit(
            source_descriptor,
            run.get('source_staged_batches'),
        )
        if pending_rows and (
            len(pending_rows) >= current_batch_row_limit
            or pending_chars + len(source_row_text) > max_batch_chars
        ):
            run = _checkpoint_source_input_batch(
                run,
                pending_rows,
                source_scan_row_count=source_row_number - 1,
            )
            pending_rows = []
            pending_chars = 0

        pending_rows.append(source_row)
        pending_chars += len(source_row_text)
        last_source_row_number = source_row_number
        if len(pending_rows) >= current_batch_row_limit:
            run = _checkpoint_source_input_batch(
                run,
                pending_rows,
                source_scan_row_count=source_row_number,
            )
            pending_rows = []
            pending_chars = 0

    if pending_rows:
        run = _checkpoint_source_input_batch(
            run,
            pending_rows,
            source_scan_row_count=last_source_row_number,
        )

    staged_row_count = _safe_int(run.get('source_staged_rows'))
    staged_batch_count = _safe_int(run.get('source_staged_batches'))
    if staged_row_count != expected_row_count:
        raise ValueError(
            f'Source query returned {staged_row_count} row(s); expected {expected_row_count}'
        )
    if staged_batch_count <= 0 and expected_row_count:
        raise ValueError('Source query produced no input checkpoints')

    staged_chunk_row_counts = []
    for batch_number in range(1, staged_batch_count + 1):
        batch_rows = _download_json_blob(_input_blob_path(
            run.get('user_id'),
            run.get('conversation_id'),
            run.get('id'),
            batch_number,
        ))
        if not isinstance(batch_rows, list):
            raise ValueError(f'Source input checkpoint {batch_number}/{staged_batch_count} was not a JSON array')
        expected_rows = _prepare_tabular_source_rows(
            batch_rows, start_row=sum(staged_chunk_row_counts), token_namespace=run.get('id'),
        )
        for row, expected in zip(batch_rows, expected_rows):
            if not isinstance(row, dict) or any(
                row.get(field) != expected[field] for field in (
                    TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD,
                    TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD,
                    TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD,
                )
            ):
                raise ValueError('A source input checkpoint has invalid row identity or order.')
        staged_chunk_row_counts.append(len(batch_rows))
    if sum(staged_chunk_row_counts) != staged_row_count:
        raise ValueError('The source input checkpoints do not match the staged row count.')

    chunk_manifest = _write_chunk_manifest_for_run(
        run.get('user_id'),
        run.get('conversation_id'),
        run.get('id'),
        staged_batch_count,
        row_count=staged_row_count,
        chunk_row_counts=staged_chunk_row_counts,
        chunk_status='staged',
    )

    now = _now_iso()
    run.update({
        'source_staging_complete': True,
        'row_count': staged_row_count,
        'batch_count': staged_batch_count,
        'total_chunk_count': staged_batch_count,
        'chunk_manifest': chunk_manifest,
        'updated_at': now,
        'last_heartbeat_at': now,
        'last_message': (
            f'Source query staging complete: {staged_row_count} row(s) '
            f'across {staged_batch_count} batch(es)'
        ),
    })
    return _replace_claimed_run(run)


def _migrate_legacy_tabular_export_run(run):
    if _safe_int(run.get('contract_version')) >= TABULAR_EXPORT_CONTRACT_VERSION:
        return _sync_tabular_generation_contract_fields(run)

    batch_count = _safe_int(run.get('batch_count'))
    expected_row_count = _safe_int(run.get('row_count'))
    if batch_count <= 0 or expected_row_count <= 0:
        raise ValueError('Legacy export run has invalid input counts')

    aggregate_input_batches = None
    aggregate_input_blob_path = str(run.get('input_blob_path') or '').strip()
    if aggregate_input_blob_path:
        aggregate_input_batches = _download_json_blob(aggregate_input_blob_path)
        if not isinstance(aggregate_input_batches, list):
            raise ValueError('Legacy input batches blob was not a JSON array')

    migrated_row_count = 0
    migrated_chunk_row_counts = []
    for batch_number in range(1, batch_count + 1):
        _raise_if_tabular_export_canceled(run)
        if aggregate_input_batches is not None:
            try:
                batch_rows = aggregate_input_batches[batch_number - 1]
            except IndexError as exc:
                raise ValueError(f'Legacy input batch {batch_number}/{batch_count} is missing') from exc
        else:
            batch_rows = _download_json_blob(_input_blob_path(
                run.get('user_id'),
                run.get('conversation_id'),
                run.get('id'),
                batch_number,
            ))
        if not isinstance(batch_rows, list):
            raise ValueError(f'Legacy input batch {batch_number}/{batch_count} was not a JSON array')

        prepared_rows = _prepare_tabular_source_rows(
            batch_rows,
            start_row=migrated_row_count,
            token_namespace=run.get('id'),
        )
        _upload_json_blob(
            _input_blob_path(
                run.get('user_id'),
                run.get('conversation_id'),
                run.get('id'),
                batch_number,
            ),
            prepared_rows,
            metadata={
                'run_id': run.get('id'),
                'conversation_id': run.get('conversation_id'),
                'generated_output_input': 'true',
                'batch_number': batch_number,
                'contract_version': TABULAR_EXPORT_CONTRACT_VERSION,
            },
            strict=True,
        )
        _delete_blob_if_exists(_output_blob_path(
            run.get('user_id'),
            run.get('conversation_id'),
            run.get('id'),
            batch_number,
        ))
        _delete_blob_if_exists(_output_summary_blob_path(
            run.get('user_id'),
            run.get('conversation_id'),
            run.get('id'),
            batch_number,
        ))
        prepared_row_count = len(prepared_rows)
        migrated_chunk_row_counts.append(prepared_row_count)
        migrated_row_count += prepared_row_count

    if migrated_row_count != expected_row_count:
        raise ValueError(
            f'Legacy input migration found {migrated_row_count} row(s); expected {expected_row_count}'
        )

    chunk_manifest = _write_chunk_manifest_for_run(
        run.get('user_id'),
        run.get('conversation_id'),
        run.get('id'),
        batch_count,
        row_count=migrated_row_count,
        chunk_row_counts=migrated_chunk_row_counts,
        chunk_status='staged',
    )
    now = _now_iso()
    run.update({
        'contract_version': TABULAR_EXPORT_CONTRACT_VERSION,
        'generation_contract_version': TABULAR_GENERATION_CONTRACT_VERSION,
        'response_protocol_version': TABULAR_RESPONSE_PROTOCOL_OBJECT_V1,
        'executor_mode': TABULAR_EXECUTOR_MODE_FIXED_WINDOW,
        'task_type': _normalize_tabular_run_task_type(run.get('task_type')),
        'analysis_objective': str(run.get('analysis_objective') or '').strip(),
        'total_chunk_count': batch_count,
        'processed_chunk_count': 0,
        'failed_chunk_count': 0,
        'chunk_manifest': chunk_manifest,
        'input_blob_path': None,
        'completed_batches': 0,
        'processed_rows': 0,
        'planned_batch_count': batch_count,
        'completed_batch_count': 0,
        'highest_contiguous_batch': 0,
        'active_batch_count': 0,
        'retry_wait_batch_count': 0,
        'exhausted_batch_count': 0,
        'checkpointed_row_count': 0,
        'generation_started_at': run.get('started_at'),
        'generation_completed_at': None,
        'plan_blob_path': None,
        'plan_hash': None,
        'output_schema': None,
        'regenerate_legacy_output_checkpoints': False,
        'updated_at': now,
        'last_heartbeat_at': now,
        'last_message': 'Legacy export inputs migrated; output checkpoints will be regenerated',
    })
    _raise_if_tabular_export_canceled(run)
    return _replace_claimed_run(run)


def _build_batch_prompt(
    user_question,
    batch_rows,
    batch_index,
    total_batches,
    source_file_name,
    selected_sheet='',
    output_schema=None,
    response_protocol=TABULAR_RESPONSE_PROTOCOL_OBJECT_V1,
    generation_plan=None,
):
    if _is_compact_row_array_protocol(response_protocol):
        return _build_compact_batch_prompt(
            user_question,
            batch_rows,
            batch_index,
            total_batches,
            source_file_name,
            selected_sheet=selected_sheet,
            generation_plan=generation_plan,
        )

    source_file_name = str(source_file_name or 'unknown file').strip() or 'unknown file'
    selected_sheet = str(selected_sheet or '').strip()
    batch_rows_json = _dump_generated_output_json(batch_rows)
    selected_sheet_line = f"Worksheet: {selected_sheet}\n" if selected_sheet else ''
    model_output_schema = [
        field_name
        for field_name in (output_schema or [])
        if field_name not in {
            TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
            TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
        }
    ]
    output_schema_line = (
        f'Use exactly these output fields for every object, in this order: '
        f'{json.dumps(model_output_schema, ensure_ascii=False)}.\n'
        if model_output_schema
        else ''
    )
    answer_field_line = (
        'Fields named answer_N map to the Nth question in the user instructions. '
        'Answer every answer_N field independently and do not combine or omit questions.\n'
        if any(
            re.fullmatch(r'answer_\d+', str(field_name or '').strip().lower())
            for field_name in model_output_schema
        )
        else ''
    )

    return (
        'Transform the tabular input rows below into structured output for the user.\n\n'
        f'User instructions:\n{user_question}\n\n'
        'Return ONLY a valid JSON array.\n'
        f'Return exactly {len(batch_rows)} JSON object(s), one per input row, in the same order.\n'
        f'{output_schema_line}'
        f'{answer_field_line}'
        f'Copy {TABULAR_EXPORT_INPUT_ROW_TOKEN_FIELD} exactly from each input row into its matching output object. '
        f'The {TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD} and {TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD} fields are internal; '
        'do not include those two fields in generated objects.\n'
        'Do not return CSV text, embedded CSV headers, markdown tables, or a field named csv; every requested output column must be a separate JSON object field.\n'
        'Do not drop, merge, summarize, or cap rows.\n'
        'Input rows may include normalized helper fields such as comment_id, body_text, source_file, attachment_present, attachment_names, and attachment_text. Use those normalized fields when they are present.\n'
        'Input rows may include a referenced_documents array containing row-linked evidence from explicitly referenced non-tabular documents. Use that evidence as part of the source row context when it is relevant to the requested output.\n'
        'If referenced_documents contains excerpt text or attachment_text is present, treat that excerpt content as available attachment text. Do not say attachment text is unavailable when such excerpts are present.\n'
        'If a requested field cannot be derived, include the field with null or an empty string instead of omitting the row.\n'
        'Do not wrap the JSON in markdown fences.\n\n'
        f'Source file: {source_file_name}\n'
        f'{selected_sheet_line}'
        f'Batch: {batch_index + 1}/{total_batches}\n\n'
        f'Input rows:\n{batch_rows_json}'
    )


def _build_compact_batch_prompt(
    user_question,
    batch_rows,
    batch_index,
    total_batches,
    source_file_name,
    selected_sheet='',
    generation_plan=None,
):
    source_file_name = str(source_file_name or 'unknown file').strip() or 'unknown file'
    selected_sheet = str(selected_sheet or '').strip()
    selected_sheet_line = f"Worksheet: {selected_sheet}\n" if selected_sheet else ''
    llm_fields = _get_tabular_generation_plan_llm_fields(generation_plan)
    if not llm_fields:
        raise ValueError('Compact batch prompt requires an active generation plan')
    row_keys, _ = _build_compact_batch_key_map(batch_rows)
    field_contract = [
        {
            'position': field_index,
            'name': field.get('name'),
            'type': field.get('type'),
            'nullable': field.get('nullable'),
            'description': field.get('description'),
        }
        for field_index, field in enumerate(llm_fields, start=1)
    ]
    protocol_contract = {
        'p': _get_compact_plan_hash_prefix(generation_plan),
        'row_key_position': 0,
        'fields': field_contract,
        'expected_row_keys': row_keys,
    }
    prompt_rows = _build_compact_prompt_rows(batch_rows)
    return (
        'Transform the tabular input rows below into compact positional JSON for the user.\n\n'
        f'User instructions:\n{user_question}\n\n'
        'Return ONLY one valid JSON object with exactly these top-level fields: p, rows.\n'
        'Do not include markdown fences, explanations, field names inside rows, source metadata, or extra properties.\n'
        'Each item in rows must be an array. Position 0 is the batch-local row key. Positions 1..N are the field values in the exact plan order below.\n'
        'Return every expected row key exactly once. Do not use source row tokens. Do not drop, merge, summarize, cap, or reorder by source content.\n'
        'If a nullable field cannot be derived, return null. Non-nullable fields must contain a value of the requested type.\n\n'
        f'Compact protocol contract:\n{_dump_generated_output_json(protocol_contract)}\n\n'
        f'Source file: {source_file_name}\n'
        f'{selected_sheet_line}'
        f'Batch: {batch_index + 1}/{total_batches}\n\n'
        f'Input rows:\n{_dump_generated_output_json(prompt_rows)}'
    )


def _resolve_tabular_chunk_model_selection(gpt_model, settings, model_context=None):
    chunk_model_mode = str(
        (settings or {}).get('tabular_generated_output_chunk_model_mode') or 'current'
    ).strip().lower()
    if chunk_model_mode != 'configured':
        return gpt_model, model_context

    configured_deployment = str(
        (settings or {}).get('tabular_generated_output_chunk_model_deployment') or ''
    ).strip()
    if not configured_deployment:
        return gpt_model, model_context

    return configured_deployment, {}


def _read_tabular_model_token_limit(model_record, field_names):
    if not isinstance(model_record, dict):
        return None

    containers = [model_record]
    containers.extend(
        model_record.get(container_name)
        for container_name in TABULAR_EXPORT_MODEL_LIMIT_CONTAINER_FIELDS
        if isinstance(model_record.get(container_name), dict)
    )
    for container in containers:
        for field_name in field_names:
            value = container.get(field_name)
            if value not in (None, ''):
                return normalize_token_limit(value, field_name)
    return None


def _normalize_tabular_model_budget_record(record, *, include_request_limit=True):
    """Keep legacy capacity aliases separate from requested generation settings."""
    record = record if isinstance(record, dict) else {}
    normalized = {
        field_name: record[field_name]
        for field_name in (
            'catalogModelId', 'modelName', 'deploymentName', 'deployment', 'name',
            'modelVersion', 'version', 'tokenLimitProvider', 'outputTokenAccounting',
        )
        if record.get(field_name) not in (None, '')
    }
    for canonical, aliases in (
        ('modelName', ('model_name',)),
        ('deploymentName', ('model_deployment', 'deployment_name')),
        ('modelVersion', ('model_version',)),
    ):
        if canonical not in normalized:
            for alias in aliases:
                if record.get(alias) not in (None, ''):
                    normalized[canonical] = record[alias]
                    break
    limit_fields = [
        ('contextWindow', TABULAR_EXPORT_MODEL_CONTEXT_LIMIT_FIELDS),
        ('inputTokenLimit', TABULAR_EXPORT_MODEL_INPUT_LIMIT_FIELDS),
        ('outputTokenLimit', TABULAR_EXPORT_MODEL_OUTPUT_LIMIT_FIELDS),
    ]
    if include_request_limit:
        limit_fields.append(('responseLength', TABULAR_EXPORT_MODEL_RESPONSE_LIMIT_FIELDS))
    for canonical, aliases in limit_fields:
        value = _read_tabular_model_token_limit(record, aliases)
        if value is not None:
            normalized[canonical] = value
    projected = project_model_budget_metadata(normalized)
    return {field: value for field, value in projected.items() if value is not None}


def _resolve_tabular_budget_model_selection(gpt_model, settings, model_context):
    """Use only the already selected endpoint, or the legacy Azure selection."""
    endpoint = {}
    model = {}
    requested_endpoint_id = str(model_context.get('endpoint_id') or '').strip()
    requested_model_id = str(model_context.get('model_id') or '').strip()
    request_model = str(
        model_context.get('request_model')
        or model_context.get('model_deployment')
        or gpt_model or ''
    ).strip()
    if requested_endpoint_id:
        endpoint = resolve_model_endpoint_from_context(
            settings, model_context, authorize=True
        ) or {}
        if str(endpoint.get('id') or '').strip() != requested_endpoint_id:
            endpoint = {}
        matches = [
            candidate
            for candidate in endpoint.get('models') or []
            if isinstance(candidate, dict)
            and candidate.get('enabled', True)
            and (
                str(candidate.get('id') or '').strip() == requested_model_id
                if requested_model_id
                else resolve_model_endpoint_request_model(endpoint, candidate) == request_model
            )
        ]
        if len(matches) == 1:
            model = matches[0]
        else:
            endpoint = {}
    elif (
        not any(model_context.get(field) for field in ('provider', 'endpoint', 'model_id'))
        or (
            not settings.get('enable_multi_model_endpoints', False)
            and str(model_context.get('provider') or 'aoai').strip().lower()
            in ('aoai', 'azure', 'azure_openai')
        )
    ):
        legacy_models = (settings.get('gpt_model') or {}).get('selected') or []
        global_endpoint = settings.get('azure_openai_gpt_endpoint')
        selected_endpoint = model_context.get('endpoint') or global_endpoint
        matches = [
            candidate
            for candidate in legacy_models
            if isinstance(candidate, dict)
            and candidate.get('enabled', True)
            and resolve_model_endpoint_request_model({}, candidate) == request_model
            and (candidate.get('endpoint') or global_endpoint) == selected_endpoint
            and (
                not requested_model_id
                or not candidate.get('id')
                or str(candidate['id']).strip() == requested_model_id
            )
        ]
        if len(matches) == 1:
            model = matches[0]
    return model, endpoint


def _get_tabular_input_token_target(settings, planning_input_limit):
    input_ratio = _settings_float(
        settings,
        'tabular_generated_output_input_token_ratio',
        TABULAR_EXPORT_DEFAULT_INPUT_TOKEN_RATIO,
        minimum=0.1,
        maximum=0.8,
    )
    if planning_input_limit > TABULAR_EXPORT_LARGE_CONTEXT_TOKEN_THRESHOLD:
        input_ratio = min(
            input_ratio,
            _settings_float(
                settings,
                'tabular_generated_output_large_context_input_token_ratio',
                TABULAR_EXPORT_LARGE_CONTEXT_INPUT_TOKEN_RATIO,
                minimum=0.1,
                maximum=0.5,
            ),
        )
    input_token_target = int(planning_input_limit * input_ratio)
    if planning_input_limit > TABULAR_EXPORT_LARGE_CONTEXT_TOKEN_THRESHOLD:
        input_token_target = min(
            input_token_target,
            _settings_int(
                settings,
                'tabular_generated_output_input_token_soft_cap',
                TABULAR_EXPORT_INPUT_TOKEN_SOFT_CAP,
                minimum=16000,
                maximum=400000,
            ),
        )
    return input_token_target


def _apply_tabular_generation_policy(budget, input_token_target):
    """Bind a bounded request policy without inventing a provider output maximum."""
    if budget.applicability != 'text' or budget.output_accounting not in ('total_generation', 'unknown'):
        budget.remaining_input()
    legacy_accounting_policy = budget.output_accounting == 'unknown'
    if budget.request_output_limit is not None:
        if budget.output_limit is not None and budget.request_output_limit > budget.output_limit:
            raise ModelTokenBudgetError(
                'model_context_invalid',
                'Response Length exceeds this model\'s documented output limit.',
            )
        if not legacy_accounting_policy:
            return budget, 'configured'

    if legacy_accounting_policy:
        output_limit = min(
            value for value in (
                budget.request_output_limit, budget.output_limit, TABULAR_EXPORT_DEFAULT_OUTPUT_TOKEN_LIMIT,
            )
            if value is not None
        )
        policy_source = 'legacy_accounting_policy'
    else:
        output_limit = budget.output_limit or TABULAR_EXPORT_DEFAULT_OUTPUT_TOKEN_LIMIT
        policy_source = 'model_output_limit' if budget.output_limit is not None else 'fallback_policy'
    context_bounds = [
        value for value in (budget.context_window, budget.effective_context_window)
        if value is not None
    ]
    if context_bounds:
        reserved_input = TABULAR_EXPORT_PROMPT_TOKEN_RESERVE + 1
        if legacy_accounting_policy or budget.output_limit is None:
            reserved_input = max(reserved_input, input_token_target)
        output_limit = min(output_limit, min(context_bounds) - reserved_input)
    if output_limit <= 0:
        raise ModelTokenBudgetError(
            'model_context_exhausted',
            'The selected context cannot fit the tabular prompt reserve, source input, and generation allowance.',
        )
    return budget.with_request_limit(output_limit), policy_source


def _resolve_tabular_model_token_limits(gpt_model, settings, model_context=None, catalog_records=None):
    settings = settings or {}
    chunk_gpt_model, chunk_model_context = _resolve_tabular_chunk_model_selection(
        gpt_model,
        settings,
        model_context=model_context,
    )
    chunk_model_context = chunk_model_context if isinstance(chunk_model_context, dict) else {}
    selected_model, selected_endpoint = _resolve_tabular_budget_model_selection(
        chunk_gpt_model, settings, chunk_model_context,
    )
    explicit_routing = (
        chunk_model_context.get('routing_schema_version') == 2
        or selected_endpoint.get('routing_schema_version') == 2
    )
    resolved_route = selected_endpoint.get('_resolved_route') if explicit_routing else None
    if explicit_routing and not isinstance(resolved_route, dict):
        raise ModelTokenBudgetError('model_context_invalid', 'The selected model route could not be authorized.')
    context_overrides = {} if explicit_routing else _normalize_tabular_model_budget_record(chunk_model_context)
    model = {
        'deploymentName': resolved_route['request_model'] if explicit_routing else chunk_gpt_model,
        **_normalize_tabular_model_budget_record(selected_model),
        **context_overrides,
    }
    endpoint = _normalize_tabular_model_budget_record(selected_endpoint, include_request_limit=False)
    provider = selected_endpoint.get('provider') or chunk_model_context.get('provider') or 'aoai'
    connection = selected_endpoint.get('connection') or {}
    api_type = (
        resolved_route['api_type']
        if explicit_routing
        else selected_endpoint.get('api_type') or chunk_model_context.get('api_type')
    )
    inference_endpoint = (
        resolved_route['operation_url']
        if explicit_routing
        else resolve_model_inference_endpoint(
            connection.get('endpoint') or chunk_model_context.get('endpoint'),
            provider=provider, api_type=api_type, model=model,
            use_responses_api=connection.get(
                'use_responses_api',
                chunk_model_context.get('use_responses_api'),
            ),
            url_mode=connection.get('url_mode'),
        )
    )
    runtime_protocol = (
        resolved_route['protocol']
        if explicit_routing
        else infer_model_endpoint_protocol(
            provider,
            inference_endpoint,
            chunk_model_context.get('request_model') or chunk_gpt_model,
            api_type,
        )
    )
    budget_protocol = (
        'messages' if runtime_protocol == MODEL_ENDPOINT_PROTOCOL_ANTHROPIC else
        resolved_route['inference_api'] if explicit_routing
        else model_endpoint_inference_api(inference_endpoint)
    )
    budget = resolve_model_token_budget(
        model,
        endpoint,
        provider='azure' if api_type == 'azure_openai' else provider,
        protocol=budget_protocol,
        request_output_limit=model.get('responseLength'),
        catalog_records=catalog_records,
    )
    accounting_override_source = next((
        source for source, record in (
            ('context', context_overrides), ('model', model), ('endpoint', endpoint),
        )
        if record.get('outputTokenAccounting') is not None
    ), None)
    input_bounds = [
        value for value in (
            budget.context_window, budget.input_limit, budget.effective_context_window,
        )
        if value is not None
    ]
    planning_input_limit = min(input_bounds) if input_bounds else TABULAR_EXPORT_DEFAULT_CONTEXT_TOKEN_LIMIT
    legacy_accounting_policy = budget.output_accounting == 'unknown'
    if legacy_accounting_policy:
        planning_input_limit = min(planning_input_limit, TABULAR_EXPORT_DEFAULT_CONTEXT_TOKEN_LIMIT)
    configured_response_token_limit = budget.request_output_limit
    budget, request_limit_source = _apply_tabular_generation_policy(
        budget, _get_tabular_input_token_target(settings, planning_input_limit),
    )
    available_input_tokens = None
    if input_bounds:
        if legacy_accounting_policy:
            # This is a tabular planning reserve, not the strict shared evidence budget.
            planning_bounds = [
                value for value in (budget.input_limit,) if value is not None
            ]
            planning_bounds.extend(
                window - budget.request_output_limit
                for window in (budget.context_window, budget.effective_context_window)
                if window is not None
            )
            available_input_tokens = max(0, min(planning_bounds))
        else:
            available_input_tokens = budget.remaining_input()
        if available_input_tokens <= TABULAR_EXPORT_PROMPT_TOKEN_RESERVE:
            raise ModelTokenBudgetError(
                'model_context_exhausted',
                'The selected input allowance cannot fit the tabular prompt reserve and source input.',
            )
    limit_sources = {
        'context' if field in context_overrides else 'configured'
        if source in ('model', 'endpoint') else source
        for field, source in budget.provenance
    }
    return {
        'model': chunk_gpt_model,
        'model_token_budget': budget,
        'context_token_limit': budget.context_window,
        'input_token_limit': budget.input_limit,
        'effective_context_token_limit': budget.effective_context_window,
        'output_token_limit': budget.output_limit,
        'request_output_token_limit': budget.request_output_limit,
        'configured_response_token_limit': configured_response_token_limit,
        'request_output_limit_source': request_limit_source,
        'output_token_accounting': budget.output_accounting,
        'output_token_accounting_override_source': accounting_override_source,
        'uses_legacy_accounting_policy': legacy_accounting_policy,
        'budget_warning': TABULAR_EXPORT_UNKNOWN_ACCOUNTING_WARNING if legacy_accounting_policy else None,
        # These are legacy batching policies, not claims about provider capacity.
        'planning_input_token_limit': planning_input_limit,
        'planning_output_token_limit': budget.request_output_limit,
        'available_input_tokens': available_input_tokens,
        'uses_input_fallback_policy': legacy_accounting_policy or not input_bounds,
        'uses_output_fallback_policy': request_limit_source in ('fallback_policy', 'legacy_accounting_policy'),
        'source': '+'.join(
            source for source in ('context', 'configured', 'catalog') if source in limit_sources
        ) or 'fallback',
    }


def _build_model_aware_source_batch_budget(
    gpt_model,
    settings,
    model_context=None,
    task_type=TABULAR_RUN_TASK_STRUCTURED_EXPORT,
    user_question=None,
    catalog_records=None,
):
    settings = settings or {}
    token_limits = _resolve_tabular_model_token_limits(
        gpt_model,
        settings,
        model_context=model_context,
        catalog_records=catalog_records,
    )
    planning_input_limit = token_limits['planning_input_token_limit']
    planning_output_limit = token_limits['planning_output_token_limit']
    input_token_budget = _get_tabular_input_token_target(settings, planning_input_limit)
    question_token_reserve = math.ceil(len(str(user_question or '')) / TABULAR_EXPORT_APPROXIMATE_CHARS_PER_TOKEN)
    input_token_budget = max(
        input_token_budget - TABULAR_EXPORT_PROMPT_TOKEN_RESERVE - question_token_reserve,
        1500,
    )
    available_input_tokens = token_limits['available_input_tokens']
    if available_input_tokens is not None:
        input_token_budget = min(
            input_token_budget,
            available_input_tokens - TABULAR_EXPORT_PROMPT_TOKEN_RESERVE - question_token_reserve,
        )
        if input_token_budget <= 0:
            raise ModelTokenBudgetError(
                'model_context_exhausted',
                'The selected model has no input allowance left for tabular rows. Reduce the instructions or Response Length.',
            )
    output_ratio = _settings_float(
        settings,
        'tabular_generated_output_output_token_ratio',
        TABULAR_EXPORT_DEFAULT_OUTPUT_TOKEN_RATIO,
        minimum=0.1,
        maximum=0.9,
    )
    output_token_budget = min(planning_output_limit, max(int(planning_output_limit * output_ratio), 1000))
    input_bound_chars = int(input_token_budget * TABULAR_EXPORT_APPROXIMATE_CHARS_PER_TOKEN)
    max_batch_chars = input_bound_chars
    if _normalize_tabular_run_task_type(task_type) != TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS:
        output_expansion_ratio = _settings_float(
            settings,
            'tabular_generated_output_output_expansion_ratio',
            TABULAR_EXPORT_DEFAULT_OUTPUT_EXPANSION_RATIO,
            minimum=0.5,
            maximum=5.0,
        )
        output_bound_chars = int(
            output_token_budget
            * TABULAR_EXPORT_APPROXIMATE_CHARS_PER_TOKEN
            / output_expansion_ratio
        )
        max_batch_chars = min(max_batch_chars, output_bound_chars)
    max_batch_chars = _safe_int(
        max_batch_chars,
        minimum=1,
        maximum=TABULAR_EXPORT_MAX_SOURCE_BATCH_CHARS,
    )
    configured_max_chars = settings.get('tabular_generated_output_max_batch_chars')
    if configured_max_chars not in (None, ''):
        max_batch_chars = min(
            max_batch_chars,
            _safe_int(
                configured_max_chars,
                default=TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_CHARS,
                minimum=6000,
                maximum=TABULAR_EXPORT_MAX_SOURCE_BATCH_CHARS,
            ),
        )

    scaled_batch_rows = math.ceil(
        TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_ROWS
        * max_batch_chars
        / TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_CHARS
    )
    max_batch_rows = _safe_int(
        scaled_batch_rows,
        minimum=1,
        maximum=TABULAR_EXPORT_MAX_SOURCE_BATCH_ROWS,
    )
    configured_max_rows = settings.get('tabular_generated_output_max_batch_rows')
    if configured_max_rows not in (None, ''):
        max_batch_rows = min(
            max_batch_rows,
            _safe_int(
                configured_max_rows,
                default=TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_ROWS,
                minimum=1,
                maximum=TABULAR_EXPORT_MAX_SOURCE_BATCH_ROWS,
            ),
        )

    return {
        'max_rows': max_batch_rows,
        'max_chars': max_batch_chars,
        'context_token_limit': token_limits['context_token_limit'],
        'input_token_limit': token_limits['input_token_limit'],
        'effective_context_token_limit': token_limits['effective_context_token_limit'],
        'output_token_limit': token_limits['output_token_limit'],
        'request_output_token_limit': token_limits['request_output_token_limit'],
        'configured_response_token_limit': token_limits['configured_response_token_limit'],
        'request_output_limit_source': token_limits['request_output_limit_source'],
        'output_token_accounting': token_limits['output_token_accounting'],
        'output_token_accounting_override_source': token_limits['output_token_accounting_override_source'],
        'uses_legacy_accounting_policy': token_limits['uses_legacy_accounting_policy'],
        'budget_warning': token_limits['budget_warning'],
        'planning_input_token_limit': planning_input_limit,
        'planning_output_token_limit': planning_output_limit,
        'uses_input_fallback_policy': token_limits['uses_input_fallback_policy'],
        'uses_output_fallback_policy': token_limits['uses_output_fallback_policy'],
        'input_token_budget': input_token_budget,
        'output_token_budget': output_token_budget,
        'limit_source': token_limits.get('source'),
        'model': token_limits.get('model'),
    }


class _TabularBudgetedChatService:
    """Keep per-call generation ceilings aligned with source-batch sizing."""

    def __init__(self, service, budget):
        self._service = service
        self._budget = budget

    def __getattr__(self, name):
        return getattr(self._service, name)

    async def get_chat_message_contents(self, chat_history, settings, **kwargs):
        execution_settings, _ = prepare_model_execution_settings(
            settings, self._budget, output_limit=self._budget.request_output_limit,
        )
        return await self._service.get_chat_message_contents(
            chat_history, execution_settings, **kwargs,
        )


def _build_chat_service(gpt_model, settings, model_context=None, preselected=False):
    if preselected:
        chunk_gpt_model = gpt_model
        chunk_model_context = model_context
    else:
        chunk_gpt_model, chunk_model_context = _resolve_tabular_chunk_model_selection(
            gpt_model,
            settings,
            model_context=model_context,
        )
    token_limits = _resolve_tabular_model_token_limits(
        chunk_gpt_model,
        {**(settings or {}), 'tabular_generated_output_chunk_model_mode': 'current'},
        model_context=chunk_model_context,
    )
    budget = token_limits['model_token_budget']
    if token_limits['uses_legacy_accounting_policy']:
        log_event(
            f"[TABULAR_GENERATED_OUTPUT] {token_limits['budget_warning']}",
            {
                'provider': budget.provider,
                'protocol': budget.protocol,
                'output_token_accounting': budget.output_accounting,
                'planning_input_token_limit': token_limits['planning_input_token_limit'],
                'request_output_token_limit': budget.request_output_limit,
            },
            level=logging.WARNING,
        )
    chat_service, _ = build_semantic_kernel_chat_service_for_model(
        chunk_gpt_model,
        settings,
        service_id='tabular-generated-output-background',
        model_context=chunk_model_context,
    )
    return _TabularBudgetedChatService(chat_service, budget)


def _get_tabular_generation_plan_mode(run):
    persisted_mode = str((run or {}).get('plan_mode') or '').strip().lower()
    if (
        persisted_mode in {'shadow', 'active'}
        and ((run or {}).get('plan_blob_path') or (run or {}).get('plan_hash'))
    ):
        return persisted_mode

    rollout_settings = (run or {}).get('generation_rollout_settings') or {}
    if not _settings_bool(rollout_settings, 'enable_tabular_generation_plan', False):
        return 'off'
    return _settings_mode(
        rollout_settings,
        'tabular_generation_plan_mode',
        'off',
        TABULAR_ROLLOUT_PLANNER_MODES,
    )


def _resolve_tabular_generation_planner_model(run, settings):
    chunk_model = str((run or {}).get('chunk_gpt_model') or '').strip()
    chunk_model_context = (run or {}).get('chunk_model_context')
    if not chunk_model:
        chunk_model, chunk_model_context = _resolve_tabular_chunk_model_selection(
            (run or {}).get('gpt_model'),
            settings,
            model_context=(run or {}).get('model_context'),
        )
    chunk_model_context = chunk_model_context if isinstance(chunk_model_context, dict) else {}
    endpoint_id = next((
        str(chunk_model_context.get(field_name) or '').strip()
        for field_name in ('endpoint_id', 'endpointId', 'endpoint', 'id')
        if chunk_model_context.get(field_name)
    ), '')
    model_id = next((
        str(chunk_model_context.get(field_name) or '').strip()
        for field_name in ('model_id', 'modelId', 'model_name', 'modelName')
        if chunk_model_context.get(field_name)
    ), '')
    deployment = next((
        str(chunk_model_context.get(field_name) or '').strip()
        for field_name in ('model_deployment', 'deploymentName', 'deployment_name', 'deployment')
        if chunk_model_context.get(field_name)
    ), '')
    normalized_chunk_model = str(chunk_model or '').strip()
    return {
        'endpoint_id': endpoint_id,
        'model_id': model_id or normalized_chunk_model,
        'deployment': deployment or normalized_chunk_model,
    }


def _load_tabular_generation_plan_sample_rows(run, input_batches):
    batch_count = _safe_int((run or {}).get('batch_count'), minimum=0)
    if batch_count <= 0:
        raise ValueError('Planner cannot sample a run without input batches')

    sample_rows = []
    batch_numbers = [1]
    if batch_count > 1:
        batch_numbers.append(batch_count)
    for batch_number in batch_numbers:
        batch_rows = _load_input_batch_rows(
            run,
            input_batches,
            (run or {}).get('user_id'),
            (run or {}).get('id'),
            batch_number,
            batch_count,
        )
        remaining_rows = TABULAR_GENERATION_PLAN_MAX_SAMPLE_ROWS - len(sample_rows)
        if remaining_rows <= 0:
            break
        sample_rows.extend(batch_rows[:remaining_rows])
    return sample_rows


def _build_tabular_generation_plan_prompt(run, input_contract):
    user_question = str((run or {}).get('user_question') or '').strip()
    if not user_question:
        raise ValueError('Planner user instructions are empty')
    if len(user_question) > TABULAR_GENERATION_PLAN_MAX_QUESTION_CHARS:
        raise ValueError('Planner user instructions exceed the bounded planning limit')

    planner_input = {
        'columns': input_contract.get('columns') or [],
        'sample_shapes': input_contract.get('sample_shapes') or [],
    }
    return (
        'Design the stable output schema for a row-by-row tabular generation run.\n\n'
        f'User instructions:\n{user_question}\n\n'
        f"Requested output format: {str((run or {}).get('output_format') or '').strip().lower()}\n"
        f"Source row count: {_safe_int((run or {}).get('row_count'), minimum=0)}\n"
        f'Bounded input schema and redacted value shapes:\n{_dump_generated_output_json(planner_input)}\n\n'
        'Return ONLY one JSON object with output_fields, transformation_spec, and optional output_verbosity. '
        'output_fields must be a non-empty array in exact output order. Each field object must contain '
        'name, description, type, nullable, and source. source must be "server" only when the field is '
        'fully represented by a deterministic transformation expression; otherwise source must be "llm". '
        'Supported types are '
        'string, integer, number, boolean, object, and array. Do not include source_row_number, '
        'source_row_identity, or any __simplechat fields; the server adds source metadata. '
        'transformation_spec must use version tabular-transform-v1 and contain exactly one field descriptor '
        'for every output field. Deterministic expressions may use only copy, case, coalesce, comparisons, '
        'boolean all/any/not, membership, null checks, and bounded arithmetic. Preserve ordered condition '
        'precedence and explicit inclusive or exclusive boundaries. Mark genuinely interpretive fields semantic. '
        'Preserve every explicit output field requested by the user. Do not answer any source row, '
        'copy sample content, include markdown, or add other top-level properties.'
    )


def _build_tabular_generation_plan_review_prompt(run, input_contract, plan):
    user_question = str((run or {}).get('user_question') or '').strip()
    if not user_question or len(user_question) > TABULAR_GENERATION_PLAN_MAX_QUESTION_CHARS:
        raise ValueError('Reviewer user instructions are empty or exceed the bounded planning limit')
    review_contract = {
        'columns': input_contract.get('columns') or [],
        'output_fields': _get_tabular_generation_plan_public_fields(plan),
        'transformation_spec': (plan or {}).get('transformation_spec') or {},
    }
    return (
        'Review this tabular generation plan against the user instructions.\n\n'
        f'User instructions:\n{user_question}\n\n'
        f'Normalized plan and source schema:\n{_dump_generated_output_json(review_contract)}\n\n'
        'Return ONLY one JSON object with status, represented_fields, and reason_codes. '
        'status must be passed or failed. represented_fields must list every requested public output field '
        'exactly once in output order. Use reason codes only from: boundary_ambiguous, field_missing, '
        'precedence_mismatch, rule_missing, unknown_source_field, unrequested_inference, unsupported_rule. '
        'Fail when a requested field or rule is absent, precedence or date boundaries changed, a source field '
        'is unknown, or the plan added an unrequested inference. Verify every deterministic field uses only '
        'the supported expression graph and valid source or prior deterministic field references. Verify fields '
        'marked semantic genuinely require interpretation rather than a direct copy or representable rule. '
        'Do not answer rows or include explanations.'
    )


async def _generate_tabular_generation_plan_review(
    chat_service,
    run,
    input_contract,
    plan,
    reviewer_model,
    timeout_seconds,
):
    review_prompt = _build_tabular_generation_plan_review_prompt(run, input_contract, plan)
    chat_history = SKChatHistory()
    chat_history.add_system_message(
        'You independently verify bounded tabular transformation plans. Return only the requested JSON review.'
    )
    chat_history.add_user_message(review_prompt)
    execution_settings = AzureChatPromptExecutionSettings(
        service_id='tabular-generated-output-plan-review'
    )
    review_started_at = time.monotonic()
    result = await asyncio.wait_for(
        chat_service.get_chat_message_contents(chat_history, execution_settings),
        timeout=timeout_seconds,
    )
    review_latency_seconds = time.monotonic() - review_started_at
    raw_response_content = result[0].content if result and result[0].content else ''
    review_payload = _parse_generated_json_object(raw_response_content)
    reviewed_plan = _finalize_tabular_generation_plan_review(
        plan,
        review_payload,
        reviewer_model,
    )
    usage = _extract_tabular_response_usage(result)
    return reviewed_plan, {
        'latency_seconds': round(review_latency_seconds, 3),
        'input_char_count': len(review_prompt),
        'response_char_count': len(raw_response_content),
        'input_token_count': usage.get('input_token_count'),
        'output_token_count': usage.get('output_token_count'),
        'total_token_count': usage.get('total_token_count'),
    }


async def _generate_tabular_generation_plan(
    chat_service,
    run,
    input_contract,
    planner_model,
    timeout_seconds,
):
    planner_prompt = _build_tabular_generation_plan_prompt(run, input_contract)
    bounded_timeout_seconds = min(
        max(_safe_float(timeout_seconds, default=120), 30),
        120,
    )
    last_error = None
    last_reason = 'provider_failure'
    total_started_at = time.monotonic()
    for attempt_number in range(1, TABULAR_GENERATION_PLAN_DEFAULT_RETRY_ATTEMPTS + 1):
        chat_history = SKChatHistory()
        chat_history.add_system_message(
            'You plan stable tabular output schemas. Return only the requested compact JSON plan. '
            'Never answer rows or reproduce source values.'
        )
        if attempt_number > 1:
            chat_history.add_system_message(
                'The previous response was invalid. Return exactly the requested JSON shape with all '
                'explicitly requested output fields and no extra properties.'
            )
        chat_history.add_user_message(planner_prompt)
        execution_settings = AzureChatPromptExecutionSettings(
            service_id='tabular-generated-output-background'
        )
        try:
            attempt_started_at = time.monotonic()
            result = await asyncio.wait_for(
                chat_service.get_chat_message_contents(chat_history, execution_settings),
                timeout=bounded_timeout_seconds,
            )
            model_latency_seconds = time.monotonic() - attempt_started_at
            raw_response_content = result[0].content if result and result[0].content else ''
            planner_payload = _parse_generated_json_object(raw_response_content)
            plan = _build_tabular_generation_plan(
                run,
                planner_payload,
                input_contract,
                planner_model,
            )
            plan, review_metrics = await _generate_tabular_generation_plan_review(
                chat_service,
                run,
                input_contract,
                plan,
                planner_model,
                bounded_timeout_seconds,
            )
            usage = _extract_tabular_response_usage(result)
            metrics = {
                'attempt_count': attempt_number,
                'latency_seconds': round(time.monotonic() - total_started_at, 3),
                'model_latency_seconds': round(model_latency_seconds, 3),
                'input_char_count': len(planner_prompt),
                'response_char_count': len(raw_response_content),
                'input_token_count': usage.get('input_token_count'),
                'output_token_count': usage.get('output_token_count'),
                'total_token_count': usage.get('total_token_count'),
                'review_latency_seconds': review_metrics.get('latency_seconds'),
                'review_input_char_count': review_metrics.get('input_char_count'),
                'review_response_char_count': review_metrics.get('response_char_count'),
                'review_input_token_count': review_metrics.get('input_token_count'),
                'review_output_token_count': review_metrics.get('output_token_count'),
                'review_total_token_count': review_metrics.get('total_token_count'),
            }
            return plan, metrics
        except asyncio.TimeoutError as exc:
            last_error = exc
            last_reason = 'timeout'
        except ValueError as exc:
            last_error = exc
            last_reason = 'invalid_response'
        except Exception as exc:
            last_error = exc
            last_reason = 'provider_failure'

        log_event(
            '[TABULAR_GENERATION_PLAN] Planner attempt failed',
            {
                'run_id': (run or {}).get('id'),
                'attempt_number': attempt_number,
                'failure_reason': last_reason,
                'exception_type': type(last_error).__name__ if last_error else None,
            },
            debug_only=True,
        )

    raise TabularGenerationPlanError(last_reason) from last_error


def _apply_active_tabular_generation_plan(run, plan):
    planned_output_schema = _get_tabular_generation_plan_output_schema(plan)
    current_output_schema = list((run or {}).get('output_schema') or [])
    if current_output_schema and current_output_schema != planned_output_schema:
        raise ValueError('Active generation plan schema does not match the persisted run schema')
    run['output_schema'] = planned_output_schema
    run['lineage_schema'] = _get_tabular_run_lineage_schema(run)
    run['public_output_schema'] = [
        str(output_field.get('name') or '').strip()
        for output_field in _get_tabular_generation_plan_public_fields(plan)
    ]
    run['internal_checkpoint_schema'] = planned_output_schema
    run['transformation_spec'] = dict((plan or {}).get('transformation_spec') or {})
    planner_metadata = (
        (run or {}).get('tabular_planner_metadata')
        if isinstance((run or {}).get('tabular_planner_metadata'), dict)
        else {}
    )
    deliverable_contract = (
        planner_metadata.get('deliverable_contract')
        if isinstance(planner_metadata.get('deliverable_contract'), dict)
        else {}
    )
    current_plan = _safe_int((plan or {}).get('version')) == TABULAR_GENERATION_PLAN_VERSION
    if current_plan and not deliverable_contract:
        raise ValueError('Active generation plan v2 requires an initialized deliverable contract')
    if deliverable_contract and current_plan:
        transformation_spec = dict(run.get('transformation_spec') or {})
        mode_counts = dict(transformation_spec.get('field_mode_counts') or {})
        deterministic_count = _safe_int(mode_counts.get('deterministic'), minimum=0)
        semantic_count = _safe_int(mode_counts.get('semantic'), minimum=0)
        hybrid_count = _safe_int(mode_counts.get('hybrid'), minimum=0)
        if deterministic_count and not semantic_count and not hybrid_count:
            transformation_mode = 'deterministic'
        elif deterministic_count or hybrid_count:
            transformation_mode = 'hybrid'
        else:
            transformation_mode = 'semantic'
        deliverable_contract.update({
            'public_output_schema': list(run.get('public_output_schema') or []),
            'internal_checkpoint_schema': list(planned_output_schema),
            'lineage_schema': _get_tabular_run_lineage_schema(run),
            'transformation_mode': transformation_mode,
            'transformation_spec': transformation_spec,
            'validation_profile': 'exact_rows_schema_and_rules',
        })
        planner_metadata['deliverable_contract'] = deliverable_contract
        run['tabular_planner_metadata'] = planner_metadata


def _recover_tabular_generation_plan(run, input_contract, plan_blob_path, plan_mode):
    plan = _download_json_blob(plan_blob_path)
    _validate_tabular_generation_plan(
        plan,
        run,
        input_schema_hash=input_contract.get('input_schema_hash'),
    )
    persisted_plan_hash = str((run or {}).get('plan_hash') or '').strip()
    if persisted_plan_hash and persisted_plan_hash != plan.get('plan_hash'):
        raise ValueError('Stored generation plan hash does not match the run record')
    if plan_mode == 'active':
        _apply_active_tabular_generation_plan(run, plan)

    run.update({
        'plan_blob_path': plan_blob_path,
        'plan_hash': plan.get('plan_hash'),
        'plan_mode': plan_mode,
        'plan_status': 'ready',
        'plan_failure_reason': None,
        'planner_model': plan.get('model'),
        'planner_completed_at': plan.get('created_at'),
        'updated_at': _now_iso(),
        'last_heartbeat_at': _now_iso(),
    })
    return _replace_claimed_run(run), plan


def _mark_tabular_generation_plan_fallback(run, reason, attempt_count=0, latency_seconds=None):
    now = _now_iso()
    run.update({
        'plan_status': 'fallback',
        'plan_failure_reason': str(reason or 'provider_failure'),
        'planner_attempt_count': _safe_int(attempt_count, minimum=0),
        'planner_latency_seconds': latency_seconds,
        'planner_completed_at': now,
        'updated_at': now,
        'last_heartbeat_at': now,
    })
    persisted_run = _replace_claimed_run(run)
    log_event(
        '[TABULAR_GENERATION_PLAN] Planner fell back to LLM schema discovery',
        {
            'run_id': persisted_run.get('id'),
            'plan_mode': persisted_run.get('plan_mode'),
            'failure_reason': persisted_run.get('plan_failure_reason'),
            'attempt_count': persisted_run.get('planner_attempt_count'),
        },
        level=logging.WARNING,
    )
    return persisted_run


def _fail_active_tabular_generation_plan(run, reason, attempt_count=0, latency_seconds=None):
    now = _now_iso()
    run.update({
        'plan_status': 'failed',
        'plan_failure_reason': str(reason or 'provider_failure'),
        'planner_attempt_count': _safe_int(attempt_count, minimum=0),
        'planner_latency_seconds': latency_seconds,
        'planner_completed_at': now,
        'updated_at': now,
        'last_heartbeat_at': now,
        'last_message': 'Reviewed generation planning failed; required output was not generated',
    })
    persisted_run = _replace_claimed_run(run)
    raise TabularGenerationPlanError(
        str(reason or 'provider_failure'),
        failed_run=persisted_run,
    )


def _get_tabular_semantic_validation_options(run):
    rollout_settings = _get_tabular_generation_rollout_settings_for_run(run, {})
    return {
        'mode': str(rollout_settings.get('tabular_semantic_validation_mode') or 'off').strip().lower(),
        'max_repair_attempts': _safe_int(
            rollout_settings.get('tabular_semantic_repair_max_attempts'),
            default=TABULAR_SEMANTIC_DEFAULT_REPAIR_ATTEMPTS,
            minimum=0,
            maximum=5,
        ),
        'max_repair_rows': _safe_int(
            rollout_settings.get('tabular_semantic_repair_max_rows'),
            default=TABULAR_SEMANTIC_DEFAULT_MAX_REPAIR_ROWS,
            minimum=1,
            maximum=500,
        ),
    }


def _get_tabular_semantic_checkpoint_contract_hash(run):
    plan_hash = str((run or {}).get('plan_hash') or '').strip()
    if plan_hash:
        return plan_hash
    planner_metadata = (
        (run or {}).get('tabular_planner_metadata')
        if isinstance((run or {}).get('tabular_planner_metadata'), dict)
        else {}
    )
    deliverable_contract = (
        planner_metadata.get('deliverable_contract')
        if isinstance(planner_metadata.get('deliverable_contract'), dict)
        else {}
    )
    transformation_spec = (run or {}).get('transformation_spec') or deliverable_contract.get('transformation_spec')
    if not isinstance(transformation_spec, dict) or not transformation_spec:
        return ''
    fingerprint_payload = {
        'transformation_spec': transformation_spec,
        'public_output_schema': list(
            (run or {}).get('public_output_schema')
            or deliverable_contract.get('public_output_schema')
            or []
        ),
        'request_fingerprint': str(deliverable_contract.get('request_fingerprint') or '').strip(),
    }
    return hashlib.sha256(
        json.dumps(
            fingerprint_payload,
            ensure_ascii=False,
            separators=(',', ':'),
            sort_keys=True,
        ).encode('utf-8')
    ).hexdigest()


def _build_tabular_semantic_checkpoint_context(run, batch_number):
    return {
        'user_id': str((run or {}).get('user_id') or '').strip(),
        'conversation_id': str((run or {}).get('conversation_id') or '').strip(),
        'run_id': str((run or {}).get('id') or '').strip(),
        'batch_number': _safe_int(batch_number, minimum=1),
        'plan_hash': _get_tabular_semantic_checkpoint_contract_hash(run),
    }


def _load_tabular_semantic_candidate_checkpoint(
    checkpoint_context,
    expected_output_schema,
    expected_row_count,
):
    context = checkpoint_context if isinstance(checkpoint_context, dict) else {}
    if not all(context.get(field_name) for field_name in ('user_id', 'conversation_id', 'run_id', 'plan_hash')):
        return None
    blob_path = _semantic_candidate_blob_path(
        context['user_id'],
        context['conversation_id'],
        context['run_id'],
        context['batch_number'],
    )
    if not _blob_exists(blob_path):
        return None
    payload = _download_json_blob(blob_path)
    if not isinstance(payload, dict) or set(payload) != {
        'version',
        'plan_hash',
        'output_schema',
        'rows',
        'validation_counts',
        'repair_attempt_count',
    }:
        raise ValueError('Semantic candidate checkpoint shape is invalid')
    if _safe_int(payload.get('version')) != TABULAR_SEMANTIC_CANDIDATE_CHECKPOINT_VERSION:
        raise ValueError('Semantic candidate checkpoint version is unsupported')
    if str(payload.get('plan_hash') or '').strip() != context['plan_hash']:
        raise ValueError('Semantic candidate checkpoint plan hash does not match')
    output_schema = list(payload.get('output_schema') or [])
    if output_schema != list(expected_output_schema or []):
        raise ValueError('Semantic candidate checkpoint schema does not match')
    rows = payload.get('rows')
    if not isinstance(rows, list) or len(rows) != _safe_int(expected_row_count, minimum=0):
        raise ValueError('Semantic candidate checkpoint row count does not match')
    if any(not isinstance(row, dict) or list(row) != output_schema for row in rows):
        raise ValueError('Semantic candidate checkpoint row schema does not match')
    validation_counts = payload.get('validation_counts')
    if not isinstance(validation_counts, dict):
        raise ValueError('Semantic candidate checkpoint validation counts are invalid')
    return {
        'rows': rows,
        'validation_counts': validation_counts,
        'repair_attempt_count': _safe_int(payload.get('repair_attempt_count'), minimum=0, maximum=5),
        'blob_path': blob_path,
    }


def _persist_tabular_semantic_candidate_checkpoint(
    checkpoint_context,
    output_schema,
    rows,
    validation_counts=None,
    repair_attempt_count=0,
):
    context = checkpoint_context if isinstance(checkpoint_context, dict) else {}
    if not all(context.get(field_name) for field_name in ('user_id', 'conversation_id', 'run_id', 'plan_hash')):
        return None
    normalized_schema = list(output_schema or [])
    normalized_rows = [dict(row) for row in list(rows or [])]
    if any(list(row) != normalized_schema for row in normalized_rows):
        raise ValueError('Semantic candidate checkpoint row schema is invalid')
    blob_path = _semantic_candidate_blob_path(
        context['user_id'],
        context['conversation_id'],
        context['run_id'],
        context['batch_number'],
    )
    _upload_json_blob(
        blob_path,
        {
            'version': TABULAR_SEMANTIC_CANDIDATE_CHECKPOINT_VERSION,
            'plan_hash': context['plan_hash'],
            'output_schema': normalized_schema,
            'rows': normalized_rows,
            'validation_counts': dict(validation_counts or {}),
            'repair_attempt_count': _safe_int(repair_attempt_count, minimum=0, maximum=5),
        },
        metadata={
            'run_id': context['run_id'],
            'conversation_id': context['conversation_id'],
            'batch_number': context['batch_number'],
            'plan_hash': context['plan_hash'],
            'semantic_candidate': 'true',
        },
        overwrite=True,
    )
    return blob_path


def _build_tabular_semantic_field_guidance(generation_plan, transformation_spec):
    descriptions = {
        str(field.get('name') or '').strip(): str(field.get('description') or '').strip()
        for field in _get_tabular_generation_plan_public_fields(generation_plan)
    }
    guidance = []
    for field in list((transformation_spec or {}).get('fields') or []):
        if not isinstance(field, dict) or str(field.get('mode') or '').strip().lower() == 'deterministic':
            continue
        field_name = str(field.get('name') or '').strip()
        guidance.append({
            'name': field_name,
            'description': descriptions.get(field_name, ''),
            'type': str(field.get('type') or 'string').strip().lower(),
            'nullable': bool(field.get('nullable', True)),
            'allowed_values': list(field.get('allowed_values') or []),
        })
    return guidance


def _build_tabular_semantic_verification_prompt(
    user_question,
    verification_request,
    generation_plan,
    transformation_spec,
):
    payload = {
        'objective': str(user_question or '').strip()[:TABULAR_GENERATION_PLAN_MAX_QUESTION_CHARS],
        'fields': _build_tabular_semantic_field_guidance(generation_plan, transformation_spec),
        'rows': verification_request.get('rows') or [],
    }
    serialized_payload = _dump_generated_output_json(payload)
    if len(serialized_payload) > TABULAR_SEMANTIC_MAX_PROMPT_CHARS:
        raise ValueError('Semantic verification prompt exceeds the bounded limit')
    return (
        'Verify every semantic field against the bounded source evidence and objective below. '
        'Return ONLY one JSON object with version and rows. Use version '
        f'{TABULAR_SEMANTIC_VALIDATION_CONTRACT_VERSION}. Each row must preserve row_key and contain '
        'every semantic field exactly once with name, status, reason_code, and evidence_fields. '
        'status must be pass, fail, uncertain, or unsupported. evidence_fields may contain only source '
        'field names present in that row. Do not include reasoning, repaired values, markdown, or extra fields.\n\n'
        f'{serialized_payload}'
    )


def _build_tabular_semantic_repair_prompt(
    user_question,
    verification_request,
    repair_targets,
    attempt_number,
    generation_plan,
    transformation_spec,
):
    target_keys = {
        (str(target.get('row_key') or ''), str(target.get('field_name') or ''))
        for target in list(repair_targets or [])
    }
    target_row_keys = {row_key for row_key, _ in target_keys}
    payload = {
        'objective': str(user_question or '').strip()[:TABULAR_GENERATION_PLAN_MAX_QUESTION_CHARS],
        'attempt': _safe_int(attempt_number, minimum=1, maximum=5),
        'fields': [
            field
            for field in _build_tabular_semantic_field_guidance(generation_plan, transformation_spec)
            if any(field['name'] == field_name for _, field_name in target_keys)
        ],
        'targets': list(repair_targets or []),
        'rows': [
            row
            for row in list(verification_request.get('rows') or [])
            if row.get('row_key') in target_row_keys
        ],
    }
    serialized_payload = _dump_generated_output_json(payload)
    if len(serialized_payload) > TABULAR_SEMANTIC_MAX_PROMPT_CHARS:
        raise ValueError('Semantic repair prompt exceeds the bounded limit')
    return (
        'Repair only the requested semantic row-field targets using the bounded source evidence and objective. '
        'Return ONLY one JSON object with version and rows. Use version '
        f'{TABULAR_SEMANTIC_VALIDATION_CONTRACT_VERSION}. Each row must contain row_key and values, and '
        'values must contain only targeted fields. Preserve declared types and allowed values. Do not return '
        'untargeted fields, reasoning, markdown, or extra rows.\n\n'
        f'{serialized_payload}'
    )


async def _invoke_tabular_semantic_model(chat_service, system_message, prompt, service_id, timeout_seconds):
    chat_history = SKChatHistory()
    chat_history.add_system_message(system_message)
    chat_history.add_user_message(prompt)
    execution_settings = AzureChatPromptExecutionSettings(service_id=service_id)
    result = await asyncio.wait_for(
        chat_service.get_chat_message_contents(chat_history, execution_settings),
        timeout=max(0.001, _safe_float(timeout_seconds, default=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS)),
    )
    raw_response_content = result[0].content if result and result[0].content else ''
    if not raw_response_content:
        raise ValueError('Semantic validation model returned an empty response')
    return _parse_generated_json_object(raw_response_content)


async def _verify_and_repair_tabular_batch_entries(
    chat_service,
    user_question,
    source_rows,
    output_rows,
    transformation_spec,
    generation_plan,
    semantic_validation_options,
    timeout_seconds,
    semantic_checkpoint_context=None,
):
    options = semantic_validation_options or {}
    mode = str(options.get('mode') or 'off').strip().lower()
    public_source_rows = [
        {
            str(field_name): field_value
            for field_name, field_value in source_row.items()
            if not is_analysis_internal_lineage_field(field_name)
        }
        for source_row in list(source_rows or [])
    ]

    async def invoke_verifier(verification_request):
        return await _invoke_tabular_semantic_model(
            chat_service,
            'You are an independent structured-data field verifier. Return only the requested JSON contract.',
            _build_tabular_semantic_verification_prompt(
                user_question,
                verification_request,
                generation_plan,
                transformation_spec,
            ),
            'tabular-generated-output-semantic-verifier',
            timeout_seconds,
        )

    async def invoke_repair(verification_request, repair_targets, attempt_number):
        return await _invoke_tabular_semantic_model(
            chat_service,
            'You repair only explicitly failed structured-data fields. Return only the requested JSON contract.',
            _build_tabular_semantic_repair_prompt(
                user_question,
                verification_request,
                repair_targets,
                attempt_number,
                generation_plan,
                transformation_spec,
            ),
            'tabular-generated-output-semantic-repair',
            timeout_seconds,
        )

    async def checkpoint_candidate(rows, validation_counts, attempt_number):
        if not rows:
            return
        await asyncio.to_thread(
            _persist_tabular_semantic_candidate_checkpoint,
            semantic_checkpoint_context,
            list(rows[0]),
            rows,
            validation_counts,
            attempt_number,
        )

    return await verify_and_repair_semantic_rows(
        public_source_rows,
        output_rows,
        transformation_spec,
        mode,
        invoke_verifier,
        invoke_repair,
        max_repair_attempts=options.get('max_repair_attempts'),
        max_repair_rows=options.get('max_repair_rows'),
        checkpoint_candidate=checkpoint_candidate,
    )


def _ensure_tabular_generation_plan(
    run,
    chat_service,
    input_batches,
    settings,
    batch_timeout_seconds,
):
    plan_mode = _get_tabular_generation_plan_mode(run)
    task_type = _normalize_tabular_run_task_type((run or {}).get('task_type'))
    if (
        task_type not in {TABULAR_RUN_TASK_STRUCTURED_EXPORT, TABULAR_RUN_TASK_COMBINED}
        or (run or {}).get('passthrough_input_rows')
        or (
            bool(_get_tabular_run_transformation_spec(run))
            and not ((run or {}).get('plan_blob_path') or (run or {}).get('plan_hash'))
        )
        or chat_service is None
    ):
        if (run or {}).get('plan_status') not in {'ready', 'fallback', 'not_applicable'}:
            run.update({
                'plan_mode': 'off',
                'plan_status': 'not_applicable',
                'updated_at': _now_iso(),
            })
            return _replace_claimed_run(run)
        return run
    if plan_mode == 'off' and not ((run or {}).get('plan_blob_path') or (run or {}).get('plan_hash')):
        if (run or {}).get('plan_status') not in {'disabled', 'fallback'}:
            run.update({
                'plan_mode': 'off',
                'plan_status': 'disabled',
                'updated_at': _now_iso(),
            })
            return _replace_claimed_run(run)
        return run
    if plan_mode == 'shadow' and not ((run or {}).get('plan_blob_path') or (run or {}).get('plan_hash')):
        if (run or {}).get('plan_status') != 'deferred':
            now = _now_iso()
            run.update({
                'plan_mode': 'shadow',
                'plan_status': 'deferred',
                'plan_failure_reason': 'deferred_off_critical_path',
                'planner_attempt_count': 0,
                'planner_latency_seconds': 0,
                'planner_model_latency_seconds': 0,
                'planner_started_at': None,
                'planner_completed_at': None,
                'updated_at': now,
                'last_heartbeat_at': now,
                'last_message': 'Generating the initial schema checkpoint',
            })
            return _replace_claimed_run(run)
        return run

    sample_rows = _load_tabular_generation_plan_sample_rows(run, input_batches)
    input_contract = _build_tabular_generation_plan_input_contract(sample_rows)
    stored_plan_blob_path = str((run or {}).get('plan_blob_path') or '').strip()
    current_plan_blob_path = _tabular_generation_plan_blob_path(
        (run or {}).get('user_id'),
        (run or {}).get('conversation_id'),
        (run or {}).get('id'),
    )
    legacy_plan_blob_paths = {
        _tabular_generation_plan_blob_path(
            (run or {}).get('user_id'),
            (run or {}).get('conversation_id'),
            (run or {}).get('id'),
            plan_version=legacy_version,
        )
        for legacy_version in TABULAR_GENERATION_PLAN_LEGACY_VERSIONS
    }
    if stored_plan_blob_path and stored_plan_blob_path not in {
        current_plan_blob_path,
        *legacy_plan_blob_paths,
    }:
        raise ValueError('Stored generation plan path does not match the run identity')
    plan_blob_path = stored_plan_blob_path or current_plan_blob_path
    if _blob_exists(plan_blob_path):
        recovered_run, _ = _recover_tabular_generation_plan(
            run,
            input_contract,
            plan_blob_path,
            plan_mode,
        )
        return recovered_run
    if stored_plan_blob_path or (run or {}).get('plan_hash'):
        raise ValueError('Stored generation plan blob is missing')
    if (run or {}).get('plan_status') == 'fallback':
        return run
    if (run or {}).get('plan_status') == 'planning':
        if plan_mode == 'active':
            return _fail_active_tabular_generation_plan(run, 'interrupted_before_persistence')
        return _mark_tabular_generation_plan_fallback(run, 'interrupted_before_persistence')

    planner_model = _resolve_tabular_generation_planner_model(run, settings)
    now = _now_iso()
    run.update({
        'plan_mode': plan_mode,
        'plan_status': 'planning',
        'plan_failure_reason': None,
        'planner_model': planner_model,
        'planner_started_at': now,
        'updated_at': now,
        'last_heartbeat_at': now,
    })
    run = _replace_claimed_run(run)
    try:
        plan, metrics = asyncio.run(_generate_tabular_generation_plan(
            chat_service,
            run,
            input_contract,
            planner_model,
            batch_timeout_seconds,
        ))
    except TabularGenerationPlanError as exc:
        if plan_mode == 'active':
            return _fail_active_tabular_generation_plan(
                run,
                exc.reason,
                attempt_count=TABULAR_GENERATION_PLAN_DEFAULT_RETRY_ATTEMPTS,
            )
        return _mark_tabular_generation_plan_fallback(
            run,
            exc.reason,
            attempt_count=TABULAR_GENERATION_PLAN_DEFAULT_RETRY_ATTEMPTS,
        )
    except ValueError:
        if plan_mode == 'active':
            return _fail_active_tabular_generation_plan(run, 'invalid_input')
        return _mark_tabular_generation_plan_fallback(run, 'invalid_input')

    try:
        _upload_json_blob(
            plan_blob_path,
            plan,
            metadata={
                'run_id': run.get('id'),
                'conversation_id': run.get('conversation_id'),
                'generation_plan': 'true',
                'plan_hash': plan.get('plan_hash'),
                'source_etag': str((plan.get('source') or {}).get('blob_etag') or '').strip('"'),
                'contract_version': TABULAR_GENERATION_PLAN_VERSION,
            },
            overwrite=False,
        )
    except ResourceExistsError:
        recovered_run, _ = _recover_tabular_generation_plan(
            run,
            input_contract,
            plan_blob_path,
            plan_mode,
        )
        return recovered_run

    if plan_mode == 'active':
        _apply_active_tabular_generation_plan(run, plan)
    run.update({
        'plan_blob_path': plan_blob_path,
        'plan_hash': plan.get('plan_hash'),
        'plan_status': 'ready',
        'plan_failure_reason': None,
        'planner_attempt_count': metrics.get('attempt_count'),
        'planner_latency_seconds': metrics.get('latency_seconds'),
        'planner_model_latency_seconds': metrics.get('model_latency_seconds'),
        'planner_review_latency_seconds': metrics.get('review_latency_seconds'),
        'planner_input_char_count': metrics.get('input_char_count'),
        'planner_response_char_count': metrics.get('response_char_count'),
        'planner_input_token_count': metrics.get('input_token_count'),
        'planner_output_token_count': metrics.get('output_token_count'),
        'planner_total_token_count': metrics.get('total_token_count'),
        'planner_review_input_char_count': metrics.get('review_input_char_count'),
        'planner_review_response_char_count': metrics.get('review_response_char_count'),
        'planner_review_input_token_count': metrics.get('review_input_token_count'),
        'planner_review_output_token_count': metrics.get('review_output_token_count'),
        'planner_review_total_token_count': metrics.get('review_total_token_count'),
        'planner_completed_at': plan.get('created_at'),
        'updated_at': _now_iso(),
        'last_heartbeat_at': _now_iso(),
    })
    persisted_run = _replace_claimed_run(run)
    log_event(
        '[TABULAR_GENERATION_PLAN] Immutable generation plan ready',
        {
            'run_id': persisted_run.get('id'),
            'plan_mode': plan_mode,
            'plan_hash': persisted_run.get('plan_hash'),
            'planner_attempt_count': persisted_run.get('planner_attempt_count'),
            'planner_latency_seconds': persisted_run.get('planner_latency_seconds'),
            'planner_input_char_count': persisted_run.get('planner_input_char_count'),
            'planner_response_char_count': persisted_run.get('planner_response_char_count'),
            'planner_input_token_count': persisted_run.get('planner_input_token_count'),
            'planner_output_token_count': persisted_run.get('planner_output_token_count'),
            'planner_total_token_count': persisted_run.get('planner_total_token_count'),
            'planner_review_latency_seconds': persisted_run.get('planner_review_latency_seconds'),
            'planner_review_input_token_count': persisted_run.get('planner_review_input_token_count'),
            'planner_review_output_token_count': persisted_run.get('planner_review_output_token_count'),
            'planner_review_total_token_count': persisted_run.get('planner_review_total_token_count'),
        },
        level=logging.INFO,
    )
    return persisted_run


async def _generate_batch_entries(
    chat_service,
    user_question,
    batch_rows,
    batch_index,
    total_batches,
    source_file_name,
    selected_sheet,
    retry_attempts,
    run_id,
    expected_output_schema=None,
    batch_timeout_seconds=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
    response_protocol=TABULAR_RESPONSE_PROTOCOL_OBJECT_V1,
    generation_plan=None,
    transformation_spec=None,
    semantic_validation_options=None,
    semantic_checkpoint_context=None,
):
    batch_number = batch_index + 1
    normalized_response_protocol = str(response_protocol or TABULAR_RESPONSE_PROTOCOL_OBJECT_V1).strip()
    compact_protocol = _is_compact_row_array_protocol(normalized_response_protocol)
    model_expected_output_schema = _build_model_expected_output_schema(
        expected_output_schema,
        transformation_spec=transformation_spec,
    )
    semantic_mode = str((semantic_validation_options or {}).get('mode') or 'off').strip().lower()
    candidate_checkpoint = None
    if transformation_spec and semantic_mode in {'shadow', 'active'} and expected_output_schema:
        candidate_checkpoint = _load_tabular_semantic_candidate_checkpoint(
            semantic_checkpoint_context,
            expected_output_schema,
            len(batch_rows),
        )
    if candidate_checkpoint:
        resumed_entries = list(candidate_checkpoint['rows'])
        (
            resumed_entries,
            semantic_validation_counts,
            semantic_validation_attempts,
        ) = await _verify_and_repair_tabular_batch_entries(
            chat_service,
            user_question,
            batch_rows,
            resumed_entries,
            transformation_spec,
            generation_plan,
            semantic_validation_options,
            batch_timeout_seconds,
            semantic_checkpoint_context=semantic_checkpoint_context,
        )
        return resumed_entries, 0, list(expected_output_schema), {
            'input_char_count': 0,
            'response_char_count': 0,
            'model_latency_seconds': 0,
            'validation_seconds': None,
            'input_token_count': 0,
            'output_token_count': 0,
            'total_token_count': 0,
            'semantic_validation_counts': semantic_validation_counts,
            'semantic_validation_attempts': semantic_validation_attempts,
            'semantic_candidate_reused': True,
        }
    batch_prompt = _build_batch_prompt(
        user_question,
        batch_rows,
        batch_index,
        total_batches,
        source_file_name,
        selected_sheet=selected_sheet,
        output_schema=model_expected_output_schema,
        response_protocol=normalized_response_protocol,
        generation_plan=generation_plan,
    )

    parsed_entries = None
    raw_response_content = ''
    mismatch_count = 0
    last_validation_error = None
    last_attempt_metrics = {
        'input_char_count': len(batch_prompt),
        'response_char_count': 0,
        'model_latency_seconds': None,
        'validation_seconds': None,
        'input_token_count': None,
        'output_token_count': None,
        'total_token_count': None,
    }
    timeout_seconds = max(
        _safe_float(
            batch_timeout_seconds,
            default=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
        ),
        0.001,
    )
    for attempt_number in range(1, retry_attempts + 1):
        chat_history = SKChatHistory()
        if compact_protocol:
            chat_history.add_system_message(
                'You transform tabular input rows into compact positional output. '
                'Return only one valid JSON object with p and rows. '
                'Never repeat field names, source tokens, markdown, explanation text, or omit rows.'
            )
        else:
            chat_history.add_system_message(
                'You transform tabular input rows into deterministic structured output. '
                'Return only a valid JSON array with one object per input row. '
                'Never add markdown, explanation text, or omit rows.'
            )
        if attempt_number > 1:
            if compact_protocol:
                chat_history.add_system_message(
                    f'The previous attempt did not return the required {len(batch_rows)} compact row array(s). '
                    'Retry now with the same p value and every expected row key exactly once.'
                )
            else:
                chat_history.add_system_message(
                    f'The previous attempt did not return the required {len(batch_rows)} JSON object(s). '
                    'Retry now and preserve the input row count exactly.'
                )
        chat_history.add_user_message(batch_prompt)

        execution_settings = AzureChatPromptExecutionSettings(service_id='tabular-generated-output-background')
        try:
            model_started_at = time.monotonic()
            result = await asyncio.wait_for(
                chat_service.get_chat_message_contents(chat_history, execution_settings),
                timeout=timeout_seconds,
            )
            model_latency_seconds = time.monotonic() - model_started_at
        except asyncio.TimeoutError as exc:
            raise TimeoutError(
                f'Background structured export batch {batch_number}/{total_batches} '
                f'timed out after {timeout_seconds:g} seconds.'
            ) from exc
        raw_response_content = result[0].content if result and result[0].content else ''
        usage = _extract_tabular_response_usage(result)
        validation_started_at = time.monotonic()
        try:
            if compact_protocol and raw_response_content:
                parsed_entries = _parse_compact_row_array_entries(
                    raw_response_content,
                    batch_rows,
                    generation_plan,
                )
            else:
                parsed_entries = _parse_generated_json_entries(raw_response_content) if raw_response_content else None
        except ValueError as exc:
            parsed_entries = None
            last_validation_error = str(exc)
        parsed_entry_count = len(parsed_entries) if parsed_entries is not None else 0
        last_attempt_metrics = {
            'input_char_count': len(batch_prompt),
            'response_char_count': len(raw_response_content),
            'model_latency_seconds': round(model_latency_seconds, 3),
            'validation_seconds': None,
            'input_token_count': usage.get('input_token_count'),
            'output_token_count': usage.get('output_token_count'),
            'total_token_count': usage.get('total_token_count'),
        }
        if parsed_entries is not None and parsed_entry_count == len(batch_rows):
            try:
                normalized_entries, output_schema = _normalize_model_generated_batch_entries(
                    batch_rows,
                    parsed_entries,
                    expected_output_schema=model_expected_output_schema,
                    allow_source_token_recovery=not compact_protocol,
                    run_id=run_id,
                    batch_number=batch_number,
                )
                normalized_entries, output_schema = _merge_deterministic_transformation_entries(
                    batch_rows,
                    normalized_entries,
                    expected_output_schema or output_schema,
                    transformation_spec=transformation_spec,
                )
                _validate_exhaustive_row_analysis_entries(normalized_entries, output_schema)
                semantic_validation_counts = {}
                semantic_validation_attempts = []
                if transformation_spec:
                    if semantic_mode in {'shadow', 'active'}:
                        await asyncio.to_thread(
                            _persist_tabular_semantic_candidate_checkpoint,
                            semantic_checkpoint_context,
                            output_schema,
                            normalized_entries,
                            {},
                            0,
                        )
                    (
                        normalized_entries,
                        semantic_validation_counts,
                        semantic_validation_attempts,
                    ) = await _verify_and_repair_tabular_batch_entries(
                        chat_service,
                        user_question,
                        batch_rows,
                        normalized_entries,
                        transformation_spec,
                        generation_plan,
                        semantic_validation_options,
                        timeout_seconds,
                        semantic_checkpoint_context=semantic_checkpoint_context,
                    )
                last_attempt_metrics['validation_seconds'] = round(
                    time.monotonic() - validation_started_at,
                    3,
                )
                last_attempt_metrics['semantic_validation_counts'] = semantic_validation_counts
                last_attempt_metrics['semantic_validation_attempts'] = semantic_validation_attempts
                return normalized_entries, mismatch_count, output_schema, last_attempt_metrics
            except ValueError as exc:
                last_validation_error = str(exc)
        last_attempt_metrics['validation_seconds'] = round(time.monotonic() - validation_started_at, 3)

        mismatch_count += 1
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Background export batch attempt mismatch',
            {
                'event_name': 'batch_validated',
                'run_id': run_id,
                'batch_number': batch_number,
                'batch_count': total_batches,
                'attempt_number': attempt_number,
                'expected_row_count': len(batch_rows),
                'parsed_row_count': parsed_entry_count,
                'validation_error': last_validation_error,
                'response_char_count': len(raw_response_content),
                'model_latency_seconds': last_attempt_metrics.get('model_latency_seconds'),
                'validation_seconds': last_attempt_metrics.get('validation_seconds'),
                'input_token_count': last_attempt_metrics.get('input_token_count'),
                'output_token_count': last_attempt_metrics.get('output_token_count'),
                'total_token_count': last_attempt_metrics.get('total_token_count'),
                'response_protocol_version': normalized_response_protocol,
            },
            debug_only=True,
        )

    failure_detail = last_validation_error or (
        f'returned {len(parsed_entries) if parsed_entries is not None else 0} object(s) '
        f'for {len(batch_rows)} input row(s)'
    )
    raise ValueError(
        f'Background structured export batch {batch_number}/{total_batches} failed validation: {failure_detail}.'
    )


async def _generate_batch_entries_for_window(
    semaphore,
    chat_service,
    user_question,
    batch_request,
    total_batches,
    source_file_name,
    selected_sheet,
    retry_attempts,
    run_id,
    expected_output_schema,
    batch_timeout_seconds,
    response_protocol,
    generation_plan,
    transformation_spec,
    semantic_validation_options,
    semantic_checkpoint_context,
):
    queued_at = time.monotonic()
    async with semaphore:
        queue_wait_seconds = time.monotonic() - queued_at
        batch_started_at = time.monotonic()
        batch_entries, mismatch_count, output_schema, attempt_metrics = await _generate_batch_entries(
            chat_service,
            user_question,
            batch_request['rows'],
            batch_request['batch_number'] - 1,
            total_batches,
            source_file_name,
            selected_sheet,
            retry_attempts,
            run_id,
            expected_output_schema=expected_output_schema,
            batch_timeout_seconds=batch_timeout_seconds,
            response_protocol=response_protocol,
            generation_plan=generation_plan,
            transformation_spec=transformation_spec,
            semantic_validation_options=semantic_validation_options,
            semantic_checkpoint_context=semantic_checkpoint_context,
        )
        elapsed_seconds = time.monotonic() - batch_started_at
        semantic_validation_counts = dict(attempt_metrics.get('semantic_validation_counts') or {})
        semantic_validation_attempts = list(attempt_metrics.get('semantic_validation_attempts') or [])[:5]
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Background export batch model completed',
            {
                'event_name': 'batch_model_completed',
                'run_id': run_id,
                'batch_number': batch_request['batch_number'],
                'batch_count': total_batches,
                'row_count': len(batch_entries),
                'queue_wait_seconds': round(queue_wait_seconds, 3),
                'elapsed_seconds': round(elapsed_seconds, 3),
                'model_latency_seconds': attempt_metrics.get('model_latency_seconds'),
                'validation_seconds': attempt_metrics.get('validation_seconds'),
                'input_char_count': attempt_metrics.get('input_char_count'),
                'response_char_count': attempt_metrics.get('response_char_count'),
                'input_token_count': attempt_metrics.get('input_token_count'),
                'output_token_count': attempt_metrics.get('output_token_count'),
                'total_token_count': attempt_metrics.get('total_token_count'),
                'mismatch_count': mismatch_count,
                'semantic_pass_count': _safe_int(semantic_validation_counts.get('pass_count')),
                'semantic_fail_count': _safe_int(semantic_validation_counts.get('fail_count')),
                'semantic_uncertain_count': _safe_int(semantic_validation_counts.get('uncertain_count')),
                'semantic_unsupported_count': _safe_int(semantic_validation_counts.get('unsupported_count')),
                'semantic_repair_target_count': _safe_int(semantic_validation_counts.get('repair_target_count')),
                'semantic_repair_attempt_count': _safe_int(semantic_validation_counts.get('repair_attempt_count')),
            },
            debug_only=True,
        )
        batch_summary = _build_generated_batch_summary(batch_entries)
        if semantic_validation_counts:
            batch_summary['semantic_validation'] = {
                'final': semantic_validation_counts,
                'attempts': semantic_validation_attempts,
            }
        return {
            'batch_number': batch_request['batch_number'],
            'batch_entries': batch_entries,
            'batch_summary': batch_summary,
            'batch_row_count': len(batch_entries),
            'elapsed_seconds': elapsed_seconds,
            'queue_wait_seconds': queue_wait_seconds,
            'model_latency_seconds': attempt_metrics.get('model_latency_seconds'),
            'validation_seconds': attempt_metrics.get('validation_seconds'),
            'input_char_count': attempt_metrics.get('input_char_count'),
            'response_char_count': attempt_metrics.get('response_char_count'),
            'input_token_count': attempt_metrics.get('input_token_count'),
            'output_token_count': attempt_metrics.get('output_token_count'),
            'total_token_count': attempt_metrics.get('total_token_count'),
            'mismatch_count': mismatch_count,
            'output_schema': output_schema,
            'semantic_validation_counts': semantic_validation_counts,
        }


async def _generate_batch_window_entries(
    chat_service,
    user_question,
    batch_requests,
    total_batches,
    source_file_name,
    selected_sheet,
    retry_attempts,
    run_id,
    batch_concurrency,
    expected_output_schema=None,
    batch_timeout_seconds=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
    response_protocol=TABULAR_RESPONSE_PROTOCOL_OBJECT_V1,
    generation_plan=None,
    transformation_spec=None,
    semantic_validation_options=None,
    semantic_checkpoint_run=None,
):
    semaphore = asyncio.Semaphore(max(1, batch_concurrency))
    tasks = [
        _generate_batch_entries_for_window(
            semaphore,
            chat_service,
            user_question,
            batch_request,
            total_batches,
            source_file_name,
            selected_sheet,
            retry_attempts,
            run_id,
            expected_output_schema,
            batch_timeout_seconds,
            response_protocol,
            generation_plan,
            transformation_spec,
            semantic_validation_options,
            _build_tabular_semantic_checkpoint_context(
                semantic_checkpoint_run,
                batch_request['batch_number'],
            ),
        )
        for batch_request in batch_requests
    ]
    gathered_results = await asyncio.gather(*tasks, return_exceptions=True)
    successful_results = []
    first_error = None
    for gathered_result in gathered_results:
        if isinstance(gathered_result, Exception):
            if first_error is None:
                first_error = gathered_result
            continue
        successful_results.append(gathered_result)
    return successful_results, first_error


def _is_completion_driven_checkpointing_enabled(settings, run=None):
    rollout_settings = _get_tabular_generation_rollout_settings_for_run(run, settings)
    return bool(rollout_settings.get('enable_tabular_completion_driven_checkpointing'))


def _is_rolling_worker_pool_enabled(settings, run=None):
    rollout_settings = _get_tabular_generation_rollout_settings_for_run(run, settings)
    return bool(rollout_settings.get('enable_tabular_rolling_worker_pool'))


def _get_checkpoint_writer_concurrency(settings, run=None):
    rollout_settings = _get_tabular_generation_rollout_settings_for_run(run, settings)
    return _safe_int(
        rollout_settings.get('tabular_generation_checkpoint_writer_concurrency'),
        default=TABULAR_GENERATION_DEFAULT_CHECKPOINT_WRITER_CONCURRENCY,
        minimum=1,
        maximum=16,
    )


def _get_tabular_generation_heartbeat_seconds(settings, run=None):
    rollout_settings = _get_tabular_generation_rollout_settings_for_run(run, settings)
    return _safe_int(
        rollout_settings.get('tabular_generation_heartbeat_seconds'),
        default=TABULAR_GENERATION_DEFAULT_HEARTBEAT_SECONDS,
        minimum=5,
        maximum=300,
    )


def _is_independent_batch_retries_enabled(settings, run=None):
    rollout_settings = _get_tabular_generation_rollout_settings_for_run(run, settings)
    return bool(rollout_settings.get('enable_tabular_independent_batch_retries'))


async def _checkpoint_generated_result_async(run, generated_result, writer_semaphore):
    async with writer_semaphore:
        checkpoint_results = await asyncio.to_thread(
            _checkpoint_generated_batch_results,
            run,
            [generated_result],
        )
    return checkpoint_results


async def _generate_and_checkpoint_batch_window_entries(
    run,
    chat_service,
    user_question,
    batch_requests,
    total_batches,
    source_file_name,
    selected_sheet,
    retry_attempts,
    run_id,
    batch_concurrency,
    checkpoint_writer_concurrency,
    expected_output_schema=None,
    batch_timeout_seconds=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
    response_protocol=TABULAR_RESPONSE_PROTOCOL_OBJECT_V1,
    generation_plan=None,
    transformation_spec=None,
    semantic_validation_options=None,
):
    semaphore = asyncio.Semaphore(max(1, batch_concurrency))
    writer_semaphore = asyncio.Semaphore(max(1, checkpoint_writer_concurrency))
    tasks = [
        asyncio.create_task(
            _generate_batch_entries_for_window(
                semaphore,
                chat_service,
                user_question,
                batch_request,
                total_batches,
                source_file_name,
                selected_sheet,
                retry_attempts,
                run_id,
                expected_output_schema,
                batch_timeout_seconds,
                response_protocol,
                generation_plan,
                transformation_spec,
                semantic_validation_options,
                _build_tabular_semantic_checkpoint_context(
                    run,
                    batch_request['batch_number'],
                ),
            )
        )
        for batch_request in batch_requests
    ]
    batch_results = {}
    first_error = None
    checkpoint_tasks = set()
    checkpoint_high_water_mark = max(1, checkpoint_writer_concurrency) * 2

    def collect_checkpoint_results(completed_checkpoint_tasks):
        nonlocal first_error
        for checkpointed_task in completed_checkpoint_tasks:
            try:
                checkpointed_result = checkpointed_task.result()
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                continue
            batch_results.update(checkpointed_result)

    for completed_task in asyncio.as_completed(tasks):
        try:
            generated_result = await completed_task
        except Exception as exc:
            if first_error is None:
                first_error = exc
            continue
        checkpoint_task = asyncio.create_task(
            _checkpoint_generated_result_async(run, generated_result, writer_semaphore)
        )
        checkpoint_tasks.add(checkpoint_task)
        if len(checkpoint_tasks) >= checkpoint_high_water_mark:
            completed_checkpoint_tasks, checkpoint_tasks = await asyncio.wait(
                checkpoint_tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            collect_checkpoint_results(completed_checkpoint_tasks)

    if checkpoint_tasks:
        completed_checkpoint_tasks, _ = await asyncio.wait(checkpoint_tasks)
        collect_checkpoint_results(completed_checkpoint_tasks)
    return batch_results, first_error


async def _rolling_pool_heartbeat_loop(run, counts, state_lock, stop_event, heartbeat_seconds):
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=heartbeat_seconds)
            return
        except asyncio.TimeoutError:
            pass

        async with state_lock:
            await asyncio.to_thread(_raise_if_tabular_export_canceled, run)
            now = _now_iso()
            run.update({
                'updated_at': now,
                'last_heartbeat_at': now,
                'active_batch_count': _safe_int(counts.get('active')),
                'pending_batch_count': _safe_int(counts.get('pending')),
                'checkpointing_batch_count': _safe_int(counts.get('checkpointing')),
                'retry_wait_batch_count': _safe_int(counts.get('retry_wait')),
                'last_message': (
                    f"Rolling structured export active: {_safe_int(run.get('completed_batches'))} "
                    f"of {_safe_int(run.get('batch_count'))} batch(es) durable"
                ),
            })
            persisted_run = await asyncio.to_thread(_replace_claimed_run, run)
            run.clear()
            run.update(persisted_run)


async def _generate_and_checkpoint_rolling_pool_entries(
    run,
    chat_service,
    input_batches,
    user_question,
    total_batches,
    source_file_name,
    selected_sheet,
    retry_attempts,
    run_id,
    user_id,
    batch_concurrency,
    checkpoint_writer_concurrency,
    heartbeat_seconds,
    independent_batch_retries_enabled=False,
    last_logged_at=0.0,
    batch_timeout_seconds=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
    response_protocol=TABULAR_RESPONSE_PROTOCOL_OBJECT_V1,
    generation_plan=None,
    transformation_spec=None,
    semantic_validation_options=None,
):
    model_semaphore = asyncio.Semaphore(max(1, batch_concurrency))
    writer_semaphore = asyncio.Semaphore(max(1, checkpoint_writer_concurrency))
    checkpoint_high_water_mark = max(
        1,
        checkpoint_writer_concurrency * TABULAR_GENERATION_CHECKPOINT_HIGH_WATER_MULTIPLIER,
    )
    completed_batches = _safe_int(run.get('completed_batches'))
    processed_rows = _safe_int(run.get('processed_rows'))
    durable_output_batches = _scan_output_checkpoint_batches_for_run(run)
    retry_records = {}
    if independent_batch_retries_enabled:
        retry_records = _load_tabular_batch_retry_records_for_run(run, durable_output_batches)
    retry_batch_numbers = {
        batch_number
        for batch_number, retry_record in retry_records.items()
        if not bool((retry_record or {}).get('exhausted'))
    }
    exhausted_batch_numbers = {
        batch_number
        for batch_number, retry_record in retry_records.items()
        if bool((retry_record or {}).get('exhausted'))
    }
    pending_batch_numbers = deque(
        batch_number
        for batch_number in range(completed_batches + 1, total_batches + 1)
        if batch_number not in retry_batch_numbers and batch_number not in exhausted_batch_numbers
    )
    retry_heap = [
        _tabular_batch_retry_heap_item(retry_record)
        for retry_record in retry_records.values()
        if not bool((retry_record or {}).get('exhausted'))
    ]
    heapq.heapify(retry_heap)
    active_tasks = {}
    active_batch_requests = {}
    checkpoint_tasks = set()
    checkpoint_task_contexts = {}
    batch_results = {}
    counts = {
        'active': 0,
        'pending': len(pending_batch_numbers),
        'checkpointing': 0,
        'retry_wait': len(retry_heap),
    }
    state_lock = asyncio.Lock()
    stop_heartbeat = asyncio.Event()
    heartbeat_task = asyncio.create_task(
        _rolling_pool_heartbeat_loop(
            run,
            counts,
            state_lock,
            stop_heartbeat,
            heartbeat_seconds,
        )
    )
    first_error = None
    recent_failure_signatures = deque(maxlen=max(3, min(total_batches, max(1, batch_concurrency))))
    circuit_threshold = _safe_float(
        _get_tabular_generation_rollout_settings_for_run(run, {}).get('tabular_generation_systemic_failure_threshold'),
        default=TABULAR_GENERATION_DEFAULT_SYSTEMIC_FAILURE_THRESHOLD,
    )
    circuit_failure_floor = max(
        3,
        math.ceil(max(1, recent_failure_signatures.maxlen) * max(0.1, circuit_threshold)),
    )

    def refresh_counts():
        counts.update({
            'active': len(active_tasks),
            'pending': len(pending_batch_numbers),
            'checkpointing': len(checkpoint_tasks),
            'retry_wait': len(retry_heap),
        })

    async def advance_durable_progress():
        nonlocal completed_batches, processed_rows, run, last_logged_at
        if (completed_batches + 1) not in batch_results:
            return False
        previous_completed_batches = completed_batches
        async with state_lock:
            run, completed_batches, processed_rows = await asyncio.to_thread(
                _advance_run_progress_for_window,
                run,
                batch_results,
                completed_batches,
                processed_rows,
                completed_batches + 1,
                total_batches,
            )
        refresh_counts()
        last_logged_at = _log_progress_if_due(run, last_logged_at)
        return completed_batches > previous_completed_batches

    def peek_due_retry_batch_number():
        while retry_heap:
            _, batch_number = retry_heap[0]
            retry_record = retry_records.get(batch_number)
            if not retry_record or retry_record.get('exhausted'):
                heapq.heappop(retry_heap)
                continue
            if batch_number in durable_output_batches:
                heapq.heappop(retry_heap)
                retry_records.pop(batch_number, None)
                _delete_tabular_batch_retry_record(run, batch_number)
                continue
            if not _is_tabular_batch_retry_due(retry_record):
                return None
            return batch_number
        return None

    def pop_due_retry_batch_number():
        batch_number = peek_due_retry_batch_number()
        if batch_number is None:
            return None
        heapq.heappop(retry_heap)
        return batch_number

    def seconds_until_next_retry():
        while retry_heap:
            _, batch_number = retry_heap[0]
            retry_record = retry_records.get(batch_number)
            if retry_record and not retry_record.get('exhausted'):
                return max(0.0, _safe_float(_seconds_until(retry_record.get('next_attempt_at'))))
            heapq.heappop(retry_heap)
        return None

    def has_dispatchable_work():
        return bool(pending_batch_numbers) or peek_due_retry_batch_number() is not None

    def record_batch_retry(batch_number, batch_request, exc, failure_category=None):
        nonlocal first_error
        retry_record = _build_tabular_batch_retry_record(
            run,
            batch_number,
            batch_request,
            exc,
            existing_record=retry_records.get(batch_number),
            max_attempts=retry_attempts,
            failure_category=failure_category,
        )
        retry_records[batch_number] = retry_record
        _persist_tabular_batch_retry_record(run, retry_record)
        if not retry_record.get('exhausted'):
            heapq.heappush(retry_heap, _tabular_batch_retry_heap_item(retry_record))
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Rolling pool recorded batch retry',
            {
                'event_name': 'rolling_batch_retry_recorded',
                'run_id': run_id,
                'batch_number': batch_number,
                'failure_category': retry_record.get('failure_category'),
                'safe_error_code': retry_record.get('safe_error_code'),
                'attempt_count': retry_record.get('attempt_count'),
                'max_attempts': retry_record.get('max_attempts'),
                'next_attempt_at': retry_record.get('next_attempt_at'),
                'exhausted': bool(retry_record.get('exhausted')),
            },
            level=logging.WARNING,
        )
        if retry_record.get('failure_category') not in {'model_validation', 'plan_or_schema_systemic'}:
            return
        failure_signature = ':'.join([
            str(retry_record.get('failure_category') or 'unknown'),
            str(retry_record.get('safe_error_code') or 'error'),
            str(retry_record.get('plan_hash') or '')[:12],
        ])
        recent_failure_signatures.append(failure_signature)
        signature_count = Counter(recent_failure_signatures).get(failure_signature, 0)
        if first_error is None and signature_count >= circuit_failure_floor:
            now = _now_iso()
            run.update({
                'systemic_failure_circuit_open': True,
                'systemic_failure_category': retry_record.get('failure_category'),
                'systemic_failure_signature': failure_signature,
                'systemic_failure_opened_at': now,
                'last_retry_category': retry_record.get('failure_category'),
                'last_message': 'Systemic tabular generation failure circuit breaker opened',
            })
            first_error = RuntimeError('Systemic tabular batch failure circuit breaker opened')

    def build_pending_batch_task(batch_number):
        existing_results, batch_requests = _build_batch_window(
            run,
            input_batches,
            user_id,
            run_id,
            batch_number,
            batch_number,
            total_batches,
            durable_output_batches=durable_output_batches,
        )
        if existing_results:
            batch_results.update(existing_results)
            return None
        if not batch_requests:
            return None
        batch_request = batch_requests[0]
        model_task = asyncio.create_task(
            _generate_batch_entries_for_window(
                model_semaphore,
                chat_service,
                user_question,
                batch_request,
                total_batches,
                source_file_name,
                selected_sheet,
                retry_attempts,
                run_id,
                run.get('output_schema'),
                batch_timeout_seconds,
                response_protocol,
                generation_plan,
                transformation_spec,
                semantic_validation_options,
                _build_tabular_semantic_checkpoint_context(run, batch_number),
            )
        )
        active_batch_requests[model_task] = batch_request
        return model_task

    try:
        while pending_batch_numbers or retry_heap or active_tasks or checkpoint_tasks:
            await asyncio.to_thread(_raise_if_tabular_export_canceled, run)
            if heartbeat_task.done() and not stop_heartbeat.is_set():
                heartbeat_task.result()
            if first_error and not active_tasks and not checkpoint_tasks:
                break

            while (
                not first_error
                and len(active_tasks) < max(1, batch_concurrency)
                and len(checkpoint_tasks) < checkpoint_high_water_mark
                and has_dispatchable_work()
            ):
                batch_number = pop_due_retry_batch_number()
                if batch_number is None:
                    batch_number = pending_batch_numbers.popleft()
                model_task = build_pending_batch_task(batch_number)
                if model_task is not None:
                    active_tasks[model_task] = batch_number
                await advance_durable_progress()
                refresh_counts()

            await advance_durable_progress()
            refresh_counts()
            wait_tasks = set(active_tasks) | checkpoint_tasks
            if wait_tasks and not heartbeat_task.done():
                wait_tasks.add(heartbeat_task)
            if not wait_tasks:
                retry_wait_seconds = seconds_until_next_retry()
                if retry_wait_seconds is not None and not heartbeat_task.done():
                    await asyncio.wait({heartbeat_task}, timeout=retry_wait_seconds)
                continue

            completed_tasks, _ = await asyncio.wait(
                wait_tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for completed_task in completed_tasks:
                if completed_task is heartbeat_task:
                    completed_task.result()
                    continue
                if completed_task in active_tasks:
                    batch_number = active_tasks.pop(completed_task)
                    batch_request = active_batch_requests.pop(completed_task, None)
                    try:
                        generated_result = completed_task.result()
                    except Exception as exc:
                        if independent_batch_retries_enabled:
                            record_batch_retry(batch_number, batch_request, exc)
                        elif first_error is None:
                            first_error = exc
                        continue
                    checkpoint_task = asyncio.create_task(
                        _checkpoint_generated_result_async(run, generated_result, writer_semaphore)
                    )
                    checkpoint_tasks.add(checkpoint_task)
                    checkpoint_task_contexts[checkpoint_task] = (batch_number, batch_request)
                    log_event(
                        '[TABULAR_GENERATED_OUTPUT] Rolling pool scheduled checkpoint',
                        {
                            'event_name': 'rolling_checkpoint_scheduled',
                            'run_id': run_id,
                            'batch_number': batch_number,
                            'active_batch_count': len(active_tasks),
                            'pending_batch_count': len(pending_batch_numbers),
                            'checkpointing_batch_count': len(checkpoint_tasks),
                            'batch_concurrency': batch_concurrency,
                            'checkpoint_high_water_mark': checkpoint_high_water_mark,
                        },
                        debug_only=True,
                    )
                    continue
                if completed_task in checkpoint_tasks:
                    checkpoint_tasks.remove(completed_task)
                    checkpoint_batch_number, checkpoint_batch_request = checkpoint_task_contexts.pop(
                        completed_task,
                        (None, None),
                    )
                    try:
                        checkpointed_results = completed_task.result()
                    except Exception as exc:
                        if independent_batch_retries_enabled and checkpoint_batch_number:
                            record_batch_retry(
                                checkpoint_batch_number,
                                checkpoint_batch_request,
                                exc,
                                failure_category='checkpoint_storage',
                            )
                        elif first_error is None:
                            first_error = exc
                        continue
                    batch_results.update(checkpointed_results)
                    durable_output_batches.update(checkpointed_results)
                    if independent_batch_retries_enabled:
                        for checkpointed_batch_number in checkpointed_results:
                            retry_records.pop(checkpointed_batch_number, None)
                            _delete_tabular_batch_retry_record(run, checkpointed_batch_number)
                    await advance_durable_progress()
            refresh_counts()

        if first_error:
            run.update({
                'active_batch_count': 0,
                'pending_batch_count': len(pending_batch_numbers),
                'checkpointing_batch_count': 0,
                'retry_wait_batch_count': len(retry_heap),
                'exhausted_batch_count': sum(
                    1
                    for retry_record in retry_records.values()
                    if bool((retry_record or {}).get('exhausted'))
                ),
            })
            raise first_error
        exhausted_batch_count = sum(
            1
            for retry_record in retry_records.values()
            if bool((retry_record or {}).get('exhausted'))
        )
        if exhausted_batch_count:
            run.update({
                'active_batch_count': 0,
                'pending_batch_count': len(pending_batch_numbers),
                'checkpointing_batch_count': 0,
                'retry_wait_batch_count': len(retry_heap),
                'exhausted_batch_count': exhausted_batch_count,
                'last_retry_category': 'batch_exhausted',
                'last_message': 'Background structured export needs manual intervention for exhausted batches',
            })
            raise RuntimeError('One or more tabular generated-output batches exhausted independent retries')
        if completed_batches < total_batches:
            raise RuntimeError(
                f'Rolling worker pool stopped at batch {completed_batches} of {total_batches}'
            )
        run.update({
            'active_batch_count': 0,
            'pending_batch_count': 0,
            'checkpointing_batch_count': 0,
            'retry_wait_batch_count': 0,
            'exhausted_batch_count': 0,
            'systemic_failure_circuit_open': False,
            'systemic_failure_category': None,
            'systemic_failure_signature': None,
            'systemic_failure_opened_at': None,
        })
        return run, completed_batches, processed_rows, last_logged_at
    finally:
        stop_heartbeat.set()
        if not heartbeat_task.done():
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
        for model_task in active_tasks:
            model_task.cancel()
            active_batch_requests.pop(model_task, None)
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)
        if checkpoint_tasks:
            await asyncio.gather(*checkpoint_tasks, return_exceptions=True)


async def _generate_analysis_chunk_summary(
    chat_service,
    run,
    batch_request,
    total_batches,
    retry_attempts,
    batch_timeout_seconds,
):
    batch_number = batch_request['batch_number']
    batch_rows = batch_request['rows']
    timeout_seconds = max(
        _safe_float(
            batch_timeout_seconds,
            default=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
        ),
        0.001,
    )
    raw_response_content = ''
    for attempt_number in range(1, retry_attempts + 1):
        chat_history = SKChatHistory()
        chat_history.add_system_message(
            'You analyze bounded tabular data chunks and return compact, evidence-preserving JSON summaries. '
            'Return only one valid JSON object. Never include markdown or unbounded row dumps.'
        )
        if attempt_number > 1:
            chat_history.add_system_message(
                'The previous attempt was not a valid compact JSON analysis summary. Retry with exactly one JSON object.'
            )
        chat_history.add_user_message(_build_analysis_chunk_prompt(run, batch_rows, batch_number, total_batches))

        execution_settings = AzureChatPromptExecutionSettings(service_id='tabular-generated-output-background')
        try:
            result = await asyncio.wait_for(
                chat_service.get_chat_message_contents(chat_history, execution_settings),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise TimeoutError(
                f'Background tabular analysis chunk {batch_number}/{total_batches} '
                f'timed out after {timeout_seconds:g} seconds.'
            ) from exc
        raw_response_content = result[0].content if result and result[0].content else ''
        parsed_summary = _parse_generated_json_object(raw_response_content) if raw_response_content else None
        if parsed_summary is not None:
            return _normalize_analysis_summary_payload(
                parsed_summary,
                source_rows=batch_rows,
                chunk_number=batch_number,
            )
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Background analysis chunk attempt mismatch',
            {
                'event_name': 'batch_validated',
                'run_id': run.get('id'),
                'batch_number': batch_number,
                'batch_count': total_batches,
                'attempt_number': attempt_number,
                'row_count': len(batch_rows),
                'response_char_count': len(raw_response_content),
            },
            debug_only=True,
        )

    raise ValueError(
        f'Background tabular analysis chunk {batch_number}/{total_batches} failed validation.'
    )


async def _generate_analysis_chunk_summary_for_window(
    semaphore,
    chat_service,
    run,
    batch_request,
    total_batches,
    retry_attempts,
    batch_timeout_seconds,
):
    async with semaphore:
        batch_started_at = time.monotonic()
        analysis_summary = await _generate_analysis_chunk_summary(
            chat_service,
            run,
            batch_request,
            total_batches,
            retry_attempts,
            batch_timeout_seconds,
        )
        return {
            'batch_number': batch_request['batch_number'],
            'analysis_summary': analysis_summary,
            'batch_row_count': _safe_int(analysis_summary.get('row_count')),
            'elapsed_seconds': time.monotonic() - batch_started_at,
            'mismatch_count': 0,
        }


async def _generate_analysis_chunk_summary_window(
    chat_service,
    run,
    batch_requests,
    total_batches,
    retry_attempts,
    batch_concurrency,
    batch_timeout_seconds,
):
    semaphore = asyncio.Semaphore(max(1, batch_concurrency))
    tasks = [
        _generate_analysis_chunk_summary_for_window(
            semaphore,
            chat_service,
            run,
            batch_request,
            total_batches,
            retry_attempts,
            batch_timeout_seconds,
        )
        for batch_request in batch_requests
    ]
    gathered_results = await asyncio.gather(*tasks, return_exceptions=True)
    successful_results = []
    first_error = None
    for gathered_result in gathered_results:
        if isinstance(gathered_result, Exception):
            if first_error is None:
                first_error = gathered_result
            continue
        successful_results.append(gathered_result)
    return successful_results, first_error


async def _generate_combined_chunk_result(
    chat_service,
    run,
    batch_request,
    total_batches,
    retry_attempts,
    batch_timeout_seconds,
    expected_output_schema=None,
    transformation_spec=None,
    generation_plan=None,
    semantic_validation_options=None,
):
    batch_number = batch_request['batch_number']
    batch_rows = batch_request['rows']
    semantic_checkpoint_context = _build_tabular_semantic_checkpoint_context(run, batch_number)
    semantic_mode = str((semantic_validation_options or {}).get('mode') or 'off').strip().lower()
    model_expected_output_schema = _build_model_expected_output_schema(
        expected_output_schema,
        transformation_spec=transformation_spec,
    )
    timeout_seconds = max(
        _safe_float(
            batch_timeout_seconds,
            default=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
        ),
        0.001,
    )
    raw_response_content = ''
    mismatch_count = 0
    last_validation_error = None
    for attempt_number in range(1, retry_attempts + 1):
        chat_history = SKChatHistory()
        chat_history.add_system_message(
            'You transform bounded tabular chunks into structured rows and compact analysis summaries. '
            'Return only one valid JSON object with structured_rows and analysis_summary. '
            'Never add markdown, explanation text, omit rows, or dump unbounded data.'
        )
        if attempt_number > 1:
            chat_history.add_system_message(
                f'The previous attempt did not return valid combined output for exactly {len(batch_rows)} row(s). '
                'Retry now with one JSON object containing structured_rows and analysis_summary.'
            )
        chat_history.add_user_message(
            _build_combined_chunk_prompt(
                run,
                batch_rows,
                batch_number,
                total_batches,
                output_schema=model_expected_output_schema,
            )
        )

        execution_settings = AzureChatPromptExecutionSettings(service_id='tabular-generated-output-background')
        try:
            result = await asyncio.wait_for(
                chat_service.get_chat_message_contents(chat_history, execution_settings),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise TimeoutError(
                f'Background combined tabular chunk {batch_number}/{total_batches} '
                f'timed out after {timeout_seconds:g} seconds.'
            ) from exc
        raw_response_content = result[0].content if result and result[0].content else ''
        parsed_payload = _parse_generated_json_object(raw_response_content) if raw_response_content else None
        if parsed_payload is not None:
            try:
                normalized_entries, output_schema, analysis_summary = _normalize_combined_chunk_payload(
                    run,
                    parsed_payload,
                    batch_rows,
                    batch_number,
                    expected_output_schema=model_expected_output_schema,
                )
                normalized_entries, output_schema = _merge_deterministic_transformation_entries(
                    batch_rows,
                    normalized_entries,
                    expected_output_schema or output_schema,
                    transformation_spec=transformation_spec,
                )
                _validate_exhaustive_row_analysis_entries(normalized_entries, output_schema)
                candidate_checkpoint = None
                if transformation_spec and semantic_mode in {'shadow', 'active'}:
                    candidate_checkpoint = _load_tabular_semantic_candidate_checkpoint(
                        semantic_checkpoint_context,
                        output_schema,
                        len(batch_rows),
                    )
                if candidate_checkpoint:
                    normalized_entries = list(candidate_checkpoint['rows'])
                elif transformation_spec and semantic_mode in {'shadow', 'active'}:
                    await asyncio.to_thread(
                        _persist_tabular_semantic_candidate_checkpoint,
                        semantic_checkpoint_context,
                        output_schema,
                        normalized_entries,
                        {},
                        0,
                    )
                semantic_validation_counts = {}
                semantic_validation_attempts = []
                if transformation_spec:
                    (
                        normalized_entries,
                        semantic_validation_counts,
                        semantic_validation_attempts,
                    ) = await _verify_and_repair_tabular_batch_entries(
                        chat_service,
                        run.get('user_question'),
                        batch_rows,
                        normalized_entries,
                        transformation_spec,
                        generation_plan,
                        semantic_validation_options,
                        timeout_seconds,
                        semantic_checkpoint_context=semantic_checkpoint_context,
                    )
                return (
                    normalized_entries,
                    output_schema,
                    analysis_summary,
                    mismatch_count,
                    semantic_validation_counts,
                    semantic_validation_attempts,
                )
            except ValueError as exc:
                last_validation_error = str(exc)

        mismatch_count += 1
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Background combined chunk attempt mismatch',
            {
                'event_name': 'batch_validated',
                'run_id': run.get('id'),
                'batch_number': batch_number,
                'batch_count': total_batches,
                'attempt_number': attempt_number,
                'expected_row_count': len(batch_rows),
                'validation_error': last_validation_error,
                'response_char_count': len(raw_response_content),
            },
            debug_only=True,
        )

    failure_detail = last_validation_error or 'response did not contain valid structured_rows and analysis_summary'
    raise ValueError(
        f'Background combined tabular chunk {batch_number}/{total_batches} failed validation: {failure_detail}.'
    )


async def _generate_combined_chunk_result_for_window(
    semaphore,
    chat_service,
    run,
    batch_request,
    total_batches,
    retry_attempts,
    batch_timeout_seconds,
    expected_output_schema,
    transformation_spec,
    generation_plan,
    semantic_validation_options,
):
    async with semaphore:
        batch_started_at = time.monotonic()
        (
            batch_entries,
            output_schema,
            analysis_summary,
            mismatch_count,
            semantic_validation_counts,
            semantic_validation_attempts,
        ) = await _generate_combined_chunk_result(
            chat_service,
            run,
            batch_request,
            total_batches,
            retry_attempts,
            batch_timeout_seconds,
            expected_output_schema=expected_output_schema,
            transformation_spec=transformation_spec,
            generation_plan=generation_plan,
            semantic_validation_options=semantic_validation_options,
        )
        batch_summary = _build_generated_batch_summary(batch_entries)
        if semantic_validation_counts:
            batch_summary['semantic_validation'] = {
                'final': semantic_validation_counts,
                'attempts': semantic_validation_attempts[:5],
            }
        return {
            'batch_number': batch_request['batch_number'],
            'batch_entries': batch_entries,
            'batch_summary': batch_summary,
            'analysis_summary': analysis_summary,
            'batch_row_count': len(batch_entries),
            'elapsed_seconds': time.monotonic() - batch_started_at,
            'mismatch_count': mismatch_count,
            'output_schema': output_schema,
            'semantic_validation_counts': semantic_validation_counts,
        }


async def _generate_combined_chunk_result_window(
    chat_service,
    run,
    batch_requests,
    total_batches,
    retry_attempts,
    batch_concurrency,
    batch_timeout_seconds,
    expected_output_schema=None,
    transformation_spec=None,
    generation_plan=None,
    semantic_validation_options=None,
):
    semaphore = asyncio.Semaphore(max(1, batch_concurrency))
    tasks = [
        _generate_combined_chunk_result_for_window(
            semaphore,
            chat_service,
            run,
            batch_request,
            total_batches,
            retry_attempts,
            batch_timeout_seconds,
            expected_output_schema,
            transformation_spec,
            generation_plan,
            semantic_validation_options,
        )
        for batch_request in batch_requests
    ]
    gathered_results = await asyncio.gather(*tasks, return_exceptions=True)
    successful_results = []
    first_error = None
    for gathered_result in gathered_results:
        if isinstance(gathered_result, Exception):
            if first_error is None:
                first_error = gathered_result
            continue
        successful_results.append(gathered_result)
    return successful_results, first_error


async def _generate_analysis_reduce_summary(
    chat_service,
    run,
    summaries,
    level_number,
    node_number,
    node_count,
    retry_attempts,
    batch_timeout_seconds,
):
    timeout_seconds = max(
        _safe_float(
            batch_timeout_seconds,
            default=TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
        ),
        0.001,
    )
    raw_response_content = ''
    for attempt_number in range(1, retry_attempts + 1):
        chat_history = SKChatHistory()
        chat_history.add_system_message(
            'You recursively reduce bounded tabular analysis summaries. '
            'Return only one compact JSON object and preserve cited source row references.'
        )
        if attempt_number > 1:
            chat_history.add_system_message(
                'The previous reduce attempt was not a valid JSON object. Retry with exactly one JSON object.'
            )
        chat_history.add_user_message(
            _build_analysis_reduce_prompt(run, summaries, level_number, node_number, node_count)
        )

        execution_settings = AzureChatPromptExecutionSettings(service_id='tabular-generated-output-background')
        try:
            result = await asyncio.wait_for(
                chat_service.get_chat_message_contents(chat_history, execution_settings),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise TimeoutError(
                f'Background tabular analysis reduce level {level_number} node {node_number}/{node_count} '
                f'timed out after {timeout_seconds:g} seconds.'
            ) from exc
        raw_response_content = result[0].content if result and result[0].content else ''
        parsed_summary = _parse_generated_json_object(raw_response_content) if raw_response_content else None
        if parsed_summary is not None:
            return _normalize_analysis_summary_payload(
                parsed_summary,
                child_summaries=summaries,
                reduce_level=level_number,
                reduce_node=node_number,
            )
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Background analysis reduce attempt mismatch',
            {
                'event_name': 'batch_validated',
                'run_id': run.get('id'),
                'level_number': level_number,
                'node_number': node_number,
                'node_count': node_count,
                'attempt_number': attempt_number,
                'input_summary_count': len(summaries),
                'response_char_count': len(raw_response_content),
            },
            debug_only=True,
        )

    raise ValueError(
        f'Background tabular analysis reduce level {level_number} node {node_number}/{node_count} failed validation.'
    )


def should_queue_tabular_generated_output_background(row_count, batch_count, settings=None):
    """Return True when a structured generated export should run durably in the background."""
    settings = settings or {}
    if not _settings_bool(settings, 'enable_tabular_generated_output_background_exports', True):
        return False

    inline_max_rows = _settings_int(
        settings,
        'tabular_generated_output_inline_max_rows',
        TABULAR_EXPORT_DEFAULT_INLINE_MAX_ROWS,
        minimum=1,
    )
    inline_max_batches = _settings_int(
        settings,
        'tabular_generated_output_inline_max_batches',
        TABULAR_EXPORT_DEFAULT_INLINE_MAX_BATCHES,
        minimum=1,
    )
    return _safe_int(row_count) > inline_max_rows or _safe_int(batch_count) > inline_max_batches


def build_tabular_generated_output_row_batches(rows, settings=None):
    """Split structured rows using the shared generated-export size budget."""
    settings = settings or {}
    max_batch_rows = _settings_int(
        settings,
        'tabular_generated_output_max_batch_rows',
        TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_ROWS,
        minimum=1,
        maximum=100,
    )
    max_batch_chars = _settings_int(
        settings,
        'tabular_generated_output_max_batch_chars',
        TABULAR_EXPORT_DEFAULT_SOURCE_BATCH_CHARS,
        minimum=6000,
        maximum=120000,
    )
    batches = []
    current_batch = []
    current_batch_chars = 0

    for row in rows or []:
        row_text = json.dumps(row, default=str, ensure_ascii=False, separators=(',', ':'))
        if current_batch and (
            len(current_batch) >= max_batch_rows
            or current_batch_chars + len(row_text) > max_batch_chars
        ):
            batches.append(current_batch)
            current_batch = []
            current_batch_chars = 0

        current_batch.append(row)
        current_batch_chars += len(row_text)

    if current_batch:
        batches.append(current_batch)

    return batches


def _parse_iso_datetime(value):
    normalized_value = str(value or '').strip()
    if not normalized_value:
        return None
    try:
        parsed_value = datetime.fromisoformat(normalized_value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed_value.tzinfo is None:
        parsed_value = parsed_value.replace(tzinfo=timezone.utc)
    return parsed_value


def _seconds_until(value):
    parsed_value = _parse_iso_datetime(value)
    if not parsed_value:
        return None
    return max(round((parsed_value - _now_utc()).total_seconds()), 0)


def _is_waiting_for_retry(run):
    status = str((run or {}).get('status') or '').strip().lower()
    if status != TABULAR_EXPORT_STATUS_QUEUED or _safe_int((run or {}).get('transient_failure_count')) <= 0:
        return False
    retry_delay_seconds = _seconds_until((run or {}).get('next_attempt_at'))
    return retry_delay_seconds is not None and retry_delay_seconds > 0


def _is_due_queued_retry_run(run):
    status = str((run or {}).get('status') or '').strip().lower()
    if status != TABULAR_EXPORT_STATUS_QUEUED or _safe_int((run or {}).get('transient_failure_count')) <= 0:
        return False
    if _is_waiting_for_retry(run):
        return False

    next_attempt_at = _parse_iso_datetime((run or {}).get('next_attempt_at'))
    return next_attempt_at is None or next_attempt_at <= _now_utc()


def _is_due_queued_run(run):
    status = str((run or {}).get('status') or '').strip().lower()
    if status != TABULAR_EXPORT_STATUS_QUEUED or _is_waiting_for_retry(run):
        return False

    next_attempt_at = _parse_iso_datetime((run or {}).get('next_attempt_at'))
    return next_attempt_at is None or next_attempt_at <= _now_utc()


def _is_stale_queued_run(run, settings):
    status = str((run or {}).get('status') or '').strip().lower()
    if status != TABULAR_EXPORT_STATUS_QUEUED or _is_waiting_for_retry(run):
        return False

    stale_seconds = _settings_int(
        settings,
        'tabular_generated_output_stale_seconds',
        TABULAR_EXPORT_DEFAULT_STALE_SECONDS,
        minimum=60,
    )
    queued_at = _parse_iso_datetime(run.get('updated_at') or run.get('created_at'))
    if not queued_at:
        return True
    return queued_at <= _now_utc() - timedelta(seconds=stale_seconds)


def _is_retryable_failed_run(run):
    status = str((run or {}).get('status') or '').strip().lower()
    last_error = (run or {}).get('last_error')
    return status == TABULAR_EXPORT_STATUS_FAILED and (
        _is_retryable_export_error_message(last_error)
        or _is_retryable_model_validation_error_message(last_error)
    )


def _has_exhausted_independent_batch_retries(run):
    return (
        _safe_int((run or {}).get('exhausted_batch_count')) > 0
        or str((run or {}).get('last_retry_category') or '').strip().lower() == 'batch_exhausted'
    )


def _is_auto_retry_exhausted(run):
    return bool((run or {}).get('auto_retry_exhausted'))


def _can_auto_retry_failed_run(run, settings=None):
    if not _is_retryable_failed_run(run) or _is_auto_retry_exhausted(run):
        return False
    return _safe_int((run or {}).get('transient_failure_count')) < _settings_int(
        settings or {},
        'tabular_generated_output_max_transient_failures',
        TABULAR_EXPORT_DEFAULT_MAX_TRANSIENT_FAILURES,
        minimum=1,
        maximum=100,
    )


def _scheduler_candidate_reason(run, settings):
    status = str((run or {}).get('status') or '').strip().lower()
    if status == TABULAR_EXPORT_STATUS_QUEUED:
        if _is_due_queued_run(run):
            return 'queued run is due'
        if _is_stale_queued_run(run, settings or {}):
            return 'queued run is stale'
        return None
    if status == TABULAR_EXPORT_STATUS_RUNNING:
        if _is_stale_running_run(run, settings or {}):
            return 'running heartbeat is stale'
        return None
    if status == TABULAR_EXPORT_STATUS_FAILED:
        if _can_auto_retry_failed_run(run, settings or {}):
            return 'failed run has retryable error'
        return None
    return None


def _scheduler_candidate_sort_key(run):
    return (
        _parse_iso_datetime((run or {}).get('updated_at'))
        or _parse_iso_datetime((run or {}).get('created_at'))
        or _parse_iso_datetime((run or {}).get('last_heartbeat_at'))
        or datetime.min.replace(tzinfo=timezone.utc)
    )


def _query_scheduler_candidates_by_status(status, scan_limit, settings):
    per_status_limit = _safe_int(scan_limit, default=TABULAR_EXPORT_DEFAULT_SCAN_LIMIT, minimum=1, maximum=10)
    query = (
        "SELECT "
        "c.id, c.user_id, c.status, c.created_at, c.updated_at, c.last_heartbeat_at, "
        "c.next_attempt_at, c.last_error, c.transient_failure_count, c.auto_retry_exhausted "
        "FROM c WHERE c.type = @type AND c.status = @status "
        "ORDER BY c.updated_at ASC"
    )
    try:
        query_results = cosmos_tabular_export_runs_container.query_items(
            query=query,
            parameters=[
                {'name': '@type', 'value': TABULAR_EXPORT_RUN_TYPE},
                {'name': '@status', 'value': status},
            ],
            enable_cross_partition_query=True,
        )
        eligible_candidates = []
        for run in query_results:
            if not _scheduler_candidate_reason(run, settings):
                continue
            eligible_candidates.append(run)
            if len(eligible_candidates) >= per_status_limit:
                break
        return eligible_candidates
    except Exception as exc:
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Scheduler candidate query failed',
            {
                'status': status,
                'scan_limit': per_status_limit,
                'error': str(exc)[:1000],
            },
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        raise


def _can_resume_run(run, settings=None):
    if not isinstance(run, dict):
        return False

    status = str(run.get('status') or '').strip().lower()
    if status in {TABULAR_EXPORT_STATUS_COMPLETED, TABULAR_EXPORT_STATUS_CANCELED}:
        return False
    if status == TABULAR_EXPORT_STATUS_QUEUED:
        return (
            _is_waiting_for_retry(run)
            or _is_due_queued_retry_run(run)
            or _is_stale_queued_run(run, settings or {})
        )
    if status == TABULAR_EXPORT_STATUS_RUNNING:
        return _is_stale_running_run(run, settings or {})
    if status == TABULAR_EXPORT_STATUS_FAILED:
        return (
            _is_artifact_publication_recoverable(run)
            or _is_retryable_failed_run(run)
            or _has_exhausted_independent_batch_retries(run)
        )
    return False


def _is_artifact_publication_recoverable(run):
    status = str((run or {}).get('status') or '').strip().lower()
    manifest = (run or {}).get('artifact_set_manifest') if isinstance((run or {}).get('artifact_set_manifest'), dict) else {}
    manifest_state = str(manifest.get('lifecycle_state') or '').strip().lower()
    return bool(
        status == TABULAR_EXPORT_STATUS_FAILED
        and (run or {}).get('publishing_started_at')
        and manifest_state in {
            TABULAR_ARTIFACT_SET_LIFECYCLE_VALIDATING,
            TABULAR_ARTIFACT_SET_LIFECYCLE_PUBLISHING,
            TABULAR_ARTIFACT_SET_LIFECYCLE_ROLLBACK_REQUIRED,
            TABULAR_ARTIFACT_SET_LIFECYCLE_FAILED,
        }
    )


def _can_cancel_run(run):
    status = str((run or {}).get('status') or '').strip().lower()
    if _is_artifact_publication_recoverable(run):
        return True
    return not run.get('publishing_started_at') and status not in {
        TABULAR_EXPORT_STATUS_COMPLETED,
        TABULAR_EXPORT_STATUS_CANCELED,
    }


def _build_checkpoint_summary(completed_batches, batch_count, processed_rows, row_count):
    checkpoint_parts = []
    if batch_count:
        checkpoint_parts.append(f'{completed_batches:,} of {batch_count:,} batches checkpointed')
    if row_count:
        checkpoint_parts.append(f'{processed_rows:,} of {row_count:,} rows processed')
    return '; '.join(checkpoint_parts)


def _build_tabular_run_lifecycle_public_fields(run, status_detail=None, can_resume=False):
    """Return normalized lifecycle fields for generated-output status metadata."""
    run = run if isinstance(run, dict) else {}
    status_detail = status_detail if isinstance(status_detail, dict) else {}
    status = str(run.get('status') or TABULAR_EXPORT_STATUS_QUEUED).strip().lower()
    lifecycle_state = status or TABULAR_EXPORT_STATUS_QUEUED
    safe_reason_code = lifecycle_state

    if status == TABULAR_EXPORT_STATUS_RUNNING and run.get('publishing_started_at'):
        lifecycle_state = 'finalizing'
        safe_reason_code = 'finalizing_publication'
    elif status == TABULAR_EXPORT_STATUS_QUEUED and status_detail.get('waiting_for_retry'):
        lifecycle_state = 'retrying'
        safe_reason_code = 'retry_scheduled'
    elif status == TABULAR_EXPORT_STATUS_FAILED and can_resume:
        lifecycle_state = 'intervention_required'
        safe_reason_code = 'continue_required'
    elif status == TABULAR_EXPORT_STATUS_COMPLETED:
        safe_reason_code = 'completed'
    elif status == TABULAR_EXPORT_STATUS_CANCELED:
        safe_reason_code = 'durable_work_canceled'
    elif status == TABULAR_EXPORT_STATUS_FAILED:
        safe_reason_code = 'failed'

    terminal = status in TABULAR_EXPORT_TERMINAL_STATUSES
    if status == TABULAR_EXPORT_STATUS_COMPLETED:
        evidence_status = 'completed'
    elif status == TABULAR_EXPORT_STATUS_CANCELED:
        evidence_status = 'canceled'
    elif status == TABULAR_EXPORT_STATUS_FAILED:
        evidence_status = 'failed'
    else:
        evidence_status = 'pending'

    return {
        'lifecycle_state': lifecycle_state,
        'execution_state': lifecycle_state,
        'evidence_status': evidence_status,
        'terminal': terminal,
        'required_for_composition': True,
        'safe_reason_code': safe_reason_code,
    }


def _normalize_tabular_run_rollout_assignment(raw_assignment):
    """Return a low-cardinality rollout assignment safe for status metadata."""
    raw_assignment = raw_assignment if isinstance(raw_assignment, dict) else {}
    if not raw_assignment:
        return {}

    return {
        'contract_version': str(raw_assignment.get('contract_version') or '').strip()[:80],
        'mode': str(raw_assignment.get('mode') or '').strip().lower()[:40],
        'planner_mode': str(raw_assignment.get('planner_mode') or '').strip().lower()[:40],
        'rollout_state': str(raw_assignment.get('rollout_state') or 'active').strip().lower()[:40],
        'assigned': bool(raw_assignment.get('assigned')),
        'assignment_reason_code': str(raw_assignment.get('assignment_reason_code') or '').strip().lower()[:80],
        'cohort_bucket': _safe_int(raw_assignment.get('cohort_bucket'), minimum=0, maximum=99),
        'rollout_percent': _safe_int(raw_assignment.get('rollout_percent'), minimum=0, maximum=100),
        'search_shared_preflight_enabled': bool(raw_assignment.get('search_shared_preflight_enabled')),
        'analyze_durable_preflight_enabled': bool(raw_assignment.get('analyze_durable_preflight_enabled')),
        'mixed_deferred_composition_planning_enabled': bool(
            raw_assignment.get('mixed_deferred_composition_planning_enabled')
        ),
        'multifile_execution_unit_planning_enabled': bool(
            raw_assignment.get('multifile_execution_unit_planning_enabled')
        ),
        'legacy_post_tool_fallback_mode': str(
            raw_assignment.get('legacy_post_tool_fallback_mode') or 'enabled'
        ).strip().lower()[:40],
    }


def _build_planner_source_coverage_summary(source_coverage):
    """Summarize planner source coverage without exposing source identifiers."""
    format_counts = Counter()
    source_count = 0
    for source in list(source_coverage or []):
        if not isinstance(source, dict):
            continue
        source_count += 1
        source_format = str(source.get('source_format') or 'unknown').strip().lower()
        if source_format not in {'csv', 'xlsx', 'xls', 'xlsm'}:
            source_format = 'unknown'
        format_counts[source_format] += 1

    return {
        'source_count': source_count,
        'format_class_counts': dict(sorted(format_counts.items())),
        'terminal_source_count': 0,
        'pending_source_count': source_count,
        'completed_source_count': 0,
        'partial_source_count': 0,
    }


def _normalize_tabular_run_planner_metadata(planner_metadata):
    """Normalize shared planner metadata before storing it on a durable run."""
    planner_metadata = planner_metadata if isinstance(planner_metadata, dict) else {}
    if not planner_metadata:
        return {}

    normalized_metadata = {
        'planner_contract_version': str(planner_metadata.get('planner_contract_version') or '').strip()[:80],
        'execution_contract': str(planner_metadata.get('execution_contract') or '').strip().lower()[:80],
        'execution_state': str(planner_metadata.get('execution_state') or '').strip().lower()[:40],
        'durable_task_type': _normalize_tabular_run_task_type(planner_metadata.get('durable_task_type')),
        'reason_code': str(planner_metadata.get('reason_code') or '').strip().lower()[:80],
        'row_analysis_mode': str(planner_metadata.get('row_analysis_mode') or '').strip().lower()[:40],
        'row_analysis_questions': [
            str(question or '').strip()[:500]
            for question in list(planner_metadata.get('row_analysis_questions') or [])[:TABULAR_ROW_ANALYSIS_MAX_QUESTIONS]
            if str(question or '').strip()
        ],
        'execution_group_id': str(planner_metadata.get('execution_group_id') or '').strip()[:128],
        'source_coverage_summary': _build_planner_source_coverage_summary(
            planner_metadata.get('source_coverage'),
        ),
        'rollout_assignment': _normalize_tabular_run_rollout_assignment(
            planner_metadata.get('rollout_assignment'),
        ),
    }
    deliverable_contract = planner_metadata.get('deliverable_contract')
    if isinstance(deliverable_contract, dict):
        normalized_metadata['deliverable_contract'] = {
            'contract_version': str(deliverable_contract.get('contract_version') or '').strip()[:80],
            'action_mode': str(deliverable_contract.get('action_mode') or '').strip().lower()[:40],
            'analysis_required': bool(deliverable_contract.get('analysis_required')),
            'primary_artifact_role': str(deliverable_contract.get('primary_artifact_role') or '').strip().lower()[:80],
            'requested_artifacts': [
                {
                    'artifact_id': str(artifact.get('artifact_id') or '').strip()[:ANALYSIS_DELIVERABLE_MAX_ARTIFACT_ID_LENGTH],
                    'role': str(artifact.get('role') or '').strip().lower()[:40],
                    'format': str(artifact.get('format') or '').strip().lower()[:20],
                    'required': bool(artifact.get('required', True)),
                    'request_order': _safe_int(artifact.get('request_order'), default=0, minimum=0),
                }
                for artifact in list(deliverable_contract.get('requested_artifacts') or [])[:ANALYSIS_DELIVERABLE_MAX_ARTIFACTS]
                if isinstance(artifact, dict) and str(artifact.get('artifact_id') or '').strip()
            ],
            'public_output_schema': [
                str(field_name or '').strip()
                for field_name in list(deliverable_contract.get('public_output_schema') or [])[:TABULAR_GENERATION_PLAN_MAX_FIELDS]
                if str(field_name or '').strip()
                and not is_analysis_internal_lineage_field(field_name)
            ],
            'internal_checkpoint_schema': [
                str(field_name or '').strip()
                for field_name in list(deliverable_contract.get('internal_checkpoint_schema') or [])[
                    :TABULAR_GENERATION_PLAN_MAX_FIELDS + 2
                ]
                if str(field_name or '').strip()
            ],
            'lineage_schema': [
                str(field_name or '').strip()
                for field_name in list(deliverable_contract.get('lineage_schema') or [])[:8]
                if str(field_name or '').strip()
                and is_analysis_internal_lineage_field(field_name)
            ],
            'row_cardinality': str(deliverable_contract.get('row_cardinality') or '').strip().lower()[:80],
            'ordering': str(deliverable_contract.get('ordering') or '').strip().lower()[:80],
            'transformation_mode': str(deliverable_contract.get('transformation_mode') or '').strip().lower()[:80],
            'validation_profile': str(deliverable_contract.get('validation_profile') or '').strip().lower()[:80],
            'publication_policy': str(deliverable_contract.get('publication_policy') or '').strip().lower()[:80],
        }
        if isinstance(deliverable_contract.get('transformation_spec'), dict):
            normalized_metadata['deliverable_contract']['transformation_spec'] = normalize_tabular_transformation_spec(
                deliverable_contract.get('transformation_spec'),
                public_output_schema=normalized_metadata['deliverable_contract']['public_output_schema'],
            )
    return normalized_metadata


def _ensure_active_tabular_run_deliverable_contract(
    planner_metadata,
    requested_plan_mode,
    task_type,
    output_format,
    user_question,
):
    """Add a server-owned contract for new active runs from legacy direct preflight."""
    normalized_metadata = dict(planner_metadata or {})
    if (
        str(requested_plan_mode or '').strip().lower() != 'active'
        or isinstance(normalized_metadata.get('deliverable_contract'), dict)
    ):
        return normalized_metadata
    normalized_task_type = _normalize_tabular_run_task_type(task_type)
    fallback_action_mode = (
        'analyze'
        if normalized_task_type == TABULAR_RUN_TASK_COMBINED
        else 'search'
    )
    fallback_contract = build_analysis_deliverable_contract(
        action_mode=fallback_action_mode,
        requested_output_format=output_format,
        row_cardinality='one_per_source_row',
        ordering='source_order',
        transformation_mode='semantic',
        validation_profile='exact_rows_schema',
        request_fingerprint=hashlib.sha256(
            str(user_question or '').encode('utf-8')
        ).hexdigest(),
    )
    normalized_metadata.update({
        'execution_contract': normalized_task_type,
        'durable_task_type': normalized_task_type,
        'reason_code': 'legacy_direct_preflight',
        'deliverable_contract': fallback_contract.to_dict(),
    })
    return normalized_metadata


def _normalize_tabular_run_source_format(run):
    source_descriptor = (run or {}).get('source_descriptor') if isinstance((run or {}).get('source_descriptor'), dict) else {}
    source_format = str(source_descriptor.get('source_format') or '').strip().lower()
    if not source_format:
        source_file_name = str((run or {}).get('source_file_name') or '').strip()
        source_format = os.path.splitext(source_file_name)[1].lower().lstrip('.')
    if source_format not in {'csv', 'xlsx', 'xls', 'xlsm'}:
        return 'unknown'
    return source_format


def _build_tabular_run_source_coverage_summary(run, lifecycle_fields):
    """Summarize durable run coverage for UI state without exposing source locators."""
    run = run if isinstance(run, dict) else {}
    lifecycle_fields = lifecycle_fields if isinstance(lifecycle_fields, dict) else {}
    planner_metadata = run.get('tabular_planner_metadata') if isinstance(run.get('tabular_planner_metadata'), dict) else {}
    planner_summary = planner_metadata.get('source_coverage_summary') if isinstance(planner_metadata.get('source_coverage_summary'), dict) else {}
    source_count = _safe_int(planner_summary.get('source_count'), minimum=0)
    if source_count <= 0:
        source_count = 1 if (run.get('source_file_name') or run.get('source_descriptor') or run.get('source_authorization')) else 0

    format_counts = planner_summary.get('format_class_counts') if isinstance(planner_summary.get('format_class_counts'), dict) else {}
    if not format_counts and source_count:
        format_counts = {_normalize_tabular_run_source_format(run): source_count}

    evidence_status = str(lifecycle_fields.get('evidence_status') or 'pending').strip().lower()
    terminal = bool(lifecycle_fields.get('terminal'))
    return {
        'source_count': source_count,
        'format_class_counts': {
            str(key or 'unknown').strip().lower()[:20]: _safe_int(value, minimum=0)
            for key, value in dict(format_counts or {}).items()
        },
        'terminal_source_count': source_count if terminal else 0,
        'pending_source_count': 0 if terminal else source_count,
        'completed_source_count': source_count if evidence_status == 'completed' else 0,
        'partial_source_count': source_count if evidence_status in {'failed', 'canceled'} else 0,
        'failed_source_count': source_count if evidence_status == 'failed' else 0,
        'canceled_source_count': source_count if evidence_status == 'canceled' else 0,
        'required_for_composition': bool(lifecycle_fields.get('required_for_composition')),
        'source_backed': bool(run.get('source_descriptor')),
    }


def _build_tabular_run_deferred_composition_reference(run):
    """Return safe deferred-composition state linked to this run, when present."""
    descriptor = (run or {}).get('deferred_composition')
    if not isinstance(descriptor, dict):
        return {}

    required_runs = [
        run_reference
        for run_reference in list(descriptor.get('required_tabular_runs') or [])
        if isinstance(run_reference, dict)
    ]
    return {
        'composition_id': str(descriptor.get('composition_id') or '').strip()[:128],
        'contract_version': str(descriptor.get('contract_version') or '').strip()[:80],
        'status': str(descriptor.get('status') or '').strip().lower()[:40],
        'enabled': bool(descriptor.get('enabled')),
        'planning_enabled': bool(descriptor.get('planning_enabled')),
        'continuation_available': bool(descriptor.get('continuation_available')),
        'pending_source_count': _safe_int(descriptor.get('pending_source_count'), minimum=0),
        'required_source_count': _safe_int(descriptor.get('required_source_count'), minimum=0),
        'required_tabular_run_count': len(required_runs),
    }


def _build_tabular_run_rollout_assignment_public_fields(run):
    """Return the persisted Phase 8 rollout assignment, or generation rollout fallback."""
    run = run if isinstance(run, dict) else {}
    planner_metadata = run.get('tabular_planner_metadata') if isinstance(run.get('tabular_planner_metadata'), dict) else {}
    planner_assignment = _normalize_tabular_run_rollout_assignment(
        planner_metadata.get('rollout_assignment'),
    )
    if planner_assignment:
        return planner_assignment

    generation_rollout_settings = run.get('generation_rollout_settings') if isinstance(run.get('generation_rollout_settings'), dict) else {}
    if not generation_rollout_settings:
        return {}
    generation_rollout_bucket = _safe_int(
        generation_rollout_settings.get('tabular_generation_rollout_bucket'),
        default=1,
        minimum=1,
        maximum=100,
    ) - 1
    generation_rollout_cohort = str(
        generation_rollout_settings.get('tabular_generation_rollout_cohort') or ''
    ).strip().lower()
    return {
        'contract_version': 'tabular-generation-rollout-v1',
        'mode': 'generation',
        'planner_mode': str(run.get('plan_mode') or '').strip().lower()[:40],
        'assigned': generation_rollout_cohort != 'control',
        'cohort_bucket': generation_rollout_bucket,
        'rollout_percent': _safe_int(
            generation_rollout_settings.get('tabular_generation_rollout_percentage'),
            default=100,
            minimum=0,
            maximum=100,
        ),
        'search_shared_preflight_enabled': False,
        'analyze_durable_preflight_enabled': False,
        'mixed_deferred_composition_planning_enabled': False,
        'multifile_execution_unit_planning_enabled': False,
        'legacy_post_tool_fallback_mode': 'enabled',
    }


def _safe_tabular_run_failure(failure_code):
    return {'failure_code': failure_code, 'failure_detail': TABULAR_RUN_FAILURE_MESSAGES[failure_code]}


def _build_safe_tabular_run_failure(run):
    """Return a stable client-safe failure category without exposing provider details.

    A code the failure stated where it was raised is kept (``TabularRunFailure``; from 1.0.221).
    Otherwise the category is read from the saved error text: the matching below predates typed
    run failures and is a known follow-up (each of its cases should be a typed raise).
    """
    run = run if isinstance(run, dict) else {}
    error_text = str(run.get('last_error') or '').strip().lower()
    retry_category = str(run.get('last_retry_category') or '').strip().lower()
    artifact_manifest = run.get('artifact_set_manifest') if isinstance(run.get('artifact_set_manifest'), dict) else {}
    artifact_lifecycle = str(artifact_manifest.get('lifecycle_state') or '').strip().lower()

    if run.get('failure_code') == STORAGE_FAILURE_CODE:
        return _safe_tabular_run_failure(STORAGE_FAILURE_CODE)
    if run.get('failure_stated') is True and run.get('failure_code') in TABULAR_RUN_FAILURE_MESSAGES:
        return _safe_tabular_run_failure(run['failure_code'])
    if artifact_lifecycle in {
        TABULAR_ARTIFACT_SET_LIFECYCLE_ROLLBACK_REQUIRED,
        TABULAR_ARTIFACT_SET_LIFECYCLE_FAILED,
    } or 'artifact set failed publication validation' in error_text:
        return _safe_tabular_run_failure('artifact_publication_failed')
    if 'deploymentnotfound' in error_text or 'api deployment for this resource does not exist' in error_text:
        return _safe_tabular_run_failure('model_deployment_unavailable')
    if retry_category == 'rate_limit' or 'http_429' in error_text or 'rate limit' in error_text:
        return _safe_tabular_run_failure('model_rate_limited')
    if retry_category == 'timeout' or 'timed out' in error_text or 'timeout' in error_text:
        return _safe_tabular_run_failure('model_timeout')
    if 'authorization' in error_text or 'permission' in error_text or 'access is no longer authorized' in error_text:
        return _safe_tabular_run_failure('source_access_changed')
    if 'source csv changed' in error_text or 'source etag' in error_text or 'source version' in error_text:
        return _safe_tabular_run_failure('source_changed')
    if (
        retry_category == 'model_validation'
        or 'schema' in error_text
        or 'validation' in error_text
        or 'valid combined output' in error_text
    ):
        return _safe_tabular_run_failure('output_validation_failed')
    if retry_category in {'transient', 'connection', 'provider_transient'}:
        return _safe_tabular_run_failure('model_service_interrupted')
    return _safe_tabular_run_failure('background_processing_failed')


def _build_run_status_detail(run, settings, retryable_failure, can_resume):
    status = str((run or {}).get('status') or '').strip().lower()
    task_type = _normalize_tabular_run_task_type((run or {}).get('task_type'))
    is_hierarchical_analysis = task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS
    is_combined = task_type == TABULAR_RUN_TASK_COMBINED
    is_analysis_like = is_hierarchical_analysis or is_combined
    is_stale = status == TABULAR_EXPORT_STATUS_RUNNING and _is_stale_running_run(run, settings or {})
    waiting_for_retry = _is_waiting_for_retry(run)
    retry_due = _is_due_queued_retry_run(run)
    stale_queued = _is_stale_queued_run(run, settings or {})
    retry_delay_seconds = _seconds_until((run or {}).get('next_attempt_at')) if waiting_for_retry else None
    retry_category = str((run or {}).get('last_retry_category') or '').strip().lower()

    def retry_reason_text():
        if retry_category == 'model_validation':
            return 'model output validation failed'
        if retry_category in {'transient', 'connection', 'timeout', 'provider_transient', 'rate_limit'}:
            return 'a transient provider or connection interruption occurred'
        if retry_category == 'batch_exhausted':
            return 'one or more batches exhausted independent retries'
        return 'a retryable interruption occurred'

    if status == TABULAR_EXPORT_STATUS_COMPLETED:
        return {
            'status_label': 'Complete',
            'status_tone': 'success',
            'status_detail': (
                'Analysis and export complete and ready to view.'
                if is_combined
                else
                'Analysis complete and ready to view.'
                if is_hierarchical_analysis
                else 'Export complete and ready to download.'
            ),
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
    if status == TABULAR_EXPORT_STATUS_CANCELED:
        return {
            'status_label': 'Canceled',
            'status_tone': 'secondary',
            'status_detail': (
                'Combined analysis and export was canceled.'
                if is_combined
                else 'Analysis was canceled.'
                if is_hierarchical_analysis
                else 'Export was canceled.'
            ),
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
    if bool((run or {}).get('systemic_failure_circuit_open')):
        return {
            'status_label': 'Needs Review',
            'status_tone': 'danger',
            'status_detail': 'Repeated plan or schema validation failures stopped new batch dispatch before more retry cost was spent.',
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
    if is_stale:
        return {
            'status_label': 'Needs Attention',
            'status_tone': 'warning',
            'status_detail': 'Worker heartbeat is stale. Continue will resume from the last checkpoint.',
            'is_stale': True,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
    if status == TABULAR_EXPORT_STATUS_RUNNING:
        if run.get('publishing_started_at'):
            return {
                'status_label': 'Finalizing',
                'status_tone': 'info',
                'status_detail': (
                    'Combined export validation passed and the analysis answer artifact is being published.'
                    if is_combined
                    else
                    'Analysis reduction passed and the final answer artifact is being published.'
                    if is_hierarchical_analysis
                    else 'Export validation passed and the final artifact is being published.'
                ),
                'is_stale': False,
                'waiting_for_retry': False,
                'retry_due': False,
                'retry_delay_seconds': None,
            }
        if run.get('source_descriptor') and not run.get('source_staging_complete'):
            return {
                'status_label': 'Preparing Source',
                'status_tone': 'info',
                'status_detail': 'The selected tabular source is being read and checkpointed for background processing.',
                'is_stale': False,
                'waiting_for_retry': False,
                'retry_due': False,
                'retry_delay_seconds': None,
            }
        if str((run or {}).get('plan_status') or '').strip().lower() == 'planning':
            return {
                'status_label': 'Planning Output',
                'status_tone': 'info',
                'status_detail': 'The output schema is being planned before concurrent batch generation starts.',
                'is_stale': False,
                'waiting_for_retry': False,
                'retry_due': False,
                'retry_delay_seconds': None,
            }
        if _safe_int((run or {}).get('completed_batches')) == 0:
            return {
                'status_label': 'Starting',
                'status_tone': 'info',
                'status_detail': 'The initial output checkpoint is being generated; concurrent batches will follow.',
                'is_stale': False,
                'waiting_for_retry': False,
                'retry_due': False,
                'retry_delay_seconds': None,
            }
        if _safe_int((run or {}).get('retry_wait_batch_count')) > 0:
            return {
                'status_label': 'Running with Retries',
                'status_tone': 'warning',
                'status_detail': 'Export is running; failed batches are waiting to retry while unrelated batches continue.',
                'is_stale': False,
                'waiting_for_retry': False,
                'retry_due': False,
                'retry_delay_seconds': None,
            }
        return {
            'status_label': 'Running',
            'status_tone': 'info',
            'status_detail': (
                'Combined run is reducing checkpointed chunk summaries.'
                if is_combined and (run or {}).get('analysis_phase') == 'reducing'
                else 'Analysis is reducing checkpointed chunk summaries.'
                if is_hierarchical_analysis and (run or {}).get('analysis_phase') == 'reducing'
                else 'Combined run is building export rows and checkpointed chunk summaries.'
                if is_combined
                else 'Analysis is running and checkpointing completed chunks.'
                if is_hierarchical_analysis
                else 'Export is running and checkpointing completed batches.'
            ),
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
    if waiting_for_retry:
        return {
            'status_label': 'Retry Scheduled',
            'status_tone': 'warning',
            'status_detail': f'Automatic retry is scheduled because {retry_reason_text()}. Continue can resume now from the last checkpoint.',
            'is_stale': False,
            'waiting_for_retry': True,
            'retry_due': False,
            'retry_delay_seconds': retry_delay_seconds,
        }
    if retry_due:
        return {
            'status_label': 'Needs Attention',
            'status_tone': 'warning',
            'status_detail': f'Automatic retry is due because {retry_reason_text()}, but no worker has picked it up. Continue will resume from the last checkpoint.',
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': True,
            'retry_delay_seconds': None,
        }
    if stale_queued:
        return {
            'status_label': 'Needs Attention',
            'status_tone': 'warning',
            'status_detail': 'Export has been queued longer than expected. Continue will submit it again from the last checkpoint.',
            'is_stale': True,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
    if status == TABULAR_EXPORT_STATUS_FAILED and retryable_failure:
        return {
            'status_label': 'Needs Attention',
            'status_tone': 'warning' if can_resume else 'danger',
            'status_detail': (
                f'Analysis stopped because {retry_reason_text()}. Continue will resume from the last checkpoint.'
                if is_analysis_like
                else f'Export stopped because {retry_reason_text()}. Continue will resume from the last checkpoint.'
            ),
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
    if status == TABULAR_EXPORT_STATUS_FAILED and _has_exhausted_independent_batch_retries(run):
        return {
            'status_label': 'Needs Attention',
            'status_tone': 'warning' if can_resume else 'danger',
            'status_detail': 'One or more batches exhausted independent retries. Continue will retry eligible missing batches from saved checkpoints.',
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
    if status == TABULAR_EXPORT_STATUS_FAILED:
        safe_failure = _build_safe_tabular_run_failure(run)
        return {
            'status_label': 'Failed',
            'status_tone': 'danger',
            'status_detail': safe_failure['failure_detail'],
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }

    return {
        'status_label': 'Queued',
        'status_tone': 'info',
        'status_detail': (
            'Combined analysis and export is queued and waiting for a background worker.'
            if is_combined
            else
            'Analysis is queued and waiting for a background worker.'
            if is_hierarchical_analysis
            else 'Export is queued and waiting for a background worker.'
        ),
        'is_stale': False,
        'waiting_for_retry': False,
        'retry_due': False,
        'retry_delay_seconds': None,
    }



def _screened_run_public_status(run):
    if not any(run.get(key) for key in ("source_descriptor", "source_authorization", "screening_sources")):
        return None
    try:
        if str(run.get('status') or '').strip().lower() == TABULAR_EXPORT_STATUS_COMPLETED:
            # A finished export is generated content: its status follows its conversation,
            # not the file it was generated from.
            _authorize_tabular_export_run_conversation(run)
        else:
            _authorize_tabular_export_run_execution(run)
    except (ScreeningError, LookupError, PermissionError) as error:
        message = error.public_message if isinstance(error, ScreeningError) else "Source content is unavailable."
        return {
            "id": run.get("id"), "run_id": run.get("id"),
            "conversation_id": run.get("conversation_id"),
            "status": "failed", "status_label": "Source unavailable",
            "status_detail": message, "last_message": message,
            "capability": "tabular", "source_available": False,
            "failure_code": error.code if isinstance(error, ScreeningError) else "source_unavailable",
            "can_resume": False, "can_cancel": _can_cancel_run(run),
            "generated_artifact": None, "generated_artifacts": [],
            "preview_available": False, "background_export": True,
        }
    return None


def _build_run_public_status(run, settings=None):
    if not isinstance(run, dict):
        return None
    screened_status = _screened_run_public_status(run)
    if screened_status is not None:
        return screened_status
    run = _sync_tabular_generation_contract_fields(run)

    batch_count = _safe_int(run.get('batch_count'))
    completed_batches = _safe_int(run.get('completed_batches'))
    row_count = _safe_int(run.get('row_count'))
    processed_rows = _safe_int(run.get('processed_rows'))
    total_chunk_count = _safe_int(run.get('total_chunk_count'), default=batch_count, minimum=0)
    processed_chunk_count = _safe_int(run.get('processed_chunk_count'), default=completed_batches, minimum=0)
    failed_chunk_count = _safe_int(run.get('failed_chunk_count'), default=0, minimum=0)
    progress_percent = 0.0
    if batch_count:
        progress_percent = round((completed_batches / batch_count) * 100, 2)

    task_type = _normalize_tabular_run_task_type(run.get('task_type'))
    final_artifact = run.get('final_artifact') or {}
    retryable_failure = _is_retryable_failed_run(run)
    can_resume = _can_resume_run(run, settings)
    status_detail = _build_run_status_detail(run, settings, retryable_failure, can_resume)
    lifecycle_fields = _build_tabular_run_lifecycle_public_fields(
        run,
        status_detail=status_detail,
        can_resume=can_resume,
    )
    planner_metadata = run.get('tabular_planner_metadata') if isinstance(run.get('tabular_planner_metadata'), dict) else {}
    source_coverage_summary = _build_tabular_run_source_coverage_summary(run, lifecycle_fields)
    deferred_composition = _build_tabular_run_deferred_composition_reference(run)
    rollout_assignment = _build_tabular_run_rollout_assignment_public_fields(run)
    checkpoint_summary = _build_checkpoint_summary(completed_batches, batch_count, processed_rows, row_count)
    artifact_set_manifest = _build_or_update_artifact_set_manifest(run)
    safe_failure = _build_safe_tabular_run_failure({
        **run,
        'artifact_set_manifest': artifact_set_manifest,
    })
    artifact_publication_incomplete = bool(
        str(run.get('status') or '').strip().lower() == TABULAR_EXPORT_STATUS_COMPLETED
        and artifact_set_manifest.get('lifecycle_state') != TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED
    )
    public_status = run.get('status')
    if artifact_publication_incomplete:
        public_status = TABULAR_EXPORT_STATUS_FAILED
        status_detail = {
            'status_label': 'Failed',
            'status_tone': 'danger',
            'status_detail': safe_failure['failure_detail'],
            'is_stale': False,
            'waiting_for_retry': False,
            'retry_due': False,
            'retry_delay_seconds': None,
        }
        lifecycle_fields.update({
            'lifecycle_state': 'intervention_required',
            'execution_state': 'intervention_required',
            'evidence_status': 'failed',
            'terminal': True,
            'safe_reason_code': safe_failure['failure_code'],
        })
    generated_artifacts = _build_public_generated_artifacts_from_manifest(run, artifact_set_manifest)
    generated_artifact = generated_artifacts[0] if generated_artifacts else None
    primary_final_artifact = generated_artifact or (
        _build_public_artifact_projection(final_artifact)
        if (
            run.get('status') == TABULAR_EXPORT_STATUS_COMPLETED
            and artifact_set_manifest.get('lifecycle_state') == TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED
        )
        else None
    ) or {}
    structured_export_public_artifact = next(
        (
            artifact for artifact in generated_artifacts
            if artifact.get('role') == ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT
        ),
        None,
    )
    analysis_public_artifact = next(
        (
            artifact for artifact in generated_artifacts
            if artifact.get('role') == ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS
        ),
        None,
    )

    return {
        'run_id': run.get('id'),
        'conversation_id': run.get('conversation_id'),
        'task_type': task_type,
        'status': public_status,
        'metadata_contract_version': 'phase8.v1',
        'planner_contract_version': planner_metadata.get('planner_contract_version'),
        'execution_contract': planner_metadata.get('execution_contract') or task_type,
        'execution_group_id': planner_metadata.get('execution_group_id'),
        'planner_reason_code': planner_metadata.get('reason_code'),
        'source_coverage_summary': source_coverage_summary,
        'deferred_composition': deferred_composition,
        'rollout_assignment': rollout_assignment,
        **lifecycle_fields,
        'source_file_name': run.get('source_file_name'),
        'selected_sheet': run.get('selected_sheet'),
        'output_format': run.get('output_format'),
        'row_count': row_count,
        'processed_rows': processed_rows,
        'batch_count': batch_count,
        'completed_batches': completed_batches,
        'generation_contract_version': _safe_int(run.get('generation_contract_version')),
        'response_protocol_version': run.get('response_protocol_version'),
        'executor_mode': run.get('executor_mode'),
        'retry_mode': run.get('retry_mode'),
        'plan_mode': run.get('plan_mode'),
        'planned_batch_count': _safe_int(run.get('planned_batch_count')),
        'completed_batch_count': _safe_int(run.get('completed_batch_count')),
        'highest_contiguous_batch': _safe_int(run.get('highest_contiguous_batch')),
        'active_batch_count': _safe_int(run.get('active_batch_count')),
        'pending_batch_count': _safe_int(run.get('pending_batch_count')),
        'checkpointing_batch_count': _safe_int(run.get('checkpointing_batch_count')),
        'retry_wait_batch_count': _safe_int(run.get('retry_wait_batch_count')),
        'exhausted_batch_count': _safe_int(run.get('exhausted_batch_count')),
        'systemic_failure_circuit_open': bool(run.get('systemic_failure_circuit_open')),
        'systemic_failure_category': run.get('systemic_failure_category'),
        'systemic_failure_signature': run.get('systemic_failure_signature'),
        'checkpointed_row_count': _safe_int(run.get('checkpointed_row_count')),
        'total_chunk_count': total_chunk_count,
        'processed_chunk_count': processed_chunk_count,
        'failed_chunk_count': failed_chunk_count,
        'analysis_phase': run.get('analysis_phase'),
        'analysis_reduce_level': _safe_int(run.get('analysis_reduce_level')),
        'analysis_reduce_node': _safe_int(run.get('analysis_reduce_node')),
        'analysis_reduce_node_count': _safe_int(run.get('analysis_reduce_node_count')),
        'analysis_reduce_plan': run.get('analysis_reduce_plan') if isinstance(run.get('analysis_reduce_plan'), list) else [],
        'progress_percent': progress_percent,
        'created_at': run.get('created_at'),
        'started_at': run.get('started_at'),
        'generation_started_at': run.get('generation_started_at'),
        'generation_completed_at': run.get('generation_completed_at'),
        'updated_at': run.get('updated_at'),
        'completed_at': run.get('completed_at'),
        'last_heartbeat_at': run.get('last_heartbeat_at'),
        'last_message': status_detail.get('status_detail'),
        'status_label': status_detail.get('status_label'),
        'status_tone': status_detail.get('status_tone'),
        'status_detail': status_detail.get('status_detail'),
        'failure_code': (
            safe_failure['failure_code']
            if public_status == TABULAR_EXPORT_STATUS_FAILED
            else None
        ),
        'failure_detail': (
            safe_failure['failure_detail']
            if public_status == TABULAR_EXPORT_STATUS_FAILED
            else None
        ),
        'checkpoint_summary': checkpoint_summary,
        'is_stale': status_detail.get('is_stale'),
        'waiting_for_retry': status_detail.get('waiting_for_retry'),
        'retry_due': status_detail.get('retry_due'),
        'retry_delay_seconds': status_detail.get('retry_delay_seconds'),
        'estimated_remaining_seconds': run.get('estimated_remaining_seconds'),
        'estimated_total_seconds': run.get('estimated_total_seconds'),
        'rows_per_minute': run.get('rows_per_minute'),
        'batch_concurrency': _safe_int(run.get('batch_concurrency')),
        'effective_batch_concurrency': _safe_int(run.get('effective_batch_concurrency')),
        'mismatch_count': _safe_int(run.get('mismatch_count')),
        'retry_count': _safe_int(run.get('retry_count')),
        'transient_failure_count': _safe_int(run.get('transient_failure_count')),
        'auto_retry_exhausted': bool(run.get('auto_retry_exhausted')),
        'last_retry_category': run.get('last_retry_category'),
        'manual_resume_count': _safe_int(run.get('manual_resume_count')),
        'next_attempt_at': run.get('next_attempt_at'),
        'can_resume': can_resume,
        'can_cancel': _can_cancel_run(run),
        'retryable_failure': retryable_failure,
        'artifact_message_id': primary_final_artifact.get('artifact_message_id'),
        'file_name': primary_final_artifact.get('file_name') or run.get('generated_file_name'),
        'generated_artifact': generated_artifact,
        'generated_artifacts': generated_artifacts,
        'artifact_set': {
            'contract_version': artifact_set_manifest.get('contract_version'),
            'set_id': artifact_set_manifest.get('set_id'),
            'lifecycle_state': artifact_set_manifest.get('lifecycle_state'),
            'validation_state': artifact_set_manifest.get('validation_state'),
            'primary_artifact_id': artifact_set_manifest.get('primary_artifact_id'),
            'member_count': len(artifact_set_manifest.get('members') or []),
            'published_member_count': len(generated_artifacts),
            'publication_generation': _safe_int(artifact_set_manifest.get('publication_generation'), minimum=0),
        },
        'structured_export_artifact': structured_export_public_artifact,
        'analysis_artifact': analysis_public_artifact,
        'capability': 'tabular',
        'suppress_assistant_table_export': True,
        'background_export': not (
            str(run.get('status') or '').strip().lower() == TABULAR_EXPORT_STATUS_COMPLETED
            and generated_artifact
        ),
    }


def build_background_tabular_generated_output_metadata(run):
    """Build assistant metadata for a queued or running background export."""
    public_status = _build_run_public_status(run) or {}
    task_type = public_status.get('task_type') or _normalize_tabular_run_task_type((run or {}).get('task_type'))
    is_hierarchical_analysis = task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS
    is_combined = task_type == TABULAR_RUN_TASK_COMBINED
    output_label = str(public_status.get('output_format') or 'json').upper()
    row_count = _safe_int(public_status.get('row_count'))
    public_status.update({
        'export_run_id': public_status.get('run_id'),
        'background_export': True,
        'capability': 'tabular',
        'suppress_assistant_table_export': True,
        'handoff_mode': (
            'background_combined'
            if is_combined
            else 'background_analysis'
            if is_hierarchical_analysis
            else 'background_export'
        ),
        'requested_row_count': row_count,
        'preview_available': False,
        'preview_row_count': 0,
        'foreground_response_policy_version': 'phase2.v1',
        'summary': (
            f"Queued combined tabular analysis and {output_label} export for {row_count} row(s)."
            if is_combined
            else
            f"Queued hierarchical tabular analysis for {row_count} row(s)."
            if is_hierarchical_analysis
            else f"Queued structured {output_label} export for {row_count} row(s)."
        ),
    })
    return public_status


def get_tabular_generated_output_run_status(user_id, run_id):
    normalized_user_id = str(user_id or '').strip()
    normalized_run_id = str(run_id or '').strip()
    if not normalized_user_id or not normalized_run_id:
        return None

    settings = get_settings()
    try:
        run = cosmos_tabular_export_runs_container.read_item(
            item=normalized_run_id,
            partition_key=normalized_user_id,
        )
    except CosmosResourceNotFoundError:
        return None
    screened_status = _screened_run_public_status(run)
    if screened_status is not None:
        return screened_status
    # Legacy completion repair is a bounded, idempotent status-read exception:
    # the partition-authorized run already owns the uploaded artifact, and the
    # missing publication commit is the only mutation performed.
    run = _reconcile_completed_tabular_artifact_set(run)
    return _build_run_public_status(run, settings=settings)


def resume_tabular_generated_output_run(user_id, run_id):
    """Manually requeue a resumable generated-output run from its saved checkpoints."""
    normalized_user_id = str(user_id or '').strip()
    normalized_run_id = str(run_id or '').strip()
    if not normalized_user_id or not normalized_run_id:
        return None

    settings = get_settings()
    try:
        run = _read_run(normalized_user_id, normalized_run_id)
    except CosmosResourceNotFoundError:
        return None

    try:
        _authorize_tabular_export_run_execution(run)
    except (LookupError, PermissionError, ValueError):
        return {
            'success': False,
            'resumed': False,
            'submitted': False,
            'authorization_failed': True,
            'message': 'Background export access is no longer authorized.',
            'run': _build_run_public_status(run, settings=settings),
        }

    status = str(run.get('status') or '').strip().lower()
    if status == TABULAR_EXPORT_STATUS_COMPLETED:
        return {
            'success': True,
            'resumed': False,
            'submitted': False,
            'message': 'Background export is already complete.',
            'run': _build_run_public_status(run, settings=settings),
        }
    if status == TABULAR_EXPORT_STATUS_CANCELED:
        return {
            'success': False,
            'resumed': False,
            'submitted': False,
            'message': 'Canceled background exports cannot be continued.',
            'run': _build_run_public_status(run, settings=settings),
        }
    if not _can_cancel_run(run):
        return {
            'success': False,
            'resumed': False,
            'submitted': False,
            'message': 'Background export is already publishing and cannot be resumed.',
            'run': _build_run_public_status(run, settings=settings),
        }
    if status == TABULAR_EXPORT_STATUS_RUNNING and not _is_stale_running_run(run, settings):
        return {
            'success': True,
            'resumed': False,
            'submitted': False,
            'message': 'Background export is already running.',
            'run': _build_run_public_status(run, settings=settings),
        }
    if (
        status == TABULAR_EXPORT_STATUS_FAILED
        and not _is_retryable_failed_run(run)
        and not _has_exhausted_independent_batch_retries(run)
    ):
        return {
            'success': False,
            'resumed': False,
            'submitted': False,
            'message': 'Background export cannot be continued because the last failure was not retryable.',
            'run': _build_run_public_status(run, settings=settings),
        }

    now = _now_iso()
    reset_batch_retry_count = 0
    if _is_independent_batch_retries_enabled(settings, run):
        reset_batch_retry_count = _reset_exhausted_tabular_batch_retry_records_for_continue(run, now)
    run.update({
        'status': TABULAR_EXPORT_STATUS_QUEUED,
        'updated_at': now,
        'completed_at': None,
        'last_heartbeat_at': now,
        'lease_holder_id': None,
        'lease_expires_at': None,
        'next_attempt_at': now,
        'publishing_started_at': None,
        'last_message': 'Manual resume queued; export will continue from completed checkpoints',
        'transient_failure_count': 0,
        'auto_retry_exhausted': False,
        'last_retry_category': 'manual_resume',
        'retry_wait_batch_count': reset_batch_retry_count,
        'exhausted_batch_count': 0,
        'systemic_failure_circuit_open': False,
        'systemic_failure_category': None,
        'systemic_failure_signature': None,
        'systemic_failure_opened_at': None,
        'manual_resume_count': _safe_int(run.get('manual_resume_count')) + 1,
        'last_manual_resume_at': now,
    })
    try:
        run = _replace_run(run)
    except Exception as exc:
        if getattr(exc, 'status_code', None) not in (409, 412):
            raise
        current_run = _read_run(normalized_user_id, normalized_run_id)
        return {
            'success': False,
            'resumed': False,
            'submitted': False,
            'message': 'Background export state changed. Refresh its status before continuing.',
            'run': _build_run_public_status(current_run, settings=settings),
        }
    submitted = submit_tabular_generated_output_run(normalized_run_id, normalized_user_id)
    run['submitted_to_executor'] = submitted
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background export manually resumed',
        {
            'run_id': normalized_run_id,
            'conversation_id': run.get('conversation_id'),
            'user_id': normalized_user_id,
            'completed_batches': run.get('completed_batches'),
            'batch_count': run.get('batch_count'),
            'processed_rows': run.get('processed_rows'),
            'row_count': run.get('row_count'),
            'submitted_to_executor': submitted,
            'manual_resume_count': run.get('manual_resume_count'),
            'reset_batch_retry_count': reset_batch_retry_count,
        },
        level=logging.INFO,
    )
    return {
        'success': True,
        'resumed': True,
        'submitted': submitted,
        'message': 'Background export was queued to continue from completed checkpoints.',
        'run': _build_run_public_status(run, settings=settings),
    }


CANCELED_BY_USER = 'user'
CANCELED_BY_RUN_END = 'run_ended'
# What a cancelled run says of why, by who stopped it.
_CANCELED_MESSAGES = {
    CANCELED_BY_USER: 'Background structured export canceled by the user',
    CANCELED_BY_RUN_END: 'Background work stopped because the run that waited for it ended',
}


def cancel_tabular_generated_output_run(user_id, run_id, *, canceled_by=CANCELED_BY_USER):
    """Cancel a queued, running, retryable, or failed generated-output run.

    ``canceled_by`` says who stopped it, and the run's record keeps it (from 1.0.381).
    """
    message = _CANCELED_MESSAGES[canceled_by]
    normalized_user_id = str(user_id or '').strip()
    normalized_run_id = str(run_id or '').strip()
    if not normalized_user_id or not normalized_run_id:
        return None

    settings = get_settings()
    try:
        run = _read_run(normalized_user_id, normalized_run_id)
    except CosmosResourceNotFoundError:
        return None

    status = str(run.get('status') or '').strip().lower()
    if status == TABULAR_EXPORT_STATUS_COMPLETED:
        return {
            'success': False,
            'canceled': False,
            'message': 'Completed background exports cannot be canceled.',
            'run': _build_run_public_status(run, settings=settings),
        }
    if status == TABULAR_EXPORT_STATUS_CANCELED:
        return {
            'success': True,
            'canceled': True,
            'message': 'Background export is already canceled.',
            'run': _build_run_public_status(run, settings=settings),
        }
    if not _can_cancel_run(run):
        return {
            'success': False,
            'canceled': False,
            'message': 'Background export is already publishing and can no longer be canceled.',
            'run': _build_run_public_status(run, settings=settings),
        }

    now = _now_iso()
    run.update({
        'status': TABULAR_EXPORT_STATUS_CANCELED,
        'updated_at': now,
        'completed_at': now,
        'last_heartbeat_at': now,
        'lease_holder_id': None,
        'lease_expires_at': None,
        'next_attempt_at': None,
        'last_message': message,
        'last_error': None,
        'canceled_at': now,
        'canceled_by': canceled_by,
    })
    try:
        run = _replace_run(run)
    except Exception as exc:
        if getattr(exc, 'status_code', None) not in (409, 412):
            raise
        current_run = _read_run(normalized_user_id, normalized_run_id)
        return {
            'success': False,
            'canceled': False,
            'message': 'Background export state changed. Refresh its status before canceling.',
            'run': _build_run_public_status(current_run, settings=settings),
        }
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background export canceled',
        {
            'run_id': normalized_run_id,
            'conversation_id': run.get('conversation_id'),
            'user_id': normalized_user_id,
            'completed_batches': run.get('completed_batches'),
            'processed_rows': run.get('processed_rows'),
        },
        level=logging.INFO,
    )
    return {
        'success': True,
        'canceled': True,
        'message': 'Background export canceled.',
        'run': _build_run_public_status(run, settings=settings),
    }


def _read_run(user_id, run_id):
    return cosmos_tabular_export_runs_container.read_item(
        item=run_id,
        partition_key=user_id,
    )


def _raise_if_tabular_export_canceled(run):
    current_run = _read_run(run.get('user_id'), run.get('id'))
    current_status = str(current_run.get('status') or '').strip().lower()
    if current_status == TABULAR_EXPORT_STATUS_CANCELED:
        run.clear()
        run.update(current_run)
        raise TabularExportCanceledError('Background structured export was canceled')

    claim_matches = (
        current_status == TABULAR_EXPORT_STATUS_RUNNING
        and str(current_run.get('lease_holder_id') or '') == str(run.get('lease_holder_id') or '')
        and _safe_int(current_run.get('lease_generation')) == _safe_int(run.get('lease_generation'))
    )
    if not claim_matches:
        raise TabularExportLeaseLostError('Background structured export worker lost its claim')
    if run.get('compute_context') is not None or current_run.get('compute_context') is not None:
        if any(
            current_run.get(field) != run.get(field)
            for field in ('execution_policy', 'compute_context', 'source_descriptor')
        ):
            raise TabularExportLeaseLostError('Native computation ownership changed.')

    _authorize_tabular_export_run_execution(run)
    run['_etag'] = current_run.get('_etag')
    return current_run


def _replace_claimed_run(run):
    try:
        return _replace_run(run)
    except Exception as exc:
        if getattr(exc, 'status_code', None) in (409, 412):
            raise TabularExportLeaseLostError(
                'Background structured export worker lost its claim'
            ) from exc
        raise


def _replace_run(run):
    return cosmos_tabular_export_runs_container.replace_item(
        item=run.get('id'),
        body=run,
        etag=run.get('_etag'),
        match_condition=MatchConditions.IfNotModified,
    )


def _lease_holder_id():
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex}"


def _is_stale_running_run(run, settings):
    rollout_settings = _get_tabular_generation_rollout_settings_for_run(run, settings)
    stale_seconds = _safe_int(
        rollout_settings.get('tabular_generation_stale_seconds'),
        default=TABULAR_EXPORT_DEFAULT_STALE_SECONDS,
        minimum=60,
        maximum=900,
    )
    if str((run or {}).get('executor_mode') or '').strip() != TABULAR_EXECUTOR_MODE_ROLLING_POOL:
        batch_timeout_seconds = _settings_int(
            settings,
            'tabular_generated_output_batch_timeout_seconds',
            TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
            minimum=30,
            maximum=900,
        )
        stale_seconds = max(stale_seconds, batch_timeout_seconds + 60)
    last_heartbeat = str(run.get('last_heartbeat_at') or run.get('updated_at') or '').strip()
    if not last_heartbeat:
        return True
    try:
        last_heartbeat_time = datetime.fromisoformat(last_heartbeat)
    except ValueError:
        return True
    if last_heartbeat_time.tzinfo is None:
        last_heartbeat_time = last_heartbeat_time.replace(tzinfo=timezone.utc)
    return last_heartbeat_time <= _now_utc() - timedelta(seconds=stale_seconds)


def _try_claim_run(user_id, run_id, settings):
    try:
        run = _read_run(user_id, run_id)
    except CosmosResourceNotFoundError:
        return None

    status = str(run.get('status') or '').strip().lower()
    if status in TABULAR_EXPORT_TERMINAL_STATUSES:
        retryable_failed_run = status == TABULAR_EXPORT_STATUS_FAILED and _can_auto_retry_failed_run(run, settings)
        if not retryable_failed_run:
            return None
    if status == TABULAR_EXPORT_STATUS_RUNNING and not _is_stale_running_run(run, settings):
        return None

    lease_seconds = _settings_int(
        settings,
        'tabular_generated_output_lease_seconds',
        TABULAR_EXPORT_DEFAULT_LEASE_SECONDS,
        minimum=60,
    )
    now = _now_utc()
    run.update({
        'status': TABULAR_EXPORT_STATUS_RUNNING,
        'started_at': run.get('started_at') or now.isoformat(),
        'generation_started_at': run.get('generation_started_at') or now.isoformat(),
        'attempt_started_at': now.isoformat(),
        'updated_at': now.isoformat(),
        'completed_at': None,
        'generation_completed_at': None,
        'last_heartbeat_at': now.isoformat(),
        'lease_holder_id': _lease_holder_id(),
        'lease_generation': _safe_int(run.get('lease_generation')) + 1,
        'lease_expires_at': (now + timedelta(seconds=lease_seconds)).isoformat(),
        'next_attempt_at': None,
        'last_message': 'Background structured export is running',
    })
    _sync_tabular_generation_contract_fields(run)
    try:
        return _replace_run(run)
    except Exception as exc:
        status_code = getattr(exc, 'status_code', None)
        if status_code not in (409, 412):
            log_event(
                '[TABULAR_GENERATED_OUTPUT] Background export run claim failed',
                {'run_id': run_id, 'user_id': user_id, 'status_code': status_code, 'error': str(exc)},
                level=logging.WARNING,
            )
        return None


def _mark_run_failed(run, error_message, stage):
    """Record the run as failed, with its closed code and the stage it failed in (from 1.0.221).

    This is the one place a run's status becomes failed. ``stage`` is where the run was; a
    ``TabularRunFailure`` states its own code, stage and column, which win. Until 1.0.221 a
    failed run had a code read from its error text and no stage, and the orchestration bridge
    passed on neither: in run 24 ten failures of one table reached the planner as
    ``result_invalid`` with nothing to act on.
    """
    stage = getattr(error_message, TABULAR_RUN_FAILURE_STAGE_ATTRIBUTE, None) or stage
    if stage not in TABULAR_RUN_FAILURE_STAGES:
        raise ValueError('A failed tabular run needs a known stage.')
    stated = error_message if isinstance(error_message, TabularRunFailure) else None
    now = _now_iso()
    run.update({
        'status': TABULAR_EXPORT_STATUS_FAILED,
        'updated_at': now,
        'completed_at': now,
        'last_heartbeat_at': now,
        'active_batch_count': 0,
        'last_error': str(error_message or 'Unknown error')[:1000],
        'last_message': 'Background structured export failed',
        'failure_stage': stated.stage if stated else stage,
    })
    run.pop('failure_column', None)
    run.pop('failure_stated', None)
    if isinstance(error_message, BlobContainerUnavailableError):
        run['failure_code'] = STORAGE_FAILURE_CODE
    elif stated:
        run.update({'failure_code': stated.failure_code, 'failure_stated': True})
        if stated.column is not None:
            run['failure_column'] = stated.column
    else:
        run.pop('failure_code', None)
    run['failure_code'] = _build_safe_tabular_run_failure(run)['failure_code']
    run['performance_summary'] = _build_tabular_generation_performance_summary(run, completed_at=now)
    try:
        run = _replace_claimed_run(run)
    except TabularExportLeaseLostError:
        return _read_run(run.get('user_id'), run.get('id'))
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background export run failed',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'user_id': run.get('user_id'),
            'completed_batches': run.get('completed_batches'),
            'batch_count': run.get('batch_count'),
            'processed_rows': run.get('processed_rows'),
            'row_count': run.get('row_count'),
            'error': str(error_message or '')[:1000],
            'failure_code': run.get('failure_code'), 'failure_stage': run.get('failure_stage'),
            **run.get('performance_summary', {}),
        },
        level=logging.ERROR,
        exceptionTraceback=True,
    )
    return run


def _get_auto_retry_limit_for_category(settings, retry_category):
    if retry_category == 'model_validation':
        return _settings_int(
            settings,
            'tabular_generated_output_model_validation_auto_retries',
            TABULAR_EXPORT_DEFAULT_MODEL_VALIDATION_AUTO_RETRIES,
            minimum=0,
            maximum=10,
        )
    return _settings_int(
        settings,
        'tabular_generated_output_max_transient_failures',
        TABULAR_EXPORT_DEFAULT_MAX_TRANSIENT_FAILURES,
        minimum=1,
        maximum=100,
    )


def _mark_run_retryable(run, error_message, settings, retry_category='transient', *, stage):
    normalized_retry_category = str(retry_category or 'transient').strip().lower() or 'transient'
    transient_failure_count = _safe_int(run.get('transient_failure_count')) + 1
    max_auto_retries = _get_auto_retry_limit_for_category(settings, normalized_retry_category)
    if transient_failure_count > max_auto_retries:
        exhausted_message = (
            'Max automatic model-output retry attempts exceeded; last error: '
            if normalized_retry_category == 'model_validation'
            else 'Max transient retry attempts exceeded; last error: '
        )
        run['auto_retry_exhausted'] = True
        run['last_retry_category'] = normalized_retry_category
        run['last_auto_retry_exhausted_at'] = _now_iso()
        return _mark_run_failed(
            run,
            f'{exhausted_message}{error_message}',
            stage,
        )

    now = _now_utc()
    retry_delay_seconds = min(300, 15 * transient_failure_count)
    next_attempt_at = (now + timedelta(seconds=retry_delay_seconds)).isoformat()
    run.update({
        'status': TABULAR_EXPORT_STATUS_QUEUED,
        'updated_at': now.isoformat(),
        'completed_at': None,
        'last_heartbeat_at': now.isoformat(),
        'lease_holder_id': None,
        'lease_expires_at': None,
        'active_batch_count': 0,
        'last_error': str(error_message or 'Transient background export error')[:1000],
        'last_message': (
            'Background structured export will retry after model-output validation failed'
            if normalized_retry_category == 'model_validation'
            else 'Background structured export will resume after a transient connection error'
        ),
        'transient_failure_count': transient_failure_count,
        'last_retry_category': normalized_retry_category,
        'auto_retry_exhausted': False,
        'next_attempt_at': next_attempt_at,
    })
    try:
        run = _replace_claimed_run(run)
    except TabularExportLeaseLostError:
        return _read_run(run.get('user_id'), run.get('id'))
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background export run requeued after transient failure',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'user_id': run.get('user_id'),
            'completed_batches': run.get('completed_batches'),
            'batch_count': run.get('batch_count'),
            'processed_rows': run.get('processed_rows'),
            'row_count': run.get('row_count'),
            'transient_failure_count': transient_failure_count,
            'max_transient_failures': max_auto_retries,
            'retry_category': normalized_retry_category,
            'next_attempt_at': next_attempt_at,
            'error': str(error_message or '')[:1000],
        },
        level=logging.WARNING,
    )
    return run


def _is_schema_discovery_progress_window(run, completed_batches, window_batch_count):
    return (
        _safe_int(completed_batches) == 1
        and _safe_int(window_batch_count) == 1
        and _safe_int((run or {}).get('batch_count')) > 1
        and _safe_int((run or {}).get('batch_concurrency')) > 1
    )


def _calculate_window_throughput(
    run,
    processed_rows,
    window_rows,
    window_elapsed_seconds,
    completed_at,
):
    recent_windows = list(run.get('recent_progress_windows') or [])[-9:]
    normalized_window_rows = _safe_int(window_rows)
    normalized_window_seconds = max(_safe_float(window_elapsed_seconds), 0.0)
    if normalized_window_rows > 0 and normalized_window_seconds > 0:
        recent_windows.append({
            'row_count': normalized_window_rows,
            'elapsed_seconds': round(normalized_window_seconds, 3),
            'completed_at': completed_at.isoformat(),
        })

    sampled_rows = sum(_safe_int(window.get('row_count')) for window in recent_windows)
    sampled_seconds = sum(
        max(_safe_float(window.get('elapsed_seconds')), 0.0)
        for window in recent_windows
    )
    rows_per_minute = None
    estimated_total_seconds = None
    estimated_remaining_seconds = None
    if sampled_rows > 0 and sampled_seconds > 0:
        rows_per_second = sampled_rows / sampled_seconds
        row_count = _safe_int(run.get('row_count'))
        rows_per_minute = round(rows_per_second * 60, 2)
        estimated_total_seconds = round(row_count / rows_per_second, 1)
        estimated_remaining_seconds = round(
            max(row_count - _safe_int(processed_rows), 0) / rows_per_second,
            1,
        )

    return {
        'recent_progress_windows': recent_windows,
        'rows_per_minute': rows_per_minute,
        'estimated_total_seconds': estimated_total_seconds,
        'estimated_remaining_seconds': estimated_remaining_seconds,
    }


def _build_tabular_generation_performance_summary(run, completed_at=None):
    completed_time = _parse_iso_datetime(completed_at or (run or {}).get('completed_at')) or _now_utc()

    def elapsed_seconds(started_at):
        started_time = _parse_iso_datetime(started_at)
        if not started_time:
            return None
        return round(max((completed_time - started_time).total_seconds(), 0.0), 3)

    planner_started_at = (run or {}).get('planner_started_at')
    planner_completed_at = _parse_iso_datetime((run or {}).get('planner_completed_at'))
    planner_started_time = _parse_iso_datetime(planner_started_at)
    created_time = _parse_iso_datetime((run or {}).get('created_at'))
    started_time = _parse_iso_datetime((run or {}).get('started_at'))
    planning_latency_seconds = None
    if planner_started_time and planner_completed_at:
        planning_latency_seconds = round(
            max((planner_completed_at - planner_started_time).total_seconds(), 0.0),
            3,
        )
    queue_latency_seconds = None
    if created_time and started_time:
        queue_latency_seconds = round(
            max((started_time - created_time).total_seconds(), 0.0),
            3,
        )

    return {
        'planning_latency_seconds': planning_latency_seconds,
        'queue_latency_seconds': queue_latency_seconds,
        'generation_elapsed_seconds': elapsed_seconds((run or {}).get('generation_started_at')),
        'end_to_end_elapsed_seconds': elapsed_seconds((run or {}).get('created_at')),
        'durable_rows_per_minute': (run or {}).get('rows_per_minute'),
        'configured_concurrency': _safe_int((run or {}).get('batch_concurrency')),
        'effective_concurrency': _safe_int((run or {}).get('effective_batch_concurrency')),
        'retry_count': _safe_int((run or {}).get('retry_count')),
        'transient_failure_count': _safe_int((run or {}).get('transient_failure_count')),
        'row_count': _safe_int((run or {}).get('row_count')),
        'completed_row_count': _safe_int((run or {}).get('processed_rows')),
        'batch_count': _safe_int((run or {}).get('batch_count')),
        'completed_batch_count': _safe_int((run or {}).get('completed_batch_count')),
        'rollout_cohort': ((run or {}).get('generation_rollout_settings') or {}).get(
            'tabular_generation_rollout_cohort'
        ),
        'plan_mode': (run or {}).get('plan_mode'),
        'executor_mode': (run or {}).get('executor_mode'),
        'response_protocol_version': (run or {}).get('response_protocol_version'),
        'retry_mode': (run or {}).get('retry_mode'),
    }


def _update_run_progress(
    run,
    completed_batches,
    processed_rows,
    window_rows,
    window_elapsed_seconds,
    window_batch_count,
    mismatch_count=0,
):
    now = _now_utc()
    active_processing_seconds = max(_safe_float(run.get('active_processing_seconds')), 0.0)
    active_processing_seconds += max(_safe_float(window_elapsed_seconds), 0.0)
    batch_count = _safe_int(run.get('batch_count'))
    recent_batches = list(run.get('recent_batches') or [])[-9:]
    recent_batches.append({
        'batch_number': completed_batches,
        'batch_count': _safe_int(window_batch_count),
        'row_count': _safe_int(window_rows),
        'elapsed_seconds': round(_safe_float(window_elapsed_seconds), 3),
        'completed_at': now.isoformat(),
    })
    is_schema_discovery_window = _is_schema_discovery_progress_window(
        run,
        completed_batches,
        window_batch_count,
    )
    throughput = _calculate_window_throughput(
        run,
        processed_rows,
        0 if is_schema_discovery_window else window_rows,
        0 if is_schema_discovery_window else window_elapsed_seconds,
        now,
    )
    run.update({
        'completed_batches': completed_batches,
        'processed_rows': processed_rows,
        'processed_chunk_count': completed_batches,
        'updated_at': now.isoformat(),
        'last_heartbeat_at': now.isoformat(),
        'active_processing_seconds': round(active_processing_seconds, 3),
        'effective_batch_concurrency': _safe_int(window_batch_count),
        'mismatch_count': _safe_int(run.get('mismatch_count')) + _safe_int(mismatch_count),
        'last_message': f"Processed structured export batch {completed_batches} of {batch_count}",
        'recent_batches': recent_batches,
    })
    run.update(_build_generation_progress_contract_fields(run, completed_batches, processed_rows))
    run.update(throughput)
    return _replace_claimed_run(run)


def _log_progress_if_due(run, last_logged_at):
    now_monotonic = time.monotonic()
    if last_logged_at and now_monotonic - last_logged_at < TABULAR_EXPORT_PROGRESS_LOG_INTERVAL_SECONDS:
        return last_logged_at

    batch_count = _safe_int(run.get('batch_count'))
    completed_batches = _safe_int(run.get('completed_batches'))
    progress_percent = round((completed_batches / batch_count) * 100, 2) if batch_count else 0.0
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background export progress',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'user_id': run.get('user_id'),
            'source_file_name': run.get('source_file_name'),
            'output_format': run.get('output_format'),
            'completed_batches': completed_batches,
            'batch_count': batch_count,
            'processed_rows': run.get('processed_rows'),
            'row_count': run.get('row_count'),
            'progress_percent': progress_percent,
            'estimated_remaining_seconds': run.get('estimated_remaining_seconds'),
            'rows_per_minute': run.get('rows_per_minute'),
            'batch_concurrency': run.get('batch_concurrency'),
            'effective_batch_concurrency': run.get('effective_batch_concurrency'),
            'active_batch_count': run.get('active_batch_count'),
            'pending_batch_count': run.get('pending_batch_count'),
            'checkpointing_batch_count': run.get('checkpointing_batch_count'),
            'mismatch_count': run.get('mismatch_count'),
        },
        debug_only=True,
    )
    return now_monotonic


def iter_tabular_output_records(run, *, include_lineage=False, check_callback=None):
    """Read every validated native checkpoint in source order, one batch at a time."""
    output_schema = list(run.get('output_schema') or [])
    public_schema = _get_tabular_run_serialized_public_schema(run)
    if not output_schema or not public_schema or TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD not in output_schema:
        raise ValueError('Generated output schema is incomplete.')
    expected_count = _safe_int(run.get('row_count'))
    batch_count = _safe_int(run.get('batch_count'))
    count = 0
    for batch_number in range(1, batch_count + 1):
        if check_callback is not None:
            check_callback()
        path = _output_blob_path(run.get('user_id'), run.get('conversation_id'), run.get('id'), batch_number)
        _validate_tabular_output_checkpoint_metadata(run, path, batch_number)
        entries = _download_json_blob(path)
        if not isinstance(entries, list):
            raise ValueError('A native output checkpoint is malformed.')
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != set(output_schema):
                raise ValueError('A native output checkpoint has schema drift.')
            if run.get('execution_policy') == 'data_only' and type(entry.get(TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD)) is not int:
                raise ValueError('Native source row order is invalid.')
            if _safe_int(entry[TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD]) != count + 1:
                raise ValueError('Native source row order has a gap or overlap.')
            ordered = {field: entry[field] for field in output_schema}
            public = project_structured_deliverable_row(ordered, public_schema, require_all_fields=True)
            count += 1
            if count > expected_count:
                raise ValueError('Native output contains more rows than expected.')
            yield ordered if include_lineage else public
    if check_callback is not None:
        check_callback()
    if count != expected_count:
        raise ValueError('Native output row count does not match the expected count.')


def _write_ordered_output_stream(run, output_stream):
    expected_row_count = _safe_int(run.get('row_count'))
    output_format = str(run.get('output_format') or 'json').strip().lower() or 'json'
    output_schema = list(run.get('output_schema') or [])
    public_output_schema = _get_tabular_run_serialized_public_schema(run)
    if not output_schema:
        raise ValueError('Generated output schema is missing')
    if not public_output_schema:
        raise ValueError('Generated public output schema is missing')
    if TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD not in output_schema:
        raise ValueError('Generated output schema is missing source row order')

    csv_writer = None
    safe_output_schema = None
    if output_format == 'csv':
        safe_output_schema = build_safe_csv_headers(public_output_schema)
        csv_writer = csv.DictWriter(output_stream, fieldnames=safe_output_schema, lineterminator='\n')
        csv_writer.writeheader()
    elif output_format == 'xml':
        output_stream.write('<?xml version="1.0" encoding="UTF-8"?>\n<GeneratedOutput>\n')
    elif output_format == 'md':
        output_stream.write('# Row-by-Row Tabular Analysis\n\n')
        output_stream.write(
            f"Source file: {run.get('source_file_name') or 'unknown file'}  \n"
            f"Rows: {expected_row_count:,}\n\n"
        )
    else:
        output_stream.write('[\n')

    written_row_count = 0
    for ordered_entry in iter_tabular_output_records(run, include_lineage=True):
        source_row_number = ordered_entry[TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD]
        public_entry = project_structured_deliverable_row(
            ordered_entry, public_output_schema, require_all_fields=True,
        )
        if csv_writer:
            csv_writer.writerow({
                safe_field_name: _serialize_generated_output_value(public_entry.get(field_name))
                for field_name, safe_field_name in zip(public_output_schema, safe_output_schema)
            })
        elif output_format == 'xml':
            _write_generated_xml_row(output_stream, public_entry)
        elif output_format == 'md':
            source_row_identity = _normalize_analysis_text(
                ordered_entry.get(TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD), max_chars=200,
            )
            identity_suffix = f": {source_row_identity}" if source_row_identity else ''
            output_stream.write(f"## Row {source_row_number}{_escape_markdown_text(identity_suffix)}\n\n")
            row_questions = list((run or {}).get('row_analysis_questions') or [])
            for field_index, field_name in enumerate(public_output_schema, start=1):
                question_label = (
                    _normalize_analysis_text(row_questions[field_index - 1], max_chars=500)
                    if field_index <= len(row_questions)
                    else str(field_name or '').replace('_', ' ').strip().title()
                )
                field_value = _escape_markdown_text(_serialize_generated_output_value(public_entry.get(field_name)))
                output_stream.write(f"{field_index}. **{_escape_markdown_text(question_label)}**\n\n")
                for value_line in field_value.split('\n'):
                    output_stream.write(f"   {value_line}\n")
                output_stream.write('\n')
        else:
            if written_row_count:
                output_stream.write(',\n')
            output_stream.write(json.dumps(public_entry, default=str, ensure_ascii=False))
        written_row_count += 1

    if output_format == 'xml':
        output_stream.write('</GeneratedOutput>\n')
    elif output_format not in {'csv', 'md'}:
        output_stream.write('\n]\n')
    if written_row_count != expected_row_count:
        raise ValueError(
            f'Final output row count {written_row_count} does not match expected count {expected_row_count}'
        )
    return written_row_count


def _build_structured_export_preview_rows(run):
    output_schema = list((run or {}).get('output_schema') or [])
    public_output_schema = _get_tabular_run_serialized_public_schema(run)
    if not output_schema:
        return []
    if not public_output_schema:
        return []

    output_format = str((run or {}).get('output_format') or 'json').strip().lower() or 'json'
    preview_schema = (
        build_safe_csv_headers(public_output_schema)
        if output_format == 'csv'
        else public_output_schema
    )
    preview_rows = []
    preview_char_count = 0
    expected_source_row_number = 1
    batch_count = _safe_int((run or {}).get('batch_count'))
    for batch_number in range(1, batch_count + 1):
        batch_blob_path = _output_blob_path(
            (run or {}).get('user_id'),
            (run or {}).get('conversation_id'),
            (run or {}).get('id'),
            batch_number,
        )
        _validate_tabular_output_checkpoint_metadata(run, batch_blob_path, batch_number)
        batch_entries = _download_json_blob(batch_blob_path)
        if not isinstance(batch_entries, list):
            raise ValueError(f'Output checkpoint {batch_number}/{batch_count} was not a JSON array')

        for batch_row_index, entry in enumerate(batch_entries, start=1):
            if not isinstance(entry, dict) or set(entry) != set(output_schema):
                raise ValueError(
                    f'Output checkpoint {batch_number}/{batch_count} row {batch_row_index} has schema drift'
                )
            source_row_number = _safe_int(entry.get(TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD))
            if source_row_number != expected_source_row_number:
                raise ValueError(
                    f'Source row order gap or overlap: expected {expected_source_row_number}, '
                    f'found {source_row_number}'
                )

            preview_row = {}
            public_entry = project_structured_deliverable_row(
                entry,
                public_output_schema,
                require_all_fields=True,
            )
            for field_name, preview_field_name in zip(public_output_schema, preview_schema):
                rendered_value = _serialize_generated_output_value(public_entry.get(field_name))
                if len(rendered_value) > TABULAR_EXPORT_ARTIFACT_PREVIEW_CELL_MAX_CHARS:
                    rendered_value = (
                        f'{rendered_value[:TABULAR_EXPORT_ARTIFACT_PREVIEW_CELL_MAX_CHARS - 3]}...'
                    )
                preview_row[preview_field_name] = rendered_value

            preview_row_char_count = len(json.dumps(preview_row, ensure_ascii=False, separators=(',', ':')))
            if (
                preview_rows
                and preview_char_count + preview_row_char_count > TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_CHARS
            ):
                return preview_rows
            preview_rows.append(preview_row)
            preview_char_count += preview_row_char_count
            expected_source_row_number += 1
            if len(preview_rows) >= TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_ROWS:
                return preview_rows

    return preview_rows


def _build_artifact_metadata(
    uploaded_message,
    generated_file_name,
    output_format,
    preview_rows=None,
    preview_text='',
    suppress_assistant_text=False,
):
    uploaded_message = uploaded_message or {}
    normalized_preview_rows = list(preview_rows or [])[:TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_ROWS]
    return {
        'artifact_message_id': uploaded_message.get('id'),
        'file_name': uploaded_message.get('file_name') or generated_file_name,
        'blob_container': uploaded_message.get('blob_container'),
        'blob_path': uploaded_message.get('blob_path'),
        'capability': uploaded_message.get('capability') or 'tabular',
        'output_format': uploaded_message.get('output_format') or output_format,
        'preview_rows': normalized_preview_rows,
        'preview_columns': list(normalized_preview_rows[0]) if normalized_preview_rows else [],
        'preview_text': str(preview_text or '')[:TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_CHARS],
        'suppress_assistant_text': bool(suppress_assistant_text),
    }


def _normalize_tabular_artifact_lifecycle_state(value, allowed_states, default_state):
    normalized_state = str(value or '').strip().lower()
    if normalized_state in allowed_states:
        return normalized_state
    return default_state


def _normalize_tabular_artifact_format(value, fallback_format='json'):
    normalized_format = str(value or '').strip().lower().lstrip('.')
    if normalized_format:
        return normalized_format[:20]
    return str(fallback_format or 'json').strip().lower().lstrip('.')[:20] or 'json'


def _normalize_tabular_artifact_role(value, fallback_role=ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT):
    normalized_role = str(value or '').strip().lower()
    if normalized_role in {
        ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS,
        ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT,
        ANALYSIS_ARTIFACT_ROLE_SUPPORTING_OUTPUT,
    }:
        return normalized_role
    return fallback_role


def _normalize_tabular_artifact_member_id(value, role, output_format, request_order):
    normalized_value = re.sub(r'[^a-z0-9_-]+', '-', str(value or '').strip().lower())
    normalized_value = re.sub(r'-+', '-', normalized_value).strip('-')
    if normalized_value:
        return normalized_value[:96]
    if role == ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS:
        return 'analysis'
    return f'requested-{output_format or request_order}'[:96]


def _get_tabular_run_deliverable_contract(run):
    planner_metadata = (run or {}).get('tabular_planner_metadata')
    if not isinstance(planner_metadata, dict):
        return {}
    deliverable_contract = planner_metadata.get('deliverable_contract')
    if not isinstance(deliverable_contract, dict):
        return {}
    normalized_contract = dict(deliverable_contract)
    if not list(normalized_contract.get('requested_artifacts') or []):
        # Every durable task publishes at least one artifact; empty lists only
        # occur on legacy or malformed durable contracts.
        task_type = _normalize_tabular_run_task_type((run or {}).get('task_type'))
        normalized_contract['requested_artifacts'] = _default_artifact_descriptors_for_run(run)
        normalized_contract['analysis_required'] = task_type in {
            TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS,
            TABULAR_RUN_TASK_COMBINED,
        }
        normalized_contract['primary_artifact_role'] = (
            ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS
            if normalized_contract['analysis_required']
            else ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT
        )
    return normalized_contract


def _normalize_artifact_descriptor(raw_descriptor, fallback_order=0):
    raw_descriptor = raw_descriptor if isinstance(raw_descriptor, dict) else {}
    request_order = _safe_int(raw_descriptor.get('request_order'), default=fallback_order, minimum=0)
    role = _normalize_tabular_artifact_role(raw_descriptor.get('role'))
    output_format = _normalize_tabular_artifact_format(
        raw_descriptor.get('format') or raw_descriptor.get('output_format'),
        fallback_format='md' if role == ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS else 'json',
    )
    member_id = _normalize_tabular_artifact_member_id(
        raw_descriptor.get('artifact_id') or raw_descriptor.get('member_id'),
        role,
        output_format,
        request_order,
    )
    return {
        'member_id': member_id,
        'artifact_id': member_id,
        'role': role,
        'format': output_format,
        'required': bool(raw_descriptor.get('required', True)),
        'request_order': request_order,
    }


def _default_artifact_descriptors_for_run(run):
    task_type = _normalize_tabular_run_task_type((run or {}).get('task_type'))
    output_format = _normalize_tabular_artifact_format((run or {}).get('output_format'), fallback_format='json')
    if task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS:
        return [{
            'artifact_id': 'analysis',
            'role': ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS,
            'format': 'md',
            'required': True,
            'request_order': 0,
        }]
    if task_type == TABULAR_RUN_TASK_COMBINED:
        return [
            {
                'artifact_id': 'analysis',
                'role': ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS,
                'format': 'md',
                'required': True,
                'request_order': 0,
            },
            {
                'artifact_id': f'requested-{output_format}',
                'role': ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT,
                'format': output_format,
                'required': True,
                'request_order': 1,
            },
        ]
    return [{
        'artifact_id': f'requested-{output_format}',
        'role': ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT,
        'format': output_format,
        'required': True,
        'request_order': 0,
    }]


def _get_artifact_descriptors_for_run(run):
    deliverable_contract = _get_tabular_run_deliverable_contract(run)
    contract_artifacts = list(deliverable_contract.get('requested_artifacts') or [])
    if not contract_artifacts:
        contract_artifacts = _default_artifact_descriptors_for_run(run)
    descriptors = [
        _normalize_artifact_descriptor(raw_descriptor, fallback_order=index)
        for index, raw_descriptor in enumerate(contract_artifacts)
    ]
    return sorted(descriptors, key=lambda descriptor: (
        _safe_int(descriptor.get('request_order'), minimum=0),
        str(descriptor.get('member_id') or ''),
    ))


def _get_primary_artifact_member_id(run, descriptors):
    deliverable_contract = _get_tabular_run_deliverable_contract(run)
    primary_role = str(deliverable_contract.get('primary_artifact_role') or '').strip().lower()
    if not primary_role:
        task_type = _normalize_tabular_run_task_type((run or {}).get('task_type'))
        primary_role = (
            ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS
            if task_type in {TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS, TABULAR_RUN_TASK_COMBINED}
            else ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT
        )
    for descriptor in descriptors:
        if descriptor.get('role') == primary_role:
            return descriptor.get('member_id')
    return descriptors[0].get('member_id') if descriptors else ''


def _get_structured_artifact_member_id(run):
    output_format = _normalize_tabular_artifact_format((run or {}).get('output_format'), fallback_format='json')
    for descriptor in _get_artifact_descriptors_for_run(run):
        if (
            descriptor.get('role') == ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT
            and descriptor.get('format') == output_format
        ):
            return descriptor.get('member_id')
    return f'requested-{output_format}'


def _get_structured_artifact_descriptors_for_run(run):
    descriptors = [
        descriptor for descriptor in _get_artifact_descriptors_for_run(run)
        if descriptor.get('role') == ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT
    ]
    if descriptors:
        return descriptors
    output_format = _normalize_tabular_artifact_format((run or {}).get('output_format'), fallback_format='json')
    return [{
        'member_id': f'requested-{output_format}',
        'artifact_id': f'requested-{output_format}',
        'role': ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT,
        'format': output_format,
        'required': True,
        'request_order': 0,
    }]


def _get_structured_export_artifact_for_member(run, member):
    member_id = str((member or {}).get('member_id') or '').strip()
    member_format = str((member or {}).get('format') or '').strip().lower()
    for artifact in list((run or {}).get('structured_export_artifacts') or []):
        if not isinstance(artifact, dict):
            continue
        if str(artifact.get('artifact_id') or artifact.get('member_id') or '').strip() == member_id:
            return artifact
    artifact = (run or {}).get('structured_export_artifact') if isinstance((run or {}).get('structured_export_artifact'), dict) else {}
    if artifact and str(artifact.get('output_format') or '').strip().lower() == member_format:
        return artifact
    if artifact and not (run or {}).get('structured_export_artifacts'):
        return artifact
    return {}


def _get_analysis_artifact_member_id(run):
    for descriptor in _get_artifact_descriptors_for_run(run):
        if descriptor.get('role') == ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS:
            return descriptor.get('member_id')
    return 'analysis'


def _build_artifact_member_idempotency_key(run, member):
    role = str((member or {}).get('role') or '').strip().lower()
    output_format = str((member or {}).get('format') or '').strip().lower()
    member_id = str((member or {}).get('member_id') or '').strip()
    run_id = (run or {}).get('id')
    if role == ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS and output_format == 'md':
        return f'tabular-hierarchical-analysis:{run_id}'
    if role == ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT and output_format == (run or {}).get('output_format'):
        return f'tabular-generated-output:{run_id}'
    return f'tabular-artifact-set:{run_id}:{member_id}'


def _build_artifact_set_member(run, descriptor, existing_member=None):
    existing_member = existing_member if isinstance(existing_member, dict) else {}
    lifecycle_state = _normalize_tabular_artifact_lifecycle_state(
        existing_member.get('lifecycle_state'),
        TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STATES,
        TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PLANNED,
    )
    validation_state = str(existing_member.get('validation_state') or '').strip().lower()[:40]
    member = {
        'member_id': descriptor.get('member_id'),
        'artifact_id': descriptor.get('artifact_id') or descriptor.get('member_id'),
        'role': descriptor.get('role'),
        'format': descriptor.get('format'),
        'required': bool(descriptor.get('required', True)),
        'request_order': _safe_int(descriptor.get('request_order'), minimum=0),
        'lifecycle_state': lifecycle_state,
        'validation_state': validation_state or TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PLANNED,
        'artifact_message_id': existing_member.get('artifact_message_id'),
        'file_name': existing_member.get('file_name'),
        'capability': existing_member.get('capability') or 'tabular',
        'output_format': existing_member.get('output_format') or descriptor.get('format'),
        'row_count': _safe_int(existing_member.get('row_count'), default=_safe_int((run or {}).get('row_count'))),
        'preview_rows': list(existing_member.get('preview_rows') or [])[:TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_ROWS],
        'preview_columns': list(existing_member.get('preview_columns') or [])[:TABULAR_GENERATION_PLAN_MAX_FIELDS + 2],
        'preview_text': str(existing_member.get('preview_text') or '')[:TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_CHARS],
        'suppress_assistant_text': bool(existing_member.get('suppress_assistant_text', True)),
    }
    member['idempotency_key'] = existing_member.get('idempotency_key') or _build_artifact_member_idempotency_key(
        run,
        member,
    )
    return member


def _artifact_lifecycle_for_existing_run_artifact(run, artifact):
    artifact = artifact if isinstance(artifact, dict) else {}
    status = str((run or {}).get('status') or '').strip().lower()
    if not artifact.get('artifact_message_id'):
        return TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PLANNED
    if status == TABULAR_EXPORT_STATUS_COMPLETED:
        return TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PUBLISHED
    if status == TABULAR_EXPORT_STATUS_CANCELED:
        return TABULAR_ARTIFACT_MEMBER_LIFECYCLE_CANCELED
    if status == TABULAR_EXPORT_STATUS_FAILED:
        return TABULAR_ARTIFACT_MEMBER_LIFECYCLE_FAILED
    return TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED


def _artifact_set_lifecycle_for_run(run, members):
    status = str((run or {}).get('status') or '').strip().lower()
    member_states = {
        str((member or {}).get('lifecycle_state') or '').strip().lower()
        for member in list(members or [])
        if isinstance(member, dict)
    }
    if status == TABULAR_EXPORT_STATUS_COMPLETED:
        return TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED
    if status == TABULAR_EXPORT_STATUS_CANCELED:
        return TABULAR_ARTIFACT_SET_LIFECYCLE_CANCELED
    if status == TABULAR_EXPORT_STATUS_FAILED:
        if TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PUBLISHED in member_states:
            return TABULAR_ARTIFACT_SET_LIFECYCLE_ROLLBACK_REQUIRED
        return TABULAR_ARTIFACT_SET_LIFECYCLE_FAILED
    if (run or {}).get('publishing_started_at'):
        return TABULAR_ARTIFACT_SET_LIFECYCLE_PUBLISHING
    if TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED in member_states:
        return TABULAR_ARTIFACT_SET_LIFECYCLE_VALIDATING
    return TABULAR_ARTIFACT_SET_LIFECYCLE_GENERATING if status == TABULAR_EXPORT_STATUS_RUNNING else TABULAR_ARTIFACT_SET_LIFECYCLE_PLANNED


def _merge_artifact_metadata_into_member(member, artifact, lifecycle_state=None, validation_state=None):
    artifact = artifact if isinstance(artifact, dict) else {}
    if not artifact:
        return member
    member.update({
        'artifact_message_id': artifact.get('artifact_message_id') or member.get('artifact_message_id'),
        'file_name': artifact.get('file_name') or member.get('file_name'),
        'capability': artifact.get('capability') or member.get('capability') or 'tabular',
        'output_format': artifact.get('output_format') or member.get('output_format') or member.get('format'),
        'row_count': _safe_int(artifact.get('row_count'), default=_safe_int(member.get('row_count'))),
        'preview_rows': list(artifact.get('preview_rows') or member.get('preview_rows') or [])[
            :TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_ROWS
        ],
        'preview_columns': list(artifact.get('preview_columns') or member.get('preview_columns') or [])[
            :TABULAR_GENERATION_PLAN_MAX_FIELDS + 2
        ],
        'preview_text': str(artifact.get('preview_text') or member.get('preview_text') or '')[
            :TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_CHARS
        ],
        'suppress_assistant_text': bool(artifact.get('suppress_assistant_text', member.get('suppress_assistant_text', True))),
    })
    if lifecycle_state:
        member['lifecycle_state'] = _normalize_tabular_artifact_lifecycle_state(
            lifecycle_state,
            TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STATES,
            member.get('lifecycle_state') or TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PLANNED,
        )
    if validation_state:
        member['validation_state'] = str(validation_state or '').strip().lower()[:40]
    return member


def _build_or_update_artifact_set_manifest(run):
    run = run if isinstance(run, dict) else {}
    existing_manifest = run.get('artifact_set_manifest') if isinstance(run.get('artifact_set_manifest'), dict) else {}
    descriptors = _get_artifact_descriptors_for_run(run)
    existing_members = {
        str(member.get('member_id') or '').strip(): member
        for member in list(existing_manifest.get('members') or [])
        if isinstance(member, dict)
    }
    members = []
    for descriptor in descriptors:
        member = _build_artifact_set_member(
            run,
            descriptor,
            existing_members.get(descriptor.get('member_id')),
        )
        if member.get('role') == ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS:
            artifact = run.get('analysis_artifact') if isinstance(run.get('analysis_artifact'), dict) else {}
            if (
                not artifact
                and _normalize_tabular_run_task_type(run.get('task_type')) == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS
            ):
                artifact = run.get('final_artifact') if isinstance(run.get('final_artifact'), dict) else {}
            _merge_artifact_metadata_into_member(
                member,
                artifact,
                lifecycle_state=_artifact_lifecycle_for_existing_run_artifact(run, artifact),
                validation_state='validated' if artifact.get('artifact_message_id') else None,
            )
        elif member.get('role') == ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT:
            artifact = _get_structured_export_artifact_for_member(run, member)
            if not artifact and _normalize_tabular_run_task_type(run.get('task_type')) != TABULAR_RUN_TASK_COMBINED:
                artifact = run.get('final_artifact') if isinstance(run.get('final_artifact'), dict) else {}
            _merge_artifact_metadata_into_member(
                member,
                artifact,
                lifecycle_state=_artifact_lifecycle_for_existing_run_artifact(run, artifact),
                validation_state='validated' if artifact.get('artifact_message_id') else None,
            )
        members.append(member)

    primary_member_id = existing_manifest.get('primary_artifact_id') or _get_primary_artifact_member_id(run, descriptors)
    lifecycle_state = _normalize_tabular_artifact_lifecycle_state(
        existing_manifest.get('lifecycle_state'),
        TABULAR_ARTIFACT_SET_LIFECYCLE_STATES,
        _artifact_set_lifecycle_for_run(run, members),
    )
    if lifecycle_state == TABULAR_ARTIFACT_SET_LIFECYCLE_PLANNED:
        lifecycle_state = _artifact_set_lifecycle_for_run(run, members)
    manifest = {
        'contract_version': TABULAR_ARTIFACT_SET_CONTRACT_VERSION,
        'set_id': existing_manifest.get('set_id') or f"tabular-artifact-set:{run.get('id')}",
        'run_id': run.get('id'),
        'conversation_id': run.get('conversation_id'),
        'user_id': run.get('user_id'),
        'task_type': _normalize_tabular_run_task_type(run.get('task_type')),
        'source_fingerprint': str(_get_tabular_run_deliverable_contract(run).get('source_fingerprint') or '')[:64],
        'request_fingerprint': str(_get_tabular_run_deliverable_contract(run).get('request_fingerprint') or '')[:64],
        'lifecycle_state': lifecycle_state,
        'publication_generation': _safe_int(existing_manifest.get('publication_generation'), minimum=0),
        'primary_artifact_id': primary_member_id,
        'validation_state': str(existing_manifest.get('validation_state') or '').strip().lower()[:40] or 'planned',
        'rollback_state': str(existing_manifest.get('rollback_state') or '').strip().lower()[:40],
        'members': members,
    }
    if (
        str((run or {}).get('status') or '').strip().lower() == TABULAR_EXPORT_STATUS_COMPLETED
        and lifecycle_state != TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED
    ):
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Artifact set stuck below completed lifecycle on a completed run',
            {
                'run_id': run.get('id'),
                'conversation_id': run.get('conversation_id'),
                'task_type': manifest.get('task_type'),
                'persisted_lifecycle_state': str(existing_manifest.get('lifecycle_state') or ''),
                'recomputed_lifecycle_state': lifecycle_state,
                'validation_state': manifest.get('validation_state'),
                'validation_report': existing_manifest.get('validation_report'),
                'members': [
                    {
                        'member_id': member.get('member_id'),
                        'role': member.get('role'),
                        'lifecycle_state': member.get('lifecycle_state'),
                        'validation_state': member.get('validation_state'),
                        'has_artifact_message_id': bool(member.get('artifact_message_id')),
                    }
                    for member in members
                ],
            },
            level=logging.WARNING,
        )
    return manifest


def _set_artifact_set_member_state(run, member_id, artifact=None, lifecycle_state=None, validation_state=None):
    manifest = _build_or_update_artifact_set_manifest(run)
    for member in manifest.get('members') or []:
        if member.get('member_id') == member_id:
            _merge_artifact_metadata_into_member(
                member,
                artifact,
                lifecycle_state=lifecycle_state,
                validation_state=validation_state,
            )
            break
    manifest['lifecycle_state'] = _artifact_set_lifecycle_for_run(run, manifest.get('members') or [])
    run['artifact_set_manifest'] = manifest
    return manifest


def _build_artifact_member_upload_metadata(run, member_id):
    manifest = _build_or_update_artifact_set_manifest(run)
    return {
        'artifact_run_id': run.get('id'),
        'artifact_set_id': manifest.get('set_id'),
        'artifact_member_id': member_id,
        'artifact_lifecycle_state': TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED,
        'artifact_validation_state': TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED,
        'artifact_publication_generation': _safe_int(manifest.get('publication_generation'), minimum=0),
    }


def _publish_artifact_set_members(run, published_member_ids):
    if run.get('execution_policy') == 'data_only':
        raise ValueError('Data-only native computations cannot publish artifacts.')
    published_ids = {str(member_id or '').strip() for member_id in list(published_member_ids or []) if member_id}
    manifest = _build_or_update_artifact_set_manifest(run)
    for member in manifest.get('members') or []:
        if member.get('member_id') in published_ids and member.get('artifact_message_id'):
            member['lifecycle_state'] = TABULAR_ARTIFACT_MEMBER_LIFECYCLE_PUBLISHED
            member['validation_state'] = 'validated'
    validation_artifacts = [
        {
            'artifact_id': member.get('artifact_id') or member.get('member_id'),
            'role': member.get('role'),
            'format': member.get('format'),
            'status': member.get('lifecycle_state'),
        }
        for member in manifest.get('members') or []
    ]
    deliverable_contract = _get_tabular_run_deliverable_contract(run)
    artifact_set_valid = True
    validation_report = None
    if deliverable_contract:
        validation_report = validate_analysis_artifact_set(deliverable_contract, validation_artifacts)
        artifact_set_valid = validation_report.valid
        manifest['validation_state'] = 'validated' if validation_report.valid else 'invalid'
        manifest['validation_report'] = validation_report.to_dict()
    else:
        manifest['validation_state'] = 'validated'
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Artifact set publication validation',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'task_type': _normalize_tabular_run_task_type(run.get('task_type')),
            'published_member_ids': sorted(published_ids),
            'has_deliverable_contract': bool(deliverable_contract),
            'artifact_set_valid': artifact_set_valid,
            'reason_codes': list(validation_report.reason_codes) if validation_report else [],
            'counts': dict(validation_report.counts) if validation_report else {},
            'validation_artifacts': validation_artifacts,
            'expected_artifact_ids': [
                artifact.get('artifact_id')
                for artifact in list((deliverable_contract or {}).get('requested_artifacts') or [])
            ],
        },
        level=logging.INFO,
    )
    manifest['lifecycle_state'] = (
        TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED
        if artifact_set_valid
        else TABULAR_ARTIFACT_SET_LIFECYCLE_ROLLBACK_REQUIRED
    )
    next_publication_generation = _safe_int(manifest.get('publication_generation'), minimum=0) + 1
    if artifact_set_valid:
        for member in manifest.get('members') or []:
            if member.get('member_id') not in published_ids or not member.get('artifact_message_id'):
                continue
            commit_generated_chat_artifact_publication_for_user(
                run.get('user_id'),
                run.get('conversation_id'),
                member.get('artifact_message_id'),
                manifest.get('set_id'),
                member.get('member_id'),
                next_publication_generation,
            )
    manifest['publication_generation'] = next_publication_generation
    run['artifact_set_manifest'] = manifest
    return manifest


def _reconcile_completed_tabular_artifact_set(run):
    """Repair completed legacy runs whose uploaded artifacts were never committed."""
    run = run if isinstance(run, dict) else {}
    if run.get('execution_policy') == 'data_only':
        return run
    if str(run.get('status') or '').strip().lower() != TABULAR_EXPORT_STATUS_COMPLETED:
        return run

    existing_manifest = run.get('artifact_set_manifest') if isinstance(run.get('artifact_set_manifest'), dict) else {}
    if existing_manifest.get('lifecycle_state') == TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED:
        return run

    manifest = _build_or_update_artifact_set_manifest(run)
    published_member_ids = [
        member.get('member_id')
        for member in list(manifest.get('members') or [])
        if member.get('member_id') and member.get('artifact_message_id')
    ]
    if not published_member_ids:
        return run

    reconciled_manifest = _publish_artifact_set_members(run, published_member_ids)
    if reconciled_manifest.get('lifecycle_state') != TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED:
        return run

    try:
        repaired_run = _replace_run(run)
    except Exception as exc:
        if getattr(exc, 'status_code', None) not in (409, 412):
            raise
        repaired_run = _read_run(run.get('user_id'), run.get('id'))
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Reconciled completed artifact-set publication',
        {
            'run_id': repaired_run.get('id'),
            'conversation_id': repaired_run.get('conversation_id'),
            'user_id': repaired_run.get('user_id'),
            'published_member_ids': published_member_ids,
        },
        level=logging.INFO,
    )
    return repaired_run


def _build_public_generated_artifact_from_member(run, manifest, member):
    if not isinstance(member, dict) or not member.get('artifact_message_id'):
        return None
    if member.get('lifecycle_state') not in TABULAR_ARTIFACT_MEMBER_PUBLIC_LIFECYCLE_STATES:
        return None
    return {
        'artifact_id': member.get('artifact_id') or member.get('member_id'),
        'artifact_set_id': manifest.get('set_id'),
        'artifact_set_contract_version': manifest.get('contract_version'),
        'role': member.get('role'),
        'required': bool(member.get('required', True)),
        'request_order': _safe_int(member.get('request_order'), minimum=0),
        'lifecycle_state': member.get('lifecycle_state'),
        'validation_state': member.get('validation_state'),
        'capability': member.get('capability') or 'tabular',
        'artifact_message_id': member.get('artifact_message_id'),
        'conversation_id': run.get('conversation_id'),
        'file_name': member.get('file_name') or run.get('generated_file_name'),
        'output_format': member.get('output_format') or member.get('format'),
        'row_count': _safe_int(member.get('row_count'), default=_safe_int(run.get('processed_rows'), default=_safe_int(run.get('row_count')))),
        'storage_scope': 'chat',
        'source_file_name': run.get('source_file_name'),
        'selected_sheet': run.get('selected_sheet'),
        'summary': run.get('post_run_summary') if member.get('role') == ANALYSIS_ARTIFACT_ROLE_PRIMARY_ANALYSIS else run.get('post_run_export_summary') or run.get('post_run_summary'),
        'preview_rows': list(member.get('preview_rows') or [])[:TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_ROWS],
        'preview_columns': list(member.get('preview_columns') or [])[:TABULAR_GENERATION_PLAN_MAX_FIELDS + 2],
        'preview_text': str(member.get('preview_text') or '')[:TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_CHARS],
        'suppress_assistant_text': bool(member.get('suppress_assistant_text')),
        'suppress_assistant_table_export': True,
    }


def _build_public_generated_artifacts_from_manifest(run, manifest):
    manifest = manifest if isinstance(manifest, dict) else {}
    if manifest.get('lifecycle_state') != TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED:
        return []
    public_artifacts = []
    for member in sorted(
        list(manifest.get('members') or []),
        key=lambda item: (_safe_int(item.get('request_order'), minimum=0), str(item.get('member_id') or '')),
    ):
        public_artifact = _build_public_generated_artifact_from_member(run, manifest, member)
        if public_artifact:
            public_artifacts.append(public_artifact)
    primary_member_id = str(manifest.get('primary_artifact_id') or '').strip()
    primary_artifact = next(
        (
            artifact for artifact in public_artifacts
            if str(artifact.get('artifact_id') or '').strip() == primary_member_id
        ),
        public_artifacts[0] if public_artifacts else None,
    )
    if primary_artifact and public_artifacts and public_artifacts[0] != primary_artifact:
        public_artifacts = [primary_artifact] + [
            artifact for artifact in public_artifacts
            if artifact.get('artifact_id') != primary_artifact.get('artifact_id')
        ]
    return public_artifacts


def _build_public_artifact_projection(artifact):
    artifact = artifact if isinstance(artifact, dict) else {}
    if not artifact.get('artifact_message_id'):
        return None
    return {
        'artifact_message_id': artifact.get('artifact_message_id'),
        'file_name': artifact.get('file_name'),
        'capability': artifact.get('capability') or 'tabular',
        'output_format': artifact.get('output_format'),
        'preview_rows': list(artifact.get('preview_rows') or [])[:TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_ROWS],
        'preview_columns': list(artifact.get('preview_columns') or [])[:TABULAR_GENERATION_PLAN_MAX_FIELDS + 2],
        'preview_text': str(artifact.get('preview_text') or '')[:TABULAR_EXPORT_ARTIFACT_PREVIEW_MAX_CHARS],
        'suppress_assistant_text': bool(artifact.get('suppress_assistant_text')),
    }


def _publish_structured_export_artifact(run, descriptor=None):
    if run.get('execution_policy') == 'data_only':
        raise ValueError('Data-only native computations cannot create user files.')
    descriptor = descriptor if isinstance(descriptor, dict) else {}
    member_id = str(descriptor.get('member_id') or _get_structured_artifact_member_id(run)).strip()
    output_format = _normalize_tabular_artifact_format(
        descriptor.get('format') or run.get('output_format')
    )
    if output_format not in {'csv', 'json', 'xml', 'md'}:
        raise ValueError(f'Unsupported tabular structured artifact format: {output_format}')
    generated_file_name = run.get('generated_file_name') or _build_generated_file_name(
        run.get('source_file_name'),
        output_format,
    )
    run_for_output = dict(run)
    run_for_output['output_format'] = output_format
    run_for_output['generated_file_name'] = generated_file_name
    with tempfile.SpooledTemporaryFile(
        max_size=TABULAR_EXPORT_FINAL_SPOOL_MAX_MEMORY_BYTES,
        mode='w+b',
    ) as binary_output_stream:
        text_output_stream = io.TextIOWrapper(
            binary_output_stream,
            encoding='utf-8',
            newline='',
            write_through=True,
        )
        try:
            output_entry_count = _write_ordered_output_stream(run_for_output, text_output_stream)
            post_run_summary = _build_compact_post_run_summary(run_for_output)
            _authorize_tabular_export_run_execution(run_for_output)
            _raise_if_tabular_export_canceled(run_for_output)
            if not run.get('publishing_started_at'):
                run.update({
                    'publishing_started_at': _now_iso(),
                    'last_message': 'Final validation passed; publishing the generated artifact',
                })
                run = _replace_claimed_run(run)
                run_for_output.update(run)
                run_for_output['output_format'] = output_format
                run_for_output['generated_file_name'] = generated_file_name
            _authorize_tabular_export_run_execution(run_for_output)
            _revalidate_tabular_source_version_for_publication(run_for_output)
            text_output_stream.flush()
            output_size = binary_output_stream.tell()
            binary_output_stream.seek(0)
            upload_result = upload_generated_analysis_artifact_stream_for_user(
                current_user_id=run.get('user_id'),
                conversation_id=run.get('conversation_id'),
                file_name=generated_file_name,
                file_stream=binary_output_stream,
                file_size=output_size,
                capability='tabular',
                output_format=output_format,
                summary=post_run_summary,
                artifact_idempotency_key=_build_artifact_member_idempotency_key(run, {
                    'role': ANALYSIS_ARTIFACT_ROLE_REQUESTED_OUTPUT,
                    'format': output_format,
                    'member_id': member_id,
                }),
                artifact_lifecycle_metadata=_build_artifact_member_upload_metadata(
                    run,
                    member_id,
                ),
            )
            _raise_if_tabular_export_canceled(run_for_output)
        finally:
            text_output_stream.detach()

    uploaded_message = upload_result.get('message') or {}
    artifact_metadata = _build_artifact_metadata(
        uploaded_message,
        generated_file_name,
        output_format,
        preview_rows=_build_structured_export_preview_rows(run_for_output),
        suppress_assistant_text=output_format in ASSISTANT_TEXT_SUPPRESSING_FORMATS,
    )
    artifact_metadata['artifact_id'] = member_id
    artifact_metadata['member_id'] = member_id
    artifact_metadata['request_order'] = _safe_int(descriptor.get('request_order'), minimum=0)
    return run, artifact_metadata, post_run_summary, output_entry_count, output_format, generated_file_name


def _publish_structured_export_artifacts(run):
    artifacts = []
    first_summary = ''
    first_entry_count = None
    first_output_format = _normalize_tabular_artifact_format(run.get('output_format'))
    first_file_name = run.get('generated_file_name') or _build_generated_file_name(
        run.get('source_file_name'),
        first_output_format,
    )
    for descriptor in _get_structured_artifact_descriptors_for_run(run):
        run, artifact, post_run_summary, output_entry_count, output_format, generated_file_name = _publish_structured_export_artifact(
            run,
            descriptor=descriptor,
        )
        if first_entry_count is None:
            first_entry_count = output_entry_count
            first_summary = post_run_summary
            first_output_format = output_format
            first_file_name = generated_file_name
        elif first_entry_count != output_entry_count:
            raise ValueError('Structured artifact sibling row counts do not match')
        artifacts.append(artifact)
    return run, artifacts, first_summary, _safe_int(first_entry_count), first_output_format, first_file_name


def _native_record_type(value):
    for python_type, name in (
        (bool, 'boolean'), (int, 'integer'), (float, 'number'), (str, 'string'), (dict, 'object'), (list, 'array'),
    ):
        if type(value) is python_type:
            return name
    raise ValueError('Native output contains a non-JSON value.')


def _complete_native_computation(run, final_summary=None):
    """Commit validated private output, without creating or committing user files.

    A failure here is a commit failure, whichever path reached it (from 1.0.221).
    """
    try:
        return _commit_native_computation(run, final_summary)
    except (TabularExportCanceledError, TabularExportLeaseLostError):
        raise
    except Exception as exc:
        raise _failed_in_stage(exc, TABULAR_RUN_FAILURE_STAGE_COMMIT)


def _native_row_bytes(row):
    """A committed row's bytes. A value the result cannot hold fails with its column (from 1.0.221)."""
    try:
        return native_compute_bytes(row)
    except (TypeError, ValueError) as exc:
        column = next((name for name, value in row.items() if not _native_value_holdable(value)), None)
        raise TabularRunFailure(
            TABULAR_RUN_OUTPUT_VALUE_NOT_JSON, TABULAR_RUN_FAILURE_STAGE_COMMIT, column=column,
        ) from exc


def _native_value_holdable(value):
    try:
        native_compute_bytes(value)
    except (TypeError, ValueError):
        return False
    return True


def _commit_native_computation(run, final_summary=None):
    _raise_if_tabular_export_canceled(run)
    _revalidate_tabular_source_version_for_publication(run)
    if (
        run.get('execution_policy') != NATIVE_TABULAR_DATA_ONLY
        or not run.get('source_staging_complete')
        or run.get('completed_batches') != run.get('batch_count')
        or run.get('processed_rows') != run.get('row_count')
    ):
        raise ValueError('Native computation coverage is incomplete.')
    outputs = {}
    task_type = _normalize_tabular_run_task_type(run.get('task_type'))
    if task_type in {TABULAR_RUN_TASK_STRUCTURED_EXPORT, TABULAR_RUN_TASK_COMBINED}:
        schema = _get_tabular_run_serialized_public_schema(run)
        types = {name: set() for name in schema}
        nullable = {name: False for name in schema}
        digest = hashlib.sha256()
        digest.update(b'[')
        size_bytes, count = 2, 0
        for row in iter_tabular_output_records(run, check_callback=lambda: _raise_if_tabular_export_canceled(run)):
            encoded = _native_row_bytes(row)
            if count:
                digest.update(b',')
                size_bytes += 1
            digest.update(encoded)
            size_bytes += len(encoded)
            count += 1
            for name, value in row.items():
                if value is None:
                    nullable[name] = True
                else:
                    types[name].add(_native_record_type(value))
        digest.update(b']')
        declared = {
            field['name']: field for field in (_get_tabular_run_transformation_spec(run).get('fields') or [])
        }
        columns = []
        for name in schema:
            observed = types[name]
            value_type = (
                next(iter(observed)) if len(observed) == 1
                else 'number' if observed == {'integer', 'number'}
                else 'json'
            )
            if not count:
                value_type = declared.get(name, {}).get('type') or 'json'
                nullable[name] = bool(declared.get(name, {}).get('nullable', True))
            columns.append({'name': name, 'value_type': value_type, 'nullable': nullable[name]})
        outputs['records'] = {
            'kind': 'records-v1', 'columns': columns, 'item_count': count,
            'size_bytes': size_bytes, 'content_sha256': digest.hexdigest(),
        }
    if task_type in {TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS, TABULAR_RUN_TASK_COMBINED}:
        if (
            not isinstance(final_summary, dict) or not isinstance(final_summary.get('summary'), str)
            or not final_summary['summary'].strip()
            or type(final_summary.get('row_count')) is not int
            or final_summary['row_count'] != run.get('row_count')
        ):
            raise ValueError('The native final analysis has incomplete coverage.')
        encoded = native_compute_bytes(final_summary)
        _raise_if_tabular_export_canceled(run)
        _upload_json_blob(
            _analysis_final_blob_path(run['user_id'], run['conversation_id'], run['id']),
            final_summary, metadata=_build_tabular_output_checkpoint_metadata(run),
        )
        outputs['analysis'] = {
            'kind': 'structured-v1', 'item_count': 1,
            'size_bytes': len(encoded), 'content_sha256': hashlib.sha256(encoded).hexdigest(),
        }
    _raise_if_tabular_export_canceled(run)
    now = _now_iso()
    run.update({
        'status': TABULAR_EXPORT_STATUS_COMPLETED,
        'computation_state': 'complete',
        'native_result_manifest': {
            'version': NATIVE_TABULAR_RESULT_VERSION, 'outputs': outputs,
            'coverage': {
                'expected': run['batch_count'], 'completed': run['completed_batches'], 'unit': 'work_units',
            },
            'checks': ['native_source_snapshot', 'native_checkpoint_coverage', 'native_schema_order_count'],
            'limitations': (
                [] if task_type == TABULAR_RUN_TASK_STRUCTURED_EXPORT and (
                    is_tabular_transformation_deterministic_only(
                        _get_tabular_run_transformation_spec(run),
                        public_output_schema=_get_tabular_run_public_output_schema(run),
                    ) or run.get('passthrough_input_rows')
                )
                else ['Native semantic output is not an independent factual or mathematical review.']
            ),
        },
        'completed_at': now, 'generation_completed_at': now, 'updated_at': now,
        'last_heartbeat_at': now, 'estimated_remaining_seconds': 0,
        'last_message': 'Native tabular computation completed; no user files were published.',
    })
    run.update(_build_generation_progress_contract_fields(run, run['batch_count'], run['processed_rows']))
    return _replace_claimed_run(run)


def _complete_run(run):
    """Commit a run's output. A failure here is a commit failure, whichever path reached it."""
    try:
        return _commit_run(run)
    except (TabularExportCanceledError, TabularExportLeaseLostError):
        raise
    except Exception as exc:
        raise _failed_in_stage(exc, TABULAR_RUN_FAILURE_STAGE_COMMIT)


def _commit_run(run):
    if run.get('execution_policy') == 'data_only':
        return _complete_native_computation(run)
    run, structured_artifacts, post_run_summary, output_entry_count, output_format, generated_file_name = (
        _publish_structured_export_artifacts(run)
    )
    structured_artifact = structured_artifacts[0] if structured_artifacts else {}
    now = _now_iso()
    run.update({
        'updated_at': now,
        'last_heartbeat_at': now,
        'processed_rows': output_entry_count,
        'completed_batches': _safe_int(run.get('batch_count')),
        'processed_chunk_count': _safe_int(run.get('batch_count')),
        'failed_chunk_count': 0,
        'last_message': 'Background structured export completed',
        'post_run_summary': post_run_summary,
        'generated_file_name': structured_artifact.get('file_name') or generated_file_name,
        'structured_export_artifacts': structured_artifacts,
        'structured_export_artifact': structured_artifact,
        'final_artifact': structured_artifact,
        'estimated_remaining_seconds': 0,
    })
    artifact_set_manifest = _publish_artifact_set_members(
        run,
        [artifact.get('artifact_id') or artifact.get('member_id') for artifact in structured_artifacts],
    )
    if artifact_set_manifest.get('lifecycle_state') != TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED:
        raise ValueError('Generated artifact set failed publication validation')
    run.update({
        'status': TABULAR_EXPORT_STATUS_COMPLETED,
        'completed_at': now,
        'generation_completed_at': now,
    })
    run.update(_build_generation_progress_contract_fields(
        run,
        run.get('batch_count'),
        output_entry_count,
    ))
    run['performance_summary'] = _build_tabular_generation_performance_summary(run, completed_at=now)
    run = _replace_claimed_run(run)
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background export completed',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'user_id': run.get('user_id'),
            'source_file_name': run.get('source_file_name'),
            'output_format': output_format,
            'row_count': output_entry_count,
            'batch_count': run.get('batch_count'),
            'completed_batch_count': run.get('completed_batch_count'),
            'checkpointed_row_count': run.get('checkpointed_row_count'),
            'generation_contract_version': run.get('generation_contract_version'),
            'response_protocol_version': run.get('response_protocol_version'),
            'artifact_message_id': structured_artifact.get('artifact_message_id'),
            'generated_file_name': structured_artifact.get('file_name') or generated_file_name,
            **run.get('performance_summary', {}),
        },
        level=logging.INFO,
    )
    return run


def _build_analysis_summary_markdown(run, final_summary):
    final_summary = final_summary if isinstance(final_summary, dict) else {}
    markdown_parts = [
        '# Tabular Analysis',
        '',
        final_summary.get('summary') or 'Analysis completed.',
        '',
    ]
    findings = _normalize_analysis_findings(final_summary.get('findings'))
    if findings:
        markdown_parts.extend(['## Findings', ''])
        markdown_parts.extend([f'- {finding}' for finding in findings])
        markdown_parts.append('')

    counts = _normalize_analysis_counts(final_summary.get('counts'))
    if counts:
        markdown_parts.extend(['## Counts', ''])
        for count_key, count_value in counts.items():
            markdown_parts.append(f'- {count_key}: {count_value}')
        markdown_parts.append('')

    notable_rows = _normalize_analysis_notable_rows(final_summary.get('notable_rows'))
    if notable_rows:
        markdown_parts.extend(['## Notable Rows', ''])
        for notable_row in notable_rows:
            identity = str(notable_row.get('source_row_identity') or '').strip()
            identity_suffix = f" ({identity})" if identity else ''
            markdown_parts.append(
                f"- Row {notable_row.get('source_row_number')}{identity_suffix}: {notable_row.get('note')}"
            )
        markdown_parts.append('')

    markdown_parts.extend([
        '## Coverage',
        '',
        f"- Source file: {run.get('source_file_name') or 'unknown file'}",
        f"- Rows analyzed: {_safe_int(final_summary.get('row_count'), default=_safe_int(run.get('row_count'))):,}",
        f"- Source row range: {final_summary.get('source_row_start') or 1} to {final_summary.get('source_row_end') or run.get('row_count')}",
        f"- Chunks analyzed: {_safe_int(run.get('batch_count')):,}",
        f"- Run id: {run.get('id')}",
        '',
    ])
    return '\n'.join(markdown_parts)


def _publish_analysis_artifact(run, final_summary):
    if run.get('execution_policy') == 'data_only':
        raise ValueError('Data-only native computations cannot create user files.')
    generated_file_name = (
        run.get('analysis_generated_file_name')
        or run.get('generated_file_name')
        or _build_analysis_file_name(run.get('source_file_name'))
    )
    if not str(generated_file_name or '').lower().endswith('.md'):
        generated_file_name = _build_analysis_file_name(
            run.get('source_file_name')
        )
    final_summary = _normalize_analysis_summary_payload(
        final_summary,
        child_summaries=[final_summary] if isinstance(final_summary, dict) else [],
    )
    _upload_json_blob(
        _analysis_final_blob_path(run.get('user_id'), run.get('conversation_id'), run.get('id')),
        final_summary,
        metadata={
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'tabular_analysis_final_summary': 'true',
        },
    )
    markdown_content = _build_analysis_summary_markdown(run, final_summary)
    markdown_bytes = markdown_content.encode('utf-8')

    _authorize_tabular_export_run_execution(run)
    _raise_if_tabular_export_canceled(run)
    if not run.get('publishing_started_at'):
        run.update({
            'publishing_started_at': _now_iso(),
            'analysis_phase': 'publishing',
            'last_message': 'Final analysis reduction complete; publishing the answer artifact',
        })
        run = _replace_claimed_run(run)
    _authorize_tabular_export_run_execution(run)
    _revalidate_tabular_source_version_for_publication(run)

    with tempfile.SpooledTemporaryFile(
        max_size=TABULAR_EXPORT_FINAL_SPOOL_MAX_MEMORY_BYTES,
        mode='w+b',
    ) as binary_output_stream:
        binary_output_stream.write(markdown_bytes)
        binary_output_stream.seek(0)
        upload_result = upload_generated_analysis_artifact_stream_for_user(
            current_user_id=run.get('user_id'),
            conversation_id=run.get('conversation_id'),
            file_name=generated_file_name,
            file_stream=binary_output_stream,
            file_size=len(markdown_bytes),
            capability='tabular',
            output_format='md',
            summary=final_summary.get('summary'),
            artifact_idempotency_key=f"tabular-hierarchical-analysis:{run.get('id')}",
            artifact_lifecycle_metadata=_build_artifact_member_upload_metadata(
                run,
                _get_analysis_artifact_member_id(run),
            ),
        )
        _raise_if_tabular_export_canceled(run)

    uploaded_message = upload_result.get('message') or {}
    return run, uploaded_message, final_summary, generated_file_name


def _complete_analysis_run(run, final_summary):
    if run.get('execution_policy') == 'data_only':
        return _complete_native_computation(run, final_summary)
    run, uploaded_message, final_summary, generated_file_name = _publish_analysis_artifact(run, final_summary)
    artifact_preview_text = _build_analysis_summary_markdown(run, final_summary)
    analysis_artifact = _build_artifact_metadata(
        uploaded_message,
        generated_file_name,
        'md',
        preview_text=artifact_preview_text,
        suppress_assistant_text=True,
    )
    _set_artifact_set_member_state(
        run,
        _get_analysis_artifact_member_id(run),
        artifact=analysis_artifact,
        lifecycle_state=TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED,
        validation_state='validated',
    )
    now = _now_iso()
    run.update({
        'updated_at': now,
        'last_heartbeat_at': now,
        'analysis_phase': 'publishing',
        'processed_rows': _safe_int(final_summary.get('row_count'), default=_safe_int(run.get('row_count'))),
        'completed_batches': _safe_int(run.get('batch_count')),
        'processed_chunk_count': _safe_int(run.get('batch_count')),
        'failed_chunk_count': 0,
        'last_message': 'Background tabular analysis completed',
        'post_run_summary': final_summary.get('summary'),
        'generated_file_name': uploaded_message.get('file_name') or generated_file_name,
        'output_format': 'md',
        'analysis_artifact': analysis_artifact,
        'final_artifact': analysis_artifact,
        'estimated_remaining_seconds': 0,
    })
    artifact_set_manifest = _publish_artifact_set_members(run, [_get_analysis_artifact_member_id(run)])
    if artifact_set_manifest.get('lifecycle_state') != TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED:
        raise ValueError('Generated analysis artifact failed publication validation')
    run.update({
        'status': TABULAR_EXPORT_STATUS_COMPLETED,
        'completed_at': now,
        'generation_completed_at': now,
        'analysis_phase': 'completed',
        'last_message': 'Background tabular analysis completed',
    })
    run.update(_build_generation_progress_contract_fields(
        run,
        run.get('batch_count'),
        run.get('processed_rows'),
    ))
    run['performance_summary'] = _build_tabular_generation_performance_summary(run, completed_at=now)
    run = _replace_claimed_run(run)
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background tabular analysis completed',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'user_id': run.get('user_id'),
            'source_file_name': run.get('source_file_name'),
            'row_count': run.get('processed_rows'),
            'batch_count': run.get('batch_count'),
            'artifact_message_id': uploaded_message.get('id'),
            'generated_file_name': uploaded_message.get('file_name') or generated_file_name,
            **run.get('performance_summary', {}),
        },
        level=logging.INFO,
    )
    return run


def _publish_combined_structured_export_phase(run):
    if run.get('execution_policy') == 'data_only':
        return run
    if isinstance(run.get('structured_export_artifact'), dict) and run.get('structured_export_artifact'):
        return run

    run, structured_artifacts, post_run_summary, output_entry_count, output_format, generated_file_name = (
        _publish_structured_export_artifacts(run)
    )
    structured_artifact = structured_artifacts[0] if structured_artifacts else {}
    now = _now_iso()
    run.update({
        'updated_at': now,
        'last_heartbeat_at': now,
        'processed_rows': output_entry_count,
        'completed_batches': _safe_int(run.get('batch_count')),
        'processed_chunk_count': _safe_int(run.get('batch_count')),
        'failed_chunk_count': 0,
        'analysis_phase': 'reducing',
        'last_message': 'Combined structured export published; reducing tabular analysis summaries',
        'post_run_export_summary': post_run_summary,
        'generated_file_name': structured_artifact.get('file_name') or generated_file_name,
        'structured_export_artifacts': structured_artifacts,
        'structured_export_artifact': structured_artifact,
        'final_artifact': structured_artifact,
        'estimated_remaining_seconds': None,
    })
    for artifact in structured_artifacts:
        _set_artifact_set_member_state(
            run,
            artifact.get('artifact_id') or artifact.get('member_id'),
            artifact=artifact,
            lifecycle_state=TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED,
            validation_state='validated',
        )
    run = _replace_claimed_run(run)
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Combined structured export artifact published',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'user_id': run.get('user_id'),
            'source_file_name': run.get('source_file_name'),
            'output_format': output_format,
            'row_count': output_entry_count,
            'batch_count': run.get('batch_count'),
            'artifact_message_id': structured_artifact.get('artifact_message_id'),
            'generated_file_name': structured_artifact.get('file_name') or generated_file_name,
        },
        level=logging.INFO,
    )
    return run


def _complete_combined_analysis_run(run, final_summary):
    if run.get('execution_policy') == 'data_only':
        return _complete_native_computation(run, final_summary)
    existing_analysis_artifact = run.get('analysis_artifact') if isinstance(run.get('analysis_artifact'), dict) else {}
    if existing_analysis_artifact:
        final_summary = _normalize_analysis_summary_payload(
            final_summary,
            child_summaries=[final_summary] if isinstance(final_summary, dict) else [],
        )
        analysis_artifact = existing_analysis_artifact
        generated_file_name = existing_analysis_artifact.get('file_name') or run.get('analysis_generated_file_name')
        uploaded_message = {'file_name': generated_file_name}
    else:
        run, uploaded_message, final_summary, generated_file_name = _publish_analysis_artifact(run, final_summary)
        analysis_artifact = _build_artifact_metadata(
            uploaded_message,
            generated_file_name,
            'md',
            preview_text=_build_analysis_summary_markdown(run, final_summary),
            suppress_assistant_text=True,
        )

    structured_artifacts = list(run.get('structured_export_artifacts') or [])
    structured_artifact = run.get('structured_export_artifact') or run.get('final_artifact') or {}
    if not structured_artifacts and structured_artifact:
        structured_artifacts = [structured_artifact]
    for artifact in structured_artifacts:
        _set_artifact_set_member_state(
            run,
            artifact.get('artifact_id') or artifact.get('member_id') or _get_structured_artifact_member_id(run),
            artifact=artifact,
            lifecycle_state=TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED,
            validation_state='validated',
        )
    _set_artifact_set_member_state(
        run,
        _get_analysis_artifact_member_id(run),
        artifact=analysis_artifact,
        lifecycle_state=TABULAR_ARTIFACT_MEMBER_LIFECYCLE_STAGED,
        validation_state='validated',
    )
    now = _now_iso()
    run.update({
        'updated_at': now,
        'last_heartbeat_at': now,
        'analysis_phase': 'publishing',
        'processed_rows': _safe_int(final_summary.get('row_count'), default=_safe_int(run.get('row_count'))),
        'completed_batches': _safe_int(run.get('batch_count')),
        'processed_chunk_count': _safe_int(run.get('batch_count')),
        'failed_chunk_count': 0,
        'last_message': 'Background combined tabular analysis and export completed',
        'post_run_summary': final_summary.get('summary'),
        'analysis_generated_file_name': uploaded_message.get('file_name') or generated_file_name,
        'structured_export_artifacts': structured_artifacts,
        'structured_export_artifact': structured_artifact,
        'analysis_artifact': analysis_artifact,
        'combined_artifacts': [
            artifact for artifact in [analysis_artifact, *structured_artifacts] if artifact
        ],
        'final_artifact': analysis_artifact or structured_artifact,
        'estimated_remaining_seconds': 0,
    })
    artifact_set_manifest = _publish_artifact_set_members(
        run,
        [
            _get_analysis_artifact_member_id(run),
            *[
                artifact.get('artifact_id') or artifact.get('member_id')
                for artifact in structured_artifacts
            ],
        ],
    )
    if artifact_set_manifest.get('lifecycle_state') != TABULAR_ARTIFACT_SET_LIFECYCLE_COMPLETED:
        raise ValueError('Generated combined artifact set failed publication validation')
    run.update({
        'status': TABULAR_EXPORT_STATUS_COMPLETED,
        'completed_at': now,
        'generation_completed_at': now,
        'analysis_phase': 'completed',
        'last_message': 'Background combined tabular analysis and export completed',
    })
    run.update(_build_generation_progress_contract_fields(
        run,
        run.get('batch_count'),
        run.get('processed_rows'),
    ))
    run['performance_summary'] = _build_tabular_generation_performance_summary(run, completed_at=now)
    run = _replace_claimed_run(run)
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background combined tabular run completed',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'user_id': run.get('user_id'),
            'source_file_name': run.get('source_file_name'),
            'row_count': run.get('processed_rows'),
            'batch_count': run.get('batch_count'),
            'structured_artifact_message_id': structured_artifact.get('artifact_message_id'),
            'analysis_artifact_message_id': analysis_artifact.get('artifact_message_id'),
            **run.get('performance_summary', {}),
        },
        level=logging.INFO,
    )
    return run


def _load_input_batch_rows(run, input_batches, user_id, run_id, batch_number, batch_count):
    if isinstance(input_batches, list):
        try:
            batch_rows = input_batches[batch_number - 1]
        except IndexError as exc:
            raise ValueError(f'Input batch {batch_number}/{batch_count} is missing') from exc
    else:
        input_blob_path = _input_blob_path(
            user_id,
            run.get('conversation_id'),
            run_id,
            batch_number,
        )
        batch_rows = _download_json_blob(input_blob_path)
    if not isinstance(batch_rows, list):
        raise ValueError(f'Input batch {batch_number}/{batch_count} was not a JSON array')
    return batch_rows


def _build_batch_window(
    run,
    input_batches,
    user_id,
    run_id,
    window_start,
    window_end,
    batch_count,
    durable_output_batches=None,
):
    batch_results = {}
    batch_requests = []
    listed_output_batches = durable_output_batches if durable_output_batches is not None else None
    for batch_number in range(window_start, window_end + 1):
        batch_started_at = time.monotonic()
        output_blob_path = _output_blob_path(
            user_id,
            run.get('conversation_id'),
            run_id,
            batch_number,
        )
        output_checkpoint_exists = (
            batch_number in listed_output_batches
            if listed_output_batches is not None
            else _blob_exists(output_blob_path)
        )

        if output_checkpoint_exists and not run.get('regenerate_legacy_output_checkpoints'):
            _validate_tabular_output_checkpoint_metadata(run, output_blob_path, batch_number)
            batch_entries = _download_json_blob(output_blob_path)
            expected_output_schema = set(run.get('output_schema') or [])
            if not isinstance(batch_entries, list) or not batch_entries:
                raise ValueError(f'Output checkpoint {batch_number}/{batch_count} is empty or malformed')
            for checkpoint_row_index, checkpoint_entry in enumerate(batch_entries, start=1):
                if not isinstance(checkpoint_entry, dict):
                    raise ValueError(
                        f'Output checkpoint {batch_number}/{batch_count} row {checkpoint_row_index} is not an object'
                    )
                if set(checkpoint_entry) != expected_output_schema:
                    raise ValueError(
                        f'Output checkpoint {batch_number}/{batch_count} row {checkpoint_row_index} has schema drift'
                    )
            summary_blob_path = _output_summary_blob_path(
                user_id,
                run.get('conversation_id'),
                run_id,
                batch_number,
            )
            if isinstance(batch_entries, list) and not _blob_exists(summary_blob_path):
                _upload_json_blob(
                    summary_blob_path,
                    _build_generated_batch_summary(batch_entries),
                    metadata=_build_tabular_output_checkpoint_metadata(run, {
                        'run_id': run_id,
                        'conversation_id': run.get('conversation_id'),
                        'batch_number': batch_number,
                        'generated_output_summary': 'true',
                    }),
                )
            batch_results[batch_number] = {
                'batch_number': batch_number,
                'batch_row_count': len(batch_entries) if isinstance(batch_entries, list) else 0,
                'elapsed_seconds': time.monotonic() - batch_started_at,
                'mismatch_count': 0,
                'from_checkpoint': True,
            }
            continue

        batch_rows = _load_input_batch_rows(run, input_batches, user_id, run_id, batch_number, batch_count)
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Building background structured export batch',
            {
                'run_id': run_id,
                'source_file_name': run.get('source_file_name'),
                'output_format': run.get('output_format'),
                'batch_number': batch_number,
                'batch_count': batch_count,
                'row_count': len(batch_rows),
            },
            debug_only=True,
        )
        batch_requests.append({
            'batch_number': batch_number,
            'rows': batch_rows,
        })
    return batch_results, batch_requests


def _build_analysis_batch_window(run, input_batches, user_id, run_id, window_start, window_end, batch_count):
    batch_results = {}
    batch_requests = []
    for batch_number in range(window_start, window_end + 1):
        batch_started_at = time.monotonic()
        output_blob_path = _output_blob_path(
            user_id,
            run.get('conversation_id'),
            run_id,
            batch_number,
        )
        if _blob_exists(output_blob_path):
            analysis_summary = _download_json_blob(output_blob_path)
            if not isinstance(analysis_summary, dict):
                raise ValueError(f'Analysis checkpoint {batch_number}/{batch_count} was not a JSON object')
            batch_results[batch_number] = {
                'batch_number': batch_number,
                'analysis_summary': analysis_summary,
                'batch_row_count': _safe_int(analysis_summary.get('row_count')),
                'elapsed_seconds': time.monotonic() - batch_started_at,
                'mismatch_count': 0,
                'from_checkpoint': True,
            }
            continue

        batch_rows = _load_input_batch_rows(run, input_batches, user_id, run_id, batch_number, batch_count)
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Building background analysis chunk',
            {
                'run_id': run_id,
                'source_file_name': run.get('source_file_name'),
                'batch_number': batch_number,
                'batch_count': batch_count,
                'row_count': len(batch_rows),
            },
            debug_only=True,
        )
        batch_requests.append({
            'batch_number': batch_number,
            'rows': batch_rows,
        })
    return batch_results, batch_requests


def _build_combined_batch_window(run, input_batches, user_id, run_id, window_start, window_end, batch_count):
    batch_results = {}
    batch_requests = []
    for batch_number in range(window_start, window_end + 1):
        batch_started_at = time.monotonic()
        output_blob_path = _output_blob_path(
            user_id,
            run.get('conversation_id'),
            run_id,
            batch_number,
        )
        analysis_blob_path = _analysis_chunk_summary_blob_path(
            user_id,
            run.get('conversation_id'),
            run_id,
            batch_number,
        )

        if _blob_exists(output_blob_path) and _blob_exists(analysis_blob_path):
            _validate_tabular_output_checkpoint_metadata(run, output_blob_path, batch_number)
            _validate_tabular_output_checkpoint_metadata(run, analysis_blob_path, batch_number)
            batch_entries = _download_json_blob(output_blob_path)
            analysis_summary = _download_json_blob(analysis_blob_path)
            expected_output_schema = set(run.get('output_schema') or [])
            if not isinstance(batch_entries, list) or not batch_entries:
                raise ValueError(f'Combined output checkpoint {batch_number}/{batch_count} is empty or malformed')
            if not isinstance(analysis_summary, dict):
                raise ValueError(f'Combined analysis checkpoint {batch_number}/{batch_count} was not a JSON object')
            for checkpoint_row_index, checkpoint_entry in enumerate(batch_entries, start=1):
                if not isinstance(checkpoint_entry, dict):
                    raise ValueError(
                        f'Combined output checkpoint {batch_number}/{batch_count} row {checkpoint_row_index} is not an object'
                    )
                if set(checkpoint_entry) != expected_output_schema:
                    raise ValueError(
                        f'Combined output checkpoint {batch_number}/{batch_count} row {checkpoint_row_index} has schema drift'
                    )
            batch_results[batch_number] = {
                'batch_number': batch_number,
                'batch_row_count': len(batch_entries),
                'analysis_summary': analysis_summary,
                'elapsed_seconds': time.monotonic() - batch_started_at,
                'mismatch_count': 0,
                'from_checkpoint': True,
            }
            continue

        batch_rows = _load_input_batch_rows(run, input_batches, user_id, run_id, batch_number, batch_count)
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Building background combined tabular chunk',
            {
                'run_id': run_id,
                'source_file_name': run.get('source_file_name'),
                'output_format': run.get('output_format'),
                'batch_number': batch_number,
                'batch_count': batch_count,
                'row_count': len(batch_rows),
            },
            debug_only=True,
        )
        batch_requests.append({
            'batch_number': batch_number,
            'rows': batch_rows,
        })
    return batch_results, batch_requests


def _record_shadow_tabular_generation_plan_comparison(run, actual_output_schema):
    if _get_tabular_generation_plan_mode(run) != 'shadow':
        return False
    if (run or {}).get('plan_status') != 'ready' or (run or {}).get('plan_shadow_comparison'):
        return False

    plan_blob_path = str((run or {}).get('plan_blob_path') or '').strip()
    if not plan_blob_path:
        raise ValueError('Shadow generation plan path is missing')
    plan = _download_json_blob(plan_blob_path)
    _validate_tabular_generation_plan(plan, run)
    if plan.get('plan_hash') != (run or {}).get('plan_hash'):
        raise ValueError('Shadow generation plan hash does not match the run record')

    planned_schema = _get_tabular_generation_plan_output_schema(plan)
    actual_schema = list(actual_output_schema or [])
    planned_field_set = set(planned_schema)
    actual_field_set = set(actual_schema)
    additions = [field_name for field_name in actual_schema if field_name not in planned_field_set]
    omissions = [field_name for field_name in planned_schema if field_name not in actual_field_set]
    reorderings = [
        field_name
        for field_name in actual_schema
        if field_name in planned_field_set
        and actual_schema.index(field_name) != planned_schema.index(field_name)
    ]
    comparison = {
        'agreement': actual_schema == planned_schema,
        'planned_field_count': len(planned_schema),
        'actual_field_count': len(actual_schema),
        'additions': additions[:TABULAR_GENERATION_PLAN_MAX_FIELDS],
        'omissions': omissions[:TABULAR_GENERATION_PLAN_MAX_FIELDS],
        'reorderings': reorderings[:TABULAR_GENERATION_PLAN_MAX_FIELDS],
    }
    run.update({
        'plan_shadow_comparison': comparison,
        'plan_shadow_compared_at': _now_iso(),
    })
    log_event(
        '[TABULAR_GENERATION_PLAN] Shadow schema comparison completed',
        {
            'run_id': (run or {}).get('id'),
            'agreement': comparison['agreement'],
            'planned_field_count': comparison['planned_field_count'],
            'actual_field_count': comparison['actual_field_count'],
            'addition_count': len(additions),
            'omission_count': len(omissions),
            'reordering_count': len(reorderings),
        },
        debug_only=True,
    )
    return True


def _load_active_compact_generation_plan(run):
    if not _is_compact_row_array_protocol((run or {}).get('response_protocol_version')):
        return None
    plan = _load_ready_active_tabular_generation_plan(run)
    if plan is None:
        raise ValueError('Compact row protocol requires a ready active generation plan')
    return plan


def _load_ready_active_tabular_generation_plan(run):
    if _get_tabular_generation_plan_mode(run) != 'active' or (run or {}).get('plan_status') != 'ready':
        return None
    plan_blob_path = str((run or {}).get('plan_blob_path') or '').strip()
    if not plan_blob_path:
        raise ValueError('Active generation plan path is missing')
    plan = _download_json_blob(plan_blob_path)
    _validate_tabular_generation_plan(plan, run)
    if plan.get('plan_hash') != (run or {}).get('plan_hash'):
        raise ValueError('Active generation plan hash does not match the run record')
    return plan


def _checkpoint_generated_batch_results(run, generated_results):
    _raise_if_tabular_export_canceled(run)
    batch_results = {}
    expected_output_schema = list(run.get('output_schema') or [])
    ordered_results = sorted(generated_results, key=lambda result: result['batch_number'])
    for generated_result in ordered_results:
        generated_output_schema = list(generated_result.get('output_schema') or [])
        if not expected_output_schema:
            expected_output_schema = generated_output_schema
        if generated_output_schema != expected_output_schema:
            raise ValueError(
                f"Generated output schema drifted in batch {generated_result['batch_number']}"
            )

    if not expected_output_schema:
        raise ValueError('Generated output schema could not be established')
    run_contract_changed = False
    if list(run.get('output_schema') or []) != expected_output_schema:
        run['output_schema'] = expected_output_schema
        run['public_output_schema'] = _get_tabular_run_public_output_schema(run)
        run['internal_checkpoint_schema'] = _get_tabular_run_internal_checkpoint_schema(run)
        run_contract_changed = True
    if _record_shadow_tabular_generation_plan_comparison(run, expected_output_schema):
        run_contract_changed = True
    if run_contract_changed:
        persisted_run = _replace_claimed_run(run)
        run.clear()
        run.update(persisted_run)

    for generated_result in ordered_results:
        _raise_if_tabular_export_canceled(run)
        batch_number = generated_result['batch_number']
        output_blob_path = _output_blob_path(
            run.get('user_id'),
            run.get('conversation_id'),
            run.get('id'),
            batch_number,
        )
        checkpoint_started_at = time.monotonic()
        try:
            _upload_json_blob(
                output_blob_path,
                generated_result['batch_entries'],
                metadata=_build_tabular_output_checkpoint_metadata(run, {
                    'run_id': run.get('id'),
                    'conversation_id': run.get('conversation_id'),
                    'batch_number': batch_number,
                    'generated_output': 'true',
                    'lease_generation': run.get('lease_generation'),
                }),
                overwrite=bool(run.get('regenerate_legacy_output_checkpoints')),
            )
        except ResourceExistsError:
            _validate_tabular_output_checkpoint_metadata(run, output_blob_path, batch_number)
            checkpoint_entries = _download_json_blob(output_blob_path)
            if (
                not isinstance(checkpoint_entries, list)
                or len(checkpoint_entries) != generated_result['batch_row_count']
                or any(
                    not isinstance(entry, dict) or set(entry) != set(expected_output_schema)
                    for entry in checkpoint_entries
                )
            ):
                raise ValueError(
                    f'Concurrent output checkpoint {batch_number} failed schema or row-count validation'
                )
            generated_result['batch_entries'] = checkpoint_entries
            generated_result['batch_summary'] = _build_generated_batch_summary(checkpoint_entries)
        _upload_json_blob(
            _output_summary_blob_path(
                run.get('user_id'),
                run.get('conversation_id'),
                run.get('id'),
                batch_number,
            ),
            generated_result.get('batch_summary') or _build_generated_batch_summary(
                generated_result['batch_entries']
            ),
            metadata=_build_tabular_output_checkpoint_metadata(run, {
                'run_id': run.get('id'),
                'conversation_id': run.get('conversation_id'),
                'batch_number': batch_number,
                'generated_output_summary': 'true',
            }),
        )
        checkpoint_seconds = time.monotonic() - checkpoint_started_at
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Background export batch checkpointed',
            {
                'event_name': 'batch_checkpointed',
                'run_id': run.get('id'),
                'conversation_id': run.get('conversation_id'),
                'user_id': run.get('user_id'),
                'batch_number': batch_number,
                'batch_row_count': generated_result['batch_row_count'],
                'checkpoint_seconds': round(checkpoint_seconds, 3),
                'response_protocol_version': run.get('response_protocol_version'),
                'plan_hash_present': bool(run.get('plan_hash')),
            },
            debug_only=True,
        )
        batch_results[batch_number] = {
            'batch_number': batch_number,
            'batch_row_count': generated_result['batch_row_count'],
            'elapsed_seconds': generated_result['elapsed_seconds'],
            'queue_wait_seconds': generated_result.get('queue_wait_seconds'),
            'model_latency_seconds': generated_result.get('model_latency_seconds'),
            'validation_seconds': generated_result.get('validation_seconds'),
            'input_char_count': generated_result.get('input_char_count'),
            'response_char_count': generated_result.get('response_char_count'),
            'input_token_count': generated_result.get('input_token_count'),
            'output_token_count': generated_result.get('output_token_count'),
            'total_token_count': generated_result.get('total_token_count'),
            'checkpoint_seconds': checkpoint_seconds,
            'mismatch_count': generated_result['mismatch_count'],
            'from_checkpoint': False,
        }
    return batch_results


def _checkpoint_combined_batch_results(run, generated_results):
    batch_results = _checkpoint_generated_batch_results(run, generated_results)
    ordered_results = sorted(generated_results, key=lambda result: result['batch_number'])
    for generated_result in ordered_results:
        _raise_if_tabular_export_canceled(run)
        batch_number = generated_result['batch_number']
        analysis_summary = generated_result.get('analysis_summary') or {}
        analysis_blob_path = _analysis_chunk_summary_blob_path(
            run.get('user_id'),
            run.get('conversation_id'),
            run.get('id'),
            batch_number,
        )
        try:
            _upload_json_blob(
                analysis_blob_path,
                analysis_summary,
                metadata=_build_tabular_output_checkpoint_metadata(run, {
                    'run_id': run.get('id'),
                    'conversation_id': run.get('conversation_id'),
                    'batch_number': batch_number,
                    'tabular_combined_analysis_summary': 'true',
                    'lease_generation': run.get('lease_generation'),
                }),
                overwrite=False,
            )
        except ResourceExistsError:
            _validate_tabular_output_checkpoint_metadata(run, analysis_blob_path, batch_number)
            checkpoint_summary = _download_json_blob(analysis_blob_path)
            if not isinstance(checkpoint_summary, dict):
                raise ValueError(f'Concurrent combined analysis checkpoint {batch_number} was malformed')
            analysis_summary = checkpoint_summary
        batch_results.setdefault(batch_number, {})['analysis_summary'] = analysis_summary
    return batch_results


def _checkpoint_analysis_batch_results(run, generated_results):
    _raise_if_tabular_export_canceled(run)
    batch_results = {}
    ordered_results = sorted(generated_results, key=lambda result: result['batch_number'])
    for generated_result in ordered_results:
        _raise_if_tabular_export_canceled(run)
        batch_number = generated_result['batch_number']
        analysis_summary = generated_result.get('analysis_summary') or {}
        output_blob_path = _output_blob_path(
            run.get('user_id'),
            run.get('conversation_id'),
            run.get('id'),
            batch_number,
        )
        try:
            _upload_json_blob(
                output_blob_path,
                analysis_summary,
                metadata={
                    'run_id': run.get('id'),
                    'conversation_id': run.get('conversation_id'),
                    'batch_number': batch_number,
                    'tabular_analysis_summary': 'true',
                    'lease_generation': run.get('lease_generation'),
                },
                overwrite=False,
            )
        except ResourceExistsError:
            checkpoint_summary = _download_json_blob(output_blob_path)
            if not isinstance(checkpoint_summary, dict):
                raise ValueError(f'Concurrent analysis checkpoint {batch_number} was malformed')
            analysis_summary = checkpoint_summary
        _upload_json_blob(
            _output_summary_blob_path(
                run.get('user_id'),
                run.get('conversation_id'),
                run.get('id'),
                batch_number,
            ),
            analysis_summary,
            metadata={
                'run_id': run.get('id'),
                'conversation_id': run.get('conversation_id'),
                'batch_number': batch_number,
                'tabular_analysis_summary': 'true',
            },
        )
        batch_results[batch_number] = {
            'batch_number': batch_number,
            'analysis_summary': analysis_summary,
            'batch_row_count': _safe_int(analysis_summary.get('row_count')),
            'elapsed_seconds': generated_result['elapsed_seconds'],
            'mismatch_count': generated_result.get('mismatch_count') or 0,
            'from_checkpoint': False,
        }
    return batch_results


def _build_passthrough_batch_results(run, batch_requests):
    """Create checkpoint entries directly when rows are already final export output."""
    expected_output_schema = list(run.get('output_schema') or [])
    generated_results = []
    for batch_request in batch_requests:
        batch_started_at = time.monotonic()
        source_rows = batch_request['rows']
        public_output_fields = (
            _get_public_fields_from_output_schema(expected_output_schema)
            or _extend_passthrough_output_field_names([], source_rows)
        )
        batch_entries, output_schema = _normalize_generated_batch_entries(
            source_rows,
            _align_passthrough_rows_to_output_fields(source_rows, public_output_fields),
            expected_output_schema=expected_output_schema,
        )
        if not expected_output_schema:
            expected_output_schema = output_schema
        generated_results.append({
            'batch_number': batch_request['batch_number'],
            'batch_entries': batch_entries,
            'batch_summary': _build_generated_batch_summary(batch_entries),
            'batch_row_count': len(batch_entries),
            'elapsed_seconds': time.monotonic() - batch_started_at,
            'mismatch_count': 0,
            'output_schema': output_schema,
        })
    return generated_results


def _build_deterministic_transformation_batch_results(run, batch_requests):
    """Create checkpoint entries directly from a deterministic transformation spec."""
    expected_output_schema = list(run.get('output_schema') or _get_tabular_run_internal_checkpoint_schema(run))
    public_output_schema = _get_public_fields_from_output_schema(expected_output_schema)
    transformation_spec = _get_tabular_run_transformation_spec(
        run,
        public_output_schema=public_output_schema,
    )
    if not is_tabular_transformation_deterministic_only(
        transformation_spec,
        public_output_schema=public_output_schema,
    ):
        raise ValueError('Deterministic transformation checkpoints require a deterministic-only spec')

    generated_results = []
    for batch_request in batch_requests:
        batch_started_at = time.monotonic()
        batch_entries = []
        for source_row in batch_request['rows']:
            deterministic_values = evaluate_tabular_transformation_row(transformation_spec, source_row)
            checkpoint_entry = {}
            for field_name in expected_output_schema:
                if field_name == TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD:
                    checkpoint_entry[field_name] = source_row.get(TABULAR_EXPORT_INPUT_ROW_NUMBER_FIELD)
                elif field_name == TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD:
                    checkpoint_entry[field_name] = str(source_row.get(TABULAR_EXPORT_INPUT_ROW_IDENTITY_FIELD) or '')
                elif field_name in deterministic_values:
                    checkpoint_entry[field_name] = deterministic_values.get(field_name)
                else:
                    raise ValueError(f'Deterministic transformation did not produce field {field_name}')
            batch_entries.append(checkpoint_entry)
        generated_results.append({
            'batch_number': batch_request['batch_number'],
            'batch_entries': batch_entries,
            'batch_summary': _build_generated_batch_summary(batch_entries),
            'batch_row_count': len(batch_entries),
            'elapsed_seconds': time.monotonic() - batch_started_at,
            'mismatch_count': 0,
            'output_schema': expected_output_schema,
        })
    return generated_results


def _advance_run_progress_for_window(run, batch_results, completed_batches, processed_rows, window_start, window_end):
    window_results = []
    window_rows = 0
    window_mismatch_count = 0
    for batch_number in range(window_start, window_end + 1):
        batch_result = batch_results.get(batch_number)
        if not batch_result:
            break
        window_results.append(batch_result)
        completed_batches = batch_number
        batch_rows = _safe_int(batch_result.get('batch_row_count'))
        processed_rows += batch_rows
        window_rows += batch_rows
        mismatch_count = _safe_int(batch_result.get('mismatch_count'))
        window_mismatch_count += mismatch_count
        if mismatch_count:
            run['retry_count'] = _safe_int(run.get('retry_count')) + max(mismatch_count - 1, 0)
    if window_results:
        generated_elapsed_seconds = [
            max(_safe_float(batch_result.get('elapsed_seconds')), 0.0)
            for batch_result in window_results
            if not batch_result.get('from_checkpoint')
        ]
        run = _update_run_progress(
            run,
            completed_batches,
            processed_rows,
            window_rows,
            max(generated_elapsed_seconds, default=0.0),
            len(window_results),
            mismatch_count=window_mismatch_count,
        )
    return run, completed_batches, processed_rows


def _advance_analysis_map_progress_for_window(run, batch_results, completed_batches, processed_rows, window_start, window_end):
    window_results = []
    window_rows = 0
    for batch_number in range(window_start, window_end + 1):
        batch_result = batch_results.get(batch_number)
        if not batch_result:
            break
        window_results.append(batch_result)
        completed_batches = batch_number
        batch_rows = _safe_int(batch_result.get('batch_row_count'))
        processed_rows += batch_rows
        window_rows += batch_rows
    if window_results:
        generated_elapsed_seconds = [
            max(_safe_float(batch_result.get('elapsed_seconds')), 0.0)
            for batch_result in window_results
            if not batch_result.get('from_checkpoint')
        ]
        run = _update_analysis_map_progress(
            run,
            completed_batches,
            processed_rows,
            window_rows,
            max(generated_elapsed_seconds, default=0.0),
            len(window_results),
        )
    return run, completed_batches, processed_rows


def _update_analysis_map_progress(
    run,
    completed_batches,
    processed_rows,
    window_rows,
    window_elapsed_seconds,
    window_batch_count,
):
    now = _now_utc()
    active_processing_seconds = max(_safe_float(run.get('active_processing_seconds')), 0.0)
    active_processing_seconds += max(_safe_float(window_elapsed_seconds), 0.0)
    batch_count = _safe_int(run.get('batch_count'))
    recent_batches = list(run.get('recent_batches') or [])[-9:]
    recent_batches.append({
        'batch_number': completed_batches,
        'batch_count': _safe_int(window_batch_count),
        'row_count': _safe_int(window_rows),
        'elapsed_seconds': round(_safe_float(window_elapsed_seconds), 3),
        'completed_at': now.isoformat(),
        'phase': 'map',
    })
    is_schema_discovery_window = _is_schema_discovery_progress_window(
        run,
        completed_batches,
        window_batch_count,
    )
    throughput = _calculate_window_throughput(
        run,
        processed_rows,
        0 if is_schema_discovery_window else window_rows,
        0 if is_schema_discovery_window else window_elapsed_seconds,
        now,
    )
    run.update({
        'completed_batches': completed_batches,
        'processed_rows': processed_rows,
        'processed_chunk_count': completed_batches,
        'analysis_phase': 'mapping',
        'updated_at': now.isoformat(),
        'last_heartbeat_at': now.isoformat(),
        'active_processing_seconds': round(active_processing_seconds, 3),
        'effective_batch_concurrency': _safe_int(window_batch_count),
        'last_message': f'Analyzed tabular chunk {completed_batches} of {batch_count}',
        'recent_batches': recent_batches,
    })
    run.update(_build_generation_progress_contract_fields(run, completed_batches, processed_rows))
    run.update(throughput)
    return _replace_claimed_run(run)


def _load_analysis_chunk_summaries(run):
    summaries = []
    batch_count = _safe_int(run.get('batch_count'))
    for batch_number in range(1, batch_count + 1):
        summary_blob_path = (
            _analysis_chunk_summary_blob_path(
                run.get('user_id'),
                run.get('conversation_id'),
                run.get('id'),
                batch_number,
            )
            if _is_tabular_combined_task(run.get('task_type'))
            else _output_blob_path(
                run.get('user_id'),
                run.get('conversation_id'),
                run.get('id'),
                batch_number,
            )
        )
        summary = _download_json_blob(summary_blob_path)
        if not isinstance(summary, dict):
            raise ValueError(f'Analysis checkpoint {batch_number}/{batch_count} was not a JSON object')
        summaries.append(summary)
    if len(summaries) != batch_count:
        raise ValueError('Analysis map phase did not produce every chunk summary')
    return summaries


def _update_analysis_reduce_progress(run, level_number, node_number, node_count, level_counts):
    now = _now_iso()
    run.update({
        'analysis_phase': 'reducing',
        'analysis_reduce_level': level_number,
        'analysis_reduce_node': node_number,
        'analysis_reduce_node_count': node_count,
        'analysis_reduce_plan': level_counts,
        'updated_at': now,
        'last_heartbeat_at': now,
        'last_message': f'Reducing tabular analysis level {level_number} node {node_number} of {node_count}',
    })
    return _replace_claimed_run(run)


def _run_analysis_reduce_tree(run, chat_service, settings, retry_attempts, batch_timeout_seconds):
    fan_in = _get_tabular_analysis_reduce_fan_in(settings)
    current_summaries = _load_analysis_chunk_summaries(run)
    level_counts = _build_analysis_reduce_plan(len(current_summaries), fan_in)
    level_number = 1
    while len(current_summaries) > 1:
        groups = _build_analysis_reduce_groups(current_summaries, fan_in)
        next_level_summaries = []
        node_count = len(groups)
        for node_index, summary_group in enumerate(groups, start=1):
            _raise_if_tabular_export_canceled(run)
            reduce_blob_path = _analysis_reduce_blob_path(
                run.get('user_id'),
                run.get('conversation_id'),
                run.get('id'),
                level_number,
                node_index,
            )
            if _blob_exists(reduce_blob_path):
                reduced_summary = _download_json_blob(reduce_blob_path)
                if not isinstance(reduced_summary, dict):
                    raise ValueError(
                        f'Analysis reduce checkpoint level {level_number} node {node_index} was malformed'
                    )
            else:
                reduced_summary = asyncio.run(_generate_analysis_reduce_summary(
                    chat_service,
                    run,
                    summary_group,
                    level_number,
                    node_index,
                    node_count,
                    retry_attempts,
                    batch_timeout_seconds,
                ))
                _raise_if_tabular_export_canceled(run)
                _upload_json_blob(
                    reduce_blob_path,
                    reduced_summary,
                    metadata={
                        'run_id': run.get('id'),
                        'conversation_id': run.get('conversation_id'),
                        'tabular_analysis_reduce': 'true',
                        'reduce_level': level_number,
                        'reduce_node': node_index,
                    },
                    overwrite=False,
                )
            next_level_summaries.append(reduced_summary)
            run = _update_analysis_reduce_progress(
                run,
                level_number,
                node_index,
                node_count,
                level_counts,
            )
        current_summaries = next_level_summaries
        level_number += 1
    return current_summaries[0] if current_summaries else {}


def _process_hierarchical_analysis_run(
    run,
    chat_service,
    input_batches,
    retry_attempts,
    batch_concurrency,
    batch_timeout_seconds,
    settings,
):
    if chat_service is None:
        raise ValueError('Hierarchical tabular analysis requires a chat model service')

    completed_batches = _safe_int(run.get('completed_batches'))
    processed_rows = _safe_int(run.get('processed_rows'))
    batch_count = _safe_int(run.get('batch_count'))
    last_logged_at = 0.0
    while completed_batches < batch_count:
        _raise_if_tabular_export_canceled(run)
        window_start = completed_batches + 1
        window_end = min(batch_count, window_start + batch_concurrency - 1)
        batch_results, batch_requests = _build_analysis_batch_window(
            run,
            input_batches,
            run.get('user_id'),
            run.get('id'),
            window_start,
            window_end,
            batch_count,
        )
        generation_error = None
        if batch_requests:
            log_event(
                '[TABULAR_GENERATED_OUTPUT] Building background analysis chunk window',
                {
                    'run_id': run.get('id'),
                    'source_file_name': run.get('source_file_name'),
                    'window_start': window_start,
                    'window_end': window_end,
                    'batch_count': batch_count,
                    'batch_concurrency': batch_concurrency,
                    'batch_timeout_seconds': batch_timeout_seconds,
                    'generation_request_count': len(batch_requests),
                },
                debug_only=True,
            )
            generated_results, generation_error = asyncio.run(
                _generate_analysis_chunk_summary_window(
                    chat_service,
                    run,
                    batch_requests,
                    batch_count,
                    retry_attempts,
                    batch_concurrency,
                    batch_timeout_seconds,
                )
            )
            _raise_if_tabular_export_canceled(run)
            batch_results.update(_checkpoint_analysis_batch_results(run, generated_results))

        previous_completed_batches = completed_batches
        run, completed_batches, processed_rows = _advance_analysis_map_progress_for_window(
            run,
            batch_results,
            completed_batches,
            processed_rows,
            window_start,
            window_end,
        )
        last_logged_at = _log_progress_if_due(run, last_logged_at)
        if generation_error:
            raise generation_error
        if completed_batches == previous_completed_batches:
            raise RuntimeError(f'No progress was made for analysis chunk window {window_start}-{window_end}')

    _raise_if_tabular_export_canceled(run)
    final_summary = _run_analysis_reduce_tree(
        run,
        chat_service,
        settings,
        retry_attempts,
        batch_timeout_seconds,
    )
    _raise_if_tabular_export_canceled(run)
    return _complete_analysis_run(run, final_summary)


def _process_combined_run(
    run,
    chat_service,
    input_batches,
    retry_attempts,
    batch_concurrency,
    batch_timeout_seconds,
    settings,
):
    if chat_service is None:
        raise ValueError('Combined tabular analysis and export requires a chat model service')

    completed_batches = _safe_int(run.get('completed_batches'))
    processed_rows = _safe_int(run.get('processed_rows'))
    batch_count = _safe_int(run.get('batch_count'))
    last_logged_at = 0.0
    while completed_batches < batch_count:
        _raise_if_tabular_export_canceled(run)
        window_start = completed_batches + 1
        window_end = min(batch_count, window_start + batch_concurrency - 1)
        if not run.get('output_schema'):
            window_end = window_start
        batch_results, batch_requests = _build_combined_batch_window(
            run,
            input_batches,
            run.get('user_id'),
            run.get('id'),
            window_start,
            window_end,
            batch_count,
        )
        generation_error = None
        if batch_requests:
            log_event(
                '[TABULAR_GENERATED_OUTPUT] Building background combined chunk window',
                {
                    'run_id': run.get('id'),
                    'source_file_name': run.get('source_file_name'),
                    'output_format': run.get('output_format'),
                    'window_start': window_start,
                    'window_end': window_end,
                    'batch_count': batch_count,
                    'batch_concurrency': batch_concurrency,
                    'batch_timeout_seconds': batch_timeout_seconds,
                    'generation_request_count': len(batch_requests),
                },
                debug_only=True,
            )
            generated_results, generation_error = asyncio.run(
                _generate_combined_chunk_result_window(
                    chat_service,
                    run,
                    batch_requests,
                    batch_count,
                    retry_attempts,
                    batch_concurrency,
                    batch_timeout_seconds,
                    expected_output_schema=run.get('output_schema'),
                    transformation_spec=_get_tabular_run_transformation_spec(run),
                    generation_plan=_load_ready_active_tabular_generation_plan(run),
                    semantic_validation_options=_get_tabular_semantic_validation_options(run),
                )
            )
            _raise_if_tabular_export_canceled(run)
            if generation_error and not generated_results:
                raise generation_error
            batch_results.update(_checkpoint_combined_batch_results(run, generated_results))

        previous_completed_batches = completed_batches
        run, completed_batches, processed_rows = _advance_analysis_map_progress_for_window(
            run,
            batch_results,
            completed_batches,
            processed_rows,
            window_start,
            window_end,
        )
        last_logged_at = _log_progress_if_due(run, last_logged_at)
        if generation_error:
            raise generation_error
        if completed_batches == previous_completed_batches:
            raise RuntimeError(f'No progress was made for combined tabular chunk window {window_start}-{window_end}')

    _raise_if_tabular_export_canceled(run)
    run = _publish_combined_structured_export_phase(run)
    _raise_if_tabular_export_canceled(run)
    final_summary = _run_analysis_reduce_tree(
        run,
        chat_service,
        settings,
        retry_attempts,
        batch_timeout_seconds,
    )
    _raise_if_tabular_export_canceled(run)
    return _complete_combined_analysis_run(run, final_summary)


def _process_structured_export_rolling_pool(
    run,
    chat_service,
    input_batches,
    retry_attempts,
    batch_concurrency,
    batch_timeout_seconds,
    settings,
    generation_plan,
):
    if chat_service is None:
        raise ValueError('Rolling tabular structured export requires a chat model service')
    if not _is_rolling_executor_ready(run):
        raise ValueError('Rolling worker pool requires a ready active generation plan')

    batch_count = _safe_int(run.get('batch_count'))
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Rolling worker pool started',
        {
            'run_id': run.get('id'),
            'conversation_id': run.get('conversation_id'),
            'user_id': run.get('user_id'),
            'batch_count': batch_count,
            'batch_concurrency': batch_concurrency,
            'checkpoint_writer_concurrency': _get_checkpoint_writer_concurrency(settings, run),
            'heartbeat_seconds': _get_tabular_generation_heartbeat_seconds(settings, run),
            'independent_batch_retries_enabled': _is_independent_batch_retries_enabled(settings, run),
            'response_protocol_version': run.get('response_protocol_version'),
            'plan_hash_present': bool(run.get('plan_hash')),
        },
        level=logging.INFO,
    )
    run, completed_batches, _processed_rows, last_logged_at = asyncio.run(
        _generate_and_checkpoint_rolling_pool_entries(
            run,
            chat_service,
            input_batches,
            run.get('user_question'),
            batch_count,
            run.get('source_file_name'),
            run.get('selected_sheet'),
            retry_attempts,
            run.get('id'),
            run.get('user_id'),
            batch_concurrency,
            _get_checkpoint_writer_concurrency(settings, run),
            _get_tabular_generation_heartbeat_seconds(settings, run),
            independent_batch_retries_enabled=_is_independent_batch_retries_enabled(settings, run),
            last_logged_at=0.0,
            batch_timeout_seconds=batch_timeout_seconds,
            response_protocol=run.get('response_protocol_version'),
            generation_plan=generation_plan,
            transformation_spec=_get_tabular_run_transformation_spec(run),
            semantic_validation_options=_get_tabular_semantic_validation_options(run),
        )
    )
    del last_logged_at
    if completed_batches != batch_count:
        raise RuntimeError(f'Rolling worker pool completed {completed_batches} of {batch_count} batch(es)')
    _raise_if_tabular_export_canceled(run)
    return _complete_run(run)


def process_tabular_generated_output_run(run_id, user_id):
    """Process or resume a checkpointed tabular generated-output run."""
    normalized_run_id = str(run_id or '').strip()
    normalized_user_id = str(user_id or '').strip()
    if not normalized_run_id or not normalized_user_id:
        return None

    settings = get_settings()
    run = _try_claim_run(normalized_user_id, normalized_run_id, settings)
    if not run:
        return None

    # Where the run is, for its failure record (from 1.0.221).
    stage = TABULAR_RUN_FAILURE_STAGE_STAGING
    try:
        _authorize_tabular_export_run_execution(run)
        run = _migrate_legacy_tabular_export_run(run)
        if run.get('source_descriptor') and not run.get('source_staging_complete'):
            run = _stage_tabular_generated_output_source(run, settings)
        _validate_exhaustive_row_analysis_contract(
            run.get('row_analysis_mode'),
            run.get('row_analysis_questions'),
            _get_tabular_run_public_output_schema(run),
        )
        if run.get('execution_policy') == 'data_only' and run.get('row_count') == 0:
            if run.get('task_type') != TABULAR_RUN_TASK_STRUCTURED_EXPORT:
                raise ValueError('Empty native analysis requires an explicit records schema.')
            stage = TABULAR_RUN_FAILURE_STAGE_COMMIT
            return _complete_run(run)
        stage = TABULAR_RUN_FAILURE_STAGE_GENERATION

        retry_attempts = _settings_int(
            settings,
            'tabular_generated_output_batch_retry_attempts',
            TABULAR_EXPORT_DEFAULT_BATCH_RETRY_ATTEMPTS,
            minimum=1,
            maximum=5,
        )
        batch_concurrency = _resolve_tabular_batch_concurrency(
            settings,
            run.get('batch_count'),
        )
        if _safe_int(run.get('batch_concurrency')) != batch_concurrency:
            run.update({
                'batch_concurrency': batch_concurrency,
                'updated_at': _now_iso(),
                'last_heartbeat_at': _now_iso(),
            })
            run = _replace_claimed_run(run)
        stale_seconds = _settings_int(
            settings,
            'tabular_generated_output_stale_seconds',
            TABULAR_EXPORT_DEFAULT_STALE_SECONDS,
            minimum=60,
        )
        batch_timeout_seconds = min(
            _settings_int(
                settings,
                'tabular_generated_output_batch_timeout_seconds',
                TABULAR_EXPORT_DEFAULT_BATCH_TIMEOUT_SECONDS,
                minimum=30,
                maximum=900,
            ),
            max(30, stale_seconds - 30),
        )
        normalized_task_type = _normalize_tabular_run_task_type(run.get('task_type'))
        transformation_spec = _get_tabular_run_transformation_spec(run)
        deterministic_only_structured_export = (
            normalized_task_type == TABULAR_RUN_TASK_STRUCTURED_EXPORT
            and is_tabular_transformation_deterministic_only(
                transformation_spec,
                public_output_schema=_get_tabular_run_public_output_schema(run),
            )
        )
        chat_service = None
        if not run.get('passthrough_input_rows') and not deterministic_only_structured_export:
            has_snapshotted_chunk_model = bool(str(run.get('chunk_gpt_model') or '').strip())
            chat_service = _build_chat_service(
                run.get('chunk_gpt_model') if has_snapshotted_chunk_model else run.get('gpt_model'),
                settings,
                model_context=(
                    run.get('chunk_model_context')
                    if has_snapshotted_chunk_model
                    else run.get('model_context')
                ),
                preselected=has_snapshotted_chunk_model,
            )
            chat_service = guard_chat_service(
                chat_service, source_validator=lambda: _authorize_tabular_export_run_execution(run),
            )
        completed_batches = _safe_int(run.get('completed_batches'))
        processed_rows = _safe_int(run.get('processed_rows'))
        batch_count = _safe_int(run.get('batch_count'))
        last_logged_at = 0.0
        input_batches = None
        input_batches_blob_path = str(run.get('input_blob_path') or '').strip()
        if input_batches_blob_path:
            input_batches = _download_json_blob(input_batches_blob_path)
            if not isinstance(input_batches, list):
                raise ValueError('Input batches blob was not a JSON array')

        run = _ensure_tabular_generation_plan(
            run,
            chat_service,
            input_batches,
            settings,
            batch_timeout_seconds,
        )
        generation_plan = _load_ready_active_tabular_generation_plan(run)
        if str(run.get('executor_mode') or '').strip() == TABULAR_EXECUTOR_MODE_ROLLING_POOL:
            if not _is_rolling_executor_ready(run):
                if str(run.get('plan_status') or '').strip().lower() in {'fallback', 'disabled', 'not_applicable'}:
                    run = _downgrade_rolling_executor_to_fixed_window(run, run.get('plan_status'))
                else:
                    raise ValueError('Rolling worker pool requires a ready active generation plan')

        log_event(
            '[TABULAR_GENERATED_OUTPUT] Background export run started',
            {
                'run_id': normalized_run_id,
                'conversation_id': run.get('conversation_id'),
                'user_id': normalized_user_id,
                'source_file_name': run.get('source_file_name'),
                'output_format': run.get('output_format'),
                'task_type': _normalize_tabular_run_task_type(run.get('task_type')),
                'row_count': run.get('row_count'),
                'batch_count': batch_count,
                'resume_completed_batches': completed_batches,
                'batch_concurrency': batch_concurrency,
                'batch_timeout_seconds': batch_timeout_seconds,
                'executor_mode': run.get('executor_mode'),
            },
            level=logging.INFO,
        )

        if normalized_task_type == TABULAR_RUN_TASK_COMBINED:
            return _process_combined_run(
                run,
                chat_service,
                input_batches,
                retry_attempts,
                batch_concurrency,
                batch_timeout_seconds,
                settings,
            )

        if normalized_task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS:
            return _process_hierarchical_analysis_run(
                run,
                chat_service,
                input_batches,
                retry_attempts,
                batch_concurrency,
                batch_timeout_seconds,
                settings,
            )

        if str(run.get('executor_mode') or '').strip() == TABULAR_EXECUTOR_MODE_ROLLING_POOL:
            return _process_structured_export_rolling_pool(
                run,
                chat_service,
                input_batches,
                retry_attempts,
                batch_concurrency,
                batch_timeout_seconds,
                settings,
                generation_plan,
            )

        durable_output_batches = _scan_output_checkpoint_batches_for_run(run)
        while completed_batches < batch_count:
            _raise_if_tabular_export_canceled(run)
            window_start = completed_batches + 1
            window_end = min(batch_count, window_start + batch_concurrency - 1)
            if not run.get('output_schema'):
                window_end = window_start
            batch_results, batch_requests = _build_batch_window(
                run,
                input_batches,
                normalized_user_id,
                normalized_run_id,
                window_start,
                window_end,
                batch_count,
                durable_output_batches=durable_output_batches,
            )

            generation_error = None
            if batch_requests:
                log_event(
                    '[TABULAR_GENERATED_OUTPUT] Building background structured export batch window',
                    {
                        'run_id': normalized_run_id,
                        'source_file_name': run.get('source_file_name'),
                        'output_format': run.get('output_format'),
                        'window_start': window_start,
                        'window_end': window_end,
                        'batch_count': batch_count,
                        'batch_concurrency': batch_concurrency,
                        'batch_timeout_seconds': batch_timeout_seconds,
                        'generation_request_count': len(batch_requests),
                    },
                    debug_only=True,
                )
                if run.get('passthrough_input_rows'):
                    generated_results = _build_passthrough_batch_results(run, batch_requests)
                elif deterministic_only_structured_export:
                    generated_results = _build_deterministic_transformation_batch_results(run, batch_requests)
                elif _is_completion_driven_checkpointing_enabled(settings, run):
                    generated_batch_results, generation_error = asyncio.run(
                        _generate_and_checkpoint_batch_window_entries(
                            run,
                            chat_service,
                            run.get('user_question'),
                            batch_requests,
                            batch_count,
                            run.get('source_file_name'),
                            run.get('selected_sheet'),
                            retry_attempts,
                            normalized_run_id,
                            batch_concurrency,
                            _get_checkpoint_writer_concurrency(settings, run),
                            expected_output_schema=run.get('output_schema'),
                            batch_timeout_seconds=batch_timeout_seconds,
                            response_protocol=run.get('response_protocol_version'),
                            generation_plan=generation_plan,
                            transformation_spec=_get_tabular_run_transformation_spec(run),
                            semantic_validation_options=_get_tabular_semantic_validation_options(run),
                        )
                    )
                    batch_results.update(generated_batch_results)
                    durable_output_batches.update(generated_batch_results)
                    generated_results = []
                else:
                    generated_results, generation_error = asyncio.run(
                        _generate_batch_window_entries(
                            chat_service,
                            run.get('user_question'),
                            batch_requests,
                            batch_count,
                            run.get('source_file_name'),
                            run.get('selected_sheet'),
                            retry_attempts,
                            normalized_run_id,
                            batch_concurrency,
                            expected_output_schema=run.get('output_schema'),
                            batch_timeout_seconds=batch_timeout_seconds,
                            response_protocol=run.get('response_protocol_version'),
                            generation_plan=generation_plan,
                            transformation_spec=_get_tabular_run_transformation_spec(run),
                            semantic_validation_options=_get_tabular_semantic_validation_options(run),
                        )
                    )
                _raise_if_tabular_export_canceled(run)
                if generated_results:
                    checkpointed_batch_results = _checkpoint_generated_batch_results(run, generated_results)
                    batch_results.update(checkpointed_batch_results)
                    durable_output_batches.update(checkpointed_batch_results)

            previous_completed_batches = completed_batches
            run, completed_batches, processed_rows = _advance_run_progress_for_window(
                run,
                batch_results,
                completed_batches,
                processed_rows,
                window_start,
                window_end,
            )
            last_logged_at = _log_progress_if_due(run, last_logged_at)
            if generation_error:
                raise generation_error
            if completed_batches == previous_completed_batches:
                raise RuntimeError(f'No progress was made for batch window {window_start}-{window_end}')

        _raise_if_tabular_export_canceled(run)
        stage = TABULAR_RUN_FAILURE_STAGE_COMMIT
        return _complete_run(run)
    except TabularExportCanceledError:
        return _read_run(normalized_user_id, normalized_run_id)
    except TabularExportLeaseLostError:
        return _read_run(normalized_user_id, normalized_run_id)
    except TabularGenerationPlanError as exc:
        failed_run = exc.failed_run if isinstance(exc.failed_run, dict) else run
        return _mark_run_failed(failed_run, exc, stage)
    except Exception as exc:
        if isinstance(exc, BlobContainerUnavailableError):
            return _mark_run_failed(run, exc, stage)
        if run.get('execution_policy') == 'data_only' and isinstance(exc, (PermissionError, ScreeningError)):
            return _mark_run_failed(run, exc, stage)
        if _is_retryable_export_error(exc):
            return _mark_run_retryable(run, exc, settings, retry_category='transient', stage=stage)
        if _is_retryable_model_validation_error(exc):
            return _mark_run_retryable(run, exc, settings, retry_category='model_validation', stage=stage)
        return _mark_run_failed(run, exc, stage)


def submit_tabular_generated_output_run(run_id, user_id):
    """Submit a queued export run to the app executor when one is available."""
    if not has_app_context():
        return False

    executor = current_app.extensions.get('executor')
    if executor and hasattr(executor, 'submit_stored'):
        executor.submit_stored(
            f'tabular_generated_output_{run_id}',
            process_tabular_generated_output_run,
            run_id=run_id,
            user_id=user_id,
        )
        return True
    if executor and hasattr(executor, 'submit'):
        executor.submit(process_tabular_generated_output_run, run_id, user_id)
        return True
    return False


def queue_tabular_generated_output_run(
    user_id,
    conversation_id,
    user_question,
    source_candidate,
    output_format,
    row_batches,
    gpt_model,
    settings=None,
    model_context=None,
    source_descriptor=None,
    passthrough_input_rows=False,
    task_type=TABULAR_RUN_TASK_STRUCTURED_EXPORT,
    analysis_objective=None,
    planner_metadata=None,
    execution_policy='publish',
    compute_context=None,
    submit=True,
):
    """Stage batch input blobs, create a run record, and submit background processing."""
    normalized_user_id = str(user_id or '').strip()
    normalized_conversation_id = str(conversation_id or '').strip()
    if not normalized_user_id or not normalized_conversation_id:
        raise ValueError('user_id and conversation_id are required for background tabular export')

    if execution_policy not in {'publish', 'data_only'}:
        raise ValueError('The native execution policy is invalid.')
    if execution_policy == 'publish':
        # Last line of defense: a chat turn that withheld this action must not start the run,
        # whatever an earlier detector concluded. Runs with no recorded decision are unaffected.
        enforce_action_permitted(user_question, ACTION_BACKGROUND_RUN, conversation_id=normalized_conversation_id)
        if _normalize_tabular_run_task_type(task_type) != TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS:
            enforce_action_permitted(user_question, ACTION_FILE_EXPORT, conversation_id=normalized_conversation_id)
    if compute_context is not None and execution_policy != 'data_only':
        raise ValueError('Native compute ownership requires a data-only policy.')
    if execution_policy == 'data_only':
        compute_context = deepcopy(validate_native_compute_context(compute_context))
        run_id = native_compute_job_id(compute_context['producer'])
        if (
            not isinstance(source_descriptor, dict) or not source_descriptor
            or type(source_descriptor.get('expected_row_count')) is not int
            or source_descriptor['expected_row_count'] < 0
            or source_descriptor.get('document_id') != compute_context['sources'][0]['document_id']
            or bool(passthrough_input_rows) != (compute_context['operation'] == 'query')
        ):
            raise ValueError('Native computation requires its exact replayable source contract.')
        _authorize_tabular_export_run_execution({
            'id': run_id, 'user_id': normalized_user_id, 'conversation_id': normalized_conversation_id,
            'status': 'queued', 'execution_policy': execution_policy, 'compute_context': compute_context,
            'source_descriptor': source_descriptor,
        })
        try:
            existing = _read_run(normalized_user_id, run_id)
        except CosmosResourceNotFoundError:
            existing = None
        if existing is not None:
            if (
                existing.get('compute_context') != compute_context
                or existing.get('execution_policy') != execution_policy
                or (existing.get('source_descriptor') or {}).get('blob_etag') != source_descriptor.get('blob_etag')
            ):
                raise ValueError('The native computation request changed within its producer attempt.')
            _authorize_tabular_export_run_execution(existing)
            return existing
    else:
        run_id = str(uuid.uuid4())
    source_candidate = source_candidate if isinstance(source_candidate, dict) else {}
    source_file_name = str(source_candidate.get('filename') or 'tabular_output').strip() or 'tabular_output'
    selected_sheet = str(source_candidate.get('selected_sheet') or '').strip()
    normalized_task_type = _normalize_tabular_run_task_type(task_type)
    normalized_output_format = str(output_format or 'json').strip().lower() or 'json'
    if normalized_task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS:
        normalized_output_format = 'md'
    normalized_analysis_objective = str(analysis_objective or '').strip()
    if not normalized_analysis_objective and normalized_task_type in {
        TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS,
        TABULAR_RUN_TASK_COMBINED,
    }:
        normalized_analysis_objective = str(user_question or '').strip()
    if normalized_task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS:
        generated_file_name = _build_analysis_file_name(source_file_name)
    elif normalized_output_format == 'md':
        generated_file_name = _build_row_analysis_file_name(source_file_name)
    else:
        generated_file_name = _build_generated_file_name(source_file_name, normalized_output_format)
    analysis_generated_file_name = (
        _build_analysis_file_name(source_file_name)
        if normalized_task_type == TABULAR_RUN_TASK_COMBINED
        else None
    )
    settings = settings or {}
    source_descriptor = dict(source_descriptor or {})
    tabular_planner_metadata = _normalize_tabular_run_planner_metadata(planner_metadata)
    deliverable_contract = tabular_planner_metadata.get('deliverable_contract') or {}
    contract_public_output_schema = list(deliverable_contract.get('public_output_schema') or [])
    contract_internal_checkpoint_schema = list(deliverable_contract.get('internal_checkpoint_schema') or [])
    contract_transformation_spec = dict(deliverable_contract.get('transformation_spec') or {})
    deterministic_only_structured_export = (
        normalized_task_type == TABULAR_RUN_TASK_STRUCTURED_EXPORT
        and is_tabular_transformation_deterministic_only(
            contract_transformation_spec,
            public_output_schema=contract_public_output_schema,
        )
    )
    source_authorization = dict(source_candidate.get('source_authorization') or {})
    staged_row_count = 0
    staged_char_count = 0
    staged_batch_count = 0
    staged_chunk_row_counts = []
    model_batch_budget = _build_model_aware_source_batch_budget(
        gpt_model,
        settings,
        model_context=model_context,
        task_type=normalized_task_type,
        user_question=user_question,
    )
    row_analysis_mode = str(tabular_planner_metadata.get('row_analysis_mode') or '').strip().lower()
    row_analysis_questions = list(tabular_planner_metadata.get('row_analysis_questions') or [])
    _validate_exhaustive_row_analysis_contract(
        row_analysis_mode,
        row_analysis_questions,
        contract_public_output_schema,
    )
    if row_analysis_mode == 'exhaustive':
        question_count = max(1, len(row_analysis_questions))
        estimated_output_chars_per_row = max(
            600,
            question_count * TABULAR_ROW_ANALYSIS_ANSWER_ESTIMATED_CHARS,
        )
        output_char_budget = max(
            1000,
            _safe_int(model_batch_budget.get('output_token_budget'), minimum=1)
            * TABULAR_EXPORT_APPROXIMATE_CHARS_PER_TOKEN,
        )
        model_batch_budget['max_rows'] = min(
            _safe_int(model_batch_budget.get('max_rows'), minimum=1),
            max(1, output_char_budget // estimated_output_chars_per_row),
        )
    chunk_gpt_model, chunk_model_context = _resolve_tabular_chunk_model_selection(
        gpt_model,
        settings,
        model_context=model_context,
    )
    rollout_settings = _build_tabular_generation_rollout_assignment(
        settings,
        normalized_user_id,
        normalized_conversation_id,
        run_id,
    )
    requested_plan_mode = (
        rollout_settings.get('tabular_generation_plan_mode')
        if rollout_settings.get('enable_tabular_generation_plan')
        else 'off'
    )
    if (
        normalized_task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS
        or passthrough_input_rows
        or deterministic_only_structured_export
        or bool(contract_transformation_spec)
    ):
        requested_plan_mode = 'off'
    tabular_planner_metadata = _ensure_active_tabular_run_deliverable_contract(
        tabular_planner_metadata,
        requested_plan_mode,
        normalized_task_type,
        normalized_output_format,
        user_question,
    )
    response_protocol_version = _select_tabular_response_protocol(
        rollout_settings,
        requested_plan_mode,
        normalized_task_type,
        passthrough_input_rows=passthrough_input_rows,
    )
    executor_mode = _select_tabular_executor_mode(
        rollout_settings,
        requested_plan_mode,
        normalized_task_type,
        passthrough_input_rows=passthrough_input_rows,
    )
    retry_mode = _select_tabular_retry_mode(rollout_settings, executor_mode)
    passthrough_output_fields = []

    if source_descriptor:
        staged_row_count = _safe_int(source_descriptor.get('expected_row_count'))
        if staged_row_count <= 0 and execution_policy != 'data_only':
            raise ValueError('Source query descriptor must include the expected row count')
        if staged_row_count == 0 and not contract_public_output_schema:
            raise ValueError('An empty native result requires an explicit output schema.')
        source_descriptor['batch_max_rows'] = model_batch_budget['max_rows']
        source_descriptor['batch_max_chars'] = model_batch_budget['max_chars']
        schema_probe_rows = _resolve_tabular_schema_probe_rows(
            settings,
            requested_plan_mode,
            normalized_task_type,
            staged_row_count,
            source_descriptor['batch_max_rows'],
        )
        source_descriptor['schema_probe_rows'] = schema_probe_rows
        token_max_batch_rows = source_descriptor['batch_max_rows']
        estimated_serialized_row_chars = _safe_int(
            source_descriptor.get('estimated_serialized_row_chars'),
            minimum=0,
        )
        if not estimated_serialized_row_chars:
            sampled_candidate_rows = [
                row
                for row in (source_candidate.get('rows') or [])[:5]
                if isinstance(row, dict)
            ]
            if sampled_candidate_rows:
                estimated_serialized_row_chars = max(
                    len(_dump_generated_output_json(row))
                    for row in sampled_candidate_rows
                )
                source_descriptor['estimated_serialized_row_chars'] = estimated_serialized_row_chars
        character_aware_batch_rows = _resolve_tabular_source_batch_capacity(
            token_max_batch_rows,
            source_descriptor['batch_max_chars'],
            estimated_serialized_row_chars,
        )
        balance_settings = dict(settings)
        balance_settings['enable_tabular_generation_balanced_batches'] = bool(
            rollout_settings.get('enable_tabular_generation_balanced_batches')
        )
        unbalanced_batch_rows = character_aware_batch_rows
        source_descriptor['batch_max_rows'] = _balance_tabular_source_batch_rows(
            balance_settings,
            staged_row_count,
            unbalanced_batch_rows,
            schema_probe_rows,
        )
        model_batch_budget['token_max_rows'] = token_max_batch_rows
        model_batch_budget['character_max_rows'] = character_aware_batch_rows
        model_batch_budget['max_rows'] = source_descriptor['batch_max_rows']
        staged_batch_count = _estimate_tabular_source_batch_count(
            staged_row_count,
            source_descriptor['batch_max_rows'],
            schema_probe_rows,
        )
        if staged_row_count == 0:
            staged_batch_count = 0
        if source_descriptor['batch_max_rows'] != unbalanced_batch_rows:
            log_event(
                '[TABULAR_GENERATED_OUTPUT] Balanced source batches across concurrency waves',
                {
                    'run_id': run_id,
                    'row_count': staged_row_count,
                    'schema_probe_rows': schema_probe_rows,
                    'token_max_rows': token_max_batch_rows,
                    'character_max_rows': character_aware_batch_rows,
                    'balanced_max_rows': source_descriptor['batch_max_rows'],
                    'balanced_batch_count': staged_batch_count,
                },
                level=logging.INFO,
            )
        source_authorization = {
            field_name: source_descriptor.get(field_name)
            for field_name in ('source', 'scope_id', 'container', 'blob_path', PROVENANCE_FIELD)
        }
    else:
        for index, batch_rows in enumerate(row_batches or [], start=1):
            if not isinstance(batch_rows, list):
                batch_rows = list(batch_rows or [])
            prepared_batch_rows = _prepare_tabular_source_rows(
                batch_rows,
                start_row=staged_row_count,
                token_namespace=run_id,
            )
            if passthrough_input_rows:
                passthrough_output_fields = _extend_passthrough_output_field_names(
                    passthrough_output_fields,
                    prepared_batch_rows,
                )
            _upload_json_blob(
                _input_blob_path(normalized_user_id, normalized_conversation_id, run_id, index),
                prepared_batch_rows,
                metadata={
                    'run_id': run_id,
                    'conversation_id': normalized_conversation_id,
                    'generated_output_input': 'true',
                    'batch_number': index,
                },
                strict=True,
            )
            staged_row_count += len(prepared_batch_rows)
            staged_chunk_row_counts.append(len(prepared_batch_rows))
            staged_char_count += len(json.dumps(prepared_batch_rows, default=str, ensure_ascii=False))
            staged_batch_count = index

        if not staged_batch_count or not staged_row_count:
            raise ValueError('At least one source row is required for a background tabular export')

    passthrough_output_schema = (
        [
            TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
            TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
        ] + passthrough_output_fields
        if passthrough_output_fields
        else []
    )

    # Data-only jobs reserve their deterministic identity before the worker
    # writes any checkpoints. A duplicate submit must not overwrite its inputs.
    chunk_manifest = None
    if execution_policy != 'data_only':
        chunk_manifest = _write_chunk_manifest_for_run(
            normalized_user_id,
            normalized_conversation_id,
            run_id,
            staged_batch_count,
            row_count=staged_row_count,
            chunk_row_counts=staged_chunk_row_counts if staged_chunk_row_counts else None,
            estimated_rows_per_chunk=source_descriptor.get('batch_max_rows') if source_descriptor else None,
            chunk_status='pending_source_staging' if source_descriptor else 'staged',
        )

    now = _now_iso()
    run = {
        'id': run_id,
        'type': TABULAR_EXPORT_RUN_TYPE,
        'contract_version': TABULAR_EXPORT_CONTRACT_VERSION,
        'generation_contract_version': TABULAR_GENERATION_CONTRACT_VERSION,
        'response_protocol_version': response_protocol_version,
        'executor_mode': executor_mode,
        'retry_mode': retry_mode,
        'generation_rollout_settings': rollout_settings,
        'tabular_planner_metadata': tabular_planner_metadata,
        'task_type': normalized_task_type,
        'analysis_objective': normalized_analysis_objective,
        'row_analysis_mode': row_analysis_mode,
        'row_analysis_questions': row_analysis_questions,
        'user_id': normalized_user_id,
        'conversation_id': normalized_conversation_id,
        'status': TABULAR_EXPORT_STATUS_QUEUED,
        'created_at': now,
        'updated_at': now,
        'started_at': None,
        'completed_at': None,
        'last_heartbeat_at': None,
        'user_question': str(user_question or ''),
        'source_file_name': source_file_name,
        'selected_sheet': selected_sheet,
        'output_format': normalized_output_format,
        'gpt_model': str(gpt_model or '').strip(),
        'model_context': model_context if isinstance(model_context, dict) else {},
        'chunk_gpt_model': str(chunk_gpt_model or '').strip(),
        'chunk_model_context': chunk_model_context if isinstance(chunk_model_context, dict) else {},
        'passthrough_input_rows': bool(passthrough_input_rows),
        'passthrough_reason_code': (
            str(source_candidate.get('passthrough_reason_code') or '').strip()[:80]
            if passthrough_input_rows
            else None
        ),
        'generated_file_name': generated_file_name,
        'analysis_generated_file_name': analysis_generated_file_name,
        'row_count': staged_row_count,
        'batch_count': staged_batch_count,
        'total_chunk_count': staged_batch_count,
        'processed_chunk_count': 0,
        'failed_chunk_count': 0,
        'chunk_manifest': chunk_manifest,
        'completed_batches': 0,
        'planned_batch_count': staged_batch_count,
        'completed_batch_count': 0,
        'highest_contiguous_batch': 0,
        'active_batch_count': 0,
        'pending_batch_count': staged_batch_count,
        'checkpointing_batch_count': 0,
        'retry_wait_batch_count': 0,
        'exhausted_batch_count': 0,
        'systemic_failure_circuit_open': False,
        'systemic_failure_category': None,
        'systemic_failure_signature': None,
        'systemic_failure_opened_at': None,
        'checkpointed_row_count': 0,
        'generation_started_at': None,
        'generation_completed_at': None,
        'plan_blob_path': None,
        'plan_hash': None,
        'plan_mode': requested_plan_mode,
        'plan_status': 'pending' if requested_plan_mode in {'shadow', 'active'} else 'disabled',
        'plan_failure_reason': None,
        'planner_model': None,
        'planner_started_at': None,
        'planner_completed_at': None,
        'processed_rows': 0,
        # Only lock the schema up front when real output columns are already known; otherwise
        # defer to batch-1 discovery instead of validating against a lineage-only placeholder.
        # Passthrough rows are already final output, so their union schema is known at queue time.
        'output_schema': (
            contract_internal_checkpoint_schema
            if contract_public_output_schema
            else passthrough_output_schema or None
        ),
        'public_output_schema': contract_public_output_schema or passthrough_output_fields,
        'internal_checkpoint_schema': contract_internal_checkpoint_schema or passthrough_output_schema,
        'lineage_schema': [
            TABULAR_EXPORT_OUTPUT_ROW_NUMBER_FIELD,
            TABULAR_EXPORT_OUTPUT_ROW_IDENTITY_FIELD,
        ],
        'transformation_spec': contract_transformation_spec,
        'source_descriptor': source_descriptor or None,
        'batch_budget': model_batch_budget,
        'source_authorization': source_authorization or None,
        'screening_sources': current_request_source_provenance(),
        'source_staging_complete': not bool(source_descriptor),
        'source_staged_rows': 0 if source_descriptor else staged_row_count,
        'source_staged_batches': 0 if source_descriptor else staged_batch_count,
        'source_scan_row_count': 0,
        'input_blob_container': storage_account_personal_chat_container_name,
        'input_blob_path': None,
        'input_blob_prefix': f'{normalized_user_id}/{normalized_conversation_id}/generated/tabular_runs/{run_id}/input/',
        'output_blob_container': storage_account_personal_chat_container_name,
        'output_blob_prefix': f'{normalized_user_id}/{normalized_conversation_id}/generated/tabular_runs/{run_id}/output/',
        'retry_blob_container': storage_account_personal_chat_container_name,
        'retry_blob_prefix': f'{normalized_user_id}/{normalized_conversation_id}/generated/tabular_runs/{run_id}/retry/',
        'staged_input_char_count': staged_char_count,
        'mismatch_count': 0,
        'retry_count': 0,
        'recent_batches': [],
        'recent_progress_windows': [],
        'analysis_phase': 'queued' if _is_tabular_analysis_task(normalized_task_type) else None,
        'active_processing_seconds': 0,
        'last_message': (
            'Queued background tabular run; preparing source checkpoints'
            if source_descriptor
            else
            'Queued background combined tabular analysis and export'
            if normalized_task_type == TABULAR_RUN_TASK_COMBINED
            else
            'Queued background tabular analysis'
            if normalized_task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS
            else 'Queued background structured export'
        ),
        'last_error': None,
        'final_artifact': None,
        'structured_export_artifact': None,
        'analysis_artifact': None,
        'combined_artifacts': [],
    }
    if execution_policy == 'data_only':
        run.update({
            'execution_policy': execution_policy, 'compute_context': compute_context,
            'computation_state': 'pending', 'native_result_manifest': None,
        })
        _authorize_tabular_export_run_execution(run)
        try:
            cosmos_tabular_export_runs_container.create_item(body=run)
        except CosmosResourceExistsError:
            existing = _read_run(normalized_user_id, run_id)
            if (
                existing.get('compute_context') != compute_context
                or existing.get('execution_policy') != execution_policy
                or (existing.get('source_descriptor') or {}).get('blob_etag') != source_descriptor.get('blob_etag')
            ):
                raise ValueError('The native computation request changed within its producer attempt.')
            _authorize_tabular_export_run_execution(existing)
            return existing
    else:
        run['artifact_set_manifest'] = _build_or_update_artifact_set_manifest(run)
        cosmos_tabular_export_runs_container.create_item(body=run)
    submitted = submit_tabular_generated_output_run(run_id, normalized_user_id) if submit else False
    run['submitted_to_executor'] = submitted

    log_event(
        '[TABULAR_GENERATED_OUTPUT] Queued background export run',
        {
            'run_id': run_id,
            'conversation_id': normalized_conversation_id,
            'user_id': normalized_user_id,
            'source_file_name': source_file_name,
            'selected_sheet': selected_sheet,
            'output_format': normalized_output_format,
            'task_type': normalized_task_type,
            'row_count': staged_row_count,
            'batch_count': staged_batch_count,
            'total_chunk_count': staged_batch_count,
            'staged_input_char_count': staged_char_count,
            'batch_max_rows': model_batch_budget.get('max_rows'),
            'batch_token_max_rows': model_batch_budget.get('token_max_rows'),
            'batch_character_max_rows': model_batch_budget.get('character_max_rows'),
            'batch_max_chars': model_batch_budget.get('max_chars'),
            'batch_input_token_budget': model_batch_budget.get('input_token_budget'),
            'batch_output_token_budget': model_batch_budget.get('output_token_budget'),
            'model_limit_source': model_batch_budget.get('limit_source'),
            'generation_contract_version': TABULAR_GENERATION_CONTRACT_VERSION,
            'response_protocol_version': response_protocol_version,
            'executor_mode': executor_mode,
            'retry_mode': retry_mode,
            'rollout_percentage': rollout_settings.get('tabular_generation_rollout_percentage'),
            'rollout_bucket': rollout_settings.get('tabular_generation_rollout_bucket'),
            'rollout_cohort': rollout_settings.get('tabular_generation_rollout_cohort'),
            'rollout_hash_version': rollout_settings.get('tabular_generation_rollout_hash_version'),
            'planner_mode': rollout_settings.get('tabular_generation_plan_mode'),
            'compact_protocol_enabled': rollout_settings.get('enable_tabular_compact_response_protocol'),
            'completion_checkpointing_enabled': rollout_settings.get(
                'enable_tabular_completion_driven_checkpointing'
            ),
            'rolling_pool_enabled': rollout_settings.get('enable_tabular_rolling_worker_pool'),
            'independent_retries_enabled': rollout_settings.get('enable_tabular_independent_batch_retries'),
            'source_backed': bool(source_descriptor),
            'submitted_to_executor': submitted,
        },
        level=logging.INFO,
    )
    return run


def check_due_tabular_generated_output_runs_once(limit=None):
    """Resume queued or stale tabular generated-output runs."""
    settings = get_settings()
    scan_limit = _safe_int(
        limit,
        default=_settings_int(
            settings,
            'tabular_generated_output_scheduler_scan_limit',
            TABULAR_EXPORT_DEFAULT_SCAN_LIMIT,
            minimum=1,
            maximum=10,
        ),
        minimum=1,
        maximum=10,
    )

    scanned_candidates = []
    status_counts = {}
    for status in TABULAR_EXPORT_SCHEDULER_STATUSES:
        status_candidates = _query_scheduler_candidates_by_status(status, scan_limit, settings)
        status_counts[status] = len(status_candidates)
        scanned_candidates.extend(status_candidates)

    seen_keys = set()
    candidates = []
    skipped = []
    for run in sorted(scanned_candidates, key=_scheduler_candidate_sort_key):
        candidate_key = (run.get('user_id'), run.get('id'))
        if candidate_key in seen_keys:
            continue
        seen_keys.add(candidate_key)
        status = str(run.get('status') or '').strip().lower()
        candidate_reason = _scheduler_candidate_reason(run, settings)
        if not candidate_reason:
            skipped.append({
                'run_id': run.get('id'),
                'status': status,
                'reason': 'candidate is not due',
            })
            continue
        candidates.append({'run': run, 'reason': candidate_reason})
        if len(candidates) >= scan_limit:
            break

    processed = []
    for candidate in candidates:
        run = candidate.get('run') or {}
        status = str(run.get('status') or '').strip().lower()
        submitted = submit_tabular_generated_output_run(run.get('id'), run.get('user_id'))
        if submitted:
            processed.append(run.get('id'))
        else:
            processed_run = process_tabular_generated_output_run(run.get('id'), run.get('user_id'))
            if processed_run:
                processed.append(processed_run.get('id'))
            else:
                skipped.append({
                    'run_id': run.get('id'),
                    'status': status,
                    'reason': f"{candidate.get('reason')}; claim or processing did not start",
                })

    log_event(
        '[TABULAR_GENERATED_OUTPUT] Background scheduler scan result',
        {
            'scanned_count': len(scanned_candidates),
            'candidate_count': len(candidates),
            'status_counts': status_counts,
            'processed_run_ids': processed,
            'processed_count': len(processed),
            'skipped': skipped[:10],
        },
        debug_only=True,
    )
    return processed
