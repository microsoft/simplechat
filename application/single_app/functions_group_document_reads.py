# functions_group_document_reads.py
"""Index-first group discovery with current, scoped source metadata and access."""

from config import cosmos_group_documents_container
from content_screening.access import (
    GENERATED_ARTIFACT_REQUEST_FIELDS,
    HELD_PUBLIC_FIELDS,
    public_document_payload,
)
from functions_document_access_index import (
    DOCUMENT_ACCESS_SOURCE_BATCH_SIZE,
    document_matches_list_filters,
    query_document_access_index_ids,
)
from functions_document_queries import (
    DOCUMENT_PLACE_FILTERS,
    build_document_facets,
    filter_documents_by_place,
)
from functions_documents import (
    ALLOWED_DOCUMENT_SORT_FIELDS,
    _document_with_current_bookkeeping,
    build_workspace_tags_from_counts,
    sort_documents,
)
from functions_document_revisions import _document_revision_sort_key, select_current_documents
from functions_document_tag_filters import sanitize_tags_for_filter
from functions_document_status import is_document_processing_complete
from functions_group import (
    find_group_by_id,
)
from functions_group_document_access import (
    GroupDocumentReadError,
    _group_document_share_status,
    _validate_group_read_id,
    get_group_document_actions,
    group_document_family_records,
    is_current_group_document,
    require_group_document_read_context,
)
from functions_settings import get_settings
from functions_document_origin import ORIGIN_KIND_FIELD
from functions_document_provenance import remember_document_origin_summary
from functions_group_document_policy import group_document_approval_pending
from functions_group_document_policy import GROUP_DOCUMENT_MANAGER_ROLES
from functions_group_document_collaboration import (
    get_group_document_collaboration_actions,
)


def explicit_group_document_read_id(args, *, required=False):
    if "group_id" in args and "group_ids" in args:
        raise GroupDocumentReadError("Use group_id or group_ids, not both.", 400)
    if "group_id" not in args:
        if required:
            raise GroupDocumentReadError("group_id is required.", 400)
        return None
    values = args.getlist("group_id")
    if len(values) != 1:
        raise GroupDocumentReadError("Specify exactly one group_id.", 400)
    group_id = values[0]
    _validate_group_read_id(group_id)
    return group_id


def _query_group_document_records(group_id, *, document_ids=None, origin_filter=None):
    query = """
        SELECT * FROM c
        WHERE (c.group_id = @group_id
            OR ARRAY_CONTAINS(c.shared_group_ids, @group_id)
            OR EXISTS(SELECT VALUE s FROM s IN c.shared_group_ids WHERE STARTSWITH(s, @group_id_prefix)))
    """
    parameters = [
        {"name": "@group_id", "value": group_id},
        {"name": "@group_id_prefix", "value": f"{group_id},"},
    ]
    if document_ids is not None:
        if not document_ids:
            return []
        query += " AND ARRAY_CONTAINS(@document_ids, c.id)"
        parameters.append({"name": "@document_ids", "value": list(document_ids)})
    if origin_filter is not None:
        # Parameterized origin conditions narrow the same group-scoped query; they never widen it.
        origin_conditions, origin_parameters = origin_filter
        query += "".join(f" AND {condition}" for condition in origin_conditions)
        parameters.extend(origin_parameters)
    records = list(cosmos_group_documents_container.query_items(
        query=query, parameters=parameters, enable_cross_partition_query=True,
    ))
    if any(not isinstance(record, dict) or not record.get("id") or not record.get("group_id") for record in records):
        raise ValueError("Invalid group document metadata.")
    return [
        record for record in records
        if _group_document_share_status(record, group_id) is not None
        and (document_ids is None or record["id"] in document_ids)
    ]


def _load_group_document_catalog(group_id, *, origin_filter=None):
    result = query_document_access_index_ids("group", group_ids=[group_id])
    if not result.get("success"):
        return _query_group_document_records(group_id, origin_filter=origin_filter)
    identifiers = result["document_ids"]
    records = []
    for offset in range(0, len(identifiers), DOCUMENT_ACCESS_SOURCE_BATCH_SIZE):
        records.extend(_query_group_document_records(
            group_id, document_ids=identifiers[offset:offset + DOCUMENT_ACCESS_SOURCE_BATCH_SIZE],
            origin_filter=origin_filter,
        ))
    return records


