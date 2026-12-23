# route_external_public_documents.py:

import logging

from content_screening.access import register_document_api_guards
from content_screening.contracts import ScreeningError
from content_screening.document_scans import prepare_document_upload
import tempfile
import os
from functions_document_access_index import validate_document_access_index_shadow
from functions_document_intake import process_document_upload_background
from functions_document_revisions import select_current_documents
from config import *
import uuid
from flask import jsonify, request
from werkzeug.utils import secure_filename
from functions_authentication import *
from functions_settings import *
from functions_public_workspaces import *
from functions_documents import *
from functions_document_access_index import (
    DOCUMENT_ACCESS_SCOPE_PUBLIC,
    is_document_access_shadow_validation_enabled,
    query_items_with_cosmos_diagnostics,
    query_document_access_index_documents,
    query_document_access_index_legacy_count,
)
from functions_appinsights import log_event
from functions_activity_logging import log_document_metadata_update_transaction
from swagger_wrapper import swagger_route, get_auth_security
from flask import current_app
from functions_document_readiness import documents_ready_required
from functions_legal_hold import LegalHoldRefusal
from functions_route_errors import log_route_exception


PUBLIC_WORKSPACE_EXTERNAL_READER_ROLES = ("Owner", "Admin", "DocumentManager", "User")
PUBLIC_WORKSPACE_EXTERNAL_MANAGER_ROLES = ("Owner", "Admin", "DocumentManager")


def _get_external_request_value(field_name):
    return str(request.values.get(field_name) or '').strip()


def _require_external_public_workspace_context(allowed_roles, operation_type=None):
    user_id = _get_external_request_value('user_id')
    active_workspace_id = _get_external_request_value('active_workspace_id')

    if not user_id:
        return None, None, None, None, (jsonify({'error': 'user_id is required'}), 400)

    if not active_workspace_id:
        return None, None, None, None, (jsonify({'error': 'active_workspace_id is required'}), 400)

    workspace_doc = find_public_workspace_by_id(active_workspace_id)
    if not workspace_doc:
        return None, None, None, None, (jsonify({'error': 'Public workspace not found'}), 404)

    role = get_user_role_in_public_workspace(workspace_doc, user_id)
    allowed_role_names = {allowed_role.lower() for allowed_role in allowed_roles}
    if not role or role.lower() not in allowed_role_names:
        return None, None, None, None, (jsonify({'error': 'Access denied'}), 403)

    if operation_type:
        operation_allowed, reason = check_public_workspace_status_allows_operation(workspace_doc, operation_type)
        if not operation_allowed:
            return None, None, None, None, (jsonify({'error': reason}), 403)

    return user_id, active_workspace_id, workspace_doc, role, None

