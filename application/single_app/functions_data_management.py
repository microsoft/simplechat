# functions_data_management.py
"""Data Management settings, schedules, and durable job records."""

import base64
import binascii
import copy
from email.utils import parsedate_to_datetime
import hashlib
import hmac
import io
import json
import logging
import os
import random
import re
import socket
import struct
import time
import tempfile
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from datetime import datetime, timedelta, timezone
from threading import Event, Lock, Thread
from urllib.parse import urlparse

from azure.core import MatchConditions
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import (
    ResourceExistsError,
    ResourceNotFoundError,
    ServiceRequestError,
    ServiceResponseError,
)
import azure.cosmos as azure_cosmos
from azure.cosmos import PartitionKey
from azure.cosmos.exceptions import CosmosHttpResponseError, CosmosResourceNotFoundError
from azure.identity import DefaultAzureCredential
from azure.search.documents import SearchClient
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import SearchField, SearchFieldDataType, SearchIndex
from azure.storage.blob import BlobBlock, BlobServiceClient, ContentSettings
from cryptography.fernet import Fernet, InvalidToken
from flask import has_request_context

import config as app_config
from config import (
    CLIENTS,
    VERSION,
    cosmos_data_management_job_items_container,
    cosmos_data_management_jobs_container,
    cosmos_settings_container,
)
from functions_appinsights import log_event
from functions_m365_data_lifecycle import (
    attribute_raw_authored_record_edit,
    is_live_m365_authorization,
    strip_m365_runtime_references,
    validate_m365_admin_record_edit,
)
from content_screening.contracts import screening_active
from content_screening.repository import preserve_screening_on_transfer
from functions_cosmos_throughput import (
    CosmosThroughputError,
    get_container_throughput,
    get_database_throughput,
    set_database_throughput,
)
from functions_data_management_migration_state import (
    MIGRATION_RESOURCE_STATUS_COMPLETED,
    MIGRATION_RESOURCE_STATUS_FAILED,
    build_transfer_metrics,
    complete_migration_resource,
    fail_migration_resource,
    initialize_migration_state,
    is_migration_resource_completed,
    start_migration_resource,
    update_migration_resource,
)
from functions_data_management_backup_state import (
    BACKUP_RESOURCE_STATUS_CANCELED,
    BACKUP_RESOURCE_STATUS_COMPLETED,
    BACKUP_RESOURCE_STATUS_FAILED,
    BACKUP_RESOURCE_STATUS_PENDING,
    build_backup_configuration_fingerprint,
    complete_backup_attempt,
    complete_backup_resource,
    fail_backup_resource,
    get_backup_resource,
    initialize_backup_state,
    is_backup_resource_completed,
    skip_backup_resource,
    start_backup_attempt,
    start_backup_resource,
    update_backup_resource,
)
from functions_data_management_restore_state import (
    RESTORE_RESOURCE_STATUS_COMPLETED,
    RESTORE_RESOURCE_STATUS_FAILED,
    build_restore_configuration_fingerprint,
    complete_restore_attempt,
    complete_restore_resource,
    fail_restore_resource,
    initialize_restore_state,
    is_restore_resource_completed,
    start_restore_attempt,
    start_restore_resource,
    update_restore_resource,
)
from functions_data_management_search_write_fence import (
    acquire_data_management_search_write_fence,
    acquire_data_management_target_migration_coordinator,
    inspect_data_management_search_write_gate,
    inspect_data_management_target_migration_coordinator,
    release_data_management_search_write_fence,
    release_data_management_target_migration_coordinator,
    renew_data_management_search_write_fence,
    renew_data_management_target_migration_coordinator,
)
from functions_workspace_archive_package import WORKSPACE_ARCHIVE_OPERATION
from functions_workspace_archive_state import UNFINISHED_STATES as ARCHIVE_UNFINISHED_STATES
from functions_migration_provenance import (
    BLOB_MIGRATION_STATUS_METADATA_KEY,
    COSMOS_MIGRATION_PROVENANCE_FIELD,
    SEARCH_MIGRATED_AT_FIELD,
    SEARCH_MIGRATION_ID_FIELD,
    SEARCH_MIGRATION_SOURCE_HASH_FIELD,
    SEARCH_MIGRATION_SOURCE_VERSION_FIELD,
    SEARCH_MIGRATION_STATUS_FIELD,
    add_cosmos_migration_provenance,
    add_search_migration_provenance,
    create_migration_provenance_context,
    get_blob_migration_provenance,
    get_cosmos_migration_provenance,
    get_search_migration_provenance,
    is_successful_migration_record,
    merge_blob_migration_metadata,
    migration_record_matches_source,
)


DATA_MANAGEMENT_SETTINGS_ID = "backup_settings"
DATA_MANAGEMENT_SETTINGS_TYPE = "data_management_settings"
DATA_MANAGEMENT_JOB_TYPE = "data_management_job"
DATA_MANAGEMENT_JOB_ITEM_TYPE = "data_management_job_item"
DATA_MANAGEMENT_MIGRATION_MANIFEST_BATCH_TYPE = "data_management_migration_manifest_batch"
DATA_MANAGEMENT_MIGRATION_REVIEW_TYPE = "data_management_migration_review"
DATA_MANAGEMENT_MIGRATION_REVIEW_TTL_SECONDS = 900
DATA_MANAGEMENT_RESTORE_REVIEW_TYPE = "data_management_restore_review"
DATA_MANAGEMENT_MIRROR_DELETION_BATCH_TYPE = "data_management_mirror_deletion_batch"
DATA_MANAGEMENT_MIGRATION_LOCK_TYPE = "data_management_migration_lock"
DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_TYPE = "data_management_backup_manifest_batch"
DATA_MANAGEMENT_BACKUP_LATEST_ITEM_STATE_TYPE = "data_management_backup_latest_item_state"
DATA_MANAGEMENT_BACKUP_LOCK_TYPE = "data_management_backup_lock"

DATA_MANAGEMENT_OPERATION_BACKUP = "backup"
DATA_MANAGEMENT_OPERATION_RESTORE = "restore"
DATA_MANAGEMENT_OPERATION_MIGRATION = "migration"
DATA_MANAGEMENT_OPERATION_DRY_RUN = "dry_run"
DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE = WORKSPACE_ARCHIVE_OPERATION
DATA_MANAGEMENT_OPERATIONS = {
    DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE,
    DATA_MANAGEMENT_OPERATION_BACKUP,
    DATA_MANAGEMENT_OPERATION_RESTORE,
    DATA_MANAGEMENT_OPERATION_MIGRATION,
    DATA_MANAGEMENT_OPERATION_DRY_RUN,
}

DATA_MANAGEMENT_BACKUP_FULL = "full"
DATA_MANAGEMENT_BACKUP_PARTIAL = "partial"
DATA_MANAGEMENT_BACKUP_TYPES = {
    DATA_MANAGEMENT_BACKUP_FULL,
    DATA_MANAGEMENT_BACKUP_PARTIAL,
}

DATA_MANAGEMENT_STATUS_QUEUED = "queued"
DATA_MANAGEMENT_STATUS_RUNNING = "running"
DATA_MANAGEMENT_STATUS_COMPLETED = "completed"
DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS = "completed_with_warnings"
DATA_MANAGEMENT_STATUS_FAILED = "failed"
DATA_MANAGEMENT_STATUS_CANCELED = "canceled"
DATA_MANAGEMENT_TERMINAL_STATUSES = {
    DATA_MANAGEMENT_STATUS_COMPLETED,
    DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
    DATA_MANAGEMENT_STATUS_FAILED,
    DATA_MANAGEMENT_STATUS_CANCELED,
}

DATA_MANAGEMENT_DEFAULT_TIME_UTC = "03:00"
DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME = "SimpleChat"
DATA_MANAGEMENT_FULL_FREQUENCIES = {
    "daily": 1,
    "weekly": 7,
    "14_days": 14,
    "30_days": 30,
}
DATA_MANAGEMENT_DEFAULT_LEASE_SECONDS = 900
DATA_MANAGEMENT_DEFAULT_STALE_SECONDS = 1200
DATA_MANAGEMENT_DEFAULT_JOB_LIMIT = 25
DATA_MANAGEMENT_HISTORY_MAX_PAGE_SIZE = 100
DATA_MANAGEMENT_HISTORY_TOKEN_TTL_SECONDS = 3600
DATA_MANAGEMENT_HISTORY_TOKEN_VERSION = 1
DATA_MANAGEMENT_HISTORY_MAX_DATE_RANGE_DAYS = 366
DATA_MANAGEMENT_HISTORY_SORT = "created_at_desc_id_desc"
DATA_MANAGEMENT_HISTORY_INDEX_MAINTENANCE_MESSAGE = (
    "Data Management history requires an updated Cosmos DB index. Run App Maintenance "
    "with Apply Cosmos indexing policies enabled, wait for indexing to finish, then refresh this page."
)
DATA_MANAGEMENT_HISTORY_UNAVAILABLE_MESSAGE = (
    "Data Management history could not be loaded. Please try again later or review application logs."
)
DATA_MANAGEMENT_HISTORY_BUSY_MESSAGE = (
    "Data Management history is temporarily busy because Cosmos DB throttled the request. "
    "Wait a moment and refresh this page."
)
DATA_MANAGEMENT_HISTORY_QUERY_MAX_ATTEMPTS = 3
DATA_MANAGEMENT_HISTORY_QUERY_MAX_RETRY_DELAY_SECONDS = 4.0
DATA_MANAGEMENT_DEFAULT_RECOVERY_JOB_LIMIT = 25
DATA_MANAGEMENT_RECOVERY_QUEUE_DELAY_SECONDS = 60
DATA_MANAGEMENT_RECOVERY_RESUBMIT_DELAY_SECONDS = 120
DATA_MANAGEMENT_MIGRATION_LOCK_PREFIX = "data_management_migration_lock"
DATA_MANAGEMENT_BACKUP_LOCK_PREFIX = "data_management_backup_lock"
DATA_MANAGEMENT_BACKUP_SOURCE_SCOPE = "simplechat-primary"
DATA_MANAGEMENT_MIGRATION_CATALOG_LIMIT = 25
DATA_MANAGEMENT_MIGRATION_CATALOG_MAX_LIMIT = 100
DATA_MANAGEMENT_MIGRATION_CATALOG_CURSOR_VERSION = 1
DATA_MANAGEMENT_MIGRATION_MAX_SELECTED_IDS = 2000
DATA_MANAGEMENT_MIGRATION_BATCH_SIZE = 500
DATA_MANAGEMENT_MIGRATION_MANIFEST_BATCH_SIZE = 100
DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE = 100
DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES = 50
DATA_MANAGEMENT_BACKUP_MAX_LOGGED_FAILURE_REASONS = 10
DATA_MANAGEMENT_BACKUP_CHECKPOINT_INTERVAL_SECONDS = 15
DATA_MANAGEMENT_BACKUP_MAX_RECENT_CHECKPOINTS = 20
DATA_MANAGEMENT_BACKUP_DEFAULT_PARALLEL_OPERATIONS = 4
DATA_MANAGEMENT_BACKUP_MAX_PARALLEL_OPERATIONS = 16
DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT = 5
DATA_MANAGEMENT_BACKUP_MAX_RETRY_COUNT = 10
DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_PARALLEL_OPERATIONS = 4
DATA_MANAGEMENT_BLOB_BACKUP_MAX_PARALLEL_OPERATIONS = 8
DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_CHUNK_SIZE_MIB = 8
DATA_MANAGEMENT_BLOB_BACKUP_MIN_CHUNK_SIZE_MIB = 1
DATA_MANAGEMENT_BLOB_BACKUP_MAX_CHUNK_SIZE_MIB = 16
DATA_MANAGEMENT_BLOB_BACKUP_CLEAN_TRANSFER_RECOVERY_COUNT = 3
DATA_MANAGEMENT_BACKUP_DEFAULT_SOURCE_RU = 10000
DATA_MANAGEMENT_BACKUP_MAX_SOURCE_RU = 10000
DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_FAIL = "fail"
DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE = "continue_without_boost"
DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICIES = {
    DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_FAIL,
    DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE,
}
DATA_MANAGEMENT_RETENTION_DEFAULT_VALUE = 30
DATA_MANAGEMENT_RETENTION_DEFAULT_UNIT = "days"
DATA_MANAGEMENT_RETENTION_MAX_DAYS = 3650
DATA_MANAGEMENT_RETENTION_UNIT_DAYS = {
    "days": 1,
    "weeks": 7,
    "months": 30,
    "years": 365,
}
DATA_MANAGEMENT_BACKUP_RETENTION_CLEANUP_LIMIT = 25
DATA_MANAGEMENT_BACKUP_RETENTION_CLEANUP_INTERVAL_SECONDS = 23 * 3600
DATA_MANAGEMENT_SEARCH_KEYSET_PAGE_SIZE = 1000
DATA_MANAGEMENT_SEARCH_SCOPE_FILTER_BATCH_SIZE = 100
DATA_MANAGEMENT_SEARCH_BACKUP_PAGE_SIZE = 1000
DATA_MANAGEMENT_SEARCH_BACKUP_CLEAN_PAGE_RECOVERY_COUNT = 3
DATA_MANAGEMENT_SEARCH_BACKUP_MAX_INDEX_CONCURRENCY = 3
DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS = 120
DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_FORMAT = "fernet-chunked-v1"
DATA_MANAGEMENT_BLOB_BACKUP_RAW_FORMAT = "raw-v1"
DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_MAGIC = b"SCBF1\n"
DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_HEADER_SIZE = 49
DATA_MANAGEMENT_BLOB_BACKUP_MAX_BLOCKS = 50000
DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS = 30
DATA_MANAGEMENT_MIGRATION_HEARTBEAT_INTERVAL_SECONDS = 2.0
DATA_MANAGEMENT_MIGRATION_HEARTBEAT_POLL_SECONDS = 1.0
DATA_MANAGEMENT_BACKUP_HEARTBEAT_INTERVAL_SECONDS = 30.0
DATA_MANAGEMENT_BACKUP_HEARTBEAT_POLL_SECONDS = 1.0
DATA_MANAGEMENT_BACKUP_MAX_RETRY_DELAY_SECONDS = 60.0
DATA_MANAGEMENT_MIGRATION_LOCK_RECOVERY_GRACE_SECONDS = 120
DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY = "new_only"
DATA_MANAGEMENT_MIGRATION_MODE_DELTA_UPSERT = "delta_upsert"
DATA_MANAGEMENT_MIGRATION_MODE_MIRROR = "mirror_with_deletions"
DATA_MANAGEMENT_MIGRATION_MODES = {
    DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    DATA_MANAGEMENT_MIGRATION_MODE_DELTA_UPSERT,
    DATA_MANAGEMENT_MIGRATION_MODE_MIRROR,
}
DATA_MANAGEMENT_MIRROR_CONFIRMATION = "MAKE DESTINATION MATCH SOURCE"
DATA_MANAGEMENT_RESTORE_POLICY_CREATE_ONLY = "create_only"
DATA_MANAGEMENT_RESTORE_POLICY_OVERWRITE = "overwrite_existing"
DATA_MANAGEMENT_RESTORE_POLICIES = {
    DATA_MANAGEMENT_RESTORE_POLICY_CREATE_ONLY,
    DATA_MANAGEMENT_RESTORE_POLICY_OVERWRITE,
}
DATA_MANAGEMENT_RESTORE_OVERWRITE_CONFIRMATION = "RESTORE WITH OVERWRITE"
DATA_MANAGEMENT_RESTORE_REVIEW_TTL_SECONDS = 900
DATA_MANAGEMENT_RESTORE_MAX_MANIFEST_ENTRIES = 100000
DATA_MANAGEMENT_RESTORE_BATCH_SIZE = 100
DATA_MANAGEMENT_SEARCH_WRITE_FREEZE_CONFIRMATION_ERROR = (
    "Confirm that external destination AI Search writers are frozen before migrating AI Search documents."
)
DATA_MANAGEMENT_MIGRATION_DEFAULT_PARALLEL_OPERATIONS = 8
DATA_MANAGEMENT_MIGRATION_MAX_PARALLEL_OPERATIONS = 32
DATA_MANAGEMENT_MIGRATION_DEFAULT_RETRY_COUNT = 5
DATA_MANAGEMENT_MIGRATION_MAX_RETRY_COUNT = 10
DATA_MANAGEMENT_MIGRATION_DEFAULT_SKIP_WITHIN_HOURS = 0
DATA_MANAGEMENT_MIGRATION_MAX_SKIP_WITHIN_HOURS = 8760
DATA_MANAGEMENT_MIGRATION_DEFAULT_DESTINATION_RU = 10000
DATA_MANAGEMENT_MIGRATION_MAX_DESTINATION_RU = 10000
DATA_MANAGEMENT_KEY_VAULT_SCOPE_VALUE = "data-management"
DATA_MANAGEMENT_ENCRYPTION_SECRET_NAME = "backup-encryption-key"
DATA_MANAGEMENT_REDACTED_VALUE = "***REDACTED***"
DATA_MANAGEMENT_OPERATIONAL_WARNING = (
    "We suggest not running backups, restores, or migrations during your operational business hours. "
    "These jobs run inside the App Service environment and can affect application performance."
)
DATA_MANAGEMENT_TARGET_MIGRATION_COORDINATOR_RUNTIME = {}
DATA_MANAGEMENT_TARGET_MIGRATION_COORDINATOR_RUNTIME_LOCK = Lock()

DATA_MANAGEMENT_DEFAULT_SETTINGS = {
    "enabled": False,
    "backup_storage_authentication_type": "managed_identity",
    "backup_storage_connection_string": "",
    "backup_storage_blob_endpoint": "",
    "backup_storage_container_name": "simplechat-backups",
    "backup_storage_path_prefix": "simplechat-backups",
    "target_cosmos_authentication_type": "managed_identity",
    "target_cosmos_endpoint": "",
    "target_cosmos_key": "",
    "target_cosmos_database_name": DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME,
    "target_cosmos_subscription_id": "",
    "target_cosmos_resource_group": "",
    "target_ai_search_authentication_type": "managed_identity",
    "target_ai_search_endpoint": "",
    "target_ai_search_key": "",
    "target_enhanced_citations_storage_authentication_type": "managed_identity",
    "target_enhanced_citations_storage_connection_string": "",
    "target_enhanced_citations_storage_blob_endpoint": "",
    "encryption_enabled": True,
    "encryption_key_reference": "",
    "encryption_key_storage": "not_configured",
    "full_backup_frequency": "weekly",
    "scheduled_time_utc": DATA_MANAGEMENT_DEFAULT_TIME_UTC,
    "partial_backups_enabled": True,
    "retention_value": DATA_MANAGEMENT_RETENTION_DEFAULT_VALUE,
    "retention_unit": DATA_MANAGEMENT_RETENTION_DEFAULT_UNIT,
    "retention_days": DATA_MANAGEMENT_RETENTION_DEFAULT_VALUE,
    "retention_keep_latest_full": True,
    "backup_retention_cleanup_last_run_at": None,
    "include_cosmos": True,
    "include_ai_search": True,
    "include_source_blobs": True,
    "low_impact_mode": True,
    "max_parallel_operations": 1,
    "backup_max_parallel_operations": DATA_MANAGEMENT_BACKUP_DEFAULT_PARALLEL_OPERATIONS,
    "backup_retry_count": DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT,
    "backup_blob_max_parallel_operations": DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_PARALLEL_OPERATIONS,
    "backup_blob_chunk_size_mib": DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_CHUNK_SIZE_MIB,
    "backup_blob_retry_count": DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT,
    "backup_temporary_source_ru_enabled": False,
    "backup_temporary_source_ru": DATA_MANAGEMENT_BACKUP_DEFAULT_SOURCE_RU,
    "backup_capacity_failure_policy": DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE,
    "migration_max_parallel_operations": DATA_MANAGEMENT_MIGRATION_DEFAULT_PARALLEL_OPERATIONS,
    "migration_retry_count": DATA_MANAGEMENT_MIGRATION_DEFAULT_RETRY_COUNT,
    "migration_skip_recent_within_hours": DATA_MANAGEMENT_MIGRATION_DEFAULT_SKIP_WITHIN_HOURS,
    "migration_temporary_destination_ru_enabled": False,
    "migration_temporary_destination_ru": DATA_MANAGEMENT_MIGRATION_DEFAULT_DESTINATION_RU,
    "next_full_backup_run_at": None,
    "next_partial_backup_run_at": None,
    "last_full_backup_completed_at": None,
    "last_partial_backup_completed_at": None,
    "last_settings_update_at": None,
}


class DataManagementSettingsValidationError(ValueError):
    """Raised when Data Management settings fail admin-safe validation."""


class DataManagementArchivingGroupsError(DataManagementSettingsValidationError):
    """Raised when a restore or migration has to stop because of the archiving of groups."""


class DataManagementGroupBeingArchivedError(DataManagementArchivingGroupsError):
    """Raised when a restore or migration would write into a group that is being archived."""


class DataManagementArchivingGroupsUnknownError(DataManagementArchivingGroupsError):
    """Raised when it can't be read whether a group is being archived."""


class DataManagementCosmosEditorError(ValueError):
    """Raised when Cosmos editor input is unsafe or incomplete."""


class DataManagementHistoryPaginationError(ValueError):
    """Raised when Data Management history pagination input is invalid."""


class DataManagementHistoryUnavailableError(RuntimeError):
    """Raised when the Data Management history store cannot serve a safe page."""

    def __init__(
        self,
        safe_message=DATA_MANAGEMENT_HISTORY_UNAVAILABLE_MESSAGE,
        reason="history_provider_unavailable",
        status_code=503,
        maintenance_required=False,
        provider_status_code=None,
        provider_message="",
        retryable=False,
    ):
        super().__init__(safe_message)
        self.safe_message = safe_message
        self.reason = reason
        self.status_code = status_code
        self.maintenance_required = bool(maintenance_required)
        # Provider detail is for operator logs only and never reaches the browser.
        self.provider_status_code = provider_status_code
        self.provider_message = provider_message
        self.retryable = bool(retryable)


class DataManagementMigrationLeaseLostError(RuntimeError):
    """Raised when a stale migration worker no longer owns its job lease."""


class DataManagementMigrationCanceledError(RuntimeError):
    """Raised when an administrator requests cooperative migration cancellation."""


class DataManagementBackupLeaseLostError(RuntimeError):
    """Raised when a stale backup worker no longer owns its job lease."""


class DataManagementBackupCanceledError(RuntimeError):
    """Raised when an administrator requests cooperative backup cancellation."""


class DataManagementBackupOverlapError(RuntimeError):
    """Raised when another backup owns the same source scope."""


class DataManagementRestoreLeaseLostError(RuntimeError):
    """Raised when a stale restore worker no longer owns its job lease."""


class DataManagementArchiveLeaseLostError(RuntimeError):
    """Raised when another worker has taken over a workspace archive."""


class DataManagementArchiveCanceledError(RuntimeError):
    """Raised when a workspace archive stops because an administrator canceled it."""


class DataManagementRestoreCanceledError(RuntimeError):
    """Raised when an administrator requests cooperative restore cancellation."""

DATA_MANAGEMENT_FRONTEND_SECRET_FIELDS = {
    "backup_storage_connection_string",
    "encryption_key_reference",
    "target_ai_search_key",
    "target_cosmos_key",
    "target_enhanced_citations_storage_connection_string",
}

DATA_MANAGEMENT_MIGRATION_TARGET_TYPES = {"users", "groups", "public_workspaces"}
DATA_MANAGEMENT_MIGRATION_TARGET_TYPE_ORDER = ("users", "groups", "public_workspaces")

DATA_MANAGEMENT_MIGRATION_COSMOS_CONTAINERS = {
    "users": [
        {"name": "user_settings", "container_attr": "cosmos_user_settings_container", "container_name_attr": "cosmos_user_settings_container_name", "partition_key_path": "/id", "id_field": "id"},
        {"name": "personal_documents", "container_attr": "cosmos_user_documents_container", "container_name_attr": "cosmos_user_documents_container_name", "partition_key_path": "/id", "filter_field": "user_id", "documents": True},
        {"name": "personal_workspace_identities", "container_attr": "cosmos_personal_workspace_identities_container", "container_name_attr": "cosmos_personal_workspace_identities_container_name", "partition_key_path": "/user_id", "filter_field": "user_id"},
        {"name": "personal_agents", "container_attr": "cosmos_personal_agents_container", "container_name_attr": "cosmos_personal_agents_container_name", "partition_key_path": "/user_id", "filter_field": "user_id"},
        {"name": "personal_actions", "container_attr": "cosmos_personal_actions_container", "container_name_attr": "cosmos_personal_actions_container_name", "partition_key_path": "/user_id", "filter_field": "user_id"},
        {"name": "personal_prompts", "container_attr": "cosmos_user_prompts_container", "container_name_attr": "cosmos_user_prompts_container_name", "partition_key_path": "/id", "filter_field": "user_id"},
        {"name": "personal_content_screening", "container_attr": "cosmos_content_screening_container", "container_name_attr": "cosmos_content_screening_container_name", "partition_key_path": "/partition_key", "screening_scope_type": "personal", "documents": True},
    ],
    "groups": [
        {"name": "groups", "container_attr": "cosmos_groups_container", "container_name_attr": "cosmos_groups_container_name", "partition_key_path": "/id", "id_field": "id"},
        {"name": "group_documents", "container_attr": "cosmos_group_documents_container", "container_name_attr": "cosmos_group_documents_container_name", "partition_key_path": "/id", "filter_field": "group_id", "documents": True},
        {"name": "group_workspace_identities", "container_attr": "cosmos_group_workspace_identities_container", "container_name_attr": "cosmos_group_workspace_identities_container_name", "partition_key_path": "/group_id", "filter_field": "group_id"},
        {"name": "group_agents", "container_attr": "cosmos_group_agents_container", "container_name_attr": "cosmos_group_agents_container_name", "partition_key_path": "/group_id", "filter_field": "group_id"},
        {"name": "group_actions", "container_attr": "cosmos_group_actions_container", "container_name_attr": "cosmos_group_actions_container_name", "partition_key_path": "/group_id", "filter_field": "group_id"},
        {"name": "group_prompts", "container_attr": "cosmos_group_prompts_container", "container_name_attr": "cosmos_group_prompts_container_name", "partition_key_path": "/id", "filter_field": "group_id"},
        {"name": "group_content_screening", "container_attr": "cosmos_content_screening_container", "container_name_attr": "cosmos_content_screening_container_name", "partition_key_path": "/partition_key", "screening_scope_type": "group", "documents": True},
    ],
    "public_workspaces": [
        {"name": "public_workspaces", "container_attr": "cosmos_public_workspaces_container", "container_name_attr": "cosmos_public_workspaces_container_name", "partition_key_path": "/id", "id_field": "id"},
        {"name": "public_documents", "container_attr": "cosmos_public_documents_container", "container_name_attr": "cosmos_public_documents_container_name", "partition_key_path": "/id", "filter_field": "public_workspace_id", "documents": True},
        {"name": "public_workspace_identities", "container_attr": "cosmos_public_workspace_identities_container", "container_name_attr": "cosmos_public_workspace_identities_container_name", "partition_key_path": "/public_workspace_id", "filter_field": "public_workspace_id"},
        {"name": "public_prompts", "container_attr": "cosmos_public_prompts_container", "container_name_attr": "cosmos_public_prompts_container_name", "partition_key_path": "/id", "filter_fields": ["public_id", "public_workspace_id"]},
        {"name": "public_content_screening", "container_attr": "cosmos_content_screening_container", "container_name_attr": "cosmos_content_screening_container_name", "partition_key_path": "/partition_key", "screening_scope_type": "public", "documents": True},
    ],
}

DATA_MANAGEMENT_COSMOS_ARTIFACTS = [
    {"name": "settings", "container_attr": "cosmos_settings_container", "container_name_attr": "cosmos_settings_container_name", "partition_key_path": "/id", "category": "settings"},
    {"name": "groups", "container_attr": "cosmos_groups_container", "container_name_attr": "cosmos_groups_container_name", "partition_key_path": "/id", "category": "workspaces"},
    {"name": "public_workspaces", "container_attr": "cosmos_public_workspaces_container", "container_name_attr": "cosmos_public_workspaces_container_name", "partition_key_path": "/id", "category": "workspaces"},
    {"name": "personal_conversations", "container_attr": "cosmos_conversations_container", "container_name_attr": "cosmos_conversations_container_name", "partition_key_path": "/id", "category": "conversations"},
    {"name": "personal_messages", "container_attr": "cosmos_messages_container", "container_name_attr": "cosmos_messages_container_name", "partition_key_path": "/conversation_id", "category": "conversations"},
    {"name": "group_conversations", "container_attr": "cosmos_group_conversations_container", "container_name_attr": "cosmos_group_conversations_container_name", "partition_key_path": "/id", "category": "conversations"},
    {"name": "group_messages", "container_attr": "cosmos_group_messages_container", "container_name_attr": "cosmos_group_messages_container_name", "partition_key_path": "/conversation_id", "category": "conversations"},
    {"name": "collaboration_conversations", "container_attr": "cosmos_collaboration_conversations_container", "container_name_attr": "cosmos_collaboration_conversations_container_name", "partition_key_path": "/id", "category": "conversations"},
    {"name": "collaboration_messages", "container_attr": "cosmos_collaboration_messages_container", "container_name_attr": "cosmos_collaboration_messages_container_name", "partition_key_path": "/conversation_id", "category": "conversations"},
    {"name": "personal_documents", "container_attr": "cosmos_user_documents_container", "container_name_attr": "cosmos_user_documents_container_name", "partition_key_path": "/user_id", "category": "documents"},
    {"name": "group_documents", "container_attr": "cosmos_group_documents_container", "container_name_attr": "cosmos_group_documents_container_name", "partition_key_path": "/group_id", "category": "documents"},
    {"name": "public_documents", "container_attr": "cosmos_public_documents_container", "container_name_attr": "cosmos_public_documents_container_name", "partition_key_path": "/public_workspace_id", "category": "documents"},
    {"name": "content_screening", "container_attr": "cosmos_content_screening_container", "container_name_attr": "cosmos_content_screening_container_name", "partition_key_path": "/partition_key", "category": "documents"},
    {"name": "personal_agents", "container_attr": "cosmos_personal_agents_container", "container_name_attr": "cosmos_personal_agents_container_name", "partition_key_path": "/user_id", "category": "agents"},
    {"name": "personal_actions", "container_attr": "cosmos_personal_actions_container", "container_name_attr": "cosmos_personal_actions_container_name", "partition_key_path": "/user_id", "category": "actions"},
    {"name": "group_agents", "container_attr": "cosmos_group_agents_container", "container_name_attr": "cosmos_group_agents_container_name", "partition_key_path": "/group_id", "category": "agents"},
    {"name": "group_actions", "container_attr": "cosmos_group_actions_container", "container_name_attr": "cosmos_group_actions_container_name", "partition_key_path": "/group_id", "category": "actions"},
    {"name": "global_agents", "container_attr": "cosmos_global_agents_container", "container_name_attr": "cosmos_global_agents_container_name", "partition_key_path": "/id", "category": "agents"},
    {"name": "global_actions", "container_attr": "cosmos_global_actions_container", "container_name_attr": "cosmos_global_actions_container_name", "partition_key_path": "/id", "category": "actions"},
    {"name": "agent_templates", "container_attr": "cosmos_agent_templates_container", "container_name_attr": "cosmos_agent_templates_container_name", "partition_key_path": "/id", "category": "agents"},
    {"name": "personal_prompts", "container_attr": "cosmos_user_prompts_container", "container_name_attr": "cosmos_user_prompts_container_name", "partition_key_path": "/user_id", "category": "prompts"},
    {"name": "group_prompts", "container_attr": "cosmos_group_prompts_container", "container_name_attr": "cosmos_group_prompts_container_name", "partition_key_path": "/group_id", "category": "prompts"},
    {"name": "public_prompts", "container_attr": "cosmos_public_prompts_container", "container_name_attr": "cosmos_public_prompts_container_name", "partition_key_path": "/public_workspace_id", "category": "prompts"},
    {"name": "personal_workspace_identities", "container_attr": "cosmos_personal_workspace_identities_container", "container_name_attr": "cosmos_personal_workspace_identities_container_name", "partition_key_path": "/user_id", "category": "identities"},
    {"name": "group_workspace_identities", "container_attr": "cosmos_group_workspace_identities_container", "container_name_attr": "cosmos_group_workspace_identities_container_name", "partition_key_path": "/group_id", "category": "identities"},
    {"name": "public_workspace_identities", "container_attr": "cosmos_public_workspace_identities_container", "container_name_attr": "cosmos_public_workspace_identities_container_name", "partition_key_path": "/public_workspace_id", "category": "identities"},
    {"name": "global_workspace_identities", "container_attr": "cosmos_global_workspace_identities_container", "container_name_attr": "cosmos_global_workspace_identities_container_name", "partition_key_path": "/id", "category": "identities"},
]

SCREENING_CONTAINER_ATTR = "cosmos_content_screening_container"


def _without_withheld_screening(definitions):
    """Content Screening is withheld: its container is neither created nor read,
    so backup, restore and migration leave it out while ``screening_active()`` is False."""
    if screening_active():
        return list(definitions)
    return [definition for definition in definitions if definition["container_attr"] != SCREENING_CONTAINER_ATTR]


def data_management_cosmos_artifacts():
    return _without_withheld_screening(DATA_MANAGEMENT_COSMOS_ARTIFACTS)


def data_management_migration_cosmos_containers(target_type):
    return _without_withheld_screening(DATA_MANAGEMENT_MIGRATION_COSMOS_CONTAINERS.get(target_type, []))


DATA_MANAGEMENT_COSMOS_EDITOR_EMPTY_QUERY = "SELECT * FROM c"
DATA_MANAGEMENT_COSMOS_EDITOR_EMPTY_QUERY_LIMIT = 100
DATA_MANAGEMENT_COSMOS_EDITOR_MAX_PAGE_SIZE = 100
DATA_MANAGEMENT_COSMOS_EDITOR_MAX_QUERY_LENGTH = 4000
DATA_MANAGEMENT_COSMOS_EDITOR_CONFIRMATION_PHRASE = "I understand this can damage system data"
DATA_MANAGEMENT_COSMOS_EDITOR_CONTAINER_DEFINITIONS = [
    ("conversations", "cosmos_conversations_container", "cosmos_conversations_container_name", "/id", "conversations"),
    ("messages", "cosmos_messages_container", "cosmos_messages_container_name", "/conversation_id", "conversations"),
    ("tabular_export_runs", "cosmos_tabular_export_runs_container", "cosmos_tabular_export_runs_container_name", "/user_id", "exports"),
    ("data_management_jobs", "cosmos_data_management_jobs_container", "cosmos_data_management_jobs_container_name", "/id", "data_management"),
    ("data_management_job_items", "cosmos_data_management_job_items_container", "cosmos_data_management_job_items_container_name", "/job_id", "data_management"),
    ("personal_workflows", "cosmos_personal_workflows_container", "cosmos_personal_workflows_container_name", "/user_id", "workflows"),
    ("personal_workflow_runs", "cosmos_personal_workflow_runs_container", "cosmos_personal_workflow_runs_container_name", "/user_id", "workflows"),
    ("personal_workflow_run_items", "cosmos_personal_workflow_run_items_container", "cosmos_personal_workflow_run_items_container_name", "/run_id", "workflows"),
    ("group_workflows", "cosmos_group_workflows_container", "cosmos_group_workflows_container_name", "/group_id", "workflows"),
    ("group_workflow_runs", "cosmos_group_workflow_runs_container", "cosmos_group_workflow_runs_container_name", "/group_id", "workflows"),
    ("group_workflow_run_items", "cosmos_group_workflow_run_items_container", "cosmos_group_workflow_run_items_container_name", "/run_id", "workflows"),
    ("group_conversations", "cosmos_group_conversations_container", "cosmos_group_conversations_container_name", "/id", "conversations"),
    ("group_messages", "cosmos_group_messages_container", "cosmos_group_messages_container_name", "/conversation_id", "conversations"),
    ("collaboration_conversations", "cosmos_collaboration_conversations_container", "cosmos_collaboration_conversations_container_name", "/id", "collaboration"),
    ("collaboration_messages", "cosmos_collaboration_messages_container", "cosmos_collaboration_messages_container_name", "/conversation_id", "collaboration"),
    ("collaboration_user_state", "cosmos_collaboration_user_state_container", "cosmos_collaboration_user_state_container_name", "/user_id", "collaboration"),
    ("settings", "cosmos_settings_container", "cosmos_settings_container_name", "/id", "settings"),
    ("custom_pages", "cosmos_custom_pages_container", "cosmos_custom_pages_container_name", "/id", "settings"),
    ("groups", "cosmos_groups_container", "cosmos_groups_container_name", "/id", "workspaces"),
    ("public_workspaces", "cosmos_public_workspaces_container", "cosmos_public_workspaces_container_name", "/id", "workspaces"),
    ("documents", "cosmos_user_documents_container", "cosmos_user_documents_container_name", "/id", "documents"),
    ("group_documents", "cosmos_group_documents_container", "cosmos_group_documents_container_name", "/id", "documents"),
    ("public_documents", "cosmos_public_documents_container", "cosmos_public_documents_container_name", "/id", "documents"),
    ("document_access_index", "cosmos_document_access_index_container", "cosmos_document_access_index_container_name", "/scope_key", "documents"),
    ("workspace_conversation_usage", "cosmos_workspace_conversation_usage_container", "cosmos_workspace_conversation_usage_container_name", "/scope_key", "conversations"),
    ("workspace_agreements", "cosmos_workspace_agreements_container", "cosmos_workspace_agreements_container_name", "/group_id", "workspaces"),
    ("conversation_access_grants", "cosmos_conversation_access_grants_container", "cosmos_conversation_access_grants_container_name", "/scope_key", "conversations"),
    ("group_follow_ups", "cosmos_group_follow_ups_container", "cosmos_group_follow_ups_container_name", "/group_id", "workspaces"),
    ("group_monitoring_records", "cosmos_group_monitoring_records_container", "cosmos_group_monitoring_records_container_name", "/group_id", "workspaces"),
    ("case_conversation_records", "cosmos_case_conversation_records_container", "cosmos_case_conversation_records_container_name", "/record_key", "conversations"),
    ("own_conversation_search", "cosmos_own_conversation_search_container", "cosmos_own_conversation_search_container_name", "/id", "conversations"),
    ("personal_file_sync_sources", "cosmos_personal_file_sync_sources_container", "cosmos_personal_file_sync_sources_container_name", "/user_id", "file_sync"),
    ("group_file_sync_sources", "cosmos_group_file_sync_sources_container", "cosmos_group_file_sync_sources_container_name", "/group_id", "file_sync"),
    ("public_file_sync_sources", "cosmos_public_file_sync_sources_container", "cosmos_public_file_sync_sources_container_name", "/public_workspace_id", "file_sync"),
    ("personal_workspace_identities", "cosmos_personal_workspace_identities_container", "cosmos_personal_workspace_identities_container_name", "/user_id", "identities"),
    ("group_workspace_identities", "cosmos_group_workspace_identities_container", "cosmos_group_workspace_identities_container_name", "/group_id", "identities"),
    ("public_workspace_identities", "cosmos_public_workspace_identities_container", "cosmos_public_workspace_identities_container_name", "/public_workspace_id", "identities"),
    ("global_workspace_identities", "cosmos_global_workspace_identities_container", "cosmos_global_workspace_identities_container_name", "/global_id", "identities"),
    ("personal_file_sync_items", "cosmos_personal_file_sync_items_container", "cosmos_personal_file_sync_items_container_name", "/source_id", "file_sync"),
    ("group_file_sync_items", "cosmos_group_file_sync_items_container", "cosmos_group_file_sync_items_container_name", "/source_id", "file_sync"),
    ("public_file_sync_items", "cosmos_public_file_sync_items_container", "cosmos_public_file_sync_items_container_name", "/source_id", "file_sync"),
    ("personal_file_sync_runs", "cosmos_personal_file_sync_runs_container", "cosmos_personal_file_sync_runs_container_name", "/source_id", "file_sync"),
    ("group_file_sync_runs", "cosmos_group_file_sync_runs_container", "cosmos_group_file_sync_runs_container_name", "/source_id", "file_sync"),
    ("public_file_sync_runs", "cosmos_public_file_sync_runs_container", "cosmos_public_file_sync_runs_container_name", "/source_id", "file_sync"),
    ("user_settings", "cosmos_user_settings_container", "cosmos_user_settings_container_name", "/id", "settings"),
    ("safety", "cosmos_safety_container", "cosmos_safety_container_name", "/id", "safety"),
    ("feedback", "cosmos_feedback_container", "cosmos_feedback_container_name", "/id", "feedback"),
    ("archived_conversations", "cosmos_archived_conversations_container", "cosmos_archived_conversations_container_name", "/id", "archive"),
    ("archived_messages", "cosmos_archived_messages_container", "cosmos_archived_messages_container_name", "/conversation_id", "archive"),
    ("prompts", "cosmos_user_prompts_container", "cosmos_user_prompts_container_name", "/id", "prompts"),
    ("group_prompts", "cosmos_group_prompts_container", "cosmos_group_prompts_container_name", "/id", "prompts"),
    ("public_prompts", "cosmos_public_prompts_container", "cosmos_public_prompts_container_name", "/id", "prompts"),
    ("file_processing", "cosmos_file_processing_container", "cosmos_file_processing_container_name", "/document_id", "documents"),
    ("personal_agents", "cosmos_personal_agents_container", "cosmos_personal_agents_container_name", "/user_id", "agents"),
    ("personal_actions", "cosmos_personal_actions_container", "cosmos_personal_actions_container_name", "/user_id", "actions"),
    ("group_agents", "cosmos_group_agents_container", "cosmos_group_agents_container_name", "/group_id", "agents"),
    ("group_actions", "cosmos_group_actions_container", "cosmos_group_actions_container_name", "/group_id", "actions"),
    ("global_agents", "cosmos_global_agents_container", "cosmos_global_agents_container_name", "/id", "agents"),
    ("global_actions", "cosmos_global_actions_container", "cosmos_global_actions_container_name", "/id", "actions"),
    ("governance_policies", "cosmos_governance_policies_container", "cosmos_governance_policies_container_name", "/id", "governance"),
    ("governance_item_policies", "cosmos_governance_item_policies_container", "cosmos_governance_item_policies_container_name", "/id", "governance"),
    ("agent_templates", "cosmos_agent_templates_container", "cosmos_agent_templates_container_name", "/id", "agents"),
    ("agent_facts", "cosmos_agent_facts_container", "cosmos_agent_facts_container_name", "/scope_id", "agents"),
    ("search_cache", "cosmos_search_cache_container", "cosmos_search_cache_container_name", "/user_id", "cache"),
    ("activity_logs", "cosmos_activity_logs_container", "cosmos_activity_logs_container_name", "/user_id", "activity"),
    ("notifications", "cosmos_notifications_container", "cosmos_notifications_container_name", "/user_id", "notifications"),
    ("approvals", "cosmos_approvals_container", "cosmos_approvals_container_name", "/group_id", "approvals"),
    ("msgraph_pending_actions", "cosmos_msgraph_pending_actions_container", "cosmos_msgraph_pending_actions_container_name", "/user_id", "actions"),
    ("thoughts", "cosmos_thoughts_container", "cosmos_thoughts_container_name", "/user_id", "thoughts"),
    ("archive_thoughts", "cosmos_archived_thoughts_container", "cosmos_archived_thoughts_container_name", "/user_id", "archive"),
]

DATA_MANAGEMENT_SEARCH_ARTIFACTS = [
    {"name": "personal_ai_search", "client_key": "search_client_user", "index_name": "simplechat-user-index", "schema_file": "ai_search-index-user.json"},
    {"name": "group_ai_search", "client_key": "search_client_group", "index_name": "simplechat-group-index", "schema_file": "ai_search-index-group.json"},
    {"name": "public_ai_search", "client_key": "search_client_public", "index_name": "simplechat-public-index", "schema_file": "ai_search-index-public.json"},
]


def _now_utc():
    return datetime.now(timezone.utc)


def _now_iso():
    return _now_utc().isoformat()


def _parse_iso_datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _safe_bool(value, default=False):
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
        return default
    if value is None:
        return default
    return bool(value)


def _safe_int(value, default=0, minimum=None, maximum=None):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def _safe_text(value, default=""):
    if value is None:
        return default
    return str(value).strip()


def _get_application_settings_for_data_management():
    try:
        from functions_settings import get_settings

        return get_settings() or {}
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Application settings could not be loaded for Data Management validation.",
            {"error": str(exc)},
            level=logging.WARNING,
        )
        return {}


def _get_data_management_feature_context(application_settings=None):
    settings = application_settings if isinstance(application_settings, dict) else _get_application_settings_for_data_management()
    key_vault_enabled = _safe_bool(settings.get("enable_key_vault_secret_storage"), False)
    key_vault_name = _safe_text(settings.get("key_vault_name"))
    return {
        "enhanced_citations_enabled": _safe_bool(settings.get("enable_enhanced_citations"), False),
        "key_vault_secret_storage_enabled": key_vault_enabled,
        "key_vault_name_configured": bool(key_vault_name),
    }


def _normalize_storage_endpoint(endpoint):
    normalized = _safe_text(endpoint).rstrip("/").lower()
    if normalized.startswith("https://") or normalized.startswith("http://"):
        return normalized
    return normalized


def _derive_storage_blob_endpoint_from_connection_string(connection_string):
    if not _safe_text(connection_string):
        return ""
    try:
        from functions_blob_storage_operations import derive_blob_endpoint_from_connection_string

        return _normalize_storage_endpoint(derive_blob_endpoint_from_connection_string(connection_string))
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Could not derive a Blob endpoint from a storage connection string.",
            {"error": str(exc)},
            level=logging.WARNING,
        )
        return ""


def _storage_endpoint_candidates(connection_string="", blob_endpoint=""):
    candidates = set()
    normalized_endpoint = _normalize_storage_endpoint(blob_endpoint)
    if normalized_endpoint:
        candidates.add(normalized_endpoint)
    derived_endpoint = _derive_storage_blob_endpoint_from_connection_string(connection_string)
    if derived_endpoint:
        candidates.add(derived_endpoint)
    return candidates


def validate_data_management_storage_is_dedicated(settings, application_settings=None):
    app_settings = application_settings if isinstance(application_settings, dict) else _get_application_settings_for_data_management()
    if not _safe_bool(app_settings.get("enable_enhanced_citations"), False):
        return

    backup_connection_string = _safe_text((settings or {}).get("backup_storage_connection_string"))
    backup_blob_endpoint = _safe_text((settings or {}).get("backup_storage_blob_endpoint"))
    enhanced_connection_string = _safe_text(app_settings.get("office_docs_storage_account_url"))
    enhanced_blob_endpoint = _safe_text(app_settings.get("office_docs_storage_account_blob_endpoint"))

    if backup_connection_string and enhanced_connection_string and backup_connection_string == enhanced_connection_string:
        raise DataManagementSettingsValidationError(
            "Backup storage must use a dedicated Azure Storage account. It cannot use the same connection string configured for Enhanced Citations."
        )

    backup_endpoints = _storage_endpoint_candidates(backup_connection_string, backup_blob_endpoint)
    enhanced_endpoints = _storage_endpoint_candidates(enhanced_connection_string, enhanced_blob_endpoint)
    if backup_endpoints and enhanced_endpoints and backup_endpoints.intersection(enhanced_endpoints):
        raise DataManagementSettingsValidationError(
            "Backup storage must use a dedicated Azure Storage account. It cannot use the same Blob endpoint configured for Enhanced Citations."
        )


def normalize_data_management_time(value):
    normalized = _safe_text(value, DATA_MANAGEMENT_DEFAULT_TIME_UTC)
    parts = normalized.split(":")
    if len(parts) != 2:
        return DATA_MANAGEMENT_DEFAULT_TIME_UTC
    hour = _safe_int(parts[0], default=-1)
    minute = _safe_int(parts[1], default=-1)
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return DATA_MANAGEMENT_DEFAULT_TIME_UTC
    return f"{hour:02d}:{minute:02d}"


def _candidate_run_for_date(date_value, schedule_time):
    hour, minute = [int(part) for part in schedule_time.split(":")]
    return datetime(
        date_value.year,
        date_value.month,
        date_value.day,
        hour,
        minute,
        tzinfo=timezone.utc,
    )


def calculate_next_data_management_run(settings, backup_type=DATA_MANAGEMENT_BACKUP_FULL, current_time=None):
    current_time = current_time or _now_utc()
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    current_time = current_time.astimezone(timezone.utc)

    schedule_time = normalize_data_management_time((settings or {}).get("scheduled_time_utc"))
    candidate = _candidate_run_for_date(current_time.date(), schedule_time)
    if candidate <= current_time:
        candidate += timedelta(days=1)

    if backup_type == DATA_MANAGEMENT_BACKUP_PARTIAL:
        return candidate

    frequency = (settings or {}).get("full_backup_frequency")
    if frequency not in DATA_MANAGEMENT_FULL_FREQUENCIES:
        frequency = DATA_MANAGEMENT_DEFAULT_SETTINGS["full_backup_frequency"]
    interval_days = DATA_MANAGEMENT_FULL_FREQUENCIES[frequency]
    last_completed = _parse_iso_datetime((settings or {}).get("last_full_backup_completed_at"))
    if not last_completed:
        return candidate

    earliest = last_completed + timedelta(days=interval_days)
    scheduled_earliest = _candidate_run_for_date(earliest.date(), schedule_time)
    if scheduled_earliest < earliest:
        scheduled_earliest += timedelta(days=1)
    while scheduled_earliest <= current_time:
        scheduled_earliest += timedelta(days=interval_days)
    return scheduled_earliest


def _max_retention_value_for_unit(retention_unit):
    unit_days = DATA_MANAGEMENT_RETENTION_UNIT_DAYS.get(
        retention_unit,
        DATA_MANAGEMENT_RETENTION_UNIT_DAYS[DATA_MANAGEMENT_RETENTION_DEFAULT_UNIT],
    )
    return max(1, DATA_MANAGEMENT_RETENTION_MAX_DAYS // unit_days)


def _normalize_data_management_retention_settings(source, payload=None, existing_settings=None):
    """Normalize retention value/unit while preserving legacy retention_days callers."""
    payload_has_period = isinstance(payload, dict) and (
        "retention_value" in payload or "retention_unit" in payload
    )
    payload_has_legacy_days = isinstance(payload, dict) and (
        "retention_days" in payload and not payload_has_period
    )
    existing_has_period = isinstance(existing_settings, dict) and (
        "retention_value" in existing_settings or "retention_unit" in existing_settings
    )
    use_period_fields = payload_has_period or (existing_has_period and not payload_has_legacy_days)

    if use_period_fields:
        retention_unit = _safe_text(
            source.get("retention_unit"),
            DATA_MANAGEMENT_RETENTION_DEFAULT_UNIT,
        ).lower()
        if retention_unit not in DATA_MANAGEMENT_RETENTION_UNIT_DAYS:
            retention_unit = DATA_MANAGEMENT_RETENTION_DEFAULT_UNIT
        retention_value = _safe_int(
            source.get("retention_value"),
            default=DATA_MANAGEMENT_RETENTION_DEFAULT_VALUE,
            minimum=1,
            maximum=_max_retention_value_for_unit(retention_unit),
        )
        source["retention_unit"] = retention_unit
        source["retention_value"] = retention_value
        source["retention_days"] = retention_value * DATA_MANAGEMENT_RETENTION_UNIT_DAYS[retention_unit]
    else:
        retention_days = _safe_int(
            source.get("retention_days"),
            default=DATA_MANAGEMENT_RETENTION_DEFAULT_VALUE,
            minimum=1,
            maximum=DATA_MANAGEMENT_RETENTION_MAX_DAYS,
        )
        source["retention_unit"] = DATA_MANAGEMENT_RETENTION_DEFAULT_UNIT
        source["retention_value"] = retention_days
        source["retention_days"] = retention_days

    source["retention_keep_latest_full"] = _safe_bool(
        source.get("retention_keep_latest_full"),
        True,
    )
    parsed_cleanup_run = _parse_iso_datetime(source.get("backup_retention_cleanup_last_run_at"))
    source["backup_retention_cleanup_last_run_at"] = (
        parsed_cleanup_run.isoformat() if parsed_cleanup_run else None
    )
    return source


def normalize_data_management_settings(payload=None, existing_settings=None, current_time=None, application_settings=None):
    feature_context = _get_data_management_feature_context(application_settings)
    source = copy.deepcopy(DATA_MANAGEMENT_DEFAULT_SETTINGS)
    if isinstance(existing_settings, dict):
        for key, value in existing_settings.items():
            if key not in {"_etag", "_rid", "_self", "_attachments", "_ts"}:
                source[key] = value
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key not in {"id", "type", "_etag", "_rid", "_self", "_attachments", "_ts"}:
                source[key] = value

    source["id"] = DATA_MANAGEMENT_SETTINGS_ID
    source["type"] = DATA_MANAGEMENT_SETTINGS_TYPE
    source["enabled"] = _safe_bool(source.get("enabled"), DATA_MANAGEMENT_DEFAULT_SETTINGS["enabled"])
    source["backup_storage_authentication_type"] = _safe_text(source.get("backup_storage_authentication_type"), "managed_identity")
    if source["backup_storage_authentication_type"] not in {"managed_identity", "connection_string"}:
        source["backup_storage_authentication_type"] = "managed_identity"
    source["backup_storage_connection_string"] = _safe_text(source.get("backup_storage_connection_string"))
    source["backup_storage_blob_endpoint"] = _safe_text(source.get("backup_storage_blob_endpoint"))
    if source["backup_storage_authentication_type"] == "connection_string":
        source["backup_storage_blob_endpoint"] = ""
    else:
        source["backup_storage_connection_string"] = ""
    source["backup_storage_container_name"] = _safe_text(source.get("backup_storage_container_name"), "simplechat-backups") or "simplechat-backups"
    source["backup_storage_path_prefix"] = _safe_text(source.get("backup_storage_path_prefix"), "simplechat-backups").strip("/") or "simplechat-backups"
    source["target_cosmos_authentication_type"] = _safe_text(source.get("target_cosmos_authentication_type"), "managed_identity")
    if source["target_cosmos_authentication_type"] not in {"managed_identity", "key"}:
        source["target_cosmos_authentication_type"] = "managed_identity"
    source["target_cosmos_endpoint"] = _safe_text(source.get("target_cosmos_endpoint"))
    source["target_cosmos_key"] = _safe_text(source.get("target_cosmos_key"))
    source["target_cosmos_subscription_id"] = _safe_text(source.get("target_cosmos_subscription_id"))
    source["target_cosmos_resource_group"] = _safe_text(source.get("target_cosmos_resource_group"))
    if source["target_cosmos_authentication_type"] == "managed_identity":
        source["target_cosmos_key"] = ""
    source["target_cosmos_database_name"] = DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME
    source["target_ai_search_authentication_type"] = _safe_text(source.get("target_ai_search_authentication_type"), "managed_identity")
    if source["target_ai_search_authentication_type"] not in {"managed_identity", "key"}:
        source["target_ai_search_authentication_type"] = "managed_identity"
    source["target_ai_search_endpoint"] = _safe_text(source.get("target_ai_search_endpoint"))
    source["target_ai_search_key"] = _safe_text(source.get("target_ai_search_key"))
    if source["target_ai_search_authentication_type"] == "managed_identity":
        source["target_ai_search_key"] = ""
    source["target_enhanced_citations_storage_authentication_type"] = _safe_text(source.get("target_enhanced_citations_storage_authentication_type"), "managed_identity")
    if source["target_enhanced_citations_storage_authentication_type"] not in {"managed_identity", "connection_string"}:
        source["target_enhanced_citations_storage_authentication_type"] = "managed_identity"
    source["target_enhanced_citations_storage_connection_string"] = _safe_text(source.get("target_enhanced_citations_storage_connection_string"))
    source["target_enhanced_citations_storage_blob_endpoint"] = _safe_text(source.get("target_enhanced_citations_storage_blob_endpoint"))
    if source["target_enhanced_citations_storage_authentication_type"] == "connection_string":
        source["target_enhanced_citations_storage_blob_endpoint"] = ""
    else:
        source["target_enhanced_citations_storage_connection_string"] = ""
    source["encryption_enabled"] = _safe_bool(source.get("encryption_enabled"), True)
    source["encryption_key_reference"] = _safe_text(source.get("encryption_key_reference"))
    source["encryption_key_storage"] = _safe_text(source.get("encryption_key_storage"), "not_configured") or "not_configured"
    if source.get("full_backup_frequency") not in DATA_MANAGEMENT_FULL_FREQUENCIES:
        source["full_backup_frequency"] = DATA_MANAGEMENT_DEFAULT_SETTINGS["full_backup_frequency"]
    source["scheduled_time_utc"] = normalize_data_management_time(source.get("scheduled_time_utc"))
    source["partial_backups_enabled"] = _safe_bool(source.get("partial_backups_enabled"), True)
    _normalize_data_management_retention_settings(
        source,
        payload=payload,
        existing_settings=existing_settings,
    )
    source["include_cosmos"] = _safe_bool(source.get("include_cosmos"), True)
    source["include_ai_search"] = _safe_bool(source.get("include_ai_search"), True)
    source["include_source_blobs"] = _safe_bool(source.get("include_source_blobs"), feature_context["enhanced_citations_enabled"])
    if feature_context["enhanced_citations_enabled"] and not source.get("last_settings_update_at") and not isinstance(payload, dict):
        source["include_source_blobs"] = True
    if not feature_context["enhanced_citations_enabled"]:
        source["include_source_blobs"] = False
    source["low_impact_mode"] = _safe_bool(source.get("low_impact_mode"), True)
    source["max_parallel_operations"] = _safe_int(source.get("max_parallel_operations"), default=1, minimum=1, maximum=5)
    source["backup_max_parallel_operations"] = _safe_int(
        source.get("backup_max_parallel_operations"),
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_PARALLEL_OPERATIONS,
        minimum=1,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_PARALLEL_OPERATIONS,
    )
    source["backup_retry_count"] = _safe_int(
        source.get("backup_retry_count"),
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT,
        minimum=1,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_RETRY_COUNT,
    )
    source["backup_blob_max_parallel_operations"] = _safe_int(
        source.get("backup_blob_max_parallel_operations"),
        default=DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_PARALLEL_OPERATIONS,
        minimum=1,
        maximum=DATA_MANAGEMENT_BLOB_BACKUP_MAX_PARALLEL_OPERATIONS,
    )
    source["backup_blob_chunk_size_mib"] = _safe_int(
        source.get("backup_blob_chunk_size_mib"),
        default=DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_CHUNK_SIZE_MIB,
        minimum=DATA_MANAGEMENT_BLOB_BACKUP_MIN_CHUNK_SIZE_MIB,
        maximum=DATA_MANAGEMENT_BLOB_BACKUP_MAX_CHUNK_SIZE_MIB,
    )
    source["backup_blob_retry_count"] = _safe_int(
        source.get("backup_blob_retry_count"),
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT,
        minimum=1,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_RETRY_COUNT,
    )
    source["backup_temporary_source_ru_enabled"] = _safe_bool(
        source.get("backup_temporary_source_ru_enabled"),
        False,
    )
    source["backup_temporary_source_ru"] = _safe_int(
        source.get("backup_temporary_source_ru"),
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_SOURCE_RU,
        minimum=1000,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_SOURCE_RU,
    )
    source["backup_capacity_failure_policy"] = _safe_text(
        source.get("backup_capacity_failure_policy"),
        DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE,
    )
    if source["backup_capacity_failure_policy"] not in DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICIES:
        source["backup_capacity_failure_policy"] = DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE
    source["migration_max_parallel_operations"] = _safe_int(
        source.get("migration_max_parallel_operations"),
        default=DATA_MANAGEMENT_MIGRATION_DEFAULT_PARALLEL_OPERATIONS,
        minimum=1,
        maximum=DATA_MANAGEMENT_MIGRATION_MAX_PARALLEL_OPERATIONS,
    )
    source["migration_retry_count"] = _safe_int(
        source.get("migration_retry_count"),
        default=DATA_MANAGEMENT_MIGRATION_DEFAULT_RETRY_COUNT,
        minimum=1,
        maximum=DATA_MANAGEMENT_MIGRATION_MAX_RETRY_COUNT,
    )
    source["migration_skip_recent_within_hours"] = _safe_int(
        source.get("migration_skip_recent_within_hours"),
        default=DATA_MANAGEMENT_MIGRATION_DEFAULT_SKIP_WITHIN_HOURS,
        minimum=0,
        maximum=DATA_MANAGEMENT_MIGRATION_MAX_SKIP_WITHIN_HOURS,
    )
    source["migration_temporary_destination_ru_enabled"] = _safe_bool(
        source.get("migration_temporary_destination_ru_enabled"),
        False,
    )
    source["migration_temporary_destination_ru"] = _safe_int(
        source.get("migration_temporary_destination_ru"),
        default=DATA_MANAGEMENT_MIGRATION_DEFAULT_DESTINATION_RU,
        minimum=1000,
        maximum=DATA_MANAGEMENT_MIGRATION_MAX_DESTINATION_RU,
    )

    for key in ("next_full_backup_run_at", "next_partial_backup_run_at", "last_full_backup_completed_at", "last_partial_backup_completed_at"):
        parsed = _parse_iso_datetime(source.get(key))
        source[key] = parsed.isoformat() if parsed else None

    if source["enabled"] and not source.get("next_full_backup_run_at"):
        source["next_full_backup_run_at"] = calculate_next_data_management_run(
            source,
            DATA_MANAGEMENT_BACKUP_FULL,
            current_time=current_time,
        ).isoformat()
    if source["enabled"] and source["partial_backups_enabled"] and not source.get("next_partial_backup_run_at"):
        source["next_partial_backup_run_at"] = calculate_next_data_management_run(
            source,
            DATA_MANAGEMENT_BACKUP_PARTIAL,
            current_time=current_time,
        ).isoformat()

    return source


def get_data_management_settings():
    try:
        settings = cosmos_settings_container.read_item(
            item=DATA_MANAGEMENT_SETTINGS_ID,
            partition_key=DATA_MANAGEMENT_SETTINGS_ID,
        )
    except CosmosResourceNotFoundError:
        settings = normalize_data_management_settings()
        cosmos_settings_container.create_item(body=settings)
        return settings

    return normalize_data_management_settings(existing_settings=settings)


def sanitize_data_management_settings_for_admin(settings):
    sanitized = copy.deepcopy(settings or {})
    feature_context = _get_data_management_feature_context()
    for field_name in DATA_MANAGEMENT_FRONTEND_SECRET_FIELDS:
        if sanitized.get(field_name):
            sanitized[field_name] = DATA_MANAGEMENT_REDACTED_VALUE
    if not feature_context["enhanced_citations_enabled"]:
        sanitized["include_source_blobs"] = False
    sanitized.update(feature_context)
    sanitized["include_source_blobs_manageable"] = feature_context["enhanced_citations_enabled"]
    sanitized["operational_business_hours_warning"] = DATA_MANAGEMENT_OPERATIONAL_WARNING
    sanitized["default_scheduled_time_utc"] = DATA_MANAGEMENT_DEFAULT_TIME_UTC
    sanitized["partial_backup_frequency_label"] = "Daily"
    return sanitized


def update_data_management_settings(payload):
    existing = get_data_management_settings()
    application_settings = _get_application_settings_for_data_management()
    payload = dict(payload or {})
    for secret_field in DATA_MANAGEMENT_FRONTEND_SECRET_FIELDS:
        if payload.get(secret_field) == DATA_MANAGEMENT_REDACTED_VALUE:
            payload[secret_field] = existing.get(secret_field, "")

    updated = normalize_data_management_settings(payload=payload, existing_settings=existing, application_settings=application_settings)
    validate_data_management_storage_is_dedicated(updated, application_settings=application_settings)
    updated["last_settings_update_at"] = _now_iso()
    return cosmos_settings_container.upsert_item(updated)


def generate_data_management_encryption_key():
    generated_key = Fernet.generate_key().decode("utf-8")
    storage_mode = "settings"
    key_reference = generated_key

    try:
        from functions_keyvault import store_secret_in_key_vault

        stored_reference = store_secret_in_key_vault(
            DATA_MANAGEMENT_ENCRYPTION_SECRET_NAME,
            generated_key,
            DATA_MANAGEMENT_KEY_VAULT_SCOPE_VALUE,
            source="backup",
            scope="global",
        )
        if stored_reference != generated_key:
            storage_mode = "key_vault"
            key_reference = stored_reference
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Backup encryption key could not be stored in Key Vault; storing in settings document.",
            {"error": str(exc)},
            level=logging.WARNING,
        )

    settings = get_data_management_settings()
    settings.update({
        "encryption_enabled": True,
        "encryption_key_reference": key_reference,
        "encryption_key_storage": storage_mode,
        "last_settings_update_at": _now_iso(),
    })
    stored = cosmos_settings_container.upsert_item(normalize_data_management_settings(existing_settings=settings))
    return sanitize_data_management_settings_for_admin(stored)


def build_backup_storage_client(settings):
    validate_data_management_storage_is_dedicated(settings)
    auth_type = _safe_text((settings or {}).get("backup_storage_authentication_type"), "managed_identity")
    if auth_type == "connection_string":
        connection_string = _safe_text((settings or {}).get("backup_storage_connection_string"))
        if not connection_string:
            raise ValueError("Backup storage connection string is required for connection string authentication.")
        return BlobServiceClient.from_connection_string(connection_string)

    blob_endpoint = _safe_text((settings or {}).get("backup_storage_blob_endpoint"))
    if not blob_endpoint:
        raise ValueError("Backup storage blob endpoint is required for managed identity authentication.")
    return BlobServiceClient(account_url=blob_endpoint, credential=DefaultAzureCredential())


def test_backup_storage_connection(settings=None, create_container=False):
    existing_settings = get_data_management_settings()
    if isinstance(settings, dict):
        settings_payload = dict(settings)
        for secret_field in DATA_MANAGEMENT_FRONTEND_SECRET_FIELDS:
            if settings_payload.get(secret_field) == DATA_MANAGEMENT_REDACTED_VALUE:
                settings_payload[secret_field] = existing_settings.get(secret_field, "")
        application_settings = _get_application_settings_for_data_management()
        settings = normalize_data_management_settings(payload=settings_payload, existing_settings=existing_settings, application_settings=application_settings)
    else:
        application_settings = _get_application_settings_for_data_management()
        settings = normalize_data_management_settings(existing_settings=existing_settings, application_settings=application_settings)
    validate_data_management_storage_is_dedicated(settings, application_settings=application_settings)
    container_name = settings.get("backup_storage_container_name")
    blob_service_client = build_backup_storage_client(settings)
    container_client = blob_service_client.get_container_client(container_name)
    exists = container_client.exists()
    created = False
    if not exists and create_container:
        container_client.create_container()
        exists = True
        created = True
    return {
        "success": True,
        "container_name": container_name,
        "container_exists": exists,
        "container_created": created,
        "authentication_type": settings.get("backup_storage_authentication_type"),
    }


def _normalize_data_management_settings_from_payload(settings=None):
    existing_settings = get_data_management_settings()
    if isinstance(settings, dict):
        settings_payload = dict(settings)
        for secret_field in DATA_MANAGEMENT_FRONTEND_SECRET_FIELDS:
            if settings_payload.get(secret_field) == DATA_MANAGEMENT_REDACTED_VALUE:
                settings_payload[secret_field] = existing_settings.get(secret_field, "")
        application_settings = _get_application_settings_for_data_management()
        return normalize_data_management_settings(
            payload=settings_payload,
            existing_settings=existing_settings,
            application_settings=application_settings,
        )
    application_settings = _get_application_settings_for_data_management()
    return normalize_data_management_settings(existing_settings=existing_settings, application_settings=application_settings)


def test_target_cosmos_connection(settings=None, migration_plan=None):
    normalized_settings = _normalize_data_management_settings_from_payload(settings)
    target_database = _get_target_cosmos_database(normalized_settings)
    properties = target_database.read()
    normalized_plan = normalize_data_management_migration_plan({
        "migration_plan": migration_plan if isinstance(migration_plan, dict) else {},
    })
    selected_total = sum(
        len((normalized_plan.get(target_type) or {}).get("ids") or [])
        if (normalized_plan.get(target_type) or {}).get("mode") == "selected"
        else 1 if (normalized_plan.get(target_type) or {}).get("mode") == "all"
        else 0
        for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPE_ORDER
    )
    migration_access = None
    if selected_total:
        migration_access = _preflight_target_cosmos_migration_access(
            normalized_settings,
            normalized_plan,
        )
    result = {
        "success": True,
        "target": "cosmos",
        "database_name": properties.get("id") or DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME,
        "authentication_type": normalized_settings.get("target_cosmos_authentication_type"),
        "migration_access": migration_access,
    }
    return result


def test_target_cosmos_capacity_management(settings=None, migration_plan=None):
    """Validate destination Cosmos ARM throughput permissions for RU Boost."""
    normalized_settings = _normalize_data_management_settings_from_payload(settings)
    normalized_plan = normalize_data_management_migration_plan({
        "migration_plan": migration_plan if isinstance(migration_plan, dict) else {},
    })
    inspected_capacity = _inspect_target_cosmos_migration_capacity(
        normalized_settings,
        normalized_plan,
    )
    write_results = []
    for target in inspected_capacity.get("targets") or []:
        current_ru = _safe_int(target.get("current_ru"), default=0, minimum=0)
        if not current_ru:
            raise DataManagementSettingsValidationError(
                "Destination Cosmos RU Boost test could not determine the current RU/s value."
            )
        scale_result = set_database_throughput(
            inspected_capacity["management_settings"],
            current_ru,
            initiated_by="data_management_ru_boost_test",
            reason="validate_data_management_ru_boost_permissions",
            decision={
                "scope": target.get("scope"),
                "container_name": target.get("container_name") or "",
                "target_mode": target.get("mode"),
            },
        )
        write_results.append({
            "scope": target.get("scope"),
            "container_name": target.get("container_name") or "",
            "mode": target.get("mode"),
            "current_ru": current_ru,
            "write_verified": True,
            "verified_ru": scale_result.get("to_ru", current_ru),
        })
    return {
        "success": True,
        "target": "cosmos_ru_boost",
        "target_ru": inspected_capacity.get("target_ru"),
        "database_mode": inspected_capacity.get("database_mode"),
        "database_current_ru": inspected_capacity.get("database_current_ru"),
        "targets": write_results,
    }


def test_target_search_connection(settings=None):
    normalized_settings = _normalize_data_management_settings_from_payload(settings)
    endpoint = _safe_text(normalized_settings.get("target_ai_search_endpoint"))
    if not endpoint:
        raise ValueError("Target Search endpoint is required.")
    index_client = SearchIndexClient(
        endpoint=endpoint,
        credential=_get_target_ai_search_credential(normalized_settings),
        connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        retry_total=0,
    )
    existing_indexes = set(index_client.list_index_names())
    expected_indexes = [artifact["index_name"] for artifact in DATA_MANAGEMENT_SEARCH_ARTIFACTS]
    return {
        "success": True,
        "target": "search",
        "authentication_type": normalized_settings.get("target_ai_search_authentication_type"),
        "expected_indexes": expected_indexes,
        "existing_indexes": sorted(existing_indexes.intersection(expected_indexes)),
        "missing_indexes": [index_name for index_name in expected_indexes if index_name not in existing_indexes],
    }


def test_target_enhanced_citation_storage_connection(settings=None, create_containers=False):
    normalized_settings = _normalize_data_management_settings_from_payload(settings)
    blob_service_client = _get_target_enhanced_citations_blob_client(normalized_settings)
    container_results = []
    for container_name in _source_blob_container_names():
        container_client = blob_service_client.get_container_client(container_name)
        exists = container_client.exists()
        created = False
        if not exists and create_containers:
            container_client.create_container()
            exists = True
            created = True
        container_results.append({
            "container_name": container_name,
            "container_exists": exists,
            "container_created": created,
        })
    return {
        "success": True,
        "target": "enhanced_citation_storage",
        "authentication_type": normalized_settings.get("target_enhanced_citations_storage_authentication_type"),
        "containers": container_results,
    }


def _safe_list(value, limit=1000):
    if not isinstance(value, list):
        return []
    results = []
    seen = set()
    for item in value:
        normalized = _safe_text(item)
        if not normalized or normalized in seen:
            continue
        results.append(normalized)
        seen.add(normalized)
        if len(results) >= limit:
            break
    return results


def _normalize_migration_selection(selection=None):
    selection = selection if isinstance(selection, dict) else {}
    mode = _safe_text(selection.get("mode"), "none")
    if mode not in {"none", "all", "selected"}:
        mode = "none"
    raw_ids = selection.get("ids")
    if (
        mode == "selected" and
        isinstance(raw_ids, list) and
        len(raw_ids) > DATA_MANAGEMENT_MIGRATION_MAX_SELECTED_IDS
    ):
        raise DataManagementSettingsValidationError(
            f"Selected migration scopes cannot exceed {DATA_MANAGEMENT_MIGRATION_MAX_SELECTED_IDS} IDs."
        )
    ids = _safe_list(raw_ids, limit=DATA_MANAGEMENT_MIGRATION_MAX_SELECTED_IDS)
    if mode == "selected" and not ids:
        mode = "none"
    return {
        "mode": mode,
        "ids": ids if mode == "selected" else [],
        "include_documents": _safe_bool(selection.get("include_documents"), False),
    }


def _get_target_cosmos_client(settings):
    endpoint = _safe_text((settings or {}).get("target_cosmos_endpoint"))
    if not endpoint:
        raise ValueError("Target Cosmos endpoint is required before running migration.")
    if (settings or {}).get("target_cosmos_authentication_type") == "key":
        key = _safe_text((settings or {}).get("target_cosmos_key"))
        if not key:
            raise ValueError("Target Cosmos account key is required when account key authentication is selected.")
        return azure_cosmos.CosmosClient(
            endpoint,
            credential=key,
            consistency_level="Session",
            connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        )
    return azure_cosmos.CosmosClient(
        endpoint,
        credential=DefaultAzureCredential(),
        consistency_level="Session",
        connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
    )


def _get_target_cosmos_database(settings):
    return _get_target_cosmos_client(settings).create_database_if_not_exists(
        DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME
    )


def _get_existing_target_cosmos_database(settings):
    """Open the destination database without creating resources during preview."""
    database = _get_target_cosmos_client(settings).get_database_client(
        DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME
    )
    database.read()
    return database


def _get_target_cosmos_container(target_database, container_name, partition_key_path):
    target_container = target_database.create_container_if_not_exists(
        id=container_name,
        partition_key=PartitionKey(path=partition_key_path),
    )
    _validate_target_cosmos_container_partition_key(
        target_container,
        container_name,
        partition_key_path,
    )
    return target_container


def _get_target_data_management_search_write_gate_container(target_database):
    """Open the target SimpleChat job container used to coordinate Search writers."""
    return _get_target_cosmos_container(
        target_database,
        getattr(
            app_config,
            "cosmos_data_management_jobs_container_name",
            "data_management_jobs",
        ),
        "/id",
    )


def _get_target_search_write_fence_lease_seconds(settings):
    """Keep uncertain target Search writes quarantined beyond their bounded request lifetime."""
    return min(
        _get_migration_lock_lease_seconds(settings),
        DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS +
        DATA_MANAGEMENT_MIGRATION_LOCK_RECOVERY_GRACE_SECONDS,
    )


def _set_target_migration_coordinator_runtime(job_id, container, coordinator):
    """Keep non-serializable target SDK state out of durable migration job records."""
    with DATA_MANAGEMENT_TARGET_MIGRATION_COORDINATOR_RUNTIME_LOCK:
        DATA_MANAGEMENT_TARGET_MIGRATION_COORDINATOR_RUNTIME[_safe_text(job_id)] = {
            "container": container,
            "coordinator": coordinator,
        }


def _get_target_migration_coordinator_runtime(job_id):
    with DATA_MANAGEMENT_TARGET_MIGRATION_COORDINATOR_RUNTIME_LOCK:
        return DATA_MANAGEMENT_TARGET_MIGRATION_COORDINATOR_RUNTIME.get(_safe_text(job_id))


def _clear_target_migration_coordinator_runtime(job_id):
    with DATA_MANAGEMENT_TARGET_MIGRATION_COORDINATOR_RUNTIME_LOCK:
        return DATA_MANAGEMENT_TARGET_MIGRATION_COORDINATOR_RUNTIME.pop(
            _safe_text(job_id),
            None,
        )


def _acquire_target_migration_coordinator(job, target_database, settings):
    """Acquire a destination-wide lease before this source performs any migration work."""
    target_container = _get_target_data_management_search_write_gate_container(
        target_database
    )
    coordinator = acquire_data_management_target_migration_coordinator(
        target_container,
        job.get("id"),
        _get_migration_lock_lease_seconds(settings),
        existing_lock=(
            job.get("target_migration_coordinator")
            if isinstance(job.get("target_migration_coordinator"), dict)
            else None
        ),
    )
    job["target_migration_coordinator"] = copy.deepcopy(coordinator)
    _set_target_migration_coordinator_runtime(
        job.get("id"),
        target_container,
        coordinator,
    )
    return coordinator


def _renew_target_migration_coordinator(job, settings):
    """Renew the destination-wide coordinator that protects independent source deployments."""
    runtime = _get_target_migration_coordinator_runtime(job.get("id"))
    if not isinstance(runtime, dict):
        return
    coordinator = runtime.get("coordinator")
    target_container = runtime.get("container")
    if not isinstance(coordinator, dict) or target_container is None:
        return
    try:
        renewed_coordinator = renew_data_management_target_migration_coordinator(
            target_container,
            coordinator,
            _get_migration_lock_lease_seconds({
                "data_management_job_lease_seconds": (
                    (settings or {}).get("data_management_job_lease_seconds") or
                    coordinator.get("lease_seconds")
                ),
            }),
        )
    except Exception as exc:
        raise DataManagementMigrationLeaseLostError(
            "The target migration coordinator was lost or could not be renewed."
        ) from exc
    job["target_migration_coordinator"] = copy.deepcopy(renewed_coordinator)


def _release_target_migration_coordinator(job):
    """Release a cleanly completed or drained-canceled destination coordinator lease."""
    runtime = _clear_target_migration_coordinator_runtime(job.get("id"))
    if not isinstance(runtime, dict):
        return False
    try:
        return release_data_management_target_migration_coordinator(
            runtime.get("container"),
            runtime.get("coordinator"),
        )
    except Exception:
        return False


def _validate_target_cosmos_container_partition_key(target_container, container_name, expected_path):
    """Reject existing target containers whose partition key differs from SimpleChat's contract."""
    container_read = getattr(target_container, "read", None)
    if not callable(container_read):
        return
    properties = container_read()
    partition_key = properties.get("partitionKey") if isinstance(properties, dict) else None
    actual_paths = partition_key.get("paths") if isinstance(partition_key, dict) else None
    if not isinstance(actual_paths, list) or actual_paths != [expected_path]:
        raise DataManagementSettingsValidationError(
            f"Destination Cosmos container '{container_name}' has partition key paths "
            f"{actual_paths!r}; expected [{expected_path!r}]."
        )


ARCHIVING_GROUPS_RECHECK_SECONDS = 10


def _migration_group_ids(migration_plan):
    """The groups a migration writes to. ``None`` means any group, and an empty list means none."""
    selection = (migration_plan or {}).get("groups") or {}
    mode = selection.get("mode") or "none"
    return None if mode == "all" else list(selection.get("ids") or []) if mode == "selected" else []


def _groups_being_archived_guard(settings, group_ids=None):
    """Return a check that raises while a destination group is being archived.

    A package holds what the group had when it was approved, so nothing may be written into the group
    until its archive is finished or stopped. ``group_ids`` limits the check to those groups. A restore
    writes whatever its backup holds, so it is checked against every group.

    An archive can start while a transfer runs, so call the check before each write. It reads the
    groups again at most every few seconds.
    """
    last_checked = None

    def check():
        nonlocal last_checked
        if group_ids is not None and not group_ids:
            return
        if last_checked is not None and time.monotonic() - last_checked < ARCHIVING_GROUPS_RECHECK_SECONDS:
            return
        try:
            if _safe_text((settings or {}).get("target_cosmos_endpoint")):
                groups = _get_existing_target_cosmos_database(settings).get_container_client(
                    getattr(app_config, "cosmos_groups_container_name", "groups")
                )
            else:
                # Files can be restored without a destination database. They then belong to this one.
                groups = app_config.cosmos_groups_container
            archiving = list(groups.query_items(
                query=(
                    "SELECT c.id, c.name FROM c "
                    "WHERE ARRAY_CONTAINS(@unfinished, c.lifecycle.archive.state)"
                ),
                parameters=[{"name": "@unfinished", "value": list(ARCHIVE_UNFINISHED_STATES)}],
                enable_cross_partition_query=True,
            ))
        except (CosmosResourceNotFoundError, ResourceNotFoundError):
            archiving = []  # The destination has no groups yet.
        except Exception as exc:
            raise DataManagementArchivingGroupsUnknownError(
                "Whether a group is being archived could not be checked. "
                "Nothing can be written until the check works. Try again."
            ) from exc
        blocked = [group for group in archiving if group_ids is None or group.get("id") in group_ids]
        if blocked:
            names = ", ".join(_safe_text(group.get("name")) or _safe_text(group.get("id")) for group in blocked[:3])
            more = f" and {len(blocked) - 3} more" if len(blocked) > 3 else ""
            raise DataManagementGroupBeingArchivedError(
                f"Being archived at the destination: {names}{more}. "
                "Nothing can be written there until the archive is finished or stopped."
            )
        last_checked = time.monotonic()

    return check


def _iter_migration_cosmos_container_definitions(migration_plan):
    """Yield only destination containers that the selected migration can write."""
    for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPE_ORDER:
        selection = (migration_plan or {}).get(target_type) or {}
        if selection.get("mode") == "none":
            continue
        for container_definition in data_management_migration_cosmos_containers(target_type):
            if container_definition.get("documents") and not selection.get("include_documents"):
                continue
            yield target_type, container_definition


def _target_cosmos_container_name(container_definition):
    return getattr(
        app_config,
        container_definition["container_name_attr"],
        container_definition["name"],
    )


def _get_migration_parallel_operations(settings):
    return _safe_int(
        (settings or {}).get("migration_max_parallel_operations"),
        default=DATA_MANAGEMENT_MIGRATION_DEFAULT_PARALLEL_OPERATIONS,
        minimum=1,
        maximum=DATA_MANAGEMENT_MIGRATION_MAX_PARALLEL_OPERATIONS,
    )


def _get_backup_parallel_operations(settings, backup_plan=None):
    execution = (backup_plan or {}).get("cosmos_execution") if isinstance(backup_plan, dict) else {}
    configured_value = (
        (execution or {}).get("max_parallel_operations")
        if isinstance(execution, dict) and "max_parallel_operations" in execution else
        (settings or {}).get("backup_max_parallel_operations")
        if backup_plan is None else
        DATA_MANAGEMENT_BACKUP_DEFAULT_PARALLEL_OPERATIONS
    )
    return _safe_int(
        configured_value,
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_PARALLEL_OPERATIONS,
        minimum=1,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_PARALLEL_OPERATIONS,
    )


def _get_backup_retry_count(settings, backup_plan=None):
    execution = (backup_plan or {}).get("cosmos_execution") if isinstance(backup_plan, dict) else {}
    configured_value = (
        (execution or {}).get("retry_count")
        if isinstance(execution, dict) and "retry_count" in execution else
        (settings or {}).get("backup_retry_count")
        if backup_plan is None else
        DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT
    )
    return _safe_int(
        configured_value,
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT,
        minimum=1,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_RETRY_COUNT,
    )


def _get_backup_search_parallel_operations(settings, backup_plan=None):
    """Read the immutable Search page scheduler limit without exceeding index count."""
    execution = (
        (backup_plan or {}).get("ai_search_execution")
        if isinstance(backup_plan, dict) else {}
    )
    configured_value = (
        (execution or {}).get("max_parallel_operations")
        if isinstance(execution, dict) and "max_parallel_operations" in execution else
        _get_backup_parallel_operations(settings, backup_plan)
    )
    return _safe_int(
        configured_value,
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_PARALLEL_OPERATIONS,
        minimum=1,
        maximum=DATA_MANAGEMENT_SEARCH_BACKUP_MAX_INDEX_CONCURRENCY,
    )


def _get_backup_search_retry_count(settings, backup_plan=None):
    """Read the immutable Search retry budget, falling back to the backup budget."""
    execution = (
        (backup_plan or {}).get("ai_search_execution")
        if isinstance(backup_plan, dict) else {}
    )
    configured_value = (
        (execution or {}).get("retry_count")
        if isinstance(execution, dict) and "retry_count" in execution else
        _get_backup_retry_count(settings, backup_plan)
    )
    return _safe_int(
        configured_value,
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT,
        minimum=1,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_RETRY_COUNT,
    )


def _get_backup_blob_parallel_operations(settings, backup_plan=None):
    execution = (
        (backup_plan or {}).get("source_blob_execution")
        if isinstance(backup_plan, dict) else {}
    )
    configured_value = (
        (execution or {}).get("max_parallel_operations")
        if isinstance(execution, dict) and "max_parallel_operations" in execution else
        (settings or {}).get("backup_blob_max_parallel_operations")
        if backup_plan is None else
        DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_PARALLEL_OPERATIONS
    )
    return _safe_int(
        configured_value,
        default=DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_PARALLEL_OPERATIONS,
        minimum=1,
        maximum=DATA_MANAGEMENT_BLOB_BACKUP_MAX_PARALLEL_OPERATIONS,
    )


def _get_backup_blob_chunk_size_bytes(settings, backup_plan=None):
    execution = (
        (backup_plan or {}).get("source_blob_execution")
        if isinstance(backup_plan, dict) else {}
    )
    configured_value = (
        (execution or {}).get("chunk_size_mib")
        if isinstance(execution, dict) and "chunk_size_mib" in execution else
        (settings or {}).get("backup_blob_chunk_size_mib")
        if backup_plan is None else
        DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_CHUNK_SIZE_MIB
    )
    chunk_size_mib = _safe_int(
        configured_value,
        default=DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_CHUNK_SIZE_MIB,
        minimum=DATA_MANAGEMENT_BLOB_BACKUP_MIN_CHUNK_SIZE_MIB,
        maximum=DATA_MANAGEMENT_BLOB_BACKUP_MAX_CHUNK_SIZE_MIB,
    )
    return chunk_size_mib * 1024 * 1024


def _get_backup_blob_retry_count(settings, backup_plan=None):
    execution = (
        (backup_plan or {}).get("source_blob_execution")
        if isinstance(backup_plan, dict) else {}
    )
    configured_value = (
        (execution or {}).get("retry_count")
        if isinstance(execution, dict) and "retry_count" in execution else
        (settings or {}).get("backup_blob_retry_count")
        if backup_plan is None else
        DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT
    )
    return _safe_int(
        configured_value,
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT,
        minimum=1,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_RETRY_COUNT,
    )


def _get_backup_capacity_failure_policy(settings, backup_plan=None):
    execution = (backup_plan or {}).get("cosmos_execution") if isinstance(backup_plan, dict) else {}
    configured_value = (
        (execution or {}).get("capacity_failure_policy")
        if isinstance(execution, dict) and "capacity_failure_policy" in execution else
        (settings or {}).get("backup_capacity_failure_policy")
        if backup_plan is None else
        DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE
    )
    policy = _safe_text(
        configured_value,
        DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE,
    )
    if policy not in DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICIES:
        return DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE
    return policy


def _get_backup_temporary_source_ru(settings, backup_plan=None):
    execution = (backup_plan or {}).get("cosmos_execution") if isinstance(backup_plan, dict) else {}
    configured_value = (
        (execution or {}).get("temporary_source_ru")
        if isinstance(execution, dict) and "temporary_source_ru" in execution else
        (settings or {}).get("backup_temporary_source_ru")
        if backup_plan is None else
        DATA_MANAGEMENT_BACKUP_DEFAULT_SOURCE_RU
    )
    return _safe_int(
        configured_value,
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_SOURCE_RU,
        minimum=1000,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_SOURCE_RU,
    )


def _get_migration_retry_count(settings):
    return _safe_int(
        (settings or {}).get("migration_retry_count"),
        default=DATA_MANAGEMENT_MIGRATION_DEFAULT_RETRY_COUNT,
        minimum=1,
        maximum=DATA_MANAGEMENT_MIGRATION_MAX_RETRY_COUNT,
    )


def _get_target_cosmos_account_name(endpoint):
    normalized_endpoint = _safe_text(endpoint)
    if not normalized_endpoint:
        return ""
    parsed_endpoint = urlparse(
        normalized_endpoint if "://" in normalized_endpoint else f"https://{normalized_endpoint}"
    )
    hostname = parsed_endpoint.hostname or ""
    return hostname.split(".")[0].strip()


def _get_target_cosmos_management_settings(settings):
    account_name = _get_target_cosmos_account_name((settings or {}).get("target_cosmos_endpoint"))
    management_settings = {
        "cosmos_throughput_subscription_id": _safe_text(
            (settings or {}).get("target_cosmos_subscription_id")
        ),
        "cosmos_throughput_resource_group": _safe_text(
            (settings or {}).get("target_cosmos_resource_group")
        ),
        "cosmos_throughput_account_name": account_name,
        "cosmos_throughput_database_name": DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME,
    }
    missing_values = [
        field_name
        for field_name, value in management_settings.items()
        if not value
    ]
    if missing_values:
        raise DataManagementSettingsValidationError(
            "Destination Cosmos capacity management requires "
            f"{', '.join(missing_values)}."
        )
    return management_settings


def _get_source_cosmos_management_settings():
    """Resolve local Cosmos ARM routing without exposing it to backup progress APIs."""
    application_settings = _get_application_settings_for_data_management()
    return {
        "cosmos_throughput_subscription_id": _safe_text(
            application_settings.get("cosmos_throughput_subscription_id")
        ),
        "cosmos_throughput_resource_group": _safe_text(
            application_settings.get("cosmos_throughput_resource_group")
        ),
        "cosmos_throughput_account_name": _safe_text(
            application_settings.get("cosmos_throughput_account_name")
        ),
        "cosmos_throughput_database_name": _safe_text(
            application_settings.get("cosmos_throughput_database_name"),
            DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME,
        ),
    }


def _build_migration_configuration_snapshot(settings, migration_plan):
    """Build a durable state fingerprint without copying credential material."""
    return {
        "migration_plan": copy.deepcopy(migration_plan),
        "parallel_operations": _get_migration_parallel_operations(settings),
        "retry_count": _get_migration_retry_count(settings),
        "skip_recent_within_hours": _safe_int(
            (settings or {}).get("migration_skip_recent_within_hours"),
            default=DATA_MANAGEMENT_MIGRATION_DEFAULT_SKIP_WITHIN_HOURS,
            minimum=0,
            maximum=DATA_MANAGEMENT_MIGRATION_MAX_SKIP_WITHIN_HOURS,
        ),
        "temporary_destination_ru_enabled": _safe_bool(
            (settings or {}).get("migration_temporary_destination_ru_enabled"),
            False,
        ),
        "temporary_destination_ru": _safe_int(
            (settings or {}).get("migration_temporary_destination_ru"),
            default=DATA_MANAGEMENT_MIGRATION_DEFAULT_DESTINATION_RU,
            minimum=1000,
            maximum=DATA_MANAGEMENT_MIGRATION_MAX_DESTINATION_RU,
        ),
        "target_cosmos_endpoint": _safe_text((settings or {}).get("target_cosmos_endpoint")),
        "target_cosmos_authentication_type": _safe_text(
            (settings or {}).get("target_cosmos_authentication_type")
        ),
        "target_cosmos_subscription_id": _safe_text(
            (settings or {}).get("target_cosmos_subscription_id")
        ),
        "target_cosmos_resource_group": _safe_text(
            (settings or {}).get("target_cosmos_resource_group")
        ),
        "target_ai_search_endpoint": _safe_text((settings or {}).get("target_ai_search_endpoint")),
        "target_ai_search_authentication_type": _safe_text(
            (settings or {}).get("target_ai_search_authentication_type")
        ),
        "target_enhanced_citations_storage_endpoint": _safe_text(
            (settings or {}).get("target_enhanced_citations_storage_blob_endpoint")
        ),
        "target_enhanced_citations_storage_authentication_type": _safe_text(
            (settings or {}).get("target_enhanced_citations_storage_authentication_type")
        ),
    }


def _migration_plan_scope_signature(migration_plan):
    """Return the source scope fields that must match an incremental baseline."""
    signature = {
        "include_ai_search": bool((migration_plan or {}).get("include_ai_search")),
        "include_source_blobs": bool((migration_plan or {}).get("include_source_blobs")),
    }
    for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPE_ORDER:
        selection = (migration_plan or {}).get(target_type) or {}
        signature[target_type] = {
            "mode": _safe_text(selection.get("mode"), "none"),
            "ids": sorted(_dedupe_limited_strings(selection.get("ids"), limit=2000)),
            "include_documents": bool(selection.get("include_documents")),
        }
    return signature


def _migration_destination_signature(configuration, migration_plan):
    """Return normalized destination identities without credential material."""
    return {
        "cosmos": _safe_text((configuration or {}).get("target_cosmos_endpoint")).lower(),
        "ai_search": (
            _safe_text((configuration or {}).get("target_ai_search_endpoint")).lower()
            if (migration_plan or {}).get("include_ai_search") else ""
        ),
        "source_blobs": (
            _safe_text(
                (configuration or {}).get("target_enhanced_citations_storage_endpoint")
            ).lower()
            if (migration_plan or {}).get("include_source_blobs") else ""
        ),
    }


def _validate_incremental_baseline_job(candidate_job, current_job, current_configuration, migration_plan):
    """Return a compatible completed cutoff or reject an unsafe baseline."""
    candidate_state = candidate_job.get("migration_state") if isinstance(candidate_job, dict) else None
    candidate_configuration = (
        candidate_state.get("configuration")
        if isinstance(candidate_state, dict) and isinstance(candidate_state.get("configuration"), dict)
        else {}
    )
    candidate_plan = candidate_configuration.get("migration_plan")
    candidate_plan = candidate_plan if isinstance(candidate_plan, dict) else {}
    candidate_result = candidate_job.get("result") if isinstance(candidate_job, dict) else {}
    reconciliation_resource = (
        (candidate_state.get("resources") or {}).get("reconciliation:cutover")
        if isinstance(candidate_state, dict) else None
    )
    reconciliation_result = (
        reconciliation_resource.get("result")
        if isinstance(reconciliation_resource, dict) and
        isinstance(reconciliation_resource.get("result"), dict)
        else {}
    )
    if (
        not isinstance(candidate_job, dict) or
        candidate_job.get("id") == (current_job or {}).get("id") or
        candidate_job.get("operation") != DATA_MANAGEMENT_OPERATION_MIGRATION or
        candidate_job.get("status") not in {
            DATA_MANAGEMENT_STATUS_COMPLETED,
            DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
        } or
        not isinstance(candidate_state, dict) or
        candidate_state.get("status") != MIGRATION_RESOURCE_STATUS_COMPLETED or
        (isinstance(candidate_result, dict) and candidate_result.get("dry_run")) or
        reconciliation_result.get("readiness") not in {"ready", "ready_with_warnings"}
    ):
        raise DataManagementSettingsValidationError(
            "Incremental migration baseline must be a completed, reconciled, non-dry-run migration."
        )
    if _migration_plan_scope_signature(candidate_plan) != _migration_plan_scope_signature(migration_plan):
        raise DataManagementSettingsValidationError(
            "Incremental migration baseline uses a different source scope."
        )
    if (
        _migration_destination_signature(candidate_configuration, candidate_plan) !=
        _migration_destination_signature(current_configuration, migration_plan)
    ):
        raise DataManagementSettingsValidationError(
            "Incremental migration baseline targets a different destination."
        )
    source_cutoff_at = _safe_text(candidate_state.get("source_cutoff_at"))
    if _parse_iso_datetime(source_cutoff_at) is None:
        raise DataManagementSettingsValidationError(
            "Previous migration does not contain a valid source checkpoint."
        )
    return source_cutoff_at


def _get_completed_migration_baseline_candidates(limit=100):
    query = (
        "SELECT * FROM c WHERE c.type = @type AND c.operation = @operation "
        "AND (c.status = @completed OR c.status = @completed_with_warnings) "
        "ORDER BY c.completed_at DESC"
    )
    parameters = [
        {"name": "@type", "value": DATA_MANAGEMENT_JOB_TYPE},
        {"name": "@operation", "value": DATA_MANAGEMENT_OPERATION_MIGRATION},
        {"name": "@completed", "value": DATA_MANAGEMENT_STATUS_COMPLETED},
        {
            "name": "@completed_with_warnings",
            "value": DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
        },
    ]
    return list(cosmos_data_management_jobs_container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
        max_item_count=limit,
    ))[:limit]


def _resolve_data_management_migration_baseline(job, settings, migration_plan):
    """Resolve one immutable prior cutoff for delta and mirror migration modes."""
    resolved_plan = copy.deepcopy(migration_plan)
    migration_mode = resolved_plan.get("migration_mode", DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY)
    if migration_mode == DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY:
        resolved_plan["baseline_job_id"] = ""
        resolved_plan["baseline_source_cutoff_at"] = ""
        return resolved_plan

    existing_state = job.get("migration_state") if isinstance(job, dict) else None
    existing_configuration = (
        existing_state.get("configuration")
        if isinstance(existing_state, dict) and isinstance(existing_state.get("configuration"), dict)
        else {}
    )
    existing_plan = existing_configuration.get("migration_plan")
    if isinstance(existing_plan, dict) and existing_plan.get("baseline_source_cutoff_at"):
        resolved_plan["baseline_job_id"] = _safe_text(existing_plan.get("baseline_job_id"))
        resolved_plan["baseline_source_cutoff_at"] = _safe_text(
            existing_plan.get("baseline_source_cutoff_at")
        )
        return resolved_plan

    current_configuration = _build_migration_configuration_snapshot(settings, resolved_plan)
    requested_baseline_job_id = _safe_text(resolved_plan.get("baseline_job_id"))
    if requested_baseline_job_id:
        candidate_jobs = [_read_job(requested_baseline_job_id)]
    else:
        candidate_jobs = _get_completed_migration_baseline_candidates()

    incompatibility_messages = []
    for candidate_job in candidate_jobs:
        try:
            source_cutoff_at = _validate_incremental_baseline_job(
                candidate_job,
                job,
                current_configuration,
                resolved_plan,
            )
        except DataManagementSettingsValidationError as exc:
            incompatibility_messages.append(str(exc))
            if requested_baseline_job_id:
                raise
            continue
        resolved_plan["baseline_job_id"] = _safe_text(candidate_job.get("id"))
        resolved_plan["baseline_source_cutoff_at"] = source_cutoff_at
        return resolved_plan

    detail = incompatibility_messages[0] if incompatibility_messages else "No completed migration was found."
    raise DataManagementSettingsValidationError(
        f"Incremental migration requires a compatible completed baseline. {detail}"
    )


def _initialize_data_management_migration_state(job, settings, migration_plan):
    """Persist the job's stable migration identity before target writes begin."""
    configuration = _build_migration_configuration_snapshot(settings, migration_plan)
    state = initialize_migration_state(
        job.get("migration_state"),
        str(job.get("id")),
        configuration,
    )
    job["migration_state"] = state
    context = create_migration_provenance_context(
        migration_id=state["migration_id"],
        migrated_at_utc=state["source_cutoff_at"],
        skip_within_hours=configuration["skip_recent_within_hours"],
    )
    migration_mode = migration_plan.get(
        "migration_mode",
        DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    )
    baseline_source_cutoff_at = _safe_text(migration_plan.get("baseline_source_cutoff_at"))
    state["incremental"] = {
        "mode": migration_mode,
        "baseline_job_id": _safe_text(migration_plan.get("baseline_job_id")),
        "baseline_source_cutoff_at": baseline_source_cutoff_at,
        "source_cutoff_at": state["source_cutoff_at"],
        "deletion_policy": (
            "confirmed_migration_owned_only"
            if migration_mode == DATA_MANAGEMENT_MIGRATION_MODE_MIRROR else
            "disabled"
        ),
    }
    state["watermarks"] = {
        "baseline": baseline_source_cutoff_at,
        "current_cutoff": state["source_cutoff_at"],
        "cosmos": {"strategy": "_ts_content_hash_with_identity", "through": state["source_cutoff_at"]},
        "ai_search": {"strategy": "id_keyset_with_observed_source_hash", "through": None},
        "source_blobs": {"strategy": "stable_etag_with_path", "through": None},
    }
    context.update({
        "migration_mode": migration_mode,
        "baseline_job_id": state["incremental"]["baseline_job_id"],
        "baseline_source_cutoff_at": baseline_source_cutoff_at,
    })
    return state, context


def _set_document_path_value(document, partition_key_path, value):
    """Set a simple or nested Cosmos partition-key value in a probe document."""
    path_parts = [part for part in _safe_text(partition_key_path).strip("/").split("/") if part]
    if not path_parts:
        raise DataManagementSettingsValidationError("Destination Cosmos container has an invalid partition key path.")
    current = document
    for path_part in path_parts[:-1]:
        nested = current.get(path_part)
        if not isinstance(nested, dict):
            nested = {}
            current[path_part] = nested
        current = nested
    current[path_parts[-1]] = value
    return value


def _verify_target_cosmos_container_access(target_container, partition_key_path):
    """Prove the destination has create, read, and delete data-plane access."""
    probe_id = f"simplechat-migration-preflight-{uuid.uuid4().hex}"
    probe_document = {
        "id": probe_id,
        "type": "simplechat_migration_preflight",
        "created_at": _now_iso(),
    }
    partition_key_value = _set_document_path_value(probe_document, partition_key_path, probe_id)
    target_container.create_item(body=probe_document)
    try:
        target_container.read_item(item=probe_id, partition_key=partition_key_value)
    finally:
        target_container.delete_item(item=probe_id, partition_key=partition_key_value)


def _preflight_target_cosmos_migration_access(settings, migration_plan):
    """Create planned containers and verify their destination data-plane permissions."""
    target_database = _get_target_cosmos_database(settings)
    container_results = []
    for target_type, container_definition in _iter_migration_cosmos_container_definitions(migration_plan):
        source_container = getattr(app_config, container_definition["container_attr"], None)
        if source_container is None:
            raise DataManagementSettingsValidationError(
                f"Source Cosmos container '{container_definition['name']}' is not initialized."
            )
        source_probe = source_container.query_items(
            query="SELECT TOP 1 * FROM c",
            enable_cross_partition_query=True,
        )
        next(iter(source_probe), None)
        target_container_name = _target_cosmos_container_name(container_definition)
        target_container = _get_target_cosmos_container(
            target_database,
            target_container_name,
            container_definition["partition_key_path"],
        )
        _verify_target_cosmos_container_access(
            target_container,
            container_definition["partition_key_path"],
        )
        container_results.append({
            "target_type": target_type,
            "container_name": target_container_name,
            "partition_key_path": container_definition["partition_key_path"],
            "source_read_verified": True,
            "destination_write_verified": True,
        })
    return {
        "database_name": DATA_MANAGEMENT_TARGET_COSMOS_DATABASE_NAME,
        "container_count": len(container_results),
        "containers": container_results,
    }


def _inspect_target_cosmos_migration_capacity(settings, migration_plan):
    """Read destination capacity targets before an optional temporary RU boost."""
    management_settings = _get_target_cosmos_management_settings(settings)
    database_throughput = get_database_throughput(management_settings)
    targets = []
    if database_throughput.get("is_scalable"):
        targets.append({
            "scope": "database",
            "container_name": "",
            "mode": database_throughput.get("mode"),
            "current_ru": database_throughput.get("current_ru"),
        })
    else:
        seen_container_names = set()
        for _, container_definition in _iter_migration_cosmos_container_definitions(migration_plan):
            container_name = _target_cosmos_container_name(container_definition)
            if container_name in seen_container_names:
                continue
            seen_container_names.add(container_name)
            container_throughput = get_container_throughput(management_settings, container_name)
            if container_throughput.get("is_scalable"):
                targets.append({
                    "scope": "container",
                    "container_name": container_name,
                    "mode": container_throughput.get("mode"),
                    "current_ru": container_throughput.get("current_ru"),
                })
    if not targets:
        raise CosmosThroughputError(
            "Destination Cosmos throughput is not scalable at the database or selected container level."
        )
    return {
        "target_ru": _safe_int(
            (settings or {}).get("migration_temporary_destination_ru"),
            default=DATA_MANAGEMENT_MIGRATION_DEFAULT_DESTINATION_RU,
            minimum=1000,
            maximum=DATA_MANAGEMENT_MIGRATION_MAX_DESTINATION_RU,
        ),
        "management_settings": management_settings,
        "database_mode": database_throughput.get("mode"),
        "database_current_ru": database_throughput.get("current_ru"),
        "targets": targets,
    }


def _get_data_management_job_lease_seconds(settings):
    return _safe_int(
        (settings or {}).get("data_management_job_lease_seconds"),
        default=DATA_MANAGEMENT_DEFAULT_LEASE_SECONDS,
        minimum=60,
        maximum=7200,
    )


def _migration_resource_metrics(resource):
    if not isinstance(resource, dict):
        return {}
    result = resource.get("result")
    if isinstance(result, dict) and result:
        return result
    progress = resource.get("progress")
    return progress if isinstance(progress, dict) else {}


def _update_migration_state_totals(state):
    totals = {
        "copied_count": 0,
        "skipped_count": 0,
        "failed_count": 0,
        "collision_count": 0,
        "processed_count": 0,
        "bytes": 0,
        "request_units": 0.0,
    }
    for resource in (state.get("resources") or {}).values():
        metrics = _migration_resource_metrics(resource)
        for field_name in (
            "copied_count",
            "skipped_count",
            "failed_count",
            "collision_count",
            "processed_count",
            "bytes",
        ):
            totals[field_name] += _safe_int(metrics.get(field_name), default=0, minimum=0)
        totals["bytes"] += _safe_int(
            metrics.get("artifact_bytes"),
            default=0,
            minimum=0,
        )
        try:
            totals["request_units"] += max(0.0, float(metrics.get("request_units") or 0.0))
        except (TypeError, ValueError):
            continue
    totals["request_units"] = round(totals["request_units"], 3)
    state["totals"] = totals
    return totals


def _migration_progress_marker(progress):
    marker_fields = (
        "copied_count",
        "created_count",
        "updated_count",
        "unchanged_count",
        "skipped_count",
        "failed_count",
        "collision_count",
        "missing_count",
        "not_applicable_count",
        "processed_count",
        "bytes",
        "observed_bytes",
        "request_units",
        "source_read_count",
        "destination_accepted_count",
        "destination_failed_count",
        "completed_count",
        "services_completed",
    )
    return tuple((field_name, (progress or {}).get(field_name)) for field_name in marker_fields)


def _persist_migration_checkpoint(
    job,
    state,
    settings,
    resource_name,
    progress,
    message,
    allow_cancel_requested=False,
):
    """Save a batch checkpoint and renew the worker lease without timeline noise."""
    _assert_migration_job_lease(
        job,
        allow_cancel_requested=allow_cancel_requested,
    )
    previous_resource = (state.get("resources") or {}).get(resource_name) or {}
    previous_progress = (
        previous_resource.get("progress")
        if isinstance(previous_resource.get("progress"), dict)
        else {}
    )
    now = _now_utc()
    if _migration_progress_marker(progress) != _migration_progress_marker(previous_progress):
        progress["last_progress_at"] = now.isoformat()
        state["last_progress_at"] = now.isoformat()
        job["last_progress_at"] = now.isoformat()
    else:
        progress["last_progress_at"] = (
            previous_progress.get("last_progress_at") or
            state.get("last_progress_at") or
            job.get("last_progress_at")
        )
    update_migration_resource(state, resource_name, progress)
    _update_migration_state_totals(state)
    job.update({
        "migration_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": message,
    })
    _save_data_management_job(job)
    return job.get("migration_state") if isinstance(job.get("migration_state"), dict) else state


def _persist_migration_heartbeat(job, settings, message):
    """Renew worker and coordinator leases without advancing resource progress."""
    _assert_migration_job_lease(job)
    now = _now_utc()
    job.update({
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": message,
    })
    return _save_data_management_job(job)


def _complete_migration_resource_checkpoint(job, state, settings, resource_name, result, message):
    """Complete a resource after its final durable checkpoint is written."""
    _assert_migration_job_lease(job)
    complete_migration_resource(state, resource_name, result=result)
    _update_migration_state_totals(state)
    now = _now_utc()
    result["last_progress_at"] = now.isoformat()
    state["last_progress_at"] = now.isoformat()
    job.update({
        "migration_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "last_progress_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": message,
    })
    _save_data_management_job(job)
    return job.get("migration_state") if isinstance(job.get("migration_state"), dict) else state


def _fail_migration_resource_checkpoint(job, state, settings, resource_name, error_message):
    """Persist a failed resource before allowing the job to be retried."""
    _assert_migration_job_lease(job)
    fail_migration_resource(state, resource_name, error_message)
    _update_migration_state_totals(state)
    now = _now_utc()
    job.update({
        "migration_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": f"Migration resource failed: {resource_name}",
    })
    _save_data_management_job(job)
    return job.get("migration_state") if isinstance(job.get("migration_state"), dict) else state


def _persist_migration_state(
    job,
    state,
    settings,
    message,
    allow_cancel_requested=False,
):
    """Persist non-resource migration state changes and renew the worker lease."""
    _assert_migration_job_lease(
        job,
        allow_cancel_requested=allow_cancel_requested,
    )
    now = _now_utc()
    job.update({
        "migration_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": message,
    })
    _save_data_management_job(job)
    return job.get("migration_state") if isinstance(job.get("migration_state"), dict) else state


def _preflight_target_ai_search_migration_access(settings, migration_plan):
    """Ensure target indexes are writable and have provenance fields before copying."""
    _validate_target_ai_search_migration_write_safety(settings, migration_plan)
    target_database = None
    target_search_write_gate_verified = False
    results = []
    search_mappings = [
        ("users", DATA_MANAGEMENT_SEARCH_ARTIFACTS[0]),
        ("groups", DATA_MANAGEMENT_SEARCH_ARTIFACTS[1]),
        ("public_workspaces", DATA_MANAGEMENT_SEARCH_ARTIFACTS[2]),
    ]
    for target_type, artifact in search_mappings:
        selection = (migration_plan or {}).get(target_type) or {}
        if selection.get("mode") == "none" or not selection.get("include_documents"):
            continue
        if target_database is None:
            target_database = _get_target_cosmos_database(settings)
            target_search_write_gate_container = _get_target_data_management_search_write_gate_container(
                target_database
            )
            _verify_target_cosmos_container_access(
                target_search_write_gate_container,
                "/id",
            )
            target_search_write_gate_verified = True
        source_client = CLIENTS.get(artifact["client_key"])
        if not source_client:
            raise DataManagementSettingsValidationError(
                f"Source AI Search client '{artifact['name']}' is not initialized."
            )
        next(iter(source_client.search(
            search_text="*",
            top=1,
            connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            retry_total=0,
        )), None)
        index_status = _ensure_target_search_index(
            settings,
            artifact["index_name"],
            artifact["schema_file"],
        )
        target_client = _get_target_search_client(settings, artifact["index_name"])
        probe_id = f"simplechat-migration-preflight-{uuid.uuid4().hex}"
        probe_document = {
            "id": probe_id,
            SEARCH_MIGRATION_ID_FIELD: probe_id,
            SEARCH_MIGRATED_AT_FIELD: _now_iso(),
            SEARCH_MIGRATION_STATUS_FIELD: "preflight",
        }
        probe_written = False
        probe_succeeded = False
        try:
            upload_results = list(target_client.upload_documents(
                documents=[probe_document],
                connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                retry_total=0,
            ))
            if not upload_results or not _get_search_result_succeeded(upload_results[0]):
                raise DataManagementSettingsValidationError(
                    f"Destination AI Search index '{artifact['index_name']}' rejected a write probe."
                )
            probe_written = True
            read_results = list(target_client.search(
                search_text="*",
                filter=f"id eq '{_escape_search_filter_value(probe_id)}'",
                select=["id"],
                top=1,
                connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                retry_total=0,
            ))
            if not any(_safe_text(dict(item).get("id")) == probe_id for item in read_results):
                raise DataManagementSettingsValidationError(
                    f"Destination AI Search index '{artifact['index_name']}' did not return its write probe."
                )
            probe_succeeded = True
        finally:
            if probe_written:
                try:
                    delete_results = list(target_client.delete_documents(
                        documents=[{"id": probe_id}],
                        connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                        read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                        retry_total=0,
                    ))
                    if delete_results and not _get_search_result_succeeded(delete_results[0]):
                        raise DataManagementSettingsValidationError(
                            f"Destination AI Search index '{artifact['index_name']}' rejected write-probe cleanup."
                        )
                except Exception:
                    if probe_succeeded:
                        raise
        results.append({
            "target_type": target_type,
            "index_name": artifact["index_name"],
            "source_read_verified": True,
            "destination_write_verified": True,
            "index_status": index_status,
        })
    return {
        "index_count": len(results),
        "indexes": results,
        "target_search_write_gate_verified": target_search_write_gate_verified,
    }


def _preflight_target_blob_migration_access(settings, migration_plan):
    """Verify source and target Blob clients before the long-running copy phase."""
    if not (migration_plan or {}).get("include_source_blobs"):
        return {"enabled": False, "container_count": 0, "containers": []}
    source_client = _get_source_blob_service_client()
    if not source_client:
        raise DataManagementSettingsValidationError(
            "Source Enhanced Citations storage is not configured for blob migration."
        )
    target_client = _get_target_enhanced_citations_blob_client(settings)
    container_names = []
    for target_type, selection in (migration_plan or {}).items():
        if target_type not in DATA_MANAGEMENT_MIGRATION_TARGET_TYPES:
            continue
        if not isinstance(selection, dict) or selection.get("mode") == "none" or not selection.get("include_documents"):
            continue
        if target_type == "users":
            container_names.append(app_config.storage_account_user_documents_container_name)
        elif target_type == "groups":
            container_names.append(app_config.storage_account_group_documents_container_name)
        elif target_type == "public_workspaces":
            container_names.append(app_config.storage_account_public_documents_container_name)
    results = []
    for container_name in sorted(set(container_names)):
        source_container = source_client.get_container_client(container_name)
        next(iter(source_container.list_blobs()), None)
        try:
            target_client.create_container(container_name)
        except ResourceExistsError:
            target_client.get_container_client(container_name).get_container_properties()
        probe_blob_name = f"simplechat-migration-preflight/{uuid.uuid4().hex}"
        target_blob = target_client.get_blob_client(
            container=container_name,
            blob=probe_blob_name,
        )
        probe_written = False
        probe_succeeded = False
        try:
            target_blob.upload_blob(
                data=b"",
                overwrite=False,
                metadata={"simplechatMigrationPreflight": "true"},
            )
            probe_written = True
            target_blob.get_blob_properties()
            probe_succeeded = True
        finally:
            if probe_written:
                try:
                    target_blob.delete_blob()
                except Exception:
                    if probe_succeeded:
                        raise
        results.append({
            "container_name": container_name,
            "source_read_verified": True,
            "destination_write_verified": True,
        })
    return {"enabled": True, "container_count": len(results), "containers": results}


def _run_data_management_migration_preflight(job, migration_state, settings, migration_plan):
    """Persist preflight evidence before any selected user data is written."""
    migration_state["preflight"] = {
        "status": "in_progress",
        "started_at": _now_iso(),
    }
    migration_state = _persist_migration_state(
        job,
        migration_state,
        settings,
        "Validating source and destination migration access",
    )
    _assert_migration_job_lease(job)
    _groups_being_archived_guard(settings, _migration_group_ids(migration_plan))()
    cosmos_result = _preflight_target_cosmos_migration_access(settings, migration_plan)
    _assert_migration_job_lease(job)
    search_result = _preflight_target_ai_search_migration_access(settings, migration_plan)
    _assert_migration_job_lease(job)
    blob_result = _preflight_target_blob_migration_access(settings, migration_plan)
    capacity_result = None
    if _safe_bool((settings or {}).get("migration_temporary_destination_ru_enabled"), False):
        capacity_result = _inspect_target_cosmos_migration_capacity(settings, migration_plan)
    migration_state["preflight"] = {
        "status": "completed",
        "completed_at": _now_iso(),
        "cosmos": cosmos_result,
        "ai_search": search_result,
        "source_blobs": blob_result,
        "destination_capacity": capacity_result,
    }
    return _persist_migration_state(
        job,
        migration_state,
        settings,
        "Migration source and destination preflight completed",
    )


def _get_destination_capacity_current(management_settings, capacity_target):
    if capacity_target.get("scope") == "container":
        return get_container_throughput(
            management_settings,
            capacity_target.get("container_name"),
        )
    return get_database_throughput(management_settings)


def _get_backup_source_capacity_current(management_settings, capacity_target):
    if capacity_target.get("scope") == "container":
        return get_container_throughput(
            management_settings,
            capacity_target.get("container_name"),
        )
    return get_database_throughput(management_settings)


def _inspect_backup_source_capacity(backup_plan):
    """Discover whether source throughput is database-shared or container-dedicated."""
    management_settings = _get_source_cosmos_management_settings()
    database_throughput = get_database_throughput(management_settings)
    targets = []
    if database_throughput.get("is_scalable"):
        targets.append({
            "scope": "database",
            "container_name": "",
            "mode": database_throughput.get("mode"),
            "current_ru": database_throughput.get("current_ru"),
        })
    else:
        seen_container_names = set()
        for artifact in data_management_cosmos_artifacts():
            container_name = _safe_text(
                getattr(app_config, artifact["container_name_attr"], artifact["name"])
            )
            if not container_name or container_name in seen_container_names:
                continue
            seen_container_names.add(container_name)
            container_throughput = get_container_throughput(
                management_settings,
                container_name,
            )
            if container_throughput.get("is_scalable"):
                targets.append({
                    "scope": "container",
                    "container_name": container_name,
                    "mode": container_throughput.get("mode"),
                    "current_ru": container_throughput.get("current_ru"),
                })
    if not targets:
        raise CosmosThroughputError(
            "Source Cosmos throughput is not scalable at the database or dedicated-container level."
        )
    return {
        "target_ru": _get_backup_temporary_source_ru({}, backup_plan),
        "management_settings": management_settings,
        "database_mode": database_throughput.get("mode"),
        "database_current_ru": database_throughput.get("current_ru"),
        "targets": targets,
    }


def _apply_temporary_backup_source_capacity(job, backup_state, settings, backup_plan):
    """Boost only local source capacity that this fenced backup can later restore."""
    _assert_backup_job_lease(job)
    execution = backup_plan.get("cosmos_execution") if isinstance(backup_plan, dict) else {}
    if not _safe_bool((execution or {}).get("temporary_source_ru_enabled"), False):
        backup_state["source_capacity"] = {
            "status": "not_requested",
            "restore_pending": False,
        }
        return _persist_backup_state(
            job,
            backup_state,
            settings,
            "Temporary source Cosmos capacity boost is disabled",
        )

    capacity = (
        backup_state.get("source_capacity")
        if isinstance(backup_state.get("source_capacity"), dict) else {}
    )
    if capacity.get("restore_pending") and capacity.get("targets"):
        return _recover_pending_temporary_backup_source_capacity(
            job,
            backup_state,
            settings,
        )

    policy = _get_backup_capacity_failure_policy(settings, backup_plan)
    try:
        inspection = _inspect_backup_source_capacity(backup_plan)
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Source Cosmos capacity inspection failed.",
            {"job_id": job.get("id"), "error": str(exc)},
            level=logging.WARNING,
        )
        if policy == DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE:
            backup_state["source_capacity"] = {
                "status": "unavailable_continued",
                "restore_pending": False,
                "failure_policy": policy,
                "warning": "Source Cosmos capacity inspection was unavailable.",
            }
            _append_backup_warning(
                backup_state,
                "Source Cosmos capacity boost was unavailable; continuing without a boost.",
            )
            return _persist_backup_state(
                job,
                backup_state,
                settings,
                "Source Cosmos capacity boost unavailable; continuing without boost",
            )
        raise

    target_ru = inspection["target_ru"]
    capacity = {
        "status": "applying",
        "restore_pending": True,
        "failure_policy": policy,
        "target_ru": target_ru,
        "management_settings": inspection["management_settings"],
        "topology": {
            "database_mode": inspection.get("database_mode"),
            "database_current_ru": inspection.get("database_current_ru"),
            "scope": "shared_database" if inspection["targets"][0].get("scope") == "database" else "dedicated_containers",
        },
        "attempt_id": _safe_text(job.get("backup_attempt_id")),
        "lease_generation": _safe_int(job.get("lease_generation"), default=0),
        "targets": [],
        "started_at": _now_iso(),
    }
    backup_state["source_capacity"] = capacity
    _persist_backup_state(
        job,
        backup_state,
        settings,
        f"Preparing temporary source Cosmos capacity up to {target_ru} RU/s",
    )
    capacity = backup_state.setdefault("source_capacity", capacity)

    for target in inspection["targets"]:
        _assert_backup_job_lease(job)
        original_ru = _safe_int(target.get("current_ru"), default=0, minimum=0)
        target_snapshot = {
            "scope": target.get("scope"),
            "container_name": target.get("container_name") or "",
            "mode": target.get("mode"),
            "original_ru": original_ru,
            "target_ru": target_ru,
            "changed": False,
            "boost_attempted": False,
            "restore_status": "not_required",
        }
        capacity["targets"].append(target_snapshot)
        if original_ru and original_ru < target_ru:
            target_snapshot["boost_attempted"] = True
            target_snapshot["restore_status"] = "pending"
            _persist_backup_state(
                job,
                backup_state,
                settings,
                f"Recorded source Cosmos capacity recovery snapshot for {target_snapshot['scope']}",
            )
            capacity = backup_state.setdefault("source_capacity", capacity)
            target_snapshot = capacity["targets"][-1]
            _assert_backup_job_lease(job)
            try:
                scale_result = set_database_throughput(
                    inspection["management_settings"],
                    target_ru,
                    initiated_by=f"data_management_backup:{job.get('id')}",
                    reason="temporary_backup_source_capacity_boost",
                    decision={
                        "scope": target_snapshot["scope"],
                        "container_name": target_snapshot["container_name"],
                        "target_mode": target_snapshot["mode"],
                    },
                )
            except Exception as exc:
                target_snapshot["boost_error"] = "Source Cosmos capacity boost operation failed."
                log_event(
                    "[DATA_MANAGEMENT] Source Cosmos capacity boost failed.",
                    {"job_id": job.get("id"), "scope": target_snapshot["scope"], "error": str(exc)},
                    level=logging.WARNING,
                )
                if policy == DATA_MANAGEMENT_BACKUP_CAPACITY_FAILURE_POLICY_CONTINUE:
                    _persist_backup_state(
                        job,
                        backup_state,
                        settings,
                        f"Source Cosmos capacity boost failed for {target_snapshot['scope']}",
                    )
                    restore_warnings, _ = _restore_temporary_backup_source_capacity(
                        job,
                        backup_state,
                        settings,
                    )
                    capacity = backup_state.setdefault("source_capacity", capacity)
                    if capacity.get("restore_pending"):
                        raise DataManagementSettingsValidationError(
                            "Source Cosmos capacity boost could not be safely rolled back. Retry the backup to restore the recorded capacity snapshot."
                        ) from exc
                    capacity.update({
                        "status": "unavailable_continued",
                        "completed_at": _now_iso(),
                        "warning": "Source Cosmos capacity boost could not be applied.",
                    })
                    for restore_warning in restore_warnings:
                        _append_backup_warning(backup_state, restore_warning)
                    _append_backup_warning(
                        backup_state,
                        "Source Cosmos capacity boost failed; continuing without a boost.",
                    )
                    return _persist_backup_state(
                        job,
                        backup_state,
                        settings,
                        "Source Cosmos capacity boost unavailable; continuing without boost",
                    )
                _persist_backup_state(
                    job,
                    backup_state,
                    settings,
                    f"Source Cosmos capacity boost failed for {target_snapshot['scope']}",
                )
                raise DataManagementSettingsValidationError(
                    "Source Cosmos capacity boost could not be applied. Review source topology and managed identity ARM permissions."
                ) from exc
            target_snapshot["changed"] = True
            target_snapshot["boosted_to_ru"] = scale_result.get("to_ru", target_ru)
            target_snapshot["restore_status"] = "pending"
        _persist_backup_state(
            job,
            backup_state,
            settings,
            f"Updated temporary source Cosmos capacity for {target_snapshot['scope']}",
        )
        capacity = backup_state.setdefault("source_capacity", capacity)

    capacity["status"] = "boosted"
    capacity["completed_at"] = _now_iso()
    return _persist_backup_state(
        job,
        backup_state,
        settings,
        f"Temporary source Cosmos capacity is ready up to {target_ru} RU/s",
    )


def _recover_pending_temporary_backup_source_capacity(job, backup_state, settings):
    """Claim and restore a prior fenced attempt's source capacity before more work."""
    capacity = (
        backup_state.get("source_capacity")
        if isinstance(backup_state.get("source_capacity"), dict) else {}
    )
    if not (capacity.get("restore_pending") and capacity.get("targets")):
        return backup_state
    _assert_backup_job_lease(job)
    # The new job lease fences the prior worker before recovery transfers
    # restoration ownership, preventing a stale finally block from acting.
    capacity.update({
        "attempt_id": _safe_text(job.get("backup_attempt_id")),
        "lease_generation": _safe_int(job.get("lease_generation"), default=0),
        "recovery_attempt_id": _safe_text(job.get("backup_attempt_id")),
        "recovery_lease_generation": _safe_int(job.get("lease_generation"), default=0),
        "recovery_started_at": _now_iso(),
    })
    backup_state["source_capacity"] = capacity
    _persist_backup_state(
        job,
        backup_state,
        settings,
        "Claimed pending source Cosmos capacity restoration for recovery",
    )
    _restore_temporary_backup_source_capacity(job, backup_state, settings)
    capacity = backup_state.get("source_capacity") or {}
    if capacity.get("restore_pending"):
        raise DataManagementSettingsValidationError(
            "Source Cosmos capacity restoration is still pending. Retry the backup after the recorded restore state is resolved."
        )
    return _persist_backup_state(
        job,
        backup_state,
        settings,
        "Recovered pending source Cosmos capacity without reapplying a boost",
    )


def _restore_temporary_backup_source_capacity(
    job,
    backup_state,
    settings,
    allow_cancel_requested=False,
):
    """Restore only capacity still owned by this fenced backup attempt."""
    _assert_backup_job_lease(
        job,
        allow_cancel_requested=allow_cancel_requested,
    )
    capacity = (
        backup_state.get("source_capacity")
        if isinstance(backup_state.get("source_capacity"), dict) else {}
    )
    if not capacity.get("restore_pending"):
        return [], backup_state
    if (
        _safe_text(capacity.get("attempt_id")) != _safe_text(job.get("backup_attempt_id")) or
        _safe_int(capacity.get("lease_generation"), default=0) !=
        _safe_int(job.get("lease_generation"), default=0)
    ):
        raise DataManagementBackupLeaseLostError(
            "A stale backup attempt cannot restore source Cosmos capacity."
        )

    management_settings = capacity.get("management_settings") or {}
    restore_warnings = []
    for target in reversed(capacity.get("targets") or []):
        _assert_backup_job_lease(
            job,
            allow_cancel_requested=allow_cancel_requested,
        )
        if not (target.get("changed") or target.get("boost_attempted")):
            continue
        try:
            current = _get_backup_source_capacity_current(management_settings, target)
            current_ru = _safe_int(current.get("current_ru"), default=0, minimum=0)
            boosted_to_ru = _safe_int(
                target.get("boosted_to_ru"),
                default=target.get("target_ru"),
                minimum=0,
            )
            original_ru = _safe_int(target.get("original_ru"), default=0, minimum=0)
            if current_ru == original_ru:
                target["restore_status"] = "not_changed"
                continue
            if current_ru != boosted_to_ru:
                target["restore_status"] = "skipped_external_change"
                restore_warnings.append(
                    f"Did not restore source {target.get('scope')} capacity because it changed after this backup boost."
                )
                continue
            scale_result = set_database_throughput(
                management_settings,
                original_ru,
                initiated_by=f"data_management_backup:{job.get('id')}",
                reason="restore_temporary_backup_source_capacity",
                decision={
                    "scope": target.get("scope"),
                    "container_name": target.get("container_name") or "",
                    "target_mode": target.get("mode"),
                },
            )
            target["restore_status"] = "restored"
            target["restored_to_ru"] = scale_result.get("to_ru", original_ru)
        except Exception as exc:
            target["restore_status"] = "restore_failed"
            log_event(
                "[DATA_MANAGEMENT] Source Cosmos capacity restoration failed.",
                {"job_id": job.get("id"), "scope": target.get("scope"), "error": str(exc)},
                level=logging.WARNING,
            )
            restore_warnings.append(
                f"Failed to restore source {target.get('scope')} capacity."
            )

    capacity["restore_pending"] = any(
        target.get("restore_status") in {"pending", "restore_failed"}
        for target in capacity.get("targets") or []
    )
    capacity["restored_at"] = _now_iso()
    capacity["status"] = (
        "restore_pending" if capacity["restore_pending"] else
        "restored_with_warnings" if restore_warnings else
        "restored"
    )
    capacity["restore_warnings"] = restore_warnings
    backup_state["source_capacity"] = capacity
    _persist_backup_state(
        job,
        backup_state,
        settings,
        "Restored temporary source Cosmos capacity",
        allow_cancel_requested=allow_cancel_requested,
    )
    return restore_warnings, backup_state


def _apply_temporary_destination_capacity(job, migration_state, settings, migration_plan):
    """Temporarily increase only migration-targeted destination throughput to <=10,000 RU/s."""
    _assert_migration_job_lease(job)
    if not _safe_bool((settings or {}).get("migration_temporary_destination_ru_enabled"), False):
        migration_state["capacity"] = {"status": "not_requested", "restore_pending": False}
        return _persist_migration_state(
            job,
            migration_state,
            settings,
            "Temporary destination Cosmos capacity boost is disabled",
        )

    capacity = migration_state.get("capacity") if isinstance(migration_state.get("capacity"), dict) else {}
    if capacity.get("restore_pending") and capacity.get("targets"):
        if capacity.get("status") in {"applying", "restore_pending"}:
            _restore_temporary_destination_capacity(job, migration_state, settings)
            capacity = migration_state.get("capacity") if isinstance(migration_state.get("capacity"), dict) else {}
            if capacity.get("restore_pending"):
                raise DataManagementSettingsValidationError(
                    "Destination Cosmos capacity restoration is still pending. Resolve the recorded restore error before retrying migration."
                )
            return _persist_migration_state(
                job,
                migration_state,
                settings,
                "Recovered pending destination Cosmos capacity without reapplying a boost",
            )
        else:
            return migration_state

    inspection = _inspect_target_cosmos_migration_capacity(settings, migration_plan)
    target_ru = inspection["target_ru"]
    capacity = {
        "status": "applying",
        "restore_pending": True,
        "target_ru": target_ru,
        "management_settings": inspection["management_settings"],
        "targets": [],
        "started_at": _now_iso(),
    }
    migration_state["capacity"] = capacity
    migration_state = _persist_migration_state(
        job,
        migration_state,
        settings,
        f"Preparing temporary destination Cosmos capacity up to {target_ru} RU/s",
    )
    capacity = migration_state.setdefault("capacity", capacity)

    for target in inspection["targets"]:
        _assert_migration_job_lease(job)
        original_ru = _safe_int(target.get("current_ru"), default=0, minimum=0)
        target_snapshot = {
            "scope": target.get("scope"),
            "container_name": target.get("container_name") or "",
            "mode": target.get("mode"),
            "original_ru": original_ru,
            "target_ru": target_ru,
            "changed": False,
            "boost_attempted": False,
            "restore_status": "not_required",
        }
        capacity["targets"].append(target_snapshot)
        if original_ru and original_ru < target_ru:
            target_snapshot["boost_attempted"] = True
            target_snapshot["restore_status"] = "pending"
            migration_state = _persist_migration_state(
                job,
                migration_state,
                settings,
                f"Recorded destination Cosmos capacity recovery snapshot for {target_snapshot['scope']}",
            )
            capacity = migration_state.setdefault("capacity", capacity)
            target_snapshot = capacity["targets"][-1]
            _assert_migration_job_lease(job)
            try:
                scale_result = set_database_throughput(
                    inspection["management_settings"],
                    target_ru,
                    initiated_by=f"data_management_migration:{job.get('id')}",
                    reason="temporary_migration_capacity_boost",
                    decision={
                        "scope": target_snapshot["scope"],
                        "container_name": target_snapshot["container_name"],
                        "target_mode": target_snapshot["mode"],
                    },
                )
            except Exception as exc:
                target_snapshot["boost_error"] = str(exc)[:300]
                migration_state["capacity"] = capacity
                _persist_migration_state(
                    job,
                    migration_state,
                    settings,
                    f"Destination Cosmos capacity boost failed for {target_snapshot['scope']}",
                )
                raise
            target_snapshot["changed"] = True
            target_snapshot["boosted_to_ru"] = scale_result.get("to_ru", target_ru)
            target_snapshot["restore_status"] = "pending"
        else:
            target_snapshot["restore_status"] = "not_required"
        migration_state = _persist_migration_state(
            job,
            migration_state,
            settings,
            f"Updated temporary destination Cosmos capacity for {target_snapshot['scope']}",
        )
        capacity = migration_state.setdefault("capacity", capacity)

    capacity["status"] = "boosted"
    capacity["completed_at"] = _now_iso()
    return _persist_migration_state(
        job,
        migration_state,
        settings,
        f"Temporary destination Cosmos capacity is ready up to {target_ru} RU/s",
    )


def _restore_temporary_destination_capacity(
    job,
    migration_state,
    settings,
    allow_cancel_requested=False,
):
    """Restore only the capacity values this migration changed, without clobbering outside updates."""
    _assert_migration_job_lease(
        job,
        allow_cancel_requested=allow_cancel_requested,
    )
    capacity = migration_state.get("capacity") if isinstance(migration_state.get("capacity"), dict) else {}
    if not capacity.get("restore_pending"):
        return [], migration_state
    management_settings = capacity.get("management_settings") or {}
    restore_warnings = []
    for target in reversed(capacity.get("targets") or []):
        _assert_migration_job_lease(
            job,
            allow_cancel_requested=allow_cancel_requested,
        )
        if not (target.get("changed") or target.get("boost_attempted")):
            continue
        try:
            current = _get_destination_capacity_current(management_settings, target)
            current_ru = _safe_int(current.get("current_ru"), default=0, minimum=0)
            boosted_to_ru = _safe_int(target.get("boosted_to_ru"), default=target.get("target_ru"), minimum=0)
            original_ru = _safe_int(target.get("original_ru"), default=0, minimum=0)
            if current_ru == original_ru:
                target["restore_status"] = "not_changed"
                continue
            if current_ru != boosted_to_ru:
                target["restore_status"] = "skipped_external_change"
                restore_warnings.append(
                    f"Did not restore destination {target.get('scope')} capacity because it changed after the migration boost."
                )
                continue
            scale_result = set_database_throughput(
                management_settings,
                original_ru,
                initiated_by=f"data_management_migration:{job.get('id')}",
                reason="restore_temporary_migration_capacity",
                decision={
                    "scope": target.get("scope"),
                    "container_name": target.get("container_name") or "",
                    "target_mode": target.get("mode"),
                },
            )
            target["restore_status"] = "restored"
            target["restored_to_ru"] = scale_result.get("to_ru", original_ru)
        except Exception as exc:
            target["restore_status"] = "restore_failed"
            restore_warnings.append(
                f"Failed to restore destination {target.get('scope')} capacity: {str(exc)[:300]}"
            )

    unresolved_restore_statuses = {"pending", "restore_failed"}
    capacity["restore_pending"] = any(
        target.get("restore_status") in unresolved_restore_statuses
        for target in capacity.get("targets") or []
    )
    capacity["restored_at"] = _now_iso()
    if capacity["restore_pending"]:
        capacity["status"] = "restore_pending"
    else:
        capacity["status"] = "restored_with_warnings" if restore_warnings else "restored"
    capacity["restore_warnings"] = restore_warnings
    migration_state["capacity"] = capacity
    migration_state = _persist_migration_state(
        job,
        migration_state,
        settings,
        "Restored temporary destination Cosmos capacity",
        allow_cancel_requested=allow_cancel_requested,
    )
    return restore_warnings, migration_state


def _get_selected_scope_filter_fields(container_definition):
    """Return the trusted ownership fields used for selected-scope Cosmos reads."""
    configured_fields = container_definition.get("filter_fields")
    if configured_fields is None:
        configured_fields = [container_definition.get("filter_field")]
    elif isinstance(configured_fields, str):
        configured_fields = [configured_fields]
    elif not isinstance(configured_fields, (list, tuple)):
        raise DataManagementSettingsValidationError(
            "Migration container filter fields must be a string, list, or tuple."
        )

    filter_fields = []
    for field_name in configured_fields:
        if not field_name:
            continue
        if not isinstance(field_name, str) or not re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*",
            field_name,
        ):
            raise DataManagementSettingsValidationError(
                "Migration container filter fields must be valid Cosmos property names."
            )
        filter_fields.append(field_name)
    return filter_fields


def _build_selected_scope_filter_clause(filter_fields):
    """Build the static Cosmos ownership predicate for one selected scope ID."""
    filter_clauses = [
        f"c.{field_name} = @selected_id"
        for field_name in filter_fields
    ]
    if len(filter_clauses) == 1:
        return filter_clauses[0]
    return f"({' OR '.join(filter_clauses)})"


def _iter_selected_cosmos_records(
    container_definition,
    selection,
    source_cutoff_epoch=None,
    source_start_epoch=None,
    include_source_version=False,
):
    source_container = getattr(app_config, container_definition["container_attr"], None)
    if not source_container:
        return
    if container_definition.get("documents") and not selection.get("include_documents"):
        return
    mode = selection.get("mode")

    def prepare_item(item):
        cleaned_item = _strip_cosmos_system_fields(item)
        if include_source_version:
            return cleaned_item, _safe_text(item.get("_ts"))
        return cleaned_item

    if container_definition.get("screening_scope_type"):
        for item in _iter_selected_screening_records(
            source_container, container_definition["screening_scope_type"], selection,
            source_cutoff_epoch=source_cutoff_epoch, source_start_epoch=source_start_epoch,
        ):
            yield prepare_item(item)
        return

    if mode == "all":
        query = "SELECT * FROM c"
        parameters = []
        conditions = []
        if source_start_epoch is not None:
            conditions.append("c._ts >= @source_start_epoch")
            parameters.append({"name": "@source_start_epoch", "value": source_start_epoch})
        if source_cutoff_epoch is not None:
            conditions.append("c._ts <= @source_cutoff_epoch")
            parameters = [{"name": "@source_cutoff_epoch", "value": source_cutoff_epoch}]
            if source_start_epoch is not None:
                parameters.insert(0, {"name": "@source_start_epoch", "value": source_start_epoch})
        if conditions:
            query = f"SELECT * FROM c WHERE {' AND '.join(conditions)}"
        for item in source_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        ):
            yield prepare_item(item)
        return
    if mode != "selected":
        return

    ids = selection.get("ids") or []
    if container_definition.get("id_field") == "id":
        for item_id in ids:
            try:
                item = source_container.read_item(item=item_id, partition_key=item_id)
            except CosmosResourceNotFoundError:
                continue
            if (
                source_cutoff_epoch is not None and
                item.get("_ts") is not None and
                _safe_int(item.get("_ts"), default=0, minimum=0) > source_cutoff_epoch
            ):
                continue
            if (
                source_start_epoch is not None and
                item.get("_ts") is not None and
                _safe_int(item.get("_ts"), default=0, minimum=0) < source_start_epoch
            ):
                continue
            yield prepare_item(item)
        return

    filter_fields = _get_selected_scope_filter_fields(container_definition)
    if not filter_fields:
        return
    filter_clause = _build_selected_scope_filter_clause(filter_fields)
    seen_identities = set() if len(filter_fields) > 1 else None
    for selected_id in ids:
        query = f"SELECT * FROM c WHERE {filter_clause}"
        parameters = [{"name": "@selected_id", "value": selected_id}]
        if source_start_epoch is not None:
            query += " AND c._ts >= @source_start_epoch"
            parameters.append({"name": "@source_start_epoch", "value": source_start_epoch})
        if source_cutoff_epoch is not None:
            query += " AND c._ts <= @source_cutoff_epoch"
            parameters.append({"name": "@source_cutoff_epoch", "value": source_cutoff_epoch})
        for item in source_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        ):
            if seen_identities is not None:
                item_identity = _get_cosmos_document_identity(
                    item,
                    container_definition["partition_key_path"],
                )
                if item_identity and item_identity in seen_identities:
                    continue
                if item_identity:
                    seen_identities.add(item_identity)
            yield prepare_item(item)


def _iter_selected_screening_records(
    container, scope_type, selection, *, source_cutoff_epoch=None, source_start_epoch=None,
):
    """Include scoped manifests and the baseline, never other workspaces' evidence."""
    parameters = [{"name": "@baseline_scope", "value": "global:global"}]
    if selection.get("mode") == "all":
        scope_clause = "STARTSWITH(c.scope_key, @screening_prefix)"
        parameters.append({"name": "@screening_prefix", "value": f"{scope_type}:"})
    elif selection.get("mode") == "selected" and selection.get("ids"):
        scope_clause = "ARRAY_CONTAINS(@screening_scopes, c.scope_key)"
        parameters.append({
            "name": "@screening_scopes",
            "value": [f"{scope_type}:{scope_id}" for scope_id in selection["ids"]],
        })
    else:
        return
    predicates = [f"({scope_clause} OR c.scope_key = @baseline_scope)"]
    if source_cutoff_epoch is not None:
        predicates.append("c._ts <= @source_cutoff_epoch")
        parameters.append({"name": "@source_cutoff_epoch", "value": source_cutoff_epoch})
    if source_start_epoch is not None:
        predicates.append("c._ts >= @source_start_epoch")
        parameters.append({"name": "@source_start_epoch", "value": source_start_epoch})
    yield from container.query_items(
        query=f"SELECT * FROM c WHERE {' AND '.join(predicates)}",
        parameters=parameters, enable_cross_partition_query=True,
    )


def _build_cosmos_document_identity(document_id, partition_key_value):
    if document_id is None or partition_key_value is None:
        return ""
    return json.dumps(
        {"id": str(document_id), "partition_key": partition_key_value},
        ensure_ascii=True,
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    )


def _get_cosmos_document_identity(document, partition_key_path):
    if not isinstance(document, dict):
        return ""
    return _build_cosmos_document_identity(
        document.get("id"),
        _get_document_path_value(document, partition_key_path),
    )


def _build_cosmos_source_hash(document):
    """Hash source content without service fields or migration provenance."""
    canonical_document = {
        key: value
        for key, value in (document or {}).items()
        if key not in {
            COSMOS_MIGRATION_PROVENANCE_FIELD,
            "_etag",
            "_rid",
            "_self",
            "_attachments",
            "_ts",
        }
    }
    encoded = json.dumps(
        canonical_document,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _get_cosmos_partition_key_select_expression(partition_key_path):
    path_parts = [part for part in _safe_text(partition_key_path).strip("/").split("/") if part]
    if not path_parts or any(not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", part) for part in path_parts):
        raise DataManagementSettingsValidationError("Destination Cosmos container has an unsupported partition key path.")
    return "c." + ".".join(path_parts)


def _get_target_cosmos_document(target_container, document, partition_key_path):
    """Read one exact destination item without allocating an account-wide key set."""
    document_id = _safe_text((document or {}).get("id"))
    partition_key_value = _get_document_path_value(document, partition_key_path)
    if not document_id or partition_key_value is None:
        raise DataManagementSettingsValidationError(
            "Migration source record is missing a required ID or partition key value."
        )
    try:
        return target_container.read_item(
            item=document_id,
            partition_key=partition_key_value,
        )
    except (CosmosResourceNotFoundError, ResourceNotFoundError):
        return None


def _classify_target_cosmos_document(
    target_document,
    provenance_context,
    container_name,
    migration_mode=DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    source_hash="",
    source_version="",
):
    """Allow only empty or migration-owned target identities to be written."""
    if target_document is None:
        return "create"
    target_provenance = get_cosmos_migration_provenance(target_document)
    if is_successful_migration_record(target_provenance):
        if (
            _safe_text(target_provenance.get("migrationId")) ==
            _safe_text((provenance_context or {}).get("migration_id"))
        ):
            if migration_record_matches_source(
                target_provenance,
                source_hash=source_hash,
                source_version=source_version,
            ):
                return "resume_verified"
            return "update"
        if migration_mode == DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY:
            return "unchanged"
        if migration_record_matches_source(
            target_provenance,
            source_hash=source_hash,
            source_version=source_version,
        ):
            return "unchanged"
        return "update"
    raise DataManagementSettingsValidationError(
        f"Destination Cosmos container '{container_name}' contains an unowned record that conflicts with this migration."
    )


def _get_cosmos_response_request_units(headers):
    for header_name, header_value in (headers or {}).items():
        if str(header_name).lower() != "x-ms-request-charge":
            continue
        try:
            return max(0.0, float(header_value))
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _drain_migration_futures_with_heartbeat(
    pending_futures,
    consume_result,
    persist_heartbeat,
    cancel_event,
    persist_stopped_results=None,
):
    pending_by_future = (
        dict(pending_futures)
        if isinstance(pending_futures, (dict, list, tuple))
        else {future: None for future in pending_futures}
    )
    last_heartbeat = time.monotonic()
    stop_error = None
    while pending_by_future:
        completed_futures, _pending_futures = wait(
            set(pending_by_future),
            timeout=DATA_MANAGEMENT_MIGRATION_HEARTBEAT_POLL_SECONDS,
            return_when=FIRST_COMPLETED,
        )
        for future in completed_futures:
            context = pending_by_future.pop(future)
            if future.cancelled():
                continue
            try:
                consume_result(future.result(), context)
            except Exception as exc:
                if stop_error is None:
                    stop_error = exc
                    cancel_event.set()
                    for pending_future in pending_by_future:
                        pending_future.cancel()
        now = time.monotonic()
        if (
            pending_by_future and
            stop_error is None and
            now - last_heartbeat >= DATA_MANAGEMENT_MIGRATION_HEARTBEAT_INTERVAL_SECONDS
        ):
            try:
                persist_heartbeat()
            except Exception as exc:
                stop_error = exc
                cancel_event.set()
                for future in pending_by_future:
                    future.cancel()
            last_heartbeat = now
    if stop_error is not None:
        if callable(persist_stopped_results):
            try:
                persist_stopped_results()
            except Exception:
                pass  # Saving partial results is best effort; the stop error is raised next.
        raise stop_error


def _write_cosmos_migration_record(
    target_container,
    document,
    partition_key_path,
    provenance_context,
    retry_count,
    disposition="create",
    target_document=None,
    source_hash="",
    source_version="",
    cancel_event=None,
):
    """Write one provenance-tagged Cosmos record with bounded transient retries."""
    if is_live_m365_authorization(document):
        log_event(
            "[DATA_MANAGEMENT] Excluded non-transferable Microsoft 365 authority or deprecated action.",
            {"document_id": document.get("id")}, level=logging.WARNING,
        )
        return {
            "copied": False, "skipped": True, "bytes": 0, "request_units": 0,
            "attempt": 0, "elapsed_seconds": 0, "reason": "m365_non_transferable",
        }
    writable_document = strip_m365_runtime_references(copy.deepcopy(document), log_event=log_event)
    writable_document = preserve_screening_on_transfer(
        writable_document, operation="migration", previous_document=target_document,
    )
    add_cosmos_migration_provenance(
        writable_document,
        provenance_context,
        source_hash=source_hash,
        source_version=source_version,
    )
    payload_bytes = len(json.dumps(writable_document, default=_json_default).encode("utf-8"))
    request_units = 0.0
    request_unit_lock = Lock()

    def response_hook(headers, _response):
        nonlocal request_units
        with request_unit_lock:
            request_units += _get_cosmos_response_request_units(headers)

    started_at = time.perf_counter()
    last_error = None
    for attempt in range(1, retry_count + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise DataManagementMigrationCanceledError(
                "Cosmos migration stopped after cancellation or lease loss."
            )
        try:
            if disposition == "update":
                target_container.replace_item(
                    item=target_document,
                    body=writable_document,
                    etag=(target_document or {}).get("_etag"),
                    match_condition=MatchConditions.IfNotModified,
                    response_hook=response_hook,
                    connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                    timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                )
            else:
                target_container.create_item(
                    writable_document,
                    response_hook=response_hook,
                    retry_write=1,
                    connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                    timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                )
            return {
                "copied": True,
                "created": disposition == "create",
                "updated": disposition == "update",
                "bytes": payload_bytes,
                "request_units": request_units,
                "attempt": attempt,
                "elapsed_seconds": time.perf_counter() - started_at,
            }
        except Exception as exc:
            last_error = exc
            status_code = getattr(exc, "status_code", None)
            if status_code in {409, 412}:
                target_document = _get_target_cosmos_document(
                    target_container,
                    document,
                    partition_key_path,
                )
                try:
                    disposition = _classify_target_cosmos_document(
                        target_document,
                        provenance_context,
                        "migration target",
                        migration_mode=(provenance_context or {}).get(
                            "migration_mode",
                            DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
                        ),
                        source_hash=source_hash,
                        source_version=source_version,
                    )
                except DataManagementSettingsValidationError as collision_error:
                    return {
                        "copied": False,
                        "skipped": False,
                        "collision": True,
                        "bytes": 0,
                        "request_units": request_units,
                        "attempt": attempt,
                        "elapsed_seconds": time.perf_counter() - started_at,
                        "error": str(collision_error),
                    }
                if disposition in {"unchanged", "resume_verified"}:
                    return {
                        "copied": False,
                        "skipped": True,
                        "resume_verified": disposition == "resume_verified",
                        "bytes": 0,
                        "request_units": request_units,
                        "attempt": attempt,
                        "elapsed_seconds": time.perf_counter() - started_at,
                    }
                if disposition == "update":
                    continue
            retryable = status_code in {408, 429, 449, 500, 503} or status_code is None
            if not retryable or attempt >= retry_count:
                break
            retry_delay = min(30, 2 ** (attempt - 1))
            if cancel_event is not None:
                if cancel_event.wait(retry_delay):
                    raise DataManagementMigrationCanceledError(
                        "Cosmos migration stopped during retry backoff."
                    )
            else:
                time.sleep(retry_delay)

    return {
        "copied": False,
        "skipped": False,
        "collision": False,
        "bytes": 0,
        "request_units": request_units,
        "attempt": retry_count,
        "elapsed_seconds": time.perf_counter() - started_at,
        "error": str(last_error or "Cosmos document write failed.")[:500],
    }


def _copy_cosmos_records_to_target(
    target_database,
    target_type,
    selection,
    job,
    migration_state,
    provenance_context,
    settings,
):
    copied = []
    source_cutoff = _parse_iso_datetime(migration_state.get("source_cutoff_at"))
    source_cutoff_epoch = int(source_cutoff.timestamp()) if source_cutoff else None
    migration_mode = _safe_text(
        (provenance_context or {}).get("migration_mode"),
        DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    )
    baseline_cutoff = _parse_iso_datetime(
        (provenance_context or {}).get("baseline_source_cutoff_at")
    )
    source_start_epoch = (
        int(baseline_cutoff.timestamp())
        if baseline_cutoff and migration_mode != DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY
        else None
    )
    parallel_operations = _get_migration_parallel_operations(settings)
    retry_count = _get_migration_retry_count(settings)
    refuse_groups_being_archived = _groups_being_archived_guard(
        settings, _migration_group_ids({target_type: selection}),
    )
    for container_definition in data_management_migration_cosmos_containers(target_type):
        if container_definition.get("documents") and not selection.get("include_documents"):
            continue
        target_container_name = _target_cosmos_container_name(container_definition)
        resource_name = f"cosmos:{target_type}:{container_definition['name']}"
        completed_resource = migration_state.get("resources", {}).get(resource_name)
        if is_migration_resource_completed(migration_state, resource_name):
            previous_result = completed_resource.get("result") if isinstance(completed_resource, dict) else {}
            copied.append({
                "name": container_definition["name"],
                "type": "cosmos_container",
                "target_type": target_type,
                "container_name": target_container_name,
                "partition_key_path": container_definition["partition_key_path"],
                "status": "checkpoint_completed",
                **(previous_result if isinstance(previous_result, dict) else {}),
            })
            continue

        target_container = _get_target_cosmos_container(
            target_database,
            target_container_name,
            container_definition["partition_key_path"],
        )
        resource = start_migration_resource(migration_state, resource_name)
        resource_started_at = resource.get("attempt_started_at") or resource.get("started_at")
        previous_progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
        copied_count = _safe_int(previous_progress.get("copied_count"), default=0, minimum=0)
        skipped_count = _safe_int(previous_progress.get("skipped_count"), default=0, minimum=0)
        prior_failed_count = _safe_int(previous_progress.get("failed_count"), default=0, minimum=0)
        failed_count = 0
        collision_count = _safe_int(previous_progress.get("collision_count"), default=0, minimum=0)
        destination_provenance_skip_count = _safe_int(
            previous_progress.get("destination_provenance_skip_count"),
            default=0,
            minimum=0,
        )
        created_count = _safe_int(previous_progress.get("created_count"), default=0, minimum=0)
        updated_count = _safe_int(previous_progress.get("updated_count"), default=0, minimum=0)
        unchanged_count = _safe_int(previous_progress.get("unchanged_count"), default=0, minimum=0)
        source_read_count = _safe_int(previous_progress.get("source_read_count"), default=0, minimum=0)
        retry_attempt_count = _safe_int(previous_progress.get("retry_attempt_count"), default=0, minimum=0)
        byte_count = _safe_int(previous_progress.get("bytes"), default=0, minimum=0)
        request_units = float(previous_progress.get("request_units") or 0.0)
        errors = []
        append_manifest, flush_manifest = _create_migration_manifest_writer(
            job.get("id"),
            resource_name,
        )
        transfer_cancel_event = Event()

        def persist_progress(allow_cancel_requested=False):
            flush_manifest()
            progress = build_transfer_metrics(
                resource_started_at,
                copied_count=copied_count,
                skipped_count=skipped_count,
                failed_count=failed_count,
                byte_count=byte_count,
                request_units=request_units,
            )
            progress.update({
                "parallel_operations": parallel_operations,
                "retry_count": retry_count,
                "destination_provenance_skip_count": destination_provenance_skip_count,
                "collision_count": collision_count,
                "migration_mode": migration_mode,
                "baseline_source_cutoff_at": _safe_text(
                    (provenance_context or {}).get("baseline_source_cutoff_at")
                ),
                "source_read_count": source_read_count,
                "created_count": created_count,
                "updated_count": updated_count,
                "unchanged_count": unchanged_count,
                "retry_attempt_count": retry_attempt_count,
                "prior_failed_count": prior_failed_count,
            })
            return _persist_migration_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                progress,
                f"Migrating Cosmos container {target_container_name}",
                allow_cancel_requested=allow_cancel_requested,
            )

        def persist_heartbeat():
            return _persist_migration_heartbeat(
                job,
                settings,
                f"Waiting for Cosmos writes to {target_container_name}",
            )

        def persist_stopped_results():
            return persist_progress(allow_cancel_requested=True)

        def consume_write_result(write_result, manifest_context):
            nonlocal copied_count, skipped_count, failed_count
            nonlocal collision_count, destination_provenance_skip_count
            nonlocal created_count, updated_count, unchanged_count
            nonlocal byte_count, request_units, retry_attempt_count
            request_units += write_result.get("request_units", 0.0)
            retry_attempt_count += max(0, _safe_int(write_result.get("attempt"), default=1) - 1)
            if write_result.get("copied"):
                copied_count += 1
                if write_result.get("updated"):
                    updated_count += 1
                else:
                    created_count += 1
                byte_count += write_result.get("bytes", 0)
            elif write_result.get("skipped"):
                if not write_result.get("resume_verified"):
                    skipped_count += 1
                    unchanged_count += 1
                destination_provenance_skip_count += 1
            else:
                failed_count += 1
                if write_result.get("collision"):
                    collision_count += 1
                errors.append(write_result.get("error", "Cosmos write failed."))
            status = (
                "updated"
                if write_result.get("updated") else
                "created"
                if write_result.get("copied") else
                "resume_verified"
                if write_result.get("resume_verified") else
                "unchanged"
                if write_result.get("skipped") else
                "collision"
                if write_result.get("collision") else
                "failed"
            )
            append_manifest({
                **manifest_context,
                "status": status,
                "attempt": write_result.get("attempt"),
                "bytes": write_result.get("bytes", 0),
                "error": write_result.get("error"),
            })

        try:
            pending_writes = []
            with ThreadPoolExecutor(max_workers=parallel_operations) as executor:
                for item, source_version in _iter_selected_cosmos_records(
                    container_definition,
                    selection,
                    source_cutoff_epoch=source_cutoff_epoch,
                    source_start_epoch=source_start_epoch,
                    include_source_version=True,
                ) or []:
                    source_read_count += 1
                    source_hash = _build_cosmos_source_hash(item)
                    manifest_context = {
                        "service": "cosmos",
                        "resource_name": resource_name,
                        "target_type": target_type,
                        "source_identity": _hash_migration_manifest_identity(
                            target_type,
                            container_definition["name"],
                            item.get("id"),
                            _get_document_path_value(
                                item,
                                container_definition["partition_key_path"],
                            ),
                        ),
                        "destination_identity": _hash_migration_manifest_identity(
                            target_container_name,
                            item.get("id"),
                            _get_document_path_value(
                                item,
                                container_definition["partition_key_path"],
                            ),
                        ),
                        "source_version": source_version,
                        "source_hash": source_hash,
                        "_locator": {
                            "service": "cosmos",
                            "resource_name": resource_name,
                            "target_type": target_type,
                            "document_id": item.get("id"),
                            "partition_key": _get_document_path_value(
                                item,
                                container_definition["partition_key_path"],
                            ),
                            "container_name": target_container_name,
                        },
                    }
                    target_document = _get_target_cosmos_document(
                        target_container,
                        item,
                        container_definition["partition_key_path"],
                    )
                    disposition = _classify_target_cosmos_document(
                        target_document,
                        provenance_context,
                        target_container_name,
                        migration_mode=migration_mode,
                        source_hash=source_hash,
                        source_version=source_version,
                    )
                    if disposition in {"unchanged", "resume_verified"}:
                        if disposition == "unchanged":
                            skipped_count += 1
                            unchanged_count += 1
                        destination_provenance_skip_count += 1
                        append_manifest({**manifest_context, "status": disposition})
                        if (copied_count + skipped_count + failed_count) % max(100, parallel_operations * 4) == 0:
                            migration_state = persist_progress()
                        continue

                    if not pending_writes:
                        _assert_migration_job_lease(job)
                        refuse_groups_being_archived()
                    pending_writes.append((
                        executor.submit(
                            _write_cosmos_migration_record,
                            target_container,
                            item,
                            container_definition["partition_key_path"],
                            provenance_context,
                            retry_count,
                            disposition=disposition,
                            target_document=target_document,
                            source_hash=source_hash,
                            source_version=source_version,
                            cancel_event=transfer_cancel_event,
                        ),
                        manifest_context,
                    ))
                    if len(pending_writes) < parallel_operations:
                        continue

                    _drain_migration_futures_with_heartbeat(
                        pending_writes,
                        consume_write_result,
                        persist_heartbeat,
                        transfer_cancel_event,
                        persist_stopped_results=persist_stopped_results,
                    )
                    pending_writes = []
                    migration_state = persist_progress()

                _drain_migration_futures_with_heartbeat(
                    pending_writes,
                    consume_write_result,
                    persist_heartbeat,
                    transfer_cancel_event,
                    persist_stopped_results=persist_stopped_results,
                )

            flush_manifest()

            result = build_transfer_metrics(
                resource_started_at,
                copied_count=copied_count,
                skipped_count=skipped_count,
                failed_count=failed_count,
                byte_count=byte_count,
                request_units=request_units,
            )
            result.update({
                "name": container_definition["name"],
                "type": "cosmos_container",
                "target_type": target_type,
                "container_name": target_container_name,
                "partition_key_path": container_definition["partition_key_path"],
                "parallel_operations": parallel_operations,
                "retry_count": retry_count,
                "destination_provenance_skip_count": destination_provenance_skip_count,
                "collision_count": collision_count,
                "migration_mode": migration_mode,
                "baseline_source_cutoff_at": _safe_text(
                    (provenance_context or {}).get("baseline_source_cutoff_at")
                ),
                "source_read_count": source_read_count,
                "created_count": created_count,
                "updated_count": updated_count,
                "unchanged_count": unchanged_count,
                "retry_attempt_count": retry_attempt_count,
                "prior_failed_count": prior_failed_count,
            })
            if failed_count:
                error_summary = "; ".join(errors[:3])
                migration_state = _fail_migration_resource_checkpoint(
                    job,
                    migration_state,
                    settings,
                    resource_name,
                    error_summary,
                )
                raise RuntimeError(
                    f"Cosmos migration failed for container '{target_container_name}' after {failed_count} item write failure(s)."
                )
            migration_state = _complete_migration_resource_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                result,
                f"Completed Cosmos container {target_container_name}",
            )
            copied.append(result)
        except (DataManagementMigrationCanceledError, DataManagementMigrationLeaseLostError):
            flush_manifest()
            raise
        except Exception as exc:
            flush_manifest()
            if not failed_count:
                migration_state = _fail_migration_resource_checkpoint(
                    job,
                    migration_state,
                    settings,
                    resource_name,
                    str(exc),
                )
            raise
    return copied


def _escape_search_filter_value(value):
    return _safe_text(value).replace("'", "''")


def _build_search_filter(field_name, selection):
    if selection.get("mode") == "all":
        return None
    if selection.get("mode") != "selected":
        return "id eq '__no_migration_selection__'"
    conditions = [f"{field_name} eq '{_escape_search_filter_value(item_id)}'" for item_id in selection.get("ids") or []]
    if not conditions:
        return "id eq '__no_migration_selection__'"
    return " or ".join(conditions)


def _combine_search_filters(*search_filters):
    normalized_filters = [
        _safe_text(search_filter)
        for search_filter in search_filters
        if _safe_text(search_filter)
    ]
    if not normalized_filters:
        return None
    return " and ".join(f"({search_filter})" for search_filter in normalized_filters)


def _build_search_scope_filter_batches(field_name, selection):
    """Bound selected-scope filters so large migrations stay within Search limits."""
    if selection.get("mode") == "all":
        return [None]
    selected_ids = sorted({
        _safe_text(item_id)
        for item_id in (selection.get("ids") or [])
        if _safe_text(item_id)
    })
    if selection.get("mode") != "selected" or not selected_ids:
        return ["id eq '__no_migration_selection__'"]
    return [
        _build_search_filter(field_name, {
            "mode": "selected",
            "ids": selected_ids[offset:offset + DATA_MANAGEMENT_SEARCH_SCOPE_FILTER_BATCH_SIZE],
        })
        for offset in range(0, len(selected_ids), DATA_MANAGEMENT_SEARCH_SCOPE_FILTER_BATCH_SIZE)
    ]


def _iter_search_document_pages(
    search_client,
    search_filter=None,
    page_size=None,
    last_id="",
    select=None,
):
    """Yield stable keyset pages without allowing the SDK to fall back to deep skip."""
    safe_page_size = _safe_int(
        page_size,
        default=DATA_MANAGEMENT_SEARCH_KEYSET_PAGE_SIZE,
        minimum=1,
        maximum=DATA_MANAGEMENT_SEARCH_KEYSET_PAGE_SIZE,
    )
    cursor_id = _safe_text(last_id)
    while True:
        cursor_filter = (
            f"id gt '{_escape_search_filter_value(cursor_id)}'"
            if cursor_id
            else None
        )
        search_kwargs = {
            "search_text": "*",
            "filter": _combine_search_filters(search_filter, cursor_filter),
            "order_by": ["id asc"],
            "top": safe_page_size,
            "include_total_count": False,
        }
        if select:
            search_kwargs["select"] = select
        results = search_client.search(
            connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            retry_total=0,
            **search_kwargs,
        )
        page = []
        previous_id = cursor_id
        for result in results:
            document = {
                key: value
                for key, value in dict(result).items()
                if not key.startswith("@search.")
            }
            document_id = _safe_text(document.get("id"))
            if not document_id:
                raise DataManagementSettingsValidationError(
                    "Source AI Search returned a document without an ID during keyset pagination."
                )
            if previous_id and document_id <= previous_id:
                raise DataManagementSettingsValidationError(
                    "Source AI Search did not honor the required strictly increasing ID order."
                )
            previous_id = document_id
            page.append(document)
        if not page:
            break
        cursor_id = _safe_text(page[-1].get("id"))
        yield page, cursor_id
        if len(page) < safe_page_size:
            break


def _get_target_ai_search_credential(settings):
    if (settings or {}).get("target_ai_search_authentication_type") == "key":
        key = _safe_text((settings or {}).get("target_ai_search_key"))
        if not key:
            raise ValueError("Target AI Search key is required when key authentication is selected.")
        return AzureKeyCredential(key)
    return DefaultAzureCredential()


def _get_target_search_client(settings, index_name):
    endpoint = _safe_text((settings or {}).get("target_ai_search_endpoint"))
    if not endpoint:
        raise ValueError("Target AI Search endpoint is required before running AI Search migration.")
    return SearchClient(
        endpoint=endpoint,
        index_name=index_name,
        credential=_get_target_ai_search_credential(settings),
        connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        retry_total=0,
    )


def _normalize_search_service_endpoint(endpoint):
    """Compare Search service endpoints without credentials or request paths."""
    normalized_endpoint = _safe_text(endpoint).strip().rstrip("/").lower()
    parsed_endpoint = urlparse(
        normalized_endpoint if "://" in normalized_endpoint else f"https://{normalized_endpoint}"
    )
    return _safe_text(parsed_endpoint.netloc or normalized_endpoint).rstrip("/").lower()


def _get_search_client_service_endpoint(search_client):
    """Read the SDK endpoint when the source client exposes one."""
    return _normalize_search_service_endpoint(
        getattr(search_client, "_endpoint", None) or
        getattr(search_client, "endpoint", None)
    )


def _migration_plan_includes_ai_search_documents(migration_plan):
    """Return whether this plan will write selected document chunks to AI Search."""
    if not (migration_plan or {}).get("include_ai_search"):
        return False
    return any(
        (migration_plan.get(target_type) or {}).get("mode") != "none" and
        bool((migration_plan.get(target_type) or {}).get("include_documents"))
        for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPES
    )


def _validate_target_ai_search_migration_write_safety(settings, migration_plan):
    """Require a frozen, distinct target before non-conditional Search document writes."""
    if not _migration_plan_includes_ai_search_documents(migration_plan):
        return
    if not bool((migration_plan or {}).get("target_ai_search_writes_frozen")):
        raise DataManagementSettingsValidationError(
            DATA_MANAGEMENT_SEARCH_WRITE_FREEZE_CONFIRMATION_ERROR
        )
    target_endpoint = _normalize_search_service_endpoint(
        (settings or {}).get("target_ai_search_endpoint")
    )
    if not target_endpoint:
        return
    for artifact in DATA_MANAGEMENT_SEARCH_ARTIFACTS:
        source_client = CLIENTS.get(artifact["client_key"])
        source_endpoint = _get_search_client_service_endpoint(source_client)
        if source_endpoint and source_endpoint == target_endpoint:
            raise DataManagementSettingsValidationError(
                "Target AI Search endpoint must differ from the selected source Search service."
            )


def _get_migration_search_provenance_fields():
    return [
        SearchField(
            name=SEARCH_MIGRATION_ID_FIELD,
            type=SearchFieldDataType.String,
            searchable=False,
            filterable=True,
            sortable=True,
            facetable=False,
            retrievable=True,
        ),
        SearchField(
            name=SEARCH_MIGRATED_AT_FIELD,
            type=SearchFieldDataType.DateTimeOffset,
            filterable=True,
            sortable=True,
            facetable=False,
            retrievable=True,
        ),
        SearchField(
            name=SEARCH_MIGRATION_STATUS_FIELD,
            type=SearchFieldDataType.String,
            searchable=False,
            filterable=True,
            sortable=True,
            facetable=False,
            retrievable=True,
        ),
        SearchField(
            name=SEARCH_MIGRATION_SOURCE_HASH_FIELD,
            type=SearchFieldDataType.String,
            searchable=False,
            filterable=True,
            sortable=False,
            facetable=False,
            retrievable=True,
        ),
        SearchField(
            name=SEARCH_MIGRATION_SOURCE_VERSION_FIELD,
            type=SearchFieldDataType.String,
            searchable=False,
            filterable=True,
            sortable=False,
            facetable=False,
            retrievable=True,
        ),
    ]


def _ensure_target_search_migration_provenance_fields(index):
    """Add compatible queryable provenance fields without rebuilding an index."""
    existing_fields = {
        field.name: field
        for field in (getattr(index, "fields", None) or [])
        if getattr(field, "name", None)
    }
    fields = list(getattr(index, "fields", None) or [])
    added_fields = 0
    for required_field in _get_migration_search_provenance_fields():
        existing_field = existing_fields.get(required_field.name)
        if existing_field is None:
            fields.append(required_field)
            added_fields += 1
            continue
        if (
            str(getattr(existing_field, "type", "")) != str(required_field.type) or
            getattr(existing_field, "filterable", False) is not True or
            getattr(existing_field, "retrievable", False) is not True
        ):
            raise DataManagementSettingsValidationError(
                f"Target AI Search index '{getattr(index, 'name', '')}' has incompatible "
                f"migration provenance field '{required_field.name}'."
            )
    if added_fields:
        index.fields = fields
    return added_fields


def _ensure_target_search_index(settings, index_name, schema_file):
    endpoint = _safe_text((settings or {}).get("target_ai_search_endpoint"))
    if not endpoint:
        raise ValueError("Target AI Search endpoint is required before running AI Search migration.")
    index_client = SearchIndexClient(
        endpoint=endpoint,
        credential=_get_target_ai_search_credential(settings),
        connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        retry_total=0,
    )
    try:
        index = index_client.get_index(index_name)
        added_fields = _ensure_target_search_migration_provenance_fields(index)
        if added_fields:
            index_client.create_or_update_index(index)
            return "updated_with_migration_provenance"
        return "exists_with_migration_provenance"
    except ResourceNotFoundError:
        schema = _get_search_schema(schema_file)
        schema = {key: value for key, value in schema.items() if not key.startswith("@odata.")}
        try:
            index = SearchIndex.from_dict(schema)
            _ensure_target_search_migration_provenance_fields(index)
            index_client.create_or_update_index(index)
            return "created_with_migration_provenance"
        except Exception as exc:
            raise ValueError(f"Target AI Search index {index_name} is missing and could not be created: {exc}") from exc


def _get_target_search_documents_by_ids(search_client, document_ids):
    """Read only the current bounded upload batch from the target index."""
    normalized_ids = [
        _safe_text(document_id)
        for document_id in document_ids
        if _safe_text(document_id)
    ]
    if not normalized_ids:
        return {}
    conditions = [
        f"id eq '{_escape_search_filter_value(document_id)}'"
        for document_id in normalized_ids
    ]
    results = search_client.search(
        search_text="*",
        filter=" or ".join(conditions),
        select=[
            "id",
            SEARCH_MIGRATION_ID_FIELD,
            SEARCH_MIGRATED_AT_FIELD,
            SEARCH_MIGRATION_STATUS_FIELD,
            SEARCH_MIGRATION_SOURCE_HASH_FIELD,
            SEARCH_MIGRATION_SOURCE_VERSION_FIELD,
        ],
        connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        retry_total=0,
    )
    documents_by_id = {}
    for result in results:
        document = dict(result)
        document_id = _safe_text(document.get("id"))
        if document_id:
            documents_by_id[document_id] = document
    return documents_by_id


def _build_search_source_hash(document):
    """Hash canonical source fields while excluding destination migration metadata."""
    excluded_fields = {
        SEARCH_MIGRATION_ID_FIELD,
        SEARCH_MIGRATED_AT_FIELD,
        SEARCH_MIGRATION_STATUS_FIELD,
        SEARCH_MIGRATION_SOURCE_HASH_FIELD,
        SEARCH_MIGRATION_SOURCE_VERSION_FIELD,
    }
    canonical_document = {
        key: value
        for key, value in (document or {}).items()
        if key not in excluded_fields and not key.startswith("@search.")
    }
    encoded = json.dumps(
        canonical_document,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _classify_target_search_document(
    target_document,
    provenance_context,
    index_name,
    migration_mode=DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    source_hash="",
):
    """Allow only empty or migration-owned target keys to be uploaded."""
    if target_document is None:
        return "create"
    target_provenance = get_search_migration_provenance(target_document)
    if is_successful_migration_record(target_provenance):
        if (
            _safe_text(target_provenance.get("migrationId")) ==
            _safe_text((provenance_context or {}).get("migration_id"))
        ):
            if migration_record_matches_source(
                target_provenance,
                source_hash=source_hash,
            ):
                return "resume_verified"
            return "update"
        if migration_mode == DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY:
            return "unchanged"
        if migration_record_matches_source(target_provenance, source_hash=source_hash):
            return "unchanged"
        return "update"
    raise DataManagementSettingsValidationError(
        f"Destination AI Search index '{index_name}' contains an unowned document that conflicts with this migration."
    )


def _get_search_result_succeeded(result):
    if isinstance(result, dict):
        return bool(result.get("succeeded", result.get("status", False)))
    return bool(getattr(result, "succeeded", getattr(result, "status", False)))


def _reclassify_pending_search_migration_entries(
    search_client,
    pending_entries,
    provenance_context,
    index_name,
    migration_mode,
):
    """Allow only verified response-lost writes to leave an ambiguous Search retry."""
    document_ids = [
        _safe_text((entry.get("document") or {}).get("id"))
        for entry in pending_entries
    ]
    target_documents = _get_target_search_documents_by_ids(search_client, document_ids)
    verified_entries = []
    retry_entries = []
    for entry in pending_entries:
        document = entry.get("document") if isinstance(entry, dict) else {}
        document_id = _safe_text((document or {}).get("id"))
        target_document = target_documents.get(document_id)
        if target_document is None:
            retry_entries.append(entry)
            continue
        source_hash = _safe_text((document or {}).get(SEARCH_MIGRATION_SOURCE_HASH_FIELD))
        disposition = _classify_target_search_document(
            target_document,
            provenance_context,
            index_name,
            migration_mode=migration_mode,
            source_hash=source_hash,
        )
        if disposition != "resume_verified":
            raise DataManagementSettingsValidationError(
                f"Destination AI Search index '{index_name}' changed after an ambiguous "
                f"migration write for document '{document_id}'. The migration stopped before retrying it."
            )
        verified_entries.append(entry)
    return verified_entries, retry_entries


def _upload_search_migration_batch(
    search_client,
    documents,
    retry_count,
    dispositions=None,
    manifest_contexts=None,
    cancel_event=None,
    provenance_context=None,
    index_name="",
    migration_mode=DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
):
    """Upload one idempotent batch and surface partial indexing failures."""
    pending_entries = [
        {
            "document": document,
            "disposition": (
                dispositions[index]
                if isinstance(dispositions, list) and index < len(dispositions)
                else "create"
            ),
            "bytes": len(json.dumps(document, default=_json_default).encode("utf-8")),
            "manifest_context": (
                manifest_contexts[index]
                if isinstance(manifest_contexts, list) and index < len(manifest_contexts)
                else {}
            ),
        }
        for index, document in enumerate(documents)
    ]
    started_at = time.perf_counter()
    last_error = ""
    copied_count = 0
    created_count = 0
    updated_count = 0
    accepted_bytes = 0
    manifest_entries = []

    def record_accepted_entry(entry, attempt):
        nonlocal copied_count, created_count, updated_count, accepted_bytes
        copied_count += 1
        accepted_bytes += entry["bytes"]
        if entry["disposition"] == "update":
            updated_count += 1
        else:
            created_count += 1
        manifest_entries.append({
            **entry["manifest_context"],
            "status": entry["disposition"] + "d",
            "attempt": attempt,
            "bytes": entry["bytes"],
        })

    for attempt in range(1, retry_count + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise DataManagementMigrationCanceledError(
                "AI Search migration stopped after cancellation or lease loss."
            )
        try:
            results = list(search_client.upload_documents(
                documents=[entry["document"] for entry in pending_entries],
                connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                retry_total=0,
            ))
            if len(results) != len(pending_entries):
                last_error = "AI Search returned an incomplete document result set."
            else:
                failed_entries = []
                for entry, result in zip(pending_entries, results):
                    if not _get_search_result_succeeded(result):
                        failed_entries.append(entry)
                        continue
                    record_accepted_entry(entry, attempt)
                pending_entries = failed_entries
            if not pending_entries:
                return {
                    "copied": copied_count,
                    "created": created_count,
                    "updated": updated_count,
                    "failed": 0,
                    "bytes": accepted_bytes,
                    "attempt": attempt,
                    "manifest_entries": manifest_entries,
                    "elapsed_seconds": time.perf_counter() - started_at,
                }
            if not last_error:
                last_error = f"AI Search returned {len(pending_entries)} failed document result(s)."
        except DataManagementSettingsValidationError:
            raise
        except Exception as exc:
            last_error = str(exc)[:500]

        if attempt < retry_count:
            if provenance_context and index_name:
                try:
                    verified_entries, pending_entries = _reclassify_pending_search_migration_entries(
                        search_client,
                        pending_entries,
                        provenance_context,
                        index_name,
                        migration_mode,
                    )
                except DataManagementSettingsValidationError:
                    raise
                except Exception as exc:
                    last_error = (
                        "AI Search migration could not verify unresolved documents after an "
                        f"ambiguous write: {str(exc)[:400]}"
                    )
                    break
                for entry in verified_entries:
                    record_accepted_entry(entry, attempt)
                if not pending_entries:
                    return {
                        "copied": copied_count,
                        "created": created_count,
                        "updated": updated_count,
                        "failed": 0,
                        "bytes": accepted_bytes,
                        "attempt": attempt,
                        "manifest_entries": manifest_entries,
                        "elapsed_seconds": time.perf_counter() - started_at,
                    }
            retry_delay = min(30, 2 ** (attempt - 1))
            if cancel_event is not None:
                if cancel_event.wait(retry_delay):
                    return {
                        "copied": copied_count,
                        "created": created_count,
                        "updated": updated_count,
                        "failed": 0,
                        "bytes": accepted_bytes,
                        "attempt": attempt,
                        "manifest_entries": manifest_entries,
                        "interrupted": True,
                        "elapsed_seconds": time.perf_counter() - started_at,
                    }
            else:
                time.sleep(retry_delay)

    manifest_entries.extend({
        **entry["manifest_context"],
        "status": "failed",
        "attempt": retry_count,
        "bytes": 0,
        "error": last_error or "AI Search document indexing failed.",
    } for entry in pending_entries)
    return {
        "copied": copied_count,
        "created": created_count,
        "updated": updated_count,
        "failed": len(pending_entries),
        "bytes": accepted_bytes,
        "attempt": retry_count,
        "manifest_entries": manifest_entries,
        "elapsed_seconds": time.perf_counter() - started_at,
        "error": last_error or "AI Search document indexing failed.",
    }


def _copy_ai_search_to_target(
    settings,
    migration_plan,
    job,
    migration_state,
    provenance_context,
    target_search_write_fence=None,
):
    copied = []
    if not migration_plan.get("include_ai_search"):
        return copied
    search_mappings = [
        ("users", "user_id", DATA_MANAGEMENT_SEARCH_ARTIFACTS[0]),
        ("groups", "group_id", DATA_MANAGEMENT_SEARCH_ARTIFACTS[1]),
        ("public_workspaces", "public_workspace_id", DATA_MANAGEMENT_SEARCH_ARTIFACTS[2]),
    ]
    parallel_operations = _get_migration_parallel_operations(settings)
    retry_count = _get_migration_retry_count(settings)
    migration_mode = _safe_text(
        (provenance_context or {}).get("migration_mode"),
        DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    )
    batch_size = min(50, DATA_MANAGEMENT_MIGRATION_BATCH_SIZE)
    search_page_size = min(
        DATA_MANAGEMENT_SEARCH_KEYSET_PAGE_SIZE,
        max(batch_size, batch_size * parallel_operations),
    )
    refuse_groups_being_archived = _groups_being_archived_guard(settings, _migration_group_ids(migration_plan))
    gate_container = None
    gate_fence = None
    if isinstance(target_search_write_fence, tuple) and len(target_search_write_fence) == 2:
        gate_container, gate_fence = target_search_write_fence

    def renew_target_search_write_fence():
        if gate_container is None or gate_fence is None:
            return
        renew_data_management_search_write_fence(
            gate_container,
            gate_fence,
            _get_target_search_write_fence_lease_seconds(settings),
        )

    for target_type, field_name, artifact in search_mappings:
        selection = migration_plan.get(target_type) or {}
        if selection.get("mode") == "none" or not selection.get("include_documents"):
            continue
        source_client = CLIENTS.get(artifact["client_key"])
        if not source_client:
            copied.append({"name": artifact["name"], "type": "ai_search_documents", "status": "skipped", "warning": "Source AI Search client is not initialized."})
            continue
        resource_name = f"ai_search:{target_type}:{artifact['index_name']}"
        completed_resource = migration_state.get("resources", {}).get(resource_name)
        if is_migration_resource_completed(migration_state, resource_name):
            previous_result = completed_resource.get("result") if isinstance(completed_resource, dict) else {}
            copied.append({
                "name": artifact["name"],
                "type": "ai_search_documents",
                "target_type": target_type,
                "index_name": artifact["index_name"],
                "status": "checkpoint_completed",
                **(previous_result if isinstance(previous_result, dict) else {}),
            })
            continue

        index_status = _ensure_target_search_index(settings, artifact["index_name"], artifact["schema_file"])
        target_client = _get_target_search_client(settings, artifact["index_name"])
        search_filters = _build_search_scope_filter_batches(field_name, selection)
        resource = start_migration_resource(migration_state, resource_name)
        resource_started_at = resource.get("attempt_started_at") or resource.get("started_at")
        previous_progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
        previous_cursor = previous_progress.get("keyset_cursor")
        previous_cursor = previous_cursor if isinstance(previous_cursor, dict) else {}
        copied_count = _safe_int(previous_progress.get("copied_count"), default=0, minimum=0)
        skipped_count = _safe_int(previous_progress.get("skipped_count"), default=0, minimum=0)
        prior_failed_count = _safe_int(previous_progress.get("failed_count"), default=0, minimum=0)
        failed_count = 0
        collision_count = _safe_int(previous_progress.get("collision_count"), default=0, minimum=0)
        destination_provenance_skip_count = _safe_int(
            previous_progress.get("destination_provenance_skip_count"),
            default=0,
            minimum=0,
        )
        byte_count = _safe_int(previous_progress.get("bytes"), default=0, minimum=0)
        source_read_count = _safe_int(previous_progress.get("source_read_count"), default=0, minimum=0)
        created_count = _safe_int(previous_progress.get("created_count"), default=0, minimum=0)
        updated_count = _safe_int(previous_progress.get("updated_count"), default=0, minimum=0)
        unchanged_count = _safe_int(previous_progress.get("unchanged_count"), default=0, minimum=0)
        retry_attempt_count = _safe_int(previous_progress.get("retry_attempt_count"), default=0, minimum=0)
        checkpoint_count = _safe_int(previous_progress.get("checkpoint_count"), default=0, minimum=0)
        cursor_scope_batch_index = _safe_int(
            previous_cursor.get("scope_batch_index"),
            default=0,
            minimum=0,
            maximum=len(search_filters),
        )
        cursor_last_id = _safe_text(previous_cursor.get("last_id"))
        errors = []
        append_manifest, flush_manifest = _create_migration_manifest_writer(
            job.get("id"),
            resource_name,
        )
        transfer_cancel_event = Event()

        def persist_progress(allow_cancel_requested=False):
            renew_target_search_write_fence()
            flush_manifest()
            progress = build_transfer_metrics(
                resource_started_at,
                copied_count=copied_count,
                skipped_count=skipped_count,
                failed_count=failed_count,
                byte_count=byte_count,
            )
            progress.update({
                "parallel_operations": parallel_operations,
                "batch_size": batch_size,
                "retry_count": retry_count,
                "destination_provenance_skip_count": destination_provenance_skip_count,
                "collision_count": collision_count,
                "source_read_count": source_read_count,
                "destination_accepted_count": copied_count,
                "destination_failed_count": failed_count,
                "prior_failed_count": prior_failed_count,
                "retry_attempt_count": retry_attempt_count,
                "checkpoint_count": checkpoint_count,
                "migration_mode": migration_mode,
                "baseline_source_cutoff_at": _safe_text(
                    (provenance_context or {}).get("baseline_source_cutoff_at")
                ),
                "created_count": created_count,
                "updated_count": updated_count,
                "unchanged_count": unchanged_count,
                "keyset_cursor": {
                    "scope_batch_index": cursor_scope_batch_index,
                    "scope_batch_count": len(search_filters),
                    "last_id": cursor_last_id,
                },
            })
            return _persist_migration_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                progress,
                f"Migrating AI Search index {artifact['index_name']}",
                allow_cancel_requested=allow_cancel_requested,
            )

        def persist_heartbeat():
            result = _persist_migration_heartbeat(
                job,
                settings,
                f"Waiting for AI Search uploads to {artifact['index_name']}",
            )
            renew_target_search_write_fence()
            return result

        def persist_stopped_results():
            return persist_progress(allow_cancel_requested=True)

        def prepare_upload_batch(source_batch):
            nonlocal collision_count
            source_ids = [_safe_text(document.get("id")) for document in source_batch]
            if any(not document_id for document_id in source_ids):
                raise DataManagementSettingsValidationError(
                    f"Source AI Search index '{artifact['index_name']}' contains a document without an ID."
                )
            _assert_migration_job_lease(job)
            refuse_groups_being_archived()
            renew_target_search_write_fence()
            target_documents = _get_target_search_documents_by_ids(
                target_client,
                source_ids,
            )
            upload_documents = []
            upload_dispositions = []
            upload_manifest_contexts = []
            deferred_outcomes = {
                "skipped_count": 0,
                "unchanged_count": 0,
                "destination_provenance_skip_count": 0,
                "manifest_entries": [],
            }
            for source_document, source_document_id in zip(source_batch, source_ids):
                source_hash = _build_search_source_hash(source_document)
                manifest_context = {
                    "service": "ai_search",
                    "resource_name": resource_name,
                    "target_type": target_type,
                    "source_identity": _hash_migration_manifest_identity(
                        artifact["index_name"],
                        source_document_id,
                    ),
                    "destination_identity": _hash_migration_manifest_identity(
                        "destination",
                        artifact["index_name"],
                        source_document_id,
                    ),
                    "source_hash": source_hash,
                    "_locator": {
                        "service": "ai_search",
                        "resource_name": resource_name,
                        "target_type": target_type,
                        "document_id": source_document_id,
                        "index_name": artifact["index_name"],
                    },
                }
                try:
                    disposition = _classify_target_search_document(
                        target_documents.get(source_document_id),
                        provenance_context,
                        artifact["index_name"],
                        migration_mode=migration_mode,
                        source_hash=source_hash,
                    )
                except DataManagementSettingsValidationError:
                    collision_count += 1
                    raise
                if disposition in {"unchanged", "resume_verified"}:
                    if disposition == "unchanged":
                        deferred_outcomes["skipped_count"] += 1
                        deferred_outcomes["unchanged_count"] += 1
                    deferred_outcomes["destination_provenance_skip_count"] += 1
                    deferred_outcomes["manifest_entries"].append({
                        **manifest_context,
                        "status": disposition,
                    })
                    continue
                upload_documents.append(add_search_migration_provenance(
                    copy.deepcopy(source_document),
                    provenance_context,
                    source_hash=source_hash,
                ))
                upload_dispositions.append(disposition)
                upload_manifest_contexts.append(manifest_context)
            return (
                upload_documents,
                upload_dispositions,
                upload_manifest_contexts,
                deferred_outcomes,
            )

        def consume_batch_result(batch_result):
            nonlocal copied_count, failed_count, byte_count, retry_attempt_count
            nonlocal created_count, updated_count
            copied_count += batch_result.get("copied", 0)
            created_count += batch_result.get("created", 0)
            updated_count += batch_result.get("updated", 0)
            failed_count += batch_result.get("failed", 0)
            byte_count += batch_result.get("bytes", 0)
            retry_attempt_count += max(0, _safe_int(batch_result.get("attempt"), default=1) - 1)
            if batch_result.get("error"):
                errors.append(batch_result["error"])
            for manifest_entry in batch_result.get("manifest_entries") or []:
                append_manifest(manifest_entry)

        def consume_batch_future(batch_result, _context):
            consume_batch_result(batch_result)

        try:
            with ThreadPoolExecutor(max_workers=parallel_operations) as executor:
                for scope_batch_index, search_filter in enumerate(search_filters):
                    if scope_batch_index < cursor_scope_batch_index:
                        continue
                    last_id = cursor_last_id if scope_batch_index == cursor_scope_batch_index else ""
                    for source_page, page_last_id in _iter_search_document_pages(
                        source_client,
                        search_filter=search_filter,
                        page_size=search_page_size,
                        last_id=last_id,
                    ):
                        page_failed_count = failed_count
                        pending_batches = []
                        page_outcomes = {
                            "skipped_count": 0,
                            "unchanged_count": 0,
                            "destination_provenance_skip_count": 0,
                            "manifest_entries": [],
                        }
                        for offset in range(0, len(source_page), batch_size):
                            source_batch = []
                            source_batch.extend(source_page[offset:offset + batch_size])
                            if not source_batch:
                                continue
                            (
                                upload_documents,
                                upload_dispositions,
                                upload_manifest_contexts,
                                deferred_outcomes,
                            ) = prepare_upload_batch(source_batch)
                            for outcome_field in (
                                "skipped_count",
                                "unchanged_count",
                                "destination_provenance_skip_count",
                            ):
                                page_outcomes[outcome_field] += deferred_outcomes[outcome_field]
                            page_outcomes["manifest_entries"].extend(
                                deferred_outcomes["manifest_entries"]
                            )
                            if upload_documents:
                                pending_batches.append(executor.submit(
                                    _upload_search_migration_batch,
                                    target_client,
                                    upload_documents,
                                    retry_count,
                                    upload_dispositions,
                                    upload_manifest_contexts,
                                    transfer_cancel_event,
                                    provenance_context=provenance_context,
                                    index_name=artifact["index_name"],
                                    migration_mode=migration_mode,
                                ))
                            if len(pending_batches) < parallel_operations:
                                continue
                            _drain_migration_futures_with_heartbeat(
                                {future: None for future in pending_batches},
                                consume_batch_future,
                                persist_heartbeat,
                                transfer_cancel_event,
                                persist_stopped_results=persist_stopped_results,
                            )
                            pending_batches = []
                        _drain_migration_futures_with_heartbeat(
                            {future: None for future in pending_batches},
                            consume_batch_future,
                            persist_heartbeat,
                            transfer_cancel_event,
                            persist_stopped_results=persist_stopped_results,
                        )

                        if failed_count > page_failed_count:
                            migration_state = persist_progress()
                            migration_state = _fail_migration_resource_checkpoint(
                                job,
                                migration_state,
                                settings,
                                resource_name,
                                "; ".join(errors[:3]) or "AI Search document indexing failed.",
                            )
                            raise RuntimeError(
                                f"AI Search migration failed for index '{artifact['index_name']}' "
                                "before its keyset cursor could advance."
                            )

                        source_read_count += len(source_page)
                        skipped_count += page_outcomes["skipped_count"]
                        unchanged_count += page_outcomes["unchanged_count"]
                        destination_provenance_skip_count += page_outcomes[
                            "destination_provenance_skip_count"
                        ]
                        for manifest_entry in page_outcomes["manifest_entries"]:
                            append_manifest(manifest_entry)
                        cursor_scope_batch_index = scope_batch_index
                        cursor_last_id = page_last_id
                        checkpoint_count += 1
                        migration_state = persist_progress()

                    cursor_scope_batch_index = scope_batch_index + 1
                    cursor_last_id = ""
                    checkpoint_count += 1
                    migration_state = persist_progress()

            result = build_transfer_metrics(
                resource_started_at,
                copied_count=copied_count,
                skipped_count=skipped_count,
                failed_count=failed_count,
                byte_count=byte_count,
            )
            flush_manifest()
            result.update({
                "name": artifact["name"],
                "type": "ai_search_documents",
                "target_type": target_type,
                "index_name": artifact["index_name"],
                "scope_filter_batch_count": len(search_filters),
                "index_status": index_status,
                "parallel_operations": parallel_operations,
                "batch_size": batch_size,
                "search_page_size": search_page_size,
                "retry_count": retry_count,
                "destination_provenance_skip_count": destination_provenance_skip_count,
                "collision_count": collision_count,
                "source_read_count": source_read_count,
                "destination_accepted_count": copied_count,
                "destination_failed_count": failed_count,
                "prior_failed_count": prior_failed_count,
                "retry_attempt_count": retry_attempt_count,
                "checkpoint_count": checkpoint_count,
                "migration_mode": migration_mode,
                "baseline_source_cutoff_at": _safe_text(
                    (provenance_context or {}).get("baseline_source_cutoff_at")
                ),
                "created_count": created_count,
                "updated_count": updated_count,
                "unchanged_count": unchanged_count,
                "keyset_cursor": {
                    "scope_batch_index": len(search_filters),
                    "scope_batch_count": len(search_filters),
                    "last_id": "",
                    "completed": True,
                },
            })
            if failed_count:
                migration_state = _fail_migration_resource_checkpoint(
                    job,
                    migration_state,
                    settings,
                    resource_name,
                    "; ".join(errors[:3]) or "AI Search document indexing failed.",
                )
                raise RuntimeError(
                    f"AI Search migration failed for index '{artifact['index_name']}' after {failed_count} document failure(s)."
                )
            migration_state = _complete_migration_resource_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                result,
                f"Completed AI Search index {artifact['index_name']}",
            )
            copied.append(result)
        except (DataManagementMigrationCanceledError, DataManagementMigrationLeaseLostError):
            flush_manifest()
            raise
        except Exception as exc:
            flush_manifest()
            if not failed_count:
                migration_state = _fail_migration_resource_checkpoint(
                    job,
                    migration_state,
                    settings,
                    resource_name,
                    str(exc),
                )
            raise
    return copied


def _get_target_enhanced_citations_blob_client(settings):
    auth_type = _safe_text((settings or {}).get("target_enhanced_citations_storage_authentication_type"), "managed_identity")
    if auth_type == "connection_string":
        connection_string = _safe_text((settings or {}).get("target_enhanced_citations_storage_connection_string"))
        if not connection_string:
            raise ValueError("Destination Enhanced Citations storage connection string is required when migrating source document blobs.")
        return BlobServiceClient.from_connection_string(connection_string)
    blob_endpoint = _safe_text((settings or {}).get("target_enhanced_citations_storage_blob_endpoint"))
    if not blob_endpoint:
        raise ValueError("Destination Enhanced Citations Blob endpoint is required when migrating source document blobs.")
    return BlobServiceClient(account_url=blob_endpoint, credential=DefaultAzureCredential())


def _document_blob_reference(document_item):
    if not isinstance(document_item, dict):
        return None
    container_name = document_item.get("blob_container") or _blob_container_for_document(document_item)
    blob_path = document_item.get("blob_path") or document_item.get("archived_blob_path")
    if not container_name or not blob_path:
        return None
    return container_name, blob_path


def _document_migration_scope_hash(document_item):
    if not isinstance(document_item, dict):
        return ""
    for scope_type, field_name in (
        ("public_workspaces", "public_workspace_id"),
        ("groups", "group_id"),
        ("users", "user_id"),
    ):
        scope_id = _safe_text(document_item.get(field_name))
        if scope_id:
            encoded = f"{scope_type}:{scope_id}".encode("utf-8")
            return hashlib.sha256(encoded).hexdigest()
    return ""


def _blob_container_for_document(document_item):
    if document_item.get("public_workspace_id"):
        return app_config.storage_account_public_documents_container_name
    if document_item.get("group_id"):
        return app_config.storage_account_group_documents_container_name
    return app_config.storage_account_user_documents_container_name


def _iter_selected_document_records_for_blob_migration(migration_plan, source_cutoff_epoch=None):
    for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPE_ORDER:
        selection = migration_plan.get(target_type) or {}
        if selection.get("mode") == "none" or not selection.get("include_documents"):
            continue
        container_definition = next(
            (
                definition
                for definition in data_management_migration_cosmos_containers(target_type)
                if definition.get("documents")
            ),
            None,
        )
        if not container_definition:
            continue
        for document in _iter_selected_cosmos_records(
            container_definition,
            selection,
            source_cutoff_epoch=source_cutoff_epoch,
        ) or []:
            yield document
            if screening_active() and "content_screening" in document:
                yield from _iter_screening_blob_migration_records(document)


def _iter_screening_blob_migration_records(document):
    """Discover only this revision's private artifacts for privileged migration."""
    # Keep the optional screening adapter out of ordinary blob enumeration.
    from content_screening.contracts import subject_from_document
    from content_screening.storage import revision_prefix

    client = _get_source_blob_service_client()
    if client is None:
        raise DataManagementSettingsValidationError("Screening artifact storage is unavailable.")
    container_name = getattr(app_config, "storage_account_content_screening_container_name", "content-screening")
    container = client.get_container_client(container_name)
    properties = container.get_container_properties()
    public_access = properties.get("public_access") if isinstance(properties, dict) else getattr(properties, "public_access", None)
    if public_access:
        raise DataManagementSettingsValidationError("Screening artifact storage must be private.")
    prefix = revision_prefix(subject_from_document(document))
    for blob in container.list_blobs(name_starts_with=prefix):
        name = blob.get("name") if isinstance(blob, dict) else getattr(blob, "name", None)
        if not isinstance(name, str) or not re.fullmatch(
            f"{re.escape(prefix)}[0-9a-f]{{64}}/[0-9a-f]{{64}}/(manifest|part-[0-9]{{4}})", name,
        ):
            raise DataManagementSettingsValidationError("A screening artifact path is invalid.")
        yield {**document, "blob_container": container_name, "blob_path": name, "archived_blob_path": None}


def _get_blob_properties_or_none(blob_client):
    try:
        return blob_client.get_blob_properties()
    except ResourceNotFoundError:
        return None
    except Exception as exc:
        if getattr(exc, "status_code", None) == 404:
            return None
        raise


def _get_blob_content_md5(blob_properties):
    content_settings = getattr(blob_properties, "content_settings", None)
    content_md5 = getattr(content_settings, "content_md5", None)
    if isinstance(content_md5, (bytes, bytearray)):
        return base64.b64encode(bytes(content_md5)).decode("ascii")
    return _safe_text(content_md5)


def _build_blob_source_fingerprint(blob_properties):
    """Build stable source content and version markers from service properties."""
    content_md5 = _get_blob_content_md5(blob_properties)
    last_modified = getattr(blob_properties, "last_modified", None)
    if isinstance(last_modified, datetime):
        last_modified = last_modified.astimezone(timezone.utc).isoformat()
    version_payload = {
        "etag": _safe_text(getattr(blob_properties, "etag", None)),
        "last_modified": _safe_text(last_modified),
        "size": _safe_int(getattr(blob_properties, "size", 0), default=0, minimum=0),
        "blob_type": _safe_text(getattr(blob_properties, "blob_type", None)),
    }
    encoded = json.dumps(
        version_payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    source_hash = f"md5:{content_md5}" if content_md5 else ""
    source_version = f"sha256:{hashlib.sha256(encoded).hexdigest()}"
    return source_hash, source_version


def _get_source_blob_tags(source_blob_client, source_properties):
    source_tags = getattr(source_properties, "tags", None)
    if isinstance(source_tags, dict):
        return source_tags
    if _safe_int(getattr(source_properties, "tag_count", 0), default=0, minimum=0) <= 0:
        return None
    get_blob_tags = getattr(source_blob_client, "get_blob_tags", None)
    if not callable(get_blob_tags):
        return None
    tags = get_blob_tags()
    return tags if isinstance(tags, dict) else None


def _classify_target_blob(
    target_properties,
    provenance_context,
    migration_mode,
    source_hash,
    source_version,
):
    if target_properties is None:
        return "create"
    target_provenance = get_blob_migration_provenance(
        getattr(target_properties, "metadata", None)
    )
    if (
        _safe_text(target_provenance.get("migrationId")) ==
        _safe_text((provenance_context or {}).get("migration_id")) and
        _safe_text(target_provenance.get("status")).lower() == "pending"
    ):
        return "update"
    if is_successful_migration_record(target_provenance):
        if (
            _safe_text(target_provenance.get("migrationId")) ==
            _safe_text((provenance_context or {}).get("migration_id"))
        ):
            if migration_record_matches_source(
                target_provenance,
                source_hash=source_hash,
                source_version=source_version,
            ):
                return "resume_verified"
            return "update"
        if migration_mode == DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY:
            return "unchanged"
        if migration_record_matches_source(
            target_provenance,
            source_hash=source_hash,
            source_version=source_version,
        ):
            return "unchanged"
        return "update"
    return "collision"


def _build_pending_blob_migration_metadata(
    source_metadata,
    provenance_context,
    source_hash,
    source_version,
    scope_hash,
):
    metadata = merge_blob_migration_metadata(
        source_metadata,
        provenance_context,
        source_hash=source_hash,
        source_version=source_version,
        scope_hash=scope_hash,
    )
    metadata[BLOB_MIGRATION_STATUS_METADATA_KEY] = "pending"
    return metadata


def _iter_migration_blob_chunks(
    source_download,
    progress_callback=None,
    cancel_event=None,
):
    for chunk in source_download.chunks():
        if cancel_event is not None and cancel_event.is_set():
            raise DataManagementMigrationCanceledError(
                "Blob transfer stopped after migration cancellation or lease loss."
            )
        if progress_callback:
            progress_callback(len(chunk))
        yield chunk
    if cancel_event is not None and cancel_event.is_set():
        raise DataManagementMigrationCanceledError(
            "Blob transfer stopped after migration cancellation or lease loss."
        )


def _copy_source_blob_migration_record(
    source_blob_client,
    target_blob_client,
    provenance_context,
    retry_count,
    scope_hash="",
    progress_callback=None,
    cancel_event=None,
):
    """Stream one blob to the target and stamp metadata only on success."""
    try:
        source_properties = source_blob_client.get_blob_properties()
    except ResourceNotFoundError:
        return {"status": "missing", "bytes": 0}

    migration_mode = _safe_text(
        (provenance_context or {}).get("migration_mode"),
        DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    )
    source_hash, source_version = _build_blob_source_fingerprint(source_properties)
    existing_target_properties = _get_blob_properties_or_none(target_blob_client)
    disposition = _classify_target_blob(
        existing_target_properties,
        provenance_context,
        migration_mode,
        source_hash,
        source_version,
    )
    if disposition in {"unchanged", "resume_verified"}:
        return {
            "status": disposition,
            "bytes": 0,
            "source_hash": source_hash,
            "source_version": source_version,
        }
    if disposition == "collision":
        return {
            "status": "collision",
            "bytes": 0,
            "error": "Destination blob exists without successful migration provenance.",
        }

    source_metadata = getattr(source_properties, "metadata", None) or {}
    pending_metadata = _build_pending_blob_migration_metadata(
        source_metadata,
        provenance_context,
        source_hash,
        source_version,
        scope_hash,
    )
    destination_metadata = merge_blob_migration_metadata(
        source_metadata,
        provenance_context,
        source_hash=source_hash,
        source_version=source_version,
        scope_hash=scope_hash,
    )
    source_size = _safe_int(getattr(source_properties, "size", 0), default=0, minimum=0)
    content_settings = getattr(source_properties, "content_settings", None)
    source_tags = _get_source_blob_tags(source_blob_client, source_properties)
    source_blob_tier = getattr(source_properties, "blob_tier", None)
    source_blob_type = getattr(source_properties, "blob_type", None)
    source_etag = _safe_text(getattr(source_properties, "etag", None))
    started_at = time.perf_counter()
    last_error = ""

    for attempt in range(1, retry_count + 1):
        try:
            if progress_callback:
                progress_callback(0, reset=True)
            if cancel_event is not None and cancel_event.is_set():
                raise DataManagementMigrationCanceledError(
                    "Blob transfer stopped after migration cancellation or lease loss."
                )
            download_kwargs = {
                "max_concurrency": 1,
                "timeout": DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS,
            }
            if source_etag:
                download_kwargs.update({
                    "etag": source_etag,
                    "match_condition": MatchConditions.IfNotModified,
                })
            source_download = source_blob_client.download_blob(**download_kwargs)
            upload_kwargs = {
                "data": _iter_migration_blob_chunks(
                    source_download,
                    progress_callback=progress_callback,
                    cancel_event=cancel_event,
                ),
                "length": source_size,
                "overwrite": disposition == "update",
                "metadata": pending_metadata,
                "content_settings": content_settings,
                "max_concurrency": 1,
                "timeout": DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS,
            }
            if source_tags is not None:
                upload_kwargs["tags"] = source_tags
            if source_blob_tier is not None:
                upload_kwargs["standard_blob_tier"] = source_blob_tier
            if source_blob_type is not None:
                upload_kwargs["blob_type"] = source_blob_type
            if disposition == "update" and existing_target_properties is not None:
                target_etag = getattr(existing_target_properties, "etag", None)
                if target_etag:
                    upload_kwargs["etag"] = target_etag
                    upload_kwargs["match_condition"] = MatchConditions.IfNotModified
            target_blob_client.upload_blob(**upload_kwargs)
            destination_properties = _get_blob_properties_or_none(target_blob_client)
            destination_size = _safe_int(
                getattr(destination_properties, "size", source_size),
                default=source_size,
                minimum=0,
            )
            destination_md5 = _get_blob_content_md5(destination_properties)
            if destination_size != source_size or (
                source_hash and destination_md5 and source_hash != f"md5:{destination_md5}"
            ):
                raise RuntimeError(
                    "Destination blob verification did not match the source content properties."
                )
            current_source_properties = source_blob_client.get_blob_properties()
            current_source_etag = _safe_text(getattr(current_source_properties, "etag", None))
            if source_etag and current_source_etag != source_etag:
                raise RuntimeError("Source blob changed while it was being transferred.")
            destination_etag = _safe_text(getattr(destination_properties, "etag", None))
            set_metadata_kwargs = {"metadata": destination_metadata}
            if destination_etag:
                set_metadata_kwargs.update({
                    "etag": destination_etag,
                    "match_condition": MatchConditions.IfNotModified,
                })
            target_blob_client.set_blob_metadata(**set_metadata_kwargs)
            return {
                "status": "updated" if disposition == "update" else "copied",
                "bytes": source_size,
                "attempt": attempt,
                "source_size": source_size,
                "destination_size": destination_size,
                "source_hash": source_hash,
                "source_version": source_version,
                "elapsed_seconds": time.perf_counter() - started_at,
            }
        except Exception as exc:
            if isinstance(exc, (DataManagementMigrationCanceledError, DataManagementMigrationLeaseLostError)):
                raise
            last_error = str(exc)[:500]
            status_code = getattr(exc, "status_code", None)
            if isinstance(exc, ResourceExistsError) or status_code in {409, 412}:
                concurrent_target_properties = _get_blob_properties_or_none(target_blob_client)
                concurrent_disposition = _classify_target_blob(
                    concurrent_target_properties,
                    provenance_context,
                    migration_mode,
                    source_hash,
                    source_version,
                )
                if concurrent_disposition in {"unchanged", "resume_verified"}:
                    return {"status": concurrent_disposition, "bytes": 0}
                if concurrent_disposition == "update":
                    disposition = "update"
                    existing_target_properties = concurrent_target_properties
                    continue
                if concurrent_disposition == "collision":
                    return {
                        "status": "collision",
                        "bytes": 0,
                        "error": "Destination blob changed without migration ownership during this migration.",
                    }
            retryable = status_code in {408, 429, 500, 503} or status_code is None
            if not retryable or attempt >= retry_count:
                break
            time.sleep(min(30, 2 ** (attempt - 1)))

    if disposition == "create":
        failed_target_properties = _get_blob_properties_or_none(target_blob_client)
        failed_provenance = get_blob_migration_provenance(
            getattr(failed_target_properties, "metadata", None)
        ) if failed_target_properties else {}
        if (
            _safe_text(failed_provenance.get("migrationId")) ==
            _safe_text((provenance_context or {}).get("migration_id")) and
            _safe_text(failed_provenance.get("status")).lower() == "pending"
        ):
            delete_kwargs = {}
            failed_etag = _safe_text(getattr(failed_target_properties, "etag", None))
            if failed_etag:
                delete_kwargs.update({
                    "etag": failed_etag,
                    "match_condition": MatchConditions.IfNotModified,
                })
            try:
                target_blob_client.delete_blob(**delete_kwargs)
            except Exception:
                pass  # Best-effort cleanup of a failed copy; the failure is already recorded.

    return {
        "status": "failed",
        "bytes": 0,
        "attempt": retry_count,
        "elapsed_seconds": time.perf_counter() - started_at,
        "error": last_error or "Source blob copy failed.",
    }


def _copy_source_blobs_to_target(settings, migration_plan, job, migration_state, provenance_context):
    if not migration_plan.get("include_source_blobs"):
        return []
    source_client = _get_source_blob_service_client()
    if not source_client:
        return [{"name": "source_blobs", "type": "source_blobs", "status": "skipped", "warning": "Source Enhanced Citations storage is not configured."}]

    resource_name = "source_blobs:selected_documents"
    completed_resource = migration_state.get("resources", {}).get(resource_name)
    if is_migration_resource_completed(migration_state, resource_name):
        previous_result = completed_resource.get("result") if isinstance(completed_resource, dict) else {}
        return [{
            "name": "source_blobs",
            "type": "source_blobs",
            "status": "checkpoint_completed",
            **(previous_result if isinstance(previous_result, dict) else {}),
        }]

    refuse_groups_being_archived = _groups_being_archived_guard(settings, _migration_group_ids(migration_plan))
    target_client = _get_target_enhanced_citations_blob_client(settings)
    resource = start_migration_resource(migration_state, resource_name)
    resource_started_at = resource.get("attempt_started_at") or resource.get("started_at")
    source_cutoff = _parse_iso_datetime(migration_state.get("source_cutoff_at"))
    source_cutoff_epoch = int(source_cutoff.timestamp()) if source_cutoff else None
    parallel_operations = _get_migration_parallel_operations(settings)
    retry_count = _get_migration_retry_count(settings)
    migration_mode = _safe_text(
        (provenance_context or {}).get("migration_mode"),
        DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    )
    previous_progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
    copied_count = _safe_int(previous_progress.get("copied_count"), default=0, minimum=0)
    skipped_count = _safe_int(previous_progress.get("skipped_count"), default=0, minimum=0)
    prior_failed_count = _safe_int(previous_progress.get("failed_count"), default=0, minimum=0)
    prior_collision_count = _safe_int(previous_progress.get("collision_count"), default=0, minimum=0)
    prior_missing_count = _safe_int(previous_progress.get("missing_count"), default=0, minimum=0)
    failed_count = 0
    collision_count = 0
    missing_count = 0
    not_applicable_count = _safe_int(previous_progress.get("not_applicable_count"), default=0, minimum=0)
    created_count = _safe_int(previous_progress.get("created_count"), default=0, minimum=0)
    updated_count = _safe_int(previous_progress.get("updated_count"), default=0, minimum=0)
    unchanged_count = _safe_int(previous_progress.get("unchanged_count"), default=0, minimum=0)
    retry_attempt_count = _safe_int(previous_progress.get("retry_attempt_count"), default=0, minimum=0)
    byte_count = _safe_int(previous_progress.get("bytes"), default=0, minimum=0)
    container_stats = {}
    errors = []
    append_manifest, flush_manifest = _create_migration_manifest_writer(
        job.get("id"),
        resource_name,
    )
    transfer_progress = {}
    transfer_progress_lock = Lock()
    transfer_cancel_event = Event()

    def persist_progress(message="Migrating selected source document blobs"):
        nonlocal migration_state
        flush_manifest()
        with transfer_progress_lock:
            in_flight_bytes = sum(transfer_progress.values())
        progress = build_transfer_metrics(
            resource_started_at,
            copied_count=copied_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            byte_count=byte_count,
        )
        progress.update({
            "missing_count": missing_count,
            "not_applicable_count": not_applicable_count,
            "parallel_operations": parallel_operations,
            "retry_count": retry_count,
            "collision_count": collision_count,
            "migration_mode": migration_mode,
            "baseline_source_cutoff_at": _safe_text(
                (provenance_context or {}).get("baseline_source_cutoff_at")
            ),
            "created_count": created_count,
            "updated_count": updated_count,
            "unchanged_count": unchanged_count,
            "retry_attempt_count": retry_attempt_count,
            "prior_failed_count": prior_failed_count,
            "prior_collision_count": prior_collision_count,
            "prior_missing_count": prior_missing_count,
            "in_flight_bytes": in_flight_bytes,
            "observed_bytes": byte_count + in_flight_bytes,
            "observed_bytes_per_second": round(
                (byte_count + in_flight_bytes) /
                max(0.001, float(progress.get("elapsed_seconds") or 0.001)),
                3,
            ),
            "active_transfer_count": len(transfer_progress),
        })
        migration_state = _persist_migration_checkpoint(
            job,
            migration_state,
            settings,
            resource_name,
            progress,
            message,
        )
        return migration_state

    def make_transfer_progress_callback(reference_key):
        def report_progress(byte_delta, reset=False):
            with transfer_progress_lock:
                if reset:
                    transfer_progress[reference_key] = 0
                else:
                    transfer_progress[reference_key] = (
                        transfer_progress.get(reference_key, 0) +
                        _safe_int(byte_delta, default=0, minimum=0)
                    )
        return report_progress

    def consume_copy_future(result_container_name, reference_key, future):
        nonlocal copied_count, skipped_count, failed_count, collision_count, missing_count, byte_count
        nonlocal created_count, updated_count, unchanged_count, retry_attempt_count
        with transfer_progress_lock:
            transfer_progress.pop(reference_key, None)
        copy_result = future.result()
        artifact = container_stats[result_container_name]
        artifact["blob_count"] += 1
        status = copy_result.get("status")
        retry_attempt_count += max(0, _safe_int(copy_result.get("attempt"), default=1) - 1)
        if status in {"copied", "updated"}:
            copied_count += 1
            if status == "updated":
                updated_count += 1
                artifact["updated_count"] += 1
            else:
                created_count += 1
                artifact["created_count"] += 1
            byte_count += copy_result.get("bytes", 0)
            artifact["copied_count"] += 1
            artifact["bytes"] += copy_result.get("bytes", 0)
        elif status in {"unchanged", "resume_verified"}:
            if status == "unchanged":
                skipped_count += 1
                unchanged_count += 1
            artifact["skipped_count"] += 1
            if status == "unchanged":
                artifact["unchanged_count"] += 1
        elif status == "missing":
            missing_count += 1
            artifact["missing_count"] += 1
        else:
            failed_count += 1
            if status == "collision":
                collision_count += 1
                artifact["collision_count"] += 1
            artifact["failed_count"] += 1
            errors.append(copy_result.get("error", "Source blob copy failed."))
        append_manifest({
            "service": "source_blobs",
            "resource_name": resource_name,
            "source_identity": _hash_migration_manifest_identity(
                "source",
                result_container_name,
                reference_key.split("\n", 1)[-1],
            ),
            "destination_identity": _hash_migration_manifest_identity(
                "destination",
                result_container_name,
                reference_key.split("\n", 1)[-1],
            ),
            "status": status,
            "attempt": copy_result.get("attempt"),
            "bytes": copy_result.get("bytes", 0),
            "source_version": copy_result.get("source_version"),
            "source_hash": copy_result.get("source_hash"),
            "error": copy_result.get("error"),
            "_locator": {
                "service": "source_blobs",
                "resource_name": resource_name,
                "container_name": result_container_name,
                "blob_name": reference_key.split("\n", 1)[-1],
            },
        })

    def process_pending_copies(pending_copies):
        pending_by_future = {
            future: (result_container_name, reference_key)
            for result_container_name, reference_key, future in pending_copies
        }
        last_heartbeat = 0.0
        while pending_by_future:
            completed_futures, _pending_futures = wait(
                set(pending_by_future),
                timeout=1.0,
                return_when=FIRST_COMPLETED,
            )
            for future in completed_futures:
                result_container_name, reference_key = pending_by_future.pop(future)
                consume_copy_future(result_container_name, reference_key, future)
            now = time.monotonic()
            if pending_by_future and now - last_heartbeat >= 2.0:
                try:
                    persist_progress("Migrating source blobs; worker heartbeat renewed")
                except (DataManagementMigrationCanceledError, DataManagementMigrationLeaseLostError):
                    transfer_cancel_event.set()
                    for future in pending_by_future:
                        future.cancel()
                    raise
                last_heartbeat = now

    try:
        pending_copies = []
        pending_reference_keys = set()
        with ThreadPoolExecutor(max_workers=parallel_operations) as executor:
            for document in _iter_selected_document_records_for_blob_migration(
                migration_plan,
                source_cutoff_epoch=source_cutoff_epoch,
            ):
                reference = _document_blob_reference(document)
                if not reference:
                    not_applicable_count += 1
                    append_manifest({
                        "service": "source_blobs",
                        "resource_name": resource_name,
                        "source_identity": _hash_migration_manifest_identity(
                            "no-source-blob",
                            document.get("id"),
                        ),
                        "status": "not_applicable",
                        "_locator": {
                            "service": "source_blobs",
                            "resource_name": resource_name,
                            "document_id": document.get("id"),
                        },
                    })
                    continue
                container_name, blob_path = reference
                reference_key = f"{container_name}\n{blob_path}"
                if reference_key in pending_reference_keys:
                    continue
                container_stats.setdefault(container_name, {
                    "name": container_name,
                    "type": "source_blob_container",
                    "container_name": container_name,
                    "blob_count": 0,
                    "copied_count": 0,
                    "created_count": 0,
                    "updated_count": 0,
                    "unchanged_count": 0,
                    "skipped_count": 0,
                    "missing_count": 0,
                    "collision_count": 0,
                    "failed_count": 0,
                    "bytes": 0,
                })
                try:
                    target_client.create_container(container_name)
                except ResourceExistsError:
                    pass  # The container already exists in the target account.
                source_blob_client = source_client.get_blob_client(
                    container=container_name,
                    blob=blob_path,
                )
                target_blob_client = target_client.get_blob_client(
                    container=container_name,
                    blob=blob_path,
                )
                if not pending_copies:
                    _assert_migration_job_lease(job)
                    refuse_groups_being_archived()
                pending_reference_keys.add(reference_key)
                progress_callback = make_transfer_progress_callback(reference_key)
                pending_copies.append((container_name, reference_key, executor.submit(
                    _copy_source_blob_migration_record,
                    source_blob_client,
                    target_blob_client,
                    provenance_context,
                    retry_count,
                    _document_migration_scope_hash(document),
                    progress_callback,
                    transfer_cancel_event,
                )))
                if len(pending_copies) < parallel_operations:
                    continue
                process_pending_copies(pending_copies)
                pending_copies = []
                pending_reference_keys.clear()
                persist_progress()

            process_pending_copies(pending_copies)

        flush_manifest()

        result = build_transfer_metrics(
            resource_started_at,
            copied_count=copied_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
            byte_count=byte_count,
        )
        result.update({
            "name": "source_blobs",
            "type": "source_blobs",
            "missing_count": missing_count,
            "not_applicable_count": not_applicable_count,
            "parallel_operations": parallel_operations,
            "retry_count": retry_count,
            "collision_count": collision_count,
            "container_count": len(container_stats),
            "migration_mode": migration_mode,
            "baseline_source_cutoff_at": _safe_text(
                (provenance_context or {}).get("baseline_source_cutoff_at")
            ),
            "created_count": created_count,
            "updated_count": updated_count,
            "unchanged_count": unchanged_count,
            "retry_attempt_count": retry_attempt_count,
        })
        if failed_count or missing_count:
            failure_message = (
                f"{missing_count} persisted source blob reference(s) could not be resolved."
                if missing_count else
                "; ".join(errors[:3]) or "Source blob copy failed."
            )
            persist_progress("Source blob migration requires remediation before retry")
            migration_state = _fail_migration_resource_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                failure_message,
            )
            raise RuntimeError(
                "Source blob migration requires remediation before retry: "
                f"{failed_count} failed and {missing_count} unexpectedly missing blob(s)."
            )
        migration_state = _complete_migration_resource_checkpoint(
            job,
            migration_state,
            settings,
            resource_name,
            result,
            "Completed selected source document blob migration",
        )
        artifacts = list(container_stats.values())
        artifacts.append(result)
        return artifacts
    except Exception as exc:
        flush_manifest()
        if not failed_count:
            _fail_migration_resource_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                str(exc),
            )
        raise


def _iter_target_cosmos_records(target_container, container_definition, selection):
    """Enumerate the exact destination scope used by the migration plan."""
    mode = selection.get("mode")
    if mode == "all":
        yield from target_container.query_items(
            query="SELECT * FROM c",
            enable_cross_partition_query=True,
        )
        return
    if mode != "selected":
        return
    if container_definition.get("id_field") == "id":
        for item_id in selection.get("ids") or []:
            try:
                yield target_container.read_item(item=item_id, partition_key=item_id)
            except (CosmosResourceNotFoundError, ResourceNotFoundError):
                continue
        return
    filter_fields = _get_selected_scope_filter_fields(container_definition)
    if not filter_fields:
        return
    filter_clause = _build_selected_scope_filter_clause(filter_fields)
    seen_identities = set() if len(filter_fields) > 1 else None
    for selected_id in selection.get("ids") or []:
        for item in target_container.query_items(
            query=f"SELECT * FROM c WHERE {filter_clause}",
            parameters=[{"name": "@selected_id", "value": selected_id}],
            enable_cross_partition_query=True,
        ):
            if seen_identities is not None:
                item_identity = _get_cosmos_document_identity(
                    item,
                    container_definition["partition_key_path"],
                )
                if item_identity and item_identity in seen_identities:
                    continue
                if item_identity:
                    seen_identities.add(item_identity)
            yield item


def _delete_target_cosmos_record(target_container, document, partition_key_path):
    delete_kwargs = {
        "item": document.get("id"),
        "partition_key": _get_document_path_value(document, partition_key_path),
    }
    if document.get("_etag"):
        delete_kwargs.update({
            "etag": document.get("_etag"),
            "match_condition": MatchConditions.IfNotModified,
        })
    target_container.delete_item(**delete_kwargs)


def _get_reconciliation_target_cosmos_container(
    target_database,
    container_name,
    partition_key_path,
    read_only,
):
    if not read_only:
        return _get_target_cosmos_container(
            target_database,
            container_name,
            partition_key_path,
        )
    get_container_client = getattr(target_database, "get_container_client", None)
    if not callable(get_container_client):
        return _get_target_cosmos_container(
            target_database,
            container_name,
            partition_key_path,
        )
    target_container = get_container_client(container_name)
    try:
        _validate_target_cosmos_container_partition_key(
            target_container,
            container_name,
            partition_key_path,
        )
    except (CosmosResourceNotFoundError, ResourceNotFoundError):
        return None
    return target_container


def _migration_blob_container_target_type(container_name):
    container_mappings = {
        getattr(app_config, "storage_account_user_documents_container_name", ""): "users",
        getattr(app_config, "storage_account_group_documents_container_name", ""): "groups",
        getattr(app_config, "storage_account_public_documents_container_name", ""): "public_workspaces",
    }
    return container_mappings.get(container_name)


def _selected_scope_hashes(target_type, selection):
    if selection.get("mode") == "all":
        return None
    return {
        hashlib.sha256(f"{target_type}:{scope_id}".encode("utf-8")).hexdigest()
        for scope_id in _dedupe_limited_strings(selection.get("ids"), limit=2000)
    }


def _new_reconciliation_report(service, include_blob_fields=False):
    report = {
        "service": service,
        "matched_count": 0,
        "missing_count": 0,
        "destination_only_owned_count": 0,
        "remaining_destination_only_owned_count": 0,
        "destination_only_unowned_count": 0,
        "conflict_count": 0,
        "deleted_count": 0,
        "create_count": 0,
        "update_count": 0,
        "unchanged_count": 0,
        "stale_count": 0,
        "delete_candidate_count": 0,
        "resources": [],
    }
    if include_blob_fields:
        report.update({
            "unresolved_scope_count": 0,
            "not_applicable_count": 0,
            "source_missing_count": 0,
        })
    return report


def _start_reconciliation_heartbeat_thread(
    job,
    settings,
    state_holder,
    stop_event,
    failure_holder,
    persistence_lock,
):
    def run_heartbeat():
        while not stop_event.wait(2.0):
            try:
                with persistence_lock:
                    state = state_holder["state"]
                    state_holder["state"] = _persist_migration_state(
                        job,
                        state,
                        settings,
                        "Reconciliation worker heartbeat renewed",
                    )
            except Exception as exc:
                failure_holder["error"] = exc
                stop_event.set()
                return

    heartbeat_thread = Thread(target=run_heartbeat, daemon=True)
    heartbeat_thread.start()
    return heartbeat_thread


def _raise_reconciliation_heartbeat_failure(stop_event, failure_holder):
    if not stop_event.is_set():
        return
    error = failure_holder.get("error")
    if error:
        raise error
    raise DataManagementMigrationCanceledError("Reconciliation was canceled.")


def _append_reconciliation_resource(report, resource_report):
    report["resources"].append(resource_report)
    for field_name in report:
        if field_name in {"service", "resources"} or str(field_name).startswith("_"):
            continue
        report[field_name] += _safe_int(resource_report.get(field_name), default=0, minimum=0)


def _emit_reconciliation_candidate(report, candidate, deletion_candidate_callback):
    if callable(deletion_candidate_callback):
        deletion_candidate_callback(_sanitize_mirror_deletion_candidate(candidate))


def _reconcile_cosmos_migration(
    target_database,
    migration_plan,
    migration_state,
    provenance_context,
    apply_deletions=False,
    heartbeat_callback=None,
    deletion_candidate_callback=None,
    stop_event=None,
    failure_holder=None,
):
    """Reconcile Cosmos with bounded point reads and one destination scan."""
    report = _new_reconciliation_report("cosmos")
    for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPE_ORDER:
        selection = migration_plan.get(target_type) or {}
        if selection.get("mode") == "none":
            continue
        for container_definition in data_management_migration_cosmos_containers(target_type):
            if container_definition.get("documents") and not selection.get("include_documents"):
                continue
            container_name = _target_cosmos_container_name(container_definition)
            target_container = _get_reconciliation_target_cosmos_container(
                target_database,
                container_name,
                container_definition["partition_key_path"],
                read_only=True,
            )
            source_container = getattr(app_config, container_definition["container_attr"], None)
            resource_report = {
                "target_type": target_type,
                "container_name": container_name,
                "source_count": 0,
                "target_count": 0,
                "matched_count": 0,
                "missing_count": 0,
                "destination_only_owned_count": 0,
                "remaining_destination_only_owned_count": 0,
                "destination_only_unowned_count": 0,
                "conflict_count": 0,
                "deleted_count": 0,
                "create_count": 0,
                "update_count": 0,
                "unchanged_count": 0,
                "stale_count": 0,
                "delete_candidate_count": 0,
            }
            for item, source_version in _iter_selected_cosmos_records(
                container_definition,
                selection,
                include_source_version=True,
            ) or []:
                if stop_event is not None:
                    _raise_reconciliation_heartbeat_failure(stop_event, failure_holder or {})
                resource_report["source_count"] += 1
                if heartbeat_callback and resource_report["source_count"] % 250 == 0:
                    heartbeat_callback(
                        f"Reconciling source Cosmos container {container_name}",
                        resource_report["source_count"],
                    )
                target_document = (
                    _get_target_cosmos_document(
                        target_container,
                        item,
                        container_definition["partition_key_path"],
                    )
                    if target_container is not None else None
                )
                if target_document is None:
                    resource_report["missing_count"] += 1
                    resource_report["create_count"] += 1
                    continue
                target_provenance = get_cosmos_migration_provenance(target_document)
                if not is_successful_migration_record(target_provenance):
                    resource_report["conflict_count"] += 1
                    continue
                resource_report["matched_count"] += 1
                source_hash = _build_cosmos_source_hash(item)
                if migration_record_matches_source(
                    target_provenance,
                    source_hash=source_hash,
                    source_version=source_version,
                ):
                    resource_report["unchanged_count"] += 1
                else:
                    resource_report["stale_count"] += 1
                    if migration_plan.get("migration_mode") != DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY:
                        resource_report["update_count"] += 1

            target_records = (
                _iter_target_cosmos_records(target_container, container_definition, selection)
                if target_container is not None else []
            )
            for target_document in target_records or []:
                if stop_event is not None:
                    _raise_reconciliation_heartbeat_failure(stop_event, failure_holder or {})
                resource_report["target_count"] += 1
                if heartbeat_callback and resource_report["target_count"] % 250 == 0:
                    heartbeat_callback(
                        f"Reconciling destination Cosmos container {container_name}",
                        resource_report["target_count"],
                    )
                target_provenance = get_cosmos_migration_provenance(target_document)
                if _source_cosmos_document_exists(
                    source_container,
                    target_document,
                    container_definition["partition_key_path"],
                ):
                    continue
                if is_successful_migration_record(target_provenance):
                    resource_report["destination_only_owned_count"] += 1
                    resource_report["remaining_destination_only_owned_count"] += 1
                    if migration_plan.get("migration_mode") == DATA_MANAGEMENT_MIGRATION_MODE_MIRROR:
                        resource_report["delete_candidate_count"] += 1
                        _emit_reconciliation_candidate(report, {
                            "service": "cosmos",
                            "target_type": target_type,
                            "container_name": container_name,
                            "document_id": target_document.get("id"),
                            "partition_key": _get_document_path_value(
                                target_document,
                                container_definition["partition_key_path"],
                            ),
                            "target_etag": target_document.get("_etag"),
                        }, deletion_candidate_callback)
                else:
                    resource_report["destination_only_unowned_count"] += 1
            _append_reconciliation_resource(report, resource_report)
    return report


def _source_cosmos_document_exists(source_container, target_document, partition_key_path):
    if source_container is None:
        return True
    try:
        source_container.read_item(
            item=target_document.get("id"),
            partition_key=_get_document_path_value(target_document, partition_key_path),
        )
        return True
    except (CosmosResourceNotFoundError, ResourceNotFoundError):
        return False


def _iter_search_documents_keyset(search_client, search_filter=None, select=None):
    for page, _last_id in _iter_search_document_pages(
        search_client,
        search_filter=search_filter,
        select=select,
    ):
        yield from page


def _next_or_none(iterator):
    try:
        return next(iterator)
    except StopIteration:
        return None


def _reconcile_ai_search_migration(
    settings,
    migration_plan,
    apply_deletions=False,
    heartbeat_callback=None,
    deletion_candidate_callback=None,
    stop_event=None,
    failure_holder=None,
):
    """Reconcile Search by merging two ordered keyset streams."""
    report = _new_reconciliation_report("ai_search")
    if not migration_plan.get("include_ai_search"):
        return report
    search_mappings = [
        ("users", "user_id", DATA_MANAGEMENT_SEARCH_ARTIFACTS[0]),
        ("groups", "group_id", DATA_MANAGEMENT_SEARCH_ARTIFACTS[1]),
        ("public_workspaces", "public_workspace_id", DATA_MANAGEMENT_SEARCH_ARTIFACTS[2]),
    ]
    provenance_select = [
        "id",
        SEARCH_MIGRATION_ID_FIELD,
        SEARCH_MIGRATED_AT_FIELD,
        SEARCH_MIGRATION_STATUS_FIELD,
        SEARCH_MIGRATION_SOURCE_HASH_FIELD,
        SEARCH_MIGRATION_SOURCE_VERSION_FIELD,
    ]
    for target_type, field_name, artifact in search_mappings:
        selection = migration_plan.get(target_type) or {}
        if selection.get("mode") == "none" or not selection.get("include_documents"):
            continue
        source_client = CLIENTS.get(artifact["client_key"])
        if not source_client:
            continue
        target_client = _get_target_search_client(settings, artifact["index_name"])
        resource_report = {
            "target_type": target_type,
            "index_name": artifact["index_name"],
            "source_count": 0,
            "target_count": 0,
            "matched_count": 0,
            "missing_count": 0,
            "destination_only_owned_count": 0,
            "remaining_destination_only_owned_count": 0,
            "destination_only_unowned_count": 0,
            "conflict_count": 0,
            "deleted_count": 0,
            "create_count": 0,
            "update_count": 0,
            "unchanged_count": 0,
            "stale_count": 0,
            "delete_candidate_count": 0,
        }
        for search_filter in _build_search_scope_filter_batches(field_name, selection):
            source_iterator = iter(_iter_search_documents_keyset(
                source_client,
                search_filter=search_filter,
            ))
            try:
                target_iterator = iter(_iter_search_documents_keyset(
                    target_client,
                    search_filter=search_filter,
                    select=provenance_select,
                ))
                source_document = _next_or_none(source_iterator)
                target_document = _next_or_none(target_iterator)
            except ResourceNotFoundError:
                source_document = _next_or_none(source_iterator)
                target_document = None
                target_iterator = iter(())
            while source_document is not None or target_document is not None:
                if stop_event is not None:
                    _raise_reconciliation_heartbeat_failure(stop_event, failure_holder or {})
                source_id = _safe_text((source_document or {}).get("id"))
                target_id = _safe_text((target_document or {}).get("id"))
                if target_document is None or (source_document is not None and source_id < target_id):
                    resource_report["source_count"] += 1
                    resource_report["missing_count"] += 1
                    resource_report["create_count"] += 1
                    source_document = _next_or_none(source_iterator)
                elif source_document is None or target_id < source_id:
                    resource_report["target_count"] += 1
                    target_provenance = get_search_migration_provenance(target_document)
                    if is_successful_migration_record(target_provenance):
                        resource_report["destination_only_owned_count"] += 1
                        resource_report["remaining_destination_only_owned_count"] += 1
                        if migration_plan.get("migration_mode") == DATA_MANAGEMENT_MIGRATION_MODE_MIRROR:
                            resource_report["delete_candidate_count"] += 1
                            _emit_reconciliation_candidate(report, {
                                "service": "ai_search",
                                "target_type": target_type,
                                "index_name": artifact["index_name"],
                                "document_id": target_id,
                            }, deletion_candidate_callback)
                    else:
                        resource_report["destination_only_unowned_count"] += 1
                    target_document = _next_or_none(target_iterator)
                else:
                    resource_report["source_count"] += 1
                    resource_report["target_count"] += 1
                    target_provenance = get_search_migration_provenance(target_document)
                    if not is_successful_migration_record(target_provenance):
                        resource_report["conflict_count"] += 1
                    else:
                        resource_report["matched_count"] += 1
                        if migration_record_matches_source(
                            target_provenance,
                            source_hash=_build_search_source_hash(source_document),
                        ):
                            resource_report["unchanged_count"] += 1
                        else:
                            resource_report["stale_count"] += 1
                            if migration_plan.get("migration_mode") != DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY:
                                resource_report["update_count"] += 1
                    source_document = _next_or_none(source_iterator)
                    target_document = _next_or_none(target_iterator)
                processed_count = resource_report["source_count"] + resource_report["target_count"]
                if heartbeat_callback and processed_count % 1000 == 0:
                    heartbeat_callback(
                        f"Reconciling AI Search index {artifact['index_name']}",
                        processed_count,
                    )
        _append_reconciliation_resource(report, resource_report)
    return report


def _source_blob_reference_exists_in_plan(
    migration_plan,
    container_name,
    blob_name,
    scope_hash,
):
    target_type = _migration_blob_container_target_type(container_name)
    selection = migration_plan.get(target_type) or {}
    allowed_scope_hashes = _selected_scope_hashes(target_type, selection)
    if allowed_scope_hashes is not None and scope_hash not in allowed_scope_hashes:
        return False
    container_definition = next((
        definition
        for definition in data_management_migration_cosmos_containers(target_type)
        if definition.get("documents")
    ), None)
    source_container = (
        getattr(app_config, container_definition["container_attr"], None)
        if container_definition else None
    )
    if source_container is None:
        return True
    query = (
        "SELECT * FROM c WHERE c.blob_path = @blob_path "
        "OR c.archived_blob_path = @blob_path"
    )
    for document in source_container.query_items(
        query=query,
        parameters=[{"name": "@blob_path", "value": blob_name}],
        enable_cross_partition_query=True,
    ):
        if allowed_scope_hashes is None or _document_migration_scope_hash(document) == scope_hash:
            return True
    return False


def _reconcile_blob_migration(
    settings,
    migration_plan,
    apply_deletions=False,
    heartbeat_callback=None,
    deletion_candidate_callback=None,
    stop_event=None,
    failure_holder=None,
):
    """Reconcile Blob paths with bounded point reads and a destination scan."""
    report = _new_reconciliation_report("source_blobs", include_blob_fields=True)
    if not migration_plan.get("include_source_blobs"):
        return report
    target_service = _get_target_enhanced_citations_blob_client(settings)
    source_service = _get_source_blob_service_client()
    resource_reports = {}
    for document_count, document in enumerate(
        _iter_selected_document_records_for_blob_migration(migration_plan),
        start=1,
    ):
        if stop_event is not None:
            _raise_reconciliation_heartbeat_failure(stop_event, failure_holder or {})
        reference = _document_blob_reference(document)
        if not reference:
            report["not_applicable_count"] += 1
            continue
        container_name, blob_name = reference
        target_type = _migration_blob_container_target_type(container_name)
        resource_report = resource_reports.setdefault(container_name, {
            "target_type": target_type,
            "container_name": container_name,
            "source_count": 0,
            "target_count": 0,
            "matched_count": 0,
            "missing_count": 0,
            "destination_only_owned_count": 0,
            "remaining_destination_only_owned_count": 0,
            "destination_only_unowned_count": 0,
            "conflict_count": 0,
            "deleted_count": 0,
            "unresolved_scope_count": 0,
            "not_applicable_count": 0,
            "source_missing_count": 0,
            "create_count": 0,
            "update_count": 0,
            "unchanged_count": 0,
            "stale_count": 0,
            "delete_candidate_count": 0,
        })
        resource_report["source_count"] += 1
        source_blob = source_service.get_blob_client(container=container_name, blob=blob_name)
        try:
            source_properties = source_blob.get_blob_properties()
        except ResourceNotFoundError:
            resource_report["source_missing_count"] += 1
            continue
        target_blob = target_service.get_blob_client(container=container_name, blob=blob_name)
        target_properties = _get_blob_properties_or_none(target_blob)
        if target_properties is None:
            resource_report["missing_count"] += 1
            resource_report["create_count"] += 1
            continue
        target_provenance = get_blob_migration_provenance(
            getattr(target_properties, "metadata", None)
        )
        if not is_successful_migration_record(target_provenance):
            resource_report["conflict_count"] += 1
            continue
        resource_report["matched_count"] += 1
        source_hash, source_version = _build_blob_source_fingerprint(source_properties)
        if migration_record_matches_source(
            target_provenance,
            source_hash=source_hash,
            source_version=source_version,
        ):
            resource_report["unchanged_count"] += 1
        else:
            resource_report["stale_count"] += 1
            if migration_plan.get("migration_mode") != DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY:
                resource_report["update_count"] += 1
        if heartbeat_callback and document_count % 250 == 0:
            heartbeat_callback("Reconciling source Blob references", document_count)

    for container_name, resource_report in resource_reports.items():
        target_type = resource_report["target_type"]
        selection = migration_plan.get(target_type) or {}
        allowed_scope_hashes = _selected_scope_hashes(target_type, selection)
        container_client = target_service.get_container_client(container_name)
        try:
            target_blob_items = container_client.list_blobs(include=["metadata"])
        except ResourceNotFoundError:
            target_blob_items = []
        for target_count, blob_item in enumerate(target_blob_items, start=1):
            if stop_event is not None:
                _raise_reconciliation_heartbeat_failure(stop_event, failure_holder or {})
            metadata = (
                blob_item.get("metadata")
                if isinstance(blob_item, dict) else getattr(blob_item, "metadata", None)
            ) or {}
            provenance = get_blob_migration_provenance(metadata)
            blob_name = _safe_text(
                blob_item.get("name") if isinstance(blob_item, dict) else getattr(blob_item, "name", None)
            )
            if not blob_name:
                continue
            scope_hash = _safe_text(provenance.get("scopeHash"))
            source_reference_exists = _source_blob_reference_exists_in_plan(
                migration_plan,
                container_name,
                blob_name,
                scope_hash,
            )
            if is_successful_migration_record(provenance):
                if allowed_scope_hashes is not None and not scope_hash:
                    resource_report["unresolved_scope_count"] += 1
                    continue
                if allowed_scope_hashes is not None and scope_hash not in allowed_scope_hashes:
                    continue
            elif allowed_scope_hashes is not None and not source_reference_exists:
                continue
            resource_report["target_count"] += 1
            if source_reference_exists:
                continue
            if is_successful_migration_record(provenance):
                resource_report["destination_only_owned_count"] += 1
                resource_report["remaining_destination_only_owned_count"] += 1
                if migration_plan.get("migration_mode") == DATA_MANAGEMENT_MIGRATION_MODE_MIRROR:
                    resource_report["delete_candidate_count"] += 1
                    _emit_reconciliation_candidate(report, {
                        "service": "source_blobs",
                        "target_type": target_type,
                        "container_name": container_name,
                        "blob_name": blob_name,
                        "target_etag": (
                            blob_item.get("etag")
                            if isinstance(blob_item, dict) else getattr(blob_item, "etag", None)
                        ),
                    }, deletion_candidate_callback)
            else:
                resource_report["destination_only_unowned_count"] += 1
            if heartbeat_callback and target_count % 250 == 0:
                heartbeat_callback(f"Reconciling Blob container {container_name}", target_count)
        _append_reconciliation_resource(report, resource_report)
    return report


def _source_cosmos_identity_exists(candidate):
    container_definition = _get_migration_cosmos_container_definition(
        candidate.get("target_type"),
        candidate.get("container_name"),
    )
    source_container = (
        getattr(app_config, container_definition["container_attr"], None)
        if container_definition else None
    )
    if source_container is None:
        return True
    try:
        source_container.read_item(
            item=candidate.get("document_id"),
            partition_key=candidate.get("partition_key"),
        )
        return True
    except (CosmosResourceNotFoundError, ResourceNotFoundError):
        return False


def _source_search_identity_exists(candidate):
    artifact = _get_migration_search_artifact(candidate.get("target_type"))
    source_client = CLIENTS.get(artifact["client_key"]) if artifact else None
    document_id = _safe_text(candidate.get("document_id"))
    if source_client is None or not document_id:
        return True
    results = source_client.search(
        search_text="*",
        filter=f"id eq '{_escape_search_filter_value(document_id)}'",
        select=["id"],
        top=1,
        connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
        retry_total=0,
    )
    return any(_safe_text(dict(result).get("id")) == document_id for result in results)


def _source_blob_identity_exists(candidate):
    source_service = _get_source_blob_service_client()
    if source_service is None:
        return True
    source_blob = source_service.get_blob_client(
        container=candidate.get("container_name"),
        blob=candidate.get("blob_name"),
    )
    try:
        source_blob.get_blob_properties()
        return True
    except ResourceNotFoundError:
        return False


def _get_migration_cosmos_container_definition(target_type, container_name):
    for container_definition in data_management_migration_cosmos_containers(_safe_text(target_type)):
        if _target_cosmos_container_name(container_definition) == _safe_text(container_name):
            return container_definition
    return None


def _get_migration_search_artifact(target_type):
    artifacts_by_type = {
        "users": DATA_MANAGEMENT_SEARCH_ARTIFACTS[0],
        "groups": DATA_MANAGEMENT_SEARCH_ARTIFACTS[1],
        "public_workspaces": DATA_MANAGEMENT_SEARCH_ARTIFACTS[2],
    }
    return artifacts_by_type.get(_safe_text(target_type))


def _validate_mirror_deletion_candidate(candidate, settings=None, target_database=None):
    """Revalidate current source absence and destination ownership before any delete."""
    service = candidate.get("service")
    if service == "cosmos":
        if _source_cosmos_identity_exists(candidate):
            return False, "A Cosmos deletion candidate currently exists in the source."
        container_definition = _get_migration_cosmos_container_definition(
            candidate.get("target_type"),
            candidate.get("container_name"),
        )
        if not container_definition or target_database is None:
            return False, "A Cosmos deletion candidate could not resolve its resource definition."
        target_container = _get_reconciliation_target_cosmos_container(
            target_database,
            candidate.get("container_name"),
            container_definition["partition_key_path"],
            read_only=True,
        )
        try:
            current_target = target_container.read_item(
                item=candidate.get("document_id"),
                partition_key=candidate.get("partition_key"),
            )
        except (CosmosResourceNotFoundError, ResourceNotFoundError):
            current_target = None
        if not current_target or not is_successful_migration_record(
            get_cosmos_migration_provenance(current_target)
        ):
            return False, "A Cosmos deletion candidate lost migration ownership."
        if not candidate.get("target_etag") or current_target.get("_etag") != candidate.get("target_etag"):
            return False, "A Cosmos deletion candidate changed after reconciliation."
        candidate["target_container"] = target_container
        candidate["container_definition"] = container_definition
        candidate["target_document"] = current_target
        return True, ""
    if service == "ai_search":
        if _source_search_identity_exists(candidate):
            return False, "An AI Search deletion candidate currently exists in the source."
        artifact = _get_migration_search_artifact(candidate.get("target_type"))
        if not artifact:
            return False, "An AI Search deletion candidate could not resolve its index definition."
        target_client = _get_target_search_client(settings, artifact["index_name"])
        target_documents = _get_target_search_documents_by_ids(
            target_client,
            [candidate.get("document_id")],
        )
        current_target = target_documents.get(_safe_text(candidate.get("document_id")))
        if not current_target or not is_successful_migration_record(
            get_search_migration_provenance(current_target)
        ):
            return False, "An AI Search deletion candidate lost migration ownership."
        candidate["target_client"] = target_client
        candidate["index_name"] = artifact["index_name"]
        return True, ""
    if service == "source_blobs":
        if _source_blob_identity_exists(candidate):
            return False, "A Blob deletion candidate currently exists in the source."
        target_service = _get_target_enhanced_citations_blob_client(settings)
        target_blob = target_service.get_blob_client(
            container=candidate.get("container_name"),
            blob=candidate.get("blob_name"),
        )
        target_properties = _get_blob_properties_or_none(target_blob)
        if not target_properties or not is_successful_migration_record(
            get_blob_migration_provenance(getattr(target_properties, "metadata", None))
        ):
            return False, "A Blob deletion candidate lost migration ownership."
        current_etag = _safe_text(getattr(target_properties, "etag", None))
        if not candidate.get("target_etag") or current_etag != _safe_text(candidate.get("target_etag")):
            return False, "A Blob deletion candidate changed after reconciliation."
        candidate["target_blob"] = target_blob
        candidate["target_etag"] = current_etag
        return True, ""
    return False, "An unsupported mirror deletion candidate was produced."


def _validate_mirror_deletion_candidates(
    candidates,
    heartbeat_callback=None,
    settings=None,
    target_database=None,
):
    validated_count = 0
    blockers = set()
    last_heartbeat_at = 0.0
    for index, candidate in enumerate(candidates, start=1):
        now = time.monotonic()
        if heartbeat_callback and (
            index == 1 or
            index % 100 == 0 or
            now - last_heartbeat_at >= DATA_MANAGEMENT_MIGRATION_HEARTBEAT_INTERVAL_SECONDS
        ):
            heartbeat_callback("Revalidating mirror deletion candidates", index)
            last_heartbeat_at = now
        is_valid, blocker = _validate_mirror_deletion_candidate(
            candidate,
            settings=settings,
            target_database=target_database,
        )
        if is_valid:
            validated_count += 1
        elif len(blockers) < 20:
            blockers.add(blocker)
    return validated_count, sorted(blockers)


def _apply_mirror_deletion_candidates(
    candidates,
    heartbeat_callback=None,
    settings=None,
    target_database=None,
    manifest_append=None,
    manifest_flush=None,
):
    deleted_counts = {"cosmos": 0, "ai_search": 0, "source_blobs": 0}
    search_batch = []
    search_batch_key = None

    def record_deleted(candidate):
        if not callable(manifest_append):
            return
        manifest_append({
            "service": candidate.get("service"),
            "resource_name": "reconciliation:cutover",
            "target_type": candidate.get("target_type"),
            "source_identity": _hash_migration_manifest_identity(
                "deleted-source",
                candidate.get("service"),
                candidate.get("container_name") or candidate.get("index_name"),
                candidate.get("document_id") or candidate.get("blob_name"),
            ),
            "destination_identity": _hash_migration_manifest_identity(
                "deleted-destination",
                candidate.get("service"),
                candidate.get("container_name") or candidate.get("index_name"),
                candidate.get("document_id") or candidate.get("blob_name"),
            ),
            "status": "deleted",
            "_locator": {
                "service": candidate.get("service"),
                "resource_name": "reconciliation:cutover",
                "target_type": candidate.get("target_type"),
                "document_id": candidate.get("document_id"),
                "partition_key": candidate.get("partition_key"),
                "container_name": candidate.get("container_name"),
                "blob_name": candidate.get("blob_name"),
                "index_name": candidate.get("index_name"),
            },
        })
        if callable(manifest_flush):
            manifest_flush()

    def flush_search_batch():
        nonlocal search_batch, search_batch_key
        if not search_batch:
            return
        target_client = search_batch[0].get("target_client")
        last_heartbeat_at = 0.0
        for index, candidate in enumerate(search_batch, start=1):
            now = time.monotonic()
            if heartbeat_callback and (
                index == 1 or
                index % 100 == 0 or
                now - last_heartbeat_at >=
                DATA_MANAGEMENT_MIGRATION_HEARTBEAT_INTERVAL_SECONDS
            ):
                heartbeat_callback(
                    "Revalidating mirror AI Search deletions",
                    sum(deleted_counts.values()),
                )
                last_heartbeat_at = now
            is_valid, blocker = _validate_mirror_deletion_candidate(
                candidate,
                settings=settings,
                target_database=target_database,
            )
            if not is_valid:
                raise DataManagementSettingsValidationError(blocker)
        if heartbeat_callback:
            heartbeat_callback(
                "Applying mirror AI Search deletions",
                sum(deleted_counts.values()),
            )
        results = list(target_client.delete_documents(
            documents=[{"id": candidate.get("document_id")} for candidate in search_batch],
            connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            retry_total=0,
        ))
        successful_count = 0
        failure_count = 0
        for candidate, delete_result in zip(search_batch, results):
            if _get_search_result_succeeded(delete_result):
                successful_count += 1
                record_deleted(candidate)
            else:
                failure_count += 1
        failure_count += max(0, len(search_batch) - len(results))
        deleted_counts["ai_search"] += successful_count
        if failure_count:
            raise RuntimeError(
                f"AI Search mirror reconciliation failed to delete {failure_count} document(s)."
            )
        search_batch = []
        search_batch_key = None

    for candidate in candidates:
        is_valid, blocker = _validate_mirror_deletion_candidate(
            candidate,
            settings=settings,
            target_database=target_database,
        )
        if not is_valid:
            raise DataManagementSettingsValidationError(blocker)
        if heartbeat_callback:
            heartbeat_callback(
                "Applying mirror deletions",
                sum(deleted_counts.values()),
            )
        if candidate.get("service") == "ai_search":
            candidate_key = candidate.get("index_name")
            if search_batch and (
                candidate_key != search_batch_key or
                len(search_batch) >= DATA_MANAGEMENT_MIGRATION_BATCH_SIZE
            ):
                flush_search_batch()
            search_batch_key = candidate_key
            search_batch.append(candidate)
            continue
        flush_search_batch()
        if candidate.get("service") == "cosmos":
            _delete_target_cosmos_record(
                candidate.get("target_container"),
                candidate.get("target_document"),
                (candidate.get("container_definition") or {}).get("partition_key_path"),
            )
            deleted_counts["cosmos"] += 1
            record_deleted(candidate)
        elif candidate.get("service") == "source_blobs":
            candidate.get("target_blob").delete_blob(
                etag=candidate.get("target_etag"),
                match_condition=MatchConditions.IfNotModified,
            )
            deleted_counts["source_blobs"] += 1
            record_deleted(candidate)
    flush_search_batch()
    return deleted_counts


def _public_reconciliation_report(report):
    return {
        key: value
        for key, value in (report or {}).items()
        if not str(key).startswith("_")
    }


def _run_data_management_migration_reconciliation(
    settings,
    migration_plan,
    job,
    migration_state,
    provenance_context,
    target_database,
    preview_snapshot=None,
    migration_artifacts=None,
):
    """Persist final source/destination reconciliation and mirror deletion outcomes."""
    resource_name = "reconciliation:cutover"
    completed_resource = migration_state.get("resources", {}).get(resource_name)
    if is_migration_resource_completed(migration_state, resource_name):
        return completed_resource.get("result") if isinstance(completed_resource, dict) else {}
    refuse_groups_being_archived = _groups_being_archived_guard(settings, _migration_group_ids(migration_plan))
    start_migration_resource(migration_state, resource_name)
    deletion_plan_id = str(uuid.uuid4())
    append_deletion_candidate, flush_deletion_candidates = (
        _create_mirror_deletion_candidate_writer(job.get("id"), deletion_plan_id)
    )
    append_reconciliation_manifest, flush_reconciliation_manifest = (
        _create_migration_manifest_writer(job.get("id"), resource_name)
    )
    reconciliation_stop_event = Event()
    reconciliation_failure_holder = {}
    reconciliation_state_holder = {"state": migration_state}
    reconciliation_persistence_lock = Lock()
    reconciliation_heartbeat_thread = _start_reconciliation_heartbeat_thread(
        job,
        settings,
        reconciliation_state_holder,
        reconciliation_stop_event,
        reconciliation_failure_holder,
        reconciliation_persistence_lock,
    )
    last_heartbeat_at = 0.0
    heartbeat_count = 0
    aggregate_fields = (
        "matched_count",
        "missing_count",
        "destination_only_owned_count",
        "remaining_destination_only_owned_count",
        "destination_only_unowned_count",
        "conflict_count",
        "deleted_count",
        "unresolved_scope_count",
        "create_count",
        "update_count",
        "unchanged_count",
        "stale_count",
        "delete_candidate_count",
        "not_applicable_count",
        "source_missing_count",
    )
    service_reports = []

    def stop_reconciliation_heartbeat():
        reconciliation_stop_event.set()
        reconciliation_heartbeat_thread.join(timeout=5.0)

    def build_partial_result(error=None):
        partial_result = {
            field_name: sum(
                _safe_int(report.get(field_name), default=0, minimum=0)
                for report in service_reports
            )
            for field_name in aggregate_fields
        }
        partial_result.update({
            "name": "migration_reconciliation",
            "type": "migration_reconciliation",
            "migration_mode": migration_plan.get("migration_mode"),
            "readiness": "not_ready",
            "services_completed": len(service_reports),
            "services_total": 3,
            "services": [
                _public_reconciliation_report(report)
                for report in service_reports
            ],
        })
        if error:
            partial_result["error"] = str(error)[:1000]
        return partial_result

    def fail_reconciliation(error, failure_result=None):
        nonlocal migration_state
        stop_reconciliation_heartbeat()
        migration_state = reconciliation_state_holder["state"]
        persisted_result = copy.deepcopy(
            failure_result if isinstance(failure_result, dict) else build_partial_result(error)
        )
        resource = (migration_state.get("resources") or {}).get(resource_name)
        if isinstance(resource, dict):
            resource["result"] = persisted_result
        fail_migration_resource(
            migration_state,
            resource_name,
            str(error)[:1000],
        )
        job["migration_state"] = migration_state
        cleanup_errors = []
        for cleanup_name, cleanup in (
            ("deletion_plan", flush_deletion_candidates),
            ("manifest", flush_reconciliation_manifest),
        ):
            try:
                cleanup()
            except Exception as cleanup_exc:
                cleanup_errors.append(f"{cleanup_name}: {str(cleanup_exc)[:300]}")
        if cleanup_errors:
            persisted_result["persistence_warnings"] = cleanup_errors
            resource = (migration_state.get("resources") or {}).get(resource_name)
            if isinstance(resource, dict):
                resource["result"] = persisted_result
        try:
            _fail_migration_resource_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                str(error)[:1000],
            )
        except Exception as checkpoint_exc:
            persisted_result.setdefault("persistence_warnings", []).append(
                f"checkpoint: {str(checkpoint_exc)[:300]}"
            )
            resource = (migration_state.get("resources") or {}).get(resource_name)
            if isinstance(resource, dict):
                resource["result"] = persisted_result
                resource["status"] = MIGRATION_RESOURCE_STATUS_FAILED
                resource["last_error"] = str(error)[:1000]
            job["migration_state"] = migration_state

    def persist_reconciliation_checkpoint(progress, message):
        nonlocal migration_state
        with reconciliation_persistence_lock:
            migration_state = reconciliation_state_holder["state"]
            migration_state = _persist_migration_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                progress,
                message,
            )
            reconciliation_state_holder["state"] = migration_state
        return migration_state

    def heartbeat(message, completed_count=0, force=False):
        nonlocal migration_state, last_heartbeat_at, heartbeat_count
        _assert_migration_job_lease(job)
        heartbeat_count += 1
        now = time.monotonic()
        if not force and now - last_heartbeat_at < 2.0:
            return
        _raise_reconciliation_heartbeat_failure(
            reconciliation_stop_event,
            reconciliation_failure_holder,
        )
        with reconciliation_persistence_lock:
            migration_state = reconciliation_state_holder["state"]
            migration_state = _persist_migration_checkpoint(
                job,
                migration_state,
                settings,
                resource_name,
                {
                    "state": "reconciling",
                    "heartbeat_count": heartbeat_count,
                    "completed_count": completed_count,
                },
                message,
            )
            reconciliation_state_holder["state"] = migration_state
        last_heartbeat_at = now

    try:
        service_reports.append(_reconcile_cosmos_migration(
            target_database,
            migration_plan,
            migration_state,
            provenance_context,
            apply_deletions=False,
            heartbeat_callback=heartbeat,
            deletion_candidate_callback=append_deletion_candidate,
            stop_event=reconciliation_stop_event,
            failure_holder=reconciliation_failure_holder,
        ))
    except Exception as exc:
        fail_reconciliation(exc)
        raise
    try:
        flush_deletion_candidates()
        persist_reconciliation_checkpoint(
            {"services_completed": 1, "services_total": 3},
            "Reconciling migrated Cosmos records",
        )
    except Exception as exc:
        fail_reconciliation(exc)
        raise
    try:
        service_reports.append(_reconcile_ai_search_migration(
            settings,
            migration_plan,
            apply_deletions=False,
            heartbeat_callback=heartbeat,
            deletion_candidate_callback=append_deletion_candidate,
            stop_event=reconciliation_stop_event,
            failure_holder=reconciliation_failure_holder,
        ))
    except Exception as exc:
        fail_reconciliation(exc)
        raise
    try:
        flush_deletion_candidates()
        persist_reconciliation_checkpoint(
            {"services_completed": 2, "services_total": 3},
            "Reconciling migrated AI Search documents",
        )
    except Exception as exc:
        fail_reconciliation(exc)
        raise
    try:
        service_reports.append(_reconcile_blob_migration(
            settings,
            migration_plan,
            apply_deletions=False,
            heartbeat_callback=heartbeat,
            deletion_candidate_callback=append_deletion_candidate,
            stop_event=reconciliation_stop_event,
            failure_holder=reconciliation_failure_holder,
        ))
    except Exception as exc:
        fail_reconciliation(exc)
        raise
    try:
        flush_deletion_candidates()
        heartbeat("Completed read-only migration reconciliation", 3, force=True)
    except Exception as exc:
        fail_reconciliation(exc)
        raise
    result = {
        field_name: sum(_safe_int(report.get(field_name), default=0, minimum=0) for report in service_reports)
        for field_name in aggregate_fields
    }
    result.update({
        "name": "migration_reconciliation",
        "type": "migration_reconciliation",
        "migration_mode": migration_plan.get("migration_mode"),
        "deletion_policy": (
            "migration_owned_only"
            if migration_plan.get("migration_mode") == DATA_MANAGEMENT_MIGRATION_MODE_MIRROR else
            "retain_destination_only"
        ),
        "services": [_public_reconciliation_report(report) for report in service_reports],
    })
    actual_outcomes = {
        "create_count": 0,
        "update_count": 0,
        "unchanged_count": 0,
        "delete_count": result.get("delete_candidate_count", 0),
        "not_applicable_count": 0,
        "missing_count": 0,
        "conflict_count": 0,
        "failed_count": 0,
    }
    for artifact in migration_artifacts or []:
        if artifact.get("type") not in {
            "cosmos_container",
            "ai_search_documents",
            "source_blobs",
        }:
            continue
        actual_outcomes["create_count"] += _safe_int(
            artifact.get("created_count"),
            default=0,
            minimum=0,
        )
        actual_outcomes["update_count"] += _safe_int(
            artifact.get("updated_count"),
            default=0,
            minimum=0,
        )
        actual_outcomes["unchanged_count"] += _safe_int(
            artifact.get("unchanged_count"),
            default=0,
            minimum=0,
        )
        actual_outcomes["not_applicable_count"] += _safe_int(
            artifact.get("not_applicable_count"),
            default=0,
            minimum=0,
        )
        actual_outcomes["missing_count"] += _safe_int(
            artifact.get("missing_count"),
            default=0,
            minimum=0,
        )
        actual_outcomes["conflict_count"] += _safe_int(
            artifact.get("collision_count"),
            default=0,
            minimum=0,
        )
        actual_outcomes["failed_count"] += _safe_int(
            artifact.get("failed_count"),
            default=0,
            minimum=0,
        )
    preview_counts = (
        preview_snapshot.get("estimated_outcomes")
        if isinstance(preview_snapshot, dict) and
        isinstance(preview_snapshot.get("estimated_outcomes"), dict)
        else {}
    )
    result["preview_snapshot"] = _sanitize_activity_value(
        preview_snapshot if isinstance(preview_snapshot, dict) else {}
    )
    result["actual_outcomes"] = actual_outcomes
    result["preview_actual_divergence"] = {
        field_name: actual_outcomes.get(field_name, 0) - _safe_int(
            preview_counts.get(field_name),
            default=0,
        )
        for field_name in actual_outcomes
    }
    critical_mismatch_count = sum((
        result["missing_count"],
        result["conflict_count"],
        result["stale_count"],
        result["source_missing_count"],
        result["unresolved_scope_count"],
        actual_outcomes["failed_count"],
    ))
    if critical_mismatch_count:
        result["readiness"] = "not_ready"
    elif (
        result["remaining_destination_only_owned_count"] or
        result["destination_only_unowned_count"] or
        result["unresolved_scope_count"]
    ):
        result["readiness"] = "ready_with_warnings"
    else:
        result["readiness"] = "ready"

    is_mirror = (
        migration_plan.get("migration_mode") == DATA_MANAGEMENT_MIGRATION_MODE_MIRROR and
        migration_plan.get("mirror_deletions_confirmed") is True
    )
    if is_mirror:
        preview_divergence = result["preview_actual_divergence"]
        deletion_blockers = []
        if not preview_counts:
            deletion_blockers.append("Mirror deletion requires a server-owned inventory preview.")
        if any(value != 0 for value in preview_divergence.values()):
            deletion_blockers.append("Migration outcomes diverged from the queued preview.")
        if critical_mismatch_count:
            deletion_blockers.append("Reconciliation found missing, stale, failed, or conflicting items.")
        if result["destination_only_unowned_count"]:
            deletion_blockers.append("Unowned destination-only items prevent an exact mirror.")
        candidate_iterator = _iter_mirror_deletion_candidates(
            job.get("id"),
            deletion_plan_id,
        )
        try:
            validated_candidate_count, candidate_blockers = _validate_mirror_deletion_candidates(
                candidate_iterator,
                heartbeat_callback=heartbeat,
                settings=settings,
                target_database=target_database,
            )
        except Exception as exc:
            failure_result = copy.deepcopy(result)
            failure_result.update({
                "readiness": "not_ready",
                "error": str(exc)[:1000],
            })
            fail_reconciliation(exc, failure_result=failure_result)
            raise
        deletion_blockers.extend(candidate_blockers)
        if validated_candidate_count != result["delete_candidate_count"]:
            deletion_blockers.append("Mirror deletion candidate count changed during validation.")
        if deletion_blockers:
            result["readiness"] = "not_ready"
            result["deletion_status"] = "blocked"
            result["deletion_blockers"] = sorted(set(deletion_blockers))[:20]
        else:
            target_search_write_gate_container = None
            target_search_write_fence = None
            requires_search_write_fence = any(
                report.get("service") == "ai_search" and
                _safe_int(report.get("delete_candidate_count"), default=0) > 0
                for report in service_reports
            )

            last_target_search_fence_renewal = 0.0

            def mirror_deletion_heartbeat(message, completed_count=0):
                nonlocal last_target_search_fence_renewal
                heartbeat(message, completed_count)
                refuse_groups_being_archived()
                if (
                    target_search_write_gate_container is not None and
                    target_search_write_fence is not None and
                    time.monotonic() - last_target_search_fence_renewal >=
                    DATA_MANAGEMENT_MIGRATION_HEARTBEAT_INTERVAL_SECONDS
                ):
                    renew_data_management_search_write_fence(
                        target_search_write_gate_container,
                        target_search_write_fence,
                        _get_target_search_write_fence_lease_seconds(settings),
                    )
                    last_target_search_fence_renewal = time.monotonic()

            try:
                if requires_search_write_fence:
                    target_search_write_gate_container = _get_target_data_management_search_write_gate_container(
                        target_database
                    )
                    target_search_write_fence = acquire_data_management_search_write_fence(
                        target_search_write_gate_container,
                        job.get("id"),
                        _get_target_search_write_fence_lease_seconds(settings),
                        heartbeat_callback=lambda: heartbeat(
                            "Waiting for target AI Search writers to drain before mirror deletion",
                            result.get("deleted_count", 0),
                        ),
                    )
                deletion_counts = _apply_mirror_deletion_candidates(
                    _iter_mirror_deletion_candidates(job.get("id"), deletion_plan_id),
                    heartbeat_callback=mirror_deletion_heartbeat,
                    settings=settings,
                    target_database=target_database,
                    manifest_append=append_reconciliation_manifest,
                    manifest_flush=flush_reconciliation_manifest,
                )
                if target_search_write_gate_container is not None:
                    release_data_management_search_write_fence(
                        target_search_write_gate_container,
                        target_search_write_fence,
                    )
            except DataManagementMigrationCanceledError:
                if target_search_write_gate_container is not None:
                    release_data_management_search_write_fence(
                        target_search_write_gate_container,
                        target_search_write_fence,
                    )
                raise
            except Exception as exc:
                failure_result = copy.deepcopy(result)
                failure_result.update({
                    "readiness": "not_ready",
                    "error": str(exc)[:1000],
                })
                fail_reconciliation(exc, failure_result=failure_result)
                raise
            flush_reconciliation_manifest()
            result["deleted_count"] = sum(deletion_counts.values())
            result["remaining_destination_only_owned_count"] = max(
                0,
                result["destination_only_owned_count"] - result["deleted_count"],
            )
            result["actual_outcomes"]["delete_count"] = result["deleted_count"]
            result["preview_actual_divergence"]["delete_count"] = (
                result["deleted_count"] - _safe_int(preview_counts.get("delete_count"), default=0)
            )
            result["deletion_status"] = "completed"
            result["deletion_counts"] = deletion_counts
            result["readiness"] = (
                "ready"
                if not result["preview_actual_divergence"]["delete_count"] else
                "not_ready"
            )
            heartbeat("Completed guarded mirror deletions", result["deleted_count"], force=True)
    else:
        result["actual_outcomes"]["delete_count"] = 0
        result["preview_actual_divergence"]["delete_count"] = (
            0 - _safe_int(preview_counts.get("delete_count"), default=0)
        )
    if result["readiness"] == "not_ready":
        stop_reconciliation_heartbeat()
        flush_reconciliation_manifest()
        migration_state = reconciliation_state_holder["state"]
        resource = (migration_state.get("resources") or {}).get(resource_name)
        if isinstance(resource, dict):
            resource["result"] = copy.deepcopy(result)
        _fail_migration_resource_checkpoint(
            job,
            migration_state,
            settings,
            resource_name,
            "Migration reconciliation is not ready for cutover.",
        )
        raise RuntimeError("Migration reconciliation is not ready for cutover.")
    stop_reconciliation_heartbeat()
    migration_state = reconciliation_state_holder["state"]
    _complete_migration_resource_checkpoint(
        job,
        migration_state,
        settings,
        resource_name,
        result,
        "Completed migration source/destination reconciliation",
    )
    return result


def _migration_selection_summary(migration_plan):
    return {
        target_type: {
            "mode": (migration_plan.get(target_type) or {}).get("mode"),
            "selected_count": len((migration_plan.get(target_type) or {}).get("ids") or []),
            "include_documents": bool((migration_plan.get(target_type) or {}).get("include_documents")),
        }
        for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPES
    }


def _job_lease_holder_id():
    return f"{socket.gethostname()}:{uuid.uuid4().hex}"


def _is_stale_job(job, stale_seconds=DATA_MANAGEMENT_DEFAULT_STALE_SECONDS):
    last_heartbeat = _parse_iso_datetime((job or {}).get("last_heartbeat_at") or (job or {}).get("updated_at"))
    if not last_heartbeat:
        return True
    return last_heartbeat <= _now_utc() - timedelta(seconds=stale_seconds)


def _read_job(job_id):
    return cosmos_data_management_jobs_container.read_item(item=job_id, partition_key=job_id)


def _get_migration_destination_lock_id(settings, migration_plan):
    """Use one global coordinator so partially overlapping migrations cannot race."""
    return f"{DATA_MANAGEMENT_MIGRATION_LOCK_PREFIX}_global"


def _get_migration_lock_lease_seconds(settings):
    configured_lease_seconds = _safe_int(
        (settings or {}).get("data_management_job_lease_seconds"),
        default=DATA_MANAGEMENT_DEFAULT_LEASE_SECONDS,
        minimum=60,
        maximum=7200,
    )
    minimum_quarantine_seconds = (
        DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS +
        DATA_MANAGEMENT_MIGRATION_LOCK_RECOVERY_GRACE_SECONDS
    )
    maximum_recovery_safe_seconds = (
        DATA_MANAGEMENT_DEFAULT_STALE_SECONDS -
        DATA_MANAGEMENT_RECOVERY_RESUBMIT_DELAY_SECONDS
    )
    return min(
        max(configured_lease_seconds, minimum_quarantine_seconds),
        maximum_recovery_safe_seconds,
    )


def _has_active_migration_destination_lock(job):
    """Return whether a coordinator lock remains active and clear only conclusively stale metadata."""
    lock = job.get("migration_coordinator_lock") if isinstance(job, dict) else None
    if not isinstance(lock, dict) or not lock.get("id") or not lock.get("lock_token"):
        if isinstance(job, dict):
            job.pop("migration_coordinator_lock", None)
        return False
    try:
        current_lock = _read_job(lock["id"])
    except (CosmosResourceNotFoundError, ResourceNotFoundError, KeyError):
        job.pop("migration_coordinator_lock", None)
        return False
    except Exception as exc:
        raise DataManagementMigrationLeaseLostError(
            "Migration destination coordinator lease could not be read while claiming a retry."
        ) from exc
    expires_at = _parse_iso_datetime(current_lock.get("expires_at"))
    lock_is_active = bool(
        current_lock.get("type") == DATA_MANAGEMENT_MIGRATION_LOCK_TYPE and
        expires_at and
        expires_at > _now_utc()
    )
    if not lock_is_active:
        job.pop("migration_coordinator_lock", None)
    return lock_is_active


def _acquire_migration_destination_lock(job, settings, migration_plan):
    """Acquire a destination-scoped lease so independent migration jobs cannot overlap."""
    if not isinstance(job, dict) or job.get("operation") != DATA_MANAGEMENT_OPERATION_MIGRATION:
        return None
    lock_id = _get_migration_destination_lock_id(settings, migration_plan)
    now = _now_utc()
    lease_seconds = _get_migration_lock_lease_seconds(settings)
    lock_document = {
        "id": lock_id,
        "type": DATA_MANAGEMENT_MIGRATION_LOCK_TYPE,
        "migration_job_id": job.get("id"),
        "lock_token": str(uuid.uuid4()),
        "acquired_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "lease_seconds": lease_seconds,
        "expires_at": (now + timedelta(seconds=lease_seconds)).isoformat(),
    }
    try:
        cosmos_data_management_jobs_container.create_item(body=lock_document)
    except Exception as exc:
        if getattr(exc, "status_code", None) != 409:
            raise
        existing_lock = _read_job(lock_id)
        expires_at = _parse_iso_datetime(existing_lock.get("expires_at"))
        if expires_at and expires_at > now:
            raise DataManagementSettingsValidationError(
                "Another Data Management migration is active for this destination. Wait for it to complete or expire before retrying."
            )
        replacement_lock = dict(existing_lock)
        replacement_lock.update(lock_document)
        try:
            cosmos_data_management_jobs_container.replace_item(
                item=lock_id,
                body=replacement_lock,
                etag=existing_lock.get("_etag"),
                match_condition=MatchConditions.IfNotModified,
            )
        except Exception as replace_exc:
            if getattr(replace_exc, "status_code", None) in {409, 412}:
                raise DataManagementSettingsValidationError(
                    "Another Data Management migration acquired this destination before the retry could start."
                ) from replace_exc
            raise

    job["migration_coordinator_lock"] = {
        "id": lock_id,
        "lock_token": lock_document["lock_token"],
        "lease_seconds": lease_seconds,
        "expires_at": lock_document["expires_at"],
    }
    return job["migration_coordinator_lock"]


def _renew_migration_destination_lock(job, settings=None):
    """Renew and verify the exclusive destination lease held by this worker."""
    lock = job.get("migration_coordinator_lock") if isinstance(job, dict) else None
    if not isinstance(lock, dict) or not lock.get("id"):
        return
    now = _now_utc()
    try:
        current_lock = _read_job(lock["id"])
    except Exception as exc:
        raise DataManagementMigrationLeaseLostError(
            "Migration destination coordinator lease could not be read."
        ) from exc
    if (
        current_lock.get("type") != DATA_MANAGEMENT_MIGRATION_LOCK_TYPE or
        current_lock.get("migration_job_id") != job.get("id") or
        current_lock.get("lock_token") != lock.get("lock_token")
    ):
        raise DataManagementMigrationLeaseLostError(
            "Migration destination coordinator lease was superseded."
        )
    expires_at = _parse_iso_datetime(current_lock.get("expires_at"))
    if expires_at is None or expires_at <= now:
        raise DataManagementMigrationLeaseLostError(
            "Migration destination coordinator lease expired."
        )
    lease_seconds = _get_migration_lock_lease_seconds({
        "data_management_job_lease_seconds": (
            (settings or {}).get("data_management_job_lease_seconds") or
            lock.get("lease_seconds")
        ),
    })
    current_lock["updated_at"] = now.isoformat()
    current_lock["expires_at"] = (
        now + timedelta(seconds=lease_seconds)
    ).isoformat()
    try:
        renewed_lock = cosmos_data_management_jobs_container.replace_item(
            item=current_lock.get("id"),
            body=current_lock,
            etag=current_lock.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        if getattr(exc, "status_code", None) in {409, 412}:
            raise DataManagementMigrationLeaseLostError(
                "Migration destination coordinator lease changed during renewal."
            ) from exc
        raise
    lock["expires_at"] = renewed_lock.get("expires_at", current_lock["expires_at"])
    lock["lease_seconds"] = lease_seconds


def _release_migration_destination_lock(job):
    """Release only the destination coordinator lease token owned by this job."""
    lock = job.get("migration_coordinator_lock") if isinstance(job, dict) else None
    if not isinstance(lock, dict) or not lock.get("id"):
        return
    try:
        current_lock = _read_job(lock["id"])
    except Exception:
        return
    if (
        current_lock.get("type") != DATA_MANAGEMENT_MIGRATION_LOCK_TYPE or
        current_lock.get("migration_job_id") != job.get("id") or
        current_lock.get("lock_token") != lock.get("lock_token")
    ):
        return
    try:
        cosmos_data_management_jobs_container.delete_item(
            item=current_lock.get("id"),
            partition_key=current_lock.get("id"),
            etag=current_lock.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception:
        return


def _get_backup_source_scope(job=None):
    """Return the source identity shared by full and partial primary-app backups."""
    state = (job or {}).get("backup_state") if isinstance(job, dict) else None
    if isinstance(state, dict) and _safe_text(state.get("source_scope")):
        return _safe_text(state.get("source_scope"))
    return _safe_text((job or {}).get("source_scope"), DATA_MANAGEMENT_BACKUP_SOURCE_SCOPE)


def _get_backup_source_lock_id(source_scope):
    """Create a stable lock id without exposing a source locator in the job id."""
    source_hash = hashlib.sha256(
        _safe_text(source_scope, DATA_MANAGEMENT_BACKUP_SOURCE_SCOPE).encode("utf-8")
    ).hexdigest()[:24]
    return f"{DATA_MANAGEMENT_BACKUP_LOCK_PREFIX}_{source_hash}"


def _get_backup_lock_lease_seconds(settings):
    return _get_data_management_job_lease_seconds(settings)


def _read_active_backup_source_lock(source_scope):
    """Return the active source lock, clearing no state when it is absent or expired."""
    lock_id = _get_backup_source_lock_id(source_scope)
    try:
        lock = _read_job(lock_id)
    except (CosmosResourceNotFoundError, ResourceNotFoundError, KeyError):
        return None
    except Exception as exc:
        if getattr(exc, "status_code", None) == 404:
            return None
        raise
    expires_at = _parse_iso_datetime(lock.get("expires_at"))
    if (
        lock.get("type") != DATA_MANAGEMENT_BACKUP_LOCK_TYPE or
        expires_at is None or
        expires_at <= _now_utc()
    ):
        return None
    return lock


def _has_active_backup_source_lock(job):
    """Return whether any worker still owns the backup source scope."""
    source_scope = _get_backup_source_scope(job)
    try:
        return _read_active_backup_source_lock(source_scope) is not None
    except Exception as exc:
        raise DataManagementBackupLeaseLostError(
            "Backup source lock could not be verified while claiming the job."
        ) from exc


def _acquire_backup_source_lock(job, settings):
    """Acquire the primary source lease before a backup reads or writes artifacts."""
    if not isinstance(job, dict) or job.get("operation") != DATA_MANAGEMENT_OPERATION_BACKUP:
        return None
    source_scope = _get_backup_source_scope(job)
    lock_id = _get_backup_source_lock_id(source_scope)
    now = _now_utc()
    lease_seconds = _get_backup_lock_lease_seconds(settings)
    lock_document = {
        "id": lock_id,
        "type": DATA_MANAGEMENT_BACKUP_LOCK_TYPE,
        "source_scope": source_scope,
        "backup_job_id": job.get("id"),
        "lease_generation": _safe_int(job.get("lease_generation"), default=0, minimum=1),
        "lock_token": str(uuid.uuid4()),
        "acquired_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "lease_seconds": lease_seconds,
        "expires_at": (now + timedelta(seconds=lease_seconds)).isoformat(),
    }
    try:
        cosmos_data_management_jobs_container.create_item(body=lock_document)
    except Exception as exc:
        if getattr(exc, "status_code", None) != 409:
            raise
        existing_lock = _read_job(lock_id)
        expires_at = _parse_iso_datetime(existing_lock.get("expires_at"))
        if (
            existing_lock.get("type") == DATA_MANAGEMENT_BACKUP_LOCK_TYPE and
            expires_at and expires_at > now
        ):
            raise DataManagementBackupOverlapError(
                "Another full or partial backup is active for this source."
            ) from exc
        replacement_lock = dict(existing_lock)
        replacement_lock.update(lock_document)
        try:
            cosmos_data_management_jobs_container.replace_item(
                item=lock_id,
                body=replacement_lock,
                etag=existing_lock.get("_etag"),
                match_condition=MatchConditions.IfNotModified,
            )
        except Exception as replace_exc:
            if getattr(replace_exc, "status_code", None) in {409, 412}:
                raise DataManagementBackupOverlapError(
                    "Another backup acquired this source before the worker could start."
                ) from replace_exc
            raise

    job["backup_source_lock"] = {
        "id": lock_id,
        "source_scope": source_scope,
        "lock_token": lock_document["lock_token"],
        "lease_generation": lock_document["lease_generation"],
        "lease_seconds": lease_seconds,
        "expires_at": lock_document["expires_at"],
    }
    return job["backup_source_lock"]


def _renew_backup_source_lock(job, settings=None):
    """Renew the source lock only when this exact fenced job attempt owns it."""
    lock = job.get("backup_source_lock") if isinstance(job, dict) else None
    if not isinstance(lock, dict) or not lock.get("id"):
        raise DataManagementBackupLeaseLostError("Backup worker has no source lock to renew.")
    now = _now_utc()
    try:
        current_lock = _read_job(lock["id"])
    except Exception as exc:
        raise DataManagementBackupLeaseLostError(
            "Backup source lock could not be read."
        ) from exc
    if (
        current_lock.get("type") != DATA_MANAGEMENT_BACKUP_LOCK_TYPE or
        current_lock.get("backup_job_id") != job.get("id") or
        current_lock.get("lock_token") != lock.get("lock_token") or
        _safe_int(current_lock.get("lease_generation"), default=0) !=
        _safe_int(job.get("lease_generation"), default=0)
    ):
        raise DataManagementBackupLeaseLostError(
            "Backup source lock was superseded by another worker."
        )
    expires_at = _parse_iso_datetime(current_lock.get("expires_at"))
    if expires_at is None or expires_at <= now:
        raise DataManagementBackupLeaseLostError("Backup source lock expired.")
    lease_seconds = _get_backup_lock_lease_seconds({
        "data_management_job_lease_seconds": (
            (settings or {}).get("data_management_job_lease_seconds") or
            lock.get("lease_seconds")
        ),
    })
    current_lock["updated_at"] = now.isoformat()
    current_lock["expires_at"] = (now + timedelta(seconds=lease_seconds)).isoformat()
    try:
        renewed_lock = cosmos_data_management_jobs_container.replace_item(
            item=current_lock.get("id"),
            body=current_lock,
            etag=current_lock.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        if getattr(exc, "status_code", None) in {409, 412}:
            raise DataManagementBackupLeaseLostError(
                "Backup source lock changed during renewal."
            ) from exc
        raise
    lock["expires_at"] = renewed_lock.get("expires_at", current_lock["expires_at"])
    lock["lease_seconds"] = lease_seconds


def _release_backup_source_lock(job):
    """Release only the source lock token owned by this backup attempt."""
    lock = job.get("backup_source_lock") if isinstance(job, dict) else None
    if not isinstance(lock, dict) or not lock.get("id"):
        return
    try:
        current_lock = _read_job(lock["id"])
    except Exception:
        return
    if (
        current_lock.get("type") != DATA_MANAGEMENT_BACKUP_LOCK_TYPE or
        current_lock.get("backup_job_id") != job.get("id") or
        current_lock.get("lock_token") != lock.get("lock_token")
    ):
        return
    try:
        cosmos_data_management_jobs_container.delete_item(
            item=current_lock.get("id"),
            partition_key=current_lock.get("id"),
            etag=current_lock.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception:
        return


def _assert_backup_job_lease(job, allow_cancel_requested=False):
    """Fence a stale or canceled backup worker before its next durable boundary."""
    if not isinstance(job, dict) or job.get("operation") != DATA_MANAGEMENT_OPERATION_BACKUP:
        return
    lease_holder_id = _safe_text(job.get("lease_holder_id"))
    if not lease_holder_id:
        raise DataManagementBackupLeaseLostError("Backup worker has no durable job lease.")
    try:
        persisted_job = _read_job(job.get("id"))
    except Exception as exc:
        raise DataManagementBackupLeaseLostError(
            "Backup worker could not verify its durable job lease."
        ) from exc
    if persisted_job.get("cancel_requested_at") and not allow_cancel_requested:
        raise DataManagementBackupCanceledError(
            "Backup cancellation was requested by an administrator."
        )
    persisted_expiry = _parse_iso_datetime(persisted_job.get("lease_expires_at"))
    if (
        persisted_job.get("status") != DATA_MANAGEMENT_STATUS_RUNNING or
        _safe_text(persisted_job.get("lease_holder_id")) != lease_holder_id or
        _safe_int(persisted_job.get("lease_generation"), default=0) !=
        _safe_int(job.get("lease_generation"), default=0) or
        persisted_expiry is None or
        persisted_expiry <= _now_utc()
    ):
        raise DataManagementBackupLeaseLostError(
            "Backup worker lease was superseded or expired."
        )
    if persisted_job.get("_etag"):
        job["_etag"] = persisted_job.get("_etag")
    _renew_backup_source_lock(job)


def _assert_data_management_job_lease(job, allow_cancel_requested=False):
    """Dispatch durable lease checks to the owning Data Management operation."""
    if not isinstance(job, dict):
        return
    if job.get("operation") == DATA_MANAGEMENT_OPERATION_MIGRATION:
        _assert_migration_job_lease(job, allow_cancel_requested=allow_cancel_requested)
    elif job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP:
        _assert_backup_job_lease(job, allow_cancel_requested=allow_cancel_requested)
    elif job.get("operation") == DATA_MANAGEMENT_OPERATION_RESTORE:
        _assert_restore_job_lease(job, allow_cancel_requested=allow_cancel_requested)
    elif job.get("operation") == DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE:
        _assert_workspace_archive_job_lease(job)


def _assert_workspace_archive_job_lease(job):
    """Stop a canceled or superseded archive worker before its next saved step."""
    try:
        persisted_job = _read_job(job.get("id"))
    except Exception as exc:
        raise DataManagementArchiveLeaseLostError(
            "Archive worker could not verify its durable job lease."
        ) from exc
    persisted_expiry = _parse_iso_datetime(persisted_job.get("lease_expires_at"))
    if (
        not _safe_text(job.get("lease_holder_id")) or
        persisted_job.get("status") != DATA_MANAGEMENT_STATUS_RUNNING or
        persisted_job.get("lease_holder_id") != job.get("lease_holder_id") or
        persisted_job.get("lease_generation") != job.get("lease_generation") or
        persisted_expiry is None or
        persisted_expiry <= _now_utc()
    ):
        raise DataManagementArchiveLeaseLostError("Archive worker lease was superseded or expired.")
    if persisted_job.get("cancel_requested_at"):
        raise DataManagementArchiveCanceledError("Archive cancellation was requested by an administrator.")
    job["_etag"] = persisted_job.get("_etag")


def _assert_restore_job_lease(job, allow_cancel_requested=False):
    """Stop a stale restore worker before it mutates another target resource."""
    if not isinstance(job, dict) or job.get("operation") != DATA_MANAGEMENT_OPERATION_RESTORE:
        return
    lease_holder_id = _safe_text(job.get("lease_holder_id"))
    if not lease_holder_id:
        raise DataManagementRestoreLeaseLostError("Restore worker has no durable job lease.")
    try:
        persisted_job = _read_job(job.get("id"))
    except Exception as exc:
        raise DataManagementRestoreLeaseLostError(
            "Restore worker could not verify its durable job lease."
        ) from exc
    if persisted_job.get("cancel_requested_at") and not allow_cancel_requested:
        raise DataManagementRestoreCanceledError(
            "Restore cancellation was requested by an administrator."
        )
    persisted_expiry = _parse_iso_datetime(persisted_job.get("lease_expires_at"))
    if (
        persisted_job.get("status") != DATA_MANAGEMENT_STATUS_RUNNING or
        _safe_text(persisted_job.get("lease_holder_id")) != lease_holder_id or
        _safe_int(persisted_job.get("lease_generation"), default=0) !=
        _safe_int(job.get("lease_generation"), default=0) or
        persisted_expiry is None or
        persisted_expiry <= _now_utc()
    ):
        raise DataManagementRestoreLeaseLostError(
            "Restore worker lease was superseded or expired."
        )
    if persisted_job.get("_etag"):
        job["_etag"] = persisted_job.get("_etag")


def _run_backup_transfer_with_heartbeat(job, settings, message, transfer):
    """Renew the fenced backup lease while one blocking storage call is in flight."""
    stop_event = Event()
    failure_holder = {}

    def renew():
        while not stop_event.wait(DATA_MANAGEMENT_BACKUP_HEARTBEAT_INTERVAL_SECONDS):
            try:
                _persist_backup_heartbeat(job, settings, message)
            except Exception as exc:
                failure_holder["error"] = exc
                stop_event.set()
                return

    heartbeat_thread = Thread(target=renew, daemon=True)
    heartbeat_thread.start()
    try:
        result = transfer()
    finally:
        stop_event.set()
        heartbeat_thread.join(timeout=5.0)
    if failure_holder.get("error"):
        raise failure_holder["error"]
    _assert_backup_job_lease(job)
    return result


def _assert_migration_job_lease(job, allow_cancel_requested=False):
    """Stop a stale migration worker before it schedules another remote action."""
    if not isinstance(job, dict) or job.get("operation") != DATA_MANAGEMENT_OPERATION_MIGRATION:
        return
    lease_holder_id = _safe_text(job.get("lease_holder_id"))
    if not lease_holder_id:
        return
    try:
        persisted_job = _read_job(job.get("id"))
    except Exception as exc:
        raise DataManagementMigrationLeaseLostError(
            "Migration worker could not verify its durable job lease."
        ) from exc

    persisted_expiry = _parse_iso_datetime(persisted_job.get("lease_expires_at"))
    if (
        persisted_job.get("status") != DATA_MANAGEMENT_STATUS_RUNNING or
        _safe_text(persisted_job.get("lease_holder_id")) != lease_holder_id or
        persisted_expiry is None or
        persisted_expiry <= _now_utc()
    ):
        raise DataManagementMigrationLeaseLostError(
            "Migration worker lease was superseded or expired."
        )
    if persisted_job.get("cancel_requested_at") and not allow_cancel_requested:
        raise DataManagementMigrationCanceledError(
            "Migration cancellation was requested by an administrator."
        )
    if persisted_job.get("_etag"):
        job["_etag"] = persisted_job.get("_etag")
    _renew_migration_destination_lock(job)
    _renew_target_migration_coordinator(job, None)


def _replace_job(job):
    return cosmos_data_management_jobs_container.replace_item(
        item=job.get("id"),
        body=job,
        etag=job.get("_etag"),
        match_condition=MatchConditions.IfNotModified,
    )


def _sanitize_activity_value(value):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        sanitized = {}
        for key, nested_value in value.items():
            normalized_key = str(key)
            normalized_key_lower = normalized_key.lower()
            safe_key_metadata_fields = {"partition_key_path", "encryption_key_storage"}
            is_sensitive_field = (
                normalized_key_lower not in safe_key_metadata_fields
                and (
                    any(secret_marker in normalized_key_lower for secret_marker in ("secret", "password", "connection_string", "credential", "token"))
                    or normalized_key_lower.endswith("_key")
                    or normalized_key_lower in {"key", "account_key", "target_cosmos_key"}
                )
            )
            if is_sensitive_field:
                sanitized[normalized_key] = DATA_MANAGEMENT_REDACTED_VALUE
            else:
                sanitized[normalized_key] = _sanitize_activity_value(nested_value)
        return sanitized
    if isinstance(value, (list, tuple, set)):
        return [_sanitize_activity_value(item) for item in value]
    return str(value)


def _log_data_management_activity(job, action, status, message, details=None):
    if not isinstance(job, dict):
        return

    now = _now_iso()
    job_id = _safe_text(job.get("id"))
    activity_record = {
        "id": str(uuid.uuid4()),
        "user_id": _safe_text(job.get("requested_by"), "system") or "system",
        "activity_type": "data_management",
        "timestamp": now,
        "created_at": now,
        "action": _safe_text(action),
        "description": _safe_text(message),
        "workspace_type": "admin",
        "workspace_context": {
            "action": _safe_text(action),
            "job_id": job_id,
            "operation": _safe_text(job.get("operation")),
            "backup_type": _safe_text(job.get("backup_type")),
        },
        "additional_context": {
            "job_id": job_id,
            "operation": _safe_text(job.get("operation")),
            "backup_type": _safe_text(job.get("backup_type")),
            "status": _safe_text(status),
            "scheduled": bool(job.get("scheduled")),
            "progress": _sanitize_activity_value(job.get("progress") if isinstance(job.get("progress"), dict) else {}),
            "details": _sanitize_activity_value(details if isinstance(details, dict) else {}),
        },
    }
    if job.get("requested_by_email"):
        activity_record["admin_email"] = _safe_text(job.get("requested_by_email"))
        activity_record["admin"] = {
            "user_id": activity_record["user_id"],
            "email": _safe_text(job.get("requested_by_email")),
        }

    try:
        app_config.cosmos_activity_logs_container.create_item(body=activity_record)
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Failed to write job activity record.",
            {"job_id": job_id, "action": action, "error": str(exc)},
            level=logging.WARNING,
        )


def _normalize_data_management_backup_plan(settings, backup_type, options=None, source_cutoff_at=None):
    """Build the secret-free immutable plan used by one full or partial backup."""
    normalized_backup_type = _safe_text(backup_type)
    if normalized_backup_type not in DATA_MANAGEMENT_BACKUP_TYPES:
        raise DataManagementSettingsValidationError("Backup jobs must be full or partial.")
    source_options = options if isinstance(options, dict) else {}
    source_cutoff = _safe_text(source_cutoff_at) or _now_iso()
    parsed_cutoff = _parse_iso_datetime(source_cutoff) or _now_utc()
    cosmos_cutoff_epoch = int(parsed_cutoff.timestamp()) - 1
    last_successful_cutoff = (
        _safe_text((settings or {}).get("last_partial_backup_completed_at")) or
        _safe_text((settings or {}).get("last_full_backup_completed_at"))
    )
    inclusion_defaults = {
        "include_cosmos": _safe_bool((settings or {}).get("include_cosmos"), True),
        "include_ai_search": _safe_bool((settings or {}).get("include_ai_search"), True),
        "include_source_blobs": _safe_bool((settings or {}).get("include_source_blobs"), True),
    }
    inclusions = {
        field_name: _safe_bool(source_options.get(field_name), default_value)
        if field_name in source_options else default_value
        for field_name, default_value in inclusion_defaults.items()
    }
    partial_backup = normalized_backup_type == DATA_MANAGEMENT_BACKUP_PARTIAL
    encryption_key_storage = _safe_text((settings or {}).get("encryption_key_storage"))
    encryption_reference = (
        _resolve_backup_encryption_reference(settings)
        if encryption_key_storage == "key_vault" else
        ""
    )
    return {
        "backup_type": normalized_backup_type,
        "source_scope": DATA_MANAGEMENT_BACKUP_SOURCE_SCOPE,
        "source_cutoff_at": source_cutoff,
        "cosmos_source_cutoff_epoch": cosmos_cutoff_epoch,
        "source_lower_bound_at": last_successful_cutoff if partial_backup else None,
        "differential_mode": "latest_item_state" if partial_backup else "full_snapshot",
        "source_cutoff_semantics": {
            "upper_bound": "inclusive",
            "cosmos_upper_bound": "strictly_before_captured_second",
            "lower_bound": "inclusive" if partial_backup and last_successful_cutoff else "not_applicable",
            "deletion_policy": "none",
            "deleted_source_behavior": "non_destructive_not_recorded_as_delete",
        },
        "include_cosmos": inclusions["include_cosmos"],
        "include_ai_search": inclusions["include_ai_search"],
        "include_source_blobs": inclusions["include_source_blobs"],
        "backup_storage_container_name": _safe_text(
            (settings or {}).get("backup_storage_container_name"),
            "simplechat-backups",
        ),
        "backup_storage_path_prefix": _safe_text(
            (settings or {}).get("backup_storage_path_prefix"),
            "simplechat-backups",
        ).strip("/"),
        "storage_identity": _build_backup_storage_identity(settings),
        "encryption_enabled": _safe_bool((settings or {}).get("encryption_enabled"), True),
        "encryption_key_storage": encryption_key_storage,
        "encryption_key_reference": encryption_reference,
        "encryption_key_fingerprint": _build_backup_encryption_key_fingerprint(
            settings,
            key_reference=(
                encryption_reference or
                _safe_text((settings or {}).get("encryption_key_reference"))
            ),
        ),
        "cosmos_execution": {
            "max_parallel_operations": _get_backup_parallel_operations(settings),
            "retry_count": _get_backup_retry_count(settings),
            "temporary_source_ru_enabled": _safe_bool(
                (settings or {}).get("backup_temporary_source_ru_enabled"),
                False,
            ),
            "temporary_source_ru": _get_backup_temporary_source_ru(settings),
            "capacity_failure_policy": _get_backup_capacity_failure_policy(settings),
        },
        "ai_search_execution": {
            "max_parallel_operations": min(
                _get_backup_parallel_operations(settings),
                DATA_MANAGEMENT_SEARCH_BACKUP_MAX_INDEX_CONCURRENCY,
            ),
            "retry_count": _get_backup_retry_count(settings),
            "page_size": DATA_MANAGEMENT_SEARCH_BACKUP_PAGE_SIZE,
            "clean_page_recovery_count": DATA_MANAGEMENT_SEARCH_BACKUP_CLEAN_PAGE_RECOVERY_COUNT,
        },
        "source_blob_execution": {
            "max_parallel_operations": _get_backup_blob_parallel_operations(settings),
            "chunk_size_mib": (
                _get_backup_blob_chunk_size_bytes(settings) // (1024 * 1024)
            ),
            "retry_count": _get_backup_blob_retry_count(settings),
            "clean_transfer_recovery_count": DATA_MANAGEMENT_BLOB_BACKUP_CLEAN_TRANSFER_RECOVERY_COUNT,
        },
        "resource_contract": ["cosmos", "ai_search", "source_blobs"],
    }


def _build_backup_storage_identity(settings):
    """Hash storage routing without persisting a connection string or credential."""
    auth_type = _safe_text(
        (settings or {}).get("backup_storage_authentication_type"),
        "managed_identity",
    )
    connection_string = _safe_text((settings or {}).get("backup_storage_connection_string"))
    endpoint = _safe_text((settings or {}).get("backup_storage_blob_endpoint")).rstrip("/")
    identity_source = connection_string if auth_type == "connection_string" else endpoint
    return build_backup_configuration_fingerprint({
        "authentication_type": auth_type,
        "identity_hash": hashlib.sha256(identity_source.encode("utf-8")).hexdigest(),
    })


def _build_backup_encryption_key_fingerprint(settings, key_reference=None):
    """Retain encryption-key continuity without retaining a key reference in the plan."""
    return hashlib.sha256(
        _safe_text(
            key_reference if key_reference is not None else
            (settings or {}).get("encryption_key_reference")
        ).encode("utf-8")
    ).hexdigest()


def _resolve_backup_encryption_reference(settings):
    """Pin Key Vault-backed backups to one secret version for all retry attempts."""
    key_reference = _safe_text((settings or {}).get("encryption_key_reference"))
    if not key_reference or _safe_text((settings or {}).get("encryption_key_storage")) != "key_vault":
        return key_reference
    try:
        from functions_keyvault import resolve_secret_reference_version

        resolved_reference = _safe_text(resolve_secret_reference_version(key_reference))
        reference_parts = [
            part for part in resolved_reference.split("/")
            if part
        ]
        if (
            not resolved_reference.lower().startswith("https://") or
            len(reference_parts) < 4 or
            "secrets" not in reference_parts
        ):
            raise ValueError("Key Vault did not return a version-pinned secret reference.")
        return resolved_reference
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Backup encryption version could not be resolved.",
            {"error": str(exc)},
            level=logging.ERROR,
        )
        raise DataManagementSettingsValidationError(
            "Backup encryption key version could not be resolved. Queue the backup after Key Vault access is restored."
        ) from exc


def _build_backup_lineage_id(backup_plan):
    """Keep latest-only state isolated when backup artifacts change destination or key."""
    plan = backup_plan if isinstance(backup_plan, dict) else {}
    return build_backup_configuration_fingerprint({
        "storage_identity": _safe_text(plan.get("storage_identity")),
        "backup_storage_container_name": _safe_text(plan.get("backup_storage_container_name")),
        "backup_storage_path_prefix": _safe_text(plan.get("backup_storage_path_prefix")).strip("/"),
        "encryption_enabled": _safe_bool(plan.get("encryption_enabled")),
        "encryption_key_fingerprint": _safe_text(plan.get("encryption_key_fingerprint")),
    })


def _get_restore_backup_job(backup_id):
    safe_backup_id = _safe_text(backup_id)
    if not safe_backup_id:
        raise DataManagementSettingsValidationError("Choose a backup before running restore review.")
    job = get_data_management_job(safe_backup_id)
    if not job or job.get("operation") != DATA_MANAGEMENT_OPERATION_BACKUP:
        raise DataManagementSettingsValidationError("Selected backup was not found.")
    if job.get("status") not in {
        DATA_MANAGEMENT_STATUS_COMPLETED,
        DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
    }:
        raise DataManagementSettingsValidationError("Only completed backups can be restored.")
    return job


def _normalize_data_management_restore_plan(options=None, backup_job=None, require_confirmation=False):
    """Build the secret-free immutable plan used by one restore job."""
    source = options if isinstance(options, dict) else {}
    restore_plan = source.get("restore_plan") if isinstance(source.get("restore_plan"), dict) else source
    backup_id = _safe_text(
        restore_plan.get("backup_id") or
        restore_plan.get("source_backup_id") or
        source.get("backup_id") or
        source.get("source_backup_id")
    )
    selected_backup = backup_job if isinstance(backup_job, dict) else _get_restore_backup_job(backup_id)
    backup_plan = selected_backup.get("backup_plan") if isinstance(selected_backup.get("backup_plan"), dict) else {}
    backup_result = selected_backup.get("result") if isinstance(selected_backup.get("result"), dict) else {}
    manifest_path = _safe_text(backup_result.get("manifest_path") or (selected_backup.get("backup_state") or {}).get("manifest", {}).get("path"))
    if not manifest_path:
        raise DataManagementSettingsValidationError("Selected backup does not have a durable manifest.")

    restore_policy = _safe_text(
        restore_plan.get("restore_policy") or restore_plan.get("policy"),
        DATA_MANAGEMENT_RESTORE_POLICY_CREATE_ONLY,
    )
    if restore_policy not in DATA_MANAGEMENT_RESTORE_POLICIES:
        restore_policy = DATA_MANAGEMENT_RESTORE_POLICY_CREATE_ONLY
    overwrite_confirmed = _safe_bool(restore_plan.get("overwrite_confirmed"), False)
    overwrite_phrase = _safe_text(restore_plan.get("overwrite_confirmation_phrase"))
    if restore_policy == DATA_MANAGEMENT_RESTORE_POLICY_OVERWRITE:
        phrase_matches = hmac.compare_digest(
            overwrite_phrase,
            DATA_MANAGEMENT_RESTORE_OVERWRITE_CONFIRMATION,
        )
        if require_confirmation and (not overwrite_confirmed or not phrase_matches):
            raise DataManagementSettingsValidationError(
                "Overwrite restore requires a separate confirmation phrase."
            )
    else:
        overwrite_confirmed = False
        overwrite_phrase = ""

    return {
        "source_backup_id": selected_backup.get("id"),
        "source_backup_type": selected_backup.get("backup_type"),
        "source_backup_completed_at": selected_backup.get("completed_at"),
        "source_backup_status": selected_backup.get("status"),
        "source_backup_manifest_path": manifest_path,
        "base_prefix": _safe_text(backup_result.get("base_prefix")),
        "restore_policy": restore_policy,
        "overwrite_confirmed": overwrite_confirmed,
        "include_cosmos": _safe_bool(
            restore_plan.get("include_cosmos"),
            _safe_bool(backup_plan.get("include_cosmos"), True),
        ),
        "include_ai_search": _safe_bool(
            restore_plan.get("include_ai_search"),
            _safe_bool(backup_plan.get("include_ai_search"), True),
        ),
        "include_source_blobs": _safe_bool(
            restore_plan.get("include_source_blobs"),
            _safe_bool(backup_plan.get("include_source_blobs"), True),
        ),
        "backup_storage_container_name": _safe_text(backup_plan.get("backup_storage_container_name")),
        "backup_storage_path_prefix": _safe_text(backup_plan.get("backup_storage_path_prefix")).strip("/"),
        "backup_storage_identity": _safe_text(backup_plan.get("storage_identity")),
        "backup_encryption_enabled": _safe_bool(backup_plan.get("encryption_enabled"), False),
        "backup_encryption_key_storage": _safe_text(backup_plan.get("encryption_key_storage")),
        "backup_encryption_key_reference": _safe_text(backup_plan.get("encryption_key_reference")),
        "backup_encryption_key_fingerprint": _safe_text(backup_plan.get("encryption_key_fingerprint")),
        "deletion_policy": _safe_text(backup_plan.get("deletion_policy") or (backup_plan.get("source_cutoff_semantics") or {}).get("deletion_policy")),
        "source_cutoff_at": _safe_text(backup_plan.get("source_cutoff_at")),
        "source_lower_bound_at": _safe_text(backup_plan.get("source_lower_bound_at")),
        "differential_mode": _safe_text(backup_plan.get("differential_mode")),
    }


def _restore_review_fingerprint(settings, restore_plan):
    """Bind a restore review to target routing and the immutable restore plan."""
    plan = restore_plan if isinstance(restore_plan, dict) else {}
    normalized_settings = normalize_data_management_settings(existing_settings=settings)
    target_identity = {
        "target_cosmos_authentication_type": _safe_text(normalized_settings.get("target_cosmos_authentication_type")),
        "target_cosmos_endpoint_hash": hashlib.sha256(
            _safe_text(normalized_settings.get("target_cosmos_endpoint")).lower().encode("utf-8")
        ).hexdigest(),
        "target_ai_search_authentication_type": _safe_text(normalized_settings.get("target_ai_search_authentication_type")),
        "target_ai_search_endpoint_hash": hashlib.sha256(
            _safe_text(normalized_settings.get("target_ai_search_endpoint")).lower().encode("utf-8")
        ).hexdigest(),
        "target_enhanced_citations_storage_authentication_type": _safe_text(
            normalized_settings.get("target_enhanced_citations_storage_authentication_type")
        ),
        "target_enhanced_citations_storage_endpoint_hash": hashlib.sha256(
            _safe_text(normalized_settings.get("target_enhanced_citations_storage_blob_endpoint")).lower().encode("utf-8")
        ).hexdigest(),
        "restore_policy": _safe_text(plan.get("restore_policy")),
    }
    return build_restore_configuration_fingerprint({
        "restore_plan": plan,
        "target_identity": target_identity,
    })


def get_data_management_restore_review_fingerprint(settings=None, restore_plan=None):
    """Return the execution fingerprint for current restore settings and plan."""
    normalized_settings = _normalize_data_management_settings_from_payload(settings)
    normalized_plan = _normalize_data_management_restore_plan(
        restore_plan if isinstance(restore_plan, dict) else {},
    )
    return _restore_review_fingerprint(normalized_settings, normalized_plan)


def _restore_review_admin_hash(admin_user_id):
    normalized_user_id = _safe_text(admin_user_id)
    if not normalized_user_id or normalized_user_id == "unknown":
        raise DataManagementSettingsValidationError(
            "An authenticated administrator is required for restore review."
        )
    return hashlib.sha256(normalized_user_id.encode("utf-8")).hexdigest()


def create_data_management_restore_review_authorization(admin_user_id, review_fingerprint):
    """Persist one short-lived, admin-bound authorization for a ready restore review."""
    normalized_fingerprint = _safe_text(review_fingerprint)
    if not normalized_fingerprint:
        raise DataManagementSettingsValidationError("Restore review fingerprint is required.")
    now = _now_utc()
    authorization_id = str(uuid.uuid4())
    authorization = {
        "id": authorization_id,
        "type": DATA_MANAGEMENT_RESTORE_REVIEW_TYPE,
        "status": "ready",
        "admin_hash": _restore_review_admin_hash(admin_user_id),
        "review_fingerprint": normalized_fingerprint,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=DATA_MANAGEMENT_RESTORE_REVIEW_TTL_SECONDS)).isoformat(),
    }
    created = cosmos_data_management_jobs_container.create_item(body=authorization)
    return {
        "authorization_token": created.get("id", authorization_id),
        "authorization_expires_at": created.get("expires_at", authorization["expires_at"]),
    }


def _read_data_management_restore_review_authorization(
    authorization_token,
    admin_user_id,
    review_fingerprint,
    allow_expired=False,
):
    normalized_token = _safe_text(authorization_token)
    normalized_fingerprint = _safe_text(review_fingerprint)
    if not normalized_token or not normalized_fingerprint:
        raise DataManagementSettingsValidationError("A current restore review authorization is required.")
    try:
        authorization = cosmos_data_management_jobs_container.read_item(
            item=normalized_token,
            partition_key=normalized_token,
        )
    except (CosmosResourceNotFoundError, KeyError, ResourceNotFoundError) as exc:
        raise DataManagementSettingsValidationError(
            "Restore review authorization is invalid or expired."
        ) from exc
    expires_at = _parse_iso_datetime(authorization.get("expires_at"))
    if (
        authorization.get("type") != DATA_MANAGEMENT_RESTORE_REVIEW_TYPE or
        (not allow_expired and (not expires_at or expires_at <= _now_utc())) or
        not hmac.compare_digest(
            _safe_text(authorization.get("admin_hash")),
            _restore_review_admin_hash(admin_user_id),
        ) or
        not hmac.compare_digest(
            _safe_text(authorization.get("review_fingerprint")),
            normalized_fingerprint,
        )
    ):
        raise DataManagementSettingsValidationError(
            "Restore review authorization is invalid or expired."
        )
    return authorization


def reserve_data_management_restore_review_authorization(
    authorization_token,
    admin_user_id,
    review_fingerprint,
):
    """Reserve one ready restore authorization before durable job creation."""
    authorization = _read_data_management_restore_review_authorization(
        authorization_token,
        admin_user_id,
        review_fingerprint,
    )
    if authorization.get("status") != "ready":
        raise DataManagementSettingsValidationError(
            "Restore review authorization is already reserved or used."
        )
    reservation_token = uuid.uuid4().hex
    job_id = str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"simplechat-restore-review:{authorization['id']}",
    ))
    replacement = copy.deepcopy(authorization)
    replacement.update({
        "status": "reserved",
        "reservation_token": reservation_token,
        "reserved_at": _now_iso(),
        "job_id": job_id,
    })
    try:
        cosmos_data_management_jobs_container.replace_item(
            item=authorization["id"],
            body=replacement,
            etag=authorization.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        if getattr(exc, "status_code", None) in {409, 412}:
            raise DataManagementSettingsValidationError(
                "Restore review authorization was already reserved or used."
            ) from exc
        raise
    return {
        "authorization_token": authorization["id"],
        "reservation_token": reservation_token,
        "job_id": job_id,
    }


def release_data_management_restore_review_reservation(authorization_token, reservation_token):
    """Release an exact restore review reservation when durable job creation fails."""
    normalized_token = _safe_text(authorization_token)
    normalized_reservation = _safe_text(reservation_token)
    if not normalized_token or not normalized_reservation:
        return False
    try:
        authorization = cosmos_data_management_jobs_container.read_item(
            item=normalized_token,
            partition_key=normalized_token,
        )
    except (CosmosResourceNotFoundError, KeyError, ResourceNotFoundError):
        return False
    if (
        authorization.get("status") != "reserved" or
        not hmac.compare_digest(_safe_text(authorization.get("reservation_token")), normalized_reservation)
    ):
        return False
    replacement = copy.deepcopy(authorization)
    replacement.update({
        "status": "ready",
        "reservation_released_at": _now_iso(),
    })
    replacement.pop("reservation_token", None)
    replacement.pop("reserved_at", None)
    replacement.pop("job_id", None)
    try:
        cosmos_data_management_jobs_container.replace_item(
            item=normalized_token,
            body=replacement,
            etag=authorization.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        if getattr(exc, "status_code", None) in {409, 412}:
            return False
        log_event(
            "[DATA_MANAGEMENT] Failed to release restore review reservation.",
            {"authorization_id": normalized_token, "error_type": type(exc).__name__},
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return False
    return True


def consume_data_management_restore_review_authorization(
    authorization_token,
    admin_user_id,
    review_fingerprint,
    reservation_token,
    job_id,
):
    """Consume an exact restore review reservation before work starts."""
    authorization = _read_data_management_restore_review_authorization(
        authorization_token,
        admin_user_id,
        review_fingerprint,
        allow_expired=True,
    )
    normalized_reservation = _safe_text(reservation_token)
    normalized_job_id = _safe_text(job_id)
    if (
        authorization.get("status") == "consumed" and
        hmac.compare_digest(_safe_text(authorization.get("consumed_job_id")), normalized_job_id)
    ):
        return True
    if (
        authorization.get("status") != "reserved" or
        not normalized_reservation or
        not normalized_job_id or
        not hmac.compare_digest(_safe_text(authorization.get("reservation_token")), normalized_reservation) or
        not hmac.compare_digest(_safe_text(authorization.get("job_id")), normalized_job_id)
    ):
        raise DataManagementSettingsValidationError(
            "Restore review reservation is invalid or already used."
        )
    replacement = copy.deepcopy(authorization)
    replacement.update({
        "status": "consumed",
        "consumed_at": _now_iso(),
        "consumed_job_id": normalized_job_id,
    })
    replacement.pop("reservation_token", None)
    try:
        cosmos_data_management_jobs_container.replace_item(
            item=authorization["id"],
            body=replacement,
            etag=authorization.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        if getattr(exc, "status_code", None) in {409, 412}:
            raise DataManagementSettingsValidationError(
                "Restore review reservation changed before consumption."
            ) from exc
        raise
    return True


def _get_restore_fernet(settings, backup_plan):
    restore_settings = copy.deepcopy(settings if isinstance(settings, dict) else {})
    restore_settings["encryption_enabled"] = _safe_bool(backup_plan.get("encryption_enabled"), False)
    return _get_backup_fernet(
        restore_settings,
        key_reference=_safe_text(backup_plan.get("encryption_key_reference")),
    )


def _download_backup_artifact_bytes(container_client, artifact_path):
    safe_path = _safe_text(artifact_path)
    if not safe_path:
        raise DataManagementSettingsValidationError("Backup artifact path is missing.")
    download = container_client.get_blob_client(safe_path).download_blob(
        timeout=DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS,
    )
    return download.readall()


def _read_backup_json_artifact(container_client, artifact_path, fernet=None):
    data = _download_backup_artifact_bytes(container_client, artifact_path)
    if fernet:
        data = fernet.decrypt(data)
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataManagementSettingsValidationError("Backup JSON artifact is invalid.") from exc
    if not isinstance(payload, dict):
        raise DataManagementSettingsValidationError("Backup JSON artifact must be an object.")
    return payload


def _iter_backup_jsonl_artifact(container_client, artifact_path, fernet=None):
    data = _download_backup_artifact_bytes(container_client, artifact_path)
    for raw_line in data.splitlines():
        if not raw_line:
            continue
        line_bytes = raw_line
        if fernet:
            line_bytes = fernet.decrypt(raw_line)
        try:
            yield json.loads(line_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DataManagementSettingsValidationError("Backup JSONL artifact contains an invalid record.") from exc


def _iter_backup_source_blob_artifact_chunks(
    container_client,
    artifact_path,
    transfer_format,
    fernet=None,
    source_version="",
):
    data = _download_backup_artifact_bytes(container_client, artifact_path)
    if transfer_format != DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_FORMAT:
        yield data
        return
    if fernet is None:
        raise DataManagementSettingsValidationError("Encrypted source blob artifact requires the backup encryption key.")
    if not data.startswith(DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_MAGIC):
        raise DataManagementSettingsValidationError("Encrypted source blob artifact has an invalid header.")
    offset = len(DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_MAGIC)
    expected_digest = hashlib.sha256(_safe_text(source_version).encode("utf-8")).digest()
    expected_index = 0
    total_chunks = None
    while offset < len(data):
        if offset + 4 > len(data):
            raise DataManagementSettingsValidationError("Encrypted source blob artifact is truncated.")
        token_length = struct.unpack(">I", data[offset:offset + 4])[0]
        offset += 4
        token = data[offset:offset + token_length]
        offset += token_length
        authenticated_chunk = fernet.decrypt(token)
        if len(authenticated_chunk) < 49:
            raise DataManagementSettingsValidationError("Encrypted source blob chunk is invalid.")
        source_digest = authenticated_chunk[:32]
        chunk_index, chunk_total, is_last = struct.unpack(">QQ?", authenticated_chunk[32:49])
        if source_digest != expected_digest:
            raise DataManagementSettingsValidationError("Encrypted source blob source version did not match the manifest.")
        if chunk_index != expected_index:
            raise DataManagementSettingsValidationError("Encrypted source blob chunks are out of order.")
        if total_chunks is None:
            total_chunks = chunk_total
        elif chunk_total != total_chunks:
            raise DataManagementSettingsValidationError("Encrypted source blob chunk count changed.")
        if bool(is_last) != (chunk_index == chunk_total - 1):
            raise DataManagementSettingsValidationError("Encrypted source blob final chunk marker is invalid.")
        expected_index += 1
        yield authenticated_chunk[49:]
    if total_chunks is None or expected_index != total_chunks:
        raise DataManagementSettingsValidationError("Encrypted source blob artifact ended before all chunks were read.")


def _iter_backup_manifest_entries(backup_job_id, service=None, resource_name=None, statuses=None):
    query = (
        "SELECT * FROM c WHERE c.job_id = @job_id AND c.type = @type "
        "ORDER BY c.created_at ASC"
    )
    parameters = [
        {"name": "@job_id", "value": _safe_text(backup_job_id)},
        {"name": "@type", "value": DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_TYPE},
    ]
    entries_seen = 0
    allowed_statuses = {
        _safe_text(status).lower()
        for status in (statuses or {"succeeded", "skipped"})
        if _safe_text(status)
    }
    batches = cosmos_data_management_job_items_container.query_items(
        query=query,
        parameters=parameters,
        partition_key=_safe_text(backup_job_id),
        max_item_count=DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE,
    )
    for batch in batches:
        if resource_name and _safe_text(batch.get("resource_name")) != _safe_text(resource_name):
            continue
        for entry in batch.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            if service and _safe_text(entry.get("service")) != _safe_text(service):
                continue
            if allowed_statuses and _safe_text(entry.get("status")).lower() not in allowed_statuses:
                continue
            if not _safe_text(entry.get("artifact_path")):
                continue
            entries_seen += 1
            if entries_seen > DATA_MANAGEMENT_RESTORE_MAX_MANIFEST_ENTRIES:
                raise DataManagementSettingsValidationError(
                    "Backup manifest exceeds the supported restore entry limit."
                )
            yield entry


def _get_restore_cosmos_artifact_by_resource(resource_name):
    normalized_resource = _safe_text(resource_name)
    for artifact in data_management_cosmos_artifacts():
        if normalized_resource == f"cosmos:{artifact['name']}":
            return artifact
    return None


def _get_restore_search_artifact_by_resource(resource_name):
    normalized_resource = _safe_text(resource_name)
    for artifact in DATA_MANAGEMENT_SEARCH_ARTIFACTS:
        if normalized_resource in {
            f"ai_search:{artifact['index_name']}",
            f"ai_search_schema:{artifact['index_name']}",
        }:
            return artifact
    return None


def _build_restore_check(check_id, label, status, message, details=None):
    return {
        "id": check_id,
        "label": label,
        "status": status,
        "message": _sanitize_data_management_backup_text(message),
        "details": _sanitize_activity_value(details if isinstance(details, dict) else {}),
    }


def _get_restore_backup_artifact_context(settings, backup_job):
    backup_plan = backup_job.get("backup_plan") if isinstance(backup_job.get("backup_plan"), dict) else {}
    _assert_backup_execution_settings(settings, backup_plan)
    container_client = _get_backup_container_client(settings)
    fernet = _get_restore_fernet(settings, backup_plan)
    return container_client, fernet


def _summarize_restore_manifest(manifest, backup_job):
    artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), list) else []
    service_counts = {"cosmos": 0, "ai_search": 0, "source_blobs": 0}
    for artifact in artifacts:
        artifact_type = _safe_text((artifact or {}).get("type"))
        if artifact_type == "cosmos_container":
            service_counts["cosmos"] += 1
        elif artifact_type in {"ai_search_schema", "ai_search_documents"}:
            service_counts["ai_search"] += 1
        elif artifact_type == "source_blob_container":
            service_counts["source_blobs"] += 1
    return {
        "backup_id": backup_job.get("id"),
        "backup_type": backup_job.get("backup_type"),
        "completed_at": backup_job.get("completed_at"),
        "artifact_count": len(artifacts),
        "service_counts": service_counts,
        "warnings": len(manifest.get("warnings") or []),
        "failed_resource_names": list(manifest.get("failed_resource_names") or []),
        "differential_mode": _safe_text(manifest.get("differential_mode")),
        "deletion_policy": _safe_text(manifest.get("deletion_policy")),
    }


def _target_cosmos_container_has_records(container):
    try:
        result = next(iter(container.query_items(
            query="SELECT TOP 1 VALUE c.id FROM c",
            enable_cross_partition_query=True,
            max_item_count=1,
        )), None)
        return result is not None
    except Exception:
        return True


def _target_search_index_has_documents(search_client):
    try:
        result = next(iter(search_client.search(
            search_text="*",
            top=1,
            select=["id"],
            include_total_count=False,
            connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
            retry_total=0,
        )), None)
        return result is not None
    except ResourceNotFoundError:
        return False


def _restore_writes_anything(restore_plan):
    """Whether a restore includes a part that is written to the destination."""
    return any(restore_plan.get(part) for part in ("include_cosmos", "include_ai_search", "include_source_blobs"))


def _run_data_management_restore_preflight(settings, restore_plan, backup_job, manifest):
    checks = []
    blockers = []
    warnings = []
    policy = _safe_text(restore_plan.get("restore_policy"), DATA_MANAGEMENT_RESTORE_POLICY_CREATE_ONLY)
    overwrite = policy == DATA_MANAGEMENT_RESTORE_POLICY_OVERWRITE
    failed_resources = list(manifest.get("failed_resource_names") or [])

    if _restore_writes_anything(restore_plan):
        try:
            _groups_being_archived_guard(settings)()
            checks.append(_build_restore_check(
                "groups_being_archived",
                "Groups being archived",
                "pass",
                "No group at the destination is being archived.",
            ))
        except DataManagementArchivingGroupsError as exc:
            blockers.append(str(exc))
            checks.append(_build_restore_check(
                "groups_being_archived",
                "Groups being archived",
                "block",
                str(exc),
                {"error_type": type(exc.__cause__ or exc).__name__},
            ))

    if failed_resources:
        blockers.append("Backup has failed resources that must be retried before restore.")
        checks.append(_build_restore_check(
            "manifest_integrity",
            "Backup manifest integrity",
            "block",
            "Backup has failed resources that are not restore-safe.",
            {"failed_resource_count": len(failed_resources)},
        ))
    else:
        checks.append(_build_restore_check(
            "manifest_integrity",
            "Backup manifest integrity",
            "pass",
            "Backup manifest and resource outcomes are restore-safe.",
        ))

    if restore_plan.get("differential_mode") == "latest_item_state":
        warnings.append("Partial backups restore the latest captured changed/unchanged items but do not apply deletions.")
        checks.append(_build_restore_check(
            "partial_semantics",
            "Partial backup semantics",
            "warn",
            "Partial backups are non-destructive and do not replay deletions.",
        ))
    else:
        checks.append(_build_restore_check(
            "partial_semantics",
            "Partial backup semantics",
            "pass",
            "Full backup snapshot semantics are available.",
        ))

    if restore_plan.get("include_cosmos"):
        try:
            database = _get_existing_target_cosmos_database(settings)
            cosmos_collisions = []
            for artifact in data_management_cosmos_artifacts():
                container_name = getattr(app_config, artifact["container_name_attr"], artifact["name"])
                container = database.get_container_client(container_name)
                try:
                    container.read()
                    _validate_target_cosmos_container_partition_key(
                        container,
                        container_name,
                        artifact["partition_key_path"],
                    )
                    if not overwrite and _target_cosmos_container_has_records(container):
                        cosmos_collisions.append(container_name)
                except (CosmosResourceNotFoundError, ResourceNotFoundError):
                    continue
            if cosmos_collisions:
                blockers.append("Destination Cosmos contains records and restore policy is create-only.")
                checks.append(_build_restore_check(
                    "target_cosmos",
                    "Target Cosmos DB",
                    "block",
                    "Existing destination Cosmos records require overwrite confirmation.",
                    {"collision_container_count": len(cosmos_collisions)},
                ))
            else:
                checks.append(_build_restore_check(
                    "target_cosmos",
                    "Target Cosmos DB",
                    "pass",
                    "Target Cosmos DB is reachable and partition keys are compatible.",
                ))
        except Exception as exc:
            blockers.append("Target Cosmos DB could not be validated.")
            checks.append(_build_restore_check(
                "target_cosmos",
                "Target Cosmos DB",
                "block",
                "Target Cosmos DB validation failed.",
                {"error_type": type(exc).__name__},
            ))

    if restore_plan.get("include_ai_search"):
        try:
            endpoint = _safe_text(settings.get("target_ai_search_endpoint"))
            if not endpoint:
                raise DataManagementSettingsValidationError("Target Search endpoint is required.")
            index_client = SearchIndexClient(
                endpoint=endpoint,
                credential=_get_target_ai_search_credential(settings),
                connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                retry_total=0,
            )
            search_collisions = []
            for artifact in DATA_MANAGEMENT_SEARCH_ARTIFACTS:
                try:
                    index_client.get_index(artifact["index_name"])
                except ResourceNotFoundError:
                    continue
                search_client = _get_target_search_client(settings, artifact["index_name"])
                if not overwrite and _target_search_index_has_documents(search_client):
                    search_collisions.append(artifact["index_name"])
            if search_collisions:
                blockers.append("Destination Search contains documents and restore policy is create-only.")
                checks.append(_build_restore_check(
                    "target_ai_search",
                    "Target AI Search",
                    "block",
                    "Existing destination Search documents require overwrite confirmation.",
                    {"collision_index_count": len(search_collisions)},
                ))
            else:
                checks.append(_build_restore_check(
                    "target_ai_search",
                    "Target AI Search",
                    "pass",
                    "Target AI Search is reachable and ready for restore.",
                ))
        except Exception as exc:
            blockers.append("Target AI Search could not be validated.")
            checks.append(_build_restore_check(
                "target_ai_search",
                "Target AI Search",
                "block",
                "Target AI Search validation failed.",
                {"error_type": type(exc).__name__},
            ))

    if restore_plan.get("include_source_blobs"):
        try:
            target_client = _get_target_enhanced_citations_blob_client(settings)
            container_names = [
                _safe_text(resource_name).split("source_blobs:", 1)[1]
                for resource_name in {
                    _safe_text(entry.get("resource_name"))
                    for entry in _iter_backup_manifest_entries(
                        backup_job.get("id"),
                        service="source_blobs",
                    )
                }
                if _safe_text(resource_name).startswith("source_blobs:")
            ]
            for container_name in sorted(set(container_names)):
                container = target_client.get_container_client(container_name)
                if container.exists():
                    continue
            checks.append(_build_restore_check(
                "target_source_blobs",
                "Target Enhanced Citation Storage",
                "pass",
                "Target Enhanced Citation Storage is reachable.",
                {"container_count": len(set(container_names))},
            ))
        except Exception as exc:
            blockers.append("Target Enhanced Citation Storage could not be validated.")
            checks.append(_build_restore_check(
                "target_source_blobs",
                "Target Enhanced Citation Storage",
                "block",
                "Target Enhanced Citation Storage validation failed.",
                {"error_type": type(exc).__name__},
            ))

    if overwrite:
        checks.append(_build_restore_check(
            "destructive_policy",
            "Restore overwrite policy",
            "warn",
            "Overwrite restore is explicitly confirmed and can replace existing target data.",
        ))
    else:
        checks.append(_build_restore_check(
            "destructive_policy",
            "Restore overwrite policy",
            "pass",
            "Create-only restore is non-destructive and blocks existing target collisions.",
        ))

    return {
        "ready": not blockers,
        "blocker_count": len(blockers),
        "warning_count": len(warnings),
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
    }


def review_data_management_restore(settings=None, restore_plan=None):
    """Run a sanitized restore preflight without mutating restore targets."""
    normalized_settings = _normalize_data_management_settings_from_payload(settings)
    normalized_plan = _normalize_data_management_restore_plan(
        restore_plan if isinstance(restore_plan, dict) else {},
    )
    backup_job = _get_restore_backup_job(normalized_plan["source_backup_id"])
    container_client, fernet = _get_restore_backup_artifact_context(
        normalized_settings,
        backup_job,
    )
    manifest = _read_backup_json_artifact(
        container_client,
        normalized_plan["source_backup_manifest_path"],
        fernet=fernet,
    )
    if manifest.get("schema_version") != 2 or manifest.get("app") != "SimpleChat":
        raise DataManagementSettingsValidationError("Selected backup manifest is not supported for restore.")
    if _safe_text(manifest.get("job_id")) != _safe_text(backup_job.get("id")):
        raise DataManagementSettingsValidationError("Selected backup manifest does not match the backup job.")

    preflight = _run_data_management_restore_preflight(
        normalized_settings,
        normalized_plan,
        backup_job,
        manifest,
    )
    fingerprint = _restore_review_fingerprint(normalized_settings, normalized_plan)
    return {
        **preflight,
        "review_fingerprint": fingerprint,
        "summary": _summarize_restore_manifest(manifest, backup_job),
        "restore_plan": {
            key: value
            for key, value in normalized_plan.items()
            if key != "backup_encryption_key_reference"
        },
    }


def queue_data_management_job(operation, backup_type=None, requested_by=None, requested_by_email=None, options=None, scheduled=False, occurrence_id=None):
    normalized_operation = _safe_text(operation)
    if normalized_operation not in DATA_MANAGEMENT_OPERATIONS:
        raise ValueError("Unsupported data management operation.")

    normalized_backup_type = _safe_text(backup_type)
    if normalized_operation == DATA_MANAGEMENT_OPERATION_BACKUP and normalized_backup_type not in DATA_MANAGEMENT_BACKUP_TYPES:
        raise ValueError("Backup jobs must be full or partial.")
    if normalized_operation != DATA_MANAGEMENT_OPERATION_BACKUP and normalized_backup_type not in DATA_MANAGEMENT_BACKUP_TYPES:
        normalized_backup_type = None

    now = _now_iso()
    job_id = occurrence_id or str(uuid.uuid4())
    backup_plan = None
    backup_state = None
    restore_plan = None
    restore_state = None
    archive_plan = None
    source_scope = None
    source_cutoff_at = None
    normalized_options = options if isinstance(options, dict) else {}
    if normalized_operation == DATA_MANAGEMENT_OPERATION_BACKUP:
        settings = get_data_management_settings()
        if settings.get("encryption_enabled") and not settings.get("encryption_key_reference"):
            generate_data_management_encryption_key()
            settings = get_data_management_settings()
        backup_plan = _normalize_data_management_backup_plan(
            settings,
            normalized_backup_type,
            normalized_options,
            source_cutoff_at=now,
        )
        source_scope = backup_plan["source_scope"]
        source_cutoff_at = backup_plan["source_cutoff_at"]
        backup_state = initialize_backup_state(
            None,
            job_id,
            backup_plan,
            source_scope,
            source_cutoff_at,
        )
    elif normalized_operation == DATA_MANAGEMENT_OPERATION_RESTORE:
        source_backup = _get_restore_backup_job(
            (normalized_options.get("restore_plan") or {}).get("source_backup_id")
            if isinstance(normalized_options.get("restore_plan"), dict)
            else normalized_options.get("source_backup_id")
        )
        restore_plan = _normalize_data_management_restore_plan(
            normalized_options,
            backup_job=source_backup,
            require_confirmation=True,
        )
        restore_state = initialize_restore_state(
            None,
            job_id,
            restore_plan,
        )
    elif normalized_operation == DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE:
        # Kept with the plan, so a retry can't go on in another storage account.
        archive_plan = {
            **normalized_options.pop("archive_plan"), "storage": require_workspace_archive_storage(),
        }
    job = {
        "id": job_id,
        "type": DATA_MANAGEMENT_JOB_TYPE,
        "operation": normalized_operation,
        "backup_type": normalized_backup_type,
        "status": DATA_MANAGEMENT_STATUS_QUEUED,
        "created_at": now,
        "updated_at": now,
        "started_at": None,
        "completed_at": None,
        "last_heartbeat_at": None,
        "last_message": "Queued data management job",
        "last_error": None,
        "cancel_requested_at": None,
        "cancel_requested_by": None,
        "cancel_requested_by_email": None,
        "cancel_reason": None,
        "requested_by": _safe_text(requested_by),
        "requested_by_email": _safe_text(requested_by_email),
        "scheduled": bool(scheduled),
        "occurrence_id": occurrence_id,
        "options": normalized_options,
        "progress": {
            "total_steps": 0,
            "completed_steps": 0,
            "current_step": None,
            "percent_complete": 0,
        },
        "lease_holder_id": None,
        "lease_expires_at": None,
        "lease_generation": 0,
        "warnings": [],
        "source_scope": source_scope,
        "source_cutoff_at": source_cutoff_at,
        "backup_plan": backup_plan,
        "backup_state": backup_state,
        "restore_plan": restore_plan,
        "restore_state": restore_state,
        "archive_plan": archive_plan,
    }

    try:
        saved_job = cosmos_data_management_jobs_container.create_item(body=job)
        _record_data_management_job_event(
            saved_job.get("id"),
            "queued",
            saved_job,
            status=DATA_MANAGEMENT_STATUS_QUEUED,
            message="Queued data management job",
            details={"operation": normalized_operation, "backup_type": normalized_backup_type, "scheduled": bool(scheduled)},
        )
        return saved_job
    except Exception as exc:
        if occurrence_id and getattr(exc, "status_code", None) == 409:
            return _read_job(job_id)
        raise


def _normalize_data_management_history_datetime(value, field_name, end_exclusive=False):
    text = _safe_text(value)
    if not text:
        return None
    date_only = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", text))
    parsed = _parse_iso_datetime(text)
    if parsed is None:
        raise DataManagementHistoryPaginationError(
            f"{field_name} must be an ISO-8601 date or timestamp."
        )
    if date_only and end_exclusive:
        parsed += timedelta(days=1)
    return parsed.isoformat()


def normalize_data_management_history_filters(list_kind, filters=None):
    normalized_kind = _safe_text(list_kind).lower()
    if normalized_kind not in {"jobs", "backups"}:
        raise DataManagementHistoryPaginationError("Unsupported Data Management history list.")

    raw_filters = filters if isinstance(filters, dict) else {}
    status = _safe_text(raw_filters.get("status")).lower()
    allowed_statuses = {
        DATA_MANAGEMENT_STATUS_QUEUED,
        DATA_MANAGEMENT_STATUS_RUNNING,
        DATA_MANAGEMENT_STATUS_COMPLETED,
        DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
        DATA_MANAGEMENT_STATUS_FAILED,
        DATA_MANAGEMENT_STATUS_CANCELED,
    }
    if normalized_kind == "backups":
        allowed_statuses.add("available")
    if status and status not in allowed_statuses:
        raise DataManagementHistoryPaginationError("Unsupported Data Management status filter.")

    scheduled_value = _safe_text(raw_filters.get("scheduled")).lower()
    if scheduled_value in {"", "all"}:
        scheduled = None
    elif scheduled_value == "scheduled":
        scheduled = True
    elif scheduled_value == "manual":
        scheduled = False
    else:
        raise DataManagementHistoryPaginationError("Scheduled filter must be all, scheduled, or manual.")

    created_from = _normalize_data_management_history_datetime(
        raw_filters.get("created_from"),
        "created_from",
    )
    created_to = _normalize_data_management_history_datetime(
        raw_filters.get("created_to"),
        "created_to",
        end_exclusive=True,
    )
    if bool(created_from) != bool(created_to):
        raise DataManagementHistoryPaginationError(
            "created_from and created_to must be provided together."
        )
    if created_from and created_to:
        start = _parse_iso_datetime(created_from)
        end = _parse_iso_datetime(created_to)
        if end <= start:
            raise DataManagementHistoryPaginationError("created_to must be after created_from.")
        if end - start > timedelta(days=DATA_MANAGEMENT_HISTORY_MAX_DATE_RANGE_DAYS):
            raise DataManagementHistoryPaginationError(
                f"Date range cannot exceed {DATA_MANAGEMENT_HISTORY_MAX_DATE_RANGE_DAYS} days."
            )

    operation = None
    backup_type = None
    if normalized_kind == "jobs":
        operation = _safe_text(raw_filters.get("operation")).lower()
        if operation and operation not in DATA_MANAGEMENT_OPERATIONS:
            raise DataManagementHistoryPaginationError("Unsupported Data Management operation filter.")
    else:
        backup_type = _safe_text(raw_filters.get("backup_type")).lower()
        if backup_type and backup_type not in DATA_MANAGEMENT_BACKUP_TYPES:
            raise DataManagementHistoryPaginationError("Backup type filter must be full or partial.")

    return {
        "operation": operation or None,
        "backup_type": backup_type or None,
        "status": status or None,
        "scheduled": scheduled,
        "created_from": created_from,
        "created_to": created_to,
    }


def _get_data_management_history_cipher():
    secret = _safe_text(getattr(app_config, "SECRET_KEY", ""))
    derived_key = hashlib.sha256(
        f"data-management-history:{secret}".encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(derived_key))


def _encode_data_management_history_token(list_kind, filters, page_size, cursor):
    if not isinstance(cursor, dict):
        return None
    cursor_created_at = _safe_text(cursor.get("created_at"))
    cursor_id = _safe_text(cursor.get("id"))
    if not cursor_created_at or not cursor_id:
        return None
    payload = {
        "version": DATA_MANAGEMENT_HISTORY_TOKEN_VERSION,
        "list_kind": list_kind,
        "filters": filters,
        "page_size": page_size,
        "sort": DATA_MANAGEMENT_HISTORY_SORT,
        "cursor": {
            "created_at": cursor_created_at,
            "id": cursor_id,
        },
    }
    token = _get_data_management_history_cipher().encrypt(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    return token.decode("utf-8")


def _decode_data_management_history_token(token, list_kind, filters, page_size):
    safe_token = _safe_text(token)
    if not safe_token:
        return None
    try:
        decoded_token = base64.b64decode(
            safe_token.encode("utf-8"),
            altchars=b"-_",
            validate=True,
        )
        canonical_token = base64.urlsafe_b64encode(decoded_token).decode("utf-8")
        if not hmac.compare_digest(canonical_token, safe_token):
            raise ValueError("Continuation token is not canonical.")
        decrypted = _get_data_management_history_cipher().decrypt(
            safe_token.encode("utf-8"),
            ttl=DATA_MANAGEMENT_HISTORY_TOKEN_TTL_SECONDS,
        )
        payload = json.loads(decrypted.decode("utf-8"))
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise DataManagementHistoryPaginationError(
            "Continuation token is invalid or expired."
        ) from exc

    if (
        not isinstance(payload, dict)
        or payload.get("version") != DATA_MANAGEMENT_HISTORY_TOKEN_VERSION
        or payload.get("list_kind") != list_kind
        or payload.get("filters") != filters
        or payload.get("page_size") != page_size
        or payload.get("sort") != DATA_MANAGEMENT_HISTORY_SORT
        or not isinstance(payload.get("cursor"), dict)
        or not _safe_text(payload["cursor"].get("created_at"))
        or not _safe_text(payload["cursor"].get("id"))
    ):
        raise DataManagementHistoryPaginationError(
            "Continuation token is invalid or does not match the active filters."
        )
    return {
        "created_at": _safe_text(payload["cursor"].get("created_at")),
        "id": _safe_text(payload["cursor"].get("id")),
    }


def _build_data_management_history_query(list_kind, filters, page_limit, cursor=None):
    clauses = ["c.type = @type"]
    parameters = [
        {"name": "@page_limit", "value": page_limit},
        {"name": "@type", "value": DATA_MANAGEMENT_JOB_TYPE},
    ]
    if list_kind == "backups":
        clauses.append("c.operation = @backup_operation")
        parameters.append({
            "name": "@backup_operation",
            "value": DATA_MANAGEMENT_OPERATION_BACKUP,
        })
    elif filters.get("operation"):
        clauses.append("c.operation = @operation")
        parameters.append({"name": "@operation", "value": filters["operation"]})
    if filters.get("backup_type"):
        clauses.append("c.backup_type = @backup_type")
        parameters.append({"name": "@backup_type", "value": filters["backup_type"]})
    if filters.get("status") == "available":
        clauses.append(
            "(c.status = @completed OR c.status = @completed_with_warnings)"
        )
        parameters.extend([
            {"name": "@completed", "value": DATA_MANAGEMENT_STATUS_COMPLETED},
            {
                "name": "@completed_with_warnings",
                "value": DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
            },
        ])
    elif filters.get("status"):
        clauses.append("c.status = @status")
        parameters.append({"name": "@status", "value": filters["status"]})
    if filters.get("scheduled") is not None:
        clauses.append("c.scheduled = @scheduled")
        parameters.append({"name": "@scheduled", "value": filters["scheduled"]})
    if filters.get("created_from"):
        clauses.append("c.created_at >= @created_from")
        parameters.append({"name": "@created_from", "value": filters["created_from"]})
    if filters.get("created_to"):
        clauses.append("c.created_at < @created_to")
        parameters.append({"name": "@created_to", "value": filters["created_to"]})
    if isinstance(cursor, dict):
        clauses.append(
            "(c.created_at < @cursor_created_at "
            "OR (c.created_at = @cursor_created_at AND c.id < @cursor_id))"
        )
        parameters.extend([
            {
                "name": "@cursor_created_at",
                "value": cursor["created_at"],
            },
            {"name": "@cursor_id", "value": cursor["id"]},
        ])
    query = (
        f"SELECT TOP @page_limit * FROM c WHERE {' AND '.join(clauses)} "
        "ORDER BY c.created_at DESC, c.id DESC"
    )
    return query, parameters


def _get_data_management_provider_status_code(exc):
    status_code = getattr(exc, "status_code", None)
    if status_code is None:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
    return status_code


def _get_data_management_provider_message(exc):
    """Return provider error text for operator logs, never for the browser."""
    return _safe_text(exc)[:1000]


def _is_data_management_history_index_error(exc):
    if _get_data_management_provider_status_code(exc) != 400:
        return False
    error_text = _safe_text(exc).lower()
    if "composite index" in error_text or "compositeindexes" in error_text:
        return True
    if "order by" not in error_text:
        return False
    return (
        "index" in error_text
        or "does not have a corresponding" in error_text
        or "not served" in error_text
    )


def _is_data_management_history_throttle_error(exc):
    if _get_data_management_provider_status_code(exc) in {429, 503}:
        return True
    error_text = _safe_text(exc).lower()
    return "request rate is large" in error_text or "too many requests" in error_text


def _is_data_management_history_transient_error(exc):
    if isinstance(exc, (ServiceRequestError, ServiceResponseError)):
        return True
    status_code = _get_data_management_provider_status_code(exc)
    return status_code in {408, 449} or (status_code is not None and 500 <= status_code <= 599)


def _raise_data_management_history_unavailable(exc):
    provider_status_code = _get_data_management_provider_status_code(exc)
    provider_message = _get_data_management_provider_message(exc)
    if _is_data_management_history_index_error(exc):
        raise DataManagementHistoryUnavailableError(
            safe_message=DATA_MANAGEMENT_HISTORY_INDEX_MAINTENANCE_MESSAGE,
            reason="missing_history_index",
            status_code=503,
            maintenance_required=True,
            provider_status_code=provider_status_code,
            provider_message=provider_message,
        ) from exc
    if _is_data_management_history_throttle_error(exc):
        raise DataManagementHistoryUnavailableError(
            safe_message=DATA_MANAGEMENT_HISTORY_BUSY_MESSAGE,
            reason="history_provider_throttled",
            status_code=503,
            provider_status_code=provider_status_code,
            provider_message=provider_message,
            retryable=True,
        ) from exc
    raise DataManagementHistoryUnavailableError(
        provider_status_code=provider_status_code,
        provider_message=provider_message,
        retryable=_is_data_management_history_transient_error(exc),
    ) from exc


def _get_data_management_history_retry_delay(exc, attempt):
    retry_after = _get_backup_retry_after_seconds(exc) or 0.0
    backoff = min(
        DATA_MANAGEMENT_HISTORY_QUERY_MAX_RETRY_DELAY_SECONDS,
        float(2 ** max(0, attempt - 1)) * 0.25,
    )
    return min(
        DATA_MANAGEMENT_HISTORY_QUERY_MAX_RETRY_DELAY_SECONDS,
        max(backoff, retry_after) + random.uniform(0.0, 0.1),
    )


def _query_data_management_history_items(query, parameters, max_item_count=None):
    query_kwargs = {
        "query": query,
        "parameters": parameters,
        "enable_cross_partition_query": True,
    }
    if max_item_count is not None:
        query_kwargs["max_item_count"] = max_item_count
    for attempt in range(1, DATA_MANAGEMENT_HISTORY_QUERY_MAX_ATTEMPTS + 1):
        try:
            return list(cosmos_data_management_jobs_container.query_items(**query_kwargs))
        except (CosmosHttpResponseError, ServiceRequestError, ServiceResponseError) as exc:
            is_last_attempt = attempt >= DATA_MANAGEMENT_HISTORY_QUERY_MAX_ATTEMPTS
            should_retry = (
                _is_data_management_history_throttle_error(exc)
                or _is_data_management_history_transient_error(exc)
            )
            if is_last_attempt or not should_retry:
                _raise_data_management_history_unavailable(exc)
            retry_delay = _get_data_management_history_retry_delay(exc, attempt)
            log_event(
                "[DATA_MANAGEMENT] Retrying Data Management history query.",
                {
                    "attempt": attempt,
                    "status_code": _get_data_management_provider_status_code(exc),
                    "retry_delay_seconds": round(retry_delay, 3),
                    "error": _get_data_management_provider_message(exc),
                },
                level=logging.WARNING,
            )
            time.sleep(retry_delay)
    return None



def _query_data_management_history_page(
    list_kind,
    page_size,
    continuation_token=None,
    filters=None,
):
    default_page_size = DATA_MANAGEMENT_DEFAULT_JOB_LIMIT
    safe_page_size = _safe_int(
        page_size,
        default=default_page_size,
        minimum=1,
        maximum=DATA_MANAGEMENT_HISTORY_MAX_PAGE_SIZE,
    )
    normalized_filters = normalize_data_management_history_filters(list_kind, filters)
    cursor = _decode_data_management_history_token(
        continuation_token,
        list_kind,
        normalized_filters,
        safe_page_size,
    )
    query, parameters = _build_data_management_history_query(
        list_kind,
        normalized_filters,
        safe_page_size + 1,
        cursor=cursor,
    )
    results = _query_data_management_history_items(
        query=query,
        parameters=parameters,
        max_item_count=safe_page_size + 1,
    )
    has_more = len(results) > safe_page_size
    items = results[:safe_page_size]
    next_cursor = None
    if has_more and items:
        last_item = items[-1]
        next_cursor = {
            "created_at": last_item.get("created_at"),
            "id": last_item.get("id"),
        }
    next_token = _encode_data_management_history_token(
        list_kind,
        normalized_filters,
        safe_page_size,
        next_cursor,
    )
    return {
        "items": items,
        "pagination": {
            "page_size": safe_page_size,
            "returned_count": len(items),
            "has_more": bool(next_token),
            "next_token": next_token,
        },
        "filters": normalized_filters,
    }


def get_data_management_jobs_page(
    page_size=DATA_MANAGEMENT_DEFAULT_JOB_LIMIT,
    continuation_token=None,
    filters=None,
):
    page = _query_data_management_history_page(
        "jobs",
        page_size,
        continuation_token=continuation_token,
        filters=filters,
    )
    page["items"] = [
        public_job
        for public_job in (
            sanitize_data_management_job_for_admin(job)
            for job in page["items"]
        )
        if public_job
    ]
    page["pagination"]["returned_count"] = len(page["items"])
    return page


def get_data_management_jobs(limit=DATA_MANAGEMENT_DEFAULT_JOB_LIMIT):
    return get_data_management_jobs_page(page_size=limit)["items"]


def get_recoverable_data_management_jobs(
    current_time=None,
    limit=DATA_MANAGEMENT_DEFAULT_RECOVERY_JOB_LIMIT,
    operations=None,
):
    """Return queued or stale backup and migration jobs that can be resubmitted."""
    safe_limit = _safe_int(
        limit,
        default=DATA_MANAGEMENT_DEFAULT_RECOVERY_JOB_LIMIT,
        minimum=1,
        maximum=100,
    )
    now = current_time if isinstance(current_time, datetime) else _now_utc()
    query = (
        "SELECT * FROM c WHERE c.type = @type "
        "AND (c.status = @queued OR c.status = @running) ORDER BY c.updated_at ASC"
    )
    parameters = [
        {"name": "@type", "value": DATA_MANAGEMENT_JOB_TYPE},
        {"name": "@queued", "value": DATA_MANAGEMENT_STATUS_QUEUED},
        {"name": "@running", "value": DATA_MANAGEMENT_STATUS_RUNNING},
    ]
    candidates = list(cosmos_data_management_jobs_container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
        max_item_count=safe_limit,
    ))[:safe_limit]
    recoverable_jobs = []
    allowed_operations = {
        _safe_text(operation)
        for operation in (operations or {
            DATA_MANAGEMENT_OPERATION_BACKUP,
            DATA_MANAGEMENT_OPERATION_MIGRATION,
            DATA_MANAGEMENT_OPERATION_RESTORE,
            DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE,
        })
    }
    for job in candidates:
        operation = _safe_text(job.get("operation"))
        if operation not in allowed_operations:
            continue
        if job.get("status") == DATA_MANAGEMENT_STATUS_QUEUED and job.get("cancel_requested_at"):
            continue
        status = job.get("status")
        queued_since = _parse_iso_datetime(job.get("updated_at") or job.get("created_at"))
        last_recovery = _parse_iso_datetime(job.get("last_recovery_submitted_at"))
        resubmit_due = (
            last_recovery is None or
            last_recovery <= now - timedelta(seconds=DATA_MANAGEMENT_RECOVERY_RESUBMIT_DELAY_SECONDS)
        )
        if status == DATA_MANAGEMENT_STATUS_QUEUED:
            is_queued_long_enough = (
                queued_since is None or
                queued_since <= now - timedelta(seconds=DATA_MANAGEMENT_RECOVERY_QUEUE_DELAY_SECONDS)
            )
            if is_queued_long_enough and resubmit_due:
                recoverable_jobs.append({"job": job, "reason": "queued_recovery"})
        elif status == DATA_MANAGEMENT_STATUS_RUNNING and _is_stale_job(job) and resubmit_due:
            recoverable_jobs.append({"job": job, "reason": "stale_recovery"})
    return recoverable_jobs


def get_recoverable_data_management_migration_jobs(
    current_time=None,
    limit=DATA_MANAGEMENT_DEFAULT_RECOVERY_JOB_LIMIT,
):
    """Retain migration-only recovery discovery for existing callers and tests."""
    return [
        recovery
        for recovery in get_recoverable_data_management_jobs(
            current_time=current_time,
            limit=limit,
            operations={DATA_MANAGEMENT_OPERATION_MIGRATION},
        )
    ]


def recover_data_management_jobs(app=None, settings=None, current_time=None, operations=None):
    """Resubmit recoverable backup, restore, and migration jobs through the executor, never inline."""
    now = current_time if isinstance(current_time, datetime) else _now_utc()
    recovery_results = []
    for recovery in get_recoverable_data_management_jobs(
        current_time=now,
        operations=operations,
    ):
        job = recovery["job"]
        reason = recovery["reason"]
        operation = _safe_text(job.get("operation"))
        operation_label = (
            "backup" if operation == DATA_MANAGEMENT_OPERATION_BACKUP else
            "restore" if operation == DATA_MANAGEMENT_OPERATION_RESTORE else
            "archive" if operation == DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE else
            "migration"
        )
        job.update({
            "last_recovery_submitted_at": now.isoformat(),
            "recovery_attempt_count": _safe_int(job.get("recovery_attempt_count"), default=0, minimum=0) + 1,
            "updated_at": now.isoformat(),
            "last_message": (
                f"Detected a stale {operation_label} worker; scheduling durable recovery."
                if reason == "stale_recovery" else
                f"Detected a delayed queued {operation_label}; scheduling executor recovery."
            ),
        })
        saved_job = _save_data_management_job(job)
        _record_data_management_job_event(
            saved_job.get("id"),
            f"{operation_label}-stall-detected" if reason == "stale_recovery" else f"{operation_label}-queued-recovery",
            saved_job,
            status=saved_job.get("status"),
            message=saved_job.get("last_message"),
            details={
                "recovery_attempt_count": saved_job.get("recovery_attempt_count"),
                "cancel_requested": bool(saved_job.get("cancel_requested_at")),
            },
        )
        submitted = submit_data_management_job(app, saved_job.get("id"))
        if submitted:
            _record_data_management_job_event(
                saved_job.get("id"),
                f"{operation_label}-recovery-submitted",
                saved_job,
                status=saved_job.get("status"),
                message=f"Submitted {operation_label} recovery to the executor.",
                details={"reason": reason},
            )
        else:
            log_event(
                "[DATA_MANAGEMENT] Durable job recovery could not submit to the executor.",
                {"job_id": saved_job.get("id"), "reason": reason, "operation": operation},
                level=logging.WARNING,
            )
        recovery_results.append({
            "job_id": saved_job.get("id"),
            "operation": operation,
            "reason": reason,
            "submitted": submitted,
        })
    return recovery_results


def recover_data_management_migration_jobs(app=None, settings=None, current_time=None):
    """Retain the migration-only public helper while using the shared recovery path."""
    results = recover_data_management_jobs(
        app=app,
        settings=settings,
        current_time=current_time,
        operations={DATA_MANAGEMENT_OPERATION_MIGRATION},
    )
    return results


def _sanitize_data_management_migration_state_for_admin(state):
    if not isinstance(state, dict):
        return {}
    resources = {}
    for resource_name, resource in (state.get("resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        resources[_safe_text(resource_name)] = {
            "status": resource.get("status"),
            "attempts": resource.get("attempts"),
            "started_at": resource.get("started_at"),
            "attempt_started_at": resource.get("attempt_started_at"),
            "updated_at": resource.get("updated_at"),
            "completed_at": resource.get("completed_at"),
            "last_error": _safe_text(resource.get("last_error"))[:500],
            "progress": _sanitize_activity_value(resource.get("progress") if isinstance(resource.get("progress"), dict) else {}),
            "result": _sanitize_activity_value(resource.get("result") if isinstance(resource.get("result"), dict) else {}),
        }
    capacity = state.get("capacity") if isinstance(state.get("capacity"), dict) else {}
    return {
        "schema_version": state.get("schema_version"),
        "migration_id": state.get("migration_id"),
        "status": state.get("status"),
        "created_at": state.get("created_at"),
        "updated_at": state.get("updated_at"),
        "completed_at": state.get("completed_at"),
        "source_cutoff_at": state.get("source_cutoff_at"),
        "last_progress_at": state.get("last_progress_at"),
        "resume_count": state.get("resume_count"),
        "last_error": _safe_text(state.get("last_error"))[:500],
        "totals": _sanitize_activity_value(state.get("totals") if isinstance(state.get("totals"), dict) else {}),
        "preflight": _sanitize_activity_value(state.get("preflight") if isinstance(state.get("preflight"), dict) else {}),
        "capacity": {
            "status": capacity.get("status"),
            "restore_pending": bool(capacity.get("restore_pending")),
            "target_ru": capacity.get("target_ru"),
            "started_at": capacity.get("started_at"),
            "completed_at": capacity.get("completed_at"),
            "restored_at": capacity.get("restored_at"),
            "restore_warnings": _sanitize_activity_value(
                capacity.get("restore_warnings") if isinstance(capacity.get("restore_warnings"), list) else []
            ),
            "targets": _sanitize_activity_value(capacity.get("targets") if isinstance(capacity.get("targets"), list) else []),
        },
        "resources": resources,
    }


def _sanitize_data_management_backup_text(value):
    """Bound operational text and remove URI query strings that could contain SAS tokens."""
    text = _safe_text(value)[:500]
    if "?" in text and ("sig=" in text.lower() or "se=" in text.lower()):
        text = text.split("?", 1)[0] + "?[redacted]"
    secret_markers = (
        "accountkey=",
        "sharedaccesssignature=",
        "connectionstring=",
        "password=",
        "secret=",
        "token=",
        "apikey=",
    )
    if any(marker in text.lower() for marker in secret_markers):
        return "[redacted operational detail]"
    return text


def _sanitize_data_management_backup_state_for_admin(state):
    """Expose durable backup progress without source content, locators, or credentials."""
    if not isinstance(state, dict):
        return {}

    def sanitize_metric_number(value):
        try:
            return round(max(0.0, float(value)), 3)
        except (TypeError, ValueError):
            return 0.0

    resources = {}
    for resource_name, resource in (state.get("resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
        checkpoint = resource.get("checkpoint") if isinstance(resource.get("checkpoint"), dict) else {}
        result = resource.get("result") if isinstance(resource.get("result"), dict) else {}
        resources[_safe_text(resource_name)] = {
            "status": resource.get("status"),
            "phase": resource.get("phase"),
            "attempts": _safe_int(resource.get("attempts"), default=0, minimum=0),
            "started_at": resource.get("started_at"),
            "attempt_started_at": resource.get("attempt_started_at"),
            "updated_at": resource.get("updated_at"),
            "completed_at": resource.get("completed_at"),
            "last_error": _sanitize_data_management_backup_text(resource.get("last_error")),
            "progress": {
                field_name: _safe_int(progress.get(field_name), default=0, minimum=0)
                for field_name in (
                    "source_read_count",
                    "processed_count",
                    "item_count",
                    "blob_count",
                    "reused_count",
                    "skipped_count",
                    "failed_count",
                    "bytes",
                    "artifact_bytes",
                    "checkpoint_count",
                    "retry_attempt_count",
                    "throttle_count",
                    "parallel_operations",
                    "active_parallel_operations",
                    "chunk_size_bytes",
                    "in_flight_count",
                    "source_page_count",
                    "page_count",
                    "current_page",
                )
                if field_name in progress
            },
            "telemetry": {
                field_name: sanitize_metric_number(progress.get(field_name))
                for field_name in (
                    "request_units",
                    "elapsed_seconds",
                    "records_per_second",
                    "bytes_per_second",
                    "request_units_per_second",
                    "throttle_delay_seconds",
                )
                if field_name in progress
            },
            "current_container": _safe_text(
                progress.get("current_container") or progress.get("current_index")
            ),
            "current_file": _safe_text(progress.get("current_file")),
            "cursor_committed": bool(progress.get("cursor_committed")),
            "checkpoint": {
                "next_batch_number": _safe_int(checkpoint.get("next_batch_number"), default=0, minimum=0),
                "completed_batch_count": _safe_int(checkpoint.get("completed_batch_count"), default=0, minimum=0),
                "next_page_number": _safe_int(checkpoint.get("next_page_number"), default=0, minimum=0),
                "completed_page_count": _safe_int(checkpoint.get("completed_page_count"), default=0, minimum=0),
                "upper_id_captured": bool(checkpoint.get("upper_id")),
            },
            "result": _summarize_backup_artifact(result) or {},
        }
    attempt_history = []
    for attempt in (state.get("attempt_history") or [])[-DATA_MANAGEMENT_BACKUP_MAX_RECENT_CHECKPOINTS:]:
        if not isinstance(attempt, dict):
            continue
        attempt_history.append({
            "attempt_id": _safe_text(attempt.get("attempt_id")),
            "lease_generation": _safe_int(attempt.get("lease_generation"), default=0, minimum=0),
            "started_at": attempt.get("started_at"),
            "completed_at": attempt.get("completed_at"),
            "outcome": _safe_text(attempt.get("outcome")),
        })

    def sanitize_item_summary(summary):
        safe_summary = _sanitize_activity_value(summary if isinstance(summary, dict) else {})
        for field_name in ("failure_summary", "skip_summary", "warning", "error"):
            if field_name in safe_summary:
                safe_summary[field_name] = _sanitize_data_management_backup_text(
                    safe_summary[field_name]
                )
        return safe_summary

    source_capacity = (
        state.get("source_capacity")
        if isinstance(state.get("source_capacity"), dict) else {}
    )
    public_source_capacity = {
        "status": _safe_text(source_capacity.get("status")),
        "restore_pending": bool(source_capacity.get("restore_pending")),
        "failure_policy": _safe_text(source_capacity.get("failure_policy")),
        "target_ru": _safe_int(source_capacity.get("target_ru"), default=0, minimum=0),
        "started_at": source_capacity.get("started_at"),
        "completed_at": source_capacity.get("completed_at"),
        "restored_at": source_capacity.get("restored_at"),
        "restore_warnings": [
            _sanitize_data_management_backup_text(warning)
            for warning in (source_capacity.get("restore_warnings") or [])
        ][-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES:],
        "topology": _sanitize_activity_value(
            source_capacity.get("topology")
            if isinstance(source_capacity.get("topology"), dict) else {}
        ),
        "targets": [
            {
                "scope": _safe_text(target.get("scope")),
                "container_name": _safe_text(target.get("container_name")),
                "mode": _safe_text(target.get("mode")),
                "original_ru": _safe_int(target.get("original_ru"), default=0, minimum=0),
                "target_ru": _safe_int(target.get("target_ru"), default=0, minimum=0),
                "boosted_to_ru": _safe_int(target.get("boosted_to_ru"), default=0, minimum=0),
                "changed": bool(target.get("changed")),
                "restore_status": _safe_text(target.get("restore_status")),
            }
            for target in (source_capacity.get("targets") or [])
            if isinstance(target, dict)
        ],
    }
    totals = state.get("totals") if isinstance(state.get("totals"), dict) else {}
    telemetry = state.get("telemetry") if isinstance(state.get("telemetry"), dict) else {}

    return {
        "schema_version": state.get("schema_version"),
        "backup_id": state.get("backup_id"),
        "status": state.get("status"),
        "phase": _sanitize_data_management_backup_text(state.get("phase")),
        "source_scope": _safe_text(state.get("source_scope")),
        "source_cutoff_at": state.get("source_cutoff_at"),
        "created_at": state.get("created_at"),
        "updated_at": state.get("updated_at"),
        "completed_at": state.get("completed_at"),
        "last_progress_at": state.get("last_progress_at"),
        "resume_count": _safe_int(state.get("resume_count"), default=0, minimum=0),
        "totals": {
            field_name: _safe_int(totals.get(field_name), default=0, minimum=0)
            for field_name in (
                "processed_count",
                "exported_count",
                "skipped_count",
                "failed_count",
                "bytes",
                "artifact_bytes",
                "checkpoint_count",
                "retry_attempt_count",
                "throttle_count",
            )
        } | {
            field_name: sanitize_metric_number(totals.get(field_name))
            for field_name in (
                "request_units",
                "elapsed_seconds",
                "records_per_second",
                "request_units_per_second",
                "bytes_per_second",
            )
        },
        "telemetry": {
            "current_container": _safe_text(telemetry.get("current_container")),
            "current_file": _safe_text(telemetry.get("current_file")),
            "current_page": _safe_int(telemetry.get("current_page"), default=0, minimum=0),
            "checkpoint_position": _safe_int(telemetry.get("checkpoint_position"), default=0, minimum=0),
            "records_processed": _safe_int(telemetry.get("records_processed"), default=0, minimum=0),
            "bytes": _safe_int(telemetry.get("bytes"), default=0, minimum=0),
            "artifact_bytes": _safe_int(
                telemetry.get("artifact_bytes"),
                default=0,
                minimum=0,
            ),
            "request_units": sanitize_metric_number(telemetry.get("request_units")),
            "retries": _safe_int(telemetry.get("retries"), default=0, minimum=0),
            "throttles": _safe_int(telemetry.get("throttles"), default=0, minimum=0),
            "elapsed_seconds": sanitize_metric_number(telemetry.get("elapsed_seconds")),
            "records_per_second": sanitize_metric_number(telemetry.get("records_per_second")),
            "request_units_per_second": sanitize_metric_number(telemetry.get("request_units_per_second")),
            "bytes_per_second": sanitize_metric_number(telemetry.get("bytes_per_second")),
        },
        "source_capacity": public_source_capacity,
        "warnings": [
            _sanitize_data_management_backup_text(warning)
            for warning in (state.get("warnings") or [])[-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES:]
        ],
        "failed_items": [
            sanitize_item_summary(summary)
            for summary in (state.get("failed_items") or [])[-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES:]
            if isinstance(summary, dict)
        ],
        "skipped_items": [
            sanitize_item_summary(summary)
            for summary in (state.get("skipped_items") or [])[-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES:]
            if isinstance(summary, dict)
        ],
        "attempt_history": attempt_history,
        "resources": resources,
    }


def _sanitize_data_management_restore_state_for_admin(state):
    """Expose durable restore progress without backup contents or credentials."""
    if not isinstance(state, dict):
        return {}
    resources = {}
    for resource_name, resource in (state.get("resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
        result = resource.get("result") if isinstance(resource.get("result"), dict) else {}
        resources[_safe_text(resource_name)] = {
            "status": resource.get("status"),
            "phase": resource.get("phase"),
            "attempts": _safe_int(resource.get("attempts"), default=0, minimum=0),
            "started_at": resource.get("started_at"),
            "attempt_started_at": resource.get("attempt_started_at"),
            "updated_at": resource.get("updated_at"),
            "completed_at": resource.get("completed_at"),
            "last_error": _sanitize_data_management_backup_text(resource.get("last_error")),
            "progress": _sanitize_activity_value(progress),
            "result": _sanitize_activity_value(result),
        }
    totals = state.get("totals") if isinstance(state.get("totals"), dict) else {}
    attempt_history = []
    for attempt in (state.get("attempt_history") or [])[-DATA_MANAGEMENT_BACKUP_MAX_RECENT_CHECKPOINTS:]:
        if not isinstance(attempt, dict):
            continue
        attempt_history.append({
            "attempt_id": _safe_text(attempt.get("attempt_id")),
            "lease_generation": _safe_int(attempt.get("lease_generation"), default=0, minimum=0),
            "started_at": attempt.get("started_at"),
            "completed_at": attempt.get("completed_at"),
            "outcome": _safe_text(attempt.get("outcome")),
        })
    return {
        "schema_version": state.get("schema_version"),
        "restore_id": state.get("restore_id"),
        "status": state.get("status"),
        "phase": _sanitize_data_management_backup_text(state.get("phase")),
        "created_at": state.get("created_at"),
        "updated_at": state.get("updated_at"),
        "completed_at": state.get("completed_at"),
        "last_progress_at": state.get("last_progress_at"),
        "resume_count": _safe_int(state.get("resume_count"), default=0, minimum=0),
        "preflight": _sanitize_activity_value(state.get("preflight") if isinstance(state.get("preflight"), dict) else {}),
        "totals": _sanitize_activity_value(totals),
        "warnings": [
            _sanitize_data_management_backup_text(warning)
            for warning in (state.get("warnings") or [])[-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES:]
        ],
        "attempt_history": attempt_history,
        "resources": resources,
    }


def sanitize_data_management_job_for_admin(job):
    if not isinstance(job, dict):
        return None
    result = _sanitize_activity_value(job.get("result") if isinstance(job.get("result"), dict) else {})
    if isinstance(result, dict) and "migration_state" in result:
        result["migration_state"] = _sanitize_data_management_migration_state_for_admin(
            job.get("migration_state")
        )
    if isinstance(result, dict) and job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP:
        if isinstance(result.get("artifacts"), list):
            result["artifacts"] = summarize_backup_artifacts(result.get("artifacts"))
        if isinstance(result.get("warnings"), list):
            result["warnings"] = [
                _sanitize_data_management_backup_text(warning)
                for warning in result.get("warnings", [])[-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES:]
            ]
        if "backup_state" in result:
            result["backup_state"] = _sanitize_data_management_backup_state_for_admin(
                job.get("backup_state")
            )
    if isinstance(result, dict) and job.get("operation") == DATA_MANAGEMENT_OPERATION_RESTORE:
        if isinstance(result.get("artifacts"), list):
            result["artifacts"] = summarize_backup_artifacts(result.get("artifacts"))
        if isinstance(result.get("warnings"), list):
            result["warnings"] = [
                _sanitize_data_management_backup_text(warning)
                for warning in result.get("warnings", [])[-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES:]
            ]
        if "restore_state" in result:
            result["restore_state"] = _sanitize_data_management_restore_state_for_admin(
                job.get("restore_state")
            )
    return {
        "id": job.get("id"),
        "operation": job.get("operation"),
        "backup_type": job.get("backup_type"),
        "status": job.get("status"),
        "created_at": job.get("created_at"),
        "updated_at": job.get("updated_at"),
        "started_at": job.get("started_at"),
        "completed_at": job.get("completed_at"),
        "last_heartbeat_at": job.get("last_heartbeat_at"),
        "last_progress_at": job.get("last_progress_at"),
        "last_message": _sanitize_data_management_backup_text(job.get("last_message")),
        "last_error": _sanitize_data_management_backup_text(job.get("last_error")),
        "cancel_requested_at": job.get("cancel_requested_at"),
        "requested_by_email": job.get("requested_by_email"),
        "scheduled": bool(job.get("scheduled")),
        "progress": job.get("progress") if isinstance(job.get("progress"), dict) else {},
        "warnings": [
            _sanitize_data_management_backup_text(warning)
            for warning in (job.get("warnings") or [])[-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES:]
        ],
        "result": result,
        "migration_state": _sanitize_data_management_migration_state_for_admin(job.get("migration_state")),
        "backup_state": _sanitize_data_management_backup_state_for_admin(job.get("backup_state")),
        "restore_state": _sanitize_data_management_restore_state_for_admin(job.get("restore_state")),
        "can_retry": bool(
            job.get("operation") in {
                DATA_MANAGEMENT_OPERATION_MIGRATION,
                DATA_MANAGEMENT_OPERATION_BACKUP,
                DATA_MANAGEMENT_OPERATION_RESTORE,
                DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE,
            } and
            (
                job.get("status") in {DATA_MANAGEMENT_STATUS_FAILED, DATA_MANAGEMENT_STATUS_CANCELED} or
                (job.get("status") == DATA_MANAGEMENT_STATUS_RUNNING and _is_stale_job(job)) or
                (
                    job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP and
                    job.get("status") == DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS and
                    any(
                        isinstance(resource, dict) and
                        resource.get("status") == BACKUP_RESOURCE_STATUS_FAILED
                        for resource in ((job.get("backup_state") or {}).get("resources") or {}).values()
                    )
                )
            )
        ),
        "can_cancel": bool(
            job.get("operation") in {
                DATA_MANAGEMENT_OPERATION_MIGRATION,
                DATA_MANAGEMENT_OPERATION_BACKUP,
                DATA_MANAGEMENT_OPERATION_RESTORE,
                DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE,
            } and
            job.get("status") in {DATA_MANAGEMENT_STATUS_QUEUED, DATA_MANAGEMENT_STATUS_RUNNING} and
            not job.get("cancel_requested_at")
        ),
    }


def sanitize_data_management_job_item_for_admin(item):
    if not isinstance(item, dict):
        return None
    return {
        "id": item.get("id"),
        "job_id": item.get("job_id"),
        "step_name": item.get("step_name"),
        "status": item.get("status"),
        "message": _sanitize_data_management_job_item_text(item.get("message")),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "details": _sanitize_data_management_job_item_details(item.get("details")),
    }


def get_data_management_job(job_id):
    safe_job_id = _safe_text(job_id)
    if not safe_job_id:
        return None
    try:
        job = _read_job(safe_job_id)
    except CosmosResourceNotFoundError:
        return None
    return job if job.get("type") == DATA_MANAGEMENT_JOB_TYPE else None


def require_workspace_archive_storage():
    """Return the address of the storage account for packages, or refuse when there is none."""
    try:
        client = build_backup_storage_client(get_data_management_settings())
    except ValueError as exc:
        raise DataManagementSettingsValidationError(
            "Set up backup storage in Data Management first. Archive packages are kept there."
        ) from exc
    return _workspace_archive_storage(client)


def _workspace_archive_storage(client):
    # A client made from a shared access signature has it in its address.
    return _safe_text(client.url).split("?", 1)[0].rstrip("/").lower()


def _assert_workspace_archive_storage_unchanged(job, storage):
    """Half a package in one account and half in another would not be a package."""
    if job["archive_plan"].get("storage") != storage:
        raise DataManagementSettingsValidationError(
            "Backup storage changed since this archive started. Change it back, or stop the archive and ask for a new one."
        )


def workspace_archive_job_is_stalled(job):
    """Whether an archive's worker stopped without saying so, or never started."""
    return job.get("status") in {
        DATA_MANAGEMENT_STATUS_QUEUED, DATA_MANAGEMENT_STATUS_RUNNING,
    } and _is_stale_job(job)


def _after_workspace_archive(job):
    """Bring the group in line with an archive job that has stopped."""
    if job.get("operation") == DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE:
        # Loaded when an archive stops, so the engine does not need the group modules for its other work.
        from functions_workspace_archive_approval import after_archive_job
        after_archive_job(job)


def _settle_open_workspace_archives():
    """Finish groups whose archive job ended while its worker was stopping."""
    try:
        from functions_workspace_archive_approval import settle_open_archives
        settle_open_archives()
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Groups being archived could not be checked.",
            {"error_type": type(exc).__name__},
            level=logging.ERROR,
            exceptionTraceback=True,
        )


def request_data_management_job_cancellation(
    job_id,
    requested_by=None,
    requested_by_email=None,
    reason="",
):
    """Request cooperative cancellation without invalidating durable checkpoints."""
    job = get_data_management_job(job_id)
    if not job:
        raise DataManagementSettingsValidationError("Data Management job was not found.")
    operation = _safe_text(job.get("operation"))
    if operation not in {
        DATA_MANAGEMENT_OPERATION_MIGRATION,
        DATA_MANAGEMENT_OPERATION_BACKUP,
        DATA_MANAGEMENT_OPERATION_RESTORE,
        DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE,
    }:
        raise DataManagementSettingsValidationError("Only queued or running backup, restore, archive, and migration jobs can be canceled.")
    if job.get("status") == DATA_MANAGEMENT_STATUS_CANCELED:
        return job
    if job.get("status") in DATA_MANAGEMENT_TERMINAL_STATUSES:
        raise DataManagementSettingsValidationError("Only queued or running jobs can be canceled.")

    # A worker that stopped can't act on the request. If it is only slow, it finds that it lost the job.
    worker_is_gone = (
        operation == DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE
        and job.get("status") == DATA_MANAGEMENT_STATUS_RUNNING and _is_stale_job(job)
    )
    now = _now_iso()
    safe_reason = _safe_text(reason)[:500]
    migration_state = job.get("migration_state")
    if isinstance(migration_state, dict):
        migration_state.update({
            "cancel_requested_at": now,
            "cancel_requested_by": _safe_text(requested_by),
            "cancel_reason": safe_reason,
            "updated_at": now,
        })
    backup_state = job.get("backup_state")
    if isinstance(backup_state, dict):
        backup_state.update({
            "cancel_requested_at": now,
            "cancel_requested_by": _safe_text(requested_by),
            "cancel_reason": safe_reason,
            "updated_at": now,
        })
    restore_state = job.get("restore_state")
    if isinstance(restore_state, dict):
        restore_state.update({
            "cancel_requested_at": now,
            "cancel_requested_by": _safe_text(requested_by),
            "cancel_reason": safe_reason,
            "updated_at": now,
        })

    job.update({
        "cancel_requested_at": now,
        "cancel_requested_by": _safe_text(requested_by),
        "cancel_requested_by_email": _safe_text(requested_by_email),
        "cancel_reason": safe_reason,
        "updated_at": now,
        "last_message": "Data Management job cancellation requested. The worker will stop at its next durable checkpoint.",
        "migration_state": migration_state,
        "backup_state": backup_state,
        "restore_state": restore_state,
    })
    noun = (
        "Backup" if operation == DATA_MANAGEMENT_OPERATION_BACKUP else
        "Restore" if operation == DATA_MANAGEMENT_OPERATION_RESTORE else
        "Archive" if operation == DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE else
        "Migration"
    )
    if job.get("status") == DATA_MANAGEMENT_STATUS_QUEUED or worker_is_gone:
        job.update({
            "status": DATA_MANAGEMENT_STATUS_CANCELED,
            "completed_at": now,
            "last_heartbeat_at": now,
            "last_message": (
                f"The worker of this {operation} had stopped, so it was canceled at once." if worker_is_gone else
                f"Queued {operation} canceled before execution started."
            ),
            "lease_holder_id": None,
            "lease_expires_at": None,
        })
        if isinstance(migration_state, dict):
            migration_state.update({
                "status": DATA_MANAGEMENT_STATUS_CANCELED,
                "completed_at": now,
                "updated_at": now,
            })
        if isinstance(backup_state, dict):
            backup_state.update({
                "status": BACKUP_RESOURCE_STATUS_CANCELED,
                "phase": "canceled",
                "completed_at": now,
                "updated_at": now,
            })
            complete_backup_attempt(backup_state, "canceled")
        if isinstance(restore_state, dict):
            restore_state.update({
                "status": DATA_MANAGEMENT_STATUS_CANCELED,
                "phase": "canceled",
                "completed_at": now,
                "updated_at": now,
            })
            complete_restore_attempt(restore_state, "canceled")
        event_name = f"{operation}-canceled"
        event_message = f"Queued {operation} canceled before execution started."
    else:
        event_name = f"{operation}-cancel-requested"
        event_message = f"{noun} cancellation requested; worker will stop at the next durable checkpoint."

    if operation == DATA_MANAGEMENT_OPERATION_BACKUP:
        job["last_message"] = (
            "Queued backup canceled before execution started."
            if job.get("status") == DATA_MANAGEMENT_STATUS_CANCELED else
            "Backup cancellation requested. The worker will stop at its next durable checkpoint."
        )
    elif operation == DATA_MANAGEMENT_OPERATION_RESTORE:
        job["last_message"] = (
            "Queued restore canceled before execution started."
            if job.get("status") == DATA_MANAGEMENT_STATUS_CANCELED else
            "Restore cancellation requested. The worker will stop at its next durable checkpoint."
        )

    saved_job = _save_data_management_job(job)
    _record_data_management_job_event(
        saved_job.get("id"),
        event_name,
        saved_job,
        status=saved_job.get("status"),
        message=event_message,
        details={
            "cancel_requested_at": now,
            "has_reason": bool(safe_reason),
        },
    )
    if saved_job.get("status") == DATA_MANAGEMENT_STATUS_CANCELED:
        _after_workspace_archive(saved_job)
    return saved_job


def request_data_management_migration_cancellation(
    job_id,
    requested_by=None,
    requested_by_email=None,
    reason="",
):
    """Retain the migration-specific API while delegating to the shared job control."""
    job = get_data_management_job(job_id)
    if not job or job.get("operation") != DATA_MANAGEMENT_OPERATION_MIGRATION:
        raise DataManagementSettingsValidationError("Data Management migration job was not found.")
    return request_data_management_job_cancellation(
        job_id,
        requested_by=requested_by,
        requested_by_email=requested_by_email,
        reason=reason,
    )


def retry_data_management_migration_job(job_id):
    """Requeue a failed migration without changing its provenance identity or checkpoints."""
    job = get_data_management_job(job_id)
    if not job:
        raise DataManagementSettingsValidationError("Data Management job was not found.")
    if job.get("operation") != DATA_MANAGEMENT_OPERATION_MIGRATION:
        raise DataManagementSettingsValidationError("Only migration jobs can be retried from migration checkpoints.")
    retryable_statuses = {DATA_MANAGEMENT_STATUS_FAILED, DATA_MANAGEMENT_STATUS_CANCELED}
    if job.get("status") == DATA_MANAGEMENT_STATUS_RUNNING and _is_stale_job(job):
        retryable_statuses.add(DATA_MANAGEMENT_STATUS_RUNNING)
    if job.get("status") not in retryable_statuses:
        raise DataManagementSettingsValidationError(
            "Only failed, canceled, or stale migration jobs can be retried."
        )
    migration_state = job.get("migration_state")
    canceled_before_start = (
        job.get("status") == DATA_MANAGEMENT_STATUS_CANCELED and
        not isinstance(migration_state, dict)
    )
    if not canceled_before_start and (
        not isinstance(migration_state, dict) or not migration_state.get("migration_id")
    ):
        raise DataManagementSettingsValidationError("This migration does not have durable checkpoint state to retry.")
    if (
        not canceled_before_start and
        _safe_text(migration_state.get("migration_id")) != _safe_text(job.get("id"))
    ):
        raise DataManagementSettingsValidationError("Migration checkpoint identity does not match the job identity.")

    now = _now_iso()
    if isinstance(migration_state, dict):
        migration_state["last_cancellation"] = {
            "requested_at": migration_state.get("cancel_requested_at"),
            "requested_by": migration_state.get("cancel_requested_by"),
            "reason": migration_state.get("cancel_reason"),
        }
        migration_state.update({
            "status": DATA_MANAGEMENT_STATUS_QUEUED,
            "updated_at": now,
            "last_error": None,
            "retry_requested_at": now,
            "cancel_requested_at": None,
            "cancel_requested_by": None,
            "cancel_reason": None,
        })
    job.update({
        "status": DATA_MANAGEMENT_STATUS_QUEUED,
        "updated_at": now,
        "completed_at": None,
        "last_heartbeat_at": None,
        "last_message": "Migration retry queued from durable checkpoints",
        "last_error": None,
        "last_cancellation": {
            "requested_at": job.get("cancel_requested_at"),
            "requested_by": job.get("cancel_requested_by"),
            "requested_by_email": job.get("cancel_requested_by_email"),
            "reason": job.get("cancel_reason"),
        },
        "cancel_requested_at": None,
        "cancel_requested_by": None,
        "cancel_requested_by_email": None,
        "cancel_reason": None,
        "lease_holder_id": None,
        "lease_expires_at": None,
        "migration_state": migration_state,
        "result": {},
    })
    saved_job = _save_data_management_job(job)
    _record_data_management_job_event(
        saved_job.get("id"),
        "migration-retry-queued",
        saved_job,
        status=DATA_MANAGEMENT_STATUS_QUEUED,
        message="Migration retry queued from durable checkpoints",
        details={
            "migration_id": (
                migration_state.get("migration_id")
                if isinstance(migration_state, dict) else
                job.get("id")
            ),
            "resume_count": (
                migration_state.get("resume_count")
                if isinstance(migration_state, dict) else
                0
            ),
        },
    )
    return saved_job


def retry_data_management_backup_job(job_id):
    """Requeue a backup from durable checkpoints without changing its immutable plan."""
    job = get_data_management_job(job_id)
    if not job or job.get("operation") != DATA_MANAGEMENT_OPERATION_BACKUP:
        raise DataManagementSettingsValidationError("Data Management backup job was not found.")
    retryable_statuses = {DATA_MANAGEMENT_STATUS_FAILED, DATA_MANAGEMENT_STATUS_CANCELED}
    backup_state = job.get("backup_state")
    has_retryable_resource_failures = any(
        isinstance(resource, dict) and
        resource.get("status") == BACKUP_RESOURCE_STATUS_FAILED
        for resource in ((backup_state or {}).get("resources") or {}).values()
    )
    if (
        job.get("status") == DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS and
        has_retryable_resource_failures
    ):
        retryable_statuses.add(DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS)
    if job.get("status") == DATA_MANAGEMENT_STATUS_RUNNING and _is_stale_job(job):
        retryable_statuses.add(DATA_MANAGEMENT_STATUS_RUNNING)
    if job.get("status") not in retryable_statuses:
        raise DataManagementSettingsValidationError(
            "Only failed, canceled, or stale backup jobs can be retried."
        )
    backup_plan = job.get("backup_plan")
    canceled_before_start = (
        job.get("status") == DATA_MANAGEMENT_STATUS_CANCELED and
        not isinstance(backup_state, dict)
    )
    if not canceled_before_start and (
        not isinstance(backup_plan, dict) or
        not isinstance(backup_state, dict) or
        _safe_text(backup_state.get("backup_id")) != _safe_text(job.get("id"))
    ):
        raise DataManagementSettingsValidationError(
            "This backup does not have durable checkpoint state to retry."
        )

    now = _now_iso()
    if isinstance(backup_state, dict):
        backup_state["last_cancellation"] = {
            "requested_at": backup_state.get("cancel_requested_at"),
            "requested_by": backup_state.get("cancel_requested_by"),
            "reason": backup_state.get("cancel_reason"),
        }
        backup_state.update({
            "status": BACKUP_RESOURCE_STATUS_PENDING,
            "phase": "queued",
            "updated_at": now,
            "completed_at": None,
            "cancel_requested_at": None,
            "cancel_requested_by": None,
            "cancel_reason": None,
        })
    job.update({
        "status": DATA_MANAGEMENT_STATUS_QUEUED,
        "updated_at": now,
        "completed_at": None,
        "last_heartbeat_at": None,
        "last_message": "Backup retry queued from durable checkpoints",
        "last_error": None,
        "last_cancellation": {
            "requested_at": job.get("cancel_requested_at"),
            "requested_by": job.get("cancel_requested_by"),
            "requested_by_email": job.get("cancel_requested_by_email"),
            "reason": job.get("cancel_reason"),
        },
        "cancel_requested_at": None,
        "cancel_requested_by": None,
        "cancel_requested_by_email": None,
        "cancel_reason": None,
        "lease_holder_id": None,
        "lease_expires_at": None,
        "backup_source_lock": None,
        "backup_state": backup_state,
        "result": {},
    })
    saved_job = _save_data_management_job(job)
    _record_data_management_job_event(
        saved_job.get("id"),
        "backup-retry-queued",
        saved_job,
        status=DATA_MANAGEMENT_STATUS_QUEUED,
        message="Backup retry queued from durable checkpoints",
        details={
            "source_cutoff_at": (backup_plan or {}).get("source_cutoff_at"),
            "resume_count": (backup_state or {}).get("resume_count", 0),
        },
    )
    return saved_job


def retry_data_management_restore_job(job_id):
    """Requeue a restore from durable checkpoints without changing its immutable plan."""
    job = get_data_management_job(job_id)
    if not job or job.get("operation") != DATA_MANAGEMENT_OPERATION_RESTORE:
        raise DataManagementSettingsValidationError("Data Management restore job was not found.")
    retryable_statuses = {DATA_MANAGEMENT_STATUS_FAILED, DATA_MANAGEMENT_STATUS_CANCELED}
    if job.get("status") == DATA_MANAGEMENT_STATUS_RUNNING and _is_stale_job(job):
        retryable_statuses.add(DATA_MANAGEMENT_STATUS_RUNNING)
    if job.get("status") not in retryable_statuses:
        raise DataManagementSettingsValidationError(
            "Only failed, canceled, or stale restore jobs can be retried."
        )
    restore_plan = job.get("restore_plan")
    restore_state = job.get("restore_state")
    canceled_before_start = (
        job.get("status") == DATA_MANAGEMENT_STATUS_CANCELED and
        not isinstance(restore_state, dict)
    )
    if not canceled_before_start and (
        not isinstance(restore_plan, dict) or
        not isinstance(restore_state, dict) or
        _safe_text(restore_state.get("restore_id")) != _safe_text(job.get("id"))
    ):
        raise DataManagementSettingsValidationError(
            "This restore does not have durable checkpoint state to retry."
        )

    now = _now_iso()
    if isinstance(restore_state, dict):
        restore_state["last_cancellation"] = {
            "requested_at": restore_state.get("cancel_requested_at"),
            "requested_by": restore_state.get("cancel_requested_by"),
            "reason": restore_state.get("cancel_reason"),
        }
        restore_state.update({
            "status": DATA_MANAGEMENT_STATUS_QUEUED,
            "phase": "queued",
            "updated_at": now,
            "completed_at": None,
            "cancel_requested_at": None,
            "cancel_requested_by": None,
            "cancel_reason": None,
        })
    job.update({
        "status": DATA_MANAGEMENT_STATUS_QUEUED,
        "updated_at": now,
        "completed_at": None,
        "last_heartbeat_at": None,
        "last_message": "Restore retry queued from durable checkpoints",
        "last_error": None,
        "last_cancellation": {
            "requested_at": job.get("cancel_requested_at"),
            "requested_by": job.get("cancel_requested_by"),
            "requested_by_email": job.get("cancel_requested_by_email"),
            "reason": job.get("cancel_reason"),
        },
        "cancel_requested_at": None,
        "cancel_requested_by": None,
        "cancel_requested_by_email": None,
        "cancel_reason": None,
        "lease_holder_id": None,
        "lease_expires_at": None,
        "restore_state": restore_state,
        "result": {},
    })
    saved_job = _save_data_management_job(job)
    _record_data_management_job_event(
        saved_job.get("id"),
        "restore-retry-queued",
        saved_job,
        status=DATA_MANAGEMENT_STATUS_QUEUED,
        message="Restore retry queued from durable checkpoints",
        details={
            "source_backup_id": (restore_plan or {}).get("source_backup_id"),
            "resume_count": (restore_state or {}).get("resume_count", 0),
        },
    )
    return saved_job


def retry_data_management_workspace_archive_job(job_id):
    """Requeue an archive. Items that are already in the package are not copied again."""
    job = get_data_management_job(job_id)
    if not job or job.get("operation") != DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE:
        raise DataManagementSettingsValidationError("The archive was not found.")
    if (
        job.get("status") not in {DATA_MANAGEMENT_STATUS_FAILED, DATA_MANAGEMENT_STATUS_CANCELED}
        and not workspace_archive_job_is_stalled(job)
    ):
        raise DataManagementSettingsValidationError(
            "Only failed, canceled, or stale archives can be retried."
        )
    _assert_workspace_archive_storage_unchanged(job, require_workspace_archive_storage())
    # Loaded when an archive is retried, so the engine does not need the group modules for its other work.
    from functions_workspace_archive_approval import assert_archive_approved
    from public_errors import PublicError
    try:
        assert_archive_approved(job)
    except PublicError as exc:
        raise DataManagementSettingsValidationError(exc.public_message) from exc
    job.update({
        "status": DATA_MANAGEMENT_STATUS_QUEUED,
        "updated_at": _now_iso(),
        "completed_at": None,
        "last_heartbeat_at": None,
        "last_message": "Archive retry queued",
        "last_error": None,
        "cancel_requested_at": None,
        "cancel_requested_by": None,
        "cancel_requested_by_email": None,
        "cancel_reason": None,
        "lease_holder_id": None,
        "lease_expires_at": None,
        "result": {},
    })
    saved_job = _save_data_management_job(job)
    _record_data_management_job_event(
        saved_job.get("id"), "archive-retry-queued", saved_job,
        status=DATA_MANAGEMENT_STATUS_QUEUED, message="Archive retry queued",
    )
    return saved_job


def get_data_management_job_items(job_id, limit=200):
    safe_job_id = _safe_text(job_id)
    if not safe_job_id:
        return []
    safe_limit = _safe_int(limit, default=200, minimum=1, maximum=500)
    query = "SELECT * FROM c WHERE c.job_id = @job_id AND c.type = @type ORDER BY c.created_at ASC"
    parameters = [
        {"name": "@job_id", "value": safe_job_id},
        {"name": "@type", "value": DATA_MANAGEMENT_JOB_ITEM_TYPE},
    ]
    return list(cosmos_data_management_job_items_container.query_items(
        query=query,
        parameters=parameters,
        partition_key=safe_job_id,
        max_item_count=safe_limit,
    ))[:safe_limit]


def get_data_management_job_detail(job_id):
    job = get_data_management_job(job_id)
    if not job:
        return None
    sanitized_job = sanitize_data_management_job_for_admin(job)
    reconciliation_resource = (
        ((job.get("migration_state") or {}).get("resources") or {}).get(
            "reconciliation:cutover"
        )
        if isinstance(job.get("migration_state"), dict) else None
    )
    reconciliation_result = (
        reconciliation_resource.get("result")
        if isinstance(reconciliation_resource, dict) and
        isinstance(reconciliation_resource.get("result"), dict)
        else None
    )
    if reconciliation_result and isinstance(sanitized_job, dict):
        sanitized_result = (
            sanitized_job.get("result")
            if isinstance(sanitized_job.get("result"), dict)
            else {}
        )
        artifacts = (
            list(sanitized_result.get("artifacts"))
            if isinstance(sanitized_result.get("artifacts"), list)
            else []
        )
        if not any(
            isinstance(artifact, dict) and artifact.get("type") == "migration_reconciliation"
            for artifact in artifacts
        ):
            reconciliation_artifact = _summarize_backup_artifact(reconciliation_result)
            if reconciliation_artifact:
                artifacts.append(reconciliation_artifact)
        sanitized_result["artifacts"] = artifacts
        sanitized_result["artifact_count"] = len(artifacts)
        sanitized_job["result"] = sanitized_result
    return {
        "job": sanitized_job,
        "items": [
            sanitized_item
            for sanitized_item in (
                sanitize_data_management_job_item_for_admin(item)
                for item in get_data_management_job_items(job.get("id"))
            )
            if sanitized_item
        ],
    }


def get_data_management_job_progress(job_id):
    job = get_data_management_job(job_id)
    if not job:
        return None
    public_job = sanitize_data_management_job_for_admin(job)
    return {
        "id": public_job.get("id"),
        "operation": public_job.get("operation"),
        "status": public_job.get("status"),
        "updated_at": public_job.get("updated_at"),
        "last_heartbeat_at": public_job.get("last_heartbeat_at"),
        "last_progress_at": public_job.get("last_progress_at"),
        "last_message": public_job.get("last_message"),
        "last_error": public_job.get("last_error"),
        "progress": public_job.get("progress"),
        "migration_state": public_job.get("migration_state"),
        "backup_state": public_job.get("backup_state"),
        "can_retry": public_job.get("can_retry"),
        "can_cancel": public_job.get("can_cancel"),
    }


def _summarize_backup_artifact(artifact):
    if not isinstance(artifact, dict):
        return None
    allowed_fields = [
        "name",
        "type",
        "category",
        "status",
        "path",
        "bytes",
        "item_count",
        "copied_count",
        "created_count",
        "updated_count",
        "unchanged_count",
        "skipped_count",
        "failed_count",
        "collision_count",
        "missing_count",
        "not_applicable_count",
        "processed_count",
        "request_units",
        "elapsed_seconds",
        "items_per_second",
        "records_per_second",
        "bytes_per_second",
        "request_units_per_second",
        "parallel_operations",
        "active_parallel_operations",
        "batch_size",
        "retry_count",
        "retry_attempt_count",
        "throttle_count",
        "source_page_count",
        "page_count",
        "part_count",
        "throttle_delay_seconds",
        "prior_failed_count",
        "checkpoint_count",
        "source_read_count",
        "destination_accepted_count",
        "destination_failed_count",
        "destination_provenance_skip_count",
        "blob_count",
        "reused_count",
        "encrypted",
        "transfer_format",
        "chunk_size_bytes",
        "container_name",
        "partition_key_path",
        "index_name",
        "partial_since_epoch",
        "partial_filter",
        "prefix",
        "migration_mode",
        "readiness",
        "deletion_policy",
        "deletion_status",
        "deletion_blockers",
        "deleted_count",
        "delete_candidate_count",
        "remaining_destination_only_owned_count",
        "destination_only_unowned_count",
        "unresolved_scope_count",
        "stale_count",
        "keyset_cursor",
        "actual_outcomes",
        "preview_actual_divergence",
        "services",
        "warning",
        "available",
        "integrity_status",
        "schema_fingerprint",
        "source_window",
        "concurrent_write_semantics",
    ]
    summary = {
        field_name: _sanitize_activity_value(artifact.get(field_name))
        for field_name in allowed_fields
        if artifact.get(field_name) is not None
    }
    for text_field in ("path", "prefix", "warning", "partial_filter"):
        if text_field in summary:
            summary[text_field] = _sanitize_data_management_backup_text(summary[text_field])
    return summary


def summarize_backup_artifacts(artifacts):
    if not isinstance(artifacts, list):
        return []
    return [summary for summary in (_summarize_backup_artifact(artifact) for artifact in artifacts) if summary]


def _backup_artifact_totals(artifacts):
    totals = {
        "artifact_count": 0,
        "bytes": 0,
        "record_count": 0,
        "blob_count": 0,
        "warning_count": 0,
    }
    artifact_list = artifacts if isinstance(artifacts, list) else []
    for artifact in artifact_list:
        if not isinstance(artifact, dict):
            continue
        totals["artifact_count"] += 1
        totals["bytes"] += _safe_int(artifact.get("bytes"), default=0, minimum=0)
        totals["record_count"] += _safe_int(
            artifact.get("item_count", artifact.get("copied_count")),
            default=0,
            minimum=0,
        )
        totals["blob_count"] += _safe_int(artifact.get("blob_count"), default=0, minimum=0)
        if artifact.get("warning") or artifact.get("status") == "warning":
            totals["warning_count"] += 1
    return totals


def sanitize_data_management_backup_for_admin(job):
    public_job = sanitize_data_management_job_for_admin(job)
    if not public_job:
        return None
    result = public_job.get("result") if isinstance(public_job.get("result"), dict) else {}
    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), list) else []
    totals = _backup_artifact_totals(artifacts)
    return {
        "id": public_job.get("id"),
        "backup_type": public_job.get("backup_type"),
        "status": public_job.get("status"),
        "created_at": public_job.get("created_at"),
        "completed_at": public_job.get("completed_at"),
        "scheduled": public_job.get("scheduled"),
        "manifest_path": result.get("manifest_path"),
        "base_prefix": result.get("base_prefix"),
        "artifact_count": totals.get("artifact_count") or result.get("artifact_count") or 0,
        "bytes": totals.get("bytes", 0),
        "record_count": totals.get("record_count", 0),
        "blob_count": totals.get("blob_count", 0),
        "warning_count": len(public_job.get("warnings") or []) + totals.get("warning_count", 0),
        "encrypted": any(bool(artifact.get("encrypted")) for artifact in artifacts if isinstance(artifact, dict)),
        "last_message": public_job.get("last_message"),
        "can_delete": public_job.get("status") in DATA_MANAGEMENT_TERMINAL_STATUSES,
    }


def get_data_management_backup_inventory(limit=100):
    page = _query_data_management_history_page("backups", limit)
    return [
        backup
        for backup in (
            sanitize_data_management_backup_for_admin(job)
            for job in page["items"]
        )
        if backup
    ]


def _count_data_management_backups(extra_clauses=None, extra_parameters=None):
    """Count backups with a VALUE aggregate; the Python client cannot serve GROUP BY here."""
    clauses = ["c.type = @type", "c.operation = @operation"]
    parameters = [
        {"name": "@type", "value": DATA_MANAGEMENT_JOB_TYPE},
        {"name": "@operation", "value": DATA_MANAGEMENT_OPERATION_BACKUP},
    ]
    clauses.extend(extra_clauses or [])
    parameters.extend(extra_parameters or [])
    rows = _query_data_management_history_items(
        query=f"SELECT VALUE COUNT(1) FROM c WHERE {' AND '.join(clauses)}",
        parameters=parameters,
    )
    return _safe_int(rows[0], default=0, minimum=0) if rows else 0


def _get_data_management_backup_global_summary():
    summary = {
        "full": 0,
        "partial": 0,
        "available": 0,
        "running": 0,
        "failed": 0,
        "total": 0,
        "latest_full": None,
        "latest_partial": None,
    }
    parameters = [
        {"name": "@type", "value": DATA_MANAGEMENT_JOB_TYPE},
        {"name": "@operation", "value": DATA_MANAGEMENT_OPERATION_BACKUP},
    ]
    available_clause = "(c.status = @completed OR c.status = @completed_with_warnings)"
    available_parameters = [
        {"name": "@completed", "value": DATA_MANAGEMENT_STATUS_COMPLETED},
        {
            "name": "@completed_with_warnings",
            "value": DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
        },
    ]

    summary["total"] = _count_data_management_backups()
    summary["available"] = _count_data_management_backups(
        [available_clause],
        available_parameters,
    )
    summary["running"] = _count_data_management_backups(
        ["c.status = @running"],
        [{"name": "@running", "value": DATA_MANAGEMENT_STATUS_RUNNING}],
    )
    summary["failed"] = _count_data_management_backups(
        ["c.status = @failed"],
        [{"name": "@failed", "value": DATA_MANAGEMENT_STATUS_FAILED}],
    )
    for backup_type, summary_field in (
        (DATA_MANAGEMENT_BACKUP_FULL, "full"),
        (DATA_MANAGEMENT_BACKUP_PARTIAL, "partial"),
    ):
        summary[summary_field] = _count_data_management_backups(
            [available_clause, "c.backup_type = @backup_type"],
            available_parameters + [
                {"name": "@backup_type", "value": backup_type},
            ],
        )

    for backup_type, summary_field in (
        (DATA_MANAGEMENT_BACKUP_FULL, "latest_full"),
        (DATA_MANAGEMENT_BACKUP_PARTIAL, "latest_partial"),
    ):
        latest_query = (
            "SELECT TOP 1 * FROM c WHERE c.type = @type "
            "AND c.operation = @operation AND c.backup_type = @backup_type "
            "AND (c.status = @completed OR c.status = @completed_with_warnings) "
            "ORDER BY c.created_at DESC, c.id DESC"
        )
        latest_parameters = parameters + [
            {"name": "@backup_type", "value": backup_type},
            {"name": "@completed", "value": DATA_MANAGEMENT_STATUS_COMPLETED},
            {
                "name": "@completed_with_warnings",
                "value": DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
            },
        ]
        latest_jobs = _query_data_management_history_items(
            query=latest_query,
            parameters=latest_parameters,
            max_item_count=1,
        )
        if latest_jobs:
            summary[summary_field] = sanitize_data_management_backup_for_admin(
                latest_jobs[0]
            )
    return summary


def get_data_management_backup_summary(
    limit=DATA_MANAGEMENT_DEFAULT_JOB_LIMIT,
    continuation_token=None,
    filters=None,
):
    page = _query_data_management_history_page(
        "backups",
        limit,
        continuation_token=continuation_token,
        filters=filters,
    )
    backups = [
        backup
        for backup in (
            sanitize_data_management_backup_for_admin(job)
            for job in page["items"]
        )
        if backup
    ]
    page["pagination"]["returned_count"] = len(backups)
    return {
        "summary": _get_data_management_backup_global_summary(),
        "backups": backups,
        "pagination": page["pagination"],
        "filters": page["filters"],
    }


def calculate_data_management_backup_retention_cutoff(settings, current_time=None):
    """Return the UTC cutoff before which terminal backups are retention candidates."""
    normalized_settings = normalize_data_management_settings(existing_settings=settings or {})
    now = current_time if isinstance(current_time, datetime) else _now_utc()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc) - timedelta(days=normalized_settings["retention_days"])


def _should_run_data_management_backup_retention_cleanup(settings, current_time=None):
    if not _safe_bool((settings or {}).get("enabled"), False):
        return False
    now = current_time if isinstance(current_time, datetime) else _now_utc()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    last_run = _parse_iso_datetime((settings or {}).get("backup_retention_cleanup_last_run_at"))
    if not last_run:
        return True
    return (
        now.astimezone(timezone.utc) - last_run
    ).total_seconds() >= DATA_MANAGEMENT_BACKUP_RETENTION_CLEANUP_INTERVAL_SECONDS


def _backup_cleanup_not_found(error):
    status_code = getattr(error, "status_code", None)
    if status_code is None:
        status_code = getattr(getattr(error, "response", None), "status_code", None)
    return (
        status_code == 404 or
        isinstance(error, (CosmosResourceNotFoundError, ResourceNotFoundError))
    )


def _get_existing_backup_container_client(settings):
    validate_data_management_storage_is_dedicated(settings)
    blob_service_client = build_backup_storage_client(settings)
    return blob_service_client.get_container_client(settings.get("backup_storage_container_name"))


def _backup_cleanup_allowed_prefix(job, settings):
    backup_plan = job.get("backup_plan") if isinstance(job, dict) else {}
    allowed_prefix = _safe_text(
        (backup_plan or {}).get("backup_storage_path_prefix") or
        (settings or {}).get("backup_storage_path_prefix"),
        "simplechat-backups",
    ).strip("/")
    if not allowed_prefix:
        raise DataManagementSettingsValidationError("Backup storage path prefix is required before cleanup.")
    return allowed_prefix


def _normalize_backup_cleanup_blob_target(value, allowed_prefix, target_kind):
    normalized = _safe_text(value).strip("/")
    if not normalized:
        return ""
    if normalized == allowed_prefix and target_kind == "prefix":
        raise DataManagementSettingsValidationError(
            "Backup cleanup refused to delete the entire configured backup prefix."
        )
    if normalized == allowed_prefix or normalized.startswith(f"{allowed_prefix}/"):
        return normalized
    raise DataManagementSettingsValidationError(
        "Backup cleanup refused an artifact path outside the configured backup prefix."
    )


def _collect_backup_artifact_delete_targets(job, settings):
    result = job.get("result") if isinstance((job or {}).get("result"), dict) else {}
    allowed_prefix = _backup_cleanup_allowed_prefix(job, settings)
    prefixes = set()
    blob_names = set()

    base_prefix = _normalize_backup_cleanup_blob_target(
        result.get("base_prefix"),
        allowed_prefix,
        "prefix",
    )
    if base_prefix:
        prefixes.add(f"{base_prefix.rstrip('/')}/")

    def collect(value):
        if isinstance(value, dict):
            for field_name in ("manifest_path", "artifact_path", "path"):
                blob_name = _normalize_backup_cleanup_blob_target(
                    value.get(field_name),
                    allowed_prefix,
                    "blob",
                )
                if blob_name:
                    blob_names.add(blob_name)
            prefix = _normalize_backup_cleanup_blob_target(
                value.get("prefix"),
                allowed_prefix,
                "prefix",
            )
            if prefix:
                prefixes.add(f"{prefix.rstrip('/')}/")
            for nested_value in value.values():
                collect(nested_value)
        elif isinstance(value, list):
            for nested_value in value:
                collect(nested_value)

    collect(result)
    return prefixes, blob_names


def _get_backup_blob_name(blob_item):
    if isinstance(blob_item, dict):
        return _safe_text(blob_item.get("name"))
    return _safe_text(getattr(blob_item, "name", blob_item))


def _delete_backup_blob_artifacts(job, settings):
    prefixes, blob_names = _collect_backup_artifact_delete_targets(job, settings)
    summary = {
        "prefix_count": len(prefixes),
        "blob_name_count": len(blob_names),
        "deleted_blob_count": 0,
        "missing_blob_count": 0,
    }
    if not prefixes and not blob_names:
        return summary

    container_client = _get_existing_backup_container_client(settings)
    deleted_blob_names = set()

    for prefix in sorted(prefixes):
        for blob_item in container_client.list_blobs(name_starts_with=prefix):
            blob_name = _get_backup_blob_name(blob_item)
            if not blob_name or blob_name in deleted_blob_names:
                continue
            try:
                container_client.delete_blob(blob_name)
                deleted_blob_names.add(blob_name)
                summary["deleted_blob_count"] += 1
            except Exception as exc:
                if _backup_cleanup_not_found(exc):
                    summary["missing_blob_count"] += 1
                    continue
                raise

    for blob_name in sorted(blob_names):
        if blob_name in deleted_blob_names:
            continue
        try:
            container_client.delete_blob(blob_name)
            deleted_blob_names.add(blob_name)
            summary["deleted_blob_count"] += 1
        except Exception as exc:
            if _backup_cleanup_not_found(exc):
                summary["missing_blob_count"] += 1
                continue
            raise

    return summary


def _delete_backup_latest_item_states(job):
    safe_job_id = _safe_text((job or {}).get("id"))
    if not safe_job_id:
        return 0
    container = _get_data_management_backup_item_states_container()
    query = "SELECT * FROM c WHERE c.type = @type AND c.job_id = @job_id"
    parameters = [
        {"name": "@type", "value": DATA_MANAGEMENT_BACKUP_LATEST_ITEM_STATE_TYPE},
        {"name": "@job_id", "value": safe_job_id},
    ]
    states = list(container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
    ))
    deleted_count = 0
    for state in states:
        if _safe_text((state or {}).get("job_id")) != safe_job_id:
            continue
        state_id = _safe_text((state or {}).get("id"))
        source_scope = _safe_text((state or {}).get("source_scope")) or _get_backup_source_scope(job)
        if not state_id or not source_scope:
            continue
        try:
            container.delete_item(item=state_id, partition_key=source_scope)
            deleted_count += 1
        except Exception as exc:
            if _backup_cleanup_not_found(exc):
                continue
            raise
    return deleted_count


def _delete_data_management_job_items(job_id):
    safe_job_id = _safe_text(job_id)
    if not safe_job_id:
        return 0
    query = "SELECT * FROM c WHERE c.job_id = @job_id"
    parameters = [{"name": "@job_id", "value": safe_job_id}]
    items = list(cosmos_data_management_job_items_container.query_items(
        query=query,
        parameters=parameters,
        partition_key=safe_job_id,
        max_item_count=500,
    ))
    deleted_count = 0
    for item in items:
        if _safe_text((item or {}).get("job_id")) != safe_job_id:
            continue
        item_id = _safe_text((item or {}).get("id"))
        if not item_id:
            continue
        try:
            cosmos_data_management_job_items_container.delete_item(
                item=item_id,
                partition_key=safe_job_id,
            )
            deleted_count += 1
        except Exception as exc:
            if _backup_cleanup_not_found(exc):
                continue
            raise
    return deleted_count


def _delete_data_management_job_record(job):
    safe_job_id = _safe_text((job or {}).get("id"))
    if not safe_job_id:
        return False
    delete_kwargs = {}
    if (job or {}).get("_etag"):
        delete_kwargs.update({
            "etag": job.get("_etag"),
            "match_condition": MatchConditions.IfNotModified,
        })
    try:
        cosmos_data_management_jobs_container.delete_item(
            item=safe_job_id,
            partition_key=safe_job_id,
            **delete_kwargs,
        )
        return True
    except Exception as exc:
        if _backup_cleanup_not_found(exc):
            return False
        raise


def _assert_backup_cleanup_allowed(job):
    if not isinstance(job, dict) or job.get("operation") != DATA_MANAGEMENT_OPERATION_BACKUP:
        raise DataManagementSettingsValidationError("Data Management backup was not found.")
    if job.get("status") not in DATA_MANAGEMENT_TERMINAL_STATUSES:
        raise DataManagementSettingsValidationError(
            "Only completed, failed, or canceled backup jobs can be deleted. Cancel active backups first."
        )


def _delete_data_management_backup_job(
    job,
    settings,
    requested_by=None,
    requested_by_email=None,
    reason="manual",
):
    _assert_backup_cleanup_allowed(job)
    safe_job_id = _safe_text(job.get("id"))
    cleanup_job = copy.deepcopy(job)
    cleanup_job["requested_by"] = _safe_text(requested_by) or _safe_text(job.get("requested_by")) or "system"
    cleanup_job["requested_by_email"] = (
        _safe_text(requested_by_email) or
        _safe_text(job.get("requested_by_email")) or
        "system"
    )
    deleted_at = _now_iso()
    blob_summary = _delete_backup_blob_artifacts(job, settings)
    latest_state_deleted_count = _delete_backup_latest_item_states(job)
    job_item_deleted_count = _delete_data_management_job_items(safe_job_id)
    job_deleted = _delete_data_management_job_record(job)
    cleanup_summary = {
        "job_id": safe_job_id,
        "backup_type": job.get("backup_type"),
        "status": job.get("status"),
        "deleted_at": deleted_at,
        "reason": _safe_text(reason) or "manual",
        "job_deleted": job_deleted,
        "job_item_deleted_count": job_item_deleted_count,
        "latest_item_state_deleted_count": latest_state_deleted_count,
        **blob_summary,
    }
    _log_data_management_activity(
        cleanup_job,
        "data_management_backup_deleted",
        "success",
        "Deleted Data Management backup artifacts and metadata.",
        details=cleanup_summary,
    )
    log_event(
        "[DATA_MANAGEMENT] Backup cleanup completed.",
        cleanup_summary,
        level=logging.INFO,
    )
    return cleanup_summary


def delete_data_management_backup(
    backup_id,
    requested_by=None,
    requested_by_email=None,
    reason="manual",
    settings=None,
):
    safe_backup_id = _safe_text(backup_id)
    if not safe_backup_id:
        raise DataManagementSettingsValidationError("Backup id is required.")
    job = get_data_management_job(safe_backup_id)
    if not job:
        raise DataManagementSettingsValidationError("Data Management backup was not found.")
    cleanup_settings = normalize_data_management_settings(
        existing_settings=settings or get_data_management_settings()
    )
    return _delete_data_management_backup_job(
        job,
        cleanup_settings,
        requested_by=requested_by,
        requested_by_email=requested_by_email,
        reason=reason,
    )


def _get_latest_successful_full_backup_id():
    query = (
        "SELECT TOP 1 * FROM c WHERE c.type = @type AND c.operation = @operation "
        "AND c.backup_type = @backup_type "
        "AND (c.status = @completed OR c.status = @completed_with_warnings) "
        "ORDER BY c.created_at DESC, c.id DESC"
    )
    parameters = [
        {"name": "@type", "value": DATA_MANAGEMENT_JOB_TYPE},
        {"name": "@operation", "value": DATA_MANAGEMENT_OPERATION_BACKUP},
        {"name": "@backup_type", "value": DATA_MANAGEMENT_BACKUP_FULL},
        {"name": "@completed", "value": DATA_MANAGEMENT_STATUS_COMPLETED},
        {
            "name": "@completed_with_warnings",
            "value": DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
        },
    ]
    jobs = list(cosmos_data_management_jobs_container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
        max_item_count=1,
    ))
    for job in jobs:
        if (
            isinstance(job, dict) and
            job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP and
            job.get("backup_type") == DATA_MANAGEMENT_BACKUP_FULL and
            job.get("status") in {
                DATA_MANAGEMENT_STATUS_COMPLETED,
                DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
            }
        ):
            return _safe_text(job.get("id"))
    return ""


def _get_backup_retention_candidates(cutoff_at, protected_backup_id="", limit=DATA_MANAGEMENT_BACKUP_RETENTION_CLEANUP_LIMIT):
    safe_limit = _safe_int(
        limit,
        default=DATA_MANAGEMENT_BACKUP_RETENTION_CLEANUP_LIMIT,
        minimum=1,
        maximum=100,
    )
    cutoff_iso = cutoff_at.isoformat()
    query = (
        "SELECT TOP @limit * FROM c WHERE c.type = @type AND c.operation = @operation "
        "AND c.created_at < @cutoff_at ORDER BY c.created_at ASC, c.id ASC"
    )
    parameters = [
        {"name": "@limit", "value": safe_limit * 2},
        {"name": "@type", "value": DATA_MANAGEMENT_JOB_TYPE},
        {"name": "@operation", "value": DATA_MANAGEMENT_OPERATION_BACKUP},
        {"name": "@cutoff_at", "value": cutoff_iso},
    ]
    jobs = list(cosmos_data_management_jobs_container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
        max_item_count=safe_limit * 2,
    ))
    candidates = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        if job.get("operation") != DATA_MANAGEMENT_OPERATION_BACKUP:
            continue
        if _safe_text(job.get("id")) == _safe_text(protected_backup_id):
            continue
        if job.get("status") not in DATA_MANAGEMENT_TERMINAL_STATUSES:
            continue
        completed_or_created_at = _parse_iso_datetime(
            job.get("completed_at") or job.get("created_at")
        )
        if not completed_or_created_at or completed_or_created_at >= cutoff_at:
            continue
        candidates.append(job)
        if len(candidates) >= safe_limit:
            break
    return candidates


def _record_backup_retention_cleanup_run(settings, current_time):
    updated_settings = copy.deepcopy(settings or get_data_management_settings())
    updated_settings["backup_retention_cleanup_last_run_at"] = current_time.isoformat()
    updated_settings["last_settings_update_at"] = _now_iso()
    return cosmos_settings_container.upsert_item(
        normalize_data_management_settings(existing_settings=updated_settings)
    )


def cleanup_expired_data_management_backups(
    settings=None,
    current_time=None,
    limit=DATA_MANAGEMENT_BACKUP_RETENTION_CLEANUP_LIMIT,
    requested_by="system",
    requested_by_email="system",
    manual_execution=False,
):
    cleanup_settings = normalize_data_management_settings(
        existing_settings=settings or get_data_management_settings()
    )
    now = current_time if isinstance(current_time, datetime) else _now_utc()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    cutoff_at = calculate_data_management_backup_retention_cutoff(
        cleanup_settings,
        current_time=now,
    )
    protected_backup_id = (
        _get_latest_successful_full_backup_id()
        if cleanup_settings.get("retention_keep_latest_full") else
        ""
    )
    candidates = _get_backup_retention_candidates(
        cutoff_at,
        protected_backup_id=protected_backup_id,
        limit=limit,
    )
    result = {
        "success": True,
        "manual_execution": bool(manual_execution),
        "cutoff_at": cutoff_at.isoformat(),
        "retention_days": cleanup_settings.get("retention_days"),
        "retention_value": cleanup_settings.get("retention_value"),
        "retention_unit": cleanup_settings.get("retention_unit"),
        "protected_latest_full_backup_id": protected_backup_id,
        "candidate_count": len(candidates),
        "deleted_count": 0,
        "deleted_backups": [],
        "errors": [],
    }
    for job in candidates:
        try:
            deletion = _delete_data_management_backup_job(
                job,
                cleanup_settings,
                requested_by=requested_by,
                requested_by_email=requested_by_email,
                reason="retention",
            )
            result["deleted_backups"].append(deletion)
            result["deleted_count"] += 1
        except Exception as exc:
            error = {
                "job_id": _safe_text(job.get("id")),
                "error": "Backup deletion failed for this item.",
            }
            result["errors"].append(error)
            log_event(
                "[DATA_MANAGEMENT] Backup retention cleanup failed for one backup.",
                error,
                level=logging.WARNING,
            )

    result["success"] = not result["errors"]
    _record_backup_retention_cleanup_run(cleanup_settings, now)
    log_event(
        "[DATA_MANAGEMENT] Backup retention cleanup completed.",
        {
            "success": result["success"],
            "manual_execution": result["manual_execution"],
            "cutoff_at": result["cutoff_at"],
            "candidate_count": result["candidate_count"],
            "deleted_count": result["deleted_count"],
            "error_count": len(result["errors"]),
        },
        level=logging.INFO if result["success"] else logging.WARNING,
    )
    return result


def _get_migration_catalog_definition(target_type):
    normalized_target_type = _safe_text(target_type)
    definitions = {
        "users": {
            "container": getattr(app_config, "cosmos_user_settings_container", None),
            "document_container": getattr(app_config, "cosmos_user_documents_container", None),
            "document_scope_field": "user_id",
            "search_fields": ("email", "display_name", "id"),
            "label_fields": ("display_name", "email", "id"),
            "description_fields": ("email",),
            "empty_description": "No email recorded",
        },
        "groups": {
            "container": getattr(app_config, "cosmos_groups_container", None),
            "document_container": getattr(app_config, "cosmos_group_documents_container", None),
            "document_scope_field": "group_id",
            "search_fields": ("name", "description", "id"),
            "label_fields": ("name", "id"),
            "description_fields": ("description",),
            "empty_description": "No description recorded",
        },
        "public_workspaces": {
            "container": getattr(app_config, "cosmos_public_workspaces_container", None),
            "document_container": getattr(app_config, "cosmos_public_documents_container", None),
            "document_scope_field": "public_workspace_id",
            "search_fields": ("name", "description", "id"),
            "label_fields": ("name", "id"),
            "description_fields": ("description",),
            "empty_description": "No description recorded",
        },
    }
    definition = definitions.get(normalized_target_type)
    if not definition:
        raise DataManagementSettingsValidationError("Unsupported migration catalog type.")
    if definition.get("container") is None:
        raise DataManagementSettingsValidationError(
            f"Migration catalog '{normalized_target_type}' is not initialized."
        )
    return normalized_target_type, definition


def _build_migration_catalog_search_clause(search_fields, search_text):
    normalized_search = _safe_text(search_text).lower()[:200]
    if not normalized_search:
        return "", []
    clauses = [
        f"CONTAINS(c.{field_name}, @catalog_search, true)"
        for field_name in search_fields
    ]
    return f"({' OR '.join(clauses)})", [
        {"name": "@catalog_search", "value": normalized_search},
    ]


def _encode_migration_catalog_cursor(target_type, search_text, last_id):
    payload = {
        "v": DATA_MANAGEMENT_MIGRATION_CATALOG_CURSOR_VERSION,
        "type": target_type,
        "search": _safe_text(search_text).lower()[:200],
        "last_id": _safe_text(last_id),
    }
    encoded = base64.urlsafe_b64encode(json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")).decode("ascii")
    return encoded.rstrip("=")


def _decode_migration_catalog_cursor(cursor, target_type, search_text):
    normalized_cursor = _safe_text(cursor)
    if not normalized_cursor:
        return ""
    if len(normalized_cursor) > 4096:
        raise DataManagementSettingsValidationError("Migration catalog continuation is invalid.")
    try:
        padding = "=" * (-len(normalized_cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(
            f"{normalized_cursor}{padding}".encode("ascii")
        ).decode("utf-8"))
    except (
        binascii.Error,
        json.JSONDecodeError,
        TypeError,
        UnicodeDecodeError,
        ValueError,
    ) as exc:
        raise DataManagementSettingsValidationError(
            "Migration catalog continuation is invalid."
        ) from exc
    expected_search = _safe_text(search_text).lower()[:200]
    if (
        not isinstance(payload, dict) or
        payload.get("v") != DATA_MANAGEMENT_MIGRATION_CATALOG_CURSOR_VERSION or
        payload.get("type") != target_type or
        payload.get("search") != expected_search or
        not _safe_text(payload.get("last_id"))
    ):
        raise DataManagementSettingsValidationError(
            "Migration catalog continuation does not match the current search."
        )
    return _safe_text(payload.get("last_id"))


def _query_migration_catalog_count(container, search_fields, search_text):
    search_clause, parameters = _build_migration_catalog_search_clause(
        search_fields,
        search_text,
    )
    query = "SELECT VALUE COUNT(1) FROM c"
    if search_clause:
        query = f"{query} WHERE {search_clause}"
    results = list(container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
    ))
    return results[0] if results and isinstance(results[0], int) else 0


def _query_migration_catalog_page(
    container,
    search_fields,
    search_text,
    after_id,
    page_size,
):
    search_clause, parameters = _build_migration_catalog_search_clause(
        search_fields,
        search_text,
    )
    conditions = []
    if search_clause:
        conditions.append(search_clause)
    if after_id:
        conditions.append("c.id > @catalog_after_id")
        parameters.append({"name": "@catalog_after_id", "value": after_id})
    query = "SELECT * FROM c"
    if conditions:
        query = f"{query} WHERE {' AND '.join(conditions)}"
    query = f"{query} ORDER BY c.id"
    results = []
    for item in container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
    ):
        results.append(_strip_cosmos_system_fields(item))
        if len(results) > page_size:
            break
    return results


def _count_documents_for_scope(container, field_name, scope_id):
    query = f"SELECT VALUE COUNT(1) FROM c WHERE c.{field_name} = @scope_id"
    parameters = [{"name": "@scope_id", "value": scope_id}]
    results = list(container.query_items(query=query, parameters=parameters, enable_cross_partition_query=True))
    return results[0] if results and isinstance(results[0], int) else 0


def get_data_management_migration_catalog(
    target_type,
    search_text="",
    limit=DATA_MANAGEMENT_MIGRATION_CATALOG_LIMIT,
    continuation_token="",
):
    normalized_target_type, definition = _get_migration_catalog_definition(
        target_type
    )
    normalized_search = _safe_text(search_text).lower()[:200]
    safe_limit = _safe_int(
        limit,
        default=DATA_MANAGEMENT_MIGRATION_CATALOG_LIMIT,
        minimum=1,
        maximum=DATA_MANAGEMENT_MIGRATION_CATALOG_MAX_LIMIT,
    )
    after_id = _decode_migration_catalog_cursor(
        continuation_token,
        normalized_target_type,
        normalized_search,
    )
    total_count = _query_migration_catalog_count(
        definition["container"],
        definition["search_fields"],
        normalized_search,
    )
    page = _query_migration_catalog_page(
        definition["container"],
        definition["search_fields"],
        normalized_search,
        after_id,
        safe_limit,
    )
    has_more = len(page) > safe_limit
    page = page[:safe_limit]
    items = []
    for item in page:
        item_id = _safe_text(item.get("id"))
        if not item_id:
            continue
        label = next(
            (
                _safe_text(item.get(field_name))
                for field_name in definition["label_fields"]
                if _safe_text(item.get(field_name))
            ),
            item_id,
        )
        description = next(
            (
                _safe_text(item.get(field_name))
                for field_name in definition["description_fields"]
                if _safe_text(item.get(field_name))
            ),
            definition["empty_description"],
        )
        items.append({
            "id": item_id,
            "label": label,
            "description": description,
            "document_count": _count_documents_for_scope(
                definition["document_container"],
                definition["document_scope_field"],
                item_id,
            ),
        })
    next_continuation_token = ""
    if has_more and page:
        next_continuation_token = _encode_migration_catalog_cursor(
            normalized_target_type,
            normalized_search,
            page[-1].get("id"),
        )
    return {
        "type": normalized_target_type,
        "items": items,
        "total_count": total_count,
        "page_size": safe_limit,
        "has_more": has_more,
        "continuation_token": next_continuation_token,
    }


def _dedupe_limited_strings(values, limit=500):
    ordered_values = []
    seen = set()
    if not isinstance(values, list):
        return ordered_values
    for value in values:
        normalized = _safe_text(value)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        ordered_values.append(normalized)
        if len(ordered_values) >= limit:
            break
    return ordered_values


def normalize_data_management_migration_plan(
    options,
    require_mirror_confirmation=True,
):
    raw_plan = options.get("migration_plan") if isinstance(options, dict) else {}
    if not isinstance(raw_plan, dict):
        raw_plan = {}
    migration_mode = _safe_text(
        raw_plan.get("migration_mode"),
        DATA_MANAGEMENT_MIGRATION_MODE_NEW_ONLY,
    ).lower()
    if migration_mode not in DATA_MANAGEMENT_MIGRATION_MODES:
        raise DataManagementSettingsValidationError(
            "Migration mode must be new_only, delta_upsert, or mirror_with_deletions."
        )
    baseline_job_id = _safe_text(raw_plan.get("baseline_job_id"))
    if baseline_job_id:
        try:
            baseline_job_id = str(uuid.UUID(baseline_job_id))
        except (AttributeError, TypeError, ValueError) as exc:
            raise DataManagementSettingsValidationError(
                "Migration baseline job ID must be a valid GUID."
            ) from exc
    mirror_confirmation = _safe_text(raw_plan.get("mirror_confirmation"))
    mirror_deletions_confirmed = (
        migration_mode == DATA_MANAGEMENT_MIGRATION_MODE_MIRROR and
        mirror_confirmation == DATA_MANAGEMENT_MIRROR_CONFIRMATION
    )
    if (
        migration_mode == DATA_MANAGEMENT_MIGRATION_MODE_MIRROR and
        require_mirror_confirmation and
        not mirror_deletions_confirmed
    ):
        raise DataManagementSettingsValidationError(
            f"Mirror migration requires the exact confirmation phrase: {DATA_MANAGEMENT_MIRROR_CONFIRMATION}"
        )
    plan = {
        "users": _normalize_migration_selection(raw_plan.get("users")),
        "groups": _normalize_migration_selection(raw_plan.get("groups")),
        "public_workspaces": _normalize_migration_selection(raw_plan.get("public_workspaces")),
        "include_ai_search": raw_plan.get("include_ai_search") is not False,
        "include_source_blobs": bool(raw_plan.get("include_source_blobs")),
        "target_ai_search_writes_frozen": (
            raw_plan.get("target_ai_search_writes_frozen") is True
        ),
        "migration_mode": migration_mode,
        "baseline_job_id": baseline_job_id,
        "mirror_deletions_confirmed": mirror_deletions_confirmed,
    }
    for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPES:
        if plan[target_type].get("mode") == "none":
            plan[target_type]["include_documents"] = False
    return plan


def _resolve_plan_scope_ids(target_type, plan_entry):
    if plan_entry.get("mode") != "selected":
        return []
    return _dedupe_limited_strings(
        plan_entry.get("ids"),
        limit=DATA_MANAGEMENT_MIGRATION_MAX_SELECTED_IDS,
    )


def _count_migration_scope_documents(target_type, plan_entry):
    if not plan_entry.get("include_documents"):
        return 0
    document_definitions = {
        "users": (
            getattr(app_config, "cosmos_user_documents_container", None),
            "user_id",
        ),
        "groups": (
            getattr(app_config, "cosmos_group_documents_container", None),
            "group_id",
        ),
        "public_workspaces": (
            getattr(app_config, "cosmos_public_documents_container", None),
            "public_workspace_id",
        ),
    }
    document_container, document_scope_field = document_definitions.get(
        target_type,
        (None, ""),
    )
    if document_container is None:
        return 0
    if plan_entry.get("mode") == "all":
        results = list(document_container.query_items(
            query="SELECT VALUE COUNT(1) FROM c",
            enable_cross_partition_query=True,
        ))
        return results[0] if results and isinstance(results[0], int) else 0
    return sum(
        _count_documents_for_scope(
            document_container,
            document_scope_field,
            scope_id,
        )
        for scope_id in _resolve_plan_scope_ids(target_type, plan_entry)
    )


def summarize_data_management_migration_plan(
    options,
    require_mirror_confirmation=True,
):
    plan = normalize_data_management_migration_plan(
        options or {},
        require_mirror_confirmation=require_mirror_confirmation,
    )
    summary = {}
    for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPES:
        plan_entry = plan[target_type]
        ids = _resolve_plan_scope_ids(target_type, plan_entry)
        if plan_entry.get("mode") == "all":
            _, definition = _get_migration_catalog_definition(target_type)
            count = _query_migration_catalog_count(
                definition["container"],
                definition["search_fields"],
                "",
            )
        else:
            count = len(ids)
        summary[target_type] = {
            "mode": plan_entry.get("mode"),
            "count": count,
            "document_count": _count_migration_scope_documents(
                target_type,
                plan_entry,
            ),
            "include_documents": bool(plan_entry.get("include_documents")),
            "ids": ids[:50],
            "ids_truncated": len(ids) > 50,
        }
    summary["include_ai_search"] = bool(plan.get("include_ai_search"))
    summary["include_source_blobs"] = bool(plan.get("include_source_blobs"))
    summary["target_ai_search_writes_frozen"] = bool(
        plan.get("target_ai_search_writes_frozen")
    )
    summary["migration_mode"] = plan.get("migration_mode")
    summary["baseline_job_id"] = plan.get("baseline_job_id")
    summary["mirror_deletions_confirmed"] = bool(plan.get("mirror_deletions_confirmed"))
    return summary


def _migration_review_fingerprint(settings, migration_plan):
    settings_fields = (
        "target_cosmos_authentication_type",
        "target_cosmos_endpoint",
        "target_cosmos_database_name",
        "target_cosmos_key",
        "target_cosmos_subscription_id",
        "target_cosmos_resource_group",
        "target_ai_search_authentication_type",
        "target_ai_search_endpoint",
        "target_ai_search_key",
        "target_enhanced_citations_storage_authentication_type",
        "target_enhanced_citations_storage_blob_endpoint",
        "target_enhanced_citations_storage_connection_string",
        "migration_max_parallel_operations",
        "migration_retry_count",
        "migration_skip_recent_within_hours",
        "migration_temporary_destination_ru_enabled",
        "migration_temporary_destination_ru",
    )
    fingerprint_plan = copy.deepcopy(migration_plan)
    fingerprint_plan.pop("mirror_deletions_confirmed", None)
    fingerprint_payload = {
        "migration_plan": fingerprint_plan,
        "settings": {
            field_name: settings.get(field_name)
            for field_name in settings_fields
        },
    }
    return hashlib.sha256(json.dumps(
        fingerprint_payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")).hexdigest()


def get_data_management_migration_review_fingerprint(
    settings=None,
    migration_plan=None,
):
    """Return the execution fingerprint for current settings and plan."""
    normalized_settings = _normalize_data_management_settings_from_payload(
        settings
    )
    normalized_plan = normalize_data_management_migration_plan(
        {
            "migration_plan": (
                migration_plan
                if isinstance(migration_plan, dict)
                else {}
            ),
        },
        require_mirror_confirmation=False,
    )
    return _migration_review_fingerprint(
        normalized_settings,
        normalized_plan,
    )


def _migration_review_admin_hash(admin_user_id):
    normalized_user_id = _safe_text(admin_user_id)
    if not normalized_user_id or normalized_user_id == "unknown":
        raise DataManagementSettingsValidationError(
            "An authenticated administrator is required for migration review."
        )
    return hashlib.sha256(normalized_user_id.encode("utf-8")).hexdigest()


def create_data_management_migration_review_authorization(
    admin_user_id,
    review_fingerprint,
):
    """Persist one short-lived, admin-bound authorization for a ready review."""
    normalized_fingerprint = _safe_text(review_fingerprint)
    if not normalized_fingerprint:
        raise DataManagementSettingsValidationError(
            "Migration review fingerprint is required."
        )
    now = _now_utc()
    authorization_id = str(uuid.uuid4())
    authorization = {
        "id": authorization_id,
        "type": DATA_MANAGEMENT_MIGRATION_REVIEW_TYPE,
        "status": "ready",
        "admin_hash": _migration_review_admin_hash(admin_user_id),
        "review_fingerprint": normalized_fingerprint,
        "created_at": now.isoformat(),
        "expires_at": (
            now + timedelta(
                seconds=DATA_MANAGEMENT_MIGRATION_REVIEW_TTL_SECONDS
            )
        ).isoformat(),
    }
    created = cosmos_data_management_jobs_container.create_item(
        body=authorization
    )
    return {
        "authorization_token": created.get("id", authorization_id),
        "authorization_expires_at": created.get(
            "expires_at",
            authorization["expires_at"],
        ),
    }


def _read_data_management_migration_review_authorization(
    authorization_token,
    admin_user_id,
    review_fingerprint,
    allow_expired=False,
):
    normalized_token = _safe_text(authorization_token)
    normalized_fingerprint = _safe_text(review_fingerprint)
    if not normalized_token or not normalized_fingerprint:
        raise DataManagementSettingsValidationError(
            "A current migration review authorization is required."
        )
    try:
        authorization = cosmos_data_management_jobs_container.read_item(
            item=normalized_token,
            partition_key=normalized_token,
        )
    except (
        CosmosResourceNotFoundError,
        KeyError,
        ResourceNotFoundError,
    ) as exc:
        raise DataManagementSettingsValidationError(
            "Migration review authorization is invalid or expired."
        ) from exc
    expires_at = _parse_iso_datetime(authorization.get("expires_at"))
    if (
        authorization.get("type") != DATA_MANAGEMENT_MIGRATION_REVIEW_TYPE or
        (
            not allow_expired and
            (not expires_at or expires_at <= _now_utc())
        ) or
        not hmac.compare_digest(
            _safe_text(authorization.get("admin_hash")),
            _migration_review_admin_hash(admin_user_id),
        ) or
        not hmac.compare_digest(
            _safe_text(authorization.get("review_fingerprint")),
            normalized_fingerprint,
        )
    ):
        raise DataManagementSettingsValidationError(
            "Migration review authorization is invalid or expired."
        )
    return authorization


def reserve_data_management_migration_review_authorization(
    authorization_token,
    admin_user_id,
    review_fingerprint,
):
    """Reserve one ready authorization before durable job creation."""
    authorization = _read_data_management_migration_review_authorization(
        authorization_token,
        admin_user_id,
        review_fingerprint,
    )
    if authorization.get("status") != "ready":
        raise DataManagementSettingsValidationError(
            "Migration review authorization is already reserved or used."
        )
    reservation_token = uuid.uuid4().hex
    job_id = str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"simplechat-migration-review:{authorization['id']}",
    ))
    replacement = copy.deepcopy(authorization)
    replacement.update({
        "status": "reserved",
        "reservation_token": reservation_token,
        "reserved_at": _now_iso(),
        "job_id": job_id,
    })
    try:
        cosmos_data_management_jobs_container.replace_item(
            item=authorization["id"],
            body=replacement,
            etag=authorization.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        if getattr(exc, "status_code", None) in {409, 412}:
            raise DataManagementSettingsValidationError(
                "Migration review authorization was already reserved or used."
            ) from exc
        raise
    return {
        "authorization_token": authorization["id"],
        "reservation_token": reservation_token,
        "job_id": job_id,
    }


def release_data_management_migration_review_reservation(
    authorization_token,
    reservation_token,
):
    """Release an exact reservation when durable job creation fails."""
    normalized_token = _safe_text(authorization_token)
    normalized_reservation = _safe_text(reservation_token)
    if not normalized_token or not normalized_reservation:
        return False
    try:
        authorization = cosmos_data_management_jobs_container.read_item(
            item=normalized_token,
            partition_key=normalized_token,
        )
    except (
        CosmosResourceNotFoundError,
        KeyError,
        ResourceNotFoundError,
    ):
        return False
    if (
        authorization.get("status") != "reserved" or
        not hmac.compare_digest(
            _safe_text(authorization.get("reservation_token")),
            normalized_reservation,
        )
    ):
        return False
    replacement = copy.deepcopy(authorization)
    replacement.update({
        "status": "ready",
        "reservation_released_at": _now_iso(),
    })
    replacement.pop("reservation_token", None)
    replacement.pop("reserved_at", None)
    replacement.pop("job_id", None)
    try:
        cosmos_data_management_jobs_container.replace_item(
            item=normalized_token,
            body=replacement,
            etag=authorization.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        if getattr(exc, "status_code", None) in {409, 412}:
            return False
        log_event(
            "[DATA_MANAGEMENT] Failed to release migration review reservation.",
            {
                "authorization_id": normalized_token,
                "error_type": type(exc).__name__,
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return False
    return True


def consume_data_management_migration_review_authorization(
    authorization_token,
    admin_user_id,
    review_fingerprint,
    reservation_token,
    job_id,
):
    """Consume an exact reservation before the reviewed job starts work."""
    authorization = _read_data_management_migration_review_authorization(
        authorization_token,
        admin_user_id,
        review_fingerprint,
        allow_expired=True,
    )
    normalized_reservation = _safe_text(reservation_token)
    normalized_job_id = _safe_text(job_id)
    if (
        authorization.get("status") == "consumed" and
        hmac.compare_digest(
            _safe_text(authorization.get("consumed_job_id")),
            normalized_job_id,
        )
    ):
        return True
    if (
        authorization.get("status") != "reserved" or
        not normalized_reservation or
        not normalized_job_id or
        not hmac.compare_digest(
            _safe_text(authorization.get("reservation_token")),
            normalized_reservation,
        ) or
        not hmac.compare_digest(
            _safe_text(authorization.get("job_id")),
            normalized_job_id,
        )
    ):
        raise DataManagementSettingsValidationError(
            "Migration review reservation is invalid or already used."
        )
    replacement = copy.deepcopy(authorization)
    replacement.update({
        "status": "consumed",
        "consumed_at": _now_iso(),
        "consumed_job_id": normalized_job_id,
    })
    replacement.pop("reservation_token", None)
    try:
        cosmos_data_management_jobs_container.replace_item(
            item=authorization["id"],
            body=replacement,
            etag=authorization.get("_etag"),
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        if getattr(exc, "status_code", None) in {409, 412}:
            raise DataManagementSettingsValidationError(
                "Migration review reservation changed before execution."
            ) from exc
        raise
    return True


def _migration_review_check(
    check_id,
    label,
    workflow_step,
    callback,
    success_summary,
):
    try:
        details = callback()
    except DataManagementSettingsValidationError as exc:
        return {
            "id": check_id,
            "label": label,
            "workflow_step": workflow_step,
            "status": "block",
            "summary": str(exc),
            "details": None,
        }
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Migration review check failed.",
            {
                "check_id": check_id,
                "error_type": type(exc).__name__,
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return {
            "id": check_id,
            "label": label,
            "workflow_step": workflow_step,
            "status": "block",
            "summary": f"{label} could not be verified.",
            "details": None,
        }
    return {
        "id": check_id,
        "label": label,
        "workflow_step": workflow_step,
        "status": "pass",
        "summary": success_summary,
        "details": details,
    }


def review_data_management_migration(settings=None, migration_plan=None):
    """Build a sanitized, server-owned pre-execution migration review."""
    normalized_settings = _normalize_data_management_settings_from_payload(settings)
    normalized_plan = normalize_data_management_migration_plan(
        {
            "migration_plan": (
                migration_plan
                if isinstance(migration_plan, dict)
                else {}
            ),
        },
        require_mirror_confirmation=False,
    )
    summary = summarize_data_management_migration_plan({
        "migration_plan": normalized_plan,
    }, require_mirror_confirmation=False)
    selected_total = sum(
        summary[target_type]["count"]
        for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPES
    )
    if selected_total == 0:
        raise DataManagementSettingsValidationError(
            "Choose at least one user, group, or public workspace before review."
        )

    checks = []
    checks.append({
        "id": "scope",
        "label": "Migration scope",
        "workflow_step": "scope",
        "status": "pass",
        "summary": f"{selected_total} principal scopes are included.",
        "details": {
            target_type: {
                "mode": summary[target_type]["mode"],
                "count": summary[target_type]["count"],
                "document_count": summary[target_type]["document_count"],
                "include_documents": summary[target_type]["include_documents"],
            }
            for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPES
        },
    })
    checks.append(_migration_review_check(
        "cosmos_access",
        "Cosmos source and destination access",
        "target",
        lambda: _preflight_target_cosmos_migration_access(
            normalized_settings,
            normalized_plan,
        ),
        "Source reads, destination writes, and partition keys are ready.",
    ))

    checks.append(_migration_review_check(
        "groups_being_archived",
        "Groups being archived",
        "scope",
        _groups_being_archived_guard(normalized_settings, _migration_group_ids(normalized_plan)),
        "No selected group is being archived at the destination.",
    ))

    def inspect_destination_coordination():
        target_database = _get_target_cosmos_database(normalized_settings)
        gate_container = _get_target_data_management_search_write_gate_container(
            target_database
        )
        return {
            "migration_coordinator": (
                inspect_data_management_target_migration_coordinator(
                    gate_container
                )
            ),
            "search_write_gate": inspect_data_management_search_write_gate(
                gate_container
            ),
        }

    coordination_check = _migration_review_check(
        "destination_coordination",
        "Destination migration coordination",
        "review",
        inspect_destination_coordination,
        "No active destination migration lock blocks this plan.",
    )
    coordination_details = coordination_check.get("details") or {}
    if (
        coordination_check["status"] == "pass" and
        (
            not (coordination_details.get("migration_coordinator") or {}).get(
                "available",
                True,
            ) or
            not (coordination_details.get("search_write_gate") or {}).get(
                "available",
                True,
            )
        )
    ):
        coordination_check.update({
            "status": "block",
            "summary": "Another migration currently owns the destination coordination boundary.",
        })
    checks.append(coordination_check)

    if normalized_plan.get("include_ai_search"):
        checks.append(_migration_review_check(
            "ai_search_access",
            "AI Search readiness",
            "target",
            lambda: _preflight_target_ai_search_migration_access(
                normalized_settings,
                normalized_plan,
            ),
            "Selected source indexes and destination Search writes are ready.",
        ))
    else:
        checks.append({
            "id": "ai_search_access",
            "label": "AI Search readiness",
            "workflow_step": "options",
            "status": "warning",
            "summary": "AI Search documents are excluded from this migration.",
            "details": None,
        })

    if normalized_plan.get("include_source_blobs"):
        checks.append(_migration_review_check(
            "source_blob_access",
            "Enhanced Citation source blob readiness",
            "target",
            lambda: _preflight_target_blob_migration_access(
                normalized_settings,
                normalized_plan,
            ),
            "Selected source and destination Blob containers are ready.",
        ))
    else:
        checks.append({
            "id": "source_blob_access",
            "label": "Enhanced Citation source blob readiness",
            "workflow_step": "options",
            "status": "warning",
            "summary": "Enhanced Citation source blobs are excluded from this migration.",
            "details": None,
        })

    if normalized_settings.get("migration_temporary_destination_ru_enabled"):
        checks.append(_migration_review_check(
            "destination_capacity",
            "Destination capacity policy",
            "options",
            lambda: _inspect_target_cosmos_migration_capacity(
                normalized_settings,
                normalized_plan,
            ),
            "Temporary destination capacity can be inspected with the configured policy.",
        ))
    else:
        checks.append({
            "id": "destination_capacity",
            "label": "Destination capacity policy",
            "workflow_step": "options",
            "status": "pass",
            "summary": "Migration will use the destination's current Cosmos capacity.",
            "details": {
                "temporary_capacity_enabled": False,
            },
        })

    preview_check = _migration_review_check(
        "destination_inventory",
        "Destination inventory and collisions",
        "review",
        lambda: preview_data_management_migration_plan(
            normalized_settings,
            {"migration_plan": normalized_plan},
            resolved_migration_plan=normalized_plan,
        ),
        "Destination inventory completed without detected collisions.",
    )
    preview = preview_check.get("details")
    estimated_outcomes = (
        preview.get("estimated_outcomes")
        if isinstance(preview, dict)
        else {}
    ) or {}
    if (
        preview_check["status"] == "pass" and
        _safe_int(estimated_outcomes.get("conflict_count"), default=0) > 0
    ):
        preview_check.update({
            "status": "block",
            "summary": "Destination collisions must be resolved before execution.",
        })
    elif (
        preview_check["status"] == "pass" and
        _safe_int(estimated_outcomes.get("delete_count"), default=0) > 0
    ):
        preview_check.update({
            "status": "warning",
            "summary": "The reviewed mirror plan includes destination deletions.",
        })
    checks.append(preview_check)

    blockers = sum(check["status"] == "block" for check in checks)
    warnings = sum(check["status"] == "warning" for check in checks)
    return {
        "reviewed_at": _now_iso(),
        "review_fingerprint": _migration_review_fingerprint(
            normalized_settings,
            normalized_plan,
        ),
        "ready": blockers == 0,
        "blocker_count": blockers,
        "warning_count": warnings,
        "summary": summary,
        "preview": preview,
        "checks": checks,
        "execution": {
            "migration_mode": normalized_plan.get("migration_mode"),
            "max_parallel_operations": normalized_settings.get(
                "migration_max_parallel_operations"
            ),
            "retry_count": normalized_settings.get("migration_retry_count"),
            "skip_recent_within_hours": normalized_settings.get(
                "migration_skip_recent_within_hours"
            ),
            "temporary_destination_ru_enabled": normalized_settings.get(
                "migration_temporary_destination_ru_enabled"
            ),
            "temporary_destination_ru": normalized_settings.get(
                "migration_temporary_destination_ru"
            ),
        },
    }


def _count_preview_source_cosmos_records(migration_plan, source_cutoff_at):
    source_cutoff = _parse_iso_datetime(source_cutoff_at)
    source_cutoff_epoch = int(source_cutoff.timestamp()) if source_cutoff else None
    record_count = 0
    for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPE_ORDER:
        selection = migration_plan.get(target_type) or {}
        if selection.get("mode") == "none":
            continue
        for container_definition in data_management_migration_cosmos_containers(target_type):
            if container_definition.get("documents") and not selection.get("include_documents"):
                continue
            record_count += sum(
                1
                for _item in _iter_selected_cosmos_records(
                    container_definition,
                    selection,
                    source_cutoff_epoch=source_cutoff_epoch,
                ) or []
            )
    return record_count


def preview_data_management_migration_plan(
    settings,
    options,
    resolved_migration_plan=None,
    source_cutoff_at=None,
    migration_id=None,
    heartbeat_callback=None,
):
    """Build a read-only server-owned inventory preview for one migration plan."""
    if isinstance(resolved_migration_plan, dict):
        migration_plan = copy.deepcopy(resolved_migration_plan)
    else:
        migration_plan = normalize_data_management_migration_plan(options or {})
        preview_job = {"id": str(uuid.uuid4())}
        migration_plan = _resolve_data_management_migration_baseline(
            preview_job,
            settings,
            migration_plan,
        )
    source_cutoff_at = _safe_text(source_cutoff_at) or _now_iso()
    preview_migration_id = _safe_text(migration_id) or str(uuid.uuid4())
    migration_state = {"source_cutoff_at": source_cutoff_at}
    provenance_context = create_migration_provenance_context(
        migration_id=preview_migration_id,
        migrated_at_utc=source_cutoff_at,
    )
    provenance_context.update({
        "migration_mode": migration_plan.get("migration_mode"),
        "baseline_job_id": migration_plan.get("baseline_job_id"),
        "baseline_source_cutoff_at": migration_plan.get("baseline_source_cutoff_at"),
    })
    try:
        target_database = _get_existing_target_cosmos_database(settings)
        cosmos_report = _reconcile_cosmos_migration(
            target_database,
            migration_plan,
            migration_state,
            provenance_context,
            apply_deletions=False,
            heartbeat_callback=heartbeat_callback,
        )
    except (CosmosResourceNotFoundError, ResourceNotFoundError):
        source_record_count = _count_preview_source_cosmos_records(
            migration_plan,
            source_cutoff_at,
        )
        cosmos_report = {
            "service": "cosmos",
            "create_count": source_record_count,
            "update_count": 0,
            "unchanged_count": 0,
            "delete_candidate_count": 0,
            "conflict_count": 0,
            "missing_count": 0,
            "warning": "Destination Cosmos database does not exist; selected source records are new.",
        }
    search_report = _reconcile_ai_search_migration(
        settings,
        migration_plan,
        apply_deletions=False,
        heartbeat_callback=heartbeat_callback,
    )
    blob_report = _reconcile_blob_migration(
        settings,
        migration_plan,
        apply_deletions=False,
        heartbeat_callback=heartbeat_callback,
    )
    service_reports = [cosmos_report, search_report, blob_report]
    estimated_outcomes = {
        "create_count": sum(_safe_int(report.get("create_count"), default=0) for report in service_reports),
        "update_count": sum(_safe_int(report.get("update_count"), default=0) for report in service_reports),
        "unchanged_count": sum(_safe_int(report.get("unchanged_count"), default=0) for report in service_reports),
        "delete_count": sum(_safe_int(report.get("delete_candidate_count"), default=0) for report in service_reports),
        "not_applicable_count": sum(_safe_int(report.get("not_applicable_count"), default=0) for report in service_reports),
        "missing_count": sum(
            _safe_int(report.get("source_missing_count"), default=0)
            for report in service_reports
        ),
        "conflict_count": sum(_safe_int(report.get("conflict_count"), default=0) for report in service_reports),
        "failed_count": 0,
    }
    normalized_preview_plan = copy.deepcopy(migration_plan)
    normalized_preview_plan.pop("mirror_confirmation", None)
    return {
        "captured_at": source_cutoff_at,
        "migration_mode": migration_plan.get("migration_mode"),
        "baseline_job_id": migration_plan.get("baseline_job_id"),
        "baseline_source_cutoff_at": migration_plan.get("baseline_source_cutoff_at"),
        "plan_fingerprint": hashlib.sha256(json.dumps(
            normalized_preview_plan,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")).hexdigest(),
        "estimated_outcomes": estimated_outcomes,
        "services": service_reports,
    }


def _try_claim_data_management_job(job_id, settings=None):
    try:
        job = _read_job(job_id)
    except CosmosResourceNotFoundError:
        return None

    status = _safe_text(job.get("status"))
    if status in DATA_MANAGEMENT_TERMINAL_STATUSES:
        return None
    if status == DATA_MANAGEMENT_STATUS_RUNNING and not _is_stale_job(job):
        return None
    if job.get("operation") == DATA_MANAGEMENT_OPERATION_MIGRATION:
        try:
            if _has_active_migration_destination_lock(job):
                return None
        except DataManagementMigrationLeaseLostError as exc:
            log_event(
                "[DATA_MANAGEMENT] Migration retry claim deferred because its coordinator lock could not be verified.",
                {"job_id": job_id, "error": str(exc)},
                level=logging.WARNING,
            )
            return None
    if job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP:
        try:
            if _has_active_backup_source_lock(job):
                _defer_data_management_backup_job(
                    job,
                    "Backup claim deferred because another full or partial backup owns this source.",
                )
                return None
        except DataManagementBackupLeaseLostError as exc:
            log_event(
                "[DATA_MANAGEMENT] Backup claim deferred because its source lock could not be verified.",
                {"job_id": job_id, "error": str(exc)},
                level=logging.WARNING,
            )
            return None

    lease_seconds = _safe_int(
        (settings or {}).get("data_management_job_lease_seconds"),
        default=DATA_MANAGEMENT_DEFAULT_LEASE_SECONDS,
        minimum=60,
        maximum=7200,
    )
    now = _now_utc()
    job.update({
        "status": DATA_MANAGEMENT_STATUS_RUNNING,
        "started_at": job.get("started_at") or now.isoformat(),
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_holder_id": _job_lease_holder_id(),
        "lease_expires_at": (now + timedelta(seconds=lease_seconds)).isoformat(),
        "lease_generation": _safe_int(job.get("lease_generation"), default=0, minimum=0) + 1,
        "last_message": "Data management job claimed by a worker",
    })
    if job.get("operation") == DATA_MANAGEMENT_OPERATION_MIGRATION:
        job["migration_attempt_id"] = str(uuid.uuid4())
    elif job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP:
        job["backup_attempt_id"] = str(uuid.uuid4())
    elif job.get("operation") == DATA_MANAGEMENT_OPERATION_RESTORE:
        job["restore_attempt_id"] = str(uuid.uuid4())
    try:
        claimed_job = _replace_job(job)
        if claimed_job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP:
            try:
                _acquire_backup_source_lock(claimed_job, settings or {})
                _save_data_management_job(claimed_job)
            except DataManagementBackupOverlapError:
                _defer_data_management_backup_job(
                    claimed_job,
                    "Backup claim deferred because another full or partial backup acquired this source.",
                )
                return None
            except Exception:
                _release_backup_source_lock(claimed_job)
                raise
        _record_data_management_job_event(
            claimed_job.get("id"),
            "claimed",
            claimed_job,
            status=DATA_MANAGEMENT_STATUS_RUNNING,
            message="Data management job claimed by a worker",
            details={"lease_expires_at": claimed_job.get("lease_expires_at")},
        )
        return claimed_job
    except Exception as exc:
        status_code = getattr(exc, "status_code", None)
        if status_code not in (409, 412):
            log_event(
                "[DATA_MANAGEMENT] Job claim failed.",
                {"job_id": job_id, "status_code": status_code, "error": str(exc)},
                level=logging.WARNING,
            )
        return None


def _safe_job_item_id_part(value):
    normalized = _safe_text(value, "event")
    safe_value = "".join(character if character.isalnum() or character in {"-", "_"} else "-" for character in normalized)
    return (safe_value.strip("-") or "event")[:80]


def _sanitize_migration_manifest_entry(entry):
    allowed_fields = {
        "service",
        "resource_name",
        "target_type",
        "source_identity",
        "destination_identity",
        "item_ref",
        "status",
        "attempt",
        "bytes",
        "source_version",
        "source_hash",
        "error",
        "recorded_at",
    }
    sanitized = {
        field_name: _sanitize_activity_value((entry or {}).get(field_name))
        for field_name in allowed_fields
        if (entry or {}).get(field_name) is not None
    }
    sanitized["error"] = _safe_text(sanitized.get("error"))[:500]
    sanitized["recorded_at"] = _safe_text(sanitized.get("recorded_at")) or _now_iso()
    return sanitized


def _hash_migration_manifest_identity(*identity_parts):
    encoded = json.dumps(
        [str(part) for part in identity_parts],
        ensure_ascii=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _build_migration_manifest_item_ref(
    job_id,
    service="",
    resource_name="",
    target_type="",
    document_id="",
    partition_key=None,
    container_name="",
    blob_name="",
    index_name="",
):
    return str(uuid.uuid4())


def resolve_data_management_migration_manifest_item(job_id, item_ref):
    safe_job_id = _safe_text(job_id)
    safe_item_ref = _safe_text(item_ref)
    if not safe_job_id or not safe_item_ref:
        raise DataManagementSettingsValidationError("Migration manifest item reference is required.")
    job = get_data_management_job(safe_job_id)
    if not job or job.get("operation") != DATA_MANAGEMENT_OPERATION_MIGRATION:
        raise DataManagementSettingsValidationError("Data Management migration job was not found.")
    query = (
        "SELECT * FROM c WHERE c.job_id = @job_id AND c.type = @type "
        "ORDER BY c.created_at ASC"
    )
    parameters = [
        {"name": "@job_id", "value": safe_job_id},
        {"name": "@type", "value": DATA_MANAGEMENT_MIGRATION_MANIFEST_BATCH_TYPE},
    ]
    batches = cosmos_data_management_job_items_container.query_items(
        query=query,
        parameters=parameters,
        partition_key=safe_job_id,
        max_item_count=100,
    )
    for batch in batches:
        for locator in batch.get("private_locators") or []:
            if _safe_text(locator.get("item_ref")) != safe_item_ref:
                continue
            return {
                "service": _safe_text(locator.get("service")),
                "resource_name": _safe_text(locator.get("resource_name")),
                "target_type": _safe_text(locator.get("target_type")),
                "document_id": _safe_text(locator.get("document_id")),
                "partition_key": locator.get("partition_key"),
                "container_name": _safe_text(locator.get("container_name")),
                "blob_name": _safe_text(locator.get("blob_name")),
                "index_name": _safe_text(locator.get("index_name")),
            }
    raise DataManagementSettingsValidationError(
        "Migration manifest item reference was not found."
    )


def _write_migration_manifest_batch(job_id, resource_name, entries):
    normalized_entries = []
    private_locators = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        locator = entry.get("_locator") if isinstance(entry.get("_locator"), dict) else None
        item_ref = _safe_text(entry.get("item_ref"))
        if locator and not item_ref:
            item_ref = _build_migration_manifest_item_ref(job_id, **locator)
        public_entry = dict(entry)
        public_entry.pop("_locator", None)
        if item_ref:
            public_entry["item_ref"] = item_ref
        normalized_entries.append(_sanitize_migration_manifest_entry(public_entry))
        if locator and item_ref:
            private_locators.append({
                "item_ref": item_ref,
                "service": _safe_text(locator.get("service")),
                "resource_name": _safe_text(locator.get("resource_name")),
                "target_type": _safe_text(locator.get("target_type")),
                "document_id": _safe_text(locator.get("document_id")),
                "partition_key": copy.deepcopy(locator.get("partition_key")),
                "container_name": _safe_text(locator.get("container_name")),
                "blob_name": _safe_text(locator.get("blob_name")),
                "index_name": _safe_text(locator.get("index_name")),
            })
    if not normalized_entries:
        return None
    create_item = getattr(cosmos_data_management_job_items_container, "create_item", None)
    if not callable(create_item):
        raise RuntimeError("Migration manifest storage is not available.")
    now = _now_iso()
    body = {
        "id": (
            f"{_safe_job_item_id_part(job_id)}:manifest:"
            f"{_safe_job_item_id_part(resource_name)}:{uuid.uuid4().hex}"
        ),
        "job_id": _safe_text(job_id),
        "type": DATA_MANAGEMENT_MIGRATION_MANIFEST_BATCH_TYPE,
        "resource_name": _safe_text(resource_name),
        "created_at": now,
        "updated_at": now,
        "entry_count": len(normalized_entries),
        "entries": normalized_entries,
        "private_locators": private_locators,
    }
    return create_item(body=body)


def _create_migration_manifest_writer(job_id, resource_name):
    buffer = []

    def append(entry):
        buffer.append(entry)
        if len(buffer) >= DATA_MANAGEMENT_MIGRATION_MANIFEST_BATCH_SIZE:
            flush()

    def flush():
        if not buffer:
            return
        pending_entries = list(buffer)
        _write_migration_manifest_batch(job_id, resource_name, pending_entries)
        del buffer[:len(pending_entries)]

    return append, flush


def iter_data_management_migration_manifest_entries(job_id, statuses=None):
    safe_job_id = _safe_text(job_id)
    if not safe_job_id:
        return
    normalized_statuses = {
        _safe_text(status).lower()
        for status in (statuses or [])
        if _safe_text(status)
    }
    query = (
        "SELECT * FROM c WHERE c.job_id = @job_id AND c.type = @type "
        "ORDER BY c.created_at ASC"
    )
    parameters = [
        {"name": "@job_id", "value": safe_job_id},
        {"name": "@type", "value": DATA_MANAGEMENT_MIGRATION_MANIFEST_BATCH_TYPE},
    ]
    batches = cosmos_data_management_job_items_container.query_items(
        query=query,
        parameters=parameters,
        partition_key=safe_job_id,
        max_item_count=100,
    )
    for batch in batches:
        for entry in batch.get("entries") or []:
            sanitized = _sanitize_migration_manifest_entry(entry)
            if normalized_statuses and _safe_text(sanitized.get("status")).lower() not in normalized_statuses:
                continue
            yield sanitized


def export_data_management_migration_manifest(job_id, statuses=None):
    job = get_data_management_job(job_id)
    if not job or job.get("operation") != DATA_MANAGEMENT_OPERATION_MIGRATION:
        raise DataManagementSettingsValidationError("Data Management migration job was not found.")
    entries = list(iter_data_management_migration_manifest_entries(job_id, statuses=statuses))
    lines = [
        json.dumps(entry, ensure_ascii=True, separators=(",", ":"), default=str)
        for entry in entries
    ]
    return {
        "content": "\n".join(lines) + ("\n" if lines else ""),
        "entry_count": len(entries),
        "statuses": sorted({
            _safe_text(status).lower()
            for status in (statuses or [])
            if _safe_text(status)
        }),
    }


def _sanitize_mirror_deletion_candidate(candidate):
    allowed_fields = {
        "service",
        "target_type",
        "container_name",
        "document_id",
        "partition_key",
        "target_etag",
        "index_name",
        "blob_name",
    }
    return {
        field_name: copy.deepcopy((candidate or {}).get(field_name))
        for field_name in allowed_fields
        if (candidate or {}).get(field_name) is not None
    }


def _write_mirror_deletion_candidate_batch(job_id, plan_id, candidates):
    normalized_candidates = [
        _sanitize_mirror_deletion_candidate(candidate)
        for candidate in (candidates or [])
        if isinstance(candidate, dict)
    ]
    if not normalized_candidates:
        return None
    now = _now_iso()
    return cosmos_data_management_job_items_container.create_item(body={
        "id": (
            f"{_safe_job_item_id_part(job_id)}:mirror-plan:"
            f"{_safe_job_item_id_part(plan_id)}:{uuid.uuid4().hex}"
        ),
        "job_id": _safe_text(job_id),
        "type": DATA_MANAGEMENT_MIRROR_DELETION_BATCH_TYPE,
        "plan_id": _safe_text(plan_id),
        "created_at": now,
        "updated_at": now,
        "candidate_count": len(normalized_candidates),
        "candidates": normalized_candidates,
    })


def _create_mirror_deletion_candidate_writer(job_id, plan_id):
    buffer = []

    def append(candidate):
        buffer.append(candidate)
        if len(buffer) >= DATA_MANAGEMENT_MIGRATION_MANIFEST_BATCH_SIZE:
            flush()

    def flush():
        if not buffer:
            return
        pending_candidates = list(buffer)
        _write_mirror_deletion_candidate_batch(job_id, plan_id, pending_candidates)
        del buffer[:len(pending_candidates)]

    return append, flush


def _iter_mirror_deletion_candidates(job_id, plan_id):
    query = (
        "SELECT * FROM c WHERE c.job_id = @job_id AND c.type = @type "
        "AND c.plan_id = @plan_id ORDER BY c.created_at ASC"
    )
    parameters = [
        {"name": "@job_id", "value": _safe_text(job_id)},
        {"name": "@type", "value": DATA_MANAGEMENT_MIRROR_DELETION_BATCH_TYPE},
        {"name": "@plan_id", "value": _safe_text(plan_id)},
    ]
    batches = cosmos_data_management_job_items_container.query_items(
        query=query,
        parameters=parameters,
        partition_key=_safe_text(job_id),
        max_item_count=100,
    )
    for batch in batches:
        for candidate in batch.get("candidates") or []:
            yield _sanitize_mirror_deletion_candidate(candidate)


def create_data_management_job_item(job_id, step_name, status=DATA_MANAGEMENT_STATUS_QUEUED, message=None, details=None):
    now = _now_iso()
    safe_job_id = _safe_job_item_id_part(job_id)
    safe_step_name = _safe_job_item_id_part(step_name)
    safe_timestamp = _safe_job_item_id_part(now.replace(":", "").replace(".", ""))
    item = {
        "id": f"{safe_job_id}:{safe_timestamp}:{safe_step_name}:{uuid.uuid4().hex[:8]}",
        "job_id": job_id,
        "type": DATA_MANAGEMENT_JOB_ITEM_TYPE,
        "step_name": step_name,
        "status": status,
        "message": _sanitize_data_management_job_item_text(message),
        "created_at": now,
        "updated_at": now,
        "details": _sanitize_data_management_job_item_details(details),
    }
    return cosmos_data_management_job_items_container.create_item(item)


def _record_data_management_job_event(job_id, step_name, job, status=DATA_MANAGEMENT_STATUS_QUEUED, message=None, details=None):
    safe_message = _sanitize_data_management_job_item_text(message)
    safe_details = _sanitize_data_management_job_item_details(details)
    try:
        create_data_management_job_item(
            job_id,
            step_name,
            status=status,
            message=safe_message,
            details=safe_details,
        )
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Failed to write job timeline event.",
            {"job_id": job_id, "step_name": step_name, "status": status, "error": str(exc)},
            level=logging.WARNING,
        )

    _log_data_management_activity(
        job,
        f"data_management_job_{_safe_job_item_id_part(step_name).replace('-', '_')}",
        status,
        safe_message,
        details=safe_details,
    )


def _defer_data_management_backup_job(job, message):
    """Return a lock-contended backup to the queue without recording a failure."""
    if not isinstance(job, dict):
        return None
    now = _now_iso()
    job.update({
        "status": DATA_MANAGEMENT_STATUS_QUEUED,
        "updated_at": now,
        "last_heartbeat_at": now,
        "last_message": _safe_text(message),
        "lease_holder_id": None,
        "lease_expires_at": None,
        "backup_source_lock": None,
        "deferred_due_to_active_backup": True,
        "deferred_at": now,
    })
    saved_job = _save_data_management_job(job)
    _record_data_management_job_event(
        saved_job.get("id"),
        "backup-deferred",
        saved_job,
        status=DATA_MANAGEMENT_STATUS_QUEUED,
        message=saved_job.get("last_message"),
        details={"scheduled": bool(saved_job.get("scheduled"))},
    )
    return saved_job


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _strip_cosmos_system_fields(document):
    if not isinstance(document, dict):
        return document
    return {
        key: value
        for key, value in document.items()
        if not key.startswith("_")
    }


def _format_cosmos_editor_label(container_name):
    return _safe_text(container_name).replace("_", " ").title()


def _cosmos_editor_partition_key_field(partition_key_path):
    normalized_path = _safe_text(partition_key_path)
    if not normalized_path.startswith("/"):
        raise DataManagementCosmosEditorError("Cosmos editor container metadata has an invalid partition key path.")
    path_parts = [part for part in normalized_path.strip("/").split("/") if part]
    if not path_parts:
        raise DataManagementCosmosEditorError("Cosmos editor container metadata has an invalid partition key path.")
    return path_parts[-1]


def _get_document_path_value(document, path):
    if not isinstance(document, dict):
        return None
    path_parts = [part for part in _safe_text(path).strip("/").split("/") if part]
    current_value = document
    for path_part in path_parts:
        if not isinstance(current_value, dict) or path_part not in current_value:
            return None
        current_value = current_value.get(path_part)
    return current_value


def _build_cosmos_editor_container_metadata():
    containers = []
    seen_container_names = set()
    for logical_name, container_attr, container_name_attr, partition_key_path, category in DATA_MANAGEMENT_COSMOS_EDITOR_CONTAINER_DEFINITIONS:
        container_name = _safe_text(getattr(app_config, container_name_attr, logical_name))
        if not container_name or container_name in seen_container_names or not hasattr(app_config, container_attr):
            continue
        seen_container_names.add(container_name)
        containers.append({
            "id": container_name,
            "name": container_name,
            "logical_name": logical_name,
            "display_name": _format_cosmos_editor_label(container_name),
            "category": category,
            "container_attr": container_attr,
            "container_name_attr": container_name_attr,
            "partition_key_path": partition_key_path,
            "partition_key_field": _cosmos_editor_partition_key_field(partition_key_path),
            "max_page_size": DATA_MANAGEMENT_COSMOS_EDITOR_MAX_PAGE_SIZE,
            "empty_query_limit": DATA_MANAGEMENT_COSMOS_EDITOR_EMPTY_QUERY_LIMIT,
            "editable": True,
        })
    return sorted(containers, key=lambda container: (container["category"], container["display_name"]))


def get_data_management_cosmos_editor_containers():
    return [
        {
            "id": container["id"],
            "name": container["name"],
            "display_name": container["display_name"],
            "category": container["category"],
            "partition_key_path": container["partition_key_path"],
            "partition_key_field": container["partition_key_field"],
            "max_page_size": container["max_page_size"],
            "empty_query_limit": container["empty_query_limit"],
            "editable": container["editable"],
        }
        for container in _build_cosmos_editor_container_metadata()
    ]


def _get_cosmos_editor_container_metadata(container_name):
    safe_container_name = _safe_text(container_name)
    if not safe_container_name:
        raise DataManagementCosmosEditorError("Choose a Cosmos DB container.")
    for container in _build_cosmos_editor_container_metadata():
        if safe_container_name in {container["id"], container["name"], container["logical_name"]}:
            return container
    raise DataManagementCosmosEditorError("The selected Cosmos DB container is not available for Data Management editing.")


def _get_cosmos_editor_container(container_name):
    metadata = _get_cosmos_editor_container_metadata(container_name)
    return metadata, getattr(app_config, metadata["container_attr"])


def _hash_cosmos_editor_query(query_text):
    if not query_text:
        return ""
    return hashlib.sha256(query_text.encode("utf-8")).hexdigest()


def _normalize_cosmos_editor_query(query_text):
    query = _safe_text(query_text)
    if not query:
        return DATA_MANAGEMENT_COSMOS_EDITOR_EMPTY_QUERY, True
    if len(query) > DATA_MANAGEMENT_COSMOS_EDITOR_MAX_QUERY_LENGTH:
        raise DataManagementCosmosEditorError("Cosmos query text is too long.")
    if ";" in query:
        raise DataManagementCosmosEditorError("Run one SELECT query at a time without semicolons.")
    if not re.match(r"^\s*SELECT\b", query, re.IGNORECASE):
        raise DataManagementCosmosEditorError("Cosmos editor queries must start with SELECT.")
    return query, False


def log_data_management_cosmos_editor_activity(admin_user_id, admin_email, action, status, message, details=None):
    now = _now_iso()
    safe_action = _safe_text(action)
    safe_admin_user_id = _safe_text(admin_user_id, "unknown") or "unknown"
    activity_record = {
        "id": str(uuid.uuid4()),
        "user_id": safe_admin_user_id,
        "activity_type": "data_management",
        "timestamp": now,
        "created_at": now,
        "action": safe_action,
        "description": _safe_text(message) or safe_action,
        "workspace_type": "admin",
        "workspace_context": {
            "action": safe_action,
            "tool": "cosmos_json_editor",
        },
        "additional_context": {
            "tool": "cosmos_json_editor",
            "status": _safe_text(status),
            "details": _sanitize_activity_value(details if isinstance(details, dict) else {}),
        },
        "admin": {
            "user_id": safe_admin_user_id,
            "email": _safe_text(admin_email, "unknown") or "unknown",
        },
    }

    try:
        app_config.cosmos_activity_logs_container.create_item(body=activity_record)
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Failed to write Cosmos editor activity record.",
            {"action": safe_action, "status": status, "error": str(exc)},
            level=logging.WARNING,
        )


def _summarize_cosmos_editor_item(item, container_metadata):
    if not isinstance(item, dict):
        preview_text = _safe_text(item)
        return {
            "id": None,
            "partition_key": None,
            "etag": None,
            "timestamp": None,
            "selectable": False,
            "preview": preview_text[:200],
        }

    document_id = item.get("id")
    partition_key_value = _get_document_path_value(item, container_metadata["partition_key_path"])
    preview_fields = []
    for field_name in ("name", "display_name", "title", "type", "user_id", "group_id", "public_workspace_id", "created_at", "updated_at"):
        field_value = item.get(field_name)
        if field_value is not None:
            preview_fields.append(f"{field_name}: {_safe_text(field_value)[:80]}")
        if len(preview_fields) >= 3:
            break

    return {
        "id": _safe_text(document_id) if document_id is not None else None,
        "partition_key": partition_key_value,
        "etag": item.get("_etag"),
        "timestamp": item.get("_ts"),
        "selectable": document_id is not None and partition_key_value is not None,
        "preview": "; ".join(preview_fields) if preview_fields else _safe_text(document_id)[:200],
    }


def query_data_management_cosmos_editor_documents(container_name, query_text=None, page_size=None, continuation_token=None, admin_user_id=None, admin_email=None):
    container_metadata, container = _get_cosmos_editor_container(container_name)
    query, is_empty_query = _normalize_cosmos_editor_query(query_text)
    safe_page_size = _safe_int(
        page_size,
        default=DATA_MANAGEMENT_COSMOS_EDITOR_MAX_PAGE_SIZE,
        minimum=1,
        maximum=DATA_MANAGEMENT_COSMOS_EDITOR_MAX_PAGE_SIZE,
    )
    safe_continuation_token = None if is_empty_query else _safe_text(continuation_token) or None
    started_at = time.perf_counter()

    query_iterable = container.query_items(
        query=query,
        enable_cross_partition_query=True,
        max_item_count=safe_page_size,
    )
    if hasattr(query_iterable, "by_page"):
        page_iterator = query_iterable.by_page(continuation_token=safe_continuation_token)
        try:
            page_items = list(next(page_iterator))
        except StopIteration:
            page_items = []
        next_continuation_token = None if is_empty_query else getattr(page_iterator, "continuation_token", None)
    else:
        page_items = list(query_iterable)[:safe_page_size]
        next_continuation_token = None

    duration_ms = int((time.perf_counter() - started_at) * 1000)
    items = [
        _summarize_cosmos_editor_item(item, container_metadata)
        for item in page_items
    ]
    result = {
        "container": get_data_management_cosmos_editor_container_public_metadata(container_metadata),
        "query": {
            "mode": "empty" if is_empty_query else "custom",
            "page_size": safe_page_size,
            "query_hash": _hash_cosmos_editor_query(query if not is_empty_query else ""),
            "empty_query_limit_applied": is_empty_query,
        },
        "items": items,
        "count": len(items),
        "continuation_token": next_continuation_token,
        "has_more": bool(next_continuation_token),
        "duration_ms": duration_ms,
    }
    log_data_management_cosmos_editor_activity(
        admin_user_id,
        admin_email,
        "cosmos_editor_query_executed",
        "success",
        "Executed a Cosmos DB editor query.",
        {
            "container": container_metadata["name"],
            "query_mode": result["query"]["mode"],
            "page_size": safe_page_size,
            "returned_count": len(items),
            "has_more": bool(next_continuation_token),
            "duration_ms": duration_ms,
            "query_hash": result["query"]["query_hash"],
        },
    )
    return result


def get_data_management_cosmos_editor_container_public_metadata(container_metadata):
    return {
        "id": container_metadata["id"],
        "name": container_metadata["name"],
        "display_name": container_metadata["display_name"],
        "category": container_metadata["category"],
        "partition_key_path": container_metadata["partition_key_path"],
        "partition_key_field": container_metadata["partition_key_field"],
        "max_page_size": container_metadata["max_page_size"],
        "empty_query_limit": container_metadata["empty_query_limit"],
        "editable": container_metadata["editable"],
    }


def get_data_management_cosmos_editor_document(container_name, document_id, partition_key_value, admin_user_id=None, admin_email=None):
    container_metadata, container = _get_cosmos_editor_container(container_name)
    safe_document_id = _safe_text(document_id)
    if not safe_document_id:
        raise DataManagementCosmosEditorError("Choose a Cosmos DB document.")
    if partition_key_value is None:
        raise DataManagementCosmosEditorError("The selected document is missing its partition key value.")

    document = container.read_item(item=safe_document_id, partition_key=partition_key_value)
    current_partition_key_value = _get_document_path_value(document, container_metadata["partition_key_path"])
    result = {
        "container": get_data_management_cosmos_editor_container_public_metadata(container_metadata),
        "document": document,
        "id": safe_document_id,
        "partition_key": current_partition_key_value,
        "etag": document.get("_etag") if isinstance(document, dict) else None,
    }
    log_data_management_cosmos_editor_activity(
        admin_user_id,
        admin_email,
        "cosmos_editor_document_opened",
        "success",
        "Opened a Cosmos DB document in the editor.",
        {
            "container": container_metadata["name"],
            "document_id": safe_document_id,
            "partition_key_path": container_metadata["partition_key_path"],
        },
    )
    return result


def _summarize_cosmos_editor_changes(original_document, updated_document):
    if not isinstance(original_document, dict) or not isinstance(updated_document, dict):
        return {"changed_paths": [], "changed_count": 0, "added_count": 0, "removed_count": 0, "updated_count": 0}

    changed_paths = []
    added_count = 0
    removed_count = 0
    updated_count = 0

    def compare_values(original_value, updated_value, path):
        nonlocal added_count, removed_count, updated_count
        if isinstance(original_value, dict) and isinstance(updated_value, dict):
            all_keys = sorted(set(original_value.keys()) | set(updated_value.keys()))
            for key in all_keys:
                if key.startswith("_"):
                    continue
                child_path = f"{path}.{key}" if path else key
                if key not in original_value:
                    added_count += 1
                    changed_paths.append(child_path)
                    continue
                if key not in updated_value:
                    removed_count += 1
                    changed_paths.append(child_path)
                    continue
                compare_values(original_value.get(key), updated_value.get(key), child_path)
            return
        if original_value != updated_value:
            updated_count += 1
            changed_paths.append(path)

    compare_values(original_document, updated_document, "")
    return {
        "changed_paths": changed_paths[:50],
        "changed_count": len(changed_paths),
        "added_count": added_count,
        "removed_count": removed_count,
        "updated_count": updated_count,
        "truncated": len(changed_paths) > 50,
    }


def _validate_cosmos_editor_save_confirmation(confirmation_accepted, confirmation_phrase):
    if confirmation_accepted is not True:
        raise DataManagementCosmosEditorError("Confirm that you understand this Cosmos DB edit can damage system data.")
    if _safe_text(confirmation_phrase) != DATA_MANAGEMENT_COSMOS_EDITOR_CONFIRMATION_PHRASE:
        raise DataManagementCosmosEditorError("Type the required confirmation phrase before saving this Cosmos DB document.")


def save_data_management_cosmos_editor_document(container_name, document_id, partition_key_value, etag, document, confirmation_accepted=False, confirmation_phrase="", admin_user_id=None, admin_email=None):
    container_metadata, container = _get_cosmos_editor_container(container_name)
    safe_document_id = _safe_text(document_id)
    safe_etag = _safe_text(etag)
    if not safe_document_id:
        raise DataManagementCosmosEditorError("Choose a Cosmos DB document before saving.")
    if partition_key_value is None:
        raise DataManagementCosmosEditorError("The selected document is missing its partition key value.")
    if not safe_etag:
        raise DataManagementCosmosEditorError("The selected document is missing its ETag. Refresh the document before saving.")
    if not isinstance(document, dict):
        raise DataManagementCosmosEditorError("Cosmos DB document JSON must be an object.")

    _validate_cosmos_editor_save_confirmation(confirmation_accepted, confirmation_phrase)

    if _safe_text(document.get("id")) != safe_document_id:
        raise DataManagementCosmosEditorError("Document id cannot be changed in the Cosmos DB editor.")
    updated_partition_key_value = _get_document_path_value(document, container_metadata["partition_key_path"])
    if updated_partition_key_value != partition_key_value:
        raise DataManagementCosmosEditorError("Document partition key value cannot be changed in the Cosmos DB editor.")

    original_document = container.read_item(item=safe_document_id, partition_key=partition_key_value)
    try:
        validate_m365_admin_record_edit(original_document, document)
    except ValueError as error:
        log_event(
            "[DATA_MANAGEMENT] Rejected a Microsoft 365 authority or retired-action edit.",
            {"document_id": safe_document_id}, level=logging.WARNING,
        )
        raise DataManagementCosmosEditorError(
            "Microsoft 365 consent cannot be edited here, and retired Graph actions cannot be created or restored."
        ) from error
    change_summary = _summarize_cosmos_editor_changes(original_document, document)
    clean_document = _strip_cosmos_system_fields(copy.deepcopy(document))
    if change_summary["changed_count"]:
        # The administrator, not the previous author, made this edit to what a workflow runs.
        clean_document = attribute_raw_authored_record_edit(
            container_metadata["logical_name"], clean_document, admin_user_id,
            datetime.now(timezone.utc),
        )
    replace_target = safe_document_id
    if isinstance(original_document, dict) and original_document.get("_self"):
        replace_target = original_document
    saved_document = container.replace_item(
        item=replace_target,
        body=clean_document,
        etag=safe_etag,
        match_condition=MatchConditions.IfNotModified,
    )

    result = {
        "container": get_data_management_cosmos_editor_container_public_metadata(container_metadata),
        "document": saved_document,
        "id": safe_document_id,
        "partition_key": _get_document_path_value(saved_document, container_metadata["partition_key_path"]),
        "etag": saved_document.get("_etag") if isinstance(saved_document, dict) else None,
        "change_summary": change_summary,
    }
    log_data_management_cosmos_editor_activity(
        admin_user_id,
        admin_email,
        "cosmos_editor_document_saved",
        "success",
        "Saved a Cosmos DB document from the Data Management editor.",
        {
            "container": container_metadata["name"],
            "document_id": safe_document_id,
            "partition_key_path": container_metadata["partition_key_path"],
            "changed_count": change_summary["changed_count"],
            "added_count": change_summary["added_count"],
            "removed_count": change_summary["removed_count"],
            "updated_count": change_summary["updated_count"],
            "changed_paths": change_summary["changed_paths"],
            "changed_paths_truncated": change_summary["truncated"],
        },
    )
    return result


def _save_data_management_job(job):
    body = _strip_cosmos_system_fields(job)
    job_etag = job.get("_etag") if isinstance(job, dict) else None
    if job_etag and hasattr(cosmos_data_management_jobs_container, "replace_item"):
        try:
            saved = cosmos_data_management_jobs_container.replace_item(
                item=job.get("id"),
                body=body,
                etag=job_etag,
                match_condition=MatchConditions.IfNotModified,
            )
        except Exception as exc:
            if getattr(exc, "status_code", None) in {409, 412}:
                if job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP:
                    raise DataManagementBackupLeaseLostError(
                        "Backup job state was changed by another worker."
                    ) from exc
                if job.get("operation") == DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE:
                    raise DataManagementArchiveLeaseLostError(
                        "Archive job state was changed by another worker."
                    ) from exc
                raise DataManagementMigrationLeaseLostError(
                    "Migration job state was changed by another worker."
                ) from exc
            raise
    else:
        saved = cosmos_data_management_jobs_container.upsert_item(body)
    job.clear()
    job.update(saved)
    return job


def _set_job_progress(
    job,
    message,
    completed_steps,
    total_steps,
    current_step=None,
    status=DATA_MANAGEMENT_STATUS_RUNNING,
    step_status=None,
    allow_cancel_requested=False,
):
    total_steps = max(1, total_steps)
    _assert_data_management_job_lease(
        job,
        allow_cancel_requested=allow_cancel_requested,
    )
    completed_steps = max(0, min(completed_steps, total_steps))
    percent_complete = int((completed_steps / total_steps) * 100)
    now = _now_iso()
    job.update({
        "status": status,
        "updated_at": now,
        "last_heartbeat_at": now,
        "last_progress_at": now,
        "last_message": message,
        "progress": {
            "total_steps": total_steps,
            "completed_steps": completed_steps,
            "current_step": current_step,
            "percent_complete": percent_complete,
        },
    })
    saved_job = _save_data_management_job(job)
    _record_data_management_job_event(
        saved_job.get("id"),
        current_step or "progress",
        saved_job,
        # A finished step stays "completed" even while the job itself keeps running.
        status=step_status or status,
        message=message,
        details={"progress": saved_job.get("progress") if isinstance(saved_job.get("progress"), dict) else {}},
    )
    return saved_job


def _complete_job_step(job, message, completed_steps, total_steps, current_step, **kwargs):
    """Advance job progress and stamp the finished step as completed."""
    return _set_job_progress(
        job,
        message,
        completed_steps,
        total_steps,
        current_step=current_step,
        step_status=DATA_MANAGEMENT_STATUS_COMPLETED,
        **kwargs,
    )


def _get_backup_fernet(settings, key_reference=None):
    if not settings.get("encryption_enabled"):
        return None
    resolved_reference = _safe_text(key_reference or settings.get("encryption_key_reference"))
    if not resolved_reference:
        raise ValueError("Backup encryption is enabled but no backup encryption key has been configured.")

    try:
        if str(resolved_reference).lower().startswith("https://"):
            from functions_keyvault import retrieve_secret_from_key_vault_by_reference

            key_value = retrieve_secret_from_key_vault_by_reference(resolved_reference)
        else:
            from functions_keyvault import retrieve_secret_from_key_vault_by_full_name

            key_value = retrieve_secret_from_key_vault_by_full_name(resolved_reference)
    except Exception as exc:
        log_event(
            "[DATA_MANAGEMENT] Backup encryption key retrieval failed.",
            {"error": str(exc)},
            level=logging.ERROR,
        )
        raise ValueError("Backup encryption key could not be retrieved.") from exc

    try:
        return Fernet(key_value.encode("utf-8"))
    except Exception as exc:
        raise ValueError("Backup encryption key is not a valid 256-bit Fernet key.") from exc


def _encrypted_blob_name(blob_name, fernet):
    if not fernet:
        return blob_name
    return f"{blob_name}.fernet"


def _upload_json_artifact(
    container_client,
    blob_name,
    payload,
    fernet=None,
    backup_job=None,
    backup_settings=None,
    heartbeat_message="",
):
    data = json.dumps(payload, default=_json_default, ensure_ascii=False, indent=2).encode("utf-8")
    content_type = "application/json"
    final_blob_name = _encrypted_blob_name(blob_name, fernet)
    if fernet:
        data = fernet.encrypt(data)
        content_type = "application/octet-stream"
    def upload():
        container_client.upload_blob(
            name=final_blob_name,
            data=data,
            overwrite=True,
            content_settings=ContentSettings(content_type=content_type),
        )

    if isinstance(backup_job, dict):
        _run_backup_transfer_with_heartbeat(
            backup_job,
            backup_settings or {},
            heartbeat_message or "Uploading backup JSON artifact",
            upload,
        )
    else:
        upload()
    return {
        "path": final_blob_name,
        "bytes": len(data),
        "encrypted": bool(fernet),
    }


def _write_jsonl_artifact(
    container_client,
    blob_name,
    records,
    fernet=None,
    backup_job=None,
    backup_settings=None,
    heartbeat_message="",
):
    temp_path = None
    item_count = 0
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", delete=False) as temp_file:
            temp_path = temp_file.name
            last_heartbeat_at = time.monotonic()
            for record in records:
                line = json.dumps(record, default=_json_default, ensure_ascii=False, separators=(",", ":"))
                if fernet:
                    line = fernet.encrypt(line.encode("utf-8")).decode("utf-8")
                temp_file.write(line)
                temp_file.write("\n")
                item_count += 1
                if (
                    isinstance(backup_job, dict) and
                    time.monotonic() - last_heartbeat_at >=
                    DATA_MANAGEMENT_BACKUP_HEARTBEAT_INTERVAL_SECONDS
                ):
                    _persist_backup_heartbeat(
                        backup_job,
                        backup_settings or {},
                        heartbeat_message or "Staging backup JSONL artifact",
                    )
                    last_heartbeat_at = time.monotonic()

        final_blob_name = _encrypted_blob_name(blob_name, fernet)
        content_type = "application/octet-stream" if fernet else "application/x-jsonlines"
        def upload():
            with open(temp_path, "rb") as upload_file:
                container_client.upload_blob(
                    name=final_blob_name,
                    data=upload_file,
                    overwrite=True,
                    content_settings=ContentSettings(content_type=content_type),
                )

        if isinstance(backup_job, dict):
            _run_backup_transfer_with_heartbeat(
                backup_job,
                backup_settings or {},
                heartbeat_message or "Uploading backup artifact",
                upload,
            )
        else:
            upload()
        return {
            "path": final_blob_name,
            "item_count": item_count,
            "bytes": os.path.getsize(temp_path),
            "encrypted": bool(fernet),
        }
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)


def _get_backup_container_client(settings):
    blob_service_client = build_backup_storage_client(settings)
    container_client = blob_service_client.get_container_client(settings.get("backup_storage_container_name"))
    if not container_client.exists():
        container_client.create_container()
    return container_client


def _get_backup_base_prefix(settings, job):
    started_at = _parse_iso_datetime(job.get("started_at")) or _now_utc()
    backup_type = job.get("backup_type") or "manual"
    safe_job_id = str(job.get("id") or uuid.uuid4()).replace("/", "-")
    backup_plan = job.get("backup_plan") if isinstance(job.get("backup_plan"), dict) else {}
    prefix = _safe_text(
        backup_plan.get("backup_storage_path_prefix") or settings.get("backup_storage_path_prefix"),
        "simplechat-backups",
    ).strip("/")
    return f"{prefix}/{backup_type}/{started_at.strftime('%Y/%m/%d/%H%M%S')}-{safe_job_id}"


def _get_partial_since_epoch(settings, job):
    if job.get("backup_type") != DATA_MANAGEMENT_BACKUP_PARTIAL:
        return None
    since_datetime = _parse_iso_datetime(settings.get("last_partial_backup_completed_at"))
    if not since_datetime:
        since_datetime = _parse_iso_datetime(settings.get("last_full_backup_completed_at"))
    if not since_datetime:
        return None
    return int(since_datetime.timestamp())


def _iter_cosmos_container_items(container, since_epoch=None):
    if since_epoch:
        query = "SELECT * FROM c WHERE c._ts >= @since_epoch"
        parameters = [{"name": "@since_epoch", "value": since_epoch}]
    else:
        query = "SELECT * FROM c"
        parameters = []
    for item in container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
    ):
        if is_live_m365_authorization(item):
            log_event("[AUTH] Live Microsoft 365 authority excluded from backup.", debug_only=True)
            continue
        yield strip_m365_runtime_references(_strip_cosmos_system_fields(item), log_event=log_event)


def _export_cosmos_artifacts(container_client, base_prefix, settings, job, fernet=None):
    artifacts = []
    since_epoch = _get_partial_since_epoch(settings, job)
    for artifact in data_management_cosmos_artifacts():
        container = getattr(app_config, artifact["container_attr"], None)
        if not container:
            artifacts.append({
                "name": artifact["name"],
                "type": "cosmos_container",
                "status": "skipped",
                "warning": "Container client was not initialized.",
            })
            continue

        blob_name = f"{base_prefix}/cosmos/{artifact['name']}.jsonl"
        upload = _write_jsonl_artifact(
            container_client,
            blob_name,
            _iter_cosmos_container_items(container, since_epoch=since_epoch),
            fernet=fernet,
        )
        upload.update({
            "name": artifact["name"],
            "type": "cosmos_container",
            "category": artifact["category"],
            "container_name": getattr(app_config, artifact["container_name_attr"], artifact["name"]),
            "partition_key_path": artifact["partition_key_path"],
            "partial_since_epoch": since_epoch,
        })
        artifacts.append(upload)
    return artifacts


def _get_search_schema(schema_file):
    schema_path = os.path.join(os.path.dirname(__file__), "static", "json", schema_file)
    with open(schema_path, "r", encoding="utf-8") as schema_handle:
        return json.load(schema_handle)


def _get_source_blob_service_client():
    source_client = CLIENTS.get("storage_account_office_docs_client")
    if source_client:
        return source_client

    from functions_settings import get_settings

    app_settings = get_settings()
    auth_type = app_settings.get("office_docs_authentication_type")
    if auth_type == "key":
        connection_string = app_settings.get("office_docs_storage_account_url")
        if connection_string:
            return BlobServiceClient.from_connection_string(connection_string)
    if auth_type == "managed_identity":
        blob_endpoint = app_settings.get("office_docs_storage_account_blob_endpoint")
        if blob_endpoint:
            return BlobServiceClient(account_url=blob_endpoint, credential=DefaultAzureCredential())
    return None


def _source_blob_container_names():
    return [
        app_config.storage_account_user_documents_container_name,
        app_config.storage_account_group_documents_container_name,
        app_config.storage_account_public_documents_container_name,
        app_config.storage_account_personal_chat_container_name,
        app_config.storage_account_group_chat_container_name,
        getattr(app_config, "storage_account_content_screening_container_name", "content-screening"),
    ]


def _screening_scan_probe(references):
    """The probe of screening's own container; built only while screening is active."""
    return (
        "cosmos_content_screening_container",
        f"(c.kind = @scan_kind AND (NOT IS_DEFINED(c.state) OR NOT IS_STRING(c.state) OR c.state != @deleted_state)) OR {references}",
        [{"name": "@scan_kind", "value": "scan"}, {"name": "@deleted_state", "value": "deleted"}],
    )


def _can_skip_unused_screening_container(job, source_container_name, source_read_count, error):
    """Only an absent, provably unused screening namespace is an empty backup."""
    screening_container_name = getattr(
        app_config, "storage_account_content_screening_container_name", "content-screening",
    )
    status_code = getattr(error, "status_code", None)
    missing = status_code == 404 or status_code is None and isinstance(error, ResourceNotFoundError)
    if (
        source_container_name != screening_container_name or source_read_count
        or not missing
    ):
        return False
    probes = [
        (attribute, "IS_DEFINED(c.content_screening)", [])
        for attribute in (
            "cosmos_user_documents_container",
            "cosmos_group_documents_container",
            "cosmos_public_documents_container",
        )
    ]
    references = " OR ".join(
        f"(IS_DEFINED(c.{field}) AND NOT IS_NULL(c.{field}))"
        for field in ("source_ref", "units_ref", "result_ref", "canonical_ref", "evidence_ref")
    )
    if screening_active():
        probes.append(_screening_scan_probe(references))
    for attribute, predicate, parameters in probes:
        container = getattr(app_config, attribute, None)
        if container is None:
            return False
        _assert_backup_job_lease(job)
        try:
            record = next(iter(container.query_items(
                query=f"SELECT TOP 1 c.id FROM c WHERE {predicate}",
                parameters=parameters,
                enable_cross_partition_query=True,
                max_item_count=1,
            )), None)
        except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
            raise
        except Exception:
            return False
        if record is not None:
            return False
    return True


def _get_backup_blob_property(properties, field_name, default=None):
    if isinstance(properties, dict):
        return properties.get(field_name, default)
    return getattr(properties, field_name, default)


def _normalize_backup_etag(value):
    """Strip transport quoting so list_blobs and get_blob_properties ETags compare equal."""
    normalized = _safe_text(value).strip()
    if normalized[:2].upper() == "W/":
        normalized = normalized[2:].strip()
    return normalized.strip('"')


def _build_backup_blob_source_item(source_container_name, blob_name, properties):
    last_modified = _get_backup_blob_property(properties, "last_modified")
    source_size = _safe_int(
        _get_backup_blob_property(properties, "size"),
        default=0,
        minimum=0,
    )
    source_etag = _safe_text(_get_backup_blob_property(properties, "etag"))
    return {
        "source_identity": _build_backup_source_identity(
            "source_blobs",
            source_container_name,
            blob_name,
        ),
        "source_version": _build_backup_source_version({
            "etag": source_etag,
            "last_modified": last_modified,
            "size": source_size,
        }),
        "source_etag": source_etag,
        "source_size": source_size,
        "last_modified": last_modified,
    }


def _get_backup_blob_metadata(properties):
    metadata = _get_backup_blob_property(properties, "metadata", {})
    return metadata if isinstance(metadata, dict) else {}


def _build_backup_blob_target_metadata(
    backup_job,
    source_item,
    transfer_format,
    status,
):
    return {
        "simplechatbackupstatus": _safe_text(status),
        "simplechatbackupjob": _safe_text((backup_job or {}).get("id")),
        "simplechatbackupattempt": _safe_text(
            (backup_job or {}).get("backup_attempt_id")
        ),
        "simplechatbackupleasegeneration": str(
            _safe_int((backup_job or {}).get("lease_generation"), default=0, minimum=0)
        ),
        "simplechatbackupsourceversion": _safe_text(
            (source_item or {}).get("source_version")
        ),
        "simplechatbackupsourcebytes": str(
            _safe_int((source_item or {}).get("source_size"), default=0, minimum=0)
        ),
        "simplechatbackupformat": _safe_text(transfer_format),
    }


def _is_verified_backup_blob_artifact(
    target_properties,
    backup_job,
    source_item,
    transfer_format,
):
    if target_properties is None:
        return False
    metadata = _get_backup_blob_metadata(target_properties)
    target_generation = _safe_int(
        metadata.get("simplechatbackupleasegeneration"),
        default=0,
        minimum=0,
    )
    current_generation = _safe_int(
        (backup_job or {}).get("lease_generation"),
        default=0,
        minimum=0,
    )
    if (
        _safe_text(metadata.get("simplechatbackupjob")) ==
        _safe_text((backup_job or {}).get("id")) and
        target_generation > current_generation
    ):
        raise DataManagementBackupLeaseLostError(
            "A newer backup attempt already finalized this source artifact."
        )
    return (
        _safe_text(metadata.get("simplechatbackupstatus")).lower() == "succeeded" and
        _safe_text(metadata.get("simplechatbackupjob")) ==
        _safe_text((backup_job or {}).get("id")) and
        bool(_safe_text(metadata.get("simplechatbackupattempt"))) and
        target_generation <= current_generation and
        _safe_text(metadata.get("simplechatbackupsourceversion")) ==
        _safe_text((source_item or {}).get("source_version")) and
        _safe_int(metadata.get("simplechatbackupsourcebytes"), default=-1) ==
        _safe_int((source_item or {}).get("source_size"), default=0, minimum=0) and
        _safe_text(metadata.get("simplechatbackupformat")) == _safe_text(transfer_format)
    )


def _is_retryable_backup_blob_error(error):
    status_code = _get_backup_exception_status_code(error)
    return (
        isinstance(
            error,
            (TimeoutError, socket.timeout, ServiceRequestError, ServiceResponseError),
        ) or
        status_code in {408, 409, 412, 429} or
        (status_code is not None and 500 <= status_code <= 599)
    )


def _read_backup_blob_range(
    source_blob_client,
    offset,
    length,
    source_etag,
):
    download_kwargs = {
        "offset": offset,
        "length": length,
        "max_concurrency": 1,
        "timeout": DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS,
    }
    if source_etag:
        download_kwargs.update({
            "etag": source_etag,
            "match_condition": MatchConditions.IfNotModified,
        })
    download = source_blob_client.download_blob(**download_kwargs)
    buffer = io.BytesIO()
    download.readinto(buffer)
    return buffer.getvalue()


def _encode_backup_blob_chunk(
    chunk,
    fernet,
    chunk_index,
    total_chunks,
    source_version,
):
    if fernet is None:
        return chunk
    source_version_digest = hashlib.sha256(
        _safe_text(source_version).encode("utf-8")
    ).digest()
    authenticated_chunk = (
        source_version_digest +
        struct.pack(
            ">QQ?",
            int(chunk_index),
            int(total_chunks),
            int(chunk_index) == int(total_chunks) - 1,
        ) +
        chunk
    )
    encrypted_chunk = fernet.encrypt(authenticated_chunk)
    prefix = DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_MAGIC if chunk_index == 0 else b""
    return prefix + struct.pack(">I", len(encrypted_chunk)) + encrypted_chunk


def _backup_blob_block_id(block_index, transfer_identity):
    block_value = f"{_safe_text(transfer_identity)[:24]}:{int(block_index):08d}"
    return base64.b64encode(block_value.encode("ascii")).decode("ascii")


def _run_backup_source_blob_transfer(*args, **kwargs):
    """Convert per-file setup and transfer failures into isolated worker outcomes."""
    source_item = kwargs.get("source_item")
    target_blob_name = kwargs.get("target_blob_name")
    fernet = kwargs.get("fernet")
    if source_item is None and len(args) > 3:
        source_item = args[3]
    if target_blob_name is None and len(args) > 2:
        target_blob_name = args[2]
    if fernet is None and len(args) > 4:
        fernet = args[4]
    try:
        return _transfer_backup_source_blob(*args, **kwargs)
    except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
        raise
    except Exception as exc:
        return {
            "status": "failed",
            "artifact_path": _encrypted_blob_name(target_blob_name, fernet),
            "source_bytes": _safe_int(
                (source_item or {}).get("source_size"),
                default=0,
                minimum=0,
            ),
            "artifact_bytes": 0,
            "retry_attempt_count": 0,
            "throttle_count": 0,
            "throttle_delay_seconds": 0.0,
            "transfer_format": (
                DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_FORMAT
                if fernet else DATA_MANAGEMENT_BLOB_BACKUP_RAW_FORMAT
            ),
            "failure_summary": (
                _sanitize_data_management_backup_text(str(exc)) or
                "Source blob transfer failed."
            ),
        }


def _transfer_backup_source_blob(
    target_container_client,
    source_blob_client,
    target_blob_name,
    source_item,
    fernet=None,
    backup_job=None,
    chunk_size_bytes=None,
    retry_count=None,
    cancel_event=None,
):
    """Transfer one source blob through bounded blocks and verify its durable target."""
    final_blob_name = _encrypted_blob_name(target_blob_name, fernet)
    transfer_format = (
        DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_FORMAT
        if fernet else DATA_MANAGEMENT_BLOB_BACKUP_RAW_FORMAT
    )
    target_blob_client = target_container_client.get_blob_client(final_blob_name)
    existing_target = _get_blob_properties_or_none(target_blob_client)
    if _is_verified_backup_blob_artifact(
        existing_target,
        backup_job,
        source_item,
        transfer_format,
    ):
        return {
            "status": "reused",
            "artifact_path": final_blob_name,
            "source_bytes": _safe_int(source_item.get("source_size"), default=0, minimum=0),
            "artifact_bytes": _safe_int(
                _get_backup_blob_property(existing_target, "size"),
                default=0,
                minimum=0,
            ),
            "retry_attempt_count": 0,
            "throttle_count": 0,
            "throttle_delay_seconds": 0.0,
            "transfer_format": transfer_format,
        }

    configured_chunk_size = _safe_int(
        chunk_size_bytes,
        default=DATA_MANAGEMENT_BLOB_BACKUP_DEFAULT_CHUNK_SIZE_MIB * 1024 * 1024,
        minimum=DATA_MANAGEMENT_BLOB_BACKUP_MIN_CHUNK_SIZE_MIB * 1024 * 1024,
        maximum=DATA_MANAGEMENT_BLOB_BACKUP_MAX_CHUNK_SIZE_MIB * 1024 * 1024,
    )
    source_size = _safe_int(source_item.get("source_size"), default=0, minimum=0)
    required_chunk_size = (
        (source_size + DATA_MANAGEMENT_BLOB_BACKUP_MAX_BLOCKS - 1) //
        DATA_MANAGEMENT_BLOB_BACKUP_MAX_BLOCKS
    )
    if required_chunk_size > DATA_MANAGEMENT_BLOB_BACKUP_MAX_CHUNK_SIZE_MIB * 1024 * 1024:
        raise ValueError(
            "Source blob exceeds the configured bounded block-transfer size limit."
        )
    effective_chunk_size = max(configured_chunk_size, required_chunk_size)
    attempts = _safe_int(
        retry_count,
        default=DATA_MANAGEMENT_BACKUP_DEFAULT_RETRY_COUNT,
        minimum=1,
        maximum=DATA_MANAGEMENT_BACKUP_MAX_RETRY_COUNT,
    )
    source_etag = _safe_text(source_item.get("source_etag"))
    normalized_source_etag = _normalize_backup_etag(source_etag)
    total_chunks = max(
        1,
        (source_size + effective_chunk_size - 1) // effective_chunk_size,
    )
    transfer_identity = hashlib.sha256(json.dumps(
        {
            "job_id": _safe_text((backup_job or {}).get("id")),
            "attempt_id": _safe_text((backup_job or {}).get("backup_attempt_id")),
            "lease_generation": _safe_int(
                (backup_job or {}).get("lease_generation"),
                default=0,
                minimum=0,
            ),
            "source_version": _safe_text(source_item.get("source_version")),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    retry_attempt_count = 0
    throttle_count = 0
    throttle_delay_seconds = 0.0
    started_at = time.perf_counter()

    for attempt in range(1, attempts + 1):
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise DataManagementBackupCanceledError(
                    "Source blob transfer stopped after backup cancellation or lease loss."
                )
            pending_metadata = _build_backup_blob_target_metadata(
                backup_job,
                source_item,
                transfer_format,
                "pending",
            )
            current_target = _get_blob_properties_or_none(target_blob_client)
            if _is_verified_backup_blob_artifact(
                current_target,
                backup_job,
                source_item,
                transfer_format,
            ):
                return {
                    "status": "reused",
                    "artifact_path": final_blob_name,
                    "source_bytes": source_size,
                    "artifact_bytes": _safe_int(
                        _get_backup_blob_property(current_target, "size"),
                        default=0,
                        minimum=0,
                    ),
                    "target_etag": _safe_text(
                        _get_backup_blob_property(current_target, "etag")
                    ),
                    "retry_attempt_count": retry_attempt_count,
                    "throttle_count": throttle_count,
                    "throttle_delay_seconds": round(throttle_delay_seconds, 3),
                    "elapsed_seconds": round(time.perf_counter() - started_at, 3),
                    "transfer_format": transfer_format,
                }
            target_condition = {}
            current_target_etag = _safe_text(
                _get_backup_blob_property(current_target, "etag")
            )
            if current_target_etag:
                target_condition.update({
                    "etag": current_target_etag,
                    "match_condition": MatchConditions.IfNotModified,
                })
            else:
                target_condition["match_condition"] = MatchConditions.IfMissing
            block_list = []
            artifact_bytes = 0
            if source_size == 0:
                empty_payload = _encode_backup_blob_chunk(
                    b"",
                    fernet,
                    chunk_index=0,
                    total_chunks=1,
                    source_version=source_item.get("source_version"),
                )
                target_blob_client.upload_blob(
                    data=empty_payload,
                    overwrite=True,
                    metadata=pending_metadata,
                    content_settings=ContentSettings(content_type="application/octet-stream"),
                    timeout=DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS,
                    **target_condition,
                )
                artifact_bytes = len(empty_payload)
            else:
                block_index = 0
                for offset in range(0, source_size, effective_chunk_size):
                    if cancel_event is not None and cancel_event.is_set():
                        raise DataManagementBackupCanceledError(
                            "Source blob transfer stopped after backup cancellation or lease loss."
                        )
                    length = min(effective_chunk_size, source_size - offset)
                    source_chunk = _read_backup_blob_range(
                        source_blob_client,
                        offset,
                        length,
                        source_etag,
                    )
                    if len(source_chunk) != length:
                        raise RuntimeError(
                            "Source blob range length changed during transfer."
                        )
                    block_payload = _encode_backup_blob_chunk(
                        source_chunk,
                        fernet,
                        chunk_index=block_index,
                        total_chunks=total_chunks,
                        source_version=source_item.get("source_version"),
                    )
                    block_id = _backup_blob_block_id(block_index, transfer_identity)
                    target_blob_client.stage_block(
                        block_id=block_id,
                        data=block_payload,
                        timeout=DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS,
                    )
                    block_list.append(BlobBlock(block_id=block_id))
                    artifact_bytes += len(block_payload)
                    block_index += 1
                target_blob_client.commit_block_list(
                    block_list,
                    metadata=pending_metadata,
                    content_settings=ContentSettings(content_type="application/octet-stream"),
                    timeout=DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS,
                    **target_condition,
                )

            target_properties = target_blob_client.get_blob_properties()
            if _safe_int(
                _get_backup_blob_property(target_properties, "size"),
                default=-1,
            ) != artifact_bytes:
                raise RuntimeError(
                    "Backup artifact length did not match the committed transfer."
                )
            current_source_properties = source_blob_client.get_blob_properties()
            current_source_etag = _normalize_backup_etag(
                _get_backup_blob_property(current_source_properties, "etag")
            )
            if normalized_source_etag and current_source_etag != normalized_source_etag:
                raise RuntimeError("Source blob changed while it was being backed up.")
            succeeded_metadata = _build_backup_blob_target_metadata(
                backup_job,
                source_item,
                transfer_format,
                "succeeded",
            )
            metadata_kwargs = {"metadata": succeeded_metadata}
            target_etag = _safe_text(_get_backup_blob_property(target_properties, "etag"))
            if target_etag:
                metadata_kwargs.update({
                    "etag": target_etag,
                    "match_condition": MatchConditions.IfNotModified,
                })
            target_blob_client.set_blob_metadata(**metadata_kwargs)
            final_target_properties = target_blob_client.get_blob_properties()
            return {
                "status": "succeeded",
                "artifact_path": final_blob_name,
                "source_bytes": source_size,
                "artifact_bytes": artifact_bytes,
                "target_etag": _safe_text(
                    _get_backup_blob_property(final_target_properties, "etag")
                ),
                "retry_attempt_count": retry_attempt_count,
                "throttle_count": throttle_count,
                "throttle_delay_seconds": round(throttle_delay_seconds, 3),
                "elapsed_seconds": round(time.perf_counter() - started_at, 3),
                "transfer_format": transfer_format,
            }
        except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
            raise
        except Exception as exc:
            status_code = _get_backup_exception_status_code(exc)
            if status_code in {429, 503}:
                throttle_count += 1
            if not _is_retryable_backup_blob_error(exc) or attempt >= attempts:
                return {
                    "status": "failed",
                    "artifact_path": final_blob_name,
                    "source_bytes": source_size,
                    "artifact_bytes": 0,
                    "retry_attempt_count": retry_attempt_count,
                    "throttle_count": throttle_count,
                    "throttle_delay_seconds": round(throttle_delay_seconds, 3),
                    "elapsed_seconds": round(time.perf_counter() - started_at, 3),
                    "transfer_format": transfer_format,
                    "failure_summary": (
                        _sanitize_data_management_backup_text(str(exc)) or
                        "Source blob transfer failed."
                    ),
                }
            retry_attempt_count += 1
            delay = _get_backup_retry_delay(exc, attempt)
            throttle_delay_seconds += delay
            if cancel_event is not None:
                if cancel_event.wait(delay):
                    raise DataManagementBackupCanceledError(
                        "Source blob transfer stopped during retry backoff."
                    ) from exc
            else:
                time.sleep(delay)
    raise RuntimeError("Source blob transfer exhausted its retry budget.")


def _copy_source_blob(
    target_container_client,
    source_blob_client,
    target_blob_name,
    fernet=None,
    backup_job=None,
    backup_settings=None,
    heartbeat_message="",
):
    """Compatibility wrapper for bounded source-blob transfer callers."""
    del heartbeat_message
    source_properties = source_blob_client.get_blob_properties()
    source_item = _build_backup_blob_source_item("", target_blob_name, source_properties)
    result = _transfer_backup_source_blob(
        target_container_client,
        source_blob_client,
        target_blob_name,
        source_item,
        fernet=fernet,
        backup_job=backup_job,
        chunk_size_bytes=_get_backup_blob_chunk_size_bytes(
            backup_settings or {},
            (backup_job or {}).get("backup_plan") if isinstance(backup_job, dict) else None,
        ),
        retry_count=_get_backup_blob_retry_count(
            backup_settings or {},
            (backup_job or {}).get("backup_plan") if isinstance(backup_job, dict) else None,
        ),
    )
    if result.get("status") == "failed":
        raise RuntimeError(
            result.get("failure_summary") or "Source blob transfer failed."
        )
    return result["artifact_path"], result["artifact_bytes"]


def _export_source_blob_artifacts(container_client, base_prefix, settings, fernet=None):
    if not settings.get("include_source_blobs"):
        return [{
            "name": "source_blobs",
            "type": "source_blobs",
            "status": "skipped",
            "warning": "Source blob backup is disabled. Document restore will require the original source storage account.",
        }]

    source_blob_service_client = _get_source_blob_service_client()
    if not source_blob_service_client:
        return [{
            "name": "source_blobs",
            "type": "source_blobs",
            "status": "skipped",
            "warning": "Source document Blob Storage client is not configured.",
        }]

    artifacts = []
    for source_container_name in _source_blob_container_names():
        source_container_client = source_blob_service_client.get_container_client(source_container_name)
        artifact = {
            "name": source_container_name,
            "type": "source_blob_container",
            "container_name": source_container_name,
            "blob_count": 0,
            "bytes": 0,
            "encrypted": bool(fernet),
            "prefix": f"{base_prefix}/source_blobs/{source_container_name}/",
        }
        try:
            for blob_properties in source_container_client.list_blobs():
                source_blob_client = source_container_client.get_blob_client(blob_properties.name)
                target_blob_name = f"{artifact['prefix']}{blob_properties.name}"
                _, uploaded_bytes = _copy_source_blob(
                    container_client,
                    source_blob_client,
                    target_blob_name,
                    fernet=fernet,
                )
                artifact["blob_count"] += 1
                artifact["bytes"] += uploaded_bytes
        except Exception as exc:
            artifact["status"] = "warning"
            artifact["warning"] = _sanitize_data_management_backup_text(str(exc))
        artifacts.append(artifact)
    return artifacts


def _get_data_management_backup_item_states_container():
    """Return the dedicated sidecar container without touching source records."""
    container = getattr(app_config, "cosmos_data_management_backup_item_states_container", None)
    if container is None:
        raise DataManagementSettingsValidationError(
            "Data Management backup item-state storage is not initialized."
        )
    return container


def _build_backup_item_state_id(source_scope, lineage_id, service, resource_name, source_identity):
    """Create a stable latest-only state id from non-content source metadata."""
    encoded = json.dumps(
        [
            _safe_text(source_scope),
            _safe_text(lineage_id),
            _safe_text(service),
            _safe_text(resource_name),
            _safe_text(source_identity),
        ],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"backup-item-state-{hashlib.sha256(encoded).hexdigest()}"


def _build_backup_source_identity(*parts):
    """Return a stable source identity without retaining source content in state."""
    encoded = json.dumps(
        [_safe_text(part) for part in parts],
        ensure_ascii=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _build_backup_source_version(source_value):
    """Hash source version metadata or content when a service has no native ETag."""
    encoded = json.dumps(
        source_value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _read_backup_latest_item_state(source_scope, lineage_id, service, resource_name, source_identity):
    """Read one sidecar latest-state document without querying or changing its source."""
    container = _get_data_management_backup_item_states_container()
    state_id = _build_backup_item_state_id(
        source_scope,
        lineage_id,
        service,
        resource_name,
        source_identity,
    )
    try:
        return container.read_item(item=state_id, partition_key=source_scope)
    except (CosmosResourceNotFoundError, ResourceNotFoundError, KeyError):
        return None
    except Exception as exc:
        if getattr(exc, "status_code", None) == 404:
            return None
        raise


def _is_backup_item_due_for_export(backup_plan, latest_state, source_version, backup_job_id=""):
    """Select only items whose latest verified state differs from the source."""
    if (
        isinstance(latest_state, dict) and
        _safe_text(latest_state.get("job_id")) == _safe_text(backup_job_id) and
        _safe_text(latest_state.get("status")).lower() == "succeeded" and
        _safe_text(latest_state.get("source_version")) == _safe_text(source_version)
    ):
        return False
    if _safe_text((backup_plan or {}).get("backup_type")) == DATA_MANAGEMENT_BACKUP_FULL:
        return True
    if not isinstance(latest_state, dict):
        return True
    latest_status = _safe_text(latest_state.get("status")).lower()
    if latest_status not in {"succeeded", "skipped"}:
        return True
    return _safe_text(latest_state.get("source_version")) != _safe_text(source_version)


def _record_backup_latest_item_state(
    job,
    service,
    resource_name,
    source_identity,
    source_version,
    status,
    checkpoint_id="",
    artifact_path="",
    failure_summary="",
    skip_summary="",
):
    """Upsert one latest-only sidecar state document after a durable outcome."""
    source_scope = _get_backup_source_scope(job)
    lineage_id = _build_backup_lineage_id(job.get("backup_plan"))
    state_id = _build_backup_item_state_id(
        source_scope,
        lineage_id,
        service,
        resource_name,
        source_identity,
    )
    existing_state = _read_backup_latest_item_state(
        source_scope,
        lineage_id,
        service,
        resource_name,
        source_identity,
    )
    current_cutoff = _parse_iso_datetime(
        ((job.get("backup_plan") or {}).get("source_cutoff_at"))
    )
    existing_cutoff = _parse_iso_datetime(
        (existing_state or {}).get("source_cutoff_at")
    )
    if (
        isinstance(existing_state, dict) and
        _safe_text(existing_state.get("job_id")) != _safe_text(job.get("id")) and
        existing_cutoff and current_cutoff and existing_cutoff > current_cutoff
    ):
        return existing_state
    now = _now_iso()
    body = {
        "id": state_id,
        "type": DATA_MANAGEMENT_BACKUP_LATEST_ITEM_STATE_TYPE,
        "source_scope": source_scope,
        "backup_lineage_id": lineage_id,
        "service": _safe_text(service),
        "resource_name": _safe_text(resource_name),
        "source_identity": _safe_text(source_identity),
        "source_version": _safe_text(source_version),
        "source_cutoff_at": _safe_text(
            ((job.get("backup_plan") or {}).get("source_cutoff_at"))
        ),
        "job_id": _safe_text(job.get("id")),
        "attempt_id": _safe_text(job.get("backup_attempt_id")),
        "lease_generation": _safe_int(job.get("lease_generation"), default=0),
        "artifact_checkpoint_id": _safe_text(checkpoint_id),
        "artifact_path": _safe_text(artifact_path),
        "status": _safe_text(status),
        "timestamp": now,
        "updated_at": now,
        "failure_summary": _safe_text(failure_summary)[:500],
        "skip_summary": _safe_text(skip_summary)[:500],
    }
    return _get_data_management_backup_item_states_container().upsert_item(body)


def _queue_backup_latest_item_state_update(
    pending_updates,
    source_item,
    status,
    checkpoint_id="",
    artifact_path="",
    failure_summary="",
    skip_summary="",
):
    """Queue a sidecar acknowledgment until its job-manifest batch is durable."""
    pending_updates.append({
        "source_identity": _safe_text((source_item or {}).get("source_identity")),
        "source_version": _safe_text((source_item or {}).get("source_version")),
        "status": _safe_text(status),
        "checkpoint_id": _safe_text(checkpoint_id),
        "artifact_path": _safe_text(artifact_path),
        "failure_summary": _safe_text(failure_summary)[:500],
        "skip_summary": _safe_text(skip_summary)[:500],
    })


def _flush_backup_latest_item_state_updates(job, service, resource_name, pending_updates):
    """Advance latest-only state only after a durable job-manifest checkpoint exists."""
    for update in list(pending_updates or []):
        _assert_backup_job_lease(job)
        _record_backup_latest_item_state(
            job,
            service,
            resource_name,
            update.get("source_identity"),
            update.get("source_version"),
            update.get("status"),
            checkpoint_id=update.get("checkpoint_id"),
            artifact_path=update.get("artifact_path"),
            failure_summary=update.get("failure_summary"),
            skip_summary=update.get("skip_summary"),
        )
    if isinstance(pending_updates, list):
        pending_updates.clear()


def _sync_backup_latest_item_state_from_manifest(job, resource_name):
    """Rebuild missing sidecar acknowledgments from durable per-batch job manifests."""
    query = (
        "SELECT * FROM c WHERE c.job_id = @job_id AND c.type = @type "
        "AND c.resource_name = @resource_name ORDER BY c.created_at ASC"
    )
    parameters = [
        {"name": "@job_id", "value": _safe_text(job.get("id"))},
        {"name": "@type", "value": DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_TYPE},
        {"name": "@resource_name", "value": _safe_text(resource_name)},
    ]
    batches = cosmos_data_management_job_items_container.query_items(
        query=query,
        parameters=parameters,
        partition_key=_safe_text(job.get("id")),
        max_item_count=DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE,
    )
    for batch in batches:
        for entry in batch.get("entries") or []:
            status = _safe_text((entry or {}).get("status")).lower()
            if status not in {"succeeded", "skipped", "failed"}:
                continue
            _assert_backup_job_lease(job)
            _record_backup_latest_item_state(
                job,
                _safe_text((entry or {}).get("service")),
                resource_name,
                _safe_text((entry or {}).get("source_identity")),
                _safe_text((entry or {}).get("source_version")),
                status,
                checkpoint_id=_safe_text((entry or {}).get("artifact_checkpoint_id")),
                artifact_path=_safe_text((entry or {}).get("artifact_path")),
                failure_summary=_safe_text((entry or {}).get("failure_summary")),
                skip_summary=_safe_text((entry or {}).get("skip_summary")),
            )


def _sanitize_backup_manifest_entry(entry):
    """Keep job-manifest entries bounded and free of source content or credentials."""
    allowed_fields = {
        "service",
        "resource_name",
        "source_identity",
        "source_version",
        "status",
        "job_id",
        "attempt_id",
        "lease_generation",
        "artifact_checkpoint_id",
        "artifact_path",
        "bytes",
        "source_etag",
        "source_last_modified",
        "source_bytes",
        "artifact_bytes",
        "target_etag",
        "retry_attempt_count",
        "throttle_count",
        "transfer_format",
        "recorded_at",
        "failure_summary",
        "skip_summary",
    }
    sanitized = {
        field_name: _sanitize_activity_value((entry or {}).get(field_name))
        for field_name in allowed_fields
        if (entry or {}).get(field_name) is not None
    }
    sanitized["recorded_at"] = _safe_text(sanitized.get("recorded_at")) or _now_iso()
    sanitized["failure_summary"] = _safe_text(sanitized.get("failure_summary"))[:500]
    sanitized["skip_summary"] = _safe_text(sanitized.get("skip_summary"))[:500]
    return sanitized


def _sanitize_data_management_job_item_text(value):
    """Redact token-bearing operational detail before it reaches job timelines."""
    return _sanitize_data_management_backup_text(value)


def _sanitize_data_management_job_item_details(details):
    if not isinstance(details, dict):
        return {}
    sanitized = _sanitize_activity_value(details)

    def redact(value):
        if isinstance(value, dict):
            return {key: redact(nested_value) for key, nested_value in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, str):
            return _sanitize_data_management_job_item_text(value)
        return value

    return redact(sanitized)


def _write_backup_manifest_batch(job_id, resource_name, entries):
    """Write a bounded batch of item outcomes retained with the backup job."""
    normalized_entries = [
        _sanitize_backup_manifest_entry(entry)
        for entry in (entries or [])
        if isinstance(entry, dict)
    ]
    if not normalized_entries:
        return None
    now = _now_iso()
    return cosmos_data_management_job_items_container.create_item(body={
        "id": (
            f"{_safe_job_item_id_part(job_id)}:backup-manifest:"
            f"{_safe_job_item_id_part(resource_name)}:{uuid.uuid4().hex}"
        ),
        "job_id": _safe_text(job_id),
        "type": DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_TYPE,
        "resource_name": _safe_text(resource_name),
        "created_at": now,
        "updated_at": now,
        "entry_count": len(normalized_entries),
        "entries": normalized_entries,
    })


def _create_backup_manifest_writer(job_id, resource_name):
    """Buffer per-item outcomes so checkpoint state remains bounded."""
    buffer = []

    def append(entry):
        buffer.append(entry)

    def flush():
        if not buffer:
            return None
        pending_entries = list(buffer)
        saved = _write_backup_manifest_batch(job_id, resource_name, pending_entries)
        del buffer[:len(pending_entries)]
        return saved

    return append, flush, buffer


def _backup_resource_metrics(resource):
    if not isinstance(resource, dict):
        return {}
    progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
    result = resource.get("result") if isinstance(resource.get("result"), dict) else {}
    if not result:
        return progress
    metrics = copy.deepcopy(progress)
    metrics.update(result)
    return metrics


def _update_backup_state_totals(state):
    """Aggregate resource counters without carrying unbounded item detail on a job."""
    totals = {
        "processed_count": 0,
        "exported_count": 0,
        "skipped_count": 0,
        "failed_count": 0,
        "bytes": 0,
        "artifact_bytes": 0,
        "checkpoint_count": 0,
        "request_units": 0.0,
        "retry_attempt_count": 0,
        "throttle_count": 0,
    }
    current_container = ""
    current_file = ""
    current_page = 0
    started_at_values = []
    for resource in (state.get("resources") or {}).values():
        metrics = _backup_resource_metrics(resource)
        totals["processed_count"] += _safe_int(metrics.get("processed_count"), default=0, minimum=0)
        totals["exported_count"] += _safe_int(
            metrics.get(
                "item_count",
                metrics.get("exported_count", metrics.get("blob_count")),
            ),
            default=0,
            minimum=0,
        )
        totals["skipped_count"] += _safe_int(metrics.get("skipped_count"), default=0, minimum=0)
        totals["failed_count"] += _safe_int(metrics.get("failed_count"), default=0, minimum=0)
        totals["bytes"] += _safe_int(metrics.get("bytes"), default=0, minimum=0)
        totals["artifact_bytes"] += _safe_int(
            metrics.get("artifact_bytes"),
            default=0,
            minimum=0,
        )
        totals["checkpoint_count"] += _safe_int(metrics.get("checkpoint_count"), default=0, minimum=0)
        try:
            totals["request_units"] += max(0.0, float(metrics.get("request_units") or 0.0))
        except (TypeError, ValueError) as exc:
            logging.debug(
                "Ignoring invalid backup request_units metric value %r during totals aggregation: %s",
                metrics.get("request_units"),
                exc,
            )
        totals["retry_attempt_count"] += _safe_int(
            metrics.get("retry_attempt_count"),
            default=0,
            minimum=0,
        )
        totals["throttle_count"] += _safe_int(
            metrics.get("throttle_count"),
            default=0,
            minimum=0,
        )
        resource_started_at = _parse_iso_datetime(resource.get("started_at"))
        if resource_started_at:
            started_at_values.append(resource_started_at)
        if resource.get("status") == "in_progress":
            current_container = _safe_text(
                metrics.get("current_container") or metrics.get("current_index")
            )
            current_page = _safe_int(metrics.get("current_page"), default=0, minimum=0)
            current_file = _safe_text(metrics.get("current_file"))
    started_at = min(started_at_values) if started_at_values else None
    elapsed_seconds = max(
        0.001,
        (_now_utc() - started_at).total_seconds() if started_at else 0.001,
    )
    totals["request_units"] = round(totals["request_units"], 3)
    totals["elapsed_seconds"] = round(elapsed_seconds, 3)
    totals["records_per_second"] = round(totals["processed_count"] / elapsed_seconds, 3)
    totals["bytes_per_second"] = round(totals["bytes"] / elapsed_seconds, 3)
    totals["request_units_per_second"] = round(totals["request_units"] / elapsed_seconds, 3)
    state["totals"] = totals
    state["telemetry"] = {
        "current_container": current_container,
        "current_file": current_file,
        "current_page": current_page,
        "checkpoint_position": totals["checkpoint_count"],
        "records_processed": totals["processed_count"],
        "bytes": totals["bytes"],
        "artifact_bytes": totals["artifact_bytes"],
        "request_units": totals["request_units"],
        "retries": totals["retry_attempt_count"],
        "throttles": totals["throttle_count"],
        "elapsed_seconds": totals["elapsed_seconds"],
        "records_per_second": totals["records_per_second"],
        "bytes_per_second": totals["bytes_per_second"],
        "request_units_per_second": totals["request_units_per_second"],
    }
    return totals


def _append_backup_state_summary(state, field_name, summary):
    """Append a bounded failure or skip summary that is safe for admin progress APIs."""
    if not isinstance(state, dict):
        return
    values = state.setdefault(field_name, [])
    if not isinstance(values, list):
        values = []
        state[field_name] = values
    values.append(_sanitize_activity_value(summary if isinstance(summary, dict) else {}))
    del values[:-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES]


def _record_backup_failure_reason(reason_counts, failure_summary):
    """Tally distinct failure reasons so per-item faults log as one bounded rollup."""
    if not isinstance(reason_counts, dict):
        return
    reason = _safe_text(failure_summary)[:200] or "Unspecified backup failure."
    if reason in reason_counts:
        reason_counts[reason] += 1
    elif len(reason_counts) < DATA_MANAGEMENT_BACKUP_MAX_LOGGED_FAILURE_REASONS:
        reason_counts[reason] = 1
    else:
        reason_counts["Other backup failures."] = (
            reason_counts.get("Other backup failures.", 0) + 1
        )


def _summarize_backup_failure_reasons(reason_counts):
    """Render the most frequent failure reasons as a single log-safe string."""
    if not isinstance(reason_counts, dict) or not reason_counts:
        return ""
    ordered = sorted(reason_counts.items(), key=lambda entry: (-entry[1], entry[0]))
    return "; ".join(f"{count}x {reason}" for reason, count in ordered)


def _build_backup_checkpoint_id(job, resource_name, batch_number):
    return (
        f"{_safe_text(job.get('id'))}:"
        f"{_safe_job_item_id_part(resource_name)}:{int(batch_number):06d}"
    )


def _build_backup_batch_identity(job, resource_name, source_batch):
    """Create a stable artifact identity from item metadata, never source content."""
    identities = sorted([
        {
            "source_identity": _safe_text(source_item.get("source_identity")),
            "source_version": _safe_text(source_item.get("source_version")),
        }
        for source_item in (source_batch or [])
        if isinstance(source_item, dict)
    ], key=lambda item: (item["source_identity"], item["source_version"]))
    return hashlib.sha256(json.dumps(
        {
            "job_id": _safe_text((job or {}).get("id")),
            "resource_name": _safe_text(resource_name),
            "items": identities,
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _build_backup_checkpoint_summary(checkpoint, batch_number, artifact_path=""):
    """Keep only a small rolling set of artifact checkpoint identifiers in state."""
    existing = checkpoint if isinstance(checkpoint, dict) else {}
    completed_batches = _safe_int(existing.get("completed_batch_count"), default=0, minimum=0)
    recent = list(existing.get("recent_batches") or [])
    recent.append({
        "batch_number": int(batch_number),
        "artifact_path": _safe_text(artifact_path),
    })
    del recent[:-DATA_MANAGEMENT_BACKUP_MAX_RECENT_CHECKPOINTS]
    return {
        "next_batch_number": int(batch_number) + 1,
        "completed_batch_count": completed_batches + 1,
        "recent_batches": recent,
    }


def _persist_backup_checkpoint(
    job,
    state,
    settings,
    resource_name,
    progress,
    checkpoint,
    message,
    allow_cancel_requested=False,
):
    """Save a bounded backup resource checkpoint and renew its fenced lease."""
    _assert_backup_job_lease(job, allow_cancel_requested=allow_cancel_requested)
    update_backup_resource(state, resource_name, progress, checkpoint=checkpoint)
    _update_backup_state_totals(state)
    now = _now_utc()
    state["phase"] = _safe_text(message)
    state["last_progress_at"] = now.isoformat()
    job.update({
        "backup_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "last_progress_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    saved_state = job.get("backup_state") if isinstance(job.get("backup_state"), dict) else state
    if saved_state is not state:
        state.clear()
        state.update(copy.deepcopy(saved_state))
    return state


def _persist_backup_state(job, state, settings, message, allow_cancel_requested=False):
    """Persist backup-level phase changes without creating a resource checkpoint."""
    _assert_backup_job_lease(job, allow_cancel_requested=allow_cancel_requested)
    _update_backup_state_totals(state)
    now = _now_utc()
    state["updated_at"] = now.isoformat()
    job.update({
        "backup_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    saved_state = job.get("backup_state") if isinstance(job.get("backup_state"), dict) else state
    if saved_state is not state:
        state.clear()
        state.update(copy.deepcopy(saved_state))
    return state


def _persist_backup_heartbeat(job, settings, message):
    """Renew job and source leases without advancing a backup checkpoint boundary."""
    _assert_backup_job_lease(job)
    now = _now_utc()
    job.update({
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    return _save_data_management_job(job)


def _complete_backup_resource_checkpoint(job, state, settings, resource_name, result, message):
    """Mark a backup resource complete only after all recorded artifact batches verify."""
    _assert_backup_job_lease(job)
    complete_backup_resource(state, resource_name, result=result)
    _update_backup_state_totals(state)
    now = _now_utc()
    state["last_progress_at"] = now.isoformat()
    job.update({
        "backup_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "last_progress_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    saved_state = job.get("backup_state") if isinstance(job.get("backup_state"), dict) else state
    if saved_state is not state:
        state.clear()
        state.update(copy.deepcopy(saved_state))
    return state


def _skip_backup_resource_checkpoint(job, state, settings, resource_name, reason, message):
    """Persist an intentional resource skip as a completed durable boundary."""
    _assert_backup_job_lease(job)
    start_backup_resource(state, resource_name, "export")
    skip_backup_resource(state, resource_name, reason)
    _update_backup_state_totals(state)
    now = _now_utc()
    job.update({
        "backup_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    saved_state = job.get("backup_state") if isinstance(job.get("backup_state"), dict) else state
    if saved_state is not state:
        state.clear()
        state.update(copy.deepcopy(saved_state))
    return state


def _fail_backup_resource_checkpoint(
    job,
    state,
    settings,
    resource_name,
    error_message,
    message,
    result=None,
):
    """Persist a resource-level backup failure while allowing other resources to continue."""
    _assert_backup_job_lease(job)
    resource = fail_backup_resource(state, resource_name, _safe_text(error_message)[:1000])
    if isinstance(result, dict):
        resource["result"] = copy.deepcopy(result)
    _update_backup_state_totals(state)
    now = _now_utc()
    job.update({
        "backup_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    saved_state = job.get("backup_state") if isinstance(job.get("backup_state"), dict) else state
    if saved_state is not state:
        state.clear()
        state.update(copy.deepcopy(saved_state))
    return state


def _append_backup_warning(state, warning):
    """Keep warning text bounded in durable job state and the admin progress response."""
    if not isinstance(state, dict):
        return
    warnings = state.setdefault("warnings", [])
    if not isinstance(warnings, list):
        warnings = []
        state["warnings"] = warnings
    safe_warning = _safe_text(warning)[:500]
    if safe_warning:
        warnings.append(safe_warning)
    del warnings[:-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES]


def _backup_state_resource_artifacts(state):
    """Return completed resource results for the final manifest and job result."""
    artifacts = []
    for resource_name, resource in (state.get("resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        result = resource.get("result") if isinstance(resource.get("result"), dict) else {}
        if not result:
            continue
        artifact = copy.deepcopy(result)
        artifact.setdefault("name", resource_name)
        artifact.setdefault("status", resource.get("status"))
        artifacts.append(artifact)
    return artifacts


def _assert_backup_execution_settings(settings, backup_plan):
    """Refuse a resume when backup artifacts would move to a different destination."""
    plan = backup_plan if isinstance(backup_plan, dict) else {}
    if (
        _safe_text(plan.get("backup_storage_container_name")) and
        _safe_text(plan.get("backup_storage_container_name")) !=
        _safe_text((settings or {}).get("backup_storage_container_name"))
    ):
        raise DataManagementSettingsValidationError(
            "Backup storage container changed after the job was queued. Queue a new backup job."
        )
    if (
        _safe_text(plan.get("backup_storage_path_prefix")).strip("/") and
        _safe_text(plan.get("backup_storage_path_prefix")).strip("/") !=
        _safe_text((settings or {}).get("backup_storage_path_prefix")).strip("/")
    ):
        raise DataManagementSettingsValidationError(
            "Backup storage path changed after the job was queued. Queue a new backup job."
        )
    if (
        _safe_text(plan.get("storage_identity")) and
        _safe_text(plan.get("storage_identity")) != _build_backup_storage_identity(settings)
    ):
        raise DataManagementSettingsValidationError(
            "Backup storage identity changed after the job was queued. Queue a new backup job."
        )
    if "encryption_enabled" in plan and _safe_bool(plan.get("encryption_enabled")) != _safe_bool(
        (settings or {}).get("encryption_enabled")
    ):
        raise DataManagementSettingsValidationError(
            "Backup encryption settings changed after the job was queued. Queue a new backup job."
        )
    expected_key_reference = _safe_text(plan.get("encryption_key_reference"))
    expected_key_fingerprint = _safe_text(plan.get("encryption_key_fingerprint"))
    expected_key_storage = _safe_text(plan.get("encryption_key_storage"))
    comparison_reference = (
        expected_key_reference if expected_key_storage == "key_vault" else
        _safe_text((settings or {}).get("encryption_key_reference"))
    )
    actual_key_fingerprint = _build_backup_encryption_key_fingerprint(
        settings,
        key_reference=comparison_reference,
    )
    if expected_key_fingerprint and expected_key_fingerprint != actual_key_fingerprint:
        raise DataManagementSettingsValidationError(
            "Backup encryption key identity changed after the job was queued. Queue a new backup job."
        )


def _is_backup_value_within_cutoff(value, source_cutoff_at):
    """Exclude source versions that appeared after the immutable backup cutoff."""
    cutoff = _parse_iso_datetime(source_cutoff_at)
    if cutoff is None or value is None:
        return True
    if isinstance(value, (int, float)):
        timestamp = datetime.fromtimestamp(value, tz=timezone.utc)
    elif isinstance(value, datetime):
        timestamp = value
    else:
        timestamp = _parse_iso_datetime(value)
    if timestamp is None:
        return True
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc) <= cutoff


def _get_backup_exception_status_code(error):
    """Read an Azure SDK status code without retaining provider response content."""
    status_code = getattr(error, "status_code", None)
    if status_code is None:
        status_code = getattr(getattr(error, "response", None), "status_code", None)
    return _safe_int(status_code, default=0, minimum=0) or None


def _get_backup_exception_headers(error):
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None) or getattr(error, "headers", None)
    return headers if hasattr(headers, "items") else {}


def _get_backup_header_value(headers, header_name):
    for candidate_name, candidate_value in (headers or {}).items():
        if _safe_text(candidate_name).lower() == header_name.lower():
            return candidate_value
    return None


def _get_backup_retry_after_seconds(error):
    """Honor Azure retry guidance while bounding a worker's cooperative delay."""
    headers = _get_backup_exception_headers(error)
    for header_name in ("x-ms-retry-after-ms", "retry-after-ms"):
        try:
            value = float(_get_backup_header_value(headers, header_name)) / 1000.0
        except (TypeError, ValueError):
            continue
        if value > 0:
            return min(DATA_MANAGEMENT_BACKUP_MAX_RETRY_DELAY_SECONDS, value)

    retry_after = _get_backup_header_value(headers, "retry-after")
    try:
        value = float(retry_after)
        if value > 0:
            return min(DATA_MANAGEMENT_BACKUP_MAX_RETRY_DELAY_SECONDS, value)
    except (TypeError, ValueError):
        try:
            parsed = parsedate_to_datetime(str(retry_after))
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        delay = (parsed.astimezone(timezone.utc) - _now_utc()).total_seconds()
        return min(DATA_MANAGEMENT_BACKUP_MAX_RETRY_DELAY_SECONDS, delay) if delay > 0 else None
    return None


def _is_retryable_backup_cosmos_error(error):
    status_code = _get_backup_exception_status_code(error)
    return (
        status_code is None or
        status_code in {408, 429, 449} or
        500 <= status_code <= 599
    )


def _get_backup_retry_delay(error, attempt):
    """Use capped exponential backoff plus jitter, respecting Retry-After floors."""
    exponential_delay = min(
        DATA_MANAGEMENT_BACKUP_MAX_RETRY_DELAY_SECONDS,
        float(2 ** max(0, _safe_int(attempt, default=1, minimum=1) - 1)),
    )
    retry_after = _get_backup_retry_after_seconds(error)
    base_delay = max(exponential_delay, retry_after or 0.0)
    jitter = random.uniform(0.0, min(1.0, max(0.1, base_delay * 0.2)))
    return min(DATA_MANAGEMENT_BACKUP_MAX_RETRY_DELAY_SECONDS, base_delay + jitter)


def _iter_backup_cosmos_source_items(
    container,
    artifact,
    backup_plan,
    telemetry_callback=None,
    cancel_event=None,
):
    """Read one deterministic, bounded Cosmos page at a time without source mutation."""
    source_cutoff_epoch = _safe_int(
        (backup_plan or {}).get("cosmos_source_cutoff_epoch"),
        default=0,
        minimum=0,
    )
    container_name = _safe_text(getattr(app_config, artifact["container_name_attr"], artifact["name"]))
    retry_count = _get_backup_retry_count({}, backup_plan)
    # Keep the ordered source query compatible with existing default indexes.
    # The immutable cutoff is still applied per streamed item below.
    query = "SELECT * FROM c ORDER BY c.id"
    parameters = []

    def report_telemetry(values):
        if callable(telemetry_callback):
            telemetry_callback(values if isinstance(values, dict) else {})

    def response_hook(headers, _response):
        request_units = _get_cosmos_response_request_units(headers)
        if request_units:
            report_telemetry({"request_units": request_units})

    def normalize_item(raw_item):
        if not isinstance(raw_item, dict):
            return None
        if is_live_m365_authorization(raw_item):
            log_event(
                "[DATA_MANAGEMENT] Excluded non-transferable Microsoft 365 authority or deprecated action.",
                {"document_id": raw_item.get("id")}, level=logging.WARNING,
            )
            return None
        source_timestamp = _safe_int(raw_item.get("_ts"), default=0, minimum=0)
        if source_cutoff_epoch and source_timestamp > source_cutoff_epoch:
            return None
        record = strip_m365_runtime_references(_strip_cosmos_system_fields(raw_item), log_event=log_event)
        partition_key = _get_document_path_value(record, artifact["partition_key_path"])
        source_identity = _build_backup_source_identity(
            "cosmos",
            container_name,
            record.get("id"),
            partition_key,
        )
        source_version = _build_backup_source_version({
            "etag": raw_item.get("_etag"),
            "ts": raw_item.get("_ts"),
            "record": record,
        })
        return {
            "payload": record,
            "source_identity": source_identity,
            "source_version": source_version,
        }

    def finalize_page(normalized_page):
        normalized_page.sort(
            key=lambda item: (item["source_identity"], item["source_version"]),
        )
        report_telemetry({"source_page_count": 1})
        return normalized_page

    def normalize_page(raw_page):
        return finalize_page([
            item for item in (normalize_item(raw_item) for raw_item in raw_page)
            if item is not None
        ])

    def assert_not_canceled():
        if cancel_event is not None and cancel_event.is_set():
            raise DataManagementBackupCanceledError(
                "Cosmos source export stopped after backup cancellation or lease loss."
            )

    def wait_before_page_retry(exc, attempt):
        if not _is_retryable_backup_cosmos_error(exc) or attempt >= retry_count:
            log_event(
                "[DATA_MANAGEMENT] Cosmos backup source page read failed.",
                {
                    "container": container_name,
                    "status_code": _get_backup_exception_status_code(exc),
                    "attempt": attempt,
                    "error": str(exc),
                },
                level=logging.WARNING,
            )
            raise exc
        status_code = _get_backup_exception_status_code(exc)
        retry_delay = _get_backup_retry_delay(exc, attempt)
        report_telemetry({
            "source_retry_attempt_count": 1,
            "source_throttle_count": 1 if status_code in {429, 449} else 0,
            "last_retry_delay_seconds": round(retry_delay, 3),
        })
        if cancel_event is not None:
            if cancel_event.wait(retry_delay):
                raise DataManagementBackupCanceledError(
                    "Cosmos source export stopped during retry backoff."
                ) from exc
        else:
            time.sleep(retry_delay)

    assert_not_canceled()
    source_iterable = container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True,
        max_item_count=DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE,
        populate_query_metrics=True,
        response_hook=response_hook,
    )

    if hasattr(source_iterable, "by_page"):
        # Cross-partition results are merged client side, so the surfaced continuation
        # token cannot be replayed against a rebuilt query. Drain a single pager.
        page_iterator = source_iterable.by_page()
        while True:
            assert_not_canceled()
            raw_page = None
            for attempt in range(1, retry_count + 1):
                try:
                    raw_page = list(next(page_iterator))
                    break
                except StopIteration:
                    return
                except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
                    raise
                except Exception as exc:
                    wait_before_page_retry(exc, attempt)
            if raw_page is None:
                return
            for source_item in normalize_page(raw_page):
                yield source_item

    # Lightweight test doubles may not expose Cosmos paging. Keep their staging
    # bounded even though production drains continuation pages.
    buffered_items = []
    for raw_item in source_iterable:
        normalized_item = normalize_item(raw_item)
        if normalized_item is None:
            continue
        buffered_items.append(normalized_item)
        if len(buffered_items) < DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE:
            continue
        for source_item in finalize_page(buffered_items):
            yield source_item
        buffered_items = []
    if buffered_items:
        for source_item in finalize_page(buffered_items):
            yield source_item


def _escape_backup_search_filter_value(value):
    """Quote an OData string literal without allowing a document key to alter a filter."""
    return _safe_text(value).replace("'", "''")


def _backup_search_filter_timestamp(value):
    parsed = _parse_iso_datetime(value)
    if parsed is None:
        raise DataManagementSettingsValidationError("Backup Search source cutoff is invalid.")
    return parsed.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _build_backup_search_window_filter(backup_plan, last_id="", upper_id=""):
    """Build the immutable upload-date window and id keyset bounds for one page."""
    plan = backup_plan if isinstance(backup_plan, dict) else {}
    clauses = [
        f"upload_date le {_backup_search_filter_timestamp(plan.get('source_cutoff_at'))}",
    ]
    lower_bound = _safe_text(plan.get("source_lower_bound_at"))
    if lower_bound:
        clauses.append(f"upload_date ge {_backup_search_filter_timestamp(lower_bound)}")
    if last_id:
        clauses.append(f"id gt '{_escape_backup_search_filter_value(last_id)}'")
    if upper_id:
        clauses.append(f"id le '{_escape_backup_search_filter_value(upper_id)}'")
    return " and ".join(clauses)


def _get_backup_search_page_size(backup_plan):
    execution = (backup_plan or {}).get("ai_search_execution")
    return _safe_int(
        (execution or {}).get("page_size"),
        default=DATA_MANAGEMENT_SEARCH_BACKUP_PAGE_SIZE,
        minimum=1,
        maximum=DATA_MANAGEMENT_SEARCH_BACKUP_PAGE_SIZE,
    )


def _validate_backup_search_schema(artifact):
    """Validate the captured index contract needed for deterministic backup paging."""
    schema = _get_search_schema(artifact["schema_file"])
    fields = schema.get("fields") if isinstance(schema, dict) else None
    if not isinstance(fields, list):
        raise DataManagementSettingsValidationError("AI Search schema does not define fields.")
    field_by_name = {
        _safe_text(field.get("name")): field
        for field in fields
        if isinstance(field, dict)
    }
    key_fields = [field for field in fields if isinstance(field, dict) and field.get("key")]
    id_field = field_by_name.get("id")
    upload_date_field = field_by_name.get("upload_date")
    if (
        len(key_fields) != 1 or key_fields[0] is not id_field or
        not isinstance(id_field, dict) or
        _safe_text(id_field.get("type")) != "Edm.String" or
        not all(id_field.get(property_name) is True for property_name in ("retrievable", "filterable", "sortable"))
    ):
        raise DataManagementSettingsValidationError(
            f"AI Search index '{artifact['index_name']}' must use a retrievable, filterable, sortable string id key."
        )
    if (
        not isinstance(upload_date_field, dict) or
        not all(upload_date_field.get(property_name) is True for property_name in ("retrievable", "filterable", "sortable"))
    ):
        raise DataManagementSettingsValidationError(
            f"AI Search index '{artifact['index_name']}' must expose upload_date for backup paging."
        )
    return {
        "schema": schema,
        "schema_fingerprint": build_backup_configuration_fingerprint(schema),
    }


def _read_backup_search_page(search_client, backup_plan, last_id, upper_id, page_size, retry_count):
    """Read one id-keyset page with bounded retry and Azure retry guidance."""
    retries = 0
    throttles = 0
    retry_delay_seconds = 0.0
    for attempt in range(1, retry_count + 1):
        try:
            search_kwargs = {
                "search_text": "*",
                "filter": _build_backup_search_window_filter(backup_plan, last_id, upper_id),
                "order_by": ["id asc"],
                "top": page_size,
                "include_total_count": False,
            }
            results = search_client.search(**search_kwargs)
            documents = []
            previous_id = _safe_text(last_id)
            for result in results:
                document = {
                    key: value
                    for key, value in dict(result).items()
                    if not str(key).startswith("@search.")
                }
                document_id = document.get("id")
                if not isinstance(document_id, str) or not document_id or document_id <= previous_id:
                    raise DataManagementSettingsValidationError(
                        "AI Search page contains a missing, duplicate, or out-of-order id."
                    )
                if upper_id and document_id > upper_id:
                    raise DataManagementSettingsValidationError(
                        "AI Search page exceeded its captured upper id bound."
                    )
                upload_date = _parse_iso_datetime(document.get("upload_date"))
                if (
                    upload_date is None or
                    not _is_backup_value_within_cutoff(
                        document.get("upload_date"),
                        backup_plan.get("source_cutoff_at"),
                    )
                ):
                    raise DataManagementSettingsValidationError(
                        "AI Search page contains a document outside the immutable source window."
                    )
                lower_bound = backup_plan.get("source_lower_bound_at")
                if lower_bound and (
                    upload_date < _parse_iso_datetime(lower_bound)
                ):
                    raise DataManagementSettingsValidationError(
                        "AI Search page contains a document before the immutable source window."
                    )
                documents.append(document)
                previous_id = document_id
                if len(documents) > page_size:
                    raise DataManagementSettingsValidationError(
                        "AI Search returned more documents than the requested page size."
                    )
            return {
                "documents": documents,
                "retry_attempt_count": retries,
                "throttle_count": throttles,
                "retry_delay_seconds": round(retry_delay_seconds, 3),
            }
        except DataManagementSettingsValidationError:
            raise
        except Exception as exc:
            if not _is_retryable_backup_cosmos_error(exc) or attempt >= retry_count:
                raise
            retries += 1
            status_code = _get_backup_exception_status_code(exc)
            if status_code in {429, 503}:
                throttles += 1
            retry_delay = _get_backup_retry_delay(exc, attempt)
            retry_delay_seconds += retry_delay
            time.sleep(retry_delay)
    raise RuntimeError("AI Search page retry budget was exhausted.")


def _capture_backup_search_upper_id(search_client, backup_plan, retry_count):
    """Capture a stable keyset ceiling inside the immutable upload-date source window."""
    retries = 0
    throttles = 0
    retry_delay_seconds = 0.0
    for attempt in range(1, retry_count + 1):
        try:
            results = search_client.search(
                search_text="*",
                filter=_build_backup_search_window_filter(backup_plan),
                order_by=["id desc"],
                top=1,
                select=["id"],
                include_total_count=False,
            )
            result = next(iter(results), None)
            upper_id = dict(result).get("id") if result is not None else ""
            if upper_id and (not isinstance(upper_id, str) or not upper_id):
                raise DataManagementSettingsValidationError(
                    "AI Search upper key is missing or is not a string."
                )
            return {
                "upper_id": upper_id or "",
                "retry_attempt_count": retries,
                "throttle_count": throttles,
                "retry_delay_seconds": round(retry_delay_seconds, 3),
            }
        except DataManagementSettingsValidationError:
            raise
        except Exception as exc:
            if not _is_retryable_backup_cosmos_error(exc) or attempt >= retry_count:
                raise
            retries += 1
            status_code = _get_backup_exception_status_code(exc)
            if status_code in {429, 503}:
                throttles += 1
            retry_delay = _get_backup_retry_delay(exc, attempt)
            retry_delay_seconds += retry_delay
            time.sleep(retry_delay)
    raise RuntimeError("AI Search upper key retry budget was exhausted.")


def _stage_backup_search_page(
    container_client,
    search_client,
    source_scope,
    backup_lineage_id,
    backup_job_id,
    resource_name,
    artifact,
    backup_plan_snapshot,
    last_id,
    upper_id,
    page_number,
    base_prefix,
    fernet,
    retry_count,
):
    """Read and stage one Search page; workers never mutate shared backup state."""
    page = _read_backup_search_page(
        search_client,
        backup_plan_snapshot,
        last_id,
        upper_id,
        _get_backup_search_page_size(backup_plan_snapshot),
        retry_count,
    )
    export_items = []
    skipped_items = []
    failed_items = []
    for document in page["documents"]:
        source_item = {
            "payload": document,
            "source_identity": _build_backup_source_identity(
                "ai_search",
                artifact["index_name"],
                document["id"],
            ),
            "source_version": _build_backup_source_version(document),
        }
        latest_state = _read_backup_latest_item_state(
            source_scope,
            backup_lineage_id,
            "ai_search",
            resource_name,
            source_item["source_identity"],
        )
        if not _is_backup_item_due_for_export(
            backup_plan_snapshot,
            latest_state,
            source_item["source_version"],
            backup_job_id=backup_job_id,
        ):
            skipped_items.append((source_item, latest_state))
            continue
        try:
            json.dumps(source_item["payload"], default=_json_default, ensure_ascii=False)
        except (TypeError, ValueError):
            failed_items.append(source_item)
            continue
        export_items.append(source_item)

    staged = {
        "status": "succeeded",
        "upload": {"path": "", "bytes": 0},
        "retry_attempt_count": page["retry_attempt_count"],
        "throttle_count": page["throttle_count"],
        "retry_delay_seconds": page["retry_delay_seconds"],
    }
    if failed_items:
        staged["status"] = "integrity_failed"
        staged["error"] = "AI Search page contains a document that cannot be serialized."
    elif export_items:
        batch_blob_name = (
            f"{base_prefix}/ai_search/{artifact['index_name']}/pages/{int(page_number):06d}.jsonl"
        )
        staged = _stage_backup_jsonl_batch(
            container_client,
            batch_blob_name,
            export_items,
            fernet,
            retry_count,
        )
        staged["retry_attempt_count"] = _safe_int(
            staged.get("retry_attempt_count"), default=0, minimum=0
        ) + page["retry_attempt_count"]
        staged["throttle_count"] = _safe_int(
            staged.get("throttle_count"), default=0, minimum=0
        ) + page["throttle_count"]
        staged["retry_delay_seconds"] = round(
            float(staged.get("retry_delay_seconds") or 0.0) + page["retry_delay_seconds"],
            3,
        )
    staged.update({
        "documents": page["documents"],
        "export_items": export_items,
        "skipped_items": skipped_items,
        "failed_items": failed_items,
    })
    return staged


def _build_backup_manifest_entry(job, service, resource_name, source_item, status, **details):
    """Build a secret-free outcome record for backup job-item manifest storage."""
    return {
        "service": service,
        "resource_name": resource_name,
        "source_identity": source_item.get("source_identity"),
        "source_version": source_item.get("source_version"),
        "status": status,
        "job_id": job.get("id"),
        "attempt_id": job.get("backup_attempt_id"),
        "lease_generation": job.get("lease_generation"),
        "recorded_at": _now_iso(),
        **details,
    }


def _stage_backup_jsonl_batch(
    container_client,
    batch_blob_name,
    source_batch,
    fernet,
    retry_count,
    cancel_event=None,
):
    """Stage one bounded JSONL artifact without allowing a worker to mutate job state."""
    started_at = time.perf_counter()
    retry_attempt_count = 0
    throttle_count = 0
    retry_delay_seconds = 0.0
    last_error = None
    for attempt in range(1, retry_count + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise DataManagementBackupCanceledError(
                "Backup batch staging stopped after cancellation or lease loss."
            )
        try:
            upload = _write_jsonl_artifact(
                container_client,
                batch_blob_name,
                (source_item["payload"] for source_item in source_batch),
                fernet=fernet,
            )
            return {
                "status": "succeeded",
                "upload": upload,
                "attempt": attempt,
                "retry_attempt_count": retry_attempt_count,
                "throttle_count": throttle_count,
                "retry_delay_seconds": round(retry_delay_seconds, 3),
                "elapsed_seconds": round(time.perf_counter() - started_at, 3),
            }
        except DataManagementBackupCanceledError:
            raise
        except Exception as exc:
            last_error = exc
            if not _is_retryable_backup_cosmos_error(exc) or attempt >= retry_count:
                break
            retry_attempt_count += 1
            if _get_backup_exception_status_code(exc) in {429, 449, 503}:
                throttle_count += 1
            retry_delay = _get_backup_retry_delay(exc, attempt)
            retry_delay_seconds += retry_delay
            if cancel_event is not None:
                if cancel_event.wait(retry_delay):
                    raise DataManagementBackupCanceledError(
                        "Backup batch staging stopped during retry backoff."
                    )
            else:
                time.sleep(retry_delay)
    return {
        "status": "failed",
        "attempt": retry_count,
        "retry_attempt_count": retry_attempt_count,
        "throttle_count": throttle_count,
        "retry_delay_seconds": round(retry_delay_seconds, 3),
        "elapsed_seconds": round(time.perf_counter() - started_at, 3),
        "error": "Backup batch artifact upload failed.",
    }


def _build_backup_progress_metrics(
    resource_started_at,
    source_read_count,
    exported_count,
    skipped_count,
    failed_count,
    byte_count,
    checkpoint_count,
    request_units,
    retry_attempt_count,
    throttle_count,
    parallel_operations,
    active_parallel_operations,
    source_page_count,
    current_container,
):
    """Return bounded per-container telemetry suitable for durable admin progress."""
    transfer_metrics = build_transfer_metrics(
        resource_started_at,
        copied_count=exported_count,
        skipped_count=skipped_count,
        failed_count=failed_count,
        byte_count=byte_count,
        request_units=request_units,
    )
    return {
        "source_read_count": source_read_count,
        "processed_count": transfer_metrics["processed_count"],
        "item_count": exported_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "bytes": byte_count,
        "checkpoint_count": checkpoint_count,
        "request_units": transfer_metrics["request_units"],
        "elapsed_seconds": transfer_metrics["elapsed_seconds"],
        "records_per_second": transfer_metrics["items_per_second"],
        "bytes_per_second": transfer_metrics["bytes_per_second"],
        "request_units_per_second": transfer_metrics["request_units_per_second"],
        "retry_attempt_count": retry_attempt_count,
        "throttle_count": throttle_count,
        "parallel_operations": parallel_operations,
        "active_parallel_operations": active_parallel_operations,
        "source_page_count": source_page_count,
        "current_container": _safe_text(current_container),
    }


def _execute_parallel_backup_cosmos_resource(
    job,
    state,
    settings,
    container_client,
    base_prefix,
    fernet,
    resource_name,
    artifact_metadata,
    source_container,
    artifact,
):
    """Stage ordered Cosmos JSONL checkpoint batches with bounded parallel workers."""
    _sync_backup_latest_item_state_from_manifest(job, resource_name)
    existing_resource = get_backup_resource(state, resource_name)
    if is_backup_resource_completed(state, resource_name):
        return copy.deepcopy(existing_resource.get("result") or {})

    backup_plan = job.get("backup_plan") if isinstance(job.get("backup_plan"), dict) else {}
    parallel_operations = _get_backup_parallel_operations(settings, backup_plan)
    retry_count = _get_backup_retry_count(settings, backup_plan)
    resource = start_backup_resource(state, resource_name, "cosmos_export")
    resource_started_at = resource.get("attempt_started_at") or resource.get("started_at")
    previous_progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
    previous_checkpoint = resource.get("checkpoint") if isinstance(resource.get("checkpoint"), dict) else {}
    exported_count = _safe_int(previous_progress.get("item_count"), default=0, minimum=0)
    skipped_count = _safe_int(previous_progress.get("skipped_count"), default=0, minimum=0)
    failed_count = 0
    source_read_count = _safe_int(previous_progress.get("source_read_count"), default=0, minimum=0)
    byte_count = _safe_int(previous_progress.get("bytes"), default=0, minimum=0)
    checkpoint_count = _safe_int(previous_progress.get("checkpoint_count"), default=0, minimum=0)
    request_units = float(previous_progress.get("request_units") or 0.0)
    retry_attempt_count = _safe_int(previous_progress.get("retry_attempt_count"), default=0, minimum=0)
    throttle_count = _safe_int(previous_progress.get("throttle_count"), default=0, minimum=0)
    source_page_count = _safe_int(previous_progress.get("source_page_count"), default=0, minimum=0)
    batch_number = _safe_int(previous_checkpoint.get("next_batch_number"), default=1, minimum=1)
    active_parallel_operations = parallel_operations
    clean_batch_count = 0
    append_manifest, flush_manifest, manifest_buffer = _create_backup_manifest_writer(
        job.get("id"),
        resource_name,
    )
    pending_latest_state_updates = []
    cancel_event = Event()
    telemetry_lock = Lock()

    def add_source_telemetry(values):
        nonlocal request_units, retry_attempt_count, throttle_count, source_page_count
        nonlocal active_parallel_operations, clean_batch_count
        with telemetry_lock:
            request_units += max(0.0, float((values or {}).get("request_units") or 0.0))
            retry_attempt_count += _safe_int(
                (values or {}).get("source_retry_attempt_count"),
                default=0,
                minimum=0,
            )
            received_throttle_count = _safe_int(
                (values or {}).get("source_throttle_count"),
                default=0,
                minimum=0,
            )
            throttle_count += received_throttle_count
            source_page_count += _safe_int(
                (values or {}).get("source_page_count"),
                default=0,
                minimum=0,
            )
            if received_throttle_count:
                active_parallel_operations = max(1, active_parallel_operations - 1)
                clean_batch_count = 0

    def persist(message, checkpoint=None, allow_cancel_requested=False):
        nonlocal state
        _assert_backup_job_lease(
            job,
            allow_cancel_requested=allow_cancel_requested,
        )
        if manifest_buffer:
            flush_manifest()
        progress = _build_backup_progress_metrics(
            resource_started_at,
            source_read_count,
            exported_count,
            skipped_count,
            failed_count,
            byte_count,
            checkpoint_count,
            request_units,
            retry_attempt_count,
            throttle_count,
            parallel_operations,
            active_parallel_operations,
            source_page_count,
            artifact_metadata.get("container_name"),
        )
        state = _persist_backup_checkpoint(
            job,
            state,
            settings,
            resource_name,
            progress,
            checkpoint if isinstance(checkpoint, dict) else previous_checkpoint,
            message,
            allow_cancel_requested=allow_cancel_requested,
        )
        _flush_backup_latest_item_state_updates(
            job,
            "cosmos",
            resource_name,
            pending_latest_state_updates,
        )
        return state

    def record_item_outcome(source_item, status, checkpoint_id="", artifact_path="", failure_summary="", skip_summary="", artifact_bytes=0):
        if status == "failed":
            _append_backup_state_summary(state, "failed_items", {
                "service": "cosmos",
                "resource_name": resource_name,
                "source_identity": source_item["source_identity"],
                "failure_summary": _safe_text(failure_summary)[:500],
            })
        elif status == "skipped":
            _append_backup_state_summary(state, "skipped_items", {
                "service": "cosmos",
                "resource_name": resource_name,
                "source_identity": source_item["source_identity"],
                "skip_summary": _safe_text(skip_summary)[:500],
            })
        append_manifest(_build_backup_manifest_entry(
            job,
            "cosmos",
            resource_name,
            source_item,
            status,
            artifact_checkpoint_id=checkpoint_id,
            artifact_path=artifact_path,
            bytes=artifact_bytes,
            failure_summary=_safe_text(failure_summary)[:500],
            skip_summary=_safe_text(skip_summary)[:500],
        ))
        _queue_backup_latest_item_state_update(
            pending_latest_state_updates,
            source_item,
            status,
            checkpoint_id=checkpoint_id,
            artifact_path=artifact_path,
            failure_summary=_safe_text(failure_summary)[:500],
            skip_summary=_safe_text(skip_summary)[:500],
        )

    def prepare_batch(sequence_number, source_batch):
        nonlocal source_read_count
        export_items = []
        skipped_items = []
        failed_items = []
        for source_item in source_batch:
            source_read_count += 1
            latest_state = _read_backup_latest_item_state(
                _get_backup_source_scope(job),
                _build_backup_lineage_id(backup_plan),
                "cosmos",
                resource_name,
                source_item["source_identity"],
            )
            if not _is_backup_item_due_for_export(
                backup_plan,
                latest_state,
                source_item["source_version"],
                backup_job_id=job.get("id"),
            ):
                skipped_items.append((
                    source_item,
                    _safe_text((latest_state or {}).get("artifact_checkpoint_id")),
                    _safe_text((latest_state or {}).get("artifact_path")),
                ))
                continue
            try:
                json.dumps(source_item["payload"], default=_json_default, ensure_ascii=False)
            except (TypeError, ValueError) as exc:
                failed_items.append((source_item, f"Backup serialization failed: {exc}"))
                continue
            export_items.append(source_item)
        batch_identity = _build_backup_batch_identity(job, resource_name, source_batch)
        return {
            "sequence_number": sequence_number,
            "source_batch": source_batch,
            "export_items": export_items,
            "skipped_items": skipped_items,
            "failed_items": failed_items,
            "batch_identity": batch_identity,
            "checkpoint_id": (
                f"{job.get('id')}:{_safe_job_item_id_part(resource_name)}:{batch_identity}"
            ),
            "batch_blob_name": (
                f"{base_prefix}/cosmos/{_safe_job_item_id_part(resource_name)}/"
                f"batches/{batch_identity}.jsonl"
            ),
        }

    def commit_batch(context, stage_result):
        nonlocal exported_count, skipped_count, failed_count, byte_count
        nonlocal checkpoint_count, batch_number, previous_checkpoint
        nonlocal retry_attempt_count, throttle_count, active_parallel_operations, clean_batch_count
        _assert_backup_job_lease(job)
        for source_item, checkpoint_id, artifact_path in context["skipped_items"]:
            skipped_count += 1
            record_item_outcome(
                source_item,
                "skipped",
                checkpoint_id=checkpoint_id,
                artifact_path=artifact_path,
                skip_summary="Latest successful backup state matches the source version.",
            )
        for source_item, failure_summary in context["failed_items"]:
            failed_count += 1
            record_item_outcome(
                source_item,
                "failed",
                failure_summary=failure_summary,
            )

        stage_result = stage_result if isinstance(stage_result, dict) else {}
        retry_attempt_count += _safe_int(
            stage_result.get("retry_attempt_count"),
            default=0,
            minimum=0,
        )
        stage_throttles = _safe_int(stage_result.get("throttle_count"), default=0, minimum=0)
        throttle_count += stage_throttles
        if stage_throttles:
            active_parallel_operations = max(1, active_parallel_operations - 1)
            clean_batch_count = 0
        else:
            clean_batch_count += 1
            if clean_batch_count >= max(1, active_parallel_operations) and active_parallel_operations < parallel_operations:
                active_parallel_operations += 1
                clean_batch_count = 0

        artifact_path = ""
        if context["export_items"] and stage_result.get("status") == "succeeded":
            upload = stage_result.get("upload") if isinstance(stage_result.get("upload"), dict) else {}
            artifact_path = _safe_text(upload.get("path"))
            exported_count += len(context["export_items"])
            byte_count += _safe_int(upload.get("bytes"), default=0, minimum=0)
            for source_item in context["export_items"]:
                record_item_outcome(
                    source_item,
                    "succeeded",
                    checkpoint_id=context["checkpoint_id"],
                    artifact_path=artifact_path,
                    artifact_bytes=_safe_int(upload.get("bytes"), default=0, minimum=0),
                )
        elif context["export_items"]:
            failure_summary = _safe_text(stage_result.get("error")) or "Backup batch artifact upload failed."
            for source_item in context["export_items"]:
                failed_count += 1
                record_item_outcome(
                    source_item,
                    "failed",
                    failure_summary=failure_summary,
                )

        checkpoint_count += 1
        previous_checkpoint = _build_backup_checkpoint_summary(
            previous_checkpoint,
            batch_number,
            artifact_path,
        )
        batch_number += 1
        persist(
            f"Checkpointed Cosmos backup batch for {artifact_metadata.get('container_name')}",
            previous_checkpoint,
        )

    def consume_completed_futures(pending_by_future, completed_results, wait_for_result):
        last_heartbeat = time.monotonic()
        while pending_by_future and (wait_for_result or completed_results):
            completed_futures, _pending_futures = wait(
                set(pending_by_future),
                timeout=DATA_MANAGEMENT_BACKUP_HEARTBEAT_POLL_SECONDS,
                return_when=FIRST_COMPLETED,
            )
            for future in completed_futures:
                context = pending_by_future.pop(future)
                try:
                    completed_results[context["sequence_number"]] = (
                        context,
                        future.result(),
                    )
                except DataManagementBackupCanceledError:
                    cancel_event.set()
                    for pending_future in pending_by_future:
                        pending_future.cancel()
                    _assert_backup_job_lease(job)
                    raise
                except Exception as exc:
                    completed_results[context["sequence_number"]] = (
                        context,
                        {
                            "status": "failed",
                            "attempt": retry_count,
                            "error": _sanitize_data_management_backup_text(str(exc)),
                        },
                    )
            now = time.monotonic()
            if pending_by_future and now - last_heartbeat >= DATA_MANAGEMENT_BACKUP_HEARTBEAT_INTERVAL_SECONDS:
                persist(
                    f"Waiting for Cosmos backup staging workers for {artifact_metadata.get('container_name')}",
                )
                last_heartbeat = now
            if completed_futures or not wait_for_result:
                return

    pending_by_future = {}
    completed_results = {}
    next_sequence_number = 1
    next_commit_sequence = 1
    source_batch = []

    try:
        source_items = _iter_backup_cosmos_source_items(
            source_container,
            artifact,
            backup_plan,
            telemetry_callback=add_source_telemetry,
            cancel_event=cancel_event,
        )
        with ThreadPoolExecutor(max_workers=parallel_operations) as executor:
            for source_item in source_items:
                source_batch.append(source_item)
                if len(source_batch) < DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE:
                    continue
                context = prepare_batch(next_sequence_number, source_batch)
                next_sequence_number += 1
                source_batch = []
                if context["export_items"]:
                    while (
                        len(pending_by_future) + len(completed_results) >=
                        active_parallel_operations
                    ):
                        consume_completed_futures(pending_by_future, completed_results, True)
                        while next_commit_sequence in completed_results:
                            commit_context, commit_result = completed_results.pop(next_commit_sequence)
                            commit_batch(commit_context, commit_result)
                            next_commit_sequence += 1
                    pending_by_future[executor.submit(
                        _stage_backup_jsonl_batch,
                        container_client,
                        context["batch_blob_name"],
                        context["export_items"],
                        fernet,
                        retry_count,
                        cancel_event,
                    )] = context
                else:
                    completed_results[context["sequence_number"]] = (
                        context,
                        {"status": "succeeded", "upload": {"path": "", "bytes": 0}},
                    )
                while next_commit_sequence in completed_results:
                    commit_context, commit_result = completed_results.pop(next_commit_sequence)
                    commit_batch(commit_context, commit_result)
                    next_commit_sequence += 1

            if source_batch:
                context = prepare_batch(next_sequence_number, source_batch)
                next_sequence_number += 1
                if context["export_items"]:
                    while (
                        len(pending_by_future) + len(completed_results) >=
                        active_parallel_operations
                    ):
                        consume_completed_futures(pending_by_future, completed_results, True)
                        while next_commit_sequence in completed_results:
                            commit_context, commit_result = completed_results.pop(next_commit_sequence)
                            commit_batch(commit_context, commit_result)
                            next_commit_sequence += 1
                    pending_by_future[executor.submit(
                        _stage_backup_jsonl_batch,
                        container_client,
                        context["batch_blob_name"],
                        context["export_items"],
                        fernet,
                        retry_count,
                        cancel_event,
                    )] = context
                else:
                    completed_results[context["sequence_number"]] = (
                        context,
                        {"status": "succeeded", "upload": {"path": "", "bytes": 0}},
                    )

            while pending_by_future:
                consume_completed_futures(pending_by_future, completed_results, True)
                while next_commit_sequence in completed_results:
                    commit_context, commit_result = completed_results.pop(next_commit_sequence)
                    commit_batch(commit_context, commit_result)
                    next_commit_sequence += 1
            while next_commit_sequence in completed_results:
                commit_context, commit_result = completed_results.pop(next_commit_sequence)
                commit_batch(commit_context, commit_result)
                next_commit_sequence += 1
    except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
        cancel_event.set()
        raise

    result = {
        **copy.deepcopy(artifact_metadata if isinstance(artifact_metadata, dict) else {}),
        "status": "warning" if failed_count else "completed",
        "processed_count": exported_count + skipped_count + failed_count,
        "item_count": exported_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "source_read_count": source_read_count,
        "bytes": byte_count,
        "checkpoint_count": checkpoint_count,
        "request_units": round(request_units, 3),
        "retry_attempt_count": retry_attempt_count,
        "throttle_count": throttle_count,
        "parallel_operations": parallel_operations,
        "active_parallel_operations": active_parallel_operations,
        "source_page_count": source_page_count,
        "elapsed_seconds": _build_backup_progress_metrics(
            resource_started_at,
            source_read_count,
            exported_count,
            skipped_count,
            failed_count,
            byte_count,
            checkpoint_count,
            request_units,
            retry_attempt_count,
            throttle_count,
            parallel_operations,
            active_parallel_operations,
            source_page_count,
            artifact_metadata.get("container_name"),
        )["elapsed_seconds"],
        "prefix": f"{base_prefix}/cosmos/{_safe_job_item_id_part(resource_name)}/batches/",
    }
    result["records_per_second"] = round(
        result["item_count"] / max(0.001, float(result["elapsed_seconds"])),
        3,
    )
    result["bytes_per_second"] = round(
        result["bytes"] / max(0.001, float(result["elapsed_seconds"])),
        3,
    )
    result["request_units_per_second"] = round(
        result["request_units"] / max(0.001, float(result["elapsed_seconds"])),
        3,
    )
    if failed_count:
        _fail_backup_resource_checkpoint(
            job,
            state,
            settings,
            resource_name,
            "One or more backup items failed and remain eligible for focused retry.",
            f"Completed Cosmos backup resource {artifact_metadata.get('container_name')} with retryable item failures",
            result=result,
        )
    else:
        _complete_backup_resource_checkpoint(
            job,
            state,
            settings,
            resource_name,
            result,
            f"Completed Cosmos backup resource {artifact_metadata.get('container_name')}",
        )
    return result


def _execute_backup_jsonl_resource(
    job,
    state,
    settings,
    container_client,
    base_prefix,
    fernet,
    service,
    resource_name,
    artifact_metadata,
    source_items,
):
    """Export one Cosmos or Search resource through bounded durable JSONL batches."""
    _sync_backup_latest_item_state_from_manifest(job, resource_name)
    existing_resource = get_backup_resource(state, resource_name)
    if is_backup_resource_completed(state, resource_name):
        return copy.deepcopy(existing_resource.get("result") or {})

    resource = start_backup_resource(state, resource_name, "export")
    previous_progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
    previous_checkpoint = resource.get("checkpoint") if isinstance(resource.get("checkpoint"), dict) else {}
    exported_count = _safe_int(previous_progress.get("item_count"), default=0, minimum=0)
    skipped_count = _safe_int(previous_progress.get("skipped_count"), default=0, minimum=0)
    failed_count = 0
    source_read_count = _safe_int(previous_progress.get("source_read_count"), default=0, minimum=0)
    byte_count = _safe_int(previous_progress.get("bytes"), default=0, minimum=0)
    checkpoint_count = _safe_int(previous_progress.get("checkpoint_count"), default=0, minimum=0)
    batch_number = _safe_int(previous_checkpoint.get("next_batch_number"), default=1, minimum=1)
    append_manifest, flush_manifest, manifest_buffer = _create_backup_manifest_writer(
        job.get("id"),
        resource_name,
    )
    pending_latest_state_updates = []
    pending_items = []

    def persist(message, checkpoint=None):
        nonlocal state
        _assert_backup_job_lease(job)
        if manifest_buffer:
            flush_manifest()
        progress = {
            "source_read_count": source_read_count,
            "processed_count": exported_count + skipped_count + failed_count,
            "item_count": exported_count,
            "skipped_count": skipped_count,
            "failed_count": failed_count,
            "bytes": byte_count,
            "checkpoint_count": checkpoint_count,
        }
        state = _persist_backup_checkpoint(
            job,
            state,
            settings,
            resource_name,
            progress,
            checkpoint if isinstance(checkpoint, dict) else previous_checkpoint,
            message,
        )
        _flush_backup_latest_item_state_updates(
            job,
            service,
            resource_name,
            pending_latest_state_updates,
        )
        return state

    def record_failure(source_item, failure_summary):
        nonlocal failed_count
        _assert_backup_job_lease(job)
        failed_count += 1
        _append_backup_state_summary(state, "failed_items", {
            "service": service,
            "resource_name": resource_name,
            "source_identity": source_item["source_identity"],
            "failure_summary": _safe_text(failure_summary)[:500],
        })
        append_manifest(_build_backup_manifest_entry(
            job,
            service,
            resource_name,
            source_item,
            "failed",
            failure_summary=_safe_text(failure_summary)[:500],
        ))
        _queue_backup_latest_item_state_update(
            pending_latest_state_updates,
            source_item,
            "failed",
            failure_summary=_safe_text(failure_summary)[:500],
        )

    def export_batch(source_batch):
        nonlocal byte_count, exported_count, checkpoint_count, batch_number, previous_checkpoint
        batch_identity = _build_backup_batch_identity(job, resource_name, source_batch)
        checkpoint_id = f"{job.get('id')}:{_safe_job_item_id_part(resource_name)}:{batch_identity}"
        batch_blob_name = (
            f"{base_prefix}/{service}/{_safe_job_item_id_part(resource_name)}/"
            f"batches/{batch_identity}.jsonl"
        )
        _assert_backup_job_lease(job)
        try:
            upload = _write_jsonl_artifact(
                container_client,
                batch_blob_name,
                [source_item["payload"] for source_item in source_batch],
                fernet=fernet,
                backup_job=job,
                backup_settings=settings,
                heartbeat_message=f"Uploading backup batch for {resource_name}",
            )
        except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
            raise
        except Exception as exc:
            failure_summary = _safe_text(str(exc))[:500] or "Backup batch artifact upload failed."
            for source_item in source_batch:
                record_failure(source_item, failure_summary)
            checkpoint_count += 1
            previous_checkpoint = _build_backup_checkpoint_summary(
                previous_checkpoint,
                batch_number,
            )
            batch_number += 1
            persist(f"Recorded failed backup batch for {resource_name}", previous_checkpoint)
            return

        _assert_backup_job_lease(job)
        for source_item in source_batch:
            _assert_backup_job_lease(job)
            append_manifest(_build_backup_manifest_entry(
                job,
                service,
                resource_name,
                source_item,
                "succeeded",
                artifact_checkpoint_id=checkpoint_id,
                artifact_path=upload.get("path"),
                bytes=upload.get("bytes"),
            ))
            _queue_backup_latest_item_state_update(
                pending_latest_state_updates,
                source_item,
                "succeeded",
                checkpoint_id=checkpoint_id,
                artifact_path=upload.get("path"),
            )
        exported_count += len(source_batch)
        byte_count += _safe_int(upload.get("bytes"), default=0, minimum=0)
        checkpoint_count += 1
        previous_checkpoint = _build_backup_checkpoint_summary(
            previous_checkpoint,
            batch_number,
            upload.get("path"),
        )
        batch_number += 1
        persist(f"Checkpointed backup batch for {resource_name}", previous_checkpoint)

    for source_item in source_items:
        source_read_count += 1
        latest_state = _read_backup_latest_item_state(
            _get_backup_source_scope(job),
            _build_backup_lineage_id(job.get("backup_plan")),
            service,
            resource_name,
            source_item["source_identity"],
        )
        if not _is_backup_item_due_for_export(
            job.get("backup_plan"),
            latest_state,
            source_item["source_version"],
            backup_job_id=job.get("id"),
        ):
            skipped_count += 1
            skip_summary = "Latest successful backup state matches the source version."
            _append_backup_state_summary(state, "skipped_items", {
                "service": service,
                "resource_name": resource_name,
                "source_identity": source_item["source_identity"],
                "skip_summary": skip_summary,
            })
            append_manifest(_build_backup_manifest_entry(
                job,
                service,
                resource_name,
                source_item,
                "skipped",
                source_etag=source_item.get("source_etag"),
                source_last_modified=source_item.get("last_modified"),
                source_bytes=source_item.get("source_size"),
                skip_summary=skip_summary,
            ))
            _queue_backup_latest_item_state_update(
                pending_latest_state_updates,
                source_item,
                "skipped",
                checkpoint_id=_safe_text((latest_state or {}).get("artifact_checkpoint_id")),
                artifact_path=_safe_text((latest_state or {}).get("artifact_path")),
                skip_summary=skip_summary,
            )
            if len(manifest_buffer) >= DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE:
                persist(f"Checkpointed unchanged backup items for {resource_name}")
            continue
        try:
            json.dumps(source_item["payload"], default=_json_default, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            record_failure(source_item, f"Backup serialization failed: {exc}")
            if len(manifest_buffer) >= DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE:
                persist(f"Checkpointed failed backup items for {resource_name}")
            continue
        pending_items.append(source_item)
        if len(pending_items) >= DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE:
            export_batch(pending_items)
            pending_items = []

    if pending_items:
        export_batch(pending_items)
    if manifest_buffer or pending_latest_state_updates:
        persist(f"Finalized backup item checkpoints for {resource_name}")

    result = {
        **copy.deepcopy(artifact_metadata if isinstance(artifact_metadata, dict) else {}),
        "status": "warning" if failed_count else "completed",
        "item_count": exported_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "source_read_count": source_read_count,
        "bytes": byte_count,
        "checkpoint_count": checkpoint_count,
        "prefix": f"{base_prefix}/{service}/{_safe_job_item_id_part(resource_name)}/batches/",
    }
    if failed_count:
        _fail_backup_resource_checkpoint(
            job,
            state,
            settings,
            resource_name,
            "One or more backup items failed and remain eligible for focused retry.",
            f"Completed backup resource {resource_name} with retryable item failures",
            result=result,
        )
    else:
        state = _complete_backup_resource_checkpoint(
            job,
            state,
            settings,
            resource_name,
            result,
            f"Completed backup resource {resource_name}",
        )
    return result


def _execute_backup_schema_resource(job, state, settings, container_client, base_prefix, fernet, artifact):
    """Write an AI Search schema once and checkpoint it independently from documents."""
    resource_name = f"ai_search_schema:{artifact['index_name']}"
    existing_resource = get_backup_resource(state, resource_name)
    if is_backup_resource_completed(state, resource_name):
        return copy.deepcopy(existing_resource.get("result") or {})
    start_backup_resource(state, resource_name, "ai_search_schema")
    _assert_backup_job_lease(job)
    upload = _upload_json_artifact(
        container_client,
        f"{base_prefix}/ai_search/{artifact['index_name']}.schema.json",
        _get_search_schema(artifact["schema_file"]),
        fernet=fernet,
        backup_job=job,
        backup_settings=settings,
        heartbeat_message=f"Uploading AI Search schema backup for {artifact['index_name']}",
    )
    _assert_backup_job_lease(job)
    result = {
        "name": f"{artifact['name']}_schema",
        "type": "ai_search_schema",
        "index_name": artifact["index_name"],
        "status": "completed",
        **upload,
        "checkpoint_count": 1,
    }
    _complete_backup_resource_checkpoint(
        job,
        state,
        settings,
        resource_name,
        result,
        f"Completed schema backup for {artifact['index_name']}",
    )
    return result


def _execute_backup_search_resources(
    job,
    state,
    settings,
    container_client,
    base_prefix,
    fernet,
):
    """Export Search indexes as independently resumable, keyset-paged artifacts."""
    backup_plan = job.get("backup_plan") if isinstance(job.get("backup_plan"), dict) else {}
    worker_backup_plan = copy.deepcopy(backup_plan)
    worker_source_scope = _get_backup_source_scope(job)
    worker_backup_lineage_id = _build_backup_lineage_id(worker_backup_plan)
    worker_backup_job_id = _safe_text(job.get("id"))
    retry_count = _get_backup_search_retry_count(settings, backup_plan)
    configured_parallelism = _get_backup_search_parallel_operations(settings, backup_plan)
    clean_page_recovery_count = _safe_int(
        ((backup_plan.get("ai_search_execution") or {}).get("clean_page_recovery_count")),
        default=DATA_MANAGEMENT_SEARCH_BACKUP_CLEAN_PAGE_RECOVERY_COUNT,
        minimum=1,
        maximum=100,
    )
    active_parallelism = configured_parallelism
    clean_page_count = 0
    artifacts = []
    contexts = []

    def build_result(context, status, unavailable=False):
        elapsed_seconds = max(0.001, time.perf_counter() - context["started_at"])
        return {
            "name": context["artifact"]["name"],
            "type": "ai_search_documents",
            "index_name": context["artifact"]["index_name"],
            "status": status,
            "available": not unavailable,
            "integrity_status": "unavailable" if unavailable else "verified",
            "schema_fingerprint": context["schema_fingerprint"],
            "source_window": {
                "lower_bound_at": backup_plan.get("source_lower_bound_at"),
                "upper_bound_at": backup_plan.get("source_cutoff_at"),
                "upper_id_captured": bool(context["upper_id"]),
            },
            "concurrent_write_semantics": (
                "The upload_date window and upper id are immutable, but Azure AI Search "
                "does not provide a transactional snapshot; incompatible page changes fail integrity checks."
            ),
            "item_count": context["exported_count"],
            "skipped_count": context["skipped_count"],
            "failed_count": context["failed_count"],
            "source_read_count": context["source_read_count"],
            "bytes": context["bytes"],
            "page_count": context["page_count"],
            "checkpoint_count": context["checkpoint_count"],
            "retry_attempt_count": context["retry_attempt_count"],
            "throttle_count": context["throttle_count"],
            "throttle_delay_seconds": round(context["throttle_delay_seconds"], 3),
            "parallel_operations": configured_parallelism,
            "active_parallel_operations": active_parallelism,
            "elapsed_seconds": round(elapsed_seconds, 3),
            "records_per_second": round(context["exported_count"] / elapsed_seconds, 3),
            "bytes_per_second": round(context["bytes"] / elapsed_seconds, 3),
            "prefix": f"{base_prefix}/ai_search/{context['artifact']['index_name']}/pages/",
            "part_count": context["page_count"],
        }

    def fail_context(context, message):
        context["failed_count"] = max(1, context["failed_count"])
        _append_backup_warning(
            state,
            f"AI Search index {context['artifact']['index_name']} is unavailable: "
            f"{_sanitize_data_management_backup_text(message)[:300]}",
        )
        result = build_result(context, "warning", unavailable=True)
        _fail_backup_resource_checkpoint(
            job,
            state,
            settings,
            context["resource_name"],
            _sanitize_data_management_backup_text(message)[:500],
            f"Marked incomplete AI Search index {context['artifact']['index_name']} unavailable",
            result=result,
        )
        artifacts.append(result)

    for artifact in DATA_MANAGEMENT_SEARCH_ARTIFACTS:
        schema_resource_name = f"ai_search_schema:{artifact['index_name']}"
        resource_name = f"ai_search:{artifact['index_name']}"
        search_client = CLIENTS.get(artifact["client_key"])
        if search_client is None:
            warning = f"AI Search client '{artifact['name']}' was not initialized."
            _append_backup_warning(state, warning)
            for skipped_resource_name in (schema_resource_name, resource_name):
                if not is_backup_resource_completed(state, skipped_resource_name):
                    _skip_backup_resource_checkpoint(
                        job,
                        state,
                        settings,
                        skipped_resource_name,
                        warning,
                        f"Skipped unavailable AI Search resource {artifact['index_name']}",
                    )
            artifacts.append({
                "name": artifact["name"],
                "type": "ai_search_documents",
                "index_name": artifact["index_name"],
                "status": "skipped",
                "available": False,
                "warning": warning,
            })
            continue
        try:
            schema_metadata = _validate_backup_search_schema(artifact)
            schema_artifact = _execute_backup_schema_resource(
                job,
                state,
                settings,
                container_client,
                base_prefix,
                fernet,
                artifact,
            )
            schema_artifact["schema_fingerprint"] = schema_metadata["schema_fingerprint"]
            artifacts.append(schema_artifact)
        except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
            raise
        except Exception as exc:
            warning = (
                f"AI Search schema backup resource '{artifact['name']}' failed: "
                f"{_sanitize_data_management_backup_text(str(exc))[:300]}"
            )
            _append_backup_warning(state, warning)
            _fail_backup_resource_checkpoint(
                job,
                state,
                settings,
                schema_resource_name,
                warning,
                f"Recorded failed AI Search schema backup resource {artifact['index_name']}",
            )
            _fail_backup_resource_checkpoint(
                job,
                state,
                settings,
                resource_name,
                "AI Search document export is unavailable because schema validation failed.",
                f"Marked AI Search index {artifact['index_name']} unavailable after schema failure",
                result={
                    "name": artifact["name"],
                    "type": "ai_search_documents",
                    "index_name": artifact["index_name"],
                    "status": "warning",
                    "available": False,
                    "integrity_status": "unavailable",
                },
            )
            artifacts.append({
                "name": artifact["name"],
                "type": "ai_search_documents",
                "index_name": artifact["index_name"],
                "status": "warning",
                "available": False,
                "warning": warning,
            })
            continue

        _sync_backup_latest_item_state_from_manifest(job, resource_name)
        existing_resource = get_backup_resource(state, resource_name)
        if is_backup_resource_completed(state, resource_name):
            artifacts.append(copy.deepcopy(existing_resource.get("result") or {}))
            continue
        resource = start_backup_resource(state, resource_name, "ai_search_export")
        progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
        checkpoint = resource.get("checkpoint") if isinstance(resource.get("checkpoint"), dict) else {}
        context = {
            "artifact": copy.deepcopy(artifact),
            "search_client": search_client,
            "resource_name": resource_name,
            "schema_fingerprint": schema_metadata["schema_fingerprint"],
            "started_at": time.perf_counter(),
            "last_id": _safe_text(checkpoint.get("last_committed_id")),
            "upper_id": _safe_text(checkpoint.get("upper_id")),
            "next_page_number": _safe_int(checkpoint.get("next_page_number"), default=1, minimum=1),
            "exported_count": _safe_int(progress.get("item_count"), default=0, minimum=0),
            "skipped_count": _safe_int(progress.get("skipped_count"), default=0, minimum=0),
            "failed_count": _safe_int(progress.get("failed_count"), default=0, minimum=0),
            "source_read_count": _safe_int(progress.get("source_read_count"), default=0, minimum=0),
            "bytes": _safe_int(progress.get("bytes"), default=0, minimum=0),
            "page_count": _safe_int(progress.get("page_count"), default=0, minimum=0),
            "checkpoint_count": _safe_int(progress.get("checkpoint_count"), default=0, minimum=0),
            "retry_attempt_count": _safe_int(progress.get("retry_attempt_count"), default=0, minimum=0),
            "throttle_count": _safe_int(progress.get("throttle_count"), default=0, minimum=0),
            "throttle_delay_seconds": float(progress.get("throttle_delay_seconds") or 0.0),
            "recent_parts": list(checkpoint.get("recent_parts") or []),
            "done": False,
        }
        if not context["upper_id"]:
            try:
                capture = _capture_backup_search_upper_id(search_client, backup_plan, retry_count)
                context["upper_id"] = _safe_text(capture.get("upper_id"))
                context["retry_attempt_count"] += _safe_int(
                    capture.get("retry_attempt_count"), default=0, minimum=0
                )
                context["throttle_count"] += _safe_int(
                    capture.get("throttle_count"), default=0, minimum=0
                )
                context["throttle_delay_seconds"] += float(capture.get("retry_delay_seconds") or 0.0)
                initial_checkpoint = {
                    "schema_fingerprint": context["schema_fingerprint"],
                    "source_window": {
                        "lower_bound_at": backup_plan.get("source_lower_bound_at"),
                        "upper_bound_at": backup_plan.get("source_cutoff_at"),
                    },
                    "upper_id": context["upper_id"],
                    "last_committed_id": context["last_id"],
                    "next_page_number": context["next_page_number"],
                    "completed_page_count": context["page_count"],
                    "recent_parts": context["recent_parts"][-DATA_MANAGEMENT_BACKUP_MAX_RECENT_CHECKPOINTS:],
                }
                initial_progress = {
                    "item_count": context["exported_count"],
                    "skipped_count": context["skipped_count"],
                    "failed_count": context["failed_count"],
                    "source_read_count": context["source_read_count"],
                    "bytes": context["bytes"],
                    "page_count": context["page_count"],
                    "checkpoint_count": context["checkpoint_count"],
                    "retry_attempt_count": context["retry_attempt_count"],
                    "throttle_count": context["throttle_count"],
                    "throttle_delay_seconds": round(context["throttle_delay_seconds"], 3),
                    "parallel_operations": configured_parallelism,
                    "active_parallel_operations": active_parallelism,
                    "current_index": artifact["index_name"],
                    "current_page": context["next_page_number"],
                    "cursor_committed": bool(context["last_id"]),
                }
                _persist_backup_checkpoint(
                    job,
                    state,
                    settings,
                    resource_name,
                    initial_progress,
                    initial_checkpoint,
                    f"Captured immutable AI Search upper key for {artifact['index_name']}",
                )
            except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
                raise
            except Exception as exc:
                fail_context(context, f"AI Search upper key capture failed: {str(exc)}")
                continue
        if not context["upper_id"]:
            empty_result = build_result(context, "completed")
            _complete_backup_resource_checkpoint(
                job,
                state,
                settings,
                resource_name,
                empty_result,
                f"Completed empty AI Search index {artifact['index_name']}",
            )
            artifacts.append(empty_result)
            continue
        append_manifest, flush_manifest, manifest_buffer = _create_backup_manifest_writer(
            job.get("id"),
            resource_name,
        )
        context["append_manifest"] = append_manifest
        context["flush_manifest"] = flush_manifest
        context["manifest_buffer"] = manifest_buffer
        context["pending_latest_state_updates"] = []
        contexts.append(context)

    pending_by_future = {}
    next_schedule_index = 0
    with ThreadPoolExecutor(max_workers=configured_parallelism) as executor:
        while contexts or pending_by_future:
            while contexts and len(pending_by_future) < active_parallelism:
                next_schedule_index %= len(contexts)
                context = None
                for offset in range(len(contexts)):
                    candidate_index = (next_schedule_index + offset) % len(contexts)
                    candidate = contexts[candidate_index]
                    if not candidate.get("in_flight"):
                        context = candidate
                        next_schedule_index = (candidate_index + 1) % len(contexts)
                        break
                if context is None:
                    break
                context["in_flight"] = True
                pending_by_future[executor.submit(
                    _stage_backup_search_page,
                    container_client,
                    context["search_client"],
                    worker_source_scope,
                    worker_backup_lineage_id,
                    worker_backup_job_id,
                    context["resource_name"],
                    context["artifact"],
                    worker_backup_plan,
                    context["last_id"],
                    context["upper_id"],
                    context["next_page_number"],
                    base_prefix,
                    fernet,
                    retry_count,
                )] = context
            if not pending_by_future:
                break
            completed_futures, _pending = wait(
                set(pending_by_future),
                return_when=FIRST_COMPLETED,
            )
            for future in completed_futures:
                context = pending_by_future.pop(future)
                context["in_flight"] = False
                try:
                    page_result = future.result()
                except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
                    raise
                except Exception as exc:
                    status_code = _get_backup_exception_status_code(exc)
                    if status_code in {429, 503}:
                        active_parallelism = max(1, active_parallelism - 1)
                    fail_context(context, f"AI Search page read failed: {str(exc)}")
                    contexts.remove(context)
                    continue

                page_throttles = _safe_int(page_result.get("throttle_count"), default=0, minimum=0)
                context["retry_attempt_count"] += _safe_int(
                    page_result.get("retry_attempt_count"), default=0, minimum=0
                )
                context["throttle_count"] += page_throttles
                context["throttle_delay_seconds"] += float(page_result.get("retry_delay_seconds") or 0.0)
                if page_throttles:
                    active_parallelism = max(1, active_parallelism - 1)
                    clean_page_count = 0
                else:
                    clean_page_count += 1
                    if (
                        clean_page_count >= clean_page_recovery_count and
                        active_parallelism < configured_parallelism
                    ):
                        active_parallelism += 1
                        clean_page_count = 0
                if page_result.get("status") != "succeeded":
                    fail_context(
                        context,
                        _safe_text(page_result.get("error")) or "AI Search page artifact upload failed.",
                    )
                    contexts.remove(context)
                    continue

                documents = page_result.get("documents") or []
                context["source_read_count"] += len(documents)
                if not documents:
                    result = build_result(context, "completed")
                    _complete_backup_resource_checkpoint(
                        job,
                        state,
                        settings,
                        context["resource_name"],
                        result,
                        f"Completed AI Search index {context['artifact']['index_name']}",
                    )
                    artifacts.append(result)
                    contexts.remove(context)
                    continue

                upload = page_result.get("upload") if isinstance(page_result.get("upload"), dict) else {}
                checkpoint_id = (
                    f"{job.get('id')}:{_safe_job_item_id_part(context['resource_name'])}:"
                    f"page-{context['next_page_number']:06d}"
                )
                for source_item, latest_state in page_result.get("skipped_items") or []:
                    context["skipped_count"] += 1
                    context["append_manifest"](_build_backup_manifest_entry(
                        job,
                        "ai_search",
                        context["resource_name"],
                        source_item,
                        "skipped",
                        artifact_checkpoint_id=_safe_text((latest_state or {}).get("artifact_checkpoint_id")),
                        artifact_path=_safe_text((latest_state or {}).get("artifact_path")),
                        skip_summary="Latest successful backup state matches the source version.",
                    ))
                    _queue_backup_latest_item_state_update(
                        context["pending_latest_state_updates"],
                        source_item,
                        "skipped",
                        checkpoint_id=_safe_text((latest_state or {}).get("artifact_checkpoint_id")),
                        artifact_path=_safe_text((latest_state or {}).get("artifact_path")),
                        skip_summary="Latest successful backup state matches the source version.",
                    )
                for source_item in page_result.get("export_items") or []:
                    context["append_manifest"](_build_backup_manifest_entry(
                        job,
                        "ai_search",
                        context["resource_name"],
                        source_item,
                        "succeeded",
                        artifact_checkpoint_id=checkpoint_id,
                        artifact_path=upload.get("path"),
                        bytes=upload.get("bytes"),
                    ))
                    _queue_backup_latest_item_state_update(
                        context["pending_latest_state_updates"],
                        source_item,
                        "succeeded",
                        checkpoint_id=checkpoint_id,
                        artifact_path=upload.get("path"),
                    )
                context["exported_count"] += len(page_result.get("export_items") or [])
                context["bytes"] += _safe_int(upload.get("bytes"), default=0, minimum=0)
                context["page_count"] += 1
                context["checkpoint_count"] += 1
                context["last_id"] = documents[-1]["id"]
                context["recent_parts"].append({
                    "page_number": context["next_page_number"],
                    "artifact_path": _safe_text(upload.get("path")),
                })
                del context["recent_parts"][:-DATA_MANAGEMENT_BACKUP_MAX_RECENT_CHECKPOINTS]
                context["next_page_number"] += 1
                context["flush_manifest"]()
                checkpoint = {
                    "schema_fingerprint": context["schema_fingerprint"],
                    "source_window": {
                        "lower_bound_at": backup_plan.get("source_lower_bound_at"),
                        "upper_bound_at": backup_plan.get("source_cutoff_at"),
                    },
                    "upper_id": context["upper_id"],
                    "last_committed_id": context["last_id"],
                    "next_page_number": context["next_page_number"],
                    "completed_page_count": context["page_count"],
                    "recent_parts": context["recent_parts"],
                }
                progress = {
                    "item_count": context["exported_count"],
                    "skipped_count": context["skipped_count"],
                    "failed_count": context["failed_count"],
                    "source_read_count": context["source_read_count"],
                    "bytes": context["bytes"],
                    "page_count": context["page_count"],
                    "checkpoint_count": context["checkpoint_count"],
                    "retry_attempt_count": context["retry_attempt_count"],
                    "throttle_count": context["throttle_count"],
                    "throttle_delay_seconds": round(context["throttle_delay_seconds"], 3),
                    "parallel_operations": configured_parallelism,
                    "active_parallel_operations": active_parallelism,
                    "current_index": context["artifact"]["index_name"],
                    "current_page": context["next_page_number"] - 1,
                    "cursor_committed": True,
                }
                _persist_backup_checkpoint(
                    job,
                    state,
                    settings,
                    context["resource_name"],
                    progress,
                    checkpoint,
                    f"Checkpointed AI Search page for {context['artifact']['index_name']}",
                )
                _flush_backup_latest_item_state_updates(
                    job,
                    "ai_search",
                    context["resource_name"],
                    context["pending_latest_state_updates"],
                )
    return artifacts


def _execute_backup_source_blob_resource(
    job,
    state,
    settings,
    container_client,
    base_prefix,
    fernet,
    source_container_client,
    source_container_name,
):
    """Transfer source blobs concurrently while one coordinator commits checkpoints."""
    resource_name = f"source_blobs:{source_container_name}"
    _sync_backup_latest_item_state_from_manifest(job, resource_name)
    existing_resource = get_backup_resource(state, resource_name)
    if is_backup_resource_completed(state, resource_name):
        return copy.deepcopy(existing_resource.get("result") or {})
    resource = start_backup_resource(state, resource_name, "source_blobs")
    previous_progress = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
    previous_checkpoint = resource.get("checkpoint") if isinstance(resource.get("checkpoint"), dict) else {}
    copied_count = 0
    reused_count = 0
    skipped_count = 0
    failed_count = 0
    byte_count = 0
    artifact_byte_count = 0
    checkpoint_count = _safe_int(previous_progress.get("checkpoint_count"), default=0, minimum=0)
    source_read_count = _safe_int(
        previous_progress.get("source_read_count"),
        default=0,
        minimum=0,
    )
    retry_attempt_count = _safe_int(
        previous_progress.get("retry_attempt_count"),
        default=0,
        minimum=0,
    )
    throttle_count = _safe_int(
        previous_progress.get("throttle_count"),
        default=0,
        minimum=0,
    )
    throttle_delay_seconds = float(previous_progress.get("throttle_delay_seconds") or 0.0)
    batch_number = _safe_int(previous_checkpoint.get("next_batch_number"), default=1, minimum=1)
    backup_plan = job.get("backup_plan") if isinstance(job.get("backup_plan"), dict) else {}
    configured_parallelism = _get_backup_blob_parallel_operations(settings, backup_plan)
    active_parallelism = configured_parallelism
    chunk_size_bytes = _get_backup_blob_chunk_size_bytes(settings, backup_plan)
    retry_count = _get_backup_blob_retry_count(settings, backup_plan)
    clean_transfer_count = 0
    current_files = set()
    failure_reason_counts = {}
    started_at = time.perf_counter()
    cancel_event = Event()
    append_manifest, flush_manifest, manifest_buffer = _create_backup_manifest_writer(
        job.get("id"),
        resource_name,
    )
    pending_latest_state_updates = []
    last_persist_at = time.monotonic()

    def persist(message):
        nonlocal state, previous_checkpoint, last_persist_at
        _assert_backup_job_lease(job)
        last_persist_at = time.monotonic()
        if manifest_buffer:
            flush_manifest()
        elapsed_seconds = max(0.001, time.perf_counter() - started_at)
        progress = {
            "processed_count": copied_count + skipped_count + failed_count,
            "blob_count": copied_count,
            "reused_count": reused_count,
            "skipped_count": skipped_count,
            "failed_count": failed_count,
            "bytes": byte_count,
            "artifact_bytes": artifact_byte_count,
            "checkpoint_count": checkpoint_count,
            "source_read_count": source_read_count,
            "retry_attempt_count": retry_attempt_count,
            "throttle_count": throttle_count,
            "throttle_delay_seconds": round(throttle_delay_seconds, 3),
            "parallel_operations": configured_parallelism,
            "active_parallel_operations": active_parallelism,
            "chunk_size_bytes": chunk_size_bytes,
            "in_flight_count": len(current_files),
            "current_file": sorted(current_files)[0] if current_files else "",
            "elapsed_seconds": round(elapsed_seconds, 3),
            "bytes_per_second": round(byte_count / elapsed_seconds, 3),
        }
        state = _persist_backup_checkpoint(
            job,
            state,
            settings,
            resource_name,
            progress,
            previous_checkpoint,
            message,
        )
        _flush_backup_latest_item_state_updates(
            job,
            "source_blobs",
            resource_name,
            pending_latest_state_updates,
        )

    def maybe_persist(message):
        """Checkpoint on batch or interval so each transfer is not its own Cosmos write."""
        if (
            len(manifest_buffer) >= DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE or
            time.monotonic() - last_persist_at >= DATA_MANAGEMENT_BACKUP_CHECKPOINT_INTERVAL_SECONDS
        ):
            persist(message)
        else:
            _assert_backup_job_lease(job)

    def record_skipped(source_item, latest_state):
        nonlocal skipped_count
        skipped_count += 1
        skip_summary = "Latest successful backup state matches the source version."
        _append_backup_state_summary(state, "skipped_items", {
            "service": "source_blobs",
            "resource_name": resource_name,
            "source_identity": source_item["source_identity"],
            "skip_summary": skip_summary,
        })
        append_manifest(_build_backup_manifest_entry(
            job,
            "source_blobs",
            resource_name,
            source_item,
            "skipped",
            skip_summary=skip_summary,
        ))
        _queue_backup_latest_item_state_update(
            pending_latest_state_updates,
            source_item,
            "skipped",
            checkpoint_id=_safe_text((latest_state or {}).get("artifact_checkpoint_id")),
            artifact_path=_safe_text((latest_state or {}).get("artifact_path")),
            skip_summary=skip_summary,
        )

    def next_transfer_candidate(source_iterator):
        nonlocal source_read_count
        while True:
            blob_properties = next(source_iterator)
            blob_name = _safe_text(_get_backup_blob_property(blob_properties, "name"))
            if not blob_name:
                continue
            source_read_count += 1
            source_item = _build_backup_blob_source_item(
                source_container_name,
                blob_name,
                blob_properties,
            )
            if not _is_backup_value_within_cutoff(
                source_item.get("last_modified"),
                backup_plan.get("source_cutoff_at"),
            ):
                continue
            latest_state = _read_backup_latest_item_state(
                _get_backup_source_scope(job),
                _build_backup_lineage_id(backup_plan),
                "source_blobs",
                resource_name,
                source_item["source_identity"],
            )
            if not _is_backup_item_due_for_export(
                backup_plan,
                latest_state,
                source_item["source_version"],
                backup_job_id=job.get("id"),
            ):
                if (
                    _safe_text((latest_state or {}).get("job_id")) ==
                    _safe_text(job.get("id")) and
                    _safe_text((latest_state or {}).get("status")).lower() == "succeeded"
                ):
                    return {
                        "blob_name": blob_name,
                        "source_item": source_item,
                        "target_blob_name": (
                            f"{base_prefix}/source_blobs/{source_container_name}/{blob_name}"
                        ),
                    }
                record_skipped(source_item, latest_state)
                if len(manifest_buffer) >= DATA_MANAGEMENT_BACKUP_MANIFEST_BATCH_SIZE:
                    persist(f"Checkpointed unchanged source blobs for {source_container_name}")
                continue
            return {
                "blob_name": blob_name,
                "source_item": source_item,
                "target_blob_name": (
                    f"{base_prefix}/source_blobs/{source_container_name}/{blob_name}"
                ),
            }

    def record_transfer_result(candidate, transfer_result):
        nonlocal copied_count, reused_count, failed_count, byte_count
        nonlocal artifact_byte_count, checkpoint_count, batch_number
        nonlocal previous_checkpoint, retry_attempt_count, throttle_count
        nonlocal throttle_delay_seconds, active_parallelism, clean_transfer_count
        source_item = candidate["source_item"]
        artifact_path = _safe_text(transfer_result.get("artifact_path"))
        result_status = _safe_text(transfer_result.get("status")).lower()
        retry_attempt_count += _safe_int(
            transfer_result.get("retry_attempt_count"),
            default=0,
            minimum=0,
        )
        result_throttles = _safe_int(
            transfer_result.get("throttle_count"),
            default=0,
            minimum=0,
        )
        throttle_count += result_throttles
        throttle_delay_seconds += float(
            transfer_result.get("throttle_delay_seconds") or 0.0
        )
        if result_throttles:
            active_parallelism = max(1, active_parallelism // 2)
            clean_transfer_count = 0
        else:
            clean_transfer_count += 1
            if (
                active_parallelism < configured_parallelism and
                clean_transfer_count >= DATA_MANAGEMENT_BLOB_BACKUP_CLEAN_TRANSFER_RECOVERY_COUNT
            ):
                active_parallelism += 1
                clean_transfer_count = 0

        checkpoint_id = _build_backup_checkpoint_id(job, resource_name, batch_number)
        if result_status in {"succeeded", "reused"}:
            copied_count += 1
            if result_status == "reused":
                reused_count += 1
            source_bytes = _safe_int(
                transfer_result.get("source_bytes"),
                default=0,
                minimum=0,
            )
            artifact_bytes = _safe_int(
                transfer_result.get("artifact_bytes"),
                default=0,
                minimum=0,
            )
            byte_count += source_bytes
            artifact_byte_count += artifact_bytes
            append_manifest(_build_backup_manifest_entry(
                job,
                "source_blobs",
                resource_name,
                source_item,
                "succeeded",
                artifact_checkpoint_id=checkpoint_id,
                artifact_path=artifact_path,
                bytes=source_bytes,
                source_etag=source_item.get("source_etag"),
                source_last_modified=source_item.get("last_modified"),
                source_bytes=source_bytes,
                artifact_bytes=artifact_bytes,
                target_etag=transfer_result.get("target_etag"),
                retry_attempt_count=transfer_result.get("retry_attempt_count"),
                throttle_count=transfer_result.get("throttle_count"),
                transfer_format=transfer_result.get("transfer_format"),
            ))
            _queue_backup_latest_item_state_update(
                pending_latest_state_updates,
                source_item,
                "succeeded",
                checkpoint_id=checkpoint_id,
                artifact_path=artifact_path,
            )
        else:
            failed_count += 1
            failure_summary = (
                _sanitize_data_management_backup_text(
                    transfer_result.get("failure_summary")
                ) or
                "Source blob transfer failed."
            )
            _record_backup_failure_reason(failure_reason_counts, failure_summary)
            if failed_count == 1:
                log_event(
                    "[DATA_MANAGEMENT] Source blob backup item failed.",
                    {
                        "job_id": job.get("id"),
                        "resource": resource_name,
                        "container": source_container_name,
                        "failure_summary": failure_summary,
                        "retry_attempt_count": transfer_result.get("retry_attempt_count"),
                        "throttle_count": transfer_result.get("throttle_count"),
                    },
                    level=logging.WARNING,
                )
            _append_backup_state_summary(state, "failed_items", {
                "service": "source_blobs",
                "resource_name": resource_name,
                "source_identity": source_item["source_identity"],
                "failure_summary": failure_summary,
            })
            append_manifest(_build_backup_manifest_entry(
                job,
                "source_blobs",
                resource_name,
                source_item,
                "failed",
                artifact_path=artifact_path,
                source_etag=source_item.get("source_etag"),
                source_last_modified=source_item.get("last_modified"),
                source_bytes=source_item.get("source_size"),
                retry_attempt_count=transfer_result.get("retry_attempt_count"),
                throttle_count=transfer_result.get("throttle_count"),
                transfer_format=transfer_result.get("transfer_format"),
                failure_summary=failure_summary,
            ))
            _queue_backup_latest_item_state_update(
                pending_latest_state_updates,
                source_item,
                "failed",
                failure_summary=failure_summary,
            )
        checkpoint_count += 1
        previous_checkpoint = _build_backup_checkpoint_summary(
            previous_checkpoint,
            batch_number,
            artifact_path,
        )
        batch_number += 1
        maybe_persist(f"Checkpointed source blob backup for {source_container_name}")

    try:
        source_iterator = iter(source_container_client.list_blobs())
        source_exhausted = False
        in_flight = {}
        last_heartbeat_at = time.monotonic()
        with ThreadPoolExecutor(max_workers=configured_parallelism) as executor:
            try:
                while not source_exhausted or in_flight:
                    while not source_exhausted and len(in_flight) < active_parallelism:
                        _assert_backup_job_lease(job)
                        try:
                            candidate = next_transfer_candidate(source_iterator)
                        except StopIteration:
                            source_exhausted = True
                            break
                        current_files.add(candidate["source_item"]["source_identity"])
                        future = executor.submit(
                            _run_backup_source_blob_transfer,
                            container_client,
                            source_container_client.get_blob_client(candidate["blob_name"]),
                            candidate["target_blob_name"],
                            candidate["source_item"],
                            fernet,
                            job,
                            chunk_size_bytes,
                            retry_count,
                            cancel_event,
                        )
                        in_flight[future] = candidate
                    if not in_flight:
                        continue
                    completed, _ = wait(
                        tuple(in_flight),
                        timeout=DATA_MANAGEMENT_BACKUP_HEARTBEAT_POLL_SECONDS,
                        return_when=FIRST_COMPLETED,
                    )
                    if not completed:
                        if (
                            time.monotonic() - last_heartbeat_at >=
                            DATA_MANAGEMENT_BACKUP_HEARTBEAT_INTERVAL_SECONDS
                        ):
                            _persist_backup_heartbeat(
                                job,
                                settings,
                                f"Transferring source blobs for {source_container_name}",
                            )
                            last_heartbeat_at = time.monotonic()
                        else:
                            _assert_backup_job_lease(job)
                        continue
                    for future in completed:
                        candidate = in_flight.pop(future)
                        current_files.discard(candidate["source_item"]["source_identity"])
                        transfer_result = future.result()
                        record_transfer_result(candidate, transfer_result)
            except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
                cancel_event.set()
                raise
    except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
        cancel_event.set()
        raise
    except Exception as exc:
        cancel_event.set()
        if not _can_skip_unused_screening_container(job, source_container_name, source_read_count, exc):
            failed_count += 1
            failure_summary = (
                _sanitize_data_management_backup_text(str(exc)) or
                "Source blob enumeration failed."
            )
            _record_backup_failure_reason(failure_reason_counts, failure_summary)
            log_event(
                "[DATA_MANAGEMENT] Source blob backup enumeration failed.",
                {
                    "job_id": job.get("id"),
                    "resource": resource_name,
                    "container": source_container_name,
                    "failure_summary": failure_summary,
                },
                level=logging.WARNING,
            )
            _append_backup_state_summary(state, "failed_items", {
                "service": "source_blobs",
                "resource_name": resource_name,
                "failure_summary": failure_summary,
            })

    if failed_count:
        log_event(
            "[DATA_MANAGEMENT] Source blob backup completed with failures.",
            {
                "job_id": job.get("id"),
                "resource": resource_name,
                "container": source_container_name,
                "failed_count": failed_count,
                "copied_count": copied_count,
                "skipped_count": skipped_count,
                "source_read_count": source_read_count,
                "failure_reasons": _summarize_backup_failure_reasons(failure_reason_counts),
            },
            level=logging.WARNING,
        )

    if manifest_buffer or pending_latest_state_updates:
        persist(f"Finalized source blob checkpoints for {source_container_name}")
    elapsed_seconds = max(0.001, time.perf_counter() - started_at)
    result = {
        "name": source_container_name,
        "type": "source_blob_container",
        "container_name": source_container_name,
        "status": "warning" if failed_count else "completed",
        "blob_count": copied_count,
        "reused_count": reused_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "bytes": byte_count,
        "artifact_bytes": artifact_byte_count,
        "encrypted": bool(fernet),
        "transfer_format": (
            DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_FORMAT
            if fernet else DATA_MANAGEMENT_BLOB_BACKUP_RAW_FORMAT
        ),
        "prefix": f"{base_prefix}/source_blobs/{source_container_name}/",
        "checkpoint_count": checkpoint_count,
        "source_read_count": source_read_count,
        "retry_attempt_count": retry_attempt_count,
        "throttle_count": throttle_count,
        "throttle_delay_seconds": round(throttle_delay_seconds, 3),
        "parallel_operations": configured_parallelism,
        "active_parallel_operations": active_parallelism,
        "chunk_size_bytes": chunk_size_bytes,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "bytes_per_second": round(byte_count / elapsed_seconds, 3),
    }
    if failed_count:
        _fail_backup_resource_checkpoint(
            job,
            state,
            settings,
            resource_name,
            "One or more source blobs failed and remain eligible for focused retry.",
            f"Completed source blob backup for {source_container_name} with retryable failures",
            result=result,
        )
    else:
        _complete_backup_resource_checkpoint(
            job,
            state,
            settings,
            resource_name,
            result,
            f"Completed source blob backup for {source_container_name}",
        )
    return result


def _execute_backup_cosmos_resources(
    job,
    backup_state,
    settings,
    backup_plan,
    container_client,
    base_prefix,
    fernet,
):
    """Run source Cosmos exports under one fenced capacity and checkpoint lifecycle."""
    artifacts = []
    restore_warnings = []
    capacity_attempted = False
    try:
        if _safe_bool(
            ((backup_plan.get("cosmos_execution") or {}).get("temporary_source_ru_enabled")),
            False,
        ):
            capacity_attempted = True
            _apply_temporary_backup_source_capacity(
                job,
                backup_state,
                settings,
                backup_plan,
            )
        for artifact in data_management_cosmos_artifacts():
            resource_name = f"cosmos:{artifact['name']}"
            if is_backup_resource_completed(backup_state, resource_name):
                existing_resource = get_backup_resource(backup_state, resource_name)
                artifacts.append(copy.deepcopy(existing_resource.get("result") or {}))
                continue
            source_container = getattr(app_config, artifact["container_attr"], None)
            if source_container is None:
                warning = f"Cosmos container '{artifact['name']}' was not initialized."
                _append_backup_warning(backup_state, warning)
                _skip_backup_resource_checkpoint(
                    job,
                    backup_state,
                    settings,
                    resource_name,
                    warning,
                    f"Skipped unavailable Cosmos container {artifact['name']}",
                )
                artifacts.append({
                    "name": artifact["name"],
                    "type": "cosmos_container",
                    "status": "skipped",
                    "warning": warning,
                })
                continue
            try:
                artifacts.append(_execute_parallel_backup_cosmos_resource(
                    job,
                    backup_state,
                    settings,
                    container_client,
                    base_prefix,
                    fernet,
                    resource_name,
                    {
                        "name": artifact["name"],
                        "type": "cosmos_container",
                        "category": artifact["category"],
                        "container_name": getattr(
                            app_config,
                            artifact["container_name_attr"],
                            artifact["name"],
                        ),
                        "partition_key_path": artifact["partition_key_path"],
                        "partial_since_epoch": None,
                    },
                    source_container,
                    artifact,
                ))
            except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
                raise
            except Exception as exc:
                log_event(
                    "[DATA_MANAGEMENT] Cosmos backup resource failed.",
                    {"job_id": job.get("id"), "resource": artifact["name"], "error": str(exc)},
                    level=logging.WARNING,
                )
                warning = f"Cosmos backup resource '{artifact['name']}' failed."
                _append_backup_warning(backup_state, warning)
                _fail_backup_resource_checkpoint(
                    job,
                    backup_state,
                    settings,
                    resource_name,
                    "Cosmos backup resource failed.",
                    f"Recorded failed Cosmos backup resource {artifact['name']}",
                )
                artifacts.append({
                    "name": artifact["name"],
                    "type": "cosmos_container",
                    "status": "warning",
                    "warning": warning,
                })
    finally:
        source_capacity = (
            backup_state.get("source_capacity")
            if isinstance(backup_state.get("source_capacity"), dict) else {}
        )
        if capacity_attempted or source_capacity.get("restore_pending"):
            try:
                restore_warnings, _ = _restore_temporary_backup_source_capacity(
                    job,
                    backup_state,
                    settings,
                    allow_cancel_requested=True,
                )
            except DataManagementBackupLeaseLostError:
                raise
            except Exception as exc:
                restore_warnings = [
                    f"Failed to restore temporary source Cosmos capacity: {str(exc)[:300]}"
                ]
            for warning in restore_warnings:
                _append_backup_warning(backup_state, warning)

    source_capacity = (
        backup_state.get("source_capacity")
        if isinstance(backup_state.get("source_capacity"), dict) else {}
    )
    if source_capacity.get("restore_pending"):
        raise RuntimeError(
            "Source Cosmos capacity restoration remains pending. Retry the backup to restore the recorded capacity snapshot."
        )
    return artifacts


def _append_restore_warning(state, warning):
    """Keep restore warning text bounded in durable job state."""
    if not isinstance(state, dict):
        return
    warnings = state.setdefault("warnings", [])
    if not isinstance(warnings, list):
        warnings = []
        state["warnings"] = warnings
    safe_warning = _sanitize_data_management_backup_text(warning)
    if safe_warning:
        warnings.append(safe_warning)
    del warnings[:-DATA_MANAGEMENT_BACKUP_MAX_PUBLIC_ITEM_SUMMARIES]


def _update_restore_state_totals(state):
    totals = {
        "processed_count": 0,
        "copied_count": 0,
        "created_count": 0,
        "updated_count": 0,
        "skipped_count": 0,
        "failed_count": 0,
        "collision_count": 0,
        "bytes": 0,
        "checkpoint_count": 0,
    }
    for resource in (state.get("resources") or {}).values():
        if not isinstance(resource, dict):
            continue
        metrics = resource.get("progress") if isinstance(resource.get("progress"), dict) else {}
        if isinstance(resource.get("result"), dict):
            metrics = {**metrics, **resource["result"]}
        totals["processed_count"] += _safe_int(metrics.get("processed_count"), default=0, minimum=0)
        totals["copied_count"] += _safe_int(metrics.get("copied_count"), default=0, minimum=0)
        totals["created_count"] += _safe_int(metrics.get("created_count"), default=0, minimum=0)
        totals["updated_count"] += _safe_int(metrics.get("updated_count"), default=0, minimum=0)
        totals["skipped_count"] += _safe_int(metrics.get("skipped_count"), default=0, minimum=0)
        totals["failed_count"] += _safe_int(metrics.get("failed_count"), default=0, minimum=0)
        totals["collision_count"] += _safe_int(metrics.get("collision_count"), default=0, minimum=0)
        totals["bytes"] += _safe_int(metrics.get("bytes"), default=0, minimum=0)
        totals["checkpoint_count"] += _safe_int(metrics.get("checkpoint_count"), default=0, minimum=0)
    state["totals"] = totals
    return totals


def _persist_restore_state(job, state, settings, message, allow_cancel_requested=False):
    """Persist restore-level phase changes and renew the fenced job lease."""
    _assert_restore_job_lease(job, allow_cancel_requested=allow_cancel_requested)
    _update_restore_state_totals(state)
    now = _now_utc()
    state["updated_at"] = now.isoformat()
    job.update({
        "restore_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    saved_state = job.get("restore_state") if isinstance(job.get("restore_state"), dict) else state
    if saved_state is not state:
        state.clear()
        state.update(copy.deepcopy(saved_state))
    return state


def _persist_restore_checkpoint(job, state, settings, resource_name, progress, checkpoint, message):
    """Persist bounded restore resource progress."""
    _assert_restore_job_lease(job)
    update_restore_resource(state, resource_name, progress, checkpoint=checkpoint)
    _update_restore_state_totals(state)
    now = _now_utc()
    state["last_progress_at"] = now.isoformat()
    job.update({
        "restore_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "last_progress_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    saved_state = job.get("restore_state") if isinstance(job.get("restore_state"), dict) else state
    if saved_state is not state:
        state.clear()
        state.update(copy.deepcopy(saved_state))
    return state


def _complete_restore_resource_checkpoint(job, state, settings, resource_name, result, message):
    _assert_restore_job_lease(job)
    complete_restore_resource(state, resource_name, result=result)
    _update_restore_state_totals(state)
    now = _now_utc()
    state["last_progress_at"] = now.isoformat()
    job.update({
        "restore_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "last_progress_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    return state


def _fail_restore_resource_checkpoint(job, state, settings, resource_name, error_message, message, result=None):
    _assert_restore_job_lease(job)
    resource = fail_restore_resource(state, resource_name, _sanitize_data_management_backup_text(error_message))
    if isinstance(result, dict):
        resource["result"] = copy.deepcopy(result)
    _update_restore_state_totals(state)
    now = _now_utc()
    job.update({
        "restore_state": state,
        "updated_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "last_progress_at": now.isoformat(),
        "lease_expires_at": (
            now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
        ).isoformat(),
        "last_message": _safe_text(message),
    })
    _save_data_management_job(job)
    return state


def _restore_policy_allows_overwrite(restore_plan):
    return _safe_text(restore_plan.get("restore_policy")) == DATA_MANAGEMENT_RESTORE_POLICY_OVERWRITE


def _restore_cosmos_source_identity(document, artifact):
    container_name = _safe_text(getattr(app_config, artifact["container_name_attr"], artifact["name"]))
    return _build_backup_source_identity(
        "cosmos",
        container_name,
        (document or {}).get("id"),
        _get_document_path_value(document, artifact["partition_key_path"]),
    )


def _restore_search_source_identity(document, artifact):
    return _build_backup_source_identity(
        "ai_search",
        artifact["index_name"],
        (document or {}).get("id"),
    )


def _group_restore_entries_by_resource(backup_job_id, service):
    grouped = {}
    for entry in _iter_backup_manifest_entries(backup_job_id, service=service):
        grouped.setdefault(_safe_text(entry.get("resource_name")), []).append(entry)
    return grouped


def _iter_restore_records_from_entries(
    container_client,
    entries,
    fernet,
    identity_builder,
):
    entries_by_artifact = {}
    for entry in entries:
        entries_by_artifact.setdefault(_safe_text(entry.get("artifact_path")), set()).add(
            _safe_text(entry.get("source_identity"))
        )
    yielded = set()
    for artifact_path, expected_identities in entries_by_artifact.items():
        for record in _iter_backup_jsonl_artifact(container_client, artifact_path, fernet=fernet):
            source_identity = _safe_text(identity_builder(record))
            if source_identity not in expected_identities or source_identity in yielded:
                continue
            yielded.add(source_identity)
            yield record


def _execute_restore_cosmos_resources(job, state, settings, restore_plan, container_client, fernet):
    if not restore_plan.get("include_cosmos"):
        return [{
            "name": "cosmos",
            "type": "cosmos_restore",
            "status": "skipped",
            "warning": "Cosmos DB restore is disabled for this job.",
        }]
    target_database = _get_target_cosmos_database(settings)
    refuse_groups_being_archived = _groups_being_archived_guard(settings)
    artifacts = []
    overwrite = _restore_policy_allows_overwrite(restore_plan)
    grouped_entries = _group_restore_entries_by_resource(restore_plan["source_backup_id"], "cosmos")
    for resource_name, entries in grouped_entries.items():
        artifact = _get_restore_cosmos_artifact_by_resource(resource_name)
        if not artifact:
            continue
        if is_restore_resource_completed(state, resource_name):
            resource = state.get("resources", {}).get(resource_name) or {}
            artifacts.append(copy.deepcopy(resource.get("result") or {}))
            continue
        start_restore_resource(state, resource_name, "cosmos_restore")
        target_container_name = getattr(app_config, artifact["container_name_attr"], artifact["name"])
        target_container = _get_target_cosmos_container(
            target_database,
            target_container_name,
            artifact["partition_key_path"],
        )
        result = {
            "name": artifact["name"],
            "type": "cosmos_restore",
            "container_name": target_container_name,
            "partition_key_path": artifact["partition_key_path"],
            "status": "completed",
            "processed_count": 0,
            "copied_count": 0,
            "created_count": 0,
            "updated_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
            "collision_count": 0,
            "bytes": 0,
            "checkpoint_count": 0,
        }
        try:
            for record in _iter_restore_records_from_entries(
                container_client,
                entries,
                fernet,
                lambda document, artifact=artifact: _restore_cosmos_source_identity(document, artifact),
            ):
                _assert_restore_job_lease(job)
                refuse_groups_being_archived()
                result["processed_count"] += 1
                result["bytes"] += len(json.dumps(record, default=_json_default).encode("utf-8"))
                if is_live_m365_authorization(record):
                    result["skipped_count"] += 1
                    result["excluded_m365_authorizations"] = result.get("excluded_m365_authorizations", 0) + 1
                    log_event("[AUTH] Restored Microsoft 365 authority requires fresh authorization.", debug_only=True)
                    continue
                record = strip_m365_runtime_references(record, log_event=log_event)
                document_id = _safe_text((record or {}).get("id"))
                partition_key = _get_document_path_value(record, artifact["partition_key_path"])
                if not document_id or partition_key is None:
                    result["failed_count"] += 1
                    continue
                if overwrite:
                    previous_document = None
                    if artifact.get("category") == "documents":
                        previous_document = _get_target_cosmos_document(
                            target_container, record, artifact["partition_key_path"],
                        )
                        if previous_document is None and artifact["name"] in {
                            "personal_documents", "group_documents", "public_documents",
                        } and artifact["partition_key_path"] != "/id":
                            # Historical backup inventories used scope partition
                            # paths, while application document containers use /id.
                            previous_document = _get_target_cosmos_document(target_container, record, "/id")
                    if "content_screening" in record or (
                        isinstance(previous_document, dict) and "content_screening" in previous_document
                    ):
                        record = preserve_screening_on_transfer(
                            record, operation="restore", previous_document=previous_document,
                        )
                        if previous_document is None:
                            target_container.create_item(record)
                        else:
                            target_container.replace_item(
                                item=document_id, body=record, etag=previous_document.get("_etag"),
                                match_condition=MatchConditions.IfNotModified,
                            )
                    else:
                        target_container.upsert_item(preserve_screening_on_transfer(record, operation="restore"))
                    result["updated_count"] += 1
                else:
                    try:
                        target_container.create_item(preserve_screening_on_transfer(record, operation="restore"))
                        result["created_count"] += 1
                    except Exception as exc:
                        if getattr(exc, "status_code", None) == 409:
                            result["collision_count"] += 1
                            result["skipped_count"] += 1
                            continue
                        raise
                result["copied_count"] += 1
                if result["processed_count"] % DATA_MANAGEMENT_RESTORE_BATCH_SIZE == 0:
                    result["checkpoint_count"] += 1
                    _persist_restore_checkpoint(
                        job,
                        state,
                        settings,
                        resource_name,
                        result,
                        {"processed_count": result["processed_count"]},
                        f"Restored Cosmos records for {target_container_name}",
                    )
            result["checkpoint_count"] += 1
            if result["failed_count"] or result["collision_count"]:
                result["status"] = "warning"
            _complete_restore_resource_checkpoint(
                job,
                state,
                settings,
                resource_name,
                result,
                f"Completed Cosmos restore for {target_container_name}",
            )
        except (
            DataManagementRestoreCanceledError, DataManagementRestoreLeaseLostError,
            DataManagementArchivingGroupsError,
        ):
            raise
        except Exception as exc:
            result["status"] = "warning"
            result["failed_count"] += 1
            _append_restore_warning(state, f"Cosmos restore failed for {target_container_name}: {str(exc)[:300]}")
            _fail_restore_resource_checkpoint(
                job,
                state,
                settings,
                resource_name,
                str(exc),
                f"Recorded failed Cosmos restore for {target_container_name}",
                result=result,
            )
        artifacts.append(result)
    return artifacts


def _execute_restore_search_resources(job, state, settings, restore_plan, container_client, fernet):
    if not restore_plan.get("include_ai_search"):
        return [{
            "name": "ai_search",
            "type": "ai_search_restore",
            "status": "skipped",
            "warning": "AI Search restore is disabled for this job.",
        }]
    refuse_groups_being_archived = _groups_being_archived_guard(settings)
    artifacts = []
    overwrite = _restore_policy_allows_overwrite(restore_plan)
    grouped_entries = _group_restore_entries_by_resource(restore_plan["source_backup_id"], "ai_search")
    for resource_name, entries in grouped_entries.items():
        artifact = _get_restore_search_artifact_by_resource(resource_name)
        if not artifact:
            continue
        if is_restore_resource_completed(state, resource_name):
            resource = state.get("resources", {}).get(resource_name) or {}
            artifacts.append(copy.deepcopy(resource.get("result") or {}))
            continue
        start_restore_resource(state, resource_name, "ai_search_restore")
        result = {
            "name": artifact["name"],
            "type": "ai_search_restore",
            "index_name": artifact["index_name"],
            "status": "completed",
            "processed_count": 0,
            "copied_count": 0,
            "created_count": 0,
            "updated_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
            "collision_count": 0,
            "bytes": 0,
            "checkpoint_count": 0,
        }
        try:
            _ensure_target_search_index(settings, artifact["index_name"], artifact["schema_file"])
            target_client = _get_target_search_client(settings, artifact["index_name"])
            batch = []

            def flush_batch():
                if not batch:
                    return
                document_ids = [_safe_text(document.get("id")) for document in batch]
                existing = _get_target_search_documents_by_ids(target_client, document_ids)
                writable = []
                for document in list(batch):
                    document_id = _safe_text(document.get("id"))
                    if not document_id:
                        result["failed_count"] += 1
                        continue
                    if not overwrite and document_id in existing:
                        result["collision_count"] += 1
                        result["skipped_count"] += 1
                        continue
                    writable.append(document)
                    if document_id in existing:
                        result["updated_count"] += 1
                    else:
                        result["created_count"] += 1
                if writable:
                    upload_results = list(target_client.upload_documents(
                        documents=writable,
                        connection_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                        read_timeout=DATA_MANAGEMENT_MIGRATION_REMOTE_REQUEST_TIMEOUT_SECONDS,
                        retry_total=0,
                    ))
                    accepted = sum(1 for upload_result in upload_results if _get_search_result_succeeded(upload_result))
                    failed = max(0, len(writable) - accepted)
                    result["copied_count"] += accepted
                    result["failed_count"] += failed
                batch.clear()
                result["checkpoint_count"] += 1
                _persist_restore_checkpoint(
                    job,
                    state,
                    settings,
                    resource_name,
                    result,
                    {"processed_count": result["processed_count"]},
                    f"Restored AI Search documents for {artifact['index_name']}",
                )

            for record in _iter_restore_records_from_entries(
                container_client,
                entries,
                fernet,
                lambda document, artifact=artifact: _restore_search_source_identity(document, artifact),
            ):
                _assert_restore_job_lease(job)
                refuse_groups_being_archived()
                result["processed_count"] += 1
                result["bytes"] += len(json.dumps(record, default=_json_default).encode("utf-8"))
                batch.append(record)
                if len(batch) >= DATA_MANAGEMENT_RESTORE_BATCH_SIZE:
                    flush_batch()
            flush_batch()
            if result["failed_count"] or result["collision_count"]:
                result["status"] = "warning"
            _complete_restore_resource_checkpoint(
                job,
                state,
                settings,
                resource_name,
                result,
                f"Completed AI Search restore for {artifact['index_name']}",
            )
        except (
            DataManagementRestoreCanceledError, DataManagementRestoreLeaseLostError,
            DataManagementArchivingGroupsError,
        ):
            raise
        except Exception as exc:
            result["status"] = "warning"
            result["failed_count"] += 1
            _append_restore_warning(state, f"AI Search restore failed for {artifact['index_name']}: {str(exc)[:300]}")
            _fail_restore_resource_checkpoint(
                job,
                state,
                settings,
                resource_name,
                str(exc),
                f"Recorded failed AI Search restore for {artifact['index_name']}",
                result=result,
            )
        artifacts.append(result)
    return artifacts


def _restore_blob_name_from_artifact_path(artifact_path, base_prefix, container_name, transfer_format):
    prefix = f"{_safe_text(base_prefix).strip('/')}/source_blobs/{container_name}/"
    artifact = _safe_text(artifact_path)
    if artifact.startswith(prefix):
        blob_name = artifact[len(prefix):]
    else:
        marker = f"/source_blobs/{container_name}/"
        blob_name = artifact.split(marker, 1)[1] if marker in artifact else ""
    if transfer_format == DATA_MANAGEMENT_BLOB_BACKUP_ENCRYPTED_FORMAT and blob_name.endswith(".fernet"):
        blob_name = blob_name[:-7]
    return blob_name


def _execute_restore_source_blob_resources(job, state, settings, restore_plan, container_client, fernet):
    if not restore_plan.get("include_source_blobs"):
        return [{
            "name": "source_blobs",
            "type": "source_blob_restore",
            "status": "skipped",
            "warning": "Source blob restore is disabled for this job.",
        }]
    target_service = _get_target_enhanced_citations_blob_client(settings)
    refuse_groups_being_archived = _groups_being_archived_guard(settings)
    artifacts = []
    overwrite = _restore_policy_allows_overwrite(restore_plan)
    grouped_entries = _group_restore_entries_by_resource(restore_plan["source_backup_id"], "source_blobs")
    for resource_name, entries in grouped_entries.items():
        if not resource_name.startswith("source_blobs:"):
            continue
        if is_restore_resource_completed(state, resource_name):
            resource = state.get("resources", {}).get(resource_name) or {}
            artifacts.append(copy.deepcopy(resource.get("result") or {}))
            continue
        container_name = resource_name.split("source_blobs:", 1)[1]
        start_restore_resource(state, resource_name, "source_blob_restore")
        target_container = target_service.get_container_client(container_name)
        try:
            if not target_container.exists():
                target_container.create_container()
        except ResourceExistsError:
            pass  # Another restore created the container first.
        result = {
            "name": container_name,
            "type": "source_blob_restore",
            "container_name": container_name,
            "status": "completed",
            "processed_count": 0,
            "copied_count": 0,
            "created_count": 0,
            "updated_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
            "collision_count": 0,
            "bytes": 0,
            "checkpoint_count": 0,
        }
        try:
            seen_artifacts = set()
            for entry in entries:
                artifact_path = _safe_text(entry.get("artifact_path"))
                if not artifact_path or artifact_path in seen_artifacts:
                    continue
                seen_artifacts.add(artifact_path)
                _assert_restore_job_lease(job)
                refuse_groups_being_archived()
                result["processed_count"] += 1
                transfer_format = _safe_text(entry.get("transfer_format"), DATA_MANAGEMENT_BLOB_BACKUP_RAW_FORMAT)
                blob_name = _restore_blob_name_from_artifact_path(
                    artifact_path,
                    restore_plan.get("base_prefix"),
                    container_name,
                    transfer_format,
                )
                if not blob_name:
                    result["failed_count"] += 1
                    continue
                target_blob = target_container.get_blob_client(blob_name)
                existing = _get_blob_properties_or_none(target_blob)
                if existing is not None and not overwrite:
                    result["collision_count"] += 1
                    result["skipped_count"] += 1
                    continue
                source_bytes = _safe_int(entry.get("source_bytes") or entry.get("bytes"), default=0, minimum=0)
                target_blob.upload_blob(
                    data=_iter_backup_source_blob_artifact_chunks(
                        container_client,
                        artifact_path,
                        transfer_format,
                        fernet=fernet,
                        source_version=entry.get("source_version"),
                    ),
                    length=source_bytes if source_bytes else None,
                    overwrite=overwrite,
                    metadata={
                        "simplechatrestorejob": _safe_text(job.get("id")),
                        "simplechatrestorebackup": _safe_text(restore_plan.get("source_backup_id")),
                    },
                    timeout=DATA_MANAGEMENT_BLOB_SERVICE_TIMEOUT_SECONDS,
                )
                if existing is not None:
                    result["updated_count"] += 1
                else:
                    result["created_count"] += 1
                result["copied_count"] += 1
                result["bytes"] += source_bytes
                result["checkpoint_count"] += 1
                if result["processed_count"] % DATA_MANAGEMENT_RESTORE_BATCH_SIZE == 0:
                    _persist_restore_checkpoint(
                        job,
                        state,
                        settings,
                        resource_name,
                        result,
                        {"processed_count": result["processed_count"]},
                        f"Restored source blobs for {container_name}",
                    )
            if result["failed_count"] or result["collision_count"]:
                result["status"] = "warning"
            _complete_restore_resource_checkpoint(
                job,
                state,
                settings,
                resource_name,
                result,
                f"Completed source blob restore for {container_name}",
            )
        except (
            DataManagementRestoreCanceledError, DataManagementRestoreLeaseLostError,
            DataManagementArchivingGroupsError,
        ):
            raise
        except Exception as exc:
            result["status"] = "warning"
            result["failed_count"] += 1
            _append_restore_warning(state, f"Source blob restore failed for {container_name}: {str(exc)[:300]}")
            _fail_restore_resource_checkpoint(
                job,
                state,
                settings,
                resource_name,
                str(exc),
                f"Recorded failed source blob restore for {container_name}",
                result=result,
            )
        artifacts.append(result)
    return artifacts


def execute_restore_job(job, settings):
    """Restore supported backup artifacts into the configured Data Management targets."""
    restore_plan = _normalize_data_management_restore_plan(
        job.get("options") if isinstance(job.get("options"), dict) else {},
        backup_job=_get_restore_backup_job((job.get("restore_plan") or {}).get("source_backup_id")),
        require_confirmation=True,
    )
    job["restore_plan"] = restore_plan
    reviewed_fingerprint = _safe_text((job.get("options") or {}).get("review_fingerprint"))
    if reviewed_fingerprint:
        current_fingerprint = _restore_review_fingerprint(settings, restore_plan)
        if not hmac.compare_digest(reviewed_fingerprint, current_fingerprint):
            raise DataManagementSettingsValidationError(
                "Restore settings changed after review. Run preflight review again."
            )
        review_authorization_token = _safe_text((job.get("options") or {}).get("review_authorization_token"))
        review_reservation_token = _safe_text((job.get("options") or {}).get("review_reservation_token"))
        if review_authorization_token and review_reservation_token:
            consume_data_management_restore_review_authorization(
                review_authorization_token,
                job.get("requested_by"),
                reviewed_fingerprint,
                review_reservation_token,
                job.get("id"),
            )

    restore_state = initialize_restore_state(
        job.get("restore_state"),
        job.get("id"),
        restore_plan,
    )
    start_restore_attempt(
        restore_state,
        job.get("restore_attempt_id"),
        job.get("lease_generation"),
    )
    job["restore_state"] = restore_state
    restore_state = _persist_restore_state(
        job,
        restore_state,
        settings,
        "Initialized durable restore plan and checkpoint state",
    )

    backup_job = _get_restore_backup_job(restore_plan["source_backup_id"])
    container_client, fernet = _get_restore_backup_artifact_context(settings, backup_job)
    manifest = _read_backup_json_artifact(
        container_client,
        restore_plan["source_backup_manifest_path"],
        fernet=fernet,
    )
    preflight = _run_data_management_restore_preflight(
        settings,
        restore_plan,
        backup_job,
        manifest,
    )
    restore_state["preflight"] = {
        **preflight,
        "completed_at": _now_iso(),
    }
    if not preflight.get("ready"):
        if _restore_writes_anything(restore_plan):
            _groups_being_archived_guard(settings)()
        raise DataManagementSettingsValidationError("Restore preflight has blockers.")

    total_steps = 5
    _set_job_progress(job, "Starting restore", 0, total_steps, current_step="start")
    artifacts = []
    warnings = []

    artifacts.extend(_execute_restore_cosmos_resources(
        job,
        restore_state,
        settings,
        restore_plan,
        container_client,
        fernet,
    ))
    _complete_job_step(job, "Cosmos restore step completed", 1, total_steps, "cosmos")

    artifacts.extend(_execute_restore_search_resources(
        job,
        restore_state,
        settings,
        restore_plan,
        container_client,
        fernet,
    ))
    _complete_job_step(job, "AI Search restore step completed", 2, total_steps, "ai_search")

    artifacts.extend(_execute_restore_source_blob_resources(
        job,
        restore_state,
        settings,
        restore_plan,
        container_client,
        fernet,
    ))
    _complete_job_step(job, "Source blob restore step completed", 3, total_steps, "source_blobs")

    warnings = list(restore_state.get("warnings") or [])
    failed_resource_names = [
        resource_name
        for resource_name, resource in (restore_state.get("resources") or {}).items()
        if isinstance(resource, dict) and resource.get("status") == RESTORE_RESOURCE_STATUS_FAILED
    ]
    if failed_resource_names:
        warnings.append("One or more restore resources failed and remain eligible for retry.")
    restore_state.update({
        "phase": "completed",
        "status": RESTORE_RESOURCE_STATUS_COMPLETED,
        "completed_at": _now_iso(),
        "failed_resource_names": failed_resource_names,
    })
    complete_restore_attempt(
        restore_state,
        "completed_with_warnings" if warnings or failed_resource_names else "completed",
    )
    _persist_restore_state(
        job,
        restore_state,
        settings,
        "Restore completed",
        allow_cancel_requested=True,
    )
    artifact_summaries = summarize_backup_artifacts(artifacts)
    artifact_totals = _backup_artifact_totals(artifact_summaries)
    _record_data_management_job_event(
        job.get("id"),
        "restore",
        job,
        status=(
            DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS
            if warnings or failed_resource_names else DATA_MANAGEMENT_STATUS_COMPLETED
        ),
        message="Restore target resources written",
        details={
            "source_backup_id": restore_plan.get("source_backup_id"),
            "restore_policy": restore_plan.get("restore_policy"),
            "artifact_totals": artifact_totals,
            "warnings": warnings,
            "failed_resource_count": len(failed_resource_names),
        },
    )
    _set_job_progress(
        job,
        "Restore completed",
        total_steps,
        total_steps,
        current_step="completed",
        status=(
            DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS
            if warnings or failed_resource_names else DATA_MANAGEMENT_STATUS_COMPLETED
        ),
    )
    return {
        "source_backup_id": restore_plan.get("source_backup_id"),
        "restore_policy": restore_plan.get("restore_policy"),
        "artifact_count": len(artifacts),
        "artifact_totals": artifact_totals,
        "artifacts": artifact_summaries,
        "warnings": warnings,
        "restore_state": restore_state,
        "failed_resource_names": failed_resource_names,
    }


def execute_backup_job(job, settings):
    backup_plan = job.get("backup_plan") if isinstance(job.get("backup_plan"), dict) else {}
    if not backup_plan:
        if settings.get("encryption_enabled") and not settings.get("encryption_key_reference"):
            generate_data_management_encryption_key()
            settings = get_data_management_settings()
        backup_plan = _normalize_data_management_backup_plan(
            settings,
            job.get("backup_type"),
            job.get("options"),
            source_cutoff_at=job.get("source_cutoff_at") or _now_iso(),
        )
        job["backup_plan"] = backup_plan
        job["source_scope"] = backup_plan["source_scope"]
        job["source_cutoff_at"] = backup_plan["source_cutoff_at"]

    _assert_backup_execution_settings(settings, backup_plan)
    backup_state = initialize_backup_state(
        job.get("backup_state"),
        job.get("id"),
        backup_plan,
        backup_plan["source_scope"],
        backup_plan["source_cutoff_at"],
    )
    start_backup_attempt(
        backup_state,
        job.get("backup_attempt_id"),
        job.get("lease_generation"),
    )
    job["backup_state"] = backup_state
    _persist_backup_state(
        job,
        backup_state,
        settings,
        "Initialized durable backup plan and checkpoint state",
    )
    _recover_pending_temporary_backup_source_capacity(
        job,
        backup_state,
        settings,
    )

    container_client = _get_backup_container_client(settings)
    fernet = _get_backup_fernet(
        settings,
        key_reference=backup_plan.get("encryption_key_reference"),
    )
    base_prefix = _get_backup_base_prefix(settings, job)
    total_steps = 4
    warnings = []
    artifacts = []
    _set_job_progress(
        job,
        "Starting durable backup export",
        0,
        total_steps,
        current_step="start",
    )

    if backup_plan.get("include_cosmos"):
        artifacts.extend(_execute_backup_cosmos_resources(
            job,
            backup_state,
            settings,
            backup_plan,
            container_client,
            base_prefix,
            fernet,
        ))
    else:
        warning = "Cosmos DB export is disabled for this backup."
        _append_backup_warning(backup_state, warning)
        _skip_backup_resource_checkpoint(
            job,
            backup_state,
            settings,
            "cosmos",
            warning,
            "Skipped disabled Cosmos backup scope",
        )
    _complete_job_step(job, "Cosmos DB export step completed", 1, total_steps, "cosmos")

    if backup_plan.get("include_ai_search"):
        artifacts.extend(_execute_backup_search_resources(
            job,
            backup_state,
            settings,
            container_client,
            base_prefix,
            fernet,
        ))
    else:
        warning = "AI Search export is disabled for this backup."
        _append_backup_warning(backup_state, warning)
        _skip_backup_resource_checkpoint(
            job,
            backup_state,
            settings,
            "ai_search",
            warning,
            "Skipped disabled AI Search backup scope",
        )
    _complete_job_step(job, "AI Search export step completed", 2, total_steps, "ai_search")

    if backup_plan.get("include_source_blobs"):
        source_blob_service_client = _get_source_blob_service_client()
        if source_blob_service_client is None:
            warning = "Source document Blob Storage client is not configured."
            _append_backup_warning(backup_state, warning)
            _skip_backup_resource_checkpoint(
                job,
                backup_state,
                settings,
                "source_blobs",
                warning,
                "Skipped unavailable source blob backup scope",
            )
            artifacts.append({
                "name": "source_blobs",
                "type": "source_blobs",
                "status": "skipped",
                "warning": warning,
            })
        else:
            for source_container_name in _source_blob_container_names():
                resource_name = f"source_blobs:{source_container_name}"
                if is_backup_resource_completed(backup_state, resource_name):
                    existing_resource = get_backup_resource(backup_state, resource_name)
                    artifacts.append(copy.deepcopy(existing_resource.get("result") or {}))
                    continue
                try:
                    artifacts.append(_execute_backup_source_blob_resource(
                        job,
                        backup_state,
                        settings,
                        container_client,
                        base_prefix,
                        fernet,
                        source_blob_service_client.get_container_client(source_container_name),
                        source_container_name,
                    ))
                except (DataManagementBackupCanceledError, DataManagementBackupLeaseLostError):
                    raise
                except Exception as exc:
                    warning = f"Source blob backup resource '{source_container_name}' failed: {str(exc)[:300]}"
                    _append_backup_warning(backup_state, warning)
                    _fail_backup_resource_checkpoint(
                        job,
                        backup_state,
                        settings,
                        resource_name,
                        str(exc),
                        f"Recorded failed source blob backup resource {source_container_name}",
                    )
                    artifacts.append({
                        "name": source_container_name,
                        "type": "source_blob_container",
                        "status": "warning",
                        "warning": warning,
                    })
    else:
        warning = "Source blob backup is disabled. Document restore will require the original source storage account."
        _append_backup_warning(backup_state, warning)
        _skip_backup_resource_checkpoint(
            job,
            backup_state,
            settings,
            "source_blobs",
            warning,
            "Skipped disabled source blob backup scope",
        )
    _complete_job_step(job, "Source blob export step completed", 3, total_steps, "source_blobs")

    _assert_backup_job_lease(job)
    artifacts = _backup_state_resource_artifacts(backup_state)
    warnings = list(backup_state.get("warnings") or [])
    failed_resource_names = [
        resource_name
        for resource_name, resource in (backup_state.get("resources") or {}).items()
        if isinstance(resource, dict) and resource.get("status") == BACKUP_RESOURCE_STATUS_FAILED
    ]
    manifest = {
        "schema_version": 2,
        "app": "SimpleChat",
        "app_version": VERSION,
        "job_id": job.get("id"),
        "backup_type": job.get("backup_type"),
        "created_at": _now_iso(),
        "base_prefix": base_prefix,
        "backup_plan": copy.deepcopy(backup_plan),
        "source_cutoff_at": backup_plan.get("source_cutoff_at"),
        "differential_mode": backup_plan.get("differential_mode"),
        "deletion_policy": (backup_plan.get("source_cutoff_semantics") or {}).get("deletion_policy"),
        "encryption_enabled": bool(fernet),
        "encryption_key_storage": settings.get("encryption_key_storage"),
        "artifacts": summarize_backup_artifacts(artifacts),
        "warnings": warnings,
        "failed_resource_names": failed_resource_names,
        "totals": copy.deepcopy(backup_state.get("totals") or {}),
        "latest_item_state_contract": {
            "storage": "data_management_backup_item_states",
            "source_mutation": "none",
            "deletion_behavior": "non_destructive_not_recorded_as_delete",
        },
    }
    manifest_upload = _upload_json_artifact(
        container_client,
        f"{base_prefix}/manifest.json",
        manifest,
        fernet=fernet,
        backup_job=job,
        backup_settings=settings,
        heartbeat_message="Uploading durable backup manifest",
    )
    _assert_backup_job_lease(job)
    manifest_upload.update({"name": "manifest", "type": "manifest", "status": "completed"})
    artifacts.append(manifest_upload)
    artifact_summaries = summarize_backup_artifacts(artifacts)
    artifact_totals = _backup_artifact_totals(artifact_summaries)
    backup_state.update({
        "phase": "completed",
        "status": BACKUP_RESOURCE_STATUS_COMPLETED,
        "completed_at": _now_iso(),
        "manifest": {
            "path": manifest_upload.get("path"),
            "artifact_checkpoint_id": f"{job.get('id')}:manifest",
        },
        "failed_resource_names": failed_resource_names,
    })
    complete_backup_attempt(
        backup_state,
        "completed_with_warnings" if warnings or failed_resource_names else "completed",
    )
    _persist_backup_state(
        job,
        backup_state,
        settings,
        "Backup artifact manifest written",
    )

    _record_data_management_job_event(
        job.get("id"),
        "backup-export",
        job,
        status=(
            DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS
            if warnings or failed_resource_names else DATA_MANAGEMENT_STATUS_COMPLETED
        ),
        message="Backup export artifacts written",
        details={
            "manifest_path": manifest_upload.get("path"),
            "base_prefix": base_prefix,
            "artifact_count": len(artifacts),
            "artifact_totals": artifact_totals,
            "artifacts": artifact_summaries,
            "warnings": warnings,
            "failed_resource_count": len(failed_resource_names),
        },
    )

    settings_key = (
        "last_partial_backup_completed_at"
        if job.get("backup_type") == DATA_MANAGEMENT_BACKUP_PARTIAL else
        "last_full_backup_completed_at"
    )
    settings[settings_key] = _now_iso()
    settings["last_settings_update_at"] = _now_iso()
    cosmos_settings_container.upsert_item(normalize_data_management_settings(existing_settings=settings))

    return {
        "manifest_path": manifest_upload.get("path"),
        "base_prefix": base_prefix,
        "artifact_count": len(artifacts),
        "artifact_totals": artifact_totals,
        "artifacts": artifact_summaries,
        "warnings": warnings,
        "backup_state": backup_state,
        "failed_resource_names": failed_resource_names,
    }


def execute_migration_job(job, settings):
    options = job.get("options") if isinstance(job.get("options"), dict) else {}
    migration_plan = normalize_data_management_migration_plan(options)
    reviewed_fingerprint = _safe_text(options.get("review_fingerprint"))
    if reviewed_fingerprint:
        current_fingerprint = _migration_review_fingerprint(
            settings,
            migration_plan,
        )
        if not hmac.compare_digest(
            reviewed_fingerprint,
            current_fingerprint,
        ):
            raise DataManagementSettingsValidationError(
                "Migration settings changed after review. Run preflight review again."
            )
        review_authorization_token = _safe_text(
            options.get("review_authorization_token")
        )
        review_reservation_token = _safe_text(
            options.get("review_reservation_token")
        )
        if review_authorization_token and review_reservation_token:
            consume_data_management_migration_review_authorization(
                review_authorization_token,
                job.get("requested_by"),
                reviewed_fingerprint,
                review_reservation_token,
                job.get("id"),
            )
    total_steps = 10
    _set_job_progress(
        job,
        "Resolving migration plan and baseline",
        0,
        total_steps,
        current_step="plan",
        allow_cancel_requested=True,
    )
    migration_plan = _resolve_data_management_migration_baseline(
        job,
        settings,
        migration_plan,
    )
    dry_run = bool(options.get("dry_run"))
    warnings = []
    artifacts = []

    plan_summary = summarize_data_management_migration_plan({"migration_plan": migration_plan})
    plan_summary["baseline_source_cutoff_at"] = migration_plan.get("baseline_source_cutoff_at")
    selected_total = sum(plan_summary[target_type]["count"] for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPES)
    if selected_total == 0:
        raise DataManagementSettingsValidationError("Choose at least one user, group, or public workspace before running migration.")

    migration_state, provenance_context = _initialize_data_management_migration_state(
        job,
        settings,
        migration_plan,
    )
    try:
        migration_state = _persist_migration_state(
            job,
            migration_state,
            settings,
            "Initialized durable migration provenance and checkpoint state",
        )
    except DataManagementMigrationCanceledError as exc:
        migration_state.update({
            "status": DATA_MANAGEMENT_STATUS_CANCELED,
            "canceled_at": _now_iso(),
            "last_error": None,
            "cancel_message": str(exc),
        })
        _persist_migration_state(
            job,
            migration_state,
            settings,
            "Migration cancellation acknowledged before execution started",
            allow_cancel_requested=True,
        )
        raise
    _complete_job_step(job, "Validated migration selection plan", 1, total_steps, "plan")
    migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state
    _record_data_management_job_event(
        job.get("id"),
        "migration-plan",
        job,
        status=DATA_MANAGEMENT_STATUS_COMPLETED,
        message="Migration selection plan validated",
        details={
            "migration_plan": plan_summary,
            "dry_run": dry_run,
            "migration_id": provenance_context["migration_id"],
            "parallel_operations": _get_migration_parallel_operations(settings),
        },
    )

    if dry_run:
        warning = "Migration dry run completed. No destination records were written."
        warnings.append(warning)
        migration_state.update({
            "status": MIGRATION_RESOURCE_STATUS_COMPLETED,
            "completed_at": _now_iso(),
        })
        migration_state = _persist_migration_state(job, migration_state, settings, warning)
        _set_job_progress(job, warning, total_steps, total_steps, current_step="dry_run", status=DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS)
        return {
            "migration_plan": plan_summary,
            "dry_run": True,
            "migration_id": provenance_context["migration_id"],
            "migration_state": migration_state,
            "artifacts": [],
            "artifact_totals": _backup_artifact_totals([]),
            "warnings": warnings,
        }

    _validate_target_ai_search_migration_write_safety(settings, migration_plan)
    _acquire_migration_destination_lock(job, settings, migration_plan)
    try:
        _save_data_management_job(job)
    except Exception:
        _release_migration_destination_lock(job)
        raise

    # The empty destination database must exist before it can host the target-wide coordinator.
    target_database = _get_target_cosmos_database(settings)
    try:
        _acquire_target_migration_coordinator(job, target_database, settings)
        _save_data_management_job(job)
    except Exception:
        _release_target_migration_coordinator(job)
        _release_migration_destination_lock(job)
        raise

    try:
        _set_job_progress(
            job,
            "Building server-owned migration inventory",
            1,
            total_steps,
            current_step="inventory",
        )
        preview_resource_name = "migration_preview:inventory"
        preview_resource = migration_state.get("resources", {}).get(preview_resource_name)
        migration_preview = (
            preview_resource.get("result")
            if is_migration_resource_completed(migration_state, preview_resource_name) and
            isinstance(preview_resource, dict) and
            isinstance(preview_resource.get("result"), dict)
            else None
        )
        if not isinstance(migration_preview, dict):
            start_migration_resource(migration_state, preview_resource_name)
            migration_state = _persist_migration_checkpoint(
                job,
                migration_state,
                settings,
                preview_resource_name,
                {"state": "inventory", "heartbeat_count": 0},
                "Building server-owned migration inventory preview",
            )
            preview_heartbeat_count = 0
            preview_last_heartbeat_at = 0.0

            def preview_heartbeat(message, completed_count=0):
                nonlocal migration_state, preview_heartbeat_count, preview_last_heartbeat_at
                preview_heartbeat_count += 1
                now = time.monotonic()
                if now - preview_last_heartbeat_at < 2.0:
                    return
                migration_state = _persist_migration_checkpoint(
                    job,
                    migration_state,
                    settings,
                    preview_resource_name,
                    {
                        "state": "inventory",
                        "heartbeat_count": preview_heartbeat_count,
                        "completed_count": completed_count,
                    },
                    message,
                )
                preview_last_heartbeat_at = now

            migration_preview = preview_data_management_migration_plan(
                settings,
                options,
                resolved_migration_plan=migration_plan,
                source_cutoff_at=migration_state.get("source_cutoff_at"),
                migration_id=job.get("id"),
                heartbeat_callback=preview_heartbeat,
            )
            migration_state = _complete_migration_resource_checkpoint(
                job,
                migration_state,
                settings,
                preview_resource_name,
                migration_preview,
                "Completed server-owned migration inventory preview",
            )
            options["migration_preview"] = migration_preview
            job["options"] = options
            migration_state = _persist_migration_state(
                job,
                migration_state,
                settings,
                "Pinned server-owned migration inventory preview",
            )

        _complete_job_step(job, "Migration inventory completed", 2, total_steps, "inventory")
        _set_job_progress(job, "Validating migration destinations", 2, total_steps, current_step="preflight")
        migration_state = _run_data_management_migration_preflight(
            job,
            migration_state,
            settings,
            migration_plan,
        )
        _complete_job_step(job, "Destination migration preflight completed", 3, total_steps, "preflight")
        migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state
        _record_data_management_job_event(
            job.get("id"),
            "migration-preflight",
            job,
            status=DATA_MANAGEMENT_STATUS_COMPLETED,
            message="Verified source and destination migration access",
            details=migration_state.get("preflight") if isinstance(migration_state.get("preflight"), dict) else {},
        )

        _set_job_progress(job, "Preparing destination Cosmos capacity", 3, total_steps, current_step="capacity")
        migration_state = _apply_temporary_destination_capacity(
            job,
            migration_state,
            settings,
            migration_plan,
        )
        _complete_job_step(job, "Destination Cosmos capacity prepared", 4, total_steps, "capacity")
        migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state

        _set_job_progress(job, "Migrating Cosmos records", 4, total_steps, current_step="cosmos")
        for target_type in DATA_MANAGEMENT_MIGRATION_TARGET_TYPE_ORDER:
            selection = migration_plan.get(target_type) or {}
            if selection.get("mode") == "none":
                continue
            copied = _copy_cosmos_records_to_target(
                target_database,
                target_type,
                selection,
                job,
                migration_state,
                provenance_context,
                settings,
            )
            migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state
            artifacts.extend(copied)
            _record_data_management_job_event(
                job.get("id"),
                f"migration-cosmos-{target_type}",
                job,
                status=DATA_MANAGEMENT_STATUS_COMPLETED,
                message=f"Migrated {target_type.replace('_', ' ')} Cosmos records",
                details={"target_type": target_type, "artifacts": copied},
            )
        _complete_job_step(job, "Cosmos migration completed", 5, total_steps, "cosmos")
        migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state

        search_artifacts = []
        if _migration_plan_includes_ai_search_documents(migration_plan):
            _set_job_progress(job, "Freezing target AI Search writers", 5, total_steps, current_step="ai_search")
            target_search_write_gate_container = _get_target_data_management_search_write_gate_container(
                target_database
            )
            target_search_write_fence = acquire_data_management_search_write_fence(
                target_search_write_gate_container,
                job.get("id"),
                _get_target_search_write_fence_lease_seconds(settings),
                heartbeat_callback=lambda: _persist_migration_heartbeat(
                    job,
                    settings,
                    "Waiting for target AI Search writers to drain",
                ),
            )
            release_target_search_write_fence = False
            try:
                _set_job_progress(job, "Migrating AI Search documents", 5, total_steps, current_step="ai_search")
                search_artifacts = _copy_ai_search_to_target(
                    settings,
                    migration_plan,
                    job,
                    migration_state,
                    provenance_context,
                    target_search_write_fence=(
                        target_search_write_gate_container,
                        target_search_write_fence,
                    ),
                )
                release_target_search_write_fence = True
            except DataManagementMigrationCanceledError:
                release_target_search_write_fence = True
                raise
            finally:
                if release_target_search_write_fence:
                    release_data_management_search_write_fence(
                        target_search_write_gate_container,
                        target_search_write_fence,
                    )
        migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state
        artifacts.extend(search_artifacts)
        _complete_job_step(job, "AI Search migration completed", 6, total_steps, "ai_search")
        migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state

        _set_job_progress(job, "Migrating source document blobs", 6, total_steps, current_step="source_blobs")
        source_blob_artifacts = _copy_source_blobs_to_target(
            settings,
            migration_plan,
            job,
            migration_state,
            provenance_context,
        )
        migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state
        artifacts.extend(source_blob_artifacts)
        _complete_job_step(job, "Source blob migration completed", 7, total_steps, "source_blobs")
        migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state

        _set_job_progress(job, "Reconciling source and destination", 7, total_steps, current_step="reconciliation")
        reconciliation_artifact = _run_data_management_migration_reconciliation(
            settings,
            migration_plan,
            job,
            migration_state,
            provenance_context,
            target_database,
            preview_snapshot=migration_preview,
            migration_artifacts=artifacts,
        )
        migration_state = job.get("migration_state") if isinstance(job.get("migration_state"), dict) else migration_state
        artifacts.append(reconciliation_artifact)
        _complete_job_step(job, "Migration reconciliation completed", 8, total_steps, "reconciliation")
        _record_data_management_job_event(
            job.get("id"),
            "migration-reconciliation",
            job,
            status=DATA_MANAGEMENT_STATUS_COMPLETED,
            message="Reconciled migration source and destination identities",
            details=reconciliation_artifact,
        )
    except DataManagementMigrationCanceledError as exc:
        migration_state.update({
            "status": DATA_MANAGEMENT_STATUS_CANCELED,
            "canceled_at": _now_iso(),
            "last_error": None,
            "cancel_message": str(exc),
        })
        _persist_migration_state(
            job,
            migration_state,
            settings,
            "Migration cancellation acknowledged at a durable checkpoint",
            allow_cancel_requested=True,
        )
        raise
    except Exception as exc:
        migration_state["status"] = MIGRATION_RESOURCE_STATUS_FAILED
        migration_state["last_error"] = str(exc)[:1000]
        _persist_migration_state(job, migration_state, settings, "Migration execution failed")
        raise
    finally:
        try:
            _set_job_progress(
                job,
                "Restoring destination Cosmos capacity",
                8,
                total_steps,
                current_step="capacity_restore",
                allow_cancel_requested=True,
            )
            restore_warnings, migration_state = _restore_temporary_destination_capacity(
                job,
                migration_state,
                settings,
                allow_cancel_requested=True,
            )
            warnings.extend(restore_warnings)
        except Exception as restore_exc:
            warnings.append(f"Failed to restore temporary destination Cosmos capacity: {str(restore_exc)[:300]}")

    capacity = (
        migration_state.get("capacity")
        if isinstance(migration_state.get("capacity"), dict)
        else {}
    )
    if capacity.get("restore_pending"):
        migration_state.update({
            "status": MIGRATION_RESOURCE_STATUS_FAILED,
            "last_error": "Destination Cosmos capacity restoration remains pending.",
        })
        _persist_migration_state(
            job,
            migration_state,
            settings,
            "Destination Cosmos capacity restoration remains pending; migration can be retried",
        )
        raise RuntimeError(
            "Destination Cosmos capacity restoration remains pending. Retry the migration to restore the recorded capacity snapshot."
        )

    for artifact in artifacts:
        if artifact.get("warning"):
            warnings.append(artifact.get("warning"))
    migration_state.update({
        "status": MIGRATION_RESOURCE_STATUS_COMPLETED,
        "completed_at": _now_iso(),
    })
    _update_migration_state_totals(migration_state)
    migration_state = _persist_migration_state(
        job,
        migration_state,
        settings,
        "Migration execution completed",
    )
    _complete_job_step(job, "Migration execution completed", 10, total_steps, "complete")

    artifact_summaries = summarize_backup_artifacts(artifacts)
    artifact_totals = _backup_artifact_totals(artifact_summaries)
    _record_data_management_job_event(
        job.get("id"),
        "migration-complete",
        job,
        status=DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS if warnings else DATA_MANAGEMENT_STATUS_COMPLETED,
        message="Migration execution completed",
        details={
            "migration_plan": plan_summary,
            "migration_id": provenance_context["migration_id"],
            "migration_state": {
                "resume_count": migration_state.get("resume_count"),
                "totals": migration_state.get("totals"),
                "capacity": migration_state.get("capacity"),
            },
            "artifact_count": len(artifacts),
            "artifact_totals": artifact_totals,
            "artifacts": artifact_summaries,
            "warnings": warnings,
        },
    )
    return {
        "migration_plan": plan_summary,
        "dry_run": False,
        "migration_id": provenance_context["migration_id"],
        "migration_state": migration_state,
        "artifact_count": len(artifacts),
        "artifact_totals": artifact_totals,
        "artifacts": artifact_summaries,
        "warnings": warnings,
    }


def execute_workspace_archive_job(job, settings):
    """Build one workspace archive package under this job's lease."""
    # Loaded when an archive runs, so the engine does not need the group modules for its other work.
    from functions_workspace_archive import (
        WORKSPACE_ARCHIVE_CONTAINER_NAME,
        ArchiveDestination,
        run_workspace_archive,
    )
    from functions_workspace_archive_approval import assert_archive_approved

    # Every way of starting or repeating this job comes through here.
    assert_archive_approved(job)

    def checkpoint(state, message, completed, total, event):
        _assert_workspace_archive_job_lease(job)
        now = _now_utc()
        job.update({
            "archive_state": copy.deepcopy(state),
            "updated_at": now.isoformat(),
            "last_heartbeat_at": now.isoformat(),
            "lease_expires_at": (
                now + timedelta(seconds=_get_data_management_job_lease_seconds(settings))
            ).isoformat(),
            "last_message": message,
            "progress": {
                "total_steps": total,
                "completed_steps": completed,
                "current_step": state.get("phase"),
                "percent_complete": int(completed / max(1, total) * 100),
            },
        })
        _save_data_management_job(job)
        if event:
            _record_data_management_job_event(
                job.get("id"), f"archive-{event}", job, status=DATA_MANAGEMENT_STATUS_RUNNING, message=message,
            )

    storage_client = build_backup_storage_client(settings)
    _assert_workspace_archive_storage_unchanged(job, _workspace_archive_storage(storage_client))
    container_client = storage_client.get_container_client(WORKSPACE_ARCHIVE_CONTAINER_NAME)
    warnings = run_workspace_archive(
        job.get("id"),
        job["archive_plan"],
        copy.deepcopy(job.get("archive_state") or {}),
        destination=ArchiveDestination(container_client, job["archive_plan"]["group_id"], job.get("id")),
        source_blobs=_get_source_blob_service_client,
        checkpoint=checkpoint,
    )
    return {"warnings": warnings}


def process_data_management_job(job_id):
    settings = get_data_management_settings()
    job = _try_claim_data_management_job(job_id, settings=settings)
    if not job:
        return None
    release_migration_lock = job.get("operation") != DATA_MANAGEMENT_OPERATION_MIGRATION
    release_backup_source_lock = job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP

    try:
        if job.get("operation") == DATA_MANAGEMENT_OPERATION_BACKUP:
            result = execute_backup_job(job, settings)
            warnings = list(job.get("warnings") or []) + result.get("warnings", [])
            failed_resource_names = list(result.get("failed_resource_names") or [])
            if failed_resource_names:
                warnings.append(
                    "One or more backup resources completed with retryable item failures."
                )
            status = DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS if warnings else DATA_MANAGEMENT_STATUS_COMPLETED
            message = "Backup completed with warnings" if warnings else "Backup completed successfully"
        elif job.get("operation") == DATA_MANAGEMENT_OPERATION_MIGRATION:
            result = execute_migration_job(job, settings)
            release_migration_lock = True
            warnings = list(job.get("warnings") or []) + result.get("warnings", [])
            status = DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS if warnings else DATA_MANAGEMENT_STATUS_COMPLETED
            message = "Migration completed with warnings" if warnings else "Migration completed successfully"
        elif job.get("operation") == DATA_MANAGEMENT_OPERATION_RESTORE:
            result = execute_restore_job(job, settings)
            warnings = list(job.get("warnings") or []) + result.get("warnings", [])
            failed_resource_names = list(result.get("failed_resource_names") or [])
            if failed_resource_names:
                warnings.append(
                    "One or more restore resources completed with retryable failures."
                )
            status = DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS if warnings else DATA_MANAGEMENT_STATUS_COMPLETED
            message = "Restore completed with warnings" if warnings else "Restore completed successfully"
        elif job.get("operation") == DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE:
            result = execute_workspace_archive_job(job, settings)
            warnings = result["warnings"]
            status = DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS if warnings else DATA_MANAGEMENT_STATUS_COMPLETED
            message = "Archive package sealed with warnings" if warnings else "Archive package sealed and checked"
        else:
            warnings = list(job.get("warnings") or [])
            warnings.append(
                "This Data Management operation does not have an execution handler."
            )
            result = {"warnings": warnings}
            _record_data_management_job_event(
                job.get("id"),
                "unsupported-operation",
                job,
                status=DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS,
                message="Data Management operation has no execution handler.",
                details={"message": warnings[-1]},
            )
            status = DATA_MANAGEMENT_STATUS_COMPLETED_WITH_WARNINGS
            message = "Data Management job completed with implementation warnings"

        now = _now_iso()
        completed_progress = (
            copy.deepcopy(job.get("progress"))
            if isinstance(job.get("progress"), dict)
            else {}
        )
        if not completed_progress:
            completed_progress = {
                "total_steps": 1,
                "completed_steps": 1,
                "current_step": "complete",
                "percent_complete": 100,
            }
        else:
            completed_progress.update({
                "completed_steps": completed_progress.get("total_steps", 1),
                "current_step": "complete",
                "percent_complete": 100,
            })
        job.update({
            "status": status,
            "updated_at": now,
            "completed_at": now,
            "last_heartbeat_at": now,
            "last_message": message,
            "last_error": None,
            "lease_holder_id": None,
            "lease_expires_at": None,
            "warnings": warnings,
            "result": result,
            "progress": completed_progress,
        })
        saved_job = _save_data_management_job(job)
        _record_data_management_job_event(
            saved_job.get("id"),
            "completed",
            saved_job,
            status=status,
            message=message,
            details={"warnings": warnings, "result": result},
        )
        _after_workspace_archive(saved_job)
        return saved_job
    except DataManagementBackupCanceledError:
        now = _now_iso()
        try:
            persisted_job = _read_job(job_id)
        except Exception:
            persisted_job = job
        backup_state = persisted_job.get("backup_state")
        if isinstance(backup_state, dict):
            backup_state.update({
                "status": BACKUP_RESOURCE_STATUS_CANCELED,
                "phase": "canceled",
                "completed_at": now,
                "updated_at": now,
                "last_error": None,
            })
            complete_backup_attempt(backup_state, "canceled")
        persisted_job.update({
            "status": DATA_MANAGEMENT_STATUS_CANCELED,
            "updated_at": now,
            "completed_at": now,
            "last_heartbeat_at": now,
            "last_message": "Backup canceled at a durable checkpoint.",
            "last_error": None,
            "lease_holder_id": None,
            "lease_expires_at": None,
            "backup_state": backup_state,
            "progress": {
                "total_steps": persisted_job.get("progress", {}).get("total_steps", 0),
                "completed_steps": persisted_job.get("progress", {}).get("completed_steps", 0),
                "current_step": "canceled",
                "percent_complete": persisted_job.get("progress", {}).get("percent_complete", 0),
            },
        })
        saved_job = _save_data_management_job(persisted_job)
        _record_data_management_job_event(
            saved_job.get("id"),
            "backup-canceled",
            saved_job,
            status=DATA_MANAGEMENT_STATUS_CANCELED,
            message="Backup canceled at a durable checkpoint.",
            details={
                "cancel_requested_at": saved_job.get("cancel_requested_at"),
                "reason_present": bool(saved_job.get("cancel_reason")),
            },
        )
        return saved_job
    except DataManagementMigrationCanceledError as exc:
        release_migration_lock = True
        now = _now_iso()
        migration_state = job.get("migration_state")
        if isinstance(migration_state, dict):
            migration_state.update({
                "status": DATA_MANAGEMENT_STATUS_CANCELED,
                "canceled_at": now,
                "updated_at": now,
                "last_error": None,
            })
        job.update({
            "status": DATA_MANAGEMENT_STATUS_CANCELED,
            "updated_at": now,
            "completed_at": now,
            "last_heartbeat_at": now,
            "last_message": "Migration canceled at a durable checkpoint.",
            "last_error": None,
            "lease_holder_id": None,
            "lease_expires_at": None,
            "migration_state": migration_state,
            "progress": {
                "total_steps": job.get("progress", {}).get("total_steps", 0),
                "completed_steps": job.get("progress", {}).get("completed_steps", 0),
                "current_step": "canceled",
                "percent_complete": job.get("progress", {}).get("percent_complete", 0),
            },
        })
        saved_job = _save_data_management_job(job)
        _record_data_management_job_event(
            saved_job.get("id"),
            "migration-canceled",
            saved_job,
            status=DATA_MANAGEMENT_STATUS_CANCELED,
            message="Migration canceled at a durable checkpoint.",
            details={
                "cancel_requested_at": saved_job.get("cancel_requested_at"),
                "reason_present": bool(saved_job.get("cancel_reason")),
            },
        )
        return saved_job
    except DataManagementRestoreCanceledError:
        now = _now_iso()
        try:
            persisted_job = _read_job(job_id)
        except Exception:
            persisted_job = job
        restore_state = persisted_job.get("restore_state")
        if isinstance(restore_state, dict):
            restore_state.update({
                "status": DATA_MANAGEMENT_STATUS_CANCELED,
                "phase": "canceled",
                "completed_at": now,
                "updated_at": now,
                "last_error": None,
            })
            complete_restore_attempt(restore_state, "canceled")
        persisted_job.update({
            "status": DATA_MANAGEMENT_STATUS_CANCELED,
            "updated_at": now,
            "completed_at": now,
            "last_heartbeat_at": now,
            "last_message": "Restore canceled at a durable checkpoint.",
            "last_error": None,
            "lease_holder_id": None,
            "lease_expires_at": None,
            "restore_state": restore_state,
            "progress": {
                "total_steps": persisted_job.get("progress", {}).get("total_steps", 0),
                "completed_steps": persisted_job.get("progress", {}).get("completed_steps", 0),
                "current_step": "canceled",
                "percent_complete": persisted_job.get("progress", {}).get("percent_complete", 0),
            },
        })
        saved_job = _save_data_management_job(persisted_job)
        _record_data_management_job_event(
            saved_job.get("id"),
            "restore-canceled",
            saved_job,
            status=DATA_MANAGEMENT_STATUS_CANCELED,
            message="Restore canceled at a durable checkpoint.",
            details={
                "cancel_requested_at": saved_job.get("cancel_requested_at"),
                "reason_present": bool(saved_job.get("cancel_reason")),
            },
        )
        return saved_job
    except DataManagementArchiveCanceledError:
        now = _now_iso()
        persisted_job = _read_job(job_id)
        persisted_job.update({
            "status": DATA_MANAGEMENT_STATUS_CANCELED,
            "updated_at": now,
            "completed_at": now,
            "last_heartbeat_at": now,
            "last_message": "Archive canceled. The package was not finished.",
            "last_error": None,
            "lease_holder_id": None,
            "lease_expires_at": None,
        })
        saved_job = _save_data_management_job(persisted_job)
        _record_data_management_job_event(
            saved_job.get("id"), "archive-canceled", saved_job,
            status=DATA_MANAGEMENT_STATUS_CANCELED, message=saved_job.get("last_message"),
        )
        _after_workspace_archive(saved_job)
        return saved_job
    except DataManagementArchiveLeaseLostError as exc:
        log_event(
            "[DATA_MANAGEMENT] Archive worker stopped after losing its job lease.",
            {"job_id": job_id, "operation": job.get("operation"), "error": str(exc)},
            level=logging.WARNING,
        )
        return None
    except DataManagementBackupLeaseLostError as exc:
        log_event(
            "[DATA_MANAGEMENT] Backup worker stopped after losing its job or source lease.",
            {"job_id": job_id, "operation": job.get("operation"), "error": str(exc)},
            level=logging.WARNING,
        )
        return None
    except DataManagementMigrationLeaseLostError as exc:
        log_event(
            "[DATA_MANAGEMENT] Migration worker stopped after losing its job lease.",
            {"job_id": job_id, "operation": job.get("operation"), "error": str(exc)},
            level=logging.WARNING,
        )
        return None
    except DataManagementRestoreLeaseLostError as exc:
        log_event(
            "[DATA_MANAGEMENT] Restore worker stopped after losing its job lease.",
            {"job_id": job_id, "operation": job.get("operation"), "error": str(exc)},
            level=logging.WARNING,
        )
        return None
    except Exception as exc:
        now = _now_iso()
        job.update({
            "status": DATA_MANAGEMENT_STATUS_FAILED,
            "updated_at": now,
            "completed_at": now,
            "last_heartbeat_at": now,
            "last_message": "Data Management job failed",
            "last_error": str(exc),
            "lease_holder_id": None,
            "lease_expires_at": None,
        })
        log_event(
            "[DATA_MANAGEMENT] Job processing failed.",
            {"job_id": job_id, "operation": job.get("operation"), "error": str(exc)},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        saved_job = _save_data_management_job(job)
        _record_data_management_job_event(
            saved_job.get("id"),
            "failed",
            saved_job,
            status=DATA_MANAGEMENT_STATUS_FAILED,
            message="Data Management job failed",
            details={"error": str(exc)},
        )
        _after_workspace_archive(saved_job)
        return saved_job
    finally:
        if release_backup_source_lock:
            _release_backup_source_lock(job)
        if release_migration_lock:
            _release_target_migration_coordinator(job)
            _release_migration_destination_lock(job)


def submit_data_management_job(app, job_id):
    executor = app.extensions.get("executor") if app else None
    if executor and has_request_context() and hasattr(executor, "submit_stored"):
        executor.submit_stored(
            f"data_management_{job_id}",
            process_data_management_job,
            job_id=job_id,
        )
        return True
    if executor and has_request_context() and hasattr(executor, "submit"):
        executor.submit(process_data_management_job, job_id)
        return True
    worker_thread = Thread(
        target=process_data_management_job,
        kwargs={"job_id": job_id},
        daemon=True,
        name=f"data-management-{job_id[:12]}",
    )
    worker_thread.start()
    return True


def build_scheduled_occurrence_id(backup_type, run_at):
    normalized_backup_type = backup_type if backup_type in DATA_MANAGEMENT_BACKUP_TYPES else DATA_MANAGEMENT_BACKUP_FULL
    scheduled_time = _parse_iso_datetime(run_at) or _now_utc()
    return f"data_management_{normalized_backup_type}_{scheduled_time.strftime('%Y%m%dT%H%MZ')}"


def check_due_data_management_jobs_once(app=None):
    settings = get_data_management_settings()
    current_time = _now_utc()
    recovery_results = recover_data_management_jobs(
        app=app,
        settings=settings,
        current_time=current_time,
    )
    _settle_open_workspace_archives()
    if not settings.get("enabled"):
        return recovery_results

    if _should_run_data_management_backup_retention_cleanup(settings, current_time):
        try:
            cleanup_expired_data_management_backups(
                settings=settings,
                current_time=current_time,
                requested_by="system",
                requested_by_email="system",
                manual_execution=False,
            )
            settings = get_data_management_settings()
        except Exception as exc:
            log_event(
                "[DATA_MANAGEMENT] Scheduled backup retention cleanup failed.",
                {"error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )

    queued_jobs = []
    for backup_type, next_key in (
        (DATA_MANAGEMENT_BACKUP_FULL, "next_full_backup_run_at"),
        (DATA_MANAGEMENT_BACKUP_PARTIAL, "next_partial_backup_run_at"),
    ):
        if backup_type == DATA_MANAGEMENT_BACKUP_PARTIAL and not settings.get("partial_backups_enabled"):
            continue
        next_run_at = _parse_iso_datetime(settings.get(next_key))
        if not next_run_at or current_time < next_run_at:
            continue
        occurrence_id = build_scheduled_occurrence_id(backup_type, next_run_at)
        job = queue_data_management_job(
            DATA_MANAGEMENT_OPERATION_BACKUP,
            backup_type=backup_type,
            requested_by="system",
            requested_by_email="system",
            scheduled=True,
            occurrence_id=occurrence_id,
        )
        queued_jobs.append(job)
        settings[next_key] = calculate_next_data_management_run(
            settings,
            backup_type=backup_type,
            current_time=current_time,
        ).isoformat()

    if queued_jobs:
        settings["last_settings_update_at"] = _now_iso()
        cosmos_settings_container.upsert_item(normalize_data_management_settings(existing_settings=settings))
        for job in queued_jobs:
            submitted = submit_data_management_job(app, job.get("id"))
            if not submitted:
                process_data_management_job(job.get("id"))

    return queued_jobs + recovery_results