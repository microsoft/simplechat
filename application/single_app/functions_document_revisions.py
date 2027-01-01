# functions_document_revisions.py
"""Revision families of workspace documents: which version is current, and its search visibility.

``functions_documents`` manages the whole document life cycle and calls search, screening and
provenance. Search and source discovery only need to pick and repair the current version of each
document family, so those rules live here, below all of them.
"""

from contextlib import nullcontext

from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import (
    cosmos_data_management_jobs_container,
    cosmos_group_documents_container,
    cosmos_public_documents_container,
    cosmos_user_documents_container,
)
from content_screening.contracts import SCREENING_FIELD, ScreeningConflictError, screening_active
from document_chunk_counts import record_chunk_deletions, record_chunk_uploads
from document_metadata_identity import document_family_identity
from functions_appinsights import log_event
from functions_data_management_search_write_fence import hold_data_management_search_write_slot
from functions_document_access_index import (
    query_items_with_cosmos_diagnostics,
    sync_document_access_index_for_document_fail_open,
)
from functions_document_locations import ARCHIVED_REVISION_BLOB_PATH_MODE, _get_search_client
from functions_embedding_compatibility import prepare_embedding_search_documents
from functions_legal_hold import LegalHoldRefusal, assert_group_editable
from functions_group_document_projection_fence import (
    GroupDocumentProjectionConflict,
    assert_group_document_source_writable,
    hold_group_document_projection,
)


class DocumentMutationPropagationError(RuntimeError):
    """The source changed, but a required downstream projection needs repair."""

    def __init__(self, message, *, deleted_document_ids=(), search_writes_frozen=False):
        super().__init__(message)
        self.deleted_document_ids = list(deleted_document_ids)
        # True when the projection waits only on a Data Management migration's Search write freeze.
        self.search_writes_frozen = bool(search_writes_frozen)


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


ARCHIVED_SCOPE_PREFIX = "__archived__::"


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


def _upsert_document_and_sync_access_index(cosmos_container, document_item, operation, *, strict=False, conditional=False, keep_stored_tags=False):
    # ``conditional`` saves only over the copy the caller read, as ``strict`` does, but does not fail when
    # the access projection has to be repaired later.
    # ``keep_stored_tags`` is for a write that doesn't change the tags. When it is unguarded it takes them
    # from the stored copy, so it doesn't put back older tags over ones somebody just saved.
    guarded = strict or conditional
    try:
        current_document = cosmos_container.read_item(
            item=document_item["id"], partition_key=document_item["id"],
        )
    except CosmosResourceNotFoundError:
        current_document = None
    if (
        SCREENING_FIELD in document_item and not screening_active()
        and not (current_document and SCREENING_FIELD in current_document)
    ):
        # While screening is withheld a write never brings back a marker that the
        # release cleanup removed (a stale read written after the cleanup).
        document_item = {key: value for key, value in document_item.items() if key != SCREENING_FIELD}
    coordinated_group = bool(document_item.get("group_id")) and not document_item.get("public_workspace_id")
    if current_document and coordinated_group:
        assert_group_document_source_writable(current_document)
    if (guarded or coordinated_group) and current_document is None and document_item.get("_etag"):
        raise ScreeningConflictError()
    if current_document and (guarded or coordinated_group or SCREENING_FIELD in current_document):
        expected_etag = document_item.get("_etag")
        if ((guarded or coordinated_group) and not expected_etag) or expected_etag != current_document.get("_etag"):
            raise ScreeningConflictError()
        if document_item.get("version") != current_document.get("version"):
            raise ScreeningConflictError()
        if SCREENING_FIELD in current_document:
            document_item = {**document_item, SCREENING_FIELD: current_document[SCREENING_FIELD]}
        persisted_document = cosmos_container.replace_item(
            item=document_item["id"], body=document_item,
            etag=expected_etag, match_condition=MatchConditions.IfNotModified,
        )
    elif current_document is None and (guarded or coordinated_group or SCREENING_FIELD in document_item):
        persisted_document = cosmos_container.create_item(document_item)
    else:
        if current_document and keep_stored_tags:
            tag_fields = ("tags", "tag_sources")
            document_item = {key: value for key, value in document_item.items() if key not in tag_fields}
            document_item.update({key: current_document[key] for key in tag_fields if key in current_document})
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


def _family_can_be_repaired(family_documents, current_document, revision_family_id):
    """Whether a family that needs a repair may have it. An archived group's records stay as they are."""
    needs_repair = any(
        document_item.get("revision_family_id") != revision_family_id
        or document_item.get("is_current_version") != (document_item.get("id") == current_document.get("id"))
        or document_item.get("search_visibility_state") != (
            "active" if document_item.get("id") == current_document.get("id") else "archived"
        )
        for document_item in family_documents
    )
    if not needs_repair:
        return False
    try:
        assert_group_editable(current_document.get("group_id"))
    except LegalHoldRefusal:
        # Search goes on with the versions as they are, also when the group could not be read.
        return False
    return True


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
        if not _family_can_be_repaired(family_documents, current_document, revision_family_id):
            continue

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
