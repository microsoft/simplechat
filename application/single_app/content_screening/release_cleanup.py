# release_cleanup.py
"""One-time release of Content Screening data while screening is withheld from 1.0.

Content Screening does nothing while ``screening_active()`` is False. Holds made
before the release are released once, here, and screening's own data is emptied:

* Every personal, group and public document record that carries a screening
  marker loses it. The document, its file and its search chunks are kept. A held
  upload whose only copy of the file was in screening's private storage gets the
  file back in its workspace container. Access lists and metadata that a hold kept
  off the document's search chunks are projected to them again.
* The screening queue is emptied: pending content-review approvals and their
  notifications are deleted, and screening's own Cosmos container is emptied.
* Each screening scan's private artifacts are deleted. The private blob container
  itself is kept: the Excel native inventory stores its artifacts there too.

The cleanup runs under a deployment-wide lock, in batches, and is idempotent. It
records its completion in the app settings; after that nothing reads screening's
storage again, not even to check that it exists. It never deletes a document, a
file or a search chunk.

Importing this module never starts Flask, creates a container or connects to Azure.
"""

import hashlib
import logging
from datetime import datetime, timezone
from importlib import import_module
from urllib.parse import quote

from content_screening import contracts as screening_contracts
from content_screening.contracts import AVAILABLE_STATES, SCREENING_FIELD, hash_payload, subject_from_document


CLEANUP_COMPLETED_SETTING = "screening_release_cleanup_completed_at"
LOCK_NAME = "content_screening_release_cleanup"
LOCK_LEASE_SECONDS = 1800
BATCH_SIZE = 100
WRITE_ATTEMPTS = 3
DOCUMENT_SCOPES = ("personal", "group", "public")
REVIEW_REQUEST_TYPE = "content_screening_review"
RELEASED_SOURCE_PATH_MODE = "screening_released_source"
UNPROCESSED_STATUS = (
    "Error: this upload was held by Content Screening, which is not part of this release. "
    "Upload the file again to search it."
)
COMPLETE_STATUS = "Processing complete"
_SYSTEM_FIELDS = frozenset({"_rid", "_self", "_attachments", "_ts"})


def _timestamp():
    return datetime.now(timezone.utc).isoformat()


def _not_found(error):
    return getattr(error, "status_code", None) == 404 or type(error).__name__ in {
        "CosmosResourceNotFoundError", "ResourceNotFoundError",
    }


def _conflict(error):
    return getattr(error, "status_code", None) in {409, 412}


def _log(message, *, level=logging.INFO, **extra):
    from functions_appinsights import log_event

    log_event(f"[CONTENT_SCREENING_RELEASE] {message}", extra=extra, level=level)


def cleanup_due(settings):
    """True while screening is withheld and the settings record no completed cleanup."""
    return (
        not screening_contracts.screening_active()
        and isinstance(settings, dict) and not settings.get(CLEANUP_COMPLETED_SETTING)
    )


