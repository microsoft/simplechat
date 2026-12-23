# route_backend_public_documents.py

import logging
from datetime import datetime, timezone

from functions_workspace_artifacts import (
    ArtifactOperationError,
    apply_system_tags,
    document_name_identity,
    is_system_tag,
)
from content_screening.access import register_document_api_guards
from content_screening.contracts import ScreeningError
from content_screening.document_scans import prepare_document_upload
import tempfile
import os
from functions_document_intake import (
    process_document_reprocess_extraction_background,
    process_document_upload_background,
)
from functions_document_revisions import select_current_documents
from config import *
import uuid
from flask import jsonify, request
from werkzeug.utils import secure_filename

from functions_authentication import *
from functions_settings import *
from functions_public_workspaces import *
from functions_documents import *
from functions_appinsights import log_event
from functions_artifact_publication import decide_artifact_publication
from functions_document_access_index import (
    DOCUMENT_ACCESS_SCOPE_PUBLIC,
    is_document_access_shadow_validation_enabled,
    query_document_access_index_documents,
    query_document_access_index_legacy_count,
    query_items_with_cosmos_diagnostics,
    validate_document_access_index_shadow,
)
from functions_file_sync import (
    FILE_SYNC_SCOPE_PUBLIC,
    apply_synced_document_delete_action,
    build_synced_document_delete_guard,
)
from functions_notifications import create_notification, delete_notifications_by_metadata
from functions_public_document_policy import public_document_approval_pending
from functions_simplechat_operations import download_blob_content, queue_generated_document_processing
from utils_cache import invalidate_public_workspace_search_cache
from flask import current_app
from functions_debug import *
from swagger_wrapper import swagger_route, get_auth_security
from public_chat_scope_state import PublicChatScopeError
from functions_document_readiness import documents_ready_required
from functions_route_errors import log_route_exception
from public_errors import public_error_message


# Names other modules take from this one, through `from route_backend_public_documents import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_backend_public_documents",
]


PENDING_GENERATED_ARTIFACT_NOTIFICATION_TYPES = [
    'approval_request_pending',
    'approval_request_pending_submitter',
]


def _cleanup_public_generated_artifact_notifications(document_id, public_workspace_id):
    delete_notifications_by_metadata(
        metadata_filters={
            'document_id': document_id,
            'public_workspace_id': public_workspace_id,
            'request_type': 'generated_artifact_promotion',
        },
        notification_types=PENDING_GENERATED_ARTIFACT_NOTIFICATION_TYPES,
    )


def _get_generated_artifact_actor_name(user_info, fallback_user_id):
    return (
        str((user_info or {}).get('displayName') or '').strip()
        or str((user_info or {}).get('email') or '').strip()
        or fallback_user_id
    )


PUBLIC_WORKSPACE_READER_ROLES = ('Owner', 'Admin', 'DocumentManager', 'User')
PUBLIC_WORKSPACE_MANAGER_ROLES = ('Owner', 'Admin', 'DocumentManager')


def _require_active_public_workspace_response(user_id, allowed_roles=PUBLIC_WORKSPACE_MANAGER_ROLES):
    try:
        active_ws, ws_doc, role = require_active_public_workspace(
            user_id,
            allowed_roles=allowed_roles,
        )
    except ValueError:
        return None, None, None, (jsonify({'error': 'No active public workspace selected'}), 400)
    except LookupError:
        return None, None, None, (jsonify({'error': 'Active public workspace not found'}), 404)
    except PermissionError:
        return None, None, None, (jsonify({'error': 'Access denied'}), 403)

    return active_ws, ws_doc, role, None


PUBLIC_TAG_PERMISSION_MESSAGE = 'You do not have permission to manage tags'


class _PublicTagAnswer(Exception):
    """Ends a guarded tag change without writing: with ``answer`` (payload, status), or none to carry on."""

    def __init__(self, answer=None):
        super().__init__("The public workspace tag change was answered without a write.")
        self.answer = answer


def _save_public_tag_definitions(workspace_id, user_id, change):
    """Apply ``change`` to the tag definitions on the workspace's current copy.

    The caller's tag role is checked again on that copy, so a role removed meanwhile
    refuses the change, and everything else on the workspace (membership, status, the
    other definitions) comes from that copy too. ``change`` edits the definitions in
    place and returns whether it changed anything; nothing is written when it didn't.
    It can raise ``_PublicTagAnswer`` to refuse. Returns an error response, or ``None``
    to carry on. No chat bootstrap payload reads tag definitions, so nothing is bumped.
    """
    def apply_change(fresh):
        if get_user_role_in_public_workspace(fresh, user_id) not in PUBLIC_WORKSPACE_MANAGER_ROLES:
            raise _PublicTagAnswer(({'error': PUBLIC_TAG_PERMISSION_MESSAGE}, 403))
        definitions = fresh.get('tag_definitions') or {}
        if not change(definitions):
            raise _PublicTagAnswer()
        fresh['tag_definitions'] = definitions
        return fresh

    try:
        saved = update_public_workspace_document_with_etag_guard(workspace_id, apply_change, cache_reason=None)
    except _PublicTagAnswer as answered:
        if answered.answer is None:
            return None
        payload, status = answered.answer
        return jsonify(payload), status
    except PublicWorkspaceDocumentWriteConflict:
        return jsonify({
            'error': PUBLIC_WORKSPACE_WRITE_CONFLICT_MESSAGE,
            'error_code': PUBLIC_WORKSPACE_WRITE_CONFLICT_CODE,
        }), 409
    if saved is None:
        return jsonify({'error': 'Active public workspace not found'}), 404
    return None


def _query_public_chat_documents(user_id, workspace_ids, *, context):
    """The current documents of these public workspaces that a chat can use.

    Read from the document access index, or from the source documents when the
    index is not ready. A generated artifact awaiting publication is left out for
    every caller: it has no content to chat with until its approval queues
    processing, so listing it would only disclose it. The chat document list and
    its tag counts are both taken from this one set.
    """
    workspace_conditions = " OR ".join([f"c.public_workspace_id = @ws_{i}" for i in range(len(workspace_ids))])
    query = f'SELECT * FROM c WHERE {workspace_conditions} ORDER BY c._ts DESC'
    params = [{'name': f'@ws_{i}', 'value': workspace_id} for i, workspace_id in enumerate(workspace_ids)]
    index_read_result = query_document_access_index_documents(
        source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
        public_workspace_ids=workspace_ids,
    )
    if index_read_result.get('success'):
        docs = sort_documents(index_read_result.get('documents', []))
        if is_document_access_shadow_validation_enabled():
            try:
                source_docs, source_query_metrics = query_items_with_cosmos_diagnostics(
                    cosmos_public_documents_container,
                    diagnostics_label='source_documents',
                    query=query,
                    parameters=params,
                    enable_cross_partition_query=True,
                )
                validate_document_access_index_shadow(
                    sort_documents(select_current_documents(source_docs)),
                    source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                    user_id=user_id,
                    public_workspace_ids=workspace_ids,
                    source_query_metrics=source_query_metrics,
                    context=context,
                )
            except Exception as shadow_error:
                log_event(
                    '[DOCUMENT_ACCESS_INDEX] Shadow validation source query failed after DAI read succeeded.',
                    extra={'source_scope': DOCUMENT_ACCESS_SCOPE_PUBLIC, 'error': str(shadow_error)},
                    level=logging.WARNING,
                    exceptionTraceback=True,
                )
    else:
        source_docs, source_query_metrics = query_items_with_cosmos_diagnostics(
            cosmos_public_documents_container,
            diagnostics_label='source_documents',
            collect_diagnostics=is_document_access_shadow_validation_enabled(),
            query=query,
            parameters=params,
            enable_cross_partition_query=True,
        )
        docs = sort_documents(select_current_documents(source_docs))
        validate_document_access_index_shadow(
            docs,
            source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
            user_id=user_id,
            public_workspace_ids=workspace_ids,
            source_query_metrics=source_query_metrics,
            context=context,
        )
    return [document for document in docs if not public_document_approval_pending(document)]