def _project_group_document(
    document, group_id, source_groups, *, user_id, context=None, settings=None,
    query_timestamp=False, include_actions=False, current_revision=None,
):
    approval = _group_document_share_status(document, group_id)
    if approval is None:
        raise GroupDocumentReadError("Document not found or access denied.", 404)
    normalized = select_current_documents([dict(document)])[0]
    payload = public_document_payload(normalized)
    artifact_pending = group_document_approval_pending(document)
    if approval == "not_approved" or artifact_pending:
        payload = {
            key: value for key, value in payload.items()
            if key in HELD_PUBLIC_FIELDS or key == "content_screening"
            or (artifact_pending and key in GENERATED_ARTIFACT_REQUEST_FIELDS)
        }
        payload["status"] = "Awaiting generated artifact approval" if artifact_pending else "Awaiting group share approval"
        if artifact_pending:
            payload["generated_artifact_promotion_status"] = "pending_approval"
        payload["enhanced_citations"] = False
    owner_group_id = document["group_id"]
    payload["group_id"] = owner_group_id
    payload["owner_group_id"] = owner_group_id
    payload["shared_approval_status"] = approval
    owner_manager = approval == "owner" and context is not None and context[1] in GROUP_DOCUMENT_MANAGER_ROLES
    payload["shared_group_ids"] = (
        list(document.get("shared_group_ids") or []) if owner_manager else
            [f"{group_id},{approval}"] if approval in {"approved", "not_approved"} else []
    )
    payload.pop("owner_group_name", None)
    if approval != "owner":
        payload["shared_group_active_id"] = group_id
        if include_actions:
            if owner_group_id not in source_groups:
                source_groups[owner_group_id] = find_group_by_id(owner_group_id)
            payload["owner_group_name"] = str((source_groups[owner_group_id] or {}).get("name") or "Unknown Group").strip()
    else:
        payload.pop("shared_group_active_id", None)
        payload.pop("owner_group_name", None)
    if include_actions:
        payload["document_actions"] = get_group_document_actions(
            document, user_id, group_id, context=context, settings=settings,
            public_payload=payload, source_groups=source_groups,
            current_revision=current_revision,
        )
        payload["document_collaboration_actions"] = get_group_document_collaboration_actions(
            document, user_id, group_id, context=context, settings=settings,
            public_payload=payload, source_groups=source_groups, current_revision=current_revision,
        )
    # Retain a server-only sort/recent key while calculating queries. The final
    # response projection applies the screening allow-list again without it.
    if query_timestamp and "_ts" in document:
        payload["_ts"] = document["_ts"]
    if query_timestamp:
        payload["is_current_version"] = True
    return payload


def current_group_document_records(records):
    """The current revision of every document family in ``records``, as the document list shows them.

    Families are formed per owning group. ``select_current_documents`` chooses each
    family's current revision, and a revision marked ``is_current_version: false`` is
    never shown. The group document list and ``count_current_group_documents`` both
    use this, so the count always equals what the list shows.
    """
    by_owner = {}
    for record in records:
        by_owner.setdefault(record["group_id"], []).append(record)
    return [
        document
        for family_records in by_owner.values()
        for document in select_current_documents(family_records)
        if document.get("is_current_version") is not False
    ]


def count_current_group_documents(group_id):
    """The number of the group's own documents, counted as the group document list shows them.

    Superseded revisions are not counted, and neither are documents shared into the
    group, which belong to the group that shared them.
    """
    records = [record for record in _load_group_document_catalog(group_id) if record["group_id"] == group_id]
    return len(current_group_document_records(records))


def load_group_document_browser_documents(user_id, group_id, *, origin_filter=None):
    require_group_document_read_context(user_id, group_id)
    records = _load_group_document_catalog(group_id, origin_filter=origin_filter)
    context = require_group_document_read_context(user_id, group_id)
    current = current_group_document_records(records)
    group_names = {}
    documents = [
        _project_group_document(document, group_id, group_names, user_id=user_id, context=context, query_timestamp=True)
        for document in current
    ]
    require_group_document_read_context(user_id, group_id)
    return documents


def query_group_document_list(documents, group_id, args):
    page = max(1, args.get("page", default=1, type=int))
    page_size = args.get("page_size", default=10, type=int)
    if page_size < 1:
        page_size = 10
    sort_by = args.get("sort_by", "_ts")
    if sort_by not in ALLOWED_DOCUMENT_SORT_FIELDS:
        sort_by = "_ts"
    sort_order = args.get("sort_order", "desc").lower()
    if sort_order not in ("asc", "desc"):
        sort_order = "desc"
    place = args.get("place", "all").strip().lower()
    if place not in DOCUMENT_PLACE_FILTERS:
        place = "all"
    filters = {
        name: args.get(name) for name in ("search", "classification", "author", "keywords", "abstract")
    }
    filters.update({
        "tags": sanitize_tags_for_filter(args.get("tags")),
        "classification_none_matches_literal": False,
        "array_match_mode": "contains",
    })
    matching = [
        document for document in documents
        if document_matches_list_filters(document, filters)
    ]
    matching = filter_documents_by_place(matching, place, group_id, owner_field="group_id")
    matching.sort(key=lambda document: (document["group_id"], document["id"]))
    matching = sort_documents(matching, sort_by=sort_by, sort_order=sort_order)
    offset = (page - 1) * page_size
    return {
        "documents": matching[offset:offset + page_size],
        "page": page,
        "page_size": page_size,
        "total_count": len(matching),
        "needs_legacy_update_check": any(
            document["group_id"] == group_id and "percentage_complete" not in document
            for document in documents
        ),
    }