class ReleaseStores:
    """The storage the cleanup touches. Tests replace it with fakes.

    The default resolves application storage lazily. Screening's Cosmos container is
    opened by name, never created; a missing one has nothing to empty.
    """

    def __init__(self):
        self._config = import_module("config")
        self._helpers = import_module("functions_documents")

    def document_container(self, scope):
        return getattr(self._config, {
            "personal": "cosmos_user_documents_container",
            "group": "cosmos_group_documents_container",
            "public": "cosmos_public_documents_container",
        }[scope])

    def screening_container(self):
        return self._config.cosmos_database.get_container_client(
            self._config.cosmos_content_screening_container_name,
        )

    def approvals_container(self):
        return self._config.cosmos_approvals_container

    def _blob_service(self):
        return self._config.CLIENTS.get("storage_account_office_docs_client")

    def _private_storage(self):
        client = self._blob_service()
        if client is None:
            return None
        storage = import_module("content_screening.storage")
        return storage.ScreeningStorage(
            client=client,
            container_name=getattr(
                self._config, "storage_account_content_screening_container_name", storage.DEFAULT_CONTAINER_NAME,
            ),
        )

    def source_exists(self, document):
        container, path = self._helpers.get_document_blob_storage_info(
            document, prefer_archived=document.get("is_current_version") is False,
        )
        if not container or not path or container == self.private_container_name():
            return False
        if self._blob_service() is None:
            return False
        return bool(self._helpers._blob_exists(container, path))

    def private_container_name(self):
        return getattr(self._config, "storage_account_content_screening_container_name", "content-screening")

    def read_private_source(self, scan, subject):
        reference = (scan or {}).get("source_ref")
        storage = self._private_storage()
        if not reference or storage is None:
            return None
        try:
            return storage.read_bytes(reference, subject)
        except Exception as error:
            if _not_found(error):
                return None
            raise

    def write_released_source(self, document, content):
        """Put a held upload's original back in its workspace container; return the record fields."""
        werkzeug_utils = import_module("werkzeug.utils")
        container = self._helpers._get_blob_container_name(
            group_id=document.get("group_id"), public_workspace_id=document.get("public_workspace_id"),
        )
        scope_id = document.get("public_workspace_id") or document.get("group_id") or document.get("user_id")
        name = werkzeug_utils.secure_filename(str(document.get("file_name") or "")) or "document"
        path = "/".join((quote(str(scope_id), safe=""), quote(str(document["id"]), safe=""), "released", name))
        client = self._blob_service()
        container_client = self._helpers._ensure_blob_container_ready(client, container)
        blob = container_client.get_blob_client(path)
        metadata = {"document_id": str(document["id"])}
        try:
            blob.upload_blob(content, overwrite=False, metadata=metadata)
        except Exception as error:
            if not _conflict(error) and type(error).__name__ != "ResourceExistsError":
                raise
            existing = blob.download_blob().readall()
            if hashlib.sha256(existing).digest() != hashlib.sha256(content).digest():
                raise
        return {
            "blob_container": container, "blob_path": path, "blob_path_mode": RELEASED_SOURCE_PATH_MODE,
            "archived_blob_path": None, "source_file_available": True, "file_size": len(content),
        }

    def delete_scan_artifacts(self, subject, scan_id):
        """Delete only this scan's private artifacts; Excel inventories in the same container stay."""
        client = self._blob_service()
        if client is None or not subject or not scan_id:
            return 0
        storage = import_module("content_screening.storage")
        prefix = f"{storage.revision_prefix(subject)}{hash_payload(scan_id)}/"
        container = client.get_container_client(self.private_container_name())
        deleted = 0
        try:
            names = [blob.name for blob in container.list_blobs(name_starts_with=prefix)]
        except Exception as error:
            if _not_found(error):
                return 0
            raise
        for name in names:
            try:
                container.delete_blob(name, delete_snapshots="include")
                deleted += 1
            except Exception as error:
                if not _not_found(error):
                    raise
        return deleted

    def count_chunks(self, document):
        return self._helpers._indexed_chunk_count_for_document(document)

    def reproject_search_fields(self, document):
        """Project the access list and metadata a hold kept off the chunks."""
        helpers = self._helpers
        group_id = document.get("group_id")
        public_workspace_id = document.get("public_workspace_id")
        owner = document.get("user_id")
        if not public_workspace_id:
            helpers.reproject_document_search_acl(document, owner, group_id=group_id)
        helpers.project_fields_to_document_chunks(
            document["id"], helpers.build_document_search_metadata_fields(document), owner,
            group_id=group_id, public_workspace_id=public_workspace_id,
            document_version=document.get("version"),
        )

    def sync_access_index(self, document):
        import_module("functions_document_access_index").sync_document_access_index_for_document_fail_open(
            document, operation="content_screening_release",
        )

    def delete_review_notifications(self, approval_id):
        import_module("functions_notifications").delete_notifications_by_metadata(
            metadata_filters={"approval_id": approval_id},
        )


