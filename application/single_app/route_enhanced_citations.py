# route_enhanced_citations.py
# Backend endpoints for enhanced citations supporting different media types

from flask import jsonify, request, Response
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
import tempfile
import requests
import mimetypes
import io
import uuid
import zipfile
from urllib.parse import quote
import pandas
import fitz
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from azure.core.exceptions import AzureError, ResourceNotFoundError
from werkzeug.utils import secure_filename

from functions_workspace_artifacts import is_artifact_document
from content_screening.access import (
    assert_blob_available,
    assert_current_request_sources_available,
    assert_document_available,
    assert_evidence_available,
    get_available_blob_reference,
    read_available_document_bytes,
)
from content_screening.contracts import DocumentNotAFileError, ScreeningError
from excel_workbook_reader import build_excel_table_preview
from functions_authentication import login_required, user_required, get_current_user_id, get_current_user_info
from functions_appinsights import log_event
from functions_workspace_saves import cancel_save_request, read_workspace_saves, save_generated_file
from functions_settings import get_max_file_size_mb, get_settings, enabled_required
from functions_documents import build_document_download_response
from functions_documents import get_document_blob_storage_info, get_document_record
from functions_image_formats import (
    ImageFormatError,
    PREVIEW_VARIANTS,
    is_image_file_name,
    is_raster_too_large_to_load,
    to_browser_image,
)
from functions_image_references import personal_document_metadata_reader
from functions_conversation_memory import is_conversation_memory_blob_path
from functions_visio import render_vsdx_page_preview
from functions_group import get_user_groups
from public_source_access import get_public_source_workspace_ids
from functions_chat_artifact_access import _get_authorized_chat_artifact_message
from functions_generated_file_approvals import assert_generated_file_approval_allows_download
from functions_generated_artifact_sources import authorize_generated_artifact_source, has_generated_artifact_source
from functions_orchestration_artifact_binding import is_orchestration_artifact_source
from functions_saved_analysis import authorize_analysis_artifact
from functions_saved_images import read_saved_image_file
from functions_simplechat_operations import (
    download_blob_content,
)
from swagger_wrapper import swagger_route, get_auth_security
from config import CLIENTS, storage_account_user_documents_container_name, storage_account_group_documents_container_name, storage_account_public_documents_container_name, storage_account_personal_chat_container_name, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, AUDIO_EXTENSIONS, TABULAR_EXTENSIONS, VISIO_EXTENSIONS, cosmos_messages_container, cosmos_conversations_container
from functions_debug import debug_print
from functions_route_errors import log_route_exception


def _sanitize_tabular_preview_value(value):
    """Convert pandas preview values into JSON-safe display strings."""
    if hasattr(value, 'item') and not isinstance(value, (str, bytes)):
        try:
            value = value.item()
        except (TypeError, ValueError):
            pass  # Keep values that have no Python scalar form.

    if value is None:
        return ''

    if pandas.api.types.is_scalar(value):
        try:
            if pandas.isna(value):
                return ''
        except (TypeError, ValueError):
            pass  # Values that cannot be tested for NaN are formatted below.

    if isinstance(value, bytes):
        return value.decode('utf-8', errors='replace')

    if hasattr(value, 'isoformat') and not isinstance(value, str):
        try:
            return value.isoformat()
        except TypeError:
            pass

    return str(value)


def _serialize_tabular_preview_table(df_preview):
    """Build JSON-safe tabular preview payload pieces for the browser."""
    columns = [
        _sanitize_tabular_preview_value(column)
        for column in df_preview.columns.tolist()
    ]
    rows = [
        [_sanitize_tabular_preview_value(cell) for cell in row]
        for row in df_preview.itertuples(index=False, name=None)
    ]
    return columns, rows


def _preview_integer(value, name, default, minimum=0, maximum=None):
    if value is None:
        return default
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise ValueError(f"{name} must be an integer.")
    parsed = int(value)
    if parsed < minimum or maximum is not None and parsed > maximum:
        raise ValueError(f"{name} is outside the supported preview range.")
    return parsed


def _resolve_document_blob_reference(raw_doc):
    """Resolve the persisted blob container and path for the cited document."""
    _, container_name, blob_name = get_available_blob_reference(raw_doc, purpose="citation")
    if not container_name or not blob_name:
        raise FileNotFoundError("Blob reference is incomplete for this document")
    return container_name, blob_name


def _normalize_generated_artifact_target_scope(raw_scope):
    normalized_scope = str(raw_scope or "personal").strip().lower()
    if normalized_scope not in {"personal", "group", "public"}:
        raise ValueError("workspace_scope must be 'personal', 'group', or 'public'")
    return normalized_scope


def _build_workspace_generated_artifact_file_name(file_name, artifact_message_id):
    normalized_file_name = str(file_name or "").replace("\\", "/").split("/")[-1].strip()
    if not normalized_file_name:
        normalized_file_name = "generated-artifact.json"

    base_name, extension = os.path.splitext(normalized_file_name)
    normalized_base_name = base_name.strip() or "generated-artifact"
    normalized_extension = extension or ".json"
    suffix = str(artifact_message_id or "").strip()[-6:] or uuid.uuid4().hex[:6]
    return f"{normalized_base_name} (artifact {suffix}){normalized_extension}"


def _resolve_generated_artifact_file_name(message_item):
    """Resolve the best workspace/download filename for a generated chat artifact."""
    message_item = message_item if isinstance(message_item, dict) else {}
    raw_file_name = str(message_item.get("filename") or "generated-artifact.json").strip() or "generated-artifact.json"
    normalized_file_name = raw_file_name.replace("\\", "/").split("/")[-1].strip() or "generated-artifact.json"
    metadata = message_item.get("metadata", {}) if isinstance(message_item.get("metadata", {}), dict) else {}
    output_format = str(metadata.get("generated_artifact_output_format") or "").strip().lower().lstrip(".")
    output_extension = {
        "csv": ".csv",
        "json": ".json",
        "markdown": ".md",
        "md": ".md",
    }.get(output_format)

    if not output_extension:
        return normalized_file_name

    base_name, current_extension = os.path.splitext(normalized_file_name)
    normalized_current_extension = current_extension.lower()
    if normalized_current_extension == output_extension:
        return normalized_file_name

    if normalized_current_extension in {"", ".json"} and output_extension != ".json":
        normalized_base_name = base_name.strip() or "generated-artifact"
        return f"{normalized_base_name}{output_extension}"

    return normalized_file_name


