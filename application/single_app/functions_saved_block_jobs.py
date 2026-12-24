# functions_saved_block_jobs.py
"""Search summaries for saved charts, diagrams and images, and making a separate copy of one.

A change to an item marks its record as behind. Once the item has been quiet for a moment its one
search chunk is rebuilt from the current version, so a burst of edits costs one rebuild. Maps follow the
same rule in ``functions_map_artifact_jobs``. A kind the administrator left out of search has no chunk
(``functions_artifact_search``).
"""

import logging
import uuid
from datetime import timedelta

from functions_appinsights import log_event
from functions_artifact_content import annotate_revision, create_content, read_head, read_revision
from functions_artifact_search import (
    SEARCH_EXCLUDED_FIELD,
    SUMMARY_DUE_CONDITION,
    get_artifact_search_types,
)
from functions_documents import analyze_image_with_vision_model, delete_document_chunks, save_chunks
from functions_map_artifact_jobs import REFRESH_BATCH, REFRESH_RETRY_MINUTES, _duplicate_scope
from functions_map_artifacts import (
    documents_container,
    invalidate_record_cache,
    patch_map_record as patch_artifact_record,
    document_map_access as document_artifact_access,
    record_scope,
    save_new_map_record as save_new_artifact_record,
    time_text,
    utc_now,
)
from functions_message_block_revisions import ORIGIN_ORIGINAL
from functions_saved_block_text import block_summary, image_summary
from functions_saved_blocks import (
    BLOCK_ARTIFACT_TYPES,
    IMAGE_KIND,
    TITLE_MAX,
    build_block_record,
    is_block_record,
    is_pending_request,
    read_block_record,
)
from functions_saved_image_files import copy_version_files, describe_image
from functions_settings import get_settings
from functions_workspace_artifacts import ARTIFACT_DOCUMENT_KIND, ArtifactOperationError


def _described(record, revision):
    """An image's version with what the image model sees in it, asked for once and kept with the version."""
    settings = get_settings() or {}
    if "description" in revision or not settings.get("enable_multimodal_vision", False):
        return revision
    try:
        seen = describe_image(revision, lambda path: analyze_image_with_vision_model(
            path, record.get("user_id"), record["id"], settings,
        ))
    except Exception as error:
        log_event(
            "[SAVED_BLOCKS] A saved image could not be described. Search finds it by its prompt.",
            extra={"document_id": record["id"], "error_type": type(error).__name__}, level=logging.WARNING,
        )
        return revision
    if not seen:
        return revision
    annotate_revision(record["id"], revision["id"], seen)
    return {**revision, **seen}


def _summary(record, head, revision):
    if head["block_kind"] == IMAGE_KIND:
        return image_summary(record["title"], _described(record, revision))
    return block_summary(head["block_kind"], record["title"], revision["source"])


def refresh_block_record(record, *, searchable=True):
    """Rebuild one item's search chunk from its current version, or remove it when its kind is left out."""
    scope, document_id = record_scope(record), record["id"]
    head = read_head(document_id)
    revision = read_revision(document_id, head["current_revision_id"]) if head else None
    if revision is None:
        raise LookupError("The item has no current version.")
    group_id = record.get("group_id")
    if searchable:
        save_chunks(
            _summary(record, head, revision), 1, record["file_name"],
            record.get("user_id"), document_id, group_id=group_id,
        )
    else:
        delete_document_chunks(document_id, group_id=group_id)
    version = head["version"]
    # The chunk counts only once it is saved, so a failure before this line is tried again.
    if not patch_artifact_record(scope, document_id, {
        "artifact_version": version, "artifact_indexed_version": version, SEARCH_EXCLUDED_FIELD: not searchable,
    }, only_if=f"c.artifact_version <= {int(version)}"):
        if read_block_record(document_id) is None:
            # The item was deleted while its summary was being saved.
            delete_document_chunks(document_id, group_id=group_id)
            return
        patch_artifact_record(scope, document_id, {
            "artifact_indexed_version": version, SEARCH_EXCLUDED_FIELD: not searchable,
        })
    invalidate_record_cache(record)


def _due_records(searchable_types):
    records = []
    for kind in ("user", "group"):
        records.extend(documents_container(kind).query_items(
            query=(
                f"SELECT TOP {REFRESH_BATCH} * FROM c WHERE c.document_kind = @document_kind "
                "AND ARRAY_CONTAINS(@artifact_types, c.artifact_type) "
                f"AND {SUMMARY_DUE_CONDITION} "
                "AND (NOT IS_DEFINED(c.generated_artifact_promotion_status) "
                "OR c.generated_artifact_promotion_status = 'approved')"
            ),
            parameters=[
                {"name": "@document_kind", "value": ARTIFACT_DOCUMENT_KIND},
                {"name": "@artifact_types", "value": list(BLOCK_ARTIFACT_TYPES.values())},
                {"name": "@searchable_types", "value": searchable_types},
                {"name": "@now", "value": time_text(utc_now())},
            ],
            enable_cross_partition_query=True,
        ))
    return [record for record in records if is_block_record(record) and not is_pending_request(record)]


def refresh_due_block_records():
    """Rebuild the summaries of charts, diagrams and images that changed and have been quiet since, and follow the search setting."""
    summary = {"due": 0, "refreshed": 0, "failed": 0}
    searchable_types = get_artifact_search_types(get_settings())
    due = _due_records(searchable_types)
    summary["due"] = len(due)
    for record in due:
        try:
            refresh_block_record(record, searchable=record.get("artifact_type") in searchable_types)
            summary["refreshed"] += 1
        except Exception as error:
            summary["failed"] += 1
            log_event(
                "[SAVED_BLOCKS] An item's search summary could not be rebuilt. It is tried again later.",
                extra={"document_id": record["id"], "error_type": type(error).__name__}, level=logging.WARNING,
            )
            patch_artifact_record(record_scope(record), record["id"], {
                "artifact_refresh_after": time_text(utc_now() + timedelta(minutes=REFRESH_RETRY_MINUTES)),
            })
    return summary


def duplicate_block(user_id, document_id, workspace, *, display_name=""):
    """A separate item holding only the current version of one the person can view. Returns its record."""
    source = read_block_record(document_id, workspace)
    access = document_artifact_access(user_id, source, workspace) if source else None
    head = read_head(document_id) if access and not is_pending_request(source) else None
    revision = read_revision(document_id, head["current_revision_id"]) if head else None
    if revision is None:
        raise ArtifactOperationError("Document not found or access denied.", status_code=404, code="not_found")
    scope = _duplicate_scope(user_id, access)
    copy_id = str(uuid.uuid4())
    title = f"{source['title'][:TITLE_MAX - 7]} (copy)"
    first = {
        **{key: value for key, value in revision.items() if key != "made_in"},
        "id": str(uuid.uuid4()), "origin": ORIGIN_ORIGINAL, "author_id": user_id, "author_name": display_name,
        "note": "", "timestamp": utc_now().isoformat(), "made_in": {"view": "documents"},
    }
    if head["block_kind"] == IMAGE_KIND:
        # A copy has a file of its own, so neither image depends on the other.
        first = copy_version_files(scope, copy_id, [first])[0]
    new_head, _created = create_content(
        copy_id, artifact_type=source["artifact_type"], block_kind=head["block_kind"], revisions=[first],
        current_revision_id=first["id"],
    )
    record = build_block_record(
        copy_id, scope, artifact_type=source["artifact_type"], title=title, version=new_head["version"],
        user_id=user_id, derived_from={"document_id": source["id"], "artifact_version": head["version"]},
    )
    save_new_artifact_record(record)
    return record