def _pages(container, query, parameters=None):
    """Yield the result pages of a cross-partition query, ``BATCH_SIZE`` records at a time."""
    iterator = container.query_items(
        query=query, parameters=parameters or [], enable_cross_partition_query=True,
        max_item_count=BATCH_SIZE,
    )
    by_page = getattr(iterator, "by_page", None)
    if callable(by_page):
        for page in by_page():
            yield list(page)
        return
    batch = []
    for item in iterator:
        batch.append(item)
        if len(batch) >= BATCH_SIZE:
            yield batch
            batch = []
    if batch:
        yield batch


def _read_scan(screening_container, scan_id):
    if screening_container is None or not isinstance(scan_id, str) or not scan_id:
        return None
    try:
        return screening_container.read_item(item=scan_id, partition_key=scan_id)
    except Exception as error:
        if _not_found(error):
            return None
        raise


def _drop_stale_excel_metadata(released, marker, restored_content=None):
    """Remove Excel accessibility metadata that does not describe the file being served.

    A sanitized release serves a clean copy while the record keeps the original's
    metadata, which can hold text the clean copy no longer has. Screening hid it by
    comparing hashes against the marker; once the marker is gone the record must not
    carry it.
    """
    metadata = released.get("accessibility_metadata")
    if not isinstance(metadata, dict) or metadata.get("format") not in {"xlsx", "xlsm", "xls"}:
        return False
    active = marker.get("active_blob")
    if restored_content is not None:
        served_hash = hashlib.sha256(restored_content).hexdigest()
    elif isinstance(active, dict):
        served_hash = active.get("content_hash")
    else:
        served_hash = released.get("blob_content_hash")
    inventory = metadata.get("inventory_storage")
    digest = inventory.get("source_sha256") if isinstance(inventory, dict) else None
    if digest and served_hash and digest == served_hash:
        return False
    released.pop("accessibility_metadata", None)
    released["native_inspection_status"] = "requires_active_source_inspection"
    return True


def _released_record(document, stores, screening_container):
    """Return the record without screening state, whether its chunks are searchable, and notes.

    A held upload's original is put back when it is readable. A file that cannot be
    read does not keep the hold: the record is released and the failure counted.
    """
    marker = document.get(SCREENING_FIELD)
    marker = marker if isinstance(marker, dict) else {}
    released = {
        key: value for key, value in document.items()
        if key != SCREENING_FIELD and key not in _SYSTEM_FIELDS and key != "_etag"
    }
    notes = []
    content = None
    if not stores.source_exists(released):
        try:
            scan = _read_scan(screening_container, marker.get("scan_id"))
            content = stores.read_private_source(scan, subject_from_document(document)) if scan else None
        except Exception as error:
            content = None
            notes.append("sources_unreadable")
            _log(
                "A held upload's original could not be read; the record is released without it.",
                level=logging.WARNING, error_type=type(error).__name__,
            )
        if content is not None:
            released.update(stores.write_released_source(released, content))
            notes.append("sources_restored")
        elif "sources_unreadable" not in notes:
            notes.append("sources_missing")
    if _drop_stale_excel_metadata(released, marker, content):
        notes.append("excel_metadata_cleared")
    chunk_count = stores.count_chunks(released)
    held = marker.get("state") not in AVAILABLE_STATES
    notes.append("held_released" if held else "cleared_released")
    if held:
        # Every status of a held record was written by screening; state what is true now.
        if chunk_count:
            released.update({"status": COMPLETE_STATUS, "percentage_complete": 100, "num_chunks": chunk_count})
        else:
            released.update({"status": UNPROCESSED_STATUS, "percentage_complete": 0})
            notes.append("unprocessed")
    return released, bool(chunk_count), notes


def _release_document(container, document, stores, screening_container, counts):
    match_conditions = import_module("azure.core").MatchConditions
    for _attempt in range(WRITE_ATTEMPTS):
        if SCREENING_FIELD not in document:
            return
        released, searchable, notes = _released_record(document, stores, screening_container)
        try:
            saved = container.replace_item(
                item=document["id"], body=released,
                etag=document.get("_etag"), match_condition=match_conditions.IfNotModified,
            )
        except Exception as error:
            if not _conflict(error):
                raise
            try:
                document = container.read_item(item=document["id"], partition_key=document["id"])
            except Exception as read_error:
                if _not_found(read_error):
                    return
                raise
            continue
        counts["documents_released"] += 1
        for note in notes:
            counts[note] += 1
        saved = saved if isinstance(saved, dict) else released
        stores.sync_access_index(saved)
        if searchable:
            try:
                stores.reproject_search_fields(saved)
                counts["search_reprojected"] += 1
            except Exception as error:
                counts["search_reprojection_failed"] += 1
                _log(
                    "A released document's search fields could not be projected.",
                    level=logging.WARNING, error_type=type(error).__name__,
                )
        return
    raise RuntimeError("A screening marker kept changing during the release cleanup.")