def _normalize_response_file_name(file_name, fallback='download'):
    normalized_file_name = str(file_name or fallback).replace('\\', '/').split('/')[-1].strip()
    normalized_file_name = normalized_file_name.replace('\r', '').replace('\n', '')
    if not normalized_file_name:
        normalized_file_name = fallback

    ascii_file_name = secure_filename(normalized_file_name) or secure_filename(str(fallback)) or 'download'
    return normalized_file_name, ascii_file_name


def _build_content_disposition(disposition, file_name, fallback='download'):
    normalized_disposition = 'attachment' if disposition == 'attachment' else 'inline'
    normalized_file_name, ascii_file_name = _normalize_response_file_name(file_name, fallback=fallback)
    encoded_file_name = quote(normalized_file_name, safe='')
    return f'{normalized_disposition}; filename="{ascii_file_name}"; filename*=UTF-8\'\'{encoded_file_name}'


def _serve_chat_artifact_download(user_id, conversation_id, message_id):
    """Read an authorized chat artifact, not a workspace document's representation."""
    artifact = _get_authorized_chat_artifact_message(user_id, conversation_id, message_id)
    with ExitStack() as resources:
        active_document = None
        streamed = False
        if artifact.get('workspace_document_id'):
            active_document, content = read_available_document_bytes(
                artifact['workspace_document_id'], user_id=user_id, purpose='chat_file',
            )
        elif has_generated_artifact_source(artifact.get('metadata') or {}):
            # This explicit source can exceed the old in-memory artifact path.
            from functions_simplechat_operations import open_generated_chat_artifact_stream

            content = resources.enter_context(open_generated_chat_artifact_stream(artifact))
            streamed = True
        else:
            content = download_blob_content(artifact['blob_container'], artifact['blob_path'])
        current = _get_authorized_chat_artifact_message(user_id, conversation_id, message_id)
        identity_fields = ('id', 'conversation_id', 'workspace_document_id', 'blob_container', 'blob_path', 'filename', '_etag')
        digest = (artifact.get('metadata') or {}).get('generated_artifact_content_sha256')
        current_digest = (current.get('metadata') or {}).get('generated_artifact_content_sha256')
        if any(artifact.get(field) != current.get(field) for field in identity_fields) or digest != current_digest:
            raise LookupError('The artifact changed during download.')
        if not streamed and active_document is None and digest and hashlib.sha256(content).hexdigest() != digest:
            raise LookupError('The artifact content changed.')

        file_name = (active_document or {}).get('file_name') or _resolve_generated_artifact_file_name(current)
        if active_document is None and is_orchestration_artifact_source(
            (current.get('metadata') or {}).get('generated_artifact_source'),
        ):
            authorized = authorize_generated_artifact_source(user_id, current)
            content_type = authorized['descriptor']['media_type']
        else:
            content_type = {
                '.csv': 'text/csv; charset=utf-8',
                '.md': 'text/markdown; charset=utf-8',
                '.json': 'application/json',
            }.get(os.path.splitext(file_name)[1].lower()) or mimetypes.guess_type(file_name)[0] or 'application/octet-stream'
        response = Response(
            iter(lambda: content.read(65536), b'') if streamed else content,
            content_type=content_type, headers={
                'Content-Length': str(current['metadata']['generated_artifact_size_bytes'] if streamed else len(content)),
                'Content-Disposition': _build_content_disposition('attachment', file_name),
                'Cache-Control': 'private, no-store',
                'X-Content-Type-Options': 'nosniff',
            },
        )
        if streamed:
            response.call_on_close(resources.pop_all().close)
        return response


def _log_enhanced_citations_debug(message, **details):
    """Write debug-gated enhanced citations diagnostics."""
    log_event(
        f"[ENHANCED_CITATIONS] {message}",
        extra=details or None,
        debug_only=True,
        category="EnhancedCitations",
    )


def _log_enhanced_citations_error(message, error, **details):
    """Write structured error diagnostics for enhanced citations failures."""
    error_details = dict(details)
    error_details["error"] = str(error)
    log_event(
        f"[ENHANCED_CITATIONS] {message}",
        extra=error_details,
        level=logging.ERROR,
        exceptionTraceback=True,
    )


