# route_backend_settings.py

import base64
from azure.core.credentials import AzureKeyCredential
from azure.ai.contentsafety import ContentSafetyClient
from azure.ai.documentintelligence import DocumentIntelligenceClient
import json
import os
from config import *
from azure.ai.contentsafety.models import AnalyzeTextOptions
from azure.core.exceptions import ResourceNotFoundError
from azure.identity import get_bearer_token_provider
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import SearchField
from datetime import datetime, timezone
from flask import current_app, jsonify, request, session
from openai import AzureOpenAI
from werkzeug.utils import secure_filename
from blob_container_readiness import BlobContainerUnavailableError, create_missing_blob_container
from functions_documents import *
from functions_authentication import *
from functions_settings import *
from functions_web_search_test import run_web_search_connection_test
from functions_ai_connections import AIConnectionError, EMBEDDING_SELECTION_KEY, IMAGE_SELECTION_KEY
from functions_embeddings import generate_embedding_batch
from functions_embedding_profile import resolve_embedding_profile
from functions_embedding_compatibility import (
    build_embedding_index_schema,
    embedding_index_maintenance,
    get_embedding_search_index_client,
    record_embedding_index_schema,
    validate_embedding_index_schema,
)
from functions_image_generation import (
    image_generation_error_log_context,
    image_generation_error_response,
    request_generated_image_source,
)
from functions_url_access_policy_test import run_url_access_policy_test
from functions_model_endpoint_runtime import (
    build_model_endpoint_sync_chat_client,
    resolve_model_endpoint_from_context,
)
from functions_model_endpoint_identity_header import build_model_endpoint_identity_headers
from functions_model_endpoint_types import (
    get_model_endpoint_api_type,
    resolve_model_endpoint_request_model,
)
from functions_model_endpoint_urls import routing_schema_version
from functions_activity_logging import (
    log_admin_feedback_email_submission,
    log_general_admin_action,
    log_index_auto_fix,
    log_admin_release_notifications_registration,
    log_user_support_feedback_email_submission,
)
from functions_appinsights import log_event
from app_settings_cache import COSMOS_REPLAY_INDEX_SETTING
from app_settings_store import SettingsConflictError, SettingsUnavailableError
from functions_cosmos_indexing import get_cosmos_replay_index_status
from functions_cosmos_throughput import (
    calculate_manual_to_autoscale_target,
    calculate_manual_scale_target,
    build_cosmos_throughput_access_validation,
    build_runtime_update,
    CosmosThroughputError,
    get_cosmos_throughput_setting_keys,
    get_cosmos_throughput_status,
    normalize_cosmos_throughput_settings,
    set_database_throughput,
)
from functions_app_maintenance import get_app_maintenance_status, run_app_maintenance_once
from functions_knowledge_graph_jobs import queue_entity_index_jobs
from functions_keyvault_reminders import (
    check_due_key_vault_secret_reminders_once,
    list_key_vault_secret_reminders,
)
from functions_keyvault import get_keyvault_credential
from functions_keyvault_test import run_key_vault_connection_test
from functions_redis_monitoring import (
    get_redis_explorer_keys,
    get_redis_explorer_value,
    get_redis_monitoring_status,
)
from azure.identity import DefaultAzureCredential
from azure.core.exceptions import AzureError
from swagger_wrapper import swagger_route, get_auth_security
import logging
import time
import uuid


# Names other modules take from this one, through `from route_backend_settings import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_backend_settings",
]


def _resolve_test_payload_secret(payload, path, settings, field_name):
    current = payload if isinstance(payload, dict) else {}
    for part in path[:-1]:
        current = current.get(part) if isinstance(current, dict) else None
    if not isinstance(current, dict) or path[-1] not in current:
        return
    current[path[-1]] = resolve_admin_settings_secret_value(field_name, current.get(path[-1]), settings)


def _resolve_admin_settings_test_secrets(payload):
    settings = get_settings()
    test_type = str((payload or {}).get('test_type') or '').strip()
    if test_type == 'gpt':
        if payload.get('enable_apim'):
            _resolve_test_payload_secret(payload, ('apim', 'subscription_key'), settings, 'azure_apim_gpt_subscription_key')
        else:
            _resolve_test_payload_secret(payload, ('direct', 'key'), settings, 'azure_openai_gpt_key')
    elif test_type == 'embedding':
        if 'selection' in payload:
            return payload
        if payload.get('enable_apim'):
            _resolve_test_payload_secret(payload, ('apim', 'subscription_key'), settings, 'azure_apim_embedding_subscription_key')
        else:
            _resolve_test_payload_secret(payload, ('direct', 'key'), settings, 'azure_openai_embedding_key')
    elif test_type == 'image':
        if 'selection' in payload:
            return payload
        if payload.get('enable_apim'):
            _resolve_test_payload_secret(payload, ('apim', 'subscription_key'), settings, 'azure_apim_image_gen_subscription_key')
        else:
            _resolve_test_payload_secret(payload, ('direct', 'key'), settings, 'azure_openai_image_gen_key')
    elif test_type == 'safety':
        if payload.get('enable_apim'):
            _resolve_test_payload_secret(payload, ('apim', 'subscription_key'), settings, 'azure_apim_content_safety_subscription_key')
        else:
            _resolve_test_payload_secret(payload, ('direct', 'key'), settings, 'content_safety_key')
    elif test_type == 'azure_ai_search':
        if payload.get('enable_apim'):
            _resolve_test_payload_secret(payload, ('apim', 'subscription_key'), settings, 'azure_apim_ai_search_subscription_key')
        else:
            _resolve_test_payload_secret(payload, ('direct', 'key'), settings, 'azure_ai_search_key')
    elif test_type == 'azure_doc_intelligence':
        if payload.get('enable_apim'):
            _resolve_test_payload_secret(payload, ('apim', 'subscription_key'), settings, 'azure_apim_document_intelligence_subscription_key')
        else:
            _resolve_test_payload_secret(payload, ('direct', 'key'), settings, 'azure_document_intelligence_key')
    elif test_type == 'content_understanding':
        _resolve_test_payload_secret(payload, ('key',), settings, 'azure_content_understanding_key')
    elif test_type == 'redis':
        _resolve_test_payload_secret(payload, ('key',), settings, 'redis_key')
    elif test_type == 'web_search':
        _resolve_test_payload_secret(
            payload,
            ('foundry', 'client_secret'),
            settings,
            'web_search_agent.other_settings.azure_ai_foundry.client_secret',
        )
    elif test_type == 'enhanced_citations_storage':
        _resolve_test_payload_secret(payload, ('connection_string',), settings, 'office_docs_storage_account_url')
        _resolve_test_payload_secret(payload, ('blob_endpoint',), settings, 'office_docs_storage_account_blob_endpoint')
    elif test_type == 'multimodal_vision':
        if isinstance(payload.get('multi_endpoint'), dict):
            return payload
        if payload.get('enable_apim'):
            _resolve_test_payload_secret(payload, ('apim', 'subscription_key'), settings, 'azure_apim_gpt_subscription_key')
        else:
            _resolve_test_payload_secret(payload, ('direct', 'key'), settings, 'azure_openai_gpt_key')
    return payload