def register_route_external_public_documents(bp):
    """
    Provides backend routes for public-level document management:
    - GET /external/public_documents      (list)
    - POST /external/public_documents/upload
    - DELETE /external/public_documents/<doc_id>
    """
    register_document_api_guards(
        bp,
        user_resolver=lambda: _get_external_request_value("user_id"),
        attach_origin_summary=False,
    )
    @bp.route('/external/public_documents/upload', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @accesstoken_required
    @enabled_required("enable_public_workspaces")
    @documents_ready_required
    def external_upload_public_document():
        """
        Upload one or more documents to the currently active public workspace.
        Mirrors logic from api_user_upload_document but scoped to public context.
        """
        user_id, active_workspace_id, _workspace_doc, _role, error_response = _require_external_public_workspace_context(
            PUBLIC_WORKSPACE_EXTERNAL_MANAGER_ROLES,
            operation_type='upload',
        )
        if error_response:
            return error_response

        classification = request.form.get('classification')

        log_event(
            '[EXTERNAL_PUBLIC_DOCUMENTS] Authorized external public document upload request.',
            extra={
                'user_id': user_id,
                'public_workspace_id': active_workspace_id,
                'classification': classification,
            },
            debug_only=True,
        )

        if 'file' not in request.files:
            return jsonify({'error': 'No file part in the request'}), 400

        files = request.files.getlist('file')
        if not files or all(not f.filename for f in files):
            return jsonify({'error': 'No file selected or files have no name'}), 400

        processed_docs = []
        upload_errors = []

        for file in files:
            if not file.filename:
                upload_errors.append(f"Skipped a file with no name.")
                continue

            original_filename = file.filename
            safe_suffix_filename = secure_filename(original_filename)
            file_ext = os.path.splitext(safe_suffix_filename)[1].lower()

            if not allowed_file(original_filename):
                upload_errors.append(f"File type not allowed for: {original_filename}")
                continue

            if not os.path.splitext(original_filename)[1]:
                upload_errors.append(f"Could not determine file extension for: {original_filename}")
                continue

            parent_document_id = str(uuid.uuid4())
            temp_file_path = None

            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=file_ext) as tmp_file:
                    temp_file_path = tmp_file.name
                    file.save(tmp_file.name)
            except Exception as e:
                log_route_exception('external_upload_public_document', e)
                upload_errors.append(f"Failed to save temporary file for {original_filename}.")
                if temp_file_path and os.path.exists(temp_file_path):
                    os.remove(temp_file_path)
                continue

            try:
                create_document(
                    file_name=original_filename,
                    public_workspace_id=active_workspace_id,
                    user_id=user_id,
                    document_id=parent_document_id,
                    num_file_chunks=0,
                    status="Queued for processing",
                    source_file_path=temp_file_path,
                )

                update_document(
                    document_id=parent_document_id,
                    user_id=user_id,
                    public_workspace_id=active_workspace_id,
                    percentage_complete=0
                )

                prepare_document_upload(
                    document_id=parent_document_id,
                    user_id=user_id,
                    temp_file_path=temp_file_path,
                    original_filename=original_filename,
                    public_workspace_id=active_workspace_id,
                )
                current_app.extensions['executor'].submit_stored(
                    parent_document_id, 
                    process_document_upload_background, 
                    document_id=parent_document_id, 
                    public_workspace_id=active_workspace_id, 
                    user_id=user_id, 
                    temp_file_path=temp_file_path, 
                    original_filename=original_filename
                )

                processed_docs.append({'document_id': parent_document_id, 'filename': original_filename})

            except Exception as e:
                log_event(
                    "[CONTENT_SCREENING] Workspace upload preparation or queueing failed.",
                    extra={"document_id": parent_document_id, "scope": "public", "exception_type": type(e).__name__},
                    level=logging.ERROR,
                )
                message = e.public_message if isinstance(e, ScreeningError) else "Unable to prepare or queue this upload."
                upload_errors.append(f"Upload failed for {original_filename}: {message}")
                if temp_file_path and os.path.exists(temp_file_path):
                    os.remove(temp_file_path)

        response_status = 200 if processed_docs and not upload_errors else 207
        if not processed_docs and upload_errors:
            response_status = 400

        return jsonify({
            'message': f'Processed {len(processed_docs)} file(s). Check status periodically.',
            'document_ids': [doc['document_id'] for doc in processed_docs],
            'processed_filenames': [doc['filename'] for doc in processed_docs],
            'errors': upload_errors
        }), response_status

        
    @bp.route('/external/public_documents', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @accesstoken_required
    @enabled_required("enable_public_workspaces")
    def external_get_public_documents():
        """
        Return a paginated, filtered list of documents for the user's *active* public.
        Mirrors logic of api_get_user_documents.
        """
        user_id, active_workspace_id, _workspace_doc, _role, error_response = _require_external_public_workspace_context(
            PUBLIC_WORKSPACE_EXTERNAL_READER_ROLES,
            operation_type='view',
        )
        if error_response:
            return error_response

        # --- 1) Read pagination and filter parameters ---
        page = request.args.get('page', default=1, type=int)
        page_size = request.args.get('page_size', default=10, type=int)
        search_term = request.args.get('search', default=None, type=str)
        classification_filter = request.args.get('classification', default=None, type=str)
        author_filter = request.args.get('author', default=None, type=str)
        keywords_filter = request.args.get('keywords', default=None, type=str)
        abstract_filter = request.args.get('abstract', default=None, type=str)

        if page < 1: page = 1
        if page_size < 1: page_size = 10
        legacy_count = 0

        # --- 2) Build dynamic WHERE clause and parameters ---
        query_conditions = ["c.public_workspace_id = @public_workspace_id"]
        query_params = [{"name": "@public_workspace_id", "value": active_workspace_id}]
        param_count = 0

        if search_term:
            param_name = f"@search_term_{param_count}"
            query_conditions.append(f"(CONTAINS(LOWER(c.file_name ?? ''), LOWER({param_name})) OR CONTAINS(LOWER(c.title ?? ''), LOWER({param_name})))")
            query_params.append({"name": param_name, "value": search_term})
            param_count += 1

        if classification_filter:
            param_name = f"@classification_{param_count}"
            if classification_filter.lower() == 'none':
                query_conditions.append(f"(NOT IS_DEFINED(c.document_classification) OR c.document_classification = null OR c.document_classification = '')")
            else:
                query_conditions.append(f"c.document_classification = {param_name}")
                query_params.append({"name": param_name, "value": classification_filter})
                param_count += 1

        if author_filter:
            param_name = f"@author_{param_count}"
            query_conditions.append(f"ARRAY_CONTAINS(c.authors, {param_name}, true)")
            query_params.append({"name": param_name, "value": author_filter})
            param_count += 1

        if keywords_filter:
            param_name = f"@keywords_{param_count}"
            query_conditions.append(f"ARRAY_CONTAINS(c.keywords, {param_name}, true)")
            query_params.append({"name": param_name, "value": keywords_filter})
            param_count += 1

        if abstract_filter:
            param_name = f"@abstract_{param_count}"
            query_conditions.append(f"CONTAINS(LOWER(c.abstract ?? ''), LOWER({param_name}))")
            query_params.append({"name": param_name, "value": abstract_filter})
            param_count += 1

        where_clause = " AND ".join(query_conditions)
        shadow_filters = {
            'search': search_term,
            'classification': classification_filter,
            'classification_none_matches_literal': False,
            'author': author_filter,
            'keywords': keywords_filter,
            'abstract': abstract_filter,
            'array_match_mode': 'exact',
        }
        used_document_access_index = False

        # --- 3) Query matching documents, then collapse to current revisions before paginating ---
        try:
            offset = (page - 1) * page_size
            data_query_str = f"""
                SELECT *
                FROM c
                WHERE {where_clause}
            """
            index_read_result = query_document_access_index_documents(
                source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                public_workspace_id=active_workspace_id,
                filters=shadow_filters,
            )
            if index_read_result.get('success'):
                used_document_access_index = True
                current_docs = sort_documents(index_read_result.get('documents', []))
                if is_document_access_shadow_validation_enabled():
                    try:
                        matching_docs, source_query_metrics = query_items_with_cosmos_diagnostics(
                            cosmos_public_documents_container,
                            diagnostics_label='source_documents',
                            query=data_query_str,
                            parameters=query_params,
                            enable_cross_partition_query=True
                        )
                        source_current_docs = sort_documents(select_current_documents(matching_docs))
                        validate_document_access_index_shadow(
                            source_current_docs,
                            source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                            user_id=user_id,
                            public_workspace_id=active_workspace_id,
                            filters=shadow_filters,
                            source_query_metrics=source_query_metrics,
                            context='external_get_public_documents',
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
                    query=data_query_str,
                    parameters=query_params,
                    enable_cross_partition_query=True
                )
                current_docs = sort_documents(select_current_documents(matching_docs))
                validate_document_access_index_shadow(
                    current_docs,
                    source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                    user_id=user_id,
                    public_workspace_id=active_workspace_id,
                    filters=shadow_filters,
                    source_query_metrics=source_query_metrics,
                    context='external_get_public_documents',
                )
            total_count = len(current_docs)
            docs = current_docs[offset:offset + page_size]
        except Exception as e:
            log_event(
                '[EXTERNAL_PUBLIC_DOCUMENTS] Error fetching public documents.',
                extra={'public_workspace_id': active_workspace_id, 'error': str(e)},
                level=logging.ERROR,
            )
            return jsonify({"error": "Error fetching documents."}), 500

        
        # --- new: do we have any legacy documents? ---
        if used_document_access_index:
            legacy_count_result = query_document_access_index_legacy_count(
                source_scope=DOCUMENT_ACCESS_SCOPE_PUBLIC,
                public_workspace_id=active_workspace_id,
            )
            legacy_count = legacy_count_result.get('legacy_count', 0) if legacy_count_result.get('success') else 0
        else:
            try:
                legacy_q = """
                    SELECT VALUE COUNT(1)
                    FROM c
                    WHERE c.public_workspace_id = @public_workspace_id
                        AND NOT IS_DEFINED(c.percentage_complete)
                """
                legacy_docs = list(
                    cosmos_public_documents_container.query_items(
                        query=legacy_q,
                        parameters=[{"name":"@public_workspace_id","value":active_workspace_id}],
                        enable_cross_partition_query=True
                    )
                )
                legacy_count = legacy_docs[0] if legacy_docs else 0
            except Exception as e:
                log_event(
                    '[EXTERNAL_PUBLIC_DOCUMENTS] Error executing public legacy document query.',
                    extra={'public_workspace_id': active_workspace_id, 'error': str(e)},
                    level=logging.ERROR,
                )

        # --- 5) Return results ---
        return jsonify({
            "documents": docs,
            "page": page,
            "page_size": page_size,
            "total_count": total_count,
            "needs_legacy_update_check": legacy_count > 0
        }), 200


    @bp.route('/external/public_documents/<document_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @accesstoken_required
    @enabled_required("enable_public_workspaces")
    def external_get_public_document(document_id):
        """
        Return metadata for a specific public document, validating public workspace membership.
        Mirrors logic of api_get_user_document.
        """
        user_id, active_workspace_id, _workspace_doc, _role, error_response = _require_external_public_workspace_context(
            PUBLIC_WORKSPACE_EXTERNAL_READER_ROLES,
            operation_type='view',
        )
        if error_response:
            return error_response

        return get_document(user_id=user_id, document_id=document_id, public_workspace_id=active_workspace_id)

    @bp.route('/external/public_documents/<document_id>', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @accesstoken_required
    @enabled_required("enable_public_workspaces")
    def external_patch_public_document(document_id):
        """
        Update metadata fields for a public document. Mirrors logic from api_patch_user_document.
        """
        user_id, active_workspace_id, _workspace_doc, _role, error_response = _require_external_public_workspace_context(
            PUBLIC_WORKSPACE_EXTERNAL_MANAGER_ROLES,
            operation_type='upload',
        )
        if error_response:
            return error_response

        data = request.get_json(silent=True) or {}
        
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
                if isinstance(data['keywords'], list):
                    document_updates['keywords'] = data['keywords']
                    updated_fields['keywords'] = data['keywords']
                else:
                    keywords_list = [kw.strip() for kw in data['keywords'].split(',')]
                    document_updates['keywords'] = keywords_list
                    updated_fields['keywords'] = keywords_list
            if 'publication_date' in data:
                document_updates['publication_date'] = data['publication_date']
                updated_fields['publication_date'] = data['publication_date']
            if 'document_classification' in data:
                document_updates['document_classification'] = data['document_classification']
                updated_fields['document_classification'] = data['document_classification']
            if 'authors' in data:
                if isinstance(data['authors'], list):
                    document_updates['authors'] = data['authors']
                    updated_fields['authors'] = data['authors']
                else:
                    authors_list = [data['authors']]
                    document_updates['authors'] = authors_list
                    updated_fields['authors'] = authors_list

            # Save every change in one update; search chunks are synced in the background
            update_result = {}
            if document_updates:
                update_result = update_document(
                    document_id=document_id,
                    public_workspace_id=active_workspace_id,
                    user_id=user_id,
                    **document_updates,
                ) or {}

            # Log the metadata update transaction if any fields were updated
            if updated_fields:
                doc_response = get_document(user_id, document_id, public_workspace_id=active_workspace_id)
                doc = None
                if isinstance(doc_response, tuple):
                    resp, status_code = doc_response
                    if status_code == 200 and hasattr(resp, 'get_json'):
                        doc = resp.get_json()
                elif hasattr(doc_response, 'get_json'):
                    doc = doc_response.get_json()
                else:
                    doc = doc_response

                if doc and isinstance(doc, dict):
                    log_document_metadata_update_transaction(
                        user_id=user_id,
                        document_id=document_id,
                        workspace_type='public',
                        file_name=doc.get('file_name', 'Unknown'),
                        updated_fields=updated_fields,
                        file_type=doc.get('file_type'),
                        public_workspace_id=active_workspace_id
                    )

            response_payload = {'message': 'Public document metadata updated successfully'}
            if isinstance(update_result, dict) and update_result.get('search_sync'):
                response_payload['search_sync'] = update_result['search_sync']
            return jsonify(response_payload), 200
        except Exception as e:
            log_event(
                '[DOCUMENT_METADATA] Failed to update public document metadata through the external API',
                {'document_id': document_id, 'public_workspace_id': active_workspace_id, 'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to update document metadata'}), 500
   


    @bp.route('/external/public_documents/<document_id>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @accesstoken_required
    @enabled_required("enable_public_workspaces")
    def external_delete_public_document(document_id):
        """
        Delete a public document and its associated chunks.
        Mirrors api_delete_user_document with public context and permissions.
        """
        user_id, active_workspace_id, _workspace_doc, _role, error_response = _require_external_public_workspace_context(
            PUBLIC_WORKSPACE_EXTERNAL_MANAGER_ROLES,
            operation_type='delete',
        )
        if error_response:
            return error_response
        delete_mode = request.args.get('delete_mode', 'all_versions')

        if delete_mode not in {'all_versions', 'current_only'}:
            return jsonify({'error': 'Invalid delete mode'}), 400

        try:
            delete_result = delete_document_revision(
                user_id=user_id,
                document_id=document_id,
                delete_mode=delete_mode,
                public_workspace_id=active_workspace_id,
            )
            return jsonify({
                'message': 'Public document deleted successfully',
                **delete_result,
            }), 200
        except LegalHoldRefusal as error:
            return jsonify({'error': str(error), 'code': error.code}), error.status_code
        except Exception as e:
            log_route_exception('external_delete_public_document', e)
            return jsonify({'error': 'Error deleting public document.'}), 500


    @bp.route('/external/public_documents/<document_id>/extract_metadata', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @accesstoken_required
    @enabled_required("enable_public_workspaces")
    def external_extract_public_metadata(document_id):
        """
        POST /external/public_documents/<document_id>/extract_metadata
        Queues a background job to extract metadata for a public document.
        """
        user_id, active_workspace_id, _workspace_doc, _role, error_response = _require_external_public_workspace_context(
            PUBLIC_WORKSPACE_EXTERNAL_MANAGER_ROLES,
            operation_type='upload',
        )
        if error_response:
            return error_response

        doc_response, status_code = get_document(
            user_id=user_id,
            document_id=document_id,
            public_workspace_id=active_workspace_id,
        )
        if status_code != 200:
            return doc_response, status_code

        # Queue the public metadata extraction task
        current_app.extensions['executor'].submit_stored(
            f"{document_id}_public_metadata",
            process_metadata_extraction_background,
            document_id=document_id,
            user_id=user_id,
            public_workspace_id=active_workspace_id
        )

        return jsonify({
            'message': 'Public metadata extraction has been queued. Check document status periodically.',
            'document_id': document_id
        }), 200
        
    @bp.route('/external/public_documents/upgrade_legacy', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @accesstoken_required
    @enabled_required("enable_public_workspaces")
    def external_upgrade_legacy_public_documents():
        user_id, active_workspace_id, _workspace_doc, _role, error_response = _require_external_public_workspace_context(
            PUBLIC_WORKSPACE_EXTERNAL_MANAGER_ROLES,
            operation_type='upload',
        )
        if error_response:
            return error_response

        # returns how many docs were updated
        try:
            # your existing function, but pass public_workspace_id
            count = upgrade_legacy_documents(user_id=user_id, public_workspace_id=active_workspace_id)
            return jsonify({
                "message": f"Upgraded {count} public document(s) to the new format."
            }), 200
        except Exception as e:
            log_route_exception('external_upgrade_legacy_public_documents', e)
            return jsonify({'error': 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500