def release_documents(stores, screening_container, counts):
    for scope in DOCUMENT_SCOPES:
        container = stores.document_container(scope)
        if container is None:
            continue
        for page in _pages(container, "SELECT * FROM c WHERE IS_DEFINED(c.content_screening)"):
            for document in page:
                _release_document(container, document, stores, screening_container, counts)


def empty_screening_container(stores, screening_container, counts):
    if screening_container is None:
        return
    try:
        pages = list(_pages(
            screening_container, "SELECT c.id, c.partition_key, c.kind, c.subject FROM c",
        ))
    except Exception as error:
        if _not_found(error):
            return
        raise
    for page in pages:
        for record in page:
            if record.get("kind") == "scan" and isinstance(record.get("subject"), dict):
                counts["artifacts_deleted"] += stores.delete_scan_artifacts(record["subject"], record.get("id"))
            try:
                screening_container.delete_item(item=record["id"], partition_key=record.get("partition_key"))
            except Exception as error:
                if not _not_found(error):
                    raise
            counts["screening_records_deleted"] += 1


def remove_review_approvals(stores, counts):
    container = stores.approvals_container()
    if container is None:
        return
    for page in _pages(
        container, "SELECT * FROM c WHERE c.request_type = @request_type",
        [{"name": "@request_type", "value": REVIEW_REQUEST_TYPE}],
    ):
        for approval in page:
            stores.delete_review_notifications(approval["id"])
            try:
                container.delete_item(item=approval["id"], partition_key=approval.get("group_id"))
            except Exception as error:
                if not _not_found(error):
                    raise
            counts["review_approvals_deleted"] += 1


def run_release_cleanup(stores):
    """Release every hold and empty screening's data. Idempotent; never deletes documents."""
    counts = {
        "documents_released": 0, "held_released": 0, "cleared_released": 0,
        "sources_restored": 0, "sources_missing": 0, "sources_unreadable": 0, "unprocessed": 0,
        "excel_metadata_cleared": 0,
        "search_reprojected": 0, "search_reprojection_failed": 0,
        "review_approvals_deleted": 0, "artifacts_deleted": 0, "screening_records_deleted": 0,
    }
    screening_container = stores.screening_container()
    release_documents(stores, screening_container, counts)
    remove_review_approvals(stores, counts)
    empty_screening_container(stores, screening_container, counts)
    return counts


def run_release_cleanup_once(*, acquire_lock, release_lock, settings_reader=None, settings_writer=None, stores=None):
    """Run the cleanup if it is due and this worker holds the lock; return what happened."""
    if settings_reader is None:
        settings_reader = import_module("functions_settings").get_settings
    settings = settings_reader()
    if not cleanup_due(settings):
        return {"status": "not_due"}
    lock = acquire_lock(LOCK_NAME, LOCK_LEASE_SECONDS)
    if not lock:
        return {"status": "locked"}
    try:
        # Another worker may have finished while this one waited for the lock.
        settings = settings_reader()
        if not cleanup_due(settings):
            return {"status": "not_due"}
        counts = run_release_cleanup(stores or ReleaseStores())
        _log("Content Screening holds were released and its data was emptied.", **counts)
        completed_at = _timestamp()
        if settings_writer is None:
            settings_writer = import_module("functions_settings").update_settings
        if not settings_writer({CLEANUP_COMPLETED_SETTING: completed_at}):
            raise RuntimeError("The release cleanup could not record its completion.")
        return {"status": "complete", "completed_at": completed_at, "counts": counts}
    finally:
        release_lock(lock)