def register_enhanced_citations_routes(bp):
    """Register enhanced citations routes"""

    @bp.after_request
    def enforce_screened_citation_response(response):
        try:
            assert_current_request_sources_available()
        except ScreeningError as error:
            response = jsonify({"error": error.public_message, "error_code": error.code})
            response.status_code = error.status_code
        except (PermissionError, LookupError):
            response = jsonify({"error": "Document not found or access denied."})
            response.status_code = 404
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        response.headers.pop("ETag", None)
        return response

    @bp.route("/api/enhanced_citations/document_metadata", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_document_metadata():
        """
        Return minimal document metadata for an exact historical or current doc_id.
        This lets the chat UI render enhanced citations even when the cited
        document revision is not part of the currently loaded workspace list.
        """
        doc_id = request.args.get("doc_id")
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            return jsonify({
                "id": raw_doc.get("id"),
                "document_id": raw_doc.get("id"),
                "file_name": raw_doc.get("file_name"),
                "version": raw_doc.get("version"),
                "is_current_version": raw_doc.get("is_current_version"),
                "enhanced_citations": bool(raw_doc.get("enhanced_citations", False)),
                # A map has no file to show, so the citation opens the live map instead.
                **({key: raw_doc.get(key) for key in ("document_kind", "artifact_type", "artifact_ref")}
                   if is_artifact_document(raw_doc) else {}),
            }), 200

        except Exception as e:
            debug_print(f"Error getting enhanced citation document metadata: {e}")
            log_route_exception('get_enhanced_citation_document_metadata', e)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500
    
    @bp.route("/api/enhanced_citations/image", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_image():
        """
        Serve image file content directly for enhanced citations
        """
        doc_id = request.args.get("doc_id")
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            # Get document metadata
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            
            # Check if it's an image file
            file_name = raw_doc['file_name']
            ext = file_name.lower().split('.')[-1] if '.' in file_name else ''
            
            if ext not in IMAGE_EXTENSIONS:
                return jsonify({"error": "File is not an image"}), 400

            # Serve the image content directly
            return serve_enhanced_citation_content(raw_doc)

        except ImageFormatError as exc:
            return jsonify({"error": exc.public_message, "error_code": exc.code}), exc.status_code
        except Exception as e:
            log_route_exception('get_enhanced_citation_image', e)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route("/api/enhanced_citations/video", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_video():
        """
        Serve video file content directly for enhanced citations
        """
        doc_id = request.args.get("doc_id")
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            # Get document metadata
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            
            # Check if it's a video file
            file_name = raw_doc['file_name']
            ext = file_name.lower().split('.')[-1] if '.' in file_name else ''
            
            if ext not in VIDEO_EXTENSIONS:
                return jsonify({"error": "File is not a video"}), 400

            # Serve the video content directly
            return serve_enhanced_citation_content(raw_doc, content_type='video/mp4')

        except Exception as e:
            log_route_exception('get_enhanced_citation_video', e)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route("/api/enhanced_citations/audio", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_audio():
        """
        Serve audio file content directly for enhanced citations
        """
        doc_id = request.args.get("doc_id")
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            # Get document metadata
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            
            # Check if it's an audio file
            file_name = raw_doc['file_name']
            ext = file_name.lower().split('.')[-1] if '.' in file_name else ''
            
            if ext not in AUDIO_EXTENSIONS:
                return jsonify({"error": "File is not an audio file"}), 400

            # Serve the audio content directly
            return serve_enhanced_citation_content(raw_doc, content_type='audio/mpeg')

        except Exception as e:
            log_route_exception('get_enhanced_citation_audio', e)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route("/api/enhanced_citations/pdf", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_pdf():
        """
        Serve PDF file content directly for enhanced citations with page extraction
        """
        doc_id = request.args.get("doc_id")
        page_number = request.args.get("page", default=1, type=int)
        show_all = request.args.get("show_all", "false").lower() in ['true', '1', 'yes']
        download = request.args.get("download", default=False, type=bool)
        
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        _log_enhanced_citations_debug(
            "PDF request received",
            doc_id=doc_id,
            page=page_number,
            show_all=show_all,
            download=download,
        )

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            # Get document metadata
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            
            # Check if it's a PDF file
            file_name = raw_doc['file_name']
            ext = file_name.lower().split('.')[-1] if '.' in file_name else ''
            
            if ext != 'pdf':
                return jsonify({"error": "File is not a PDF"}), 400

            # For download, serve the original PDF without page extraction
            if download:
                return serve_enhanced_citation_content(raw_doc, content_type='application/pdf', force_download=True)
            
            # Serve the PDF content directly with page extraction logic
            return serve_enhanced_citation_pdf_content(raw_doc, page_number, show_all)

        except Exception as e:
            _log_enhanced_citations_error(
                "PDF request failed",
                e,
                doc_id=doc_id,
                page=page_number,
                show_all=show_all,
                download=download,
            )
            log_route_exception('get_enhanced_citation_pdf', e)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route("/api/enhanced_citations/tabular", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_tabular():
        """
        Serve original tabular file (CSV, XLSX, etc.) from blob storage for download.
        Used for chat-uploaded tabular files stored in blob storage.
        """
        conversation_id = request.args.get("conversation_id")
        file_id = request.args.get("file_id")

        if not conversation_id or not file_id:
            return jsonify({"error": "conversation_id and file_id are required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            # Verify the current user owns the conversation
            try:
                conversation = cosmos_conversations_container.read_item(
                    item=conversation_id,
                    partition_key=conversation_id
                )
            except Exception:
                return jsonify({"error": "Conversation not found"}), 404

            if conversation.get('user_id') != user_id:
                return jsonify({"error": "Forbidden"}), 403

            # Look up the file message in Cosmos to get blob reference
            query_str = """
                SELECT * FROM c
                WHERE c.conversation_id = @conversation_id
                AND c.id = @file_id
            """
            items = list(cosmos_messages_container.query_items(
                query=query_str,
                parameters=[
                    {'name': '@conversation_id', 'value': conversation_id},
                    {'name': '@file_id', 'value': file_id}
                ],
                partition_key=conversation_id
            ))

            if not items:
                return jsonify({"error": "File not found"}), 404

            file_msg = items[0]
            file_content_source = file_msg.get('file_content_source', '')

            # Generated artifacts can be served here too, so the approval gate must be enforced
            # on this reader as well. The source conversation owner is not necessarily an
            # approver: a plain group User can create a group shared conversation while the
            # approvers are that group's Owner, Admin, and Document Manager roles.
            assert_generated_file_approval_allows_download(user_id, file_msg)
            if not (file_msg.get('metadata') or {}).get('is_generated_chat_artifact'):
                # An uploaded chat file is an input read. A generated file takes its access
                # from this conversation, so its sources are not rechecked.
                assert_evidence_available(file_msg, user_id)

            if file_content_source != 'blob':
                return jsonify({"error": "File is not stored in blob storage"}), 400

            blob_container = file_msg.get('blob_container', '')
            blob_path = file_msg.get('blob_path', '')
            filename = file_msg.get('filename', 'download')
            if is_conversation_memory_blob_path(blob_path):
                return jsonify({"error": "Use the authorized conversation evidence reader."}), 403

            if not blob_container or not blob_path:
                return jsonify({"error": "Blob reference is incomplete"}), 500

            blob_service_client = CLIENTS.get("storage_account_office_docs_client")
            if not blob_service_client:
                return jsonify({"error": "Storage not available"}), 500

            if file_msg.get("workspace_document_id"):
                active_document, content = read_available_document_bytes(
                    file_msg["workspace_document_id"], user_id=user_id, purpose="chat_file",
                )
                filename = active_document.get("file_name") or filename
            else:
                assert_blob_available(blob_container, blob_path, user_id=user_id)
                blob_client = blob_service_client.get_blob_client(container=blob_container, blob=blob_path)
                content = blob_client.download_blob().readall()
                assert_blob_available(blob_container, blob_path, user_id=user_id)

            # Determine content type
            content_type, _ = mimetypes.guess_type(filename)
            if not content_type:
                content_type = 'application/octet-stream'

            return Response(
                content,
                content_type=content_type,
                headers={
                    'Content-Length': str(len(content)),
                    'Content-Disposition': _build_content_disposition('attachment', filename),
                    'Cache-Control': 'private, max-age=300',
                }
            )

        except PermissionError as exc:
            debug_print(f"Forbidden serving tabular citation: {exc}")
            return jsonify({"error": "Forbidden"}), 403
        except Exception as e:
            debug_print(f"Error serving tabular citation: {e}")
            log_route_exception('get_enhanced_citation_tabular', e)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route("/api/enhanced_citations/tabular_workspace", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_tabular_workspace():
        """
        Serve tabular file (CSV, XLSX, etc.) from blob storage for workspace documents.
        Uses doc_id to look up the document across personal, group, and public workspaces.
        """
        doc_id = request.args.get("doc_id")
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            file_name = raw_doc.get('file_name', '')
            ext = file_name.lower().split('.')[-1] if '.' in file_name else ''

            if ext not in ('csv', 'xlsx', 'xls', 'xlsm'):
                return jsonify({"error": "File is not a tabular file"}), 400

            return serve_enhanced_citation_content(raw_doc, force_download=True)

        except Exception as e:
            debug_print(f"Error serving tabular workspace citation: {e}")
            log_route_exception('get_enhanced_citation_tabular_workspace', e)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route("/api/workspace_documents/download", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def download_workspace_document():
        """Serve an authorized workspace document blob as a direct download."""
        doc_id = request.args.get("doc_id")
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            return serve_enhanced_citation_content(raw_doc, force_download=True)
        except Exception as e:
            debug_print(f"Error serving workspace document download: {e}")
            log_route_exception('download_workspace_document', e)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

    @bp.route("/api/workspace_documents/image_preview", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def preview_workspace_document_image():
        """Serve an authorized workspace image as a browser-safe preview."""

        def preview_file_extension(mime_type):
            return {
                'image/png': 'png',
                'image/jpeg': 'jpg',
                'image/gif': 'gif',
                'image/webp': 'webp',
                'image/bmp': 'bmp',
                'image/heic': 'heic',
                'image/heif': 'heif',
            }.get(str(mime_type or '').split(';', 1)[0].strip().lower(), 'png')

        def build_workspace_image_preview_response(content, preview_variant, file_name):
            converted = to_browser_image(content, preview_variant)
            safe_name = secure_filename(str(file_name or 'image').replace('\\', '/').rsplit('/', 1)[-1]) or 'image'
            stem = secure_filename(safe_name.rsplit('.', 1)[0] if '.' in safe_name else safe_name) or 'image'
            output_name = f"{stem}.{preview_file_extension(converted['mime_type'])}"
            return Response(
                converted['bytes'],
                mimetype=converted['mime_type'],
                headers={
                    'Content-Length': str(len(converted['bytes'])),
                    'Content-Disposition': f'inline; filename="{output_name}"',
                    'Cache-Control': 'no-store, private',
                    'X-Content-Type-Options': 'nosniff',
                },
            )

        doc_id = str(request.args.get("doc_id") or "").strip()
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        scope = str(request.args.get("scope") or "personal").strip().lower()
        if scope not in {"personal", "group", "public"}:
            return jsonify({"error": "scope must be personal, group, or public"}), 400

        variant = str(request.args.get("variant") or "thumbnail").strip().lower()
        if variant not in PREVIEW_VARIANTS:
            return jsonify({
                "error": "The preview variant is not supported.",
                "error_code": "invalid_preview_variant",
            }), 400

        scope_id = str(request.args.get("scope_id") or "").strip()
        if scope in {"group", "public"} and not scope_id:
            return jsonify({"error": "scope_id is required for this scope"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        settings = get_settings()
        if scope == "personal" and not settings.get("enable_user_workspace", False):
            return jsonify({"error": "User workspaces are not enabled"}), 403
        if scope == "group" and not settings.get("enable_group_workspaces", False):
            return jsonify({"error": "Group workspaces are not enabled"}), 403
        if scope == "public" and not settings.get("enable_public_workspaces", False):
            return jsonify({"error": "Public workspaces are not enabled"}), 403

        try:
            read_kwargs = {"user_id": user_id, "purpose": "image_preview"}
            if scope == "group":
                read_kwargs["group_id"] = scope_id
            elif scope == "public":
                read_kwargs["public_workspace_id"] = scope_id
            else:
                # An unscoped read also searches group and public containers, bypassing their flags.
                read_kwargs["metadata_reader"] = personal_document_metadata_reader

            saved_image = None if scope == "public" else read_saved_image_file(
                doc_id, user_id, group_id=scope_id if scope == "group" else None,
            )
            active_document, content = saved_image or read_available_document_bytes(doc_id, **read_kwargs)
            if scope == "personal" and (
                active_document.get("group_id") or active_document.get("public_workspace_id")
            ):
                return jsonify({"error": "Document not found or access denied"}), 404
            if not is_image_file_name(active_document.get("file_name")):
                return jsonify({
                    "error": "This file is not an image.",
                    "error_code": "not_an_image",
                }), 415
            return build_workspace_image_preview_response(
                content,
                variant,
                active_document.get("file_name") or doc_id,
            )
        except ScreeningError as exc:
            return jsonify({"error": exc.public_message, "error_code": exc.code}), exc.status_code
        except ImageFormatError as exc:
            return jsonify({"error": exc.public_message, "error_code": exc.code}), exc.status_code
        except (PermissionError, LookupError, CosmosResourceNotFoundError):
            return jsonify({"error": "Document not found or access denied"}), 404
        except Exception as exc:
            log_event(
                "[CITATIONS] Failed to serve workspace image preview.",
                extra={"doc_id": doc_id, "scope": scope, "exception_type": type(exc).__name__},
                level=logging.ERROR,
            )
            return jsonify({"error": "Failed to retrieve image preview"}), 500

    @bp.route("/api/chat_artifacts/download", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def download_chat_artifact():
        """Serve an authorized generated chat artifact as a direct download."""
        conversation_id = request.args.get("conversation_id")
        message_id = request.args.get("message_id")
        if not conversation_id or not message_id:
            return jsonify({"error": "conversation_id and message_id are required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            return _serve_chat_artifact_download(user_id, conversation_id, message_id)
        except ScreeningError as exc:
            return jsonify({"error": exc.public_message, "error_code": exc.code}), exc.status_code
        except PermissionError:
            return jsonify({"error": "You no longer have access to this artifact."}), 403
        except (LookupError, ResourceNotFoundError):
            return jsonify({"error": "The artifact content is unavailable. Refresh the conversation and try again."}), 404
        except ValueError:
            return jsonify({"error": "Invalid artifact download request."}), 400
        except (AzureError, RuntimeError) as exc:
            log_event(
                "[ENHANCED_CITATIONS] Chat artifact storage is unavailable.",
                extra={"error_type": type(exc).__name__, "conversation_id": conversation_id, "message_id": message_id},
                level=logging.ERROR,
            )
            return jsonify({"error": "Artifact storage is temporarily unavailable. Please retry the download."}), 503
        except Exception as exc:
            log_event(
                "[ENHANCED_CITATIONS] Chat artifact download failed.",
                extra={"error_type": type(exc).__name__, "conversation_id": conversation_id, "message_id": message_id},
                level=logging.ERROR,
            )
            return jsonify({"error": "The artifact could not be downloaded. Please retry."}), 500

    @bp.route("/api/chat_artifacts/promote", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def promote_chat_artifact_to_workspace():
        """Promote a generated chat artifact into a workspace document."""
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify({"error": "Invalid publication request."}), 400
        conversation_id = str(payload.get("conversation_id") or "").strip()
        message_id = str(payload.get("message_id") or "").strip()

        if not conversation_id or not message_id:
            return jsonify({"error": "conversation_id and message_id are required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        current_user_info = get_current_user_info() or {}

        try:
            workspace_scope = _normalize_generated_artifact_target_scope(payload.get("workspace_scope"))
            message_item = _get_authorized_chat_artifact_message(user_id, conversation_id, message_id)

            if not payload.get("workspace_scope"):
                raise ValueError("Choose an explicit destination for this analysis artifact.")
            authorize_generated_artifact_source(
                user_id, message_item, for_publication=True, native_authorizer=authorize_analysis_artifact,
            )
            file_name = _resolve_generated_artifact_file_name(message_item)
            requester_display_name = (
                str(current_user_info.get("displayName") or "").strip()
                or str(current_user_info.get("email") or "").strip()
                or "A workspace member"
            )
            result = save_generated_file(
                user_id,
                conversation_id,
                message_id,
                {
                    "workspace_scope": workspace_scope,
                    "group_id": payload.get("group_id"),
                    "public_workspace_id": payload.get("public_workspace_id"),
                },
                request_id=payload.get("request_id") or "",
                requester_display_name=requester_display_name,
                file_name=file_name,
            )
            if result["publication"]["state"] in {"uncertain", "approval_failed"}:
                return jsonify(result), 409
            return jsonify(result), 202 if result["approval_required"] else 200
        except PermissionError as exc:
            return jsonify({"error": "Artifact publication is not permitted."}), 403
        except LookupError as exc:
            return jsonify({"error": "The artifact or destination is unavailable."}), 404
        except ValueError as exc:
            return jsonify({"error": "Choose an explicit, valid artifact publication destination."}), 400
        except Exception as e:
            log_event(
                "[SIMPLE_CHAT] Artifact publication failed",
                {"exception_type": type(e).__name__}, debug_only=True,
            )
            return jsonify({"error": "Publication could not be confirmed. Retry the same request."}), 500

    @bp.route("/api/chat_artifacts/saves", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def read_chat_artifact_workspace_saves():
        """Return how far each named file of a conversation got into a workspace, and where it would go."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Invalid request."}), 400
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401
        try:
            return jsonify(read_workspace_saves(
                user_id, payload.get("conversation_id"), payload.get("message_ids"),
            )), 200
        except PermissionError:
            return jsonify({"error": "You cannot open this conversation."}), 403
        except LookupError:
            return jsonify({"error": "Conversation not found."}), 404
        except ValueError:
            return jsonify({"error": "Name the conversation and up to 100 of its files."}), 400
        except Exception as exc:
            log_event(
                "[WORKSPACE_SAVES] The saved state of a conversation's files could not be read.",
                extra={"error_type": type(exc).__name__}, level=logging.ERROR,
            )
            return jsonify({"error": "The saved state could not be read. Try again."}), 500

    @bp.route("/api/chat_artifacts/saves/cancel", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def cancel_chat_artifact_workspace_save():
        """Withdraw the caller's own request to save a file, while it waits for approval."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Invalid request."}), 400
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401
        try:
            return jsonify(cancel_save_request(
                user_id, payload.get("conversation_id"), payload.get("message_id"),
            )), 200
        except PermissionError:
            return jsonify({"error": "You cannot cancel this request."}), 403
        except LookupError:
            return jsonify({"error": "This request is no longer waiting."}), 404
        except ValueError:
            return jsonify({"error": "This request changed. Refresh the conversation."}), 409
        except Exception as exc:
            log_event(
                "[WORKSPACE_SAVES] A waiting save could not be cancelled.",
                extra={"error_type": type(exc).__name__}, level=logging.ERROR,
            )
            return jsonify({"error": "The cancellation could not be confirmed. Try again."}), 500

    @bp.route("/api/enhanced_citations/tabular_preview", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_tabular_preview():
        """
        Return JSON preview of a tabular file for rendering as an HTML table.
        Reads the file into a pandas DataFrame and returns columns + rows as JSON.
        """
        doc_id = request.args.get("doc_id")
        sheet_name = request.args.get("sheet_name")
        sheet_index = request.args.get("sheet_index")
        table_id = request.args.get("table_id")
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        try:
            max_rows = _preview_integer(request.args.get("max_rows"), "max_rows", 200, 1, 500)
            start_row = _preview_integer(request.args.get("start_row"), "start_row", 0)
            header_row = _preview_integer(request.args.get("header_row"), "header_row", None, 0, 1048576)
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            file_name = raw_doc.get('file_name', '')
            ext = file_name.lower().rsplit('.', 1)[-1] if '.' in file_name else ''
            if ext not in ('csv', 'xlsx', 'xls', 'xlsm'):
                return jsonify({"error": "File is not a tabular file"}), 400

            # Download blob with size cap to protect memory
            settings = get_settings()
            max_blob_size = int(settings.get('tabular_preview_max_blob_size_mb', 200)) * 1024 * 1024
            blob_service_client = CLIENTS.get("storage_account_office_docs_client")
            if not blob_service_client:
                return jsonify({"error": "Blob storage client not available"}), 500
            container_name, blob_name = _resolve_document_blob_reference(raw_doc)
            blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)
            blob_props = blob_client.get_blob_properties()
            if blob_props.size > max_blob_size:
                return jsonify({"error": "File is too large to preview"}), 400
            raw_doc, data = read_available_document_bytes(raw_doc, user_id=user_id, purpose="preview")

            if ext == 'csv':
                # Keep the optional CSV decoder out of Excel-only preview requests.
                from functions_tabular_csv_query import read_tabular_csv
                frames, seen, selected = [], 0, 0
                columns = []
                with read_tabular_csv(
                    io.BytesIO(data), keep_default_na=False, dtype=str, chunksize=10000,
                ) as chunks:
                    for frame in chunks:
                        columns = frame.columns.tolist()
                        if seen + len(frame) > start_row:
                            window = frame.iloc[max(0, start_row - seen):]
                            window = window.head(max_rows + 1 - selected)
                            frames.append(window)
                            selected += len(window)
                        seen += len(frame)
                        if selected > max_rows:
                            break
                frame = pandas.concat(frames, ignore_index=True) if frames else pandas.DataFrame(columns=columns)
                has_more = len(frame) > max_rows
                frame = frame.head(max_rows)
                names, rows = _serialize_tabular_preview_table(frame)
                result = {
                    "selected_sheet": None, "sheet_names": [], "sheet_count": 0,
                    "tables": [], "table_count": 0, "total_rows": None if has_more else seen,
                    "total_columns": len(names), "columns": names, "rows": rows,
                    "row_numbers": list(range(start_row + 2, start_row + 2 + len(rows))),
                    "start_row": start_row, "has_more": has_more, "truncated": has_more,
                    "next_start_row": start_row + len(rows) if has_more else None,
                }
            else:
                result = build_excel_table_preview(
                    data, "." + ext, sheet_name=sheet_name, sheet_index=sheet_index,
                    table_id=table_id, start_row=start_row, max_rows=max_rows,
                    cell_range=request.args.get("cell_range"), header_row=header_row,
                )
                frame = pandas.DataFrame(result["rows"], columns=result["columns"])
                result["columns"], result["rows"] = _serialize_tabular_preview_table(frame)
            return jsonify({"filename": file_name, **result})

        except ScreeningError as error:
            return jsonify({"error": error.public_message, "error_code": error.code}), error.status_code
        except (ValueError, zipfile.BadZipFile, pandas.errors.EmptyDataError) as error:
            _log_enhanced_citations_error("Spreadsheet preview selection failed.", error, document_id=doc_id)
            return jsonify({"error": "The spreadsheet selection is invalid or unavailable. Choose a valid worksheet, table, and row window."}), 400
        except Exception as error:
            _log_enhanced_citations_error("Spreadsheet preview failed.", error, document_id=doc_id)
            return jsonify({"error": "Unable to load the spreadsheet preview."}), 500

    @bp.route("/api/enhanced_citations/visio", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_enhanced_citations")
    def get_enhanced_citation_visio_preview():
        """Return a PNG preview for a Visio page or download the original VSDX."""
        doc_id = request.args.get("doc_id")
        page_number = request.args.get("page", 1, type=int)
        force_download = str(request.args.get("download", "")).lower() == "true"

        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401

        if not page_number or page_number < 1:
            return jsonify({"error": "page must be a positive integer"}), 400

        try:
            doc_response, status_code = get_document(user_id, doc_id)
            if status_code != 200:
                return doc_response, status_code

            raw_doc = doc_response.get_json()
            file_name = raw_doc.get('file_name', '')
            ext = file_name.lower().rsplit('.', 1)[-1] if '.' in file_name else ''
            if ext not in VISIO_EXTENSIONS:
                return jsonify({"error": "File is not a Visio VSDX document"}), 400

            if force_download:
                return serve_enhanced_citation_content(raw_doc, force_download=True)

            settings = get_settings()
            max_blob_size = int(settings.get('visio_preview_max_blob_size_mb', get_max_file_size_mb(settings))) * 1024 * 1024
            max_edge_px = int(settings.get('visio_preview_max_edge_px', 3200))
            blob_service_client = CLIENTS.get("storage_account_office_docs_client")
            if not blob_service_client:
                return jsonify({"error": "Blob storage client not available"}), 500

            container_name, blob_name = _resolve_document_blob_reference(raw_doc)
            blob_client = blob_service_client.get_blob_client(container=container_name, blob=blob_name)
            blob_props = blob_client.get_blob_properties()
            if blob_props.size > max_blob_size:
                return jsonify({"error": "File is too large to preview"}), 400

            temp_path = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".vsdx", delete=False) as temp_file:
                    temp_path = temp_file.name
                    raw_doc, content = read_available_document_bytes(raw_doc, user_id=user_id, purpose="preview")
                    temp_file.write(content)

                png_bytes = render_vsdx_page_preview(
                    temp_path,
                    page_number=page_number,
                    max_edge_px=max_edge_px,
                )
            finally:
                if temp_path and os.path.exists(temp_path):
                    os.remove(temp_path)

            response = Response(png_bytes, mimetype="image/png")
            response.headers["Content-Disposition"] = f"inline; filename=visio-page-{page_number}.png"
            response.headers["Cache-Control"] = "private, max-age=300"
            return response

        except ValueError as value_error:
            return jsonify({"error": str(value_error)}), 400
        except FileNotFoundError as file_error:
            return jsonify({"error": str(file_error)}), 404
        except Exception as error:
            debug_print(f"Error generating Visio preview: {error}")
            log_route_exception('get_enhanced_citation_visio_preview', error)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500

def get_document(user_id, doc_id):
    """Resolve raw metadata internally, after ordinary object authorization."""
    settings = get_settings()
    scopes = []
    if settings.get("enable_user_workspace", False):
        scopes.append({})
    if settings.get("enable_group_workspaces", False):
        scopes.extend({"group_id": group["id"]} for group in get_user_groups(user_id) if group.get("id"))
    if settings.get("enable_public_workspaces", False):
        scopes.extend(
            {"public_workspace_id": workspace_id}
            for workspace_id in get_public_source_workspace_ids(user_id) or []
        )
    for scope in scopes:
        document = get_document_record(user_id, doc_id, **scope)
        if not document:
            continue
        try:
            document = assert_document_available(document, user_id=user_id, purpose="citation", **scope)
        except ScreeningError as error:
            return jsonify({"error": error.public_message, "error_code": error.code}), error.status_code
        except (PermissionError, LookupError):
            continue
        return jsonify(document), 200
    return jsonify({"error": "Document not found or access denied"}), 404


def determine_workspace_type_and_container(raw_doc):
    """
    Determine workspace type and appropriate container based on document metadata
    """
    if raw_doc.get('public_workspace_id'):
        return 'public', raw_doc.get('blob_container') or storage_account_public_documents_container_name
    elif raw_doc.get('group_id'):
        return 'group', raw_doc.get('blob_container') or storage_account_group_documents_container_name
    else:
        return 'personal', raw_doc.get('blob_container') or storage_account_user_documents_container_name

def get_blob_name(raw_doc, workspace_type):
    """
    Determine the correct blob name based on workspace type
    """
    if is_artifact_document(raw_doc):
        raise DocumentNotAFileError()
    _, blob_name = get_document_blob_storage_info(raw_doc)
    if blob_name:
        _log_enhanced_citations_debug(
            "Using stored blob path for citation content",
            doc_id=raw_doc.get('id'),
            workspace_type=workspace_type,
            blob_name=blob_name,
        )
        return blob_name

    if workspace_type == 'public':
        fallback_blob_name = f"{raw_doc['public_workspace_id']}/{raw_doc['file_name']}"
    elif workspace_type == 'group':
        fallback_blob_name = f"{raw_doc['group_id']}/{raw_doc['file_name']}"
    else:
        fallback_blob_name = f"{raw_doc['user_id']}/{raw_doc['file_name']}"

    _log_enhanced_citations_debug(
        "Using legacy blob path fallback for citation content",
        doc_id=raw_doc.get('id'),
        workspace_type=workspace_type,
        blob_name=fallback_blob_name,
    )
    return fallback_blob_name


def serve_enhanced_citation_content(raw_doc, content_type=None, force_download=False):
    """
    Server-side rendering: Serve enhanced citation file content directly
    Based on the logic from the existing view_pdf function but serves content directly
    """
    if force_download and is_raster_too_large_to_load(raw_doc):
        return build_document_download_response(raw_doc)

    # Get blob storage client
    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        raise Exception("Blob storage client not available")

    doc_id = raw_doc.get('id')
    file_name = raw_doc.get('file_name')
    workspace_type = None
    container_name = None
    blob_name = None

    try:
        raw_doc, container_name, blob_name = get_available_blob_reference(raw_doc, purpose="citation")
        workspace_type, _ = determine_workspace_type_and_container(raw_doc)
        blob_service_client.get_container_client(container_name)

        _log_enhanced_citations_debug(
            "Downloading citation content from blob storage",
            doc_id=doc_id,
            file_name=file_name,
            workspace_type=workspace_type,
            container_name=container_name,
            blob_name=blob_name,
            force_download=force_download,
        )

        # Download blob content directly. A download is the original file; anything else may be its preview.
        raw_doc, content = read_available_document_bytes(raw_doc, purpose="download" if force_download else "citation")
        
        # Determine content type if not provided
        if not content_type:
            file_ext = os.path.splitext(raw_doc['file_name'])[-1].lower()
            content_type, _ = mimetypes.guess_type(raw_doc['file_name'])
            if not content_type:
                # Fallback content types
                if file_ext in ['.jpg', '.jpeg']:
                    content_type = 'image/jpeg'
                elif file_ext == '.png':
                    content_type = 'image/png'
                elif file_ext == '.pdf':
                    content_type = 'application/pdf'
                elif file_ext == '.mp4':
                    content_type = 'video/mp4'
                elif file_ext == '.mp3':
                    content_type = 'audio/mpeg'
                else:
                    content_type = 'application/octet-stream'

        _log_enhanced_citations_debug(
            "Citation content downloaded successfully",
            doc_id=doc_id,
            file_name=file_name,
            workspace_type=workspace_type,
            container_name=container_name,
            blob_name=blob_name,
            content_type=content_type,
            content_length=len(content),
            force_download=force_download,
        )
        
        # Set content disposition based on force_download parameter
        disposition = 'attachment' if force_download else 'inline'
        
        # Create Response with the blob content
        response = Response(
            content,
            content_type=content_type,
            headers={
                'Content-Length': str(len(content)),
                'Cache-Control': 'no-store, private',
                'Content-Disposition': _build_content_disposition(disposition, raw_doc.get('file_name')),
                'Accept-Ranges': 'bytes'  # Support range requests for video/audio
            }
        )
        
        return response
        
    except ScreeningError:
        raise
    except Exception as e:
        _log_enhanced_citations_error(
            "Failed to serve citation content",
            e,
            doc_id=doc_id,
            file_name=file_name,
            workspace_type=workspace_type,
            container_name=container_name,
            blob_name=blob_name,
            force_download=force_download,
        )
        raise Exception(f"Failed to load content: {str(e)}") from e

def serve_enhanced_citation_pdf_content(raw_doc, page_number, show_all=False):
    """
    Serve PDF content with page extraction (±1 page logic from original view_pdf)
    Based on the logic from the existing view_pdf function but serves content directly
    
    Args:
        raw_doc: Document metadata
        page_number: Current page number
        show_all: If True, show all pages instead of just ±1 pages around current
    """
    _log_enhanced_citations_debug(
        "Preparing PDF citation content",
        doc_id=raw_doc.get('id'),
        file_name=raw_doc.get('file_name'),
        page=page_number,
        show_all=show_all,
    )
    
    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        raise Exception("Blob storage client not available")

    doc_id = raw_doc.get('id')
    file_name = raw_doc.get('file_name')
    workspace_type = None
    container_name = None
    blob_name = None

    try:
        raw_doc, container_name, blob_name = get_available_blob_reference(raw_doc, purpose="citation")
        workspace_type, _ = determine_workspace_type_and_container(raw_doc)
        blob_service_client.get_container_client(container_name)

        _log_enhanced_citations_debug(
            "Downloading PDF citation blob",
            doc_id=doc_id,
            file_name=file_name,
            workspace_type=workspace_type,
            container_name=container_name,
            blob_name=blob_name,
            page=page_number,
            show_all=show_all,
        )

        # Download blob content directly
        raw_doc, content = read_available_document_bytes(raw_doc, purpose="citation")
        
        # Create temporary file for PDF processing
        with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as temp_file:
            temp_file.write(content)
            temp_pdf_path = temp_file.name
        
        try:
            # Process PDF with page extraction logic (from original view_pdf)
            pdf_document = fitz.open(temp_pdf_path)
            total_pages = pdf_document.page_count
            current_idx = page_number - 1  # zero-based

            if current_idx < 0 or current_idx >= total_pages:
                _log_enhanced_citations_debug(
                    "Requested PDF page was out of range",
                    doc_id=doc_id,
                    file_name=file_name,
                    page=page_number,
                    total_pages=total_pages,
                )
                pdf_document.close()
                os.remove(temp_pdf_path)
                return jsonify({"error": "Requested page out of range"}), 400

            if show_all:
                # Show all pages
                start_idx = 0
                end_idx = total_pages - 1
                new_page_number = page_number  # Keep original page number
            else:
                # Default to just the current page
                start_idx = current_idx
                end_idx = current_idx

                # If a previous page exists, include it
                if current_idx > 0:
                    start_idx = current_idx - 1

                # If a next page exists, include it
                if current_idx < total_pages - 1:
                    end_idx = current_idx + 1

                # Determine new_page_number (within the sub-document)
                extracted_count = end_idx - start_idx + 1
                
                if extracted_count == 1:
                    # Only current page
                    new_page_number = 1
                elif extracted_count == 3:
                    # current page is in the middle
                    new_page_number = 2
                else:
                    # Exactly 2 pages
                    # If start_idx == current_idx, the user is on the first page
                    # If current_idx == end_idx, the user is on the second page
                    if start_idx == current_idx:
                        # e.g. pages = [current, next]
                        new_page_number = 1
                    else:
                        # e.g. pages = [previous, current]
                        new_page_number = 2

            # Create new PDF with only start_idx..end_idx
            extracted_pdf = fitz.open()
            extracted_pdf.insert_pdf(pdf_document, from_page=start_idx, to_page=end_idx)
            
            # Save extracted PDF to memory
            extracted_content = extracted_pdf.tobytes()
            extracted_pdf.close()
            pdf_document.close()

            _log_enhanced_citations_debug(
                "Built PDF citation sub-document",
                doc_id=doc_id,
                file_name=file_name,
                page=page_number,
                show_all=show_all,
                total_pages=total_pages,
                start_idx=start_idx,
                end_idx=end_idx,
                viewer_page=new_page_number,
                content_length=len(extracted_content),
            )

            # Return the extracted PDF
            headers = {
                'Content-Length': str(len(extracted_content)),
                'Cache-Control': 'no-store, private',
                'Content-Disposition': _build_content_disposition('inline', raw_doc.get('file_name')),
                'X-Sub-PDF-Page': str(new_page_number),  # Custom header with page info
                'Accept-Ranges': 'bytes'
            }
            
            # When show_all is True, allow iframe embedding
            if show_all:
                _log_enhanced_citations_debug(
                    "Setting CSP headers for iframe embedding",
                    doc_id=doc_id,
                    file_name=file_name,
                    show_all=show_all,
                )
                headers['Content-Security-Policy'] = (
                    "default-src 'self'; "
                    "frame-ancestors 'self'; "  # Allow embedding in same origin
                    "object-src 'none';"
                )
                headers['X-Frame-Options'] = 'SAMEORIGIN'  # Allow same-origin framing
            else:
                _log_enhanced_citations_debug(
                    "Skipping iframe embedding headers for sub-document response",
                    doc_id=doc_id,
                    file_name=file_name,
                    show_all=show_all,
                )
            
            response = Response(
                extracted_content,
                content_type='application/pdf',
                headers=headers
            )
            return response
            
        finally:
            # Clean up temporary file
            if os.path.exists(temp_pdf_path):
                os.remove(temp_pdf_path)
        
    except Exception as e:
        _log_enhanced_citations_error(
            "Failed to serve PDF citation content",
            e,
            doc_id=doc_id,
            file_name=file_name,
            workspace_type=workspace_type,
            container_name=container_name,
            blob_name=blob_name,
            page=page_number,
            show_all=show_all,
        )
        raise Exception(f"Failed to load PDF content: {str(e)}") from e