def get_group_document_facets(user_id, group_id):
    documents = load_group_document_browser_documents(user_id, group_id)
    return build_document_facets(documents, group_id, owner_field="group_id")


def get_group_document_read_tags(user_id, group_id):
    facets = get_group_document_facets(user_id, group_id)
    tags = build_workspace_tags_from_counts(facets["by_tag"], user_id, group_id=group_id)
    require_group_document_read_context(user_id, group_id)
    return sorted(tags, key=lambda tag: tag["name"])


def get_group_document_read_metadata(user_id, group_id, document_id, *, include_origin_summary=False):
    require_group_document_read_context(user_id, group_id)
    records = _query_group_document_records(group_id, document_ids=[document_id])
    if not records:
        raise GroupDocumentReadError("Document not found or access denied.", 404)
    payload = _project_group_document(records[0], group_id, {}, user_id=user_id)
    if is_document_processing_complete(payload.get("status")):
        bookkeeping = _document_with_current_bookkeeping(records[0])
        payload["num_chunks"] = bookkeeping.get("num_chunks")
        payload["status"] = bookkeeping.get("status")
    payload["is_current_version"] = is_current_group_document(records[0])
    # Held or pending documents project no origin_kind, so they never resolve a summary.
    if include_origin_summary and payload.get(ORIGIN_KIND_FIELD):
        remember_document_origin_summary(user_id, records[0])
    require_group_document_read_context(user_id, group_id)
    return payload


def get_group_document_read_versions(user_id, group_id, document_id):
    require_group_document_read_context(user_id, group_id)
    targets = _query_group_document_records(group_id, document_ids=[document_id])
    if not targets:
        raise GroupDocumentReadError("Document not found or access denied.", 404)
    target = targets[0]
    family = group_document_family_records(target)
    if not any(
        document.get("id") == document_id and _group_document_share_status(document, group_id) is not None
        for document in family
    ):
        raise GroupDocumentReadError("Document not found or access denied.", 404)
    current = select_current_documents(family)[0]
    current_id = current["id"] if current.get("is_current_version") is not False else None
    visible_current_id = current_id if _group_document_share_status(current, group_id) is not None else None
    family_id = target.get("revision_family_id") or visible_current_id or document_id
    group_names = {}
    versions = []
    for document in sorted(
        family, key=lambda item: (*_document_revision_sort_key(item), item["id"]), reverse=True,
    ):
        if _group_document_share_status(document, group_id) is None:
            continue
        payload = _project_group_document(document, group_id, group_names, user_id=user_id)
        payload["revision_family_id"] = family_id
        payload["is_current_version"] = document["id"] == current_id
        versions.append(payload)
    require_group_document_read_context(user_id, group_id)
    return {
        "document_id": document_id,
        "group_id": group_id,
        "revision_family_id": family_id,
        "versions": versions,
    }


def refresh_group_document_read_payloads(documents, user_id, group_id):
    """Batch-revalidate final responses in the recipient scope, never personal scope."""
    require_group_document_read_context(user_id, group_id)
    records = _query_group_document_records(
        group_id, document_ids=[document["id"] for document in documents],
    )
    context = require_group_document_read_context(user_id, group_id)
    settings = get_settings()
    by_id = {record["id"]: record for record in records}
    group_names = {}
    payloads = []
    for previous in documents:
        fresh = by_id.get(previous["id"])
        if fresh is None:
            raise GroupDocumentReadError("Document not found or access denied.", 404)
        version_changed = (
            fresh.get("version") is not None and previous.get("version") is not None
            and _document_revision_sort_key(fresh)[0] != _document_revision_sort_key(previous)[0]
        )
        if fresh["group_id"] != previous.get("group_id") or version_changed:
            raise GroupDocumentReadError("Document changed while reading. Refresh and try again.", 409)
        payload = _project_group_document(
            fresh, group_id, group_names, user_id=user_id, context=context,
            settings=settings, include_actions=True, current_revision=previous.get("is_current_version"),
        )
        for field in ("revision_family_id", "is_current_version"):
            if field in previous:
                payload[field] = False if field == "is_current_version" and fresh.get(field) is False else previous[field]
        payloads.append(payload)
    require_group_document_read_context(user_id, group_id)
    return payloads