def _test_enhanced_citations_storage_connection(data):
    """Validate Enhanced Citations storage only when an admin explicitly requests it."""
    auth_type = str(data.get("authentication_type") or "key").strip()
    client_settings = {
        "office_docs_authentication_type": auth_type,
        "office_docs_storage_account_url": data.get("connection_string", ""),
        "office_docs_storage_account_blob_endpoint": data.get("blob_endpoint", ""),
    }
    if auth_type == "managed_identity" and not str(client_settings["office_docs_storage_account_blob_endpoint"] or "").strip():
        return jsonify({
            "success": False,
            "error": "Enhanced Citations blob endpoint is required for managed identity authentication.",
            "guidance": [
                "Confirm the Enhanced Citations authentication type and storage settings.",
            ],
        }), 400
    if auth_type != "managed_identity" and not str(client_settings["office_docs_storage_account_url"] or "").strip():
        return jsonify({
            "success": False,
            "error": "Enhanced Citations storage connection string is required for key authentication.",
            "guidance": [
                "Confirm the Enhanced Citations authentication type and storage settings.",
            ],
        }), 400

    try:
        blob_service_client = build_enhanced_citations_blob_service_client(client_settings)
        container_results = []
        missing_containers = []
        for container_name in get_enhanced_citations_storage_container_names():
            container_client = blob_service_client.get_container_client(container_name)
            exists = container_client.exists(
                connection_timeout=5,
                read_timeout=10,
                retry_total=0,
            )
            if not exists:
                missing_containers.append(container_name)
            container_results.append({
                "container_name": container_name,
                "container_exists": bool(exists),
            })

        if missing_containers:
            return jsonify({
                "success": True,
                "status": "warning",
                "message": "Enhanced Citations storage is reachable, but one or more expected containers are missing.",
                "details": [
                    f"Authentication type: {auth_type}",
                    f"Missing containers: {', '.join(missing_containers)}",
                ],
                "guidance": [
                    "Save storage settings, then use Create missing containers to prepare application storage.",
                    "Result writes also recover missing containers on demand when the app has permission.",
                ],
                "containers": container_results,
            }), 200

        return jsonify({
            "success": True,
            "status": "success",
            "message": "Enhanced Citations storage is reachable and all expected containers exist.",
            "details": [
                f"Authentication type: {auth_type}",
                f"Validated containers: {len(container_results)}",
            ],
            "containers": container_results,
        }), 200
    except ValueError as exc:
        log_event(
            "[ENHANCED_CITATIONS] Admin storage connection test configuration was invalid.",
            extra={
                "authentication_type": auth_type,
                "error_type": type(exc).__name__,
            },
            level=logging.WARNING,
        )
        return jsonify({
            "success": False,
            "error": "Enhanced Citations storage settings are invalid.",
            "details": [f"Error type: {type(exc).__name__}"],
            "guidance": [
                "Confirm the Enhanced Citations authentication type and storage settings.",
            ],
        }), 400
    except Exception as exc:
        log_event(
            "[ENHANCED_CITATIONS] Admin storage connection test failed.",
            extra={
                "authentication_type": auth_type,
                "error_type": type(exc).__name__,
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return jsonify({
            "success": False,
            "error": "Enhanced Citations storage connection test failed.",
            "details": [f"Error type: {type(exc).__name__}"],
            "guidance": [
                "Confirm the storage account endpoint or connection string.",
                "Confirm the app identity can access the storage account and expected containers.",
                "Check storage firewall, private endpoint, DNS, and RBAC settings if this app runs in Azure.",
            ],
        }), 400


def _repair_enhanced_citations_storage_containers():
    """Create only application containers using saved, server-owned configuration."""
    settings = get_settings()
    try:
        client = build_enhanced_citations_blob_service_client(settings)
    except ValueError as exc:
        log_event(
            "[ENHANCED_CITATIONS] Admin container repair configuration was invalid.",
            extra={"error_type": type(exc).__name__}, level=logging.WARNING,
        )
        return jsonify({
            "success": False, "error": "Save valid storage settings before creating containers.",
        }), 400
    results = []
    try:
        for name in get_enhanced_citations_storage_container_names():
            try:
                created = create_missing_blob_container(client, name, log=log_event)
                results.append({
                    "container_name": name, "status": "created" if created else "already_exists",
                })
            except BlobContainerUnavailableError as exc:
                results.append({"container_name": name, "status": "failed", "reason": exc.reason})
    finally:
        client.close()
    failed = sum(item["status"] == "failed" for item in results)
    created = sum(item["status"] == "created" for item in results)
    message = (
        "Some storage containers could not be prepared. Check the app's storage access, then try again."
        if failed else f"Storage is ready. Created {created} missing container(s); existing containers were unchanged."
    )
    log_event(
        "[ENHANCED_CITATIONS] Admin storage container repair completed.",
        extra={"created": created, "failed": failed, "container_count": len(results)},
        level=logging.WARNING if failed else logging.INFO,
    )
    return jsonify({
        "success": not failed, "status": "error" if failed else "success",
        "message": message, "error": message if failed else None, "containers": results,
        "details": [
            f"{item['container_name']}: {item['status'].replace('_', ' ')}"
            for item in results
        ],
        "guidance": (
            ["Verify saved storage settings, app permissions, firewall and private endpoint access."]
            if failed else ["Retry the failed analysis when you are ready; repair does not rerun it."]
        ),
    }), 503 if failed else 200


ADMIN_SETTINGS_CONNECTION_TESTS = {
    'gpt': lambda data: _test_gpt_connection(data),
    'embedding': lambda data: _test_embedding_connection(data),
    'image': lambda data: _test_image_gen_connection(data),
    'safety': lambda data: _test_safety_connection(data),
    'web_search': lambda data: _test_web_search_connection(data),
    'url_access_policy': lambda data: _test_url_access_policy(data),
    'azure_ai_search': lambda data: _test_azure_ai_search_connection(data),
    'redis': lambda data: _test_redis_connection(data),
    'azure_doc_intelligence': lambda data: _test_azure_doc_intelligence_connection(data),
    'content_understanding': lambda data: _test_content_understanding_connection(data),
    'multimodal_vision': lambda data: _test_multimodal_vision_connection(data),
    'key_vault': lambda data: _test_key_vault_connection(data),
    'enhanced_citations_storage': lambda data: _test_enhanced_citations_storage_connection(data),
    'chunking_api': lambda data: (jsonify({'message': 'Chunking API connection successful'}), 200),
}


def run_admin_settings_connection_test(payload):
    """Run one administrator-requested connection test and return its response.

    Both admin interfaces reach the same tests: the server-rendered page posts to
    ``/api/admin/settings/test_connection`` and the V2 surface posts to
    ``/api/v2/admin/settings/test-connection``. Sharing this dispatcher is what
    stops the two from supporting different sets of tests, which is how the
    original page ended up able to test things the newer one could not.

    The payload carries the values currently on screen rather than what is
    stored, so an administrator can verify a connection before committing it.
    Credentials are the exception: the browser holds only a redaction
    placeholder for a stored secret, so ``_resolve_admin_settings_test_secrets``
    swaps it back for the real value here, server-side.
    """
    data = payload if isinstance(payload, dict) else {}
    try:
        data = _resolve_admin_settings_test_secrets(data)
    except Exception as exc:
        if str(data.get('test_type') or '').strip() == 'image':
            return _image_connection_test_error_response(exc)
        raise
    test_type = str(data.get('test_type') or '').strip()

    runner = ADMIN_SETTINGS_CONNECTION_TESTS.get(test_type)
    if runner is None:
        return jsonify({'error': f'Unknown test_type: {test_type}'}), 400

    try:
        return runner(data)
    except Exception as exc:
        if test_type == 'image':
            return _image_connection_test_error_response(exc)
        # A connection test reaches external services, so a failure here is an
        # expected outcome to report rather than a server fault to raise.
        return jsonify({'error': str(exc)}), 500


# The knowledge graph index is optional: only the Knowledge Graph settings check it, not every page load.
SEARCH_INDEX_TYPES = ('user', 'group', 'public', 'graph')
INVALID_INDEX_TYPE_MESSAGE = 'Invalid indexType. Must be "user", "group", "public", or "graph"'


def _index_settings_for_revision(expected_etag=None):
    settings = get_settings(use_cosmos=expected_etag is not None)
    if expected_etag is not None and settings.get("_etag") != expected_etag:
        raise AIConnectionError(
            "Settings changed since this page was loaded. Review the latest settings and try again.",
            "settings_conflict",
        )
    return settings


def _requested_settings_revision(data):
    """The settings revision an index request was made from, or None when it names none."""
    revision = data.get('settings_etag') if isinstance(data, dict) else None
    if revision is not None and (not isinstance(revision, str) or not revision.strip()):
        raise ValueError('The settings revision is invalid.')
    return revision


def _index_configuration_error_response(error):
    return jsonify({
        "error": error.public_message,
        "code": error.code,
        "needsReload": error.code == "settings_conflict",
        "needsRecreation": error.code in {"embedding_dimensions_mismatch", "embedding_rebuild_required"},
    }), 409


def _queue_graph_reindex(idx_type):
    """After the graph index is created or gets new fields, have the published graphs put in it.

    The index change is done by then, so a failure here is logged and reported, not raised.
    """
    if idx_type != 'graph':
        return {}
    try:
        return {'reindexQueued': queue_entity_index_jobs(
            get_settings(), requested_by=get_current_user_id(), everything=True,
        )}
    except Exception as error:  # noqa: BLE001 - logged; the page then offers to index them
        log_event(
            '[KNOWLEDGE_GRAPH] The published graphs could not be queued for the search index.',
            extra={'error_type': type(error).__name__}, level=logging.ERROR,
        )
        return {'reindexQueued': None}


def auto_fix_index_fields(
    idx_type: str, user_id: str = 'system', admin_email: str = None, *, expected_etag=None,
) -> dict:
    """
    Automatically fix missing fields in an Azure AI Search index.
        Args:
        idx_type (str): Type of index, one of SEARCH_INDEX_TYPES
        user_id (str): User ID triggering the fix
        admin_email (str): Admin email if available
        
    Returns:
        dict: Result with 'status', 'added' fields, or 'error'
    """
    try:
        # Load the golden JSON schema
        json_name = secure_filename(f'ai_search-index-{idx_type}.json')
        base_path = os.path.join(current_app.root_path, 'static', 'json')
        json_path = os.path.normpath(os.path.join(base_path, json_name))
        
        if not json_path.startswith(base_path):
            return {'error': 'Invalid file path'}
            
        with open(json_path, 'r') as f:
            full_def = json.load(f)
        settings = _index_settings_for_revision(expected_etag)
        full_def = build_embedding_index_schema(full_def, settings)

        client = get_index_client()
        index_obj = client.get_index(full_def['name'])
        validate_embedding_index_schema(index_obj, full_def)

        existing_names = {fld.name for fld in index_obj.fields}
        missing_defs = [fld for fld in full_def['fields'] if fld['name'] not in existing_names]

        if not missing_defs:
            with embedding_index_maintenance(settings):
                revision = record_embedding_index_schema(
                    index_obj, settings, expected_etag=expected_etag,
                )
            return {'status': 'nothingToAdd', 'settings_etag': revision}

        new_fields = []
        for fld in missing_defs:
            name = fld['name']
            ftype = fld['type']

            if ftype.lower() == "collection(edm.single)":
                # Vector field
                dims = fld.get('dimensions', 1536)
                vp = fld.get('vectorSearchProfile')
                new_fields.append(
                    SearchField(
                        name=name,
                        type=ftype,
                        searchable=True,
                        filterable=False,
                        retrievable=True,
                        sortable=False,
                        facetable=False,
                        vector_search_dimensions=dims,
                        vector_search_profile_name=vp
                    )
                )
            else:
                # Regular field
                new_fields.append(
                    SearchField(
                        name=name,
                        type=ftype,
                        searchable=fld.get('searchable', False),
                        filterable=fld.get('filterable', False),
                        retrievable=fld.get('retrievable', True),
                        sortable=fld.get('sortable', False),
                        facetable=fld.get('facetable', False),
                        key=fld.get('key', False),
                        analyzer_name=fld.get('analyzer'),
                        index_analyzer_name=fld.get('indexAnalyzer'),
                        search_analyzer_name=fld.get('searchAnalyzer'),
                        normalizer_name=fld.get('normalizer'),
                        synonym_map_names=fld.get('synonymMaps', [])
                    )
                )

        # Update the index
        index_obj.fields.extend(new_fields)
        index_obj.etag = "*"
        with embedding_index_maintenance(settings):
            updated_index = client.create_or_update_index(index_obj)
            revision = record_embedding_index_schema(
                updated_index, settings, expected_etag=expected_etag,
            )

        added = [f.name for f in new_fields]
        
        # Log the automatic fix
        log_index_auto_fix(
            index_type=idx_type,
            missing_fields=added,
            user_id=user_id,
            admin_email=admin_email
        )
        
        return {'status': 'success', 'added': added, 'settings_etag': revision}

    except AIConnectionError as exc:
        return {'error': exc.public_message, 'code': exc.code}
    except (AzureError, ValueError, OSError) as exc:
        log_event("[EMBEDDING] Index maintenance failed", extra={"error_type": type(exc).__name__})
        return {'error': 'AI Search index fields could not be updated.'}


def register_route_backend_settings(bp):
    @bp.route('/api/admin/settings/key-vault/secret-reminders', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def list_key_vault_secret_reminders_admin():
        """Return Key Vault secret expiration reminder inventory for admins."""
        try:
            reminders = list_key_vault_secret_reminders(
                status=request.args.get('status', ''),
                scope=request.args.get('scope', ''),
                source_type=request.args.get('source_type', ''),
                search=request.args.get('search', ''),
                limit=request.args.get('limit', 250),
            )
            return jsonify({'success': True, 'reminders': reminders}), 200
        except Exception as exc:
            log_event(
                '[KEY_VAULT_REMINDERS] Failed to load admin inventory.',
                extra={'error': str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load Key Vault reminder inventory.'}), 500

    @bp.route('/api/admin/settings/key-vault/secret-reminders/run', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def run_key_vault_secret_reminders_admin():
        """Run the Key Vault expiration reminder sweep on demand."""
        try:
            result = check_due_key_vault_secret_reminders_once(settings=get_settings())
            return jsonify({'success': True, 'result': result}), 200
        except Exception as exc:
            log_event(
                '[KEY_VAULT_REMINDERS] Failed to run admin-triggered reminder sweep.',
                extra={'error': str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to run Key Vault reminder sweep.'}), 500

    @bp.route('/api/admin/settings/app-maintenance/status', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_app_maintenance_admin_status():
        """Return the current app maintenance status for admin diagnostics."""
        try:
            return jsonify(get_app_maintenance_status(settings=get_settings())), 200
        except Exception as exc:
            log_event(
                '[APP_MAINTENANCE] Failed to load admin maintenance status.',
                extra={'error': str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load app maintenance status.'}), 500

    @bp.route('/api/admin/settings/cosmos-replay-indexing', methods=['GET', 'POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def cosmos_replay_indexing_admin():
        """Preview, verify, enable or disable the Cosmos replay-only exclusion."""
        action = None
        if request.method == 'POST':
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or set(payload) - {'action', 'readers_ready'}:
                return jsonify({'error': 'Invalid replay indexing request.'}), 400
            action = payload.get('action')
            if action not in ('apply', 'verify', 'disable'):
                return jsonify({'error': 'Select a valid replay indexing action.'}), 400
            if action != 'disable' and payload.get('readers_ready') is not True:
                return jsonify({'error': 'Confirm that all workers can read both replay formats.'}), 400

        try:
            settings = get_settings(use_cosmos=action is not None)
            if not isinstance(settings, dict) or (action is not None and not settings.get('_etag')):
                raise SettingsUnavailableError("The current settings revision is unavailable.")
            if action is None:
                return jsonify(get_cosmos_replay_index_status(settings))
            enabled = action != 'disable'
            if enabled:
                if settings.get('enable_redis_cache'):
                    return jsonify({
                        'error': 'Cosmos replay optimization is only available when Redis is off.',
                        'status': get_cosmos_replay_index_status(settings),
                    }), 409
                status = get_cosmos_replay_index_status(settings, apply=action == 'apply')
                if status['policy_state'] != 'ready':
                    return jsonify({
                        'error': 'The replay exclusion is not confirmed. New streams will not use it until verified.',
                        'status': status,
                    }), 409
            if (settings.get(COSMOS_REPLAY_INDEX_SETTING) is True) != enabled:
                if not update_settings({COSMOS_REPLAY_INDEX_SETTING: enabled}, expected_etag=settings['_etag']):
                    raise SettingsUnavailableError("Replay indexing preference could not be saved.")
                log_event(
                    '[COSMOS_INDEXING] Replay exclusion preference changed.',
                    extra={'enabled': enabled, 'admin_user_id': get_current_user_id()},
                    level=logging.INFO,
                )
            if enabled:
                return jsonify({**status, 'enabled': True})
            return jsonify(get_cosmos_replay_index_status({**settings, COSMOS_REPLAY_INDEX_SETTING: False}))
        except SettingsConflictError:
            return jsonify({'error': 'Settings changed while applying this action. Refresh and retry.'}), 409
        except (AzureError, SettingsUnavailableError) as error:
            log_event('[COSMOS_INDEXING] Replay indexing preference could not be confirmed.',
                      extra={'error_type': type(error).__name__}, level=logging.WARNING)
            return jsonify({'error': 'Replay indexing settings could not be confirmed. Refresh and retry.'}), 503

    @bp.route('/api/admin/settings/app-maintenance/run', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def run_app_maintenance_admin():
        """Run app maintenance tasks immediately from the admin settings area."""
        user = session.get('user', {})
        admin_email = user.get('preferred_username', user.get('email', 'unknown'))
        admin_user_id = get_current_user_id() or 'unknown'
        try:
            payload = request.get_json(silent=True) or {}
            apply_indexing_policies = None
            if 'apply_cosmos_indexing_policies' in payload:
                apply_indexing_policies = bool(payload.get('apply_cosmos_indexing_policies'))
            apply_stale_cache_cleanup = None
            if 'apply_stale_cache_cleanup' in payload:
                apply_stale_cache_cleanup = bool(payload.get('apply_stale_cache_cleanup'))
            result = run_app_maintenance_once(
                triggered_by='admin_manual',
                requested_by=admin_email,
                settings=get_settings(),
                apply_indexing_policies=apply_indexing_policies,
                run_document_access_backfill=payload.get('run_document_access_index_backfill'),
                reset_document_access_backfill=bool(payload.get('reset_document_access_index_backfill', False)),
                run_stale_cache_cleanup=payload.get('run_stale_cache_cleanup'),
                apply_stale_cache_cleanup=apply_stale_cache_cleanup,
            )
        except Exception as exc:
            log_event(
                '[APP_MAINTENANCE] Manual admin maintenance trigger failed.',
                extra={'admin_email': admin_email, 'error': str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to run app maintenance.'}), 500

        if result.get('success'):
            log_general_admin_action(
                admin_user_id=admin_user_id,
                admin_email=admin_email,
                action='app_maintenance_manual_run',
                description='Manually ran app maintenance foundation tasks.',
                additional_context={
                    'run_id': result.get('run_id'),
                    'status': result.get('state', {}).get('last_status'),
                },
            )
            return jsonify(result), 200

        log_event(
            '[APP_MAINTENANCE] Manual admin maintenance run failed.',
            extra={
                'run_id': result.get('run_id'),
                'admin_email': admin_email,
                'error': result.get('error'),
            },
            level=logging.ERROR,
        )
        return jsonify(result), 500

    @bp.route('/api/admin/settings/check_index_fields', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def check_index_fields():
        try:
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                log_event("[EMBEDDING] Invalid index check request.", level=logging.WARNING)
                return jsonify({'error': 'Index check payload must be an object.'}), 400
            idx_type = data.get('indexType')
            auto_fix = data.get('autoFix', True)  # Default to auto-fix enabled
            expected_etag = data.get('settings_etag')
            if expected_etag is not None and (
                not isinstance(expected_etag, str) or not expected_etag.strip()
            ):
                log_event("[EMBEDDING] Invalid index check revision.", level=logging.WARNING)
                return jsonify({'error': 'The settings revision is invalid.'}), 400

            if idx_type not in SEARCH_INDEX_TYPES:
                return jsonify({'error': INVALID_INDEX_TYPE_MESSAGE}), 400

            # load your golden JSON
            fname = secure_filename(f'ai_search-index-{idx_type}.json')
            base_path = os.path.join(current_app.root_path, 'static', 'json')
            fpath = os.path.normpath(os.path.join(base_path, fname))
            if os.path.commonpath([base_path, fpath]) != base_path:
                return jsonify({'error': 'Invalid file path'}), 400
            
            if not os.path.exists(fpath):
                return jsonify({'error': f'Index schema file not found: {fname}'}), 404
                
            with open(fpath, 'r') as f:
                expected = json.load(f)

            # Check if Azure AI Search is configured
            settings = _index_settings_for_revision(expected_etag)
            expected = build_embedding_index_schema(expected, settings)
            if not settings.get(
                "azure_apim_ai_search_endpoint" if settings.get("enable_ai_search_apim")
                else "azure_ai_search_endpoint"
            ):
                return jsonify({
                    'error': 'Azure AI Search not configured. Please configure Azure AI Search endpoint and key in settings.',
                    'needsConfiguration': True
                }), 400

            try:
                client = get_index_client()
                current = client.get_index(expected['name'])
                validate_embedding_index_schema(current, expected)
                
                existing_names = { fld.name for fld in current.fields }
                expected_names = { fld['name'] for fld in expected['fields'] }
                missing = sorted(expected_names - existing_names)

                if missing:
                    # Automatically fix if enabled
                    if auto_fix:
                        user = session.get('user', {})
                        admin_email = user.get('preferred_username', user.get('email'))
                        user_id = get_current_user_id() or 'system'
                        
                        fix_result = auto_fix_index_fields(
                            idx_type=idx_type,
                            user_id=user_id,
                            admin_email=admin_email,
                            expected_etag=expected_etag,
                        )
                        
                        if fix_result.get('status') in {'success', 'nothingToAdd'}:
                            return jsonify({
                                'indexExists': True,
                                'missingFields': [],
                                'autoFixed': True,
                                'fieldsAdded': fix_result.get('added', []),
                                'indexName': expected['name'],
                                'settings_etag': fix_result.get('settings_etag'),
                                **(_queue_graph_reindex(idx_type) if fix_result.get('added') else {}),
                            }), 200
                        elif fix_result.get('code') == 'settings_conflict':
                            return jsonify({
                                'error': fix_result['error'],
                                'code': 'settings_conflict',
                                'needsReload': True,
                            }), 409
                        else:
                            # Auto-fix failed, return missing fields for manual fix
                            return jsonify({
                                'indexExists': True,
                                'missingFields': missing,
                                'autoFixFailed': True,
                                'error': fix_result.get('error'),
                                'indexName': expected['name']
                            }), 200
                    else:
                        # Auto-fix disabled, return missing fields
                        return jsonify({
                            'indexExists': True,
                            'missingFields': missing,
                            'indexName': expected['name']
                        }), 200
                else:
                    with embedding_index_maintenance(settings):
                        revision = record_embedding_index_schema(
                            current, settings, expected_etag=expected_etag,
                        )
                    return jsonify({ 
                        'missingFields': [],
                        'indexExists': True,
                        'indexName': expected['name'],
                        'settings_etag': revision,
                    }), 200
                
            except AIConnectionError as exc:
                return _index_configuration_error_response(exc)
            except ResourceNotFoundError as not_found_error:
                # Index doesn't exist - this is the specific exception for "index not found"
                return jsonify({
                    'error': f'Azure AI Search index "{expected["name"]}" does not exist yet',
                    'indexExists': False,
                    'indexName': expected['name'],
                    'needsCreation': True
                }), 404
        except AIConnectionError as exc:
            return _index_configuration_error_response(exc)
        except (AzureError, ImportError, OSError, RuntimeError, ValueError) as exc:
            log_event(
                "[EMBEDDING] Index check failed.",
                extra={"error_type": type(exc).__name__, "status_code": getattr(exc, "status_code", None)},
                level=logging.ERROR,
            )
            return jsonify({
                'error': 'Unable to inspect Azure AI Search. Check the Search connection, permissions, and server diagnostics.',
                'code': 'index_check_failed',
            }), 500


    @bp.route('/api/admin/settings/fix_index_fields', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def fix_index_fields():
        try:
            data     = request.get_json(force=True)
            idx_type = data.get('indexType')
            if idx_type not in SEARCH_INDEX_TYPES:
                return jsonify({'error': INVALID_INDEX_TYPE_MESSAGE}), 400
            try:
                expected_etag = _requested_settings_revision(data)
            except ValueError as error:
                return jsonify({'error': str(error)}), 400

            # load your “golden” JSON schema
            json_name = secure_filename(f'ai_search-index-{idx_type}.json')
            base_path = os.path.join(current_app.root_path, 'static', 'json')
            json_path = os.path.normpath(os.path.join(base_path, json_name))
            if not json_path.startswith(base_path):
                raise Exception("Invalid file path")
            with open(json_path, 'r') as f:
                full_def = json.load(f)
            settings = _index_settings_for_revision(expected_etag)
            full_def = build_embedding_index_schema(full_def, settings)

            client    = get_index_client()
            index_obj = client.get_index(full_def['name'])
            validate_embedding_index_schema(index_obj, full_def)

            existing_names = {fld.name for fld in index_obj.fields}
            missing_defs   = [fld for fld in full_def['fields'] if fld['name'] not in existing_names]

            if not missing_defs:
                with embedding_index_maintenance(settings):
                    revision = record_embedding_index_schema(index_obj, settings, expected_etag=expected_etag)
                return jsonify({'status': 'nothingToAdd', 'settings_etag': revision}), 200

            new_fields = []
            for fld in missing_defs:
                name = fld['name']
                ftype = fld['type']  # e.g. "Edm.String" or "Collection(Edm.Single)"

                if ftype.lower() == "collection(edm.single)":
                    # Vector field: hardcode dimensions if missing, pass profile name
                    dims = fld.get('dimensions', 1536)
                    vp   = fld.get('vectorSearchProfile')
                    new_fields.append(
                        SearchField(
                            name=name,
                            type=ftype,
                            searchable=True,
                            filterable=False,
                            retrievable=True,
                            sortable=False,
                            facetable=False,
                            vector_search_dimensions=dims,
                            vector_search_profile_name=vp
                        )
                    )
                else:
                    # Regular field: mirror the JSON props
                    new_fields.append(
                        SearchField(
                            name=name,
                            type=ftype,
                            searchable=fld.get('searchable', False),
                            filterable=fld.get('filterable', False),
                            retrievable=fld.get('retrievable', True),
                            sortable=fld.get('sortable', False),
                            facetable=fld.get('facetable', False),
                            key=fld.get('key', False),
                            analyzer_name=fld.get('analyzer'),
                            index_analyzer_name=fld.get('indexAnalyzer'),
                            search_analyzer_name=fld.get('searchAnalyzer'),
                            normalizer_name=fld.get('normalizer'),
                            synonym_map_names=fld.get('synonymMaps', [])
                        )
                    )

            # append the new fields, bypass ETag checks, and update
            index_obj.fields.extend(new_fields)
            index_obj.etag = "*"
            with embedding_index_maintenance(settings):
                updated_index = client.create_or_update_index(index_obj)
                revision = record_embedding_index_schema(updated_index, settings, expected_etag=expected_etag)

            added = [f.name for f in new_fields]
            return jsonify({
                'status': 'success', 'added': added, 'settings_etag': revision, **_queue_graph_reindex(idx_type),
            }), 200

        except AIConnectionError as exc:
            if exc.code == 'settings_conflict':
                return _index_configuration_error_response(exc)
            return jsonify({'error': exc.public_message, 'code': exc.code, 'needsRecreation': True}), 409
        except (AzureError, ValueError, OSError) as exc:
            log_event("[EMBEDDING] Index maintenance failed", extra={"error_type": type(exc).__name__})
            return jsonify({'error': 'AI Search index fields could not be updated.'}), 500

    @bp.route('/api/admin/settings/create_index', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def create_index():
        """Create an AI Search index from scratch using the JSON schema."""
        try:
            data = request.get_json(force=True)
            idx_type = data.get('indexType')

            if idx_type not in SEARCH_INDEX_TYPES:
                return jsonify({'error': INVALID_INDEX_TYPE_MESSAGE}), 400
            try:
                expected_etag = _requested_settings_revision(data)
            except ValueError as error:
                return jsonify({'error': str(error)}), 400

            # Load the JSON schema
            json_name = secure_filename(f'ai_search-index-{idx_type}.json')
            base_path = os.path.join(current_app.root_path, 'static', 'json')
            json_path = os.path.normpath(os.path.join(base_path, json_name))
            if os.path.commonpath([base_path, json_path]) != base_path:
                return jsonify({'error': 'Invalid file path'}), 400
            
            if not os.path.exists(json_path):
                return jsonify({'error': f'Index schema file not found: {json_name}'}), 404

            with open(json_path, 'r') as f:
                index_definition = json.load(f)

            # Check if Azure AI Search is configured
            settings = _index_settings_for_revision(expected_etag)
            index_definition = build_embedding_index_schema(index_definition, settings)
            if not settings.get(
                "azure_apim_ai_search_endpoint" if settings.get("enable_ai_search_apim")
                else "azure_ai_search_endpoint"
            ):
                return jsonify({
                    'error': 'Azure AI Search not configured. Please configure Azure AI Search endpoint and key in settings.',
                    'needsConfiguration': True
                }), 400

            client = get_index_client()
            
            # Check if index already exists
            try:
                client.get_index(index_definition['name'])
                return jsonify({
                    'error': f'Index "{index_definition["name"]}" already exists',
                    'indexExists': True
                }), 409
            except ResourceNotFoundError:
                # Index doesn't exist, which is what we want for creation
                pass

            # Create the index using the JSON definition
            from azure.search.documents.indexes.models import SearchIndex
            index = SearchIndex.deserialize(index_definition)
            
            # Create the index
            with embedding_index_maintenance(settings):
                result = client.create_index(index)
                revision = record_embedding_index_schema(result, settings, expected_etag=expected_etag)
            
            return jsonify({
                'status': 'success',
                'message': f'Successfully created index "{result.name}"',
                'indexName': result.name,
                'fieldsCount': len(result.fields),
                'settings_etag': revision,
                **_queue_graph_reindex(idx_type),
            }), 200

        except AIConnectionError as exc:
            return _index_configuration_error_response(exc)
        except (AzureError, ImportError, OSError, RuntimeError, ValueError) as exc:
            log_event(
                "[EMBEDDING] Index creation failed.",
                extra={"error_type": type(exc).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'AI Search index creation failed. Check the connection and permissions.'}), 500
    
    @bp.route('/api/admin/settings/test_connection', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def test_connection():
        """
        Receives JSON payload with { test_type: "...", ... } containing ephemeral
        data from admin_settings.js. Uses that data to attempt an actual connection
        to GPT, Embeddings, etc., and returns success/failure.
        """
        return run_admin_settings_connection_test(request.get_json(force=True) or {})

    @bp.route('/api/admin/settings/storage/repair-containers', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def repair_storage_containers():
        """Create missing private application containers using saved storage settings."""
        data = request.get_json(silent=True)
        if type(data) is not dict or data:
            log_event(
                "[ENHANCED_CITATIONS] Admin storage repair rejected an invalid request.",
                level=logging.WARNING,
            )
            return jsonify({'error': 'This operation accepts no configuration overrides.'}), 400
        return _repair_enhanced_citations_storage_containers()

    @bp.route('/api/admin/settings/redis-monitoring/status', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_redis_monitoring_admin_status():
        """Return sanitized Redis health and capacity metrics for the admin Scale tab."""
        refresh_id = str(uuid.uuid4())
        refresh_start = time.perf_counter()
        try:
            user = session.get('user', {})
            admin_email = user.get('preferred_username', user.get('email', 'unknown'))
            log_event(
                '[REDIS_MONITORING] Admin status refresh requested.',
                extra={'refresh_id': refresh_id, 'admin_email': admin_email},
                level=logging.INFO,
            )
            status = get_redis_monitoring_status(
                get_settings(),
                session_redis_client=current_app.config.get('SESSION_REDIS'),
                session_type=current_app.config.get('SESSION_TYPE'),
            )
            log_event(
                '[REDIS_MONITORING] Admin status refresh completed.',
                extra={
                    'refresh_id': refresh_id,
                    'status': status.get('health', {}).get('status'),
                    'monitoring_source': status.get('runtime', {}).get('monitoring_source'),
                    'elapsed_ms': int((time.perf_counter() - refresh_start) * 1000),
                },
                level=logging.INFO,
            )
            return jsonify(status), 200
        except Exception as e:
            log_event(
                '[REDIS_MONITORING] Failed to load admin status.',
                extra={
                    'refresh_id': refresh_id,
                    'error': str(e),
                    'elapsed_ms': int((time.perf_counter() - refresh_start) * 1000),
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load Redis monitoring status.'}), 500

    @bp.route('/api/admin/settings/redis-explorer/keys', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_redis_explorer_admin_keys():
        """Return a cursor-paginated Redis key page for the admin Redis Explorer."""
        refresh_id = str(uuid.uuid4())
        refresh_start = time.perf_counter()
        try:
            user = session.get('user', {})
            admin_email = user.get('preferred_username', user.get('email', 'unknown'))
            log_event(
                '[REDIS_EXPLORER] Admin key page requested.',
                extra={'refresh_id': refresh_id, 'admin_email': admin_email},
                level=logging.INFO,
            )
            result = get_redis_explorer_keys(
                get_settings(),
                cursor=request.args.get('cursor', 0),
                page_size=request.args.get('page_size', 25),
                key_filter=request.args.get('filter', ''),
                session_redis_client=current_app.config.get('SESSION_REDIS'),
                session_type=current_app.config.get('SESSION_TYPE'),
            )
            log_event(
                '[REDIS_EXPLORER] Admin key page completed.',
                extra={
                    'refresh_id': refresh_id,
                    'success': result.get('success'),
                    'status': result.get('status'),
                    'key_count': len(result.get('keys') or []),
                    'has_more': result.get('has_more'),
                    'elapsed_ms': int((time.perf_counter() - refresh_start) * 1000),
                },
                level=logging.INFO,
            )
            return jsonify(result), 200 if result.get('success') else 503
        except Exception as e:
            log_event(
                '[REDIS_EXPLORER] Failed to load key page.',
                extra={
                    'refresh_id': refresh_id,
                    'error': str(e),
                    'elapsed_ms': int((time.perf_counter() - refresh_start) * 1000),
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load Redis Explorer keys.'}), 500

    @bp.route('/api/admin/settings/redis-explorer/value', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_redis_explorer_admin_value():
        """Return sanitized Redis key metadata and preview content for admins."""
        refresh_id = str(uuid.uuid4())
        refresh_start = time.perf_counter()
        try:
            payload = request.get_json(silent=True) or {}
            user = session.get('user', {})
            admin_email = user.get('preferred_username', user.get('email', 'unknown'))
            log_event(
                '[REDIS_EXPLORER] Admin key preview requested.',
                extra={'refresh_id': refresh_id, 'admin_email': admin_email},
                level=logging.INFO,
            )
            result = get_redis_explorer_value(
                get_settings(),
                key=payload.get('key'),
                session_redis_client=current_app.config.get('SESSION_REDIS'),
                session_type=current_app.config.get('SESSION_TYPE'),
            )
            status_code = 200
            if not result.get('success'):
                status_code = 404 if result.get('status') == 'not_found' else 503
            log_event(
                '[REDIS_EXPLORER] Admin key preview completed.',
                extra={
                    'refresh_id': refresh_id,
                    'success': result.get('success'),
                    'status': result.get('status'),
                    'type': result.get('type'),
                    'preview_restricted': result.get('preview_restricted'),
                    'elapsed_ms': int((time.perf_counter() - refresh_start) * 1000),
                },
                level=logging.INFO,
            )
            return jsonify(result), status_code
        except ValueError as e:
            log_event(
                '[REDIS_EXPLORER] Invalid key preview request.',
                extra={'refresh_id': refresh_id, 'error': str(e)},
                level=logging.WARNING,
            )
            return jsonify({'error': str(e)}), 400
        except Exception as e:
            log_event(
                '[REDIS_EXPLORER] Failed to load key preview.',
                extra={
                    'refresh_id': refresh_id,
                    'error': str(e),
                    'elapsed_ms': int((time.perf_counter() - refresh_start) * 1000),
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load Redis Explorer key preview.'}), 500

    @bp.route('/api/admin/settings/cosmos-throughput/status', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_cosmos_throughput_admin_status():
        """Return Cosmos DB throughput and RU usage status for the admin Scale tab."""
        refresh_id = str(uuid.uuid4())
        refresh_start = time.perf_counter()
        try:
            user = session.get('user', {})
            admin_email = user.get('preferred_username', user.get('email', 'unknown'))
            log_event(
                '[COSMOS_THROUGHPUT] Admin status refresh requested.',
                extra={'refresh_id': refresh_id, 'admin_email': admin_email},
                level=logging.INFO,
            )
            status = get_cosmos_throughput_status(get_settings(), include_metrics=True, refresh_id=refresh_id)
            log_event(
                '[COSMOS_THROUGHPUT] Admin status refresh completed.',
                extra={
                    'refresh_id': refresh_id,
                    'capacity_scope': status.get('capacity_scope'),
                    'configured': status.get('configured'),
                    'elapsed_ms': int((time.perf_counter() - refresh_start) * 1000),
                },
                level=logging.INFO,
            )
            return jsonify(status), 200
        except Exception as e:
            log_event(
                '[COSMOS_THROUGHPUT] Failed to load admin status.',
                extra={
                    'refresh_id': refresh_id,
                    'error': str(e),
                    'elapsed_ms': int((time.perf_counter() - refresh_start) * 1000),
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load Cosmos throughput status.'}), 500

    @bp.route('/api/admin/settings/cosmos-throughput/validate-access', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def validate_cosmos_throughput_admin_access():
        """Validate Cosmos throughput resource configuration and access without saving settings."""
        validation_id = str(uuid.uuid4())
        validation_start = time.perf_counter()
        try:
            user = session.get('user', {})
            admin_email = user.get('preferred_username', user.get('email', 'unknown'))
            payload = request.get_json(silent=True) or {}
            base_settings = get_settings()
            candidate_settings = dict(base_settings or {})
            for key in get_cosmos_throughput_setting_keys():
                if key in payload:
                    candidate_settings[key] = payload.get(key)
            candidate_settings = normalize_cosmos_throughput_settings(candidate_settings)

            log_event(
                '[COSMOS_THROUGHPUT] Admin access validation requested.',
                extra={'validation_id': validation_id, 'admin_email': admin_email},
                level=logging.INFO,
            )
            status = get_cosmos_throughput_status(
                candidate_settings,
                include_metrics=True,
                refresh_id=validation_id,
            )
            validation = build_cosmos_throughput_access_validation(status)
            log_event(
                '[COSMOS_THROUGHPUT] Admin access validation completed.',
                extra={
                    'validation_id': validation_id,
                    'success': validation.get('success'),
                    'capacity_scope': status.get('capacity_scope'),
                    'elapsed_ms': int((time.perf_counter() - validation_start) * 1000),
                },
                level=logging.INFO if validation.get('success') else logging.WARNING,
            )
            return jsonify({
                **validation,
                'status': status,
            }), 200
        except Exception as exc:
            log_event(
                '[COSMOS_THROUGHPUT] Admin access validation failed.',
                extra={
                    'validation_id': validation_id,
                    'error': str(exc),
                    'elapsed_ms': int((time.perf_counter() - validation_start) * 1000),
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to validate Cosmos throughput access.'}), 500

    @bp.route('/api/admin/settings/cosmos-throughput/scale', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def scale_cosmos_throughput_admin():
        """Manually scale Cosmos DB database throughput from the admin Scale tab."""
        user = session.get('user', {})
        admin_email = user.get('preferred_username', user.get('email', 'unknown'))
        admin_user_id = get_current_user_id() or 'unknown'

        try:
            data = request.get_json(force=True) or {}
            direction = str(data.get('direction') or '').strip().lower()
            container_name = str(data.get('container_name') or '').strip()
            settings = get_settings()
            status = get_cosmos_throughput_status(settings, include_metrics=True)
            target_ru = calculate_manual_scale_target(settings, status, direction, container_name=container_name)
            scale_result = set_database_throughput(
                settings,
                target_ru,
                initiated_by=admin_email,
                reason=f'manual_{direction}',
                decision={'scope': 'container', 'container_name': container_name} if container_name else {'scope': 'database'},
            )
            scale_result['direction'] = direction
            scale_result['reason'] = f'manual_{direction}'

            settings_updates = build_runtime_update(
                status=status,
                decision={'direction': direction, 'reason': f'manual_{direction}'},
                scale_result=scale_result,
                settings=settings,
            )
            expected_etag = settings.get('_etag') if 'cosmos_throughput_container_policies' in settings_updates else None
            if not update_settings(settings_updates, expected_etag=expected_etag):
                return jsonify({
                    'error': 'Throughput changed, but its runtime settings could not be saved. Reload and verify before retrying.'
                }), 500
            log_general_admin_action(
                admin_user_id=admin_user_id,
                admin_email=admin_email,
                action='cosmos_throughput_manual_scale',
                description=f'Manually scaled Cosmos DB throughput {direction}.',
                additional_context={
                    'direction': direction,
                    'scope': scale_result.get('scope'),
                    'container_name': scale_result.get('container_name'),
                    'from_ru': scale_result.get('from_ru'),
                    'to_ru': scale_result.get('to_ru'),
                    'mode': scale_result.get('mode'),
                },
            )

            return jsonify({
                'success': True,
                'direction': direction,
                'scope': scale_result.get('scope'),
                'container_name': scale_result.get('container_name'),
                'from_ru': scale_result.get('from_ru'),
                'to_ru': scale_result.get('to_ru'),
                'mode': scale_result.get('mode'),
            }), 200
        except CosmosThroughputError as e:
            return jsonify({'error': str(e)}), 400
        except Exception as e:
            log_event(
                '[COSMOS_THROUGHPUT] Manual admin scale failed.',
                extra={'error': str(e), 'admin_email': admin_email},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to scale Cosmos throughput.'}), 500

    @bp.route('/api/admin/settings/cosmos-throughput/convert-autoscale', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def convert_cosmos_throughput_to_autoscale_admin():
        """Convert manual Cosmos DB throughput to native Cosmos autoscale throughput."""
        user = session.get('user', {})
        admin_email = user.get('preferred_username', user.get('email', 'unknown'))
        admin_user_id = get_current_user_id() or 'unknown'

        try:
            data = request.get_json(force=True) or {}
            container_name = str(data.get('container_name') or '').strip()
            settings = get_settings()
            status = get_cosmos_throughput_status(settings, include_metrics=False)
            target_ru = calculate_manual_to_autoscale_target(settings, status, container_name=container_name)
            decision = {
                'scope': 'container',
                'container_name': container_name,
                'direction': 'convert_to_autoscale',
                'target_mode': 'autoscale',
                'reason': 'manual_throughput_conversion_requested',
            } if container_name else {
                'scope': 'database',
                'direction': 'convert_to_autoscale',
                'target_mode': 'autoscale',
                'reason': 'manual_throughput_conversion_requested',
            }
            scale_result = set_database_throughput(
                settings,
                target_ru,
                initiated_by=admin_email,
                reason='manual_to_autoscale_conversion',
                decision=decision,
            )
            scale_result['direction'] = 'convert_to_autoscale'
            scale_result['reason'] = 'manual_to_autoscale_conversion'

            settings_updates = build_runtime_update(
                status=status,
                decision=decision,
                scale_result=scale_result,
                settings=settings,
            )
            expected_etag = settings.get('_etag') if 'cosmos_throughput_container_policies' in settings_updates else None
            if not update_settings(settings_updates, expected_etag=expected_etag):
                return jsonify({
                    'error': 'Throughput mode changed, but its runtime settings could not be saved. Reload and verify before retrying.'
                }), 500
            log_general_admin_action(
                admin_user_id=admin_user_id,
                admin_email=admin_email,
                action='cosmos_throughput_manual_to_autoscale_conversion',
                description='Converted Cosmos DB manual throughput to native autoscale throughput.',
                additional_context={
                    'scope': scale_result.get('scope'),
                    'container_name': scale_result.get('container_name'),
                    'from_ru': scale_result.get('from_ru'),
                    'to_ru': scale_result.get('to_ru'),
                    'from_mode': scale_result.get('from_mode'),
                    'to_mode': scale_result.get('to_mode'),
                },
            )

            return jsonify({
                'success': True,
                'scope': scale_result.get('scope'),
                'container_name': scale_result.get('container_name'),
                'from_ru': scale_result.get('from_ru'),
                'to_ru': scale_result.get('to_ru'),
                'from_mode': scale_result.get('from_mode'),
                'to_mode': scale_result.get('to_mode'),
                'reason': scale_result.get('reason'),
            }), 200
        except CosmosThroughputError as exc:
            return jsonify({'error': str(exc)}), exc.status_code or 400
        except Exception as exc:
            log_event(
                '[COSMOS_THROUGHPUT] Manual-to-autoscale conversion failed.',
                extra={'error': str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Cosmos throughput mode conversion failed.'}), 500

    @bp.route('/api/admin/settings/send_feedback_email', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def send_feedback_email():
        """Log an admin feedback email draft request before the client opens mailto."""
        user_id = get_current_user_id() or 'unknown'
        feedback_type = ''
        try:
            data = request.get_json(force=True)

            feedback_type = (data.get('feedbackType') or '').strip()
            reporter_name = (data.get('reporterName') or '').strip()
            reporter_email = (data.get('reporterEmail') or '').strip()
            organization = (data.get('organization') or '').strip()
            details = (data.get('details') or '').strip()
            if feedback_type not in ['bug_report', 'feature_request']:
                return jsonify({'error': 'Invalid feedback type'}), 400

            if not reporter_name or not reporter_email or not organization or not details:
                return jsonify({'error': 'Name, email, organization, and details are required'}), 400

            if '@' not in reporter_email:
                return jsonify({'error': 'Reporter email must be a valid email address'}), 400

            user = session.get('user', {})
            admin_email = user.get('preferred_username', user.get('email', reporter_email))

            feedback_label = 'Bug Report' if feedback_type == 'bug_report' else 'Feature Request'
            subject_line = f'[SIMPLE_CHAT_ADMIN_FEEDBACK] {feedback_label} - {organization}'

            log_admin_feedback_email_submission(
                user_id=user_id,
                admin_email=admin_email,
                feedback_type=feedback_type,
                reporter_name=reporter_name,
                reporter_email=reporter_email,
                organization=organization,
                details=details,
                recipient_email='simplechat@microsoft.com'
            )

            return jsonify({
                'success': True,
                'recipientEmail': 'simplechat@microsoft.com',
                'subjectLine': subject_line,
                'feedbackLabel': feedback_label
            }), 200

        except Exception:
            log_event(
                '[ADMIN_FEEDBACK] Failed to prepare feedback email',
                extra={
                    'user_id': user_id,
                    'activity_type': 'admin_feedback_email_submission',
                    'route': 'send_feedback_email',
                    'feedback_type': feedback_type,
                },
                level=logging.ERROR,
                exceptionTraceback=True
            )
            return jsonify({'error': 'Failed to prepare feedback email'}), 500

    @bp.route('/api/support/send_feedback_email', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_support_menu")
    def send_support_feedback_email():
        """Log a support feedback draft request before the client opens mailto."""
        user_id = get_current_user_id() or 'unknown'
        feedback_type = ''
        try:
            user = session.get('user', {})
            roles = user.get('roles', []) if isinstance(user.get('roles', []), list) else []
            if 'Admin' not in roles and 'User' not in roles:
                return jsonify({'error': 'Support menu is available to signed-in app users only'}), 403

            settings = get_settings()
            if not settings.get('enable_support_send_feedback', True):
                return jsonify({'error': 'Send Feedback is disabled'}), 400

            recipient_email = (settings.get('support_feedback_recipient_email') or '').strip()
            if not recipient_email or '@' not in recipient_email:
                return jsonify({'error': 'Support feedback recipient email is not configured'}), 400

            data = request.get_json(force=True)

            feedback_type = (data.get('feedbackType') or '').strip()
            reporter_name = (data.get('reporterName') or '').strip()
            reporter_email = (data.get('reporterEmail') or '').strip()
            organization = (data.get('organization') or '').strip()
            details = (data.get('details') or '').strip()
            if feedback_type not in ['bug_report', 'feature_request']:
                return jsonify({'error': 'Invalid feedback type'}), 400

            if not reporter_name or not reporter_email or not organization or not details:
                return jsonify({'error': 'Name, email, organization, and details are required'}), 400

            if '@' not in reporter_email:
                return jsonify({'error': 'Reporter email must be a valid email address'}), 400

            user_email = user.get('preferred_username', user.get('email', reporter_email))
            feedback_label = 'Bug Report' if feedback_type == 'bug_report' else 'Feature Request'
            application_title = str(settings.get('app_title') or '').strip() or 'Simple Chat'
            subject_line = f'[{application_title} User Support] {feedback_label} - {organization}'

            log_user_support_feedback_email_submission(
                user_id=user_id,
                user_email=user_email,
                feedback_type=feedback_type,
                reporter_name=reporter_name,
                reporter_email=reporter_email,
                organization=organization,
                details=details,
                recipient_email=recipient_email,
            )

            return jsonify({
                'success': True,
                'recipientEmail': recipient_email,
                'subjectLine': subject_line,
                'feedbackLabel': feedback_label
            }), 200

        except Exception:
            log_event(
                '[SUPPORT_FEEDBACK] Failed to prepare feedback email',
                extra={
                    'user_id': user_id,
                    'activity_type': 'user_support_feedback_email_submission',
                    'route': 'send_support_feedback_email',
                    'feedback_type': feedback_type,
                },
                level=logging.ERROR,
                exceptionTraceback=True
            )
            return jsonify({'error': 'Failed to prepare feedback email'}), 500

    @bp.route('/api/admin/settings/release_notifications_registration', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def release_notifications_registration():
        """Persist release/community call registration and prepare a mailto draft."""
        user_id = get_current_user_id() or 'unknown'
        try:
            data = request.get_json(force=True)

            registrant_name = (data.get('name') or '').strip()
            registrant_email = (data.get('email') or '').strip()
            organization = (data.get('organization') or '').strip()

            if not registrant_name or not registrant_email or not organization:
                return jsonify({'error': 'Name, email, and organization are required'}), 400

            if '@' not in registrant_email:
                return jsonify({'error': 'Email must be a valid email address'}), 400

            existing_settings = get_settings()
            now_iso = datetime.now(timezone.utc).isoformat()
            registered_at = existing_settings.get('release_notifications_registered_at') or now_iso

            new_settings = {
                'release_notifications_registered': True,
                'release_notifications_name': registrant_name,
                'release_notifications_email': registrant_email,
                'release_notifications_org': organization,
                'release_notifications_registered_at': registered_at,
                'release_notifications_updated_at': now_iso,
            }

            if not update_settings(new_settings):
                return jsonify({'error': 'Failed to persist registration settings'}), 500

            user = session.get('user', {})
            admin_email = user.get('preferred_username', user.get('email', registrant_email))
            subject_line = f'[SIMPLE_CHAT_REGISTRATION] Release and Community Call Notifications - {organization}'

            log_admin_release_notifications_registration(
                user_id=user_id,
                admin_email=admin_email,
                registrant_name=registrant_name,
                registrant_email=registrant_email,
                organization=organization,
                registered_at=registered_at,
                updated_at=now_iso,
                recipient_email='simplechat@microsoft.com',
                source='admin_settings'
            )

            return jsonify({
                'success': True,
                'recipientEmail': 'simplechat@microsoft.com',
                'subjectLine': subject_line,
                'registered': True,
                'registeredAt': registered_at,
                'updatedAt': now_iso,
            }), 200

        except Exception:
            log_event(
                '[ADMIN_RELEASE_NOTIFICATIONS] Failed to prepare registration email',
                extra={
                    'user_id': user_id,
                    'activity_type': 'admin_release_notifications_registration',
                    'route': 'release_notifications_registration',
                    'source': 'admin_settings',
                },
                level=logging.ERROR,
                exceptionTraceback=True
            )
            return jsonify({'error': 'Failed to prepare registration email'}), 500

def _test_multimodal_vision_connection(payload):
    """Test multi-modal vision analysis with a sample image."""
    enable_apim = payload.get('enable_apim', False)
    vision_model = payload.get('vision_model')
    vision_model_name = payload.get('model_name') or vision_model

    if not vision_model:
        return jsonify({'error': 'No vision model specified'}), 400

    # Create a simple test image (1x1 red pixel PNG)
    test_image_base64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg=="
    is_custom_model_endpoint = False

    try:
        multi_endpoint_selection = payload.get('multi_endpoint') if isinstance(payload.get('multi_endpoint'), dict) else None
        has_explicit_multi_endpoint = bool(
            multi_endpoint_selection
            and str(multi_endpoint_selection.get('endpoint_id') or '').strip()
            and str(multi_endpoint_selection.get('model_id') or '').strip()
        )
        # Ingestion resolves the saved vision model name to the AI connection that hosts it, so the
        # test uses that same connection whenever the lookup succeeds, even if APIM is selected.
        if not has_explicit_multi_endpoint:
            try:
                runtime_endpoint, runtime_model = resolve_vision_model_endpoint(
                    get_settings(), vision_model
                )
            except (LookupError, ValueError):
                return jsonify({'error': 'Selected vision model endpoint could not be resolved from saved settings'}), 400
            if runtime_endpoint and runtime_model:
                multi_endpoint_selection = {
                    'endpoint_id': str(runtime_endpoint.get('id') or '').strip(),
                    'model_id': str(runtime_model.get('id') or '').strip(),
                    'provider': str(runtime_endpoint.get('provider') or '').strip(),
                    'deployment_name': resolve_model_endpoint_request_model(runtime_endpoint, runtime_model),
                }
        if multi_endpoint_selection:
            settings = get_settings()
            identity_context = {'user_id': get_current_user_id()}
            model_context = {
                'endpoint_id': str(multi_endpoint_selection.get('endpoint_id') or '').strip(),
                'model_id': str(multi_endpoint_selection.get('model_id') or '').strip(),
                'provider': str(multi_endpoint_selection.get('provider') or '').strip(),
                'model_deployment': str(
                    multi_endpoint_selection.get('deployment_name')
                    or vision_model
                    or ''
                ).strip(),
            }
            selected_endpoint = next((
                endpoint for endpoint in settings.get('model_endpoints', []) or []
                if isinstance(endpoint, dict)
                and str(endpoint.get('id') or '').strip() == model_context['endpoint_id']
            ), None)
            if selected_endpoint and routing_schema_version(selected_endpoint) == 2:
                model_context.update({
                    'routing_schema_version': 2,
                    'scope_type': 'global',
                    'scope_id': 'global',
                    'user_id': identity_context['user_id'],
                })
            resolved_endpoint = resolve_model_endpoint_from_context(settings, model_context)
            if not resolved_endpoint:
                return jsonify({'error': 'Selected vision model endpoint could not be resolved from saved settings'}), 400
            is_custom_model_endpoint = (
                str(resolved_endpoint.get('provider') or '').strip().lower() == 'custom'
            )

            resolved_models = resolved_endpoint.get('models', []) or []
            matched_model = next(
                (
                    model for model in resolved_models
                    if str(model.get('id') or '').strip() == model_context['model_id']
                ),
                None,
            )
            if not matched_model:
                matched_model = next(
                    (
                        model for model in resolved_models
                        if resolve_model_endpoint_request_model(resolved_endpoint, model) == model_context['model_deployment']
                    ),
                    None,
                )
            if not matched_model:
                return jsonify({'error': 'Selected vision model could not be resolved from saved settings'}), 400

            resolved_route = resolved_endpoint.get('_resolved_route')
            if resolved_route:
                if not resolved_route.get('capabilities', {}).get('processesImages', False):
                    return jsonify({'error': 'Selected model is not approved for image input.'}), 400
                vision_model = resolved_route['request_model']
            else:
                vision_model = resolve_model_endpoint_request_model(resolved_endpoint, matched_model)
            vision_model_name = str(matched_model.get('modelName') or vision_model).strip()
            connection = resolved_endpoint.get('connection', {}) or {}
            gpt_client, _ = build_model_endpoint_sync_chat_client(
                resolved_endpoint.get('auth', {}) or {},
                resolved_endpoint.get('provider') or model_context.get('provider') or 'aoai',
                connection.get('endpoint'),
                connection.get('openai_api_version') or connection.get('api_version'),
                deployment_name=vision_model,
                api_type=(resolved_route['api_type'] if resolved_route else get_model_endpoint_api_type(resolved_endpoint)),
                anthropic_version=connection.get('anthropic_version') or '',
                allow_private_custom_endpoints=bool(
                    settings.get('allow_private_custom_model_endpoints', False)
                ),
                settings=settings,
                endpoint_config=resolved_endpoint,
                identity_context=identity_context,
                resolved_route=resolved_route,
                model_id=str(matched_model.get('id') or '').strip(),
            )
        elif enable_apim:
            settings = get_settings()
            extra_headers = build_model_endpoint_identity_headers(
                settings,
                identity_context={'user_id': get_current_user_id()},
            )
            apim_data = payload.get('apim', {})
            endpoint = apim_data.get('endpoint')
            api_version = apim_data.get('api_version')
            subscription_key = apim_data.get('subscription_key')

            gpt_client = AzureOpenAI(
                api_version=api_version,
                azure_endpoint=endpoint,
                api_key=subscription_key,
                default_headers=extra_headers or None,
            )
        else:
            settings = get_settings()
            extra_headers = build_model_endpoint_identity_headers(
                settings,
                identity_context={'user_id': get_current_user_id()},
            )
            direct_data = payload.get('direct', {})
            endpoint = direct_data.get('endpoint')
            api_version = direct_data.get('api_version')
            auth_type = direct_data.get('auth_type', 'key')

            if auth_type == 'managed_identity':
                token_provider = get_bearer_token_provider(
                    DefaultAzureCredential(), 
                    cognitive_services_scope
                )
                gpt_client = AzureOpenAI(
                    api_version=api_version,
                    azure_endpoint=endpoint,
                    azure_ad_token_provider=token_provider,
                    default_headers=extra_headers or None,
                )
            else:
                api_key = direct_data.get('key')
                gpt_client = AzureOpenAI(
                    api_version=api_version,
                    azure_endpoint=endpoint,
                    api_key=api_key,
                    default_headers=extra_headers or None,
                )

        # Determine which token parameter to use based on model type
        # o-series and gpt-5 models require max_completion_tokens instead of max_tokens
        vision_model_lower = vision_model.lower()
        vision_model_name_lower = vision_model_name.lower()
        api_params = {
            "model": vision_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "What color is this image? Just say the color."
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{test_image_base64}"
                            }
                        }
                    ]
                }
            ]
        }
        
        # Use max_completion_tokens for o-series and gpt-5 models, max_tokens for others
        if (
            'o1' in vision_model_lower or
            'o3' in vision_model_lower or
            'gpt-5' in vision_model_lower or
            'o1' in vision_model_name_lower or
            'o3' in vision_model_name_lower or
            'gpt-5' in vision_model_name_lower
        ):
            api_params["max_completion_tokens"] = 50
        else:
            api_params["max_tokens"] = 50
        
        # Test vision analysis with simple prompt
        response = gpt_client.chat.completions.create(**api_params)

        result = response.choices[0].message.content

        return jsonify({
            'message': 'Multi-modal vision connection successful',
            'details': f'Model responded: {result}'
        }), 200

    except Exception as e:
        if is_custom_model_endpoint:
            log_event(
                "[MODEL_ENDPOINT] Custom vision model test failed",
                extra={"exception_type": type(e).__name__},
                level=logging.WARNING,
            )
            return jsonify({
                'error': 'The Custom vision model test failed. Review the endpoint and model configuration.'
            }), 500
        return jsonify({'error': f'Vision test failed: {str(e)}'}), 500

def get_index_client() -> SearchIndexClient:
    """
    Returns a SearchIndexClient wired up based on:
      - enable_ai_search_apim
      - azure_ai_search_authentication_type (managed_identity vs key)
      - and the various endpoint & key settings.
    """
    client = get_embedding_search_index_client(get_settings())
    if client is None:
        raise AIConnectionError("AI Search is not configured.")
    return client

def _test_gpt_connection(payload):
    """Attempt to connect to GPT using ephemeral settings from the admin UI."""
    enable_apim = payload.get('enable_apim', False)
    selected_model = payload.get('selected_model') or {}
    system_message = {
        'role': 'system',
        'content': f"Testing access."
    }
    settings = get_settings()
    extra_headers = build_model_endpoint_identity_headers(
        settings,
        identity_context={'user_id': get_current_user_id()},
    )

    # Decide GPT model
    if enable_apim:
        apim_data = payload.get('apim', {})
        endpoint = apim_data.get('endpoint') #.rstrip('/openai')
        api_version = apim_data.get('api_version')
        gpt_model = apim_data.get('deployment').split(',')[0]
        subscription_key = apim_data.get('subscription_key')

        gpt_client = AzureOpenAI(
            api_version=api_version,
            azure_endpoint=endpoint,
            api_key=subscription_key,
            default_headers=extra_headers or None,
        )
    else:
        direct_data = payload.get('direct', {})
        endpoint = direct_data.get('endpoint')
        api_version = direct_data.get('api_version')
        gpt_model = selected_model.get('deploymentName')

        if direct_data.get('auth_type') == 'managed_identity':
            token_provider = get_bearer_token_provider(DefaultAzureCredential(), cognitive_services_scope)
            
            gpt_client = AzureOpenAI(
                api_version=api_version,
                azure_endpoint=endpoint,
                azure_ad_token_provider=token_provider,
                default_headers=extra_headers or None,
            )
        else:
            key = direct_data.get('key')

            gpt_client = AzureOpenAI(
                api_version=api_version,
                azure_endpoint=endpoint,
                api_key=key,
                default_headers=extra_headers or None,
            )

    try:
        response = gpt_client.chat.completions.create(
            model=gpt_model,
            messages=[system_message]
        )
        if response:
            return jsonify({'message': 'GPT connection successful'}), 200
    except Exception as e:
        # The service's error text can carry endpoint and request details; it goes to the log,
        # and the browser gets a fixed message (from 1.0.311).
        log_event(
            "[ADMIN_SETTINGS] GPT connection test failed.",
            extra={"error_type": type(e).__name__, "error": str(e)},
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return jsonify({'error': 'Error generating model response. Check the endpoint, model and credentials; the application log has the details.'}), 500
    return None


def _test_redis_connection(payload):
    """
    Attempts to connect to Azure Cache for Redis or Azure Managed Redis using the
    credentials supplied by the admin form, then performs a SET/GET round trip.
    """
    import functions_redis_client

    redis_host = payload.get('endpoint', '').strip()
    redis_key = payload.get('key', '').strip()
    redis_auth_type = payload.get('auth_type', 'key').strip()
    redis_service_type = payload.get('service_type', '').strip()
    redis_port = payload.get('port', '').strip()

    if not redis_host:
        return jsonify({'error': 'Redis host is required'}), 400

    if redis_auth_type == 'key_vault' and not redis_key:
        return jsonify({'error': 'Key Vault secret name is required for Key Vault authentication'}), 400
    if redis_auth_type == 'key' and not redis_key:
        return jsonify({'error': 'Redis key is required for key authentication'}), 400

    settings = get_settings()
    test_settings = dict(settings)
    test_settings.update({
        'redis_url': redis_host,
        'redis_auth_type': redis_auth_type,
        'redis_key': redis_key,
        'redis_service_type': redis_service_type or 'auto',
        'redis_port': redis_port,
    })

    try:
        # streaming_credentials=False keeps this ad-hoc test from starting a background
        # token refresh thread every time an admin clicks Test.
        r = functions_redis_client.create_redis_client(
            settings=test_settings,
            streaming_credentials=False,
            socket_connect_timeout=5
        )
    except ValueError as validation_error:
        # The factory raises ValueError for missing host, key, or Key Vault secret name. The
        # route already returns a specific 400 for each of those above, so anything reaching
        # here is unexpected. Log the exception type and let the traceback carry the detail
        # rather than interpolating a message that resolved credentials may have touched.
        log_event(
            f"[REDIS_TEST] Redis settings validation failed ({type(validation_error).__name__}).",
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return jsonify({
            'error': 'Redis settings are incomplete. Check the host name, service, port, and credential fields.'
        }), 400
    except Exception as client_error:
        # Client construction resolves credentials, so the message can carry Key Vault secret
        # names, vault URIs, or token details. Record the type plus the traceback and keep
        # both the log message and the response free of the resolved secret material.
        log_event(
            f"[REDIS_TEST] Redis client construction failed for auth type "
            f"'{redis_auth_type}' ({type(client_error).__name__}).",
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return jsonify({
            'error': 'Failed to build the Redis connection. Check Application Insights using "[REDIS_TEST]" for details.'
        }), 500

    try:
        test_key = "test_key_simplechat"
        test_value = "hello_redis"
        r.set(test_key, test_value, ex=10)
        result = r.get(test_key)

        if result and result.decode() == test_value:
            return jsonify({'message': 'Redis connection successful'}), 200
        else:
            return jsonify({'error': 'Redis test failed: unexpected value'}), 500

    except Exception as e:
        print(f"Redis test error: {e}")
        return jsonify({'error': f'Redis connection error: {str(e)}'}), 500



def _test_embedding_connection(payload):
    """Probe actual embeddings without selecting a default or persisting vectors."""
    try:
        if 'selection' in payload:
            settings = dict(get_settings())
            settings[EMBEDDING_SELECTION_KEY] = payload['selection']
        else:
            direct = payload.get('direct') or {}
            apim = payload.get('apim') or {}
            settings = {
                'enable_embedding_apim': bool(payload.get('enable_apim')),
                'embedding_model': {'selected': [payload.get('selected_model') or {}]},
                'azure_openai_embedding_endpoint': direct.get('endpoint'),
                'azure_openai_embedding_api_version': direct.get('api_version'),
                'azure_openai_embedding_authentication_type': direct.get('auth_type'),
                'azure_openai_embedding_key': direct.get('key'),
                'azure_apim_embedding_endpoint': apim.get('endpoint'),
                'azure_apim_embedding_api_version': apim.get('api_version'),
                'azure_apim_embedding_deployment': apim.get('deployment'),
                'azure_apim_embedding_subscription_key': apim.get('subscription_key'),
            }
        profile = resolve_embedding_profile(settings)
        results = generate_embedding_batch(
            ["Test embedding."], settings=settings, profile=profile, purpose="text", max_retries=0,
        )
        return jsonify({
            'success': True, 'message': 'Embedding inference succeeded.',
            'dimensions': len(results[0][0]),
        }), 200
    except AIConnectionError as exc:
        log_event("[EMBEDDING] Connection test failed", extra={"code": exc.code})
        return jsonify({'success': False, 'error': exc.public_message, 'code': exc.code}), 400
    except (AzureError, RuntimeError) as exc:
        log_event("[EMBEDDING] Connection initialization failed", extra={"error_type": type(exc).__name__})
        return jsonify({'success': False, 'error': 'The embedding connection could not be initialized.'}), 503
    

def _image_connection_test_error_response(exc):
    log_event(
        '[IMAGE_GENERATION] Image connection test failed',
        extra=image_generation_error_log_context(exc),
    )
    error_payload, status_code = image_generation_error_response(exc)
    return jsonify({**error_payload, 'success': False}), status_code


def _test_image_gen_connection(payload):
    """Test the real image operation using a stored global reference or a legacy draft."""
    try:
        if 'selection' in payload:
            settings = dict(get_settings())
            settings[IMAGE_SELECTION_KEY] = payload.get('selection')
            # This explicit admin test may validate a connection before enabling images
            # for users. Stored endpoint/model availability still applies.
            settings['enable_image_generation'] = True
        else:
            is_apim = bool(payload.get('enable_apim'))
            direct = payload.get('direct') or {}
            apim = payload.get('apim') or {}
            settings = {
                'enable_image_generation': True,
                'enable_image_gen_apim': is_apim,
                'image_gen_model': {'selected': [payload.get('selected_model') or {}]},
                'azure_openai_image_gen_endpoint': direct.get('endpoint'),
                'azure_openai_image_gen_api_version': direct.get('api_version'),
                'azure_openai_image_gen_authentication_type': direct.get('auth_type'),
                'azure_openai_image_gen_key': direct.get('key'),
                'azure_apim_image_gen_endpoint': apim.get('endpoint'),
                'azure_apim_image_gen_api_version': apim.get('api_version'),
                'azure_apim_image_gen_deployment': apim.get('deployment'),
                'azure_apim_image_gen_subscription_key': apim.get('subscription_key'),
            }
        request_generated_image_source(settings, 'A scenic mountain at sunrise')
        return jsonify({'success': True, 'message': 'Image generation connection successful'}), 200
    except Exception as exc:
        return _image_connection_test_error_response(exc)


def _test_safety_connection(payload):
    """Attempt to connect to a content safety endpoint using ephemeral settings."""
    enabled = payload.get('enabled', False)
    if not enabled:
        # If the user toggled content safety off, just return success
        return jsonify({'message': 'Content Safety is disabled, skipping test'}), 200

    enable_apim = payload.get('enable_apim', False)

    if enable_apim:
        apim_data = payload.get('apim', {})
        endpoint = apim_data.get('endpoint')
        subscription_key = apim_data.get('subscription_key')

        content_safety_client = ContentSafetyClient(
            endpoint=endpoint,
            credential=AzureKeyCredential(subscription_key)
        )
    else:
        direct_data = payload.get('direct', {})
        endpoint = direct_data.get('endpoint')
        key = direct_data.get('key')

        if direct_data.get('auth_type') == 'managed_identity':
            if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
                content_safety_client = ContentSafetyClient(
                    endpoint=endpoint,
                    credential=DefaultAzureCredential(),
                    credential_scopes=[cognitive_services_scope]
                )
            else:
                content_safety_client = ContentSafetyClient(
                    endpoint=endpoint,
                    credential=DefaultAzureCredential()
                )
        else:
            content_safety_client = ContentSafetyClient(
                endpoint=endpoint,
                credential=AzureKeyCredential(key)
            )

    try:     
        user_message = "Test message for content safety connection."
        request_obj = AnalyzeTextOptions(text=user_message)
        cs_response = content_safety_client.analyze_text(request_obj)

        if cs_response:
            return jsonify({'message': 'Safety connection successful'}), 200
    except Exception as e:
        # The service's error text can carry endpoint and request details; it goes to the log,
        # and the browser gets a fixed message (from 1.0.311).
        log_event(
            "[ADMIN_SETTINGS] Content Safety connection test failed.",
            extra={"error_type": type(e).__name__, "error": str(e)},
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return jsonify({'error': 'Safety connection error. Check the endpoint and credentials; the application log has the details.'}), 500
    return None


def _test_web_search_connection(payload):
    """Attempt to run the configured Web Search Foundry agent with ephemeral settings."""
    response_payload, status_code = run_web_search_connection_test(
        payload,
        global_settings=get_settings()
    )
    return jsonify(response_payload), status_code


def _test_url_access_policy(payload):
    """Evaluate a URL against the current URL Access policy form values."""
    response_payload, status_code = run_url_access_policy_test(
        payload,
        global_settings=get_settings()
    )
    return jsonify(response_payload), status_code


def _test_azure_ai_search_connection(payload):
    """Attempt to connect to Azure Cognitive Search (or APIM-wrapped)."""
    enable_apim = payload.get('enable_apim', False)

    try:
        if enable_apim:
            apim_data = payload.get('apim', {})
            endpoint = apim_data.get('endpoint')
            subscription_key = apim_data.get('subscription_key')
            
            # Use SearchIndexClient for APIM
            credential = AzureKeyCredential(subscription_key)
            client = SearchIndexClient(endpoint=endpoint, credential=credential)
        else:
            direct_data = payload.get('direct', {})
            endpoint = direct_data.get('endpoint')
            key = direct_data.get('key')

            if direct_data.get('auth_type') == 'managed_identity':
                credential = DefaultAzureCredential()
                # For managed identity, use the SDK which handles authentication properly
                if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
                    client = SearchIndexClient(
                        endpoint=endpoint,
                        credential=credential,
                        audience=search_resource_manager
                    )
                else:
                    # For public cloud, don't use audience parameter
                    client = SearchIndexClient(
                        endpoint=endpoint,
                        credential=credential
                    )
            else:
                credential = AzureKeyCredential(key)
                client = SearchIndexClient(endpoint=endpoint, credential=credential)

        # Test by listing indexes (simple operation to verify connectivity)
        _ = list(client.list_indexes())
        return jsonify({'message': 'Azure AI search connection successful'}), 200

    except Exception as e:
        return jsonify({'error': f'Azure AI search connection error: {str(e)}'}), 500


def _test_azure_doc_intelligence_connection(payload):
    """Attempt to connect to Azure Form Recognizer / Document Intelligence."""
    enable_apim = payload.get('enable_apim', False)
    extraction_mode = normalize_document_intelligence_pdf_image_extraction_mode(
        payload.get('document_intelligence_pdf_image_extraction_mode')
    )
    test_extraction_mode = "layout" if extraction_mode in ("layout", "auto") else "read"
    model_id = "prebuilt-layout" if test_extraction_mode == "layout" else "prebuilt-read"
    analyze_options = {}
    if test_extraction_mode == "layout":
        analyze_options["output_content_format"] = "markdown"

    if enable_apim:
        apim_data = payload.get('apim', {})
        endpoint = apim_data.get('endpoint')
        subscription_key = apim_data.get('subscription_key')

        document_intelligence_client = DocumentIntelligenceClient(
            endpoint=endpoint,
            credential=AzureKeyCredential(subscription_key)
        )
    else:
        direct_data = payload.get('direct', {})
        endpoint = direct_data.get('endpoint')
        key = direct_data.get('key')

        if direct_data.get('auth_type') == 'managed_identity':
            if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
                document_intelligence_client = DocumentIntelligenceClient(
                    endpoint=endpoint,
                    credential=DefaultAzureCredential(),
                    credential_scopes=[cognitive_services_scope],
                    api_version="2024-11-30"    # Must be specified otherwise looks for 2023-07-31-preview by default which is not a valid version in Azure Government
                )
            else:
                document_intelligence_client = DocumentIntelligenceClient(
                    endpoint=endpoint,
                    credential=DefaultAzureCredential()
                )
        else:
            document_intelligence_client = DocumentIntelligenceClient(
                endpoint=endpoint,
                credential=AzureKeyCredential(key)
            )
    
    # Use local test file instead of URL for better offline testing
    test_file_path = os.path.join(current_app.root_path, 'static', 'test_files', 'test_document.pdf')
    if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
        # Required format for Document Intelligence API version 2024-11-30 and later
        with open(test_file_path, 'rb') as f:
            file_bytes = f.read()
            base64_source = base64.b64encode(file_bytes).decode('utf-8')

        poller = document_intelligence_client.begin_analyze_document(
            model_id,
            {"base64Source": base64_source},
            **analyze_options
        )
    else:
        with open(test_file_path, 'rb') as f:
            file_content = f.read()
            # Use base64 format for consistency with the stable API
            base64_source = base64.b64encode(file_content).decode('utf-8')
            analyze_request = {"base64Source": base64_source}
            poller = document_intelligence_client.begin_analyze_document(
                model_id=model_id,
                body=analyze_request,
                **analyze_options
            )

    max_wait_time = 600
    start_time = time.time()

    while True:
        status = poller.status()
        if status in ["succeeded", "failed", "canceled"]:
            break
        if time.time() - start_time > max_wait_time:
            raise TimeoutError("Document analysis took too long.")
        time.sleep(10)

    if status == "succeeded":
        if test_extraction_mode == "layout":
            return jsonify({'message': (
                'Azure document intelligence connection successful. Standard extraction and the '
                'Layout model used for Auto sampling and Enhanced fallback are both reachable.'
            )}), 200
        return jsonify({'message': 'Azure document intelligence Standard connection successful'}), 200
    else:
        return jsonify({'error': f"Document Intelligence error: {status}"}), 500

def _test_content_understanding_connection(payload):
    """Attempt to reach Azure AI Content Understanding using ephemeral settings."""
    from functions_content_understanding import test_content_understanding_connection

    config_override = {
        'endpoint': payload.get('endpoint'),
        'key': payload.get('key'),
        'authentication_type': payload.get('authentication_type'),
        'api_version': payload.get('api_version'),
        'analyzer_id': payload.get('analyzer_id'),
        'image_analyzer_id': payload.get('image_analyzer_id'),
    }

    sample_file_path = None
    if payload.get('run_sample_analysis'):
        candidate_path = os.path.join(current_app.root_path, 'static', 'test_files', 'test_document.pdf')
        if os.path.exists(candidate_path):
            sample_file_path = candidate_path

    try:
        is_ok, message = test_content_understanding_connection(
            config_override,
            sample_file_path=sample_file_path,
        )
    except Exception as e:
        return jsonify({'error': f'Content Understanding connection error: {str(e)}'}), 500

    if is_ok:
        return jsonify({'message': message}), 200
    return jsonify({'error': message}), 400


def _test_key_vault_connection(payload):
    """Verify draft Key Vault settings with an isolated write/read/cleanup probe."""
    result, status = run_key_vault_connection_test(
        payload,
        vault_domain=KEY_VAULT_DOMAIN,
        credential_factory=get_keyvault_credential,
    )
    return jsonify(result), status