def register_route_backend_public_documents(bp):
    """
    Provides backend routes for public-workspace–scoped document management
    """
    register_document_api_guards(bp)

    @bp.route('/api/public_documents/upload', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    @documents_ready_required
    def api_upload_public_document():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        active_ws, ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            return error_response

        allowed, reason = check_public_workspace_status_allows_operation(ws_doc, 'upload')
        if not allowed:
            return jsonify({'error': reason}), 403

        if 'file' not in request.files:
            return jsonify({'error': 'No file part'}), 400
        files = request.files.getlist('file')
        processed, errors = [], []

        for f in files:
            if not f.filename:
                errors.append('Skipped empty filename')
                continue
            orig = f.filename
            safe_name = secure_filename(orig)
            ext = os.path.splitext(safe_name)[1].lower()
            if not allowed_file(orig):
                errors.append(f'Type not allowed: {orig}')
                continue
            doc_id = str(uuid.uuid4())
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
                    tmp_path = tmp.name
                    f.save(tmp.name)
            except Exception as e:
                log_route_exception('api_upload_public_document', e)
                errors.append(f'Failed to save temporary file for {orig}.')
                if tmp_path and os.path.exists(tmp_path): os.remove(tmp_path)
                continue

            try:
                create_document(
                    file_name=orig,
                    public_workspace_id=active_ws,
                    user_id=user_id,
                    document_id=doc_id,
                    num_file_chunks=0,
                    status='Queued',
                    source_file_path=tmp_path,
                )
                update_document(
                    document_id=doc_id,
                    user_id=user_id,
                    public_workspace_id=active_ws,
                    percentage_complete=0
                )
                executor = current_app.extensions['executor']
                prepare_document_upload(
                    document_id=doc_id,
                    user_id=user_id,
                    temp_file_path=tmp_path,
                    original_filename=orig,
                    public_workspace_id=active_ws,
                )
                executor.submit(
                    process_document_upload_background,
                    document_id=doc_id,
                    public_workspace_id=active_ws,
                    user_id=user_id,
                    temp_file_path=tmp_path,
                    original_filename=orig
                )
                processed.append({'id': doc_id, 'filename': orig})
            except Exception as e:
                log_event(
                    "[CONTENT_SCREENING] Workspace upload preparation or queueing failed.",
                    extra={"document_id": doc_id, "scope": "public", "exception_type": type(e).__name__},
                    level=logging.ERROR,
                )
                message = e.public_message if isinstance(e, ScreeningError) else "Unable to prepare or queue this upload."
                errors.append(f"Upload failed for {orig}: {message}")
                if tmp_path and os.path.exists(tmp_path): os.remove(tmp_path)

        status = 200 if processed and not errors else (207 if processed else 400)
        
        # Invalidate public workspace search cache since documents were added
        if processed:
            invalidate_public_workspace_search_cache(active_ws)
        
        return jsonify({
            'message': f'Processed {len(processed)} file(s)',
            'document_ids': [d['id'] for d in processed],
            'errors': errors
        }), status

    @bp.route('/api/public_documents', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_list_public_documents():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        active_ws, ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_READER_ROLES,
        )
        if error_response:
            return error_response

        # pagination
        try:
            page = int(request.args.get('page', 1))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = int(request.args.get('page_size', 10))
        except (TypeError, ValueError):
            page_size = 10
        if page < 1: page = 1
        if page_size < 1: page_size = 10
        offset = (page - 1) * page_size

        # filters
        search = request.args.get('search', '').strip()
        classification_filter = request.args.get('classification', default=None, type=str)
        author_filter = request.args.get('author', default=None, type=str)
        keywords_filter = request.args.get('keywords', default=None, type=str)
        abstract_filter = request.args.get('abstract', default=None, type=str)
        tags_filter = request.args.get('tags', default=None, type=str)
        sort_by = request.args.get('sort_by', default='_ts', type=str)
        sort_order = request.args.get('sort_order', default='desc', type=str)

        allowed_sort_fields = {'_ts', 'file_name', 'title'}
        if sort_by not in allowed_sort_fields:
            sort_by = '_ts'
        sort_order = sort_order.upper() if sort_order.lower() in ('asc', 'desc') else 'DESC'

        # build WHERE
        conds = ['c.public_workspace_id = @ws']
        params = [{'name':'@ws','value':active_ws}]
        param_count = 0
        shadow_tags_filter = []
        if search:
            conds.append('(CONTAINS(LOWER(c.file_name), LOWER(@search)) OR CONTAINS(LOWER(c.title), LOWER(@search)))')
            params.append({'name':'@search','value':search})
            param_count += 1

        if classification_filter:
            if classification_filter.lower() == 'none':
                conds.append("(NOT IS_DEFINED(c.document_classification) OR c.document_classification = null OR c.document_classification = '' OR LOWER(c.document_classification) = 'none')")
            else:
                param_name = f"@classification_{param_count}"
                conds.append(f"c.document_classification = {param_name}")
                params.append({'name': param_name, 'value': classification_filter})
                param_count += 1

        if author_filter:
            param_name = f"@author_{param_count}"
            conds.append(f"EXISTS(SELECT VALUE a FROM a IN c.authors WHERE CONTAINS(LOWER(a), LOWER({param_name})))")
            params.append({'name': param_name, 'value': author_filter})
            param_count += 1

        if keywords_filter:
            param_name = f"@keywords_{param_count}"
            conds.append(f"EXISTS(SELECT VALUE k FROM k IN c.keywords WHERE CONTAINS(LOWER(k), LOWER({param_name})))")
            params.append({'name': param_name, 'value': keywords_filter})
            param_count += 1

        if abstract_filter:
            param_name = f"@abstract_{param_count}"
            conds.append(f"CONTAINS(LOWER(c.abstract ?? ''), LOWER({param_name}))")
            params.append({'name': param_name, 'value': abstract_filter})
            param_count += 1

        if tags_filter:
            from functions_document_tag_filters import sanitize_tags_for_filter
            tags_list = sanitize_tags_for_filter(tags_filter)
            if tags_list:
                shadow_tags_filter = tags_list
                for idx, tag in enumerate(tags_list):
                    param_name = f"@tag_{param_count}_{idx}"
                    conds.append(f"ARRAY_CONTAINS(c.tags, {param_name})")
                    params.append({'name': param_name, 'value': tag})
                param_count += len(tags_list)

        where = ' AND '.join(conds)
        shadow_filters = {
            'search': search,
            'classification': classification_filter,
            'classification_none_matches_literal': True,
            'author': author_filter,
            'keywords': keywords_filter,
            'abstract': abstract_filter,
            'tags': shadow_tags_filter,
            'array_match_mode': 'contains',
        }
        used_document_access_index = False

        data_q = f'SELECT * FROM c WHERE {where}'
        try:
            index_read_result = query_document_access_index_documents(
                source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                public_workspace_id=active_ws,
                filters=shadow_filters,
            )
            if index_read_result.get('success'):
                used_document_access_index = True
                current_docs = sort_documents(
                    index_read_result.get('documents', []),
                    sort_by=sort_by,
                    sort_order=sort_order,
                )
                if is_document_access_shadow_validation_enabled():
                    try:
                        matching_docs, source_query_metrics = query_items_with_cosmos_diagnostics(
                            cosmos_public_documents_container,
                            diagnostics_label='source_documents',
                            query=data_q,
                            parameters=params,
                            enable_cross_partition_query=True,
                        )
                        source_current_docs = sort_documents(
                            select_current_documents(matching_docs),
                            sort_by=sort_by,
                            sort_order=sort_order,
                        )
                        validate_document_access_index_shadow(
                            source_current_docs,
                            source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                            user_id=user_id,
                            public_workspace_id=active_ws,
                            filters=shadow_filters,
                            source_query_metrics=source_query_metrics,
                            context='api_list_public_documents',
                        )
                    except Exception as shadow_error:
                        log_event(
                            '[DOCUMENT_ACCESS_INDEX] Shadow validation source query failed after DAI read succeeded.',
                            extra={'source_scope': DOCUMENT_ACCESS_SCOPE_PUBLIC, 'error': str(shadow_error)},
                            level=logging.WARNING,
                            exceptionTraceback=True,
                        )
            else:
                matching_docs, source_query_metrics = query_items_with_cosmos_diagnostics(
                    cosmos_public_documents_container,
                    diagnostics_label='source_documents',
                    collect_diagnostics=is_document_access_shadow_validation_enabled(),
                    query=data_q,
                    parameters=params,
                    enable_cross_partition_query=True,
                )
                current_docs = sort_documents(
                    select_current_documents(matching_docs),
                    sort_by=sort_by,
                    sort_order=sort_order,
                )
                validate_document_access_index_shadow(
                    current_docs,
                    source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                    user_id=user_id,
                    public_workspace_id=active_ws,
                    filters=shadow_filters,
                    source_query_metrics=source_query_metrics,
                    context='api_list_public_documents',
                )
            total_count = len(current_docs)
            docs = current_docs[offset:offset + page_size]
        except Exception as e:
            log_event(
                '[PUBLIC_DOCUMENTS] Error fetching public documents.',
                extra={'public_workspace_id': active_ws, 'error': str(e)},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Error fetching documents.'}), 500

        # legacy
        if used_document_access_index:
            legacy_count_result = query_document_access_index_legacy_count(
                source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                public_workspace_id=active_ws,
            )
            legacy_count = legacy_count_result.get('legacy_count', 0) if legacy_count_result.get('success') else 0
        else:
            legacy_q = 'SELECT VALUE COUNT(1) FROM c WHERE c.public_workspace_id = @ws AND NOT IS_DEFINED(c.percentage_complete)'
            legacy = list(cosmos_public_documents_container.query_items(
                query=legacy_q,
                parameters=[{'name':'@ws','value':active_ws}],
                enable_cross_partition_query=True
            ))
            legacy_count = legacy[0] if legacy else 0

        file_downloads_enabled = is_public_workspace_file_download_enabled(get_settings(), ws_doc)
        return jsonify({
            'documents': docs,
            'page': page,
            'page_size': page_size,
            'total_count': total_count,
            'file_downloads_enabled': file_downloads_enabled,
            'needs_legacy_update': legacy_count > 0
        }), 200

    @bp.route('/api/public_workspace_documents', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_list_public_workspace_documents():
        """
        Endpoint specifically for chat functionality to load public workspace documents
        Returns documents from ALL visible public workspaces for the chat interface,
        never a generated artifact awaiting publication
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        selection = request.args.get('public_workspace_selection')
        try:
            workspace_ids = resolve_public_chat_workspace_ids(user_id, selection if selection is not None else 'visible')
        except PublicChatScopeError as error:
            return jsonify({'error': error.public_message, 'error_code': error.code}), error.status_code
        except Exception as error:
            log_event('[PUBLIC_CHAT_SCOPE] Could not load public document scope.',
                      extra={'error_type': type(error).__name__}, level=logging.ERROR)
            return jsonify({'error': 'Could not load public documents. Please retry.'}), 503
        
        if not workspace_ids:
            if selection is not None:
                return jsonify({'documents': [], 'total_count': 0, 'workspace_name': 'Public workspaces'}), 200
            return jsonify({
                'documents': [],
                'total_count': 0,
                'workspace_name': 'All Public Workspaces',
                'error': 'No visible public workspaces found'
            }), 200

        # Get page_size parameter for pagination
        try:
            page_size = int(request.args.get('page_size', 1000))
        except (TypeError, ValueError):
            page_size = 1000
        if page_size < 1:
            page_size = 1000
        try:
            page = max(1, int(request.args.get('page', 1)))
        except (TypeError, ValueError):
            page = 1
        search = request.args.get('search', '').strip().casefold()
        sort_by = request.args.get('sort_by', '_ts')
        if sort_by not in {'_ts', 'file_name', 'title'}:
            sort_by = '_ts'
        sort_order = request.args.get('sort_order', 'desc')

        # Query documents from all visible public workspaces
        try:
            docs = _query_public_chat_documents(
                user_id, workspace_ids, context='api_list_public_workspace_documents',
            )
        except Exception as e:
            log_event(
                '[PUBLIC_DOCUMENTS] Error fetching public workspace chat documents.',
                extra={'workspace_count': len(workspace_ids), 'error': str(e)},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Could not load public documents. Please retry.'}), 500

        if search:
            docs = [
                document for document in docs
                if search in str(document.get('file_name') or '').casefold()
                or search in str(document.get('title') or '').casefold()
            ]
        docs = sort_documents(docs, sort_by=sort_by, sort_order=sort_order)
        total_count = len(docs)
        start = (page - 1) * page_size
        docs = docs[start:start + page_size]

        return jsonify({
            'documents': docs,
            'total_count': total_count,
            'page': page,
            'page_size': page_size,
            'workspace_name': 'All Public Workspaces'
        }), 200

    @bp.route('/api/public_documents/<doc_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_get_public_document(doc_id):
        user_id = get_current_user_id()
        active_ws, _ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_READER_ROLES,
        )
        if error_response:
            return error_response
        return get_document(user_id=user_id, document_id=doc_id, public_workspace_id=active_ws)

    @bp.route('/api/public_workspace_documents/<document_id>/versions', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_get_public_workspace_document_versions(document_id):
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        workspace_id = str(request.args.get('workspace_id') or '').strip()
        if not workspace_id:
            return jsonify({'error': 'workspace_id is required'}), 400

        ws_doc = find_public_workspace_by_id(workspace_id)
        if not ws_doc:
            return jsonify({'error': 'Public workspace not found'}), 404

        from functions_public_workspaces import get_user_role_in_public_workspace
        if not get_user_role_in_public_workspace(ws_doc, user_id):
            return jsonify({'error': 'Access denied'}), 403

        versions = get_document_versions(
            user_id=user_id,
            document_id=document_id,
            public_workspace_id=workspace_id,
        )
        if not versions:
            return jsonify({'error': 'Document versions not found'}), 404

        return jsonify({
            'document_id': document_id,
            'public_workspace_id': workspace_id,
            'revision_family_id': versions[0].get('revision_family_id'),
            'versions': versions,
        }), 200

    def _authorize_public_document_download(user_id, document_id):
        try:
            active_ws, ws_doc, _ = require_active_public_workspace(
                user_id,
                allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
            )
        except ValueError:
            return None, None, (jsonify({'error': 'No active public workspace selected'}), 400)
        except LookupError:
            return None, None, (jsonify({'error': 'Active public workspace not found'}), 404)
        except PermissionError:
            return None, None, (jsonify({'error': 'Access denied'}), 403)

        if not is_public_workspace_file_download_enabled(get_settings(), ws_doc):
            return None, None, (jsonify({'error': 'File downloads are disabled for this public workspace'}), 403)

        document_record = get_document_record(
            user_id=user_id,
            document_id=document_id,
            public_workspace_id=active_ws,
        )
        if not document_record:
            return None, None, (jsonify({'error': 'Document not found or access denied'}), 404)
        return active_ws, document_record, None

    @bp.route('/api/public_documents/<doc_id>/download', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_download_public_document(doc_id):
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        active_ws, document_record, error_response = _authorize_public_document_download(user_id, doc_id)
        if error_response:
            return error_response

        try:
            return build_document_download_response(document_record, user_id=user_id, public_workspace_id=active_ws)
        except FileNotFoundError as exc:
            return jsonify({'error': str(exc)}), 404
        except Exception as exc:
            log_event(
                '[DOCUMENT_DOWNLOAD] Failed public document download',
                {'document_id': doc_id, 'public_workspace_id': active_ws, 'error': str(exc)},
                debug_only=True,
            )
            return jsonify({'error': 'Unable to download document'}), 500

    @bp.route('/api/public_documents/download', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_download_public_documents():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        data = request.get_json(silent=True) or {}
        document_ids = data.get('document_ids') or []
        if not isinstance(document_ids, list):
            return jsonify({'error': 'document_ids must be a list'}), 400

        active_ws = None
        documents = []
        seen_ids = set()
        for document_id_value in document_ids:
            normalized_document_id = str(document_id_value or '').strip()
            if not normalized_document_id or normalized_document_id in seen_ids:
                continue
            seen_ids.add(normalized_document_id)
            authorized_ws, document_record, error_response = _authorize_public_document_download(
                user_id,
                normalized_document_id,
            )
            if error_response:
                return error_response
            if active_ws is None:
                active_ws = authorized_ws
            documents.append(document_record)

        if not documents:
            return jsonify({'error': 'No documents selected'}), 400
        if len(documents) == 1:
            try:
                return build_document_download_response(documents[0], user_id=user_id, public_workspace_id=active_ws)
            except FileNotFoundError as exc:
                return jsonify({'error': str(exc)}), 404

        try:
            return build_documents_zip_download_response(
                documents,
                'public_workspace_documents.zip',
                user_id=user_id,
                public_workspace_id=active_ws,
            )
        except FileNotFoundError as exc:
            return jsonify({'error': str(exc)}), 404
        except Exception as exc:
            log_event(
                '[DOCUMENT_DOWNLOAD] Failed public document ZIP download',
                {'public_workspace_id': active_ws, 'document_count': len(documents), 'error': str(exc)},
                debug_only=True,
            )
            return jsonify({'error': 'Unable to download selected documents'}), 500

    @bp.route('/api/public_documents/<doc_id>', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_patch_public_document(doc_id):
        user_id = get_current_user_id()
        active_ws, _ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            return error_response
        data = request.get_json() or {}
        
        # Track which fields were updated
        updated_fields = {}
        document_updates = {}
        
        try:
            if 'title' in data:
                document_updates['title'] = data['title']
                updated_fields['title'] = data['title']
            if 'abstract' in data:
                document_updates['abstract'] = data['abstract']
                updated_fields['abstract'] = data['abstract']
            if 'keywords' in data:
                kws = data['keywords'] if isinstance(data['keywords'],list) else [k.strip() for k in data['keywords'].split(',')]
                document_updates['keywords'] = kws
                updated_fields['keywords'] = kws
            if 'authors' in data:
                auths = data['authors'] if isinstance(data['authors'],list) else [data['authors']]
                document_updates['authors'] = auths
                updated_fields['authors'] = auths
            if 'publication_date' in data:
                document_updates['publication_date'] = data['publication_date']
                updated_fields['publication_date'] = data['publication_date']
            if 'document_classification' in data:
                document_updates['document_classification'] = data['document_classification']
                updated_fields['document_classification'] = data['document_classification']
            if 'tags' in data:
                from functions_documents import validate_tags, get_or_create_tag_definition
                tags_input = data['tags'] if isinstance(data['tags'], list) else []
                is_valid, error_msg, normalized_tags = validate_tags(tags_input)
                if not is_valid:
                    return jsonify({'error': error_msg}), 400
                for tag in normalized_tags:
                    get_or_create_tag_definition(user_id, tag, workspace_type='public', public_workspace_id=active_ws)
                document_updates['tags'] = normalized_tags
                updated_fields['tags'] = normalized_tags

            # Save every change in one update; search chunks are synced in the background
            update_result = {}
            if document_updates:
                update_result = update_document(
                    document_id=doc_id,
                    public_workspace_id=active_ws,
                    user_id=user_id,
                    **document_updates,
                ) or {}

            # Log the metadata update transaction if any fields were updated
            if updated_fields:
                from functions_documents import get_document
                from functions_activity_logging import log_document_metadata_update_transaction
                doc = get_document(user_id, doc_id, public_workspace_id=active_ws)
                if doc:
                    log_document_metadata_update_transaction(
                        user_id=user_id,
                        document_id=doc_id,
                        workspace_type='public',
                        file_name=doc.get('file_name', 'Unknown'),
                        updated_fields=updated_fields,
                        file_type=doc.get('file_type'),
                        public_workspace_id=active_ws
                    )
            
            response_payload = {'message': 'Metadata updated'}
            if isinstance(update_result, dict) and update_result.get('search_sync'):
                response_payload['search_sync'] = update_result['search_sync']
            return jsonify(response_payload), 200
        except ArtifactOperationError as refusal:
            return jsonify({'error': refusal.public_message, 'error_code': refusal.code}), refusal.status_code
        except Exception as e:
            log_event(
                '[DOCUMENT_METADATA] Failed to update public document metadata',
                {'document_id': doc_id, 'public_workspace_id': active_ws, 'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to update document metadata'}), 500

    @bp.route('/api/public_documents/<doc_id>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_delete_public_document(doc_id):
        user_id = get_current_user_id()
        active_ws, ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            return error_response
        
        # Check if workspace status allows deletions
        allowed, reason = check_public_workspace_status_allows_operation(ws_doc, 'delete')
        if not allowed:
            return jsonify({'error': reason}), 403

        delete_mode = request.args.get('delete_mode', 'all_versions')
        if delete_mode not in {'all_versions', 'current_only'}:
            return jsonify({'error': 'Invalid delete mode'}), 400
        file_sync_delete_action = request.args.get('file_sync_delete_action')
        file_sync_guard = build_synced_document_delete_guard(
            FILE_SYNC_SCOPE_PUBLIC,
            doc_id,
            user_id,
            public_workspace_id=active_ws,
            requested_action=file_sync_delete_action,
        )
        if file_sync_guard:
            return jsonify(file_sync_guard), 409
        try:
            apply_synced_document_delete_action(
                FILE_SYNC_SCOPE_PUBLIC,
                doc_id,
                user_id,
                file_sync_delete_action,
                public_workspace_id=active_ws,
            )
            delete_result = delete_document_revision(
                user_id=user_id,
                document_id=doc_id,
                delete_mode=delete_mode,
                public_workspace_id=active_ws,
            )
            
            # Invalidate public workspace search cache since document was deleted
            invalidate_public_workspace_search_cache(active_ws)
            
            return jsonify({'message':'Deleted', **delete_result}), 200
        except ArtifactOperationError as refusal:
            return jsonify({'error': refusal.public_message, 'error_code': refusal.code}), refusal.status_code
        except Exception as e:
            log_route_exception('api_delete_public_document', e)
            return jsonify({'error':'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route('/api/public_documents/<doc_id>/approve-generated-artifact', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_approve_public_generated_artifact(doc_id):
        """Approve a generated chat artifact promotion into the active public workspace."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        try:
            active_ws, ws_doc, _ = require_active_public_workspace(user_id)

            allowed, reason = check_public_workspace_status_allows_operation(ws_doc, 'upload')
            if not allowed:
                return jsonify({'error': reason}), 403

            document_item = get_document_metadata(
                document_id=doc_id,
                user_id=user_id,
                public_workspace_id=active_ws,
            )
            if not document_item:
                return jsonify({'error': 'Document not found or access denied'}), 404

            if document_item.get('generated_artifact_publication_binding'):
                result = decide_artifact_publication(user_id, document_item, 'approved')
                _cleanup_public_generated_artifact_notifications(doc_id, active_ws)
                invalidate_public_workspace_search_cache(active_ws)
                return jsonify(result), 200

            promotion_status = str(document_item.get('generated_artifact_promotion_status') or '').strip().lower()
            if promotion_status != 'pending_approval':
                return jsonify({'error': 'Document is not awaiting generated artifact approval'}), 400

            owner_user_id = str(document_item.get('user_id') or '').strip()
            source_blob_container = str(document_item.get('generated_artifact_source_blob_container') or '').strip()
            source_blob_path = str(document_item.get('generated_artifact_source_blob_path') or '').strip()
            if not owner_user_id or not source_blob_container or not source_blob_path:
                return jsonify({'error': 'Generated artifact source is incomplete'}), 400

            artifact_bytes = download_blob_content(source_blob_container, source_blob_path)
            approver_info = get_current_user_info() or {}
            approver_name = (
                str(approver_info.get('displayName') or '').strip()
                or str(approver_info.get('email') or '').strip()
                or user_id
            )

            try:
                update_document(
                    document_id=doc_id,
                    user_id=owner_user_id,
                    public_workspace_id=active_ws,
                    status='Queued for processing',
                    percentage_complete=0,
                    generated_artifact_promotion_status='approved',
                    generated_artifact_approved_at=datetime.now(timezone.utc).isoformat(),
                    generated_artifact_approved_by_user_id=user_id,
                    generated_artifact_approved_by_display_name=approver_name,
                )
                queue_generated_document_processing(
                    document_id=doc_id,
                    owner_user_id=owner_user_id,
                    normalized_file_name=str(document_item.get('file_name') or 'generated-artifact.json').strip() or 'generated-artifact.json',
                    file_content_bytes=artifact_bytes,
                    public_workspace_id=active_ws,
                )
            except Exception as exc:
                update_document(
                    document_id=doc_id,
                    user_id=owner_user_id,
                    public_workspace_id=active_ws,
                    status=f'Approval failed: {str(exc)}',
                    generated_artifact_promotion_status='approval_failed',
                )
                raise

            _cleanup_public_generated_artifact_notifications(doc_id, active_ws)
            invalidate_public_workspace_search_cache(active_ws)

            workspace_name = str(ws_doc.get('name') or 'this public workspace').strip() or 'this public workspace'
            create_notification(
                user_id=owner_user_id,
                notification_type='approval_request_approved',
                title='Generated artifact approved',
                message=f"{str(document_item.get('file_name') or 'Your generated artifact').strip()} was approved for {workspace_name} and is now processing.",
                link_url='/public_workspaces',
                link_context={
                    'workspace_type': 'public',
                    'public_workspace_id': active_ws,
                    'document_id': doc_id,
                },
                metadata={
                    'document_id': doc_id,
                    'public_workspace_id': active_ws,
                    'request_type': 'generated_artifact_promotion',
                },
            )

            return jsonify({
                'message': 'Generated artifact approved and queued for processing',
                'document_id': doc_id,
            }), 200
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='api_approve_public_generated_artifact')}), 403
        except LookupError as exc:
            return jsonify({'error': public_error_message(exc, 'That item was not found.', context='api_approve_public_generated_artifact')}), 404
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'This generated file could not be approved.', context='api_approve_public_generated_artifact')}), 400
        except Exception as e:
            log_route_exception('api_approve_public_generated_artifact', e)
            return jsonify({'error': 'Error approving generated artifact.'}), 500

    @bp.route('/api/public_documents/<doc_id>/deny-generated-artifact', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_deny_public_generated_artifact(doc_id):
        """Deny a pending generated chat artifact promotion in the active public workspace."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        try:
            active_ws, ws_doc, role = require_active_public_workspace(user_id)
            if role not in ['Owner', 'Admin', 'DocumentManager']:
                return jsonify({'error': 'Access denied'}), 403

            document_item = get_document_metadata(
                document_id=doc_id,
                user_id=user_id,
                public_workspace_id=active_ws,
            )
            if not document_item:
                return jsonify({'error': 'Document not found or access denied'}), 404

            if document_item.get('generated_artifact_publication_binding'):
                result = decide_artifact_publication(user_id, document_item, 'rejected')
                _cleanup_public_generated_artifact_notifications(doc_id, active_ws)
                invalidate_public_workspace_search_cache(active_ws)
                return jsonify(result), 200

            promotion_status = str(document_item.get('generated_artifact_promotion_status') or '').strip().lower()
            if promotion_status != 'pending_approval':
                return jsonify({'error': 'Document is not awaiting generated artifact approval'}), 400

            requester_user_id = (
                str(document_item.get('generated_artifact_requested_by_user_id') or '').strip()
                or str(document_item.get('user_id') or '').strip()
            )
            document_name = str(document_item.get('file_name') or 'This generated artifact').strip() or 'This generated artifact'
            workspace_name = str(ws_doc.get('name') or 'this public workspace').strip() or 'this public workspace'
            denier_name = _get_generated_artifact_actor_name(get_current_user_info(), user_id)

            delete_document_revision(
                user_id=user_id,
                document_id=doc_id,
                delete_mode='all_versions',
                public_workspace_id=active_ws,
            )
            _cleanup_public_generated_artifact_notifications(doc_id, active_ws)
            invalidate_public_workspace_search_cache(active_ws)

            if requester_user_id:
                create_notification(
                    user_id=requester_user_id,
                    notification_type='approval_request_denied',
                    title='Generated artifact denied',
                    message=f"{document_name} was denied for {workspace_name} by {denier_name}.",
                    link_url='/public_workspaces',
                    link_context={
                        'workspace_type': 'public',
                        'public_workspace_id': active_ws,
                    },
                    metadata={
                        'document_id': doc_id,
                        'public_workspace_id': active_ws,
                        'request_type': 'generated_artifact_promotion',
                    },
                )

            return jsonify({'message': 'Generated artifact request denied and removed from the public workspace.'}), 200
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='api_deny_public_generated_artifact')}), 403
        except LookupError as exc:
            return jsonify({'error': public_error_message(exc, 'That item was not found.', context='api_deny_public_generated_artifact')}), 404
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'This generated file could not be denied.', context='api_deny_public_generated_artifact')}), 400
        except Exception as e:
            log_route_exception('api_deny_public_generated_artifact', e)
            return jsonify({'error': 'Error denying generated artifact.'}), 500

    @bp.route('/api/public_documents/<doc_id>/cancel-generated-artifact', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_cancel_public_generated_artifact(doc_id):
        """Cancel a pending generated chat artifact promotion requested by the current user."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        try:
            active_ws, _, _ = require_active_public_workspace(user_id)

            document_item = get_document_metadata(
                document_id=doc_id,
                user_id=user_id,
                public_workspace_id=active_ws,
            )
            if not document_item:
                return jsonify({'error': 'Document not found or access denied'}), 404

            if document_item.get('generated_artifact_publication_binding'):
                result = decide_artifact_publication(user_id, document_item, 'cancelled')
                _cleanup_public_generated_artifact_notifications(doc_id, active_ws)
                invalidate_public_workspace_search_cache(active_ws)
                return jsonify(result), 200

            promotion_status = str(document_item.get('generated_artifact_promotion_status') or '').strip().lower()
            if promotion_status != 'pending_approval':
                return jsonify({'error': 'Document is not awaiting generated artifact approval'}), 400

            requester_user_id = (
                str(document_item.get('generated_artifact_requested_by_user_id') or '').strip()
                or str(document_item.get('user_id') or '').strip()
            )
            if requester_user_id != user_id:
                return jsonify({'error': 'Only the requester can cancel this generated artifact request'}), 403

            delete_document_revision(
                user_id=user_id,
                document_id=doc_id,
                delete_mode='all_versions',
                public_workspace_id=active_ws,
            )
            _cleanup_public_generated_artifact_notifications(doc_id, active_ws)
            invalidate_public_workspace_search_cache(active_ws)

            return jsonify({'message': 'Generated artifact request canceled.'}), 200
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='api_cancel_public_generated_artifact')}), 403
        except LookupError as exc:
            return jsonify({'error': public_error_message(exc, 'That item was not found.', context='api_cancel_public_generated_artifact')}), 404
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'This generated file could not be cancelled.', context='api_cancel_public_generated_artifact')}), 400
        except Exception as e:
            log_route_exception('api_cancel_public_generated_artifact', e)
            return jsonify({'error': 'Error canceling generated artifact.'}), 500

    @bp.route('/api/public_documents/<doc_id>/extract_metadata', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_extract_metadata_public_document(doc_id):
        user_id = get_current_user_id()
        settings = get_settings()
        if not settings.get('enable_extract_meta_data'):
            return jsonify({'error':'Not enabled'}), 403
        active_ws, _ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            return error_response
        executor = current_app.extensions['executor']
        executor.submit(process_metadata_extraction_background, document_id=doc_id, user_id=user_id, public_workspace_id=active_ws)
        return jsonify({'message':'Extraction queued'}), 200

    @bp.route('/api/public_documents/extract_metadata', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_extract_metadata_public_documents_batch():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        settings = get_settings()
        if not settings.get('enable_extract_meta_data'):
            return jsonify({'error': 'Metadata extraction not enabled'}), 403

        active_ws, ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            return error_response

        allowed, reason = check_public_workspace_status_allows_operation(ws_doc, 'upload')
        if not allowed:
            return jsonify({'error': reason}), 403

        payload = request.get_json(silent=True) or {}
        document_ids = payload.get('document_ids')
        if not isinstance(document_ids, list):
            doc_id = payload.get('document_id')
            document_ids = [doc_id] if doc_id else []
        document_ids = list(dict.fromkeys(
            str(document_id).strip()
            for document_id in document_ids
            if str(document_id or '').strip()
        ))
        if not document_ids:
            return jsonify({'error': 'At least one document ID is required.'}), 400

        queued = []
        errors = []
        for document_id in document_ids:
            try:
                document_item = get_document_metadata(
                    document_id=document_id,
                    user_id=user_id,
                    public_workspace_id=active_ws,
                )
                if not document_item:
                    errors.append({'document_id': document_id, 'error': 'Document not found.'})
                    continue
                if document_item.get('public_workspace_id') != active_ws:
                    errors.append({'document_id': document_id, 'error': 'Only documents in the active public workspace can have metadata extracted.'})
                    continue

                current_app.extensions['executor'].submit_stored(
                    f"{document_id}_public_metadata",
                    process_metadata_extraction_background,
                    document_id=document_id,
                    user_id=user_id,
                    public_workspace_id=active_ws
                )
                queued.append({'document_id': document_id})
            except Exception as e:
                log_route_exception('api_extract_metadata_public_documents_batch', e, extra={'document_id': document_id})
                errors.append({'document_id': document_id, 'error': 'Metadata extraction could not be queued for this document.'})

        if queued:
            invalidate_public_workspace_search_cache(active_ws)

        status_code = 202 if queued and not errors else (207 if queued else 400)
        return jsonify({
            'message': f'Queued {len(queued)} document(s) for metadata extraction.',
            'queued': queued,
            'errors': errors,
        }), status_code

    @bp.route('/api/public_documents/reprocess_extraction', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_reprocess_public_document_extraction():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        try:
            active_ws, ws_doc, _ = require_active_public_workspace(
                user_id,
                allowed_roles=('Owner', 'Admin', 'DocumentManager'),
            )
        except ValueError:
            return jsonify({'error': 'No active public workspace selected'}), 400
        except LookupError:
            return jsonify({'error': 'Active public workspace not found'}), 404
        except PermissionError:
            return jsonify({'error': 'Access denied'}), 403

        allowed, reason = check_public_workspace_status_allows_operation(ws_doc, 'delete')
        if not allowed:
            return jsonify({'error': reason}), 403

        payload = request.get_json(silent=True) or {}
        raw_mode = str(payload.get('extraction_mode') or payload.get('target_extraction_mode') or '').strip().lower()
        if raw_mode not in DOCUMENT_INTELLIGENCE_MANUAL_EXTRACTION_MODES:
            return jsonify({'error': 'Extraction mode must be Standard or Enhanced.'}), 400
        target_mode = normalize_document_intelligence_manual_extraction_mode(raw_mode)
        if target_mode == 'layout' and not is_enhanced_extraction_enabled(get_settings()):
            return jsonify({'error': 'Enhanced extraction is disabled. Enable it in Admin Settings first.'}), 400

        document_ids = payload.get('document_ids')
        if not isinstance(document_ids, list):
            doc_id = payload.get('document_id')
            document_ids = [doc_id] if doc_id else []
        document_ids = [str(document_id).strip() for document_id in document_ids if str(document_id or '').strip()]
        if not document_ids:
            return jsonify({'error': 'At least one document ID is required.'}), 400

        queued = []
        errors = []
        for document_id in document_ids:
            try:
                document_item = get_document_metadata(
                    document_id=document_id,
                    user_id=user_id,
                    public_workspace_id=active_ws,
                )
                if not document_item:
                    errors.append({'document_id': document_id, 'error': 'Document not found.'})
                    continue
                if document_item.get('public_workspace_id') != active_ws:
                    errors.append({'document_id': document_id, 'error': 'Only documents in the active public workspace can have extraction changed.'})
                    continue

                is_valid, validation_message = validate_document_reprocess_source(
                    document_item,
                    user_id=user_id,
                    public_workspace_id=active_ws,
                )
                if not is_valid:
                    errors.append({'document_id': document_id, 'error': validation_message})
                    continue

                current_app.extensions['executor'].submit_stored(
                    f"{document_id}_public_di_reprocess_{target_mode}",
                    process_document_reprocess_extraction_background,
                    document_id=document_id,
                    user_id=user_id,
                    target_extraction_mode=target_mode,
                    public_workspace_id=active_ws,
                )
                queued.append({'document_id': document_id, 'extraction_mode': target_mode})
            except Exception as e:
                log_route_exception('api_reprocess_public_document_extraction', e, extra={'document_id': document_id})
                errors.append({'document_id': document_id, 'error': 'Reprocessing could not be queued for this document.'})

        if queued:
            invalidate_public_workspace_search_cache(active_ws)

        status_code = 202 if queued and not errors else (207 if queued else 400)
        target_mode_label = "Enhanced" if target_mode == "layout" else "Standard"
        return jsonify({
            'message': f'Queued {len(queued)} document(s) to extract again with {target_mode_label}.',
            'queued': queued,
            'errors': errors,
        }), status_code

    @bp.route('/api/public_documents/upgrade_legacy', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_upgrade_legacy_public_documents():
        user_id = get_current_user_id()
        active_ws, _ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            return error_response
        try:
            count = upgrade_legacy_documents(user_id=user_id, public_workspace_id=active_ws)
            return jsonify({'message':f'Upgraded {count} docs'}), 200
        except Exception as e:
            log_route_exception('api_upgrade_legacy_public_documents', e)
            return jsonify({'error':'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route('/api/public_workspace_documents/tags', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_get_public_workspace_document_tags():
        """
        Get all unique tags used across one or more public workspaces with document counts.
        Accepts optional `workspace_ids` query param (comma-separated).
        Falls back to all visible public workspaces from user settings if not provided.
        Permission: only workspaces the user has visibility to are included.
        Counts are taken over exactly the documents the chat document list returns, so
        a generated artifact awaiting publication is never counted.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        ws_ids_param = request.args.get('workspace_ids', '')
        selection = request.args.get('public_workspace_selection')
        try:
            eligible_ids = resolve_public_chat_workspace_ids(user_id, selection if selection is not None else 'visible')
        except PublicChatScopeError as error:
            return jsonify({'error': error.public_message, 'error_code': error.code}), error.status_code
        except Exception as error:
            log_event('[PUBLIC_CHAT_SCOPE] Could not load public tag scope.',
                      extra={'error_type': type(error).__name__}, level=logging.ERROR)
            return jsonify({'error': 'Could not load public tags. Please retry.'}), 503

        if ws_ids_param:
            workspace_ids = [wid.strip() for wid in ws_ids_param.split(',') if wid.strip()]
        else:
            workspace_ids = eligible_ids

        visible_ids = set(eligible_ids)
        validated_ids = list(dict.fromkeys(wid for wid in workspace_ids if wid in visible_ids))

        from functions_documents import build_workspace_tags_from_counts
        from functions_document_tag_filters import normalize_tag

        tag_counts = {wid: {} for wid in validated_ids}
        if validated_ids:
            try:
                documents = _query_public_chat_documents(
                    user_id, validated_ids, context='api_get_public_workspace_document_tags',
                )
            except Exception as e:
                log_event(
                    '[PUBLIC_DOCUMENTS] Error fetching public workspace chat tags.',
                    extra={'workspace_count': len(validated_ids), 'error': str(e)},
                    level=logging.ERROR,
                )
                return jsonify({'error': 'Error fetching tags'}), 500
            for document in documents:
                counts = tag_counts.get(document.get('public_workspace_id'))
                if counts is None:
                    continue
                for tag in document.get('tags') or []:
                    normalized_tag = normalize_tag(tag)
                    if normalized_tag:
                        counts[normalized_tag] = counts.get(normalized_tag, 0) + 1

        all_tags = {}
        for wid in validated_ids:
            tags = build_workspace_tags_from_counts(tag_counts[wid], user_id, public_workspace_id=wid)
            for tag in tags:
                if tag['name'] in all_tags:
                    all_tags[tag['name']]['count'] += tag['count']
                else:
                    all_tags[tag['name']] = dict(tag)

        merged = sorted(all_tags.values(), key=lambda t: t['name'])
        return jsonify({'tags': merged}), 200

    @bp.route('/api/public_workspace_documents/tags', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_create_public_workspace_tag():
        """
        Create a new tag in the public workspace.

        Request body:
        {
            "tag_name": "new-tag",
            "color": "#3b82f6"  // optional
        }
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        active_ws, ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            if error_response[1] == 403:
                return jsonify({'error': 'You do not have permission to manage tags'}), 403
            return error_response

        data = request.get_json()
        tag_name = data.get('tag_name')
        color = data.get('color')

        if not tag_name:
            return jsonify({'error': 'tag_name is required'}), 400

        from functions_documents import validate_tag_color, validate_tags
        from functions_document_tag_filters import normalize_tag
        from datetime import datetime, timezone

        try:
            is_valid, error_msg, normalized_tags = validate_tags([tag_name])
            if not is_valid:
                return jsonify({'error': error_msg}), 400

            normalized_tag = normalized_tags[0]
            is_valid_color, color_error, normalized_color = validate_tag_color(color, normalized_tag)
            if not is_valid_color:
                return jsonify({'error': color_error}), 400

            created_at = datetime.now(timezone.utc).isoformat()

            # Decided on the workspace's current copy, so a tag created meanwhile is
            # refused rather than replaced, and nothing else is restored from an older copy.
            def add_definition(definitions):
                if normalized_tag in definitions:
                    raise _PublicTagAnswer(({'error': 'Tag already exists'}, 409))
                definitions[normalized_tag] = {
                    'color': normalized_color,
                    'created_at': created_at
                }
                return True

            error_response = _save_public_tag_definitions(active_ws, user_id, add_definition)
            if error_response:
                return error_response

            return jsonify({
                'message': f'Tag "{normalized_tag}" created successfully',
                'tag': {
                    'name': normalized_tag,
                    'color': normalized_color
                }
            }), 201

        except Exception as e:
            log_route_exception('api_create_public_workspace_tag', e)
            return jsonify({'error': 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route('/api/public_workspace_documents/bulk-tag', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_bulk_tag_public_documents():
        """
        Apply tag operations to multiple public workspace documents.

        Request body:
        {
            "document_ids": ["doc1", "doc2", ...],
            "action": "add_tags" | "remove_tags" | "set_tags",
            "tags": ["tag1", "tag2", ...]
        }
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        active_ws, _ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            if error_response[1] == 403:
                return jsonify({'error': 'You do not have permission to manage tags'}), 403
            return error_response

        data = request.get_json()
        document_ids = data.get('document_ids', [])
        action = data.get('action')
        tags_input = data.get('tags', [])

        if not document_ids or not isinstance(document_ids, list):
            return jsonify({'error': 'document_ids must be a non-empty array'}), 400

        if action not in ['add_tags', 'remove_tags', 'set_tags']:
            return jsonify({'error': 'action must be add_tags, remove_tags, or set_tags'}), 400

        from functions_documents import (
            validate_tags, update_document,
            get_or_create_tag_definition
        )

        is_valid, error_msg, normalized_tags = validate_tags(tags_input)
        if not is_valid:
            return jsonify({'error': error_msg}), 400

        for tag in normalized_tags:
            get_or_create_tag_definition(user_id, tag, workspace_type='public', public_workspace_id=active_ws)

        results = {
            'success': [],
            'errors': []
        }

        try:
            for doc_id in document_ids:
                try:
                    query = "SELECT TOP 1 * FROM c WHERE c.id = @document_id AND c.public_workspace_id = @ws_id ORDER BY c.version DESC"
                    parameters = [
                        {"name": "@document_id", "value": doc_id},
                        {"name": "@ws_id", "value": active_ws}
                    ]

                    document_results = list(
                        cosmos_public_documents_container.query_items(
                            query=query,
                            parameters=parameters,
                            enable_cross_partition_query=True
                        )
                    )

                    if not document_results:
                        results['errors'].append({
                            'document_id': doc_id,
                            'error': 'Document not found or access denied'
                        })
                        continue

                    doc = document_results[0]
                    current_tags = doc.get('tags', [])
                    new_tags = []

                    if action == 'add_tags':
                        new_tags = list(set(current_tags + normalized_tags))
                    elif action == 'remove_tags':
                        new_tags = [t for t in current_tags if t not in normalized_tags]
                    elif action == 'set_tags':
                        new_tags = normalized_tags
                    new_tags = apply_system_tags(doc, new_tags)

                    # Search chunks and blob tags sync in the background
                    update_document(
                        document_id=doc_id,
                        public_workspace_id=active_ws,
                        user_id=user_id,
                        tags=new_tags
                    )

                    results['success'].append({
                        'document_id': doc_id,
                        'tags': new_tags
                    })

                except Exception as doc_error:
                    log_route_exception('api_bulk_tag_public_documents', doc_error, extra={'document_id': doc_id})
                    results['errors'].append({
                        'document_id': doc_id,
                        'error': 'Tags could not be updated for this document.'
                    })

            if results['success']:
                invalidate_public_workspace_search_cache(active_ws)

            status_code = 200 if not results['errors'] else 207
            return jsonify(results), status_code

        except Exception as e:
            log_route_exception('api_bulk_tag_public_documents', e)
            return jsonify({'error': 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route('/api/public_workspace_documents/tags/<tag_name>', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_update_public_workspace_tag(tag_name):
        """
        Update a public workspace tag (rename or change color).

        Request body:
        {
            "new_name": "new-tag-name",  // optional
            "color": "#3b82f6"           // optional
        }
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        active_ws, ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            if error_response[1] == 403:
                return jsonify({'error': 'You do not have permission to manage tags'}), 403
            return error_response

        data = request.get_json()
        new_name = data.get('new_name')
        new_color = data.get('color')

        from functions_documents import validate_tag_color, validate_tags, update_document
        from functions_document_tag_filters import normalize_tag

        try:
            normalized_old_tag = normalize_tag(tag_name)

            if new_name:
                is_valid, error_msg, normalized_new = validate_tags([new_name])
                if not is_valid:
                    return jsonify({'error': error_msg}), 400

                normalized_new_tag = normalized_new[0]

                # The definition moves first, on the workspace's current copy: a refusal
                # there (the caller's tag role removed meanwhile, the workspace deleted,
                # or one that kept changing) leaves every document untouched. A definition
                # that has already moved is left alone, so repeating the request after a
                # document failed finishes the documents that still carry the old name.
                def rename_definition(definitions):
                    if normalized_old_tag not in definitions:
                        return False
                    definitions[normalized_new_tag] = definitions.pop(normalized_old_tag)
                    return True

                error_response = _save_public_tag_definitions(active_ws, user_id, rename_definition)
                if error_response:
                    return error_response

                query = "SELECT * FROM c WHERE c.public_workspace_id = @ws_id"
                parameters = [{"name": "@ws_id", "value": active_ws}]
                documents = list(cosmos_public_documents_container.query_items(
                    query=query, parameters=parameters, enable_cross_partition_query=True
                ))

                latest_documents = {}
                for doc in documents:
                    file_name = document_name_identity(doc)
                    if file_name not in latest_documents or doc['version'] > latest_documents[file_name]['version']:
                        latest_documents[file_name] = doc

                all_docs = list(latest_documents.values())
                updated_count = 0
                kept_count = 0

                for doc in all_docs:
                    if is_system_tag(doc, normalized_old_tag):
                        kept_count += 1
                    elif normalized_old_tag in doc.get('tags', []):
                        current_tags = doc['tags']
                        new_tags = [normalized_new_tag if t == normalized_old_tag else t for t in current_tags]

                        # Search chunks and blob tags sync in the background
                        update_document(
                            document_id=doc['id'],
                            public_workspace_id=active_ws,
                            user_id=user_id,
                            tags=new_tags
                        )

                        updated_count += 1

                invalidate_public_workspace_search_cache(active_ws)

                return jsonify({
                    'message': f'Tag renamed from "{normalized_old_tag}" to "{normalized_new_tag}"',
                    'documents_updated': updated_count,
                    **({'system_documents_kept': kept_count} if kept_count else {})
                }), 200

            if new_color:
                from datetime import datetime, timezone

                is_valid_color, color_error, normalized_color = validate_tag_color(new_color, normalized_old_tag)
                if not is_valid_color:
                    return jsonify({'error': color_error}), 400

                created_at = datetime.now(timezone.utc).isoformat()

                def recolor_definition(definitions):
                    if normalized_old_tag in definitions:
                        definitions[normalized_old_tag]['color'] = normalized_color
                    else:
                        definitions[normalized_old_tag] = {
                            'color': normalized_color,
                            'created_at': created_at
                        }
                    return True

                error_response = _save_public_tag_definitions(active_ws, user_id, recolor_definition)
                if error_response:
                    return error_response

                return jsonify({
                    'message': f'Tag color updated for "{normalized_old_tag}"',
                    'tag': {
                        'name': normalized_old_tag,
                        'color': normalized_color
                    }
                }), 200

            return jsonify({'error': 'No updates specified'}), 400

        except Exception as e:
            log_route_exception('api_update_public_workspace_tag', e)
            return jsonify({'error': 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route('/api/public_workspace_documents/tags/<tag_name>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_public_workspaces')
    def api_delete_public_workspace_tag(tag_name):
        """Delete a tag from all documents in the public workspace."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        active_ws, ws_doc, _role, error_response = _require_active_public_workspace_response(
            user_id,
            PUBLIC_WORKSPACE_MANAGER_ROLES,
        )
        if error_response:
            if error_response[1] == 403:
                return jsonify({'error': 'You do not have permission to manage tags'}), 403
            return error_response

        from functions_documents import update_document
        from functions_document_tag_filters import normalize_tag

        try:
            normalized_tag = normalize_tag(tag_name)

            # The definition goes first, on the workspace's current copy: a refusal there
            # leaves every document untouched. A definition already removed is left alone,
            # so repeating the request after a document failed finishes the documents that
            # still carry the tag.
            def remove_definition(definitions):
                if normalized_tag not in definitions:
                    return False
                definitions.pop(normalized_tag)
                return True

            error_response = _save_public_tag_definitions(active_ws, user_id, remove_definition)
            if error_response:
                return error_response

            query = "SELECT * FROM c WHERE c.public_workspace_id = @ws_id"
            parameters = [{"name": "@ws_id", "value": active_ws}]
            documents = list(cosmos_public_documents_container.query_items(
                query=query, parameters=parameters, enable_cross_partition_query=True
            ))

            latest_documents = {}
            for doc in documents:
                file_name = document_name_identity(doc)
                if file_name not in latest_documents or doc['version'] > latest_documents[file_name]['version']:
                    latest_documents[file_name] = doc

            all_docs = list(latest_documents.values())
            updated_count = 0
            kept_count = 0

            for doc in all_docs:
                if is_system_tag(doc, normalized_tag):
                    kept_count += 1
                elif normalized_tag in doc.get('tags', []):
                    new_tags = [t for t in doc['tags'] if t != normalized_tag]

                    # Search chunks and blob tags sync in the background
                    update_document(
                        document_id=doc['id'],
                        public_workspace_id=active_ws,
                        user_id=user_id,
                        tags=new_tags
                    )

                    updated_count += 1

            if updated_count > 0:
                invalidate_public_workspace_search_cache(active_ws)

            return jsonify({
                'message': f'Tag "{normalized_tag}" deleted from {updated_count} document(s)',
                **({'system_documents_kept': kept_count} if kept_count else {})
            }), 200

        except Exception as e:
            log_route_exception('api_delete_public_workspace_tag', e)
            return jsonify({'error': 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500
