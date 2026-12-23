# functions_document_coordinate_system.py
"""Setting the coordinate system of an uploaded map file and reading the file again with it.

Each workspace keeps its own rule for who may process a document again: the owner of a personal
document, and the people who may change extraction in a group or public workspace. The rule is
checked when the choice is made and again before every write of the background job.
"""

import logging
import uuid

from functions_appinsights import log_event
from functions_coordinate_systems import (
    SET_COORDINATE_SYSTEM_OPERATION, coordinate_system_can_be_chosen, find_coordinate_system,
)
from functions_documents import (
    _download_document_source_to_temp_file,
    _process_document_upload_background_impl,
    delete_document_chunks,
    delete_map_features,
    get_document_metadata,
    update_document,
)
from functions_group_document_access import (
    get_group_document_actions, read_group_document_record, require_group_document_management_context,
)
from functions_public_document_access import (
    get_public_document_actions, read_public_document_record, require_public_document_management_context,
)
from public_errors import PublicLookupError, PublicValueError
from utils_cache import (
    invalidate_group_search_cache, invalidate_personal_search_cache, invalidate_public_workspace_search_cache,
)


SCOPE_PERSONAL = "personal"
SCOPE_GROUP = "group"
SCOPE_PUBLIC = "public"
UNAVAILABLE = "The coordinate system can't be set for this document now. Refresh and try again."


def _read_authorized(user_id, scope, scope_id, document_id):
    """The document, once the person may process it again in this workspace."""
    if scope == SCOPE_GROUP:
        require_group_document_management_context(user_id, scope_id, "reprocess")
        document = read_group_document_record(document_id)
        owned = document.get("group_id") == scope_id
    elif scope == SCOPE_PUBLIC:
        require_public_document_management_context(user_id, scope_id, "reprocess")
        document = read_public_document_record(document_id)
        owned = document.get("public_workspace_id") == scope_id
    else:
        document = get_document_metadata(document_id=document_id, user_id=user_id)
        owned = bool(document) and document.get("user_id") == user_id
    if not owned:
        raise PublicLookupError("Document not found or access denied.")
    return document


def _may_be_chosen(user_id, scope, scope_id, document):
    if scope == SCOPE_GROUP:
        return SET_COORDINATE_SYSTEM_OPERATION in get_group_document_actions(document, user_id, scope_id)
    if scope == SCOPE_PUBLIC:
        return SET_COORDINATE_SYSTEM_OPERATION in get_public_document_actions(document, user_id, scope_id)
    return coordinate_system_can_be_chosen(document)


def _scope_arguments(user_id, scope, scope_id, document_id):
    arguments = {"document_id": document_id, "user_id": user_id}
    if scope == SCOPE_GROUP:
        arguments["group_id"] = scope_id
    elif scope == SCOPE_PUBLIC:
        arguments["public_workspace_id"] = scope_id
    return arguments


def _invalidate_search(user_id, scope, scope_id):
    if scope == SCOPE_GROUP:
        invalidate_group_search_cache(scope_id)
    elif scope == SCOPE_PUBLIC:
        invalidate_public_workspace_search_cache(scope_id)
    else:
        invalidate_personal_search_cache(user_id)


def set_document_coordinate_system(user_id, scope, scope_id, document_id, code, executor):
    """Record the chosen system and queue the file to be read again with it."""
    system = find_coordinate_system(code)
    document = _read_authorized(user_id, scope, scope_id, document_id)
    if not _may_be_chosen(user_id, scope, scope_id, document):
        raise PublicValueError(UNAVAILABLE)
    # The etag makes a second choice made at the same moment fail instead of starting a second job.
    update_document(
        **_scope_arguments(user_id, scope, scope_id, document_id),
        geo_assigned_crs=system["code"], geo_crs_note="",
        status="Queued for processing", percentage_complete=0,
        strict=True, expected_etag=document.get("_etag"),
    )
    executor.submit_stored(
        f"{document_id}_coordinate_system_{uuid.uuid4().hex}", run_coordinate_system_job,
        user_id=user_id, scope=scope, scope_id=scope_id, document_id=document_id,
        code=system["code"], version=document.get("version"),
    )
    _invalidate_search(user_id, scope, scope_id)
    log_event(
        "[GEOSPATIAL_INGESTION] A person chose a coordinate system.",
        extra={"document_id": document_id, "scope": scope, "assigned_crs": system["code"]},
        level=logging.INFO,
    )
    return {"document_id": document_id, "coordinate_system": system, "status": "Queued for processing"}


def run_coordinate_system_job(*, user_id, scope, scope_id, document_id, code, version):
    """Read the stored file again. The upload path does the rest, including a new hold."""
    def guard():
        document = _read_authorized(user_id, scope, scope_id, document_id)
        if document.get("geo_assigned_crs") != code or str(document.get("version")) != str(version):
            raise PublicValueError(UNAVAILABLE)
        return document

    arguments = _scope_arguments(user_id, scope, scope_id, document_id)
    workspace = {key: value for key, value in arguments.items() if key in {"group_id", "public_workspace_id"}}
    try:
        document = guard()
        source_path = _download_document_source_to_temp_file(document, user_id=user_id, **workspace)
        delete_document_chunks(document_id, **workspace)
        delete_map_features(document, user_id, **workspace)
    except Exception as error:
        log_event(
            "[GEOSPATIAL_INGESTION] A map file could not be read again with the chosen coordinate system.",
            extra={"document_id": document_id, "scope": scope, "error_type": type(error).__name__},
            level=logging.ERROR,
        )
        # Still the person's to choose: a failed status leaves the choice open.
        update_document(
            **arguments, percentage_complete=0,
            status="Error: The stored file could not be read. Choose the coordinate system again, or upload the file again.",
        )
        return
    try:
        _process_document_upload_background_impl(
            temp_file_path=source_path, original_filename=document["file_name"], operation_guard=guard, **arguments,
        )
    finally:
        _invalidate_search(user_id, scope, scope_id)
