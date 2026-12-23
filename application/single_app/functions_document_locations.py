# functions_document_locations.py
"""Where a workspace document is kept: its blob container and path, and its search index.

``functions_documents`` manages the whole document life cycle and reaches access checks,
notifications and workflows. The access checks and source readers below it only need to know where
a document is, so the location rules live here, below all of them.
"""

import hashlib

from werkzeug.utils import secure_filename

from functions_workspace_artifacts import is_artifact_document
from config import (
    CLIENTS,
    storage_account_group_documents_container_name,
    storage_account_public_documents_container_name,
    storage_account_user_documents_container_name,
)


ARCHIVED_REVISION_BLOB_PATH_MODE = "archived_revision"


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


def get_document_blob_storage_info(document_item, user_id=None, group_id=None, public_workspace_id=None, prefer_archived=False):
    if not document_item:
        return None, None
    if is_artifact_document(document_item):
        # A map has no source file. Without this, its title would name another document's blob.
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


def _get_search_client(group_id=None, public_workspace_id=None):
    if public_workspace_id is not None:
        return CLIENTS["search_client_public"]
    if group_id is not None:
        return CLIENTS["search_client_group"]
    return CLIENTS["search_client_user"]
