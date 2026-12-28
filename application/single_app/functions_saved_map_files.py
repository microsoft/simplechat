# functions_saved_map_files.py
"""Read the features of a GeoJSON file an action saved in a conversation, so a map can draw them.

Version: 1.0.486
Implemented in: 1.0.486

An uploaded map file has its features kept in a store when it is uploaded. A saved file is small and has none, so
its store is made in memory when it is first read, and kept for the next few reads.

Two checks lead here. ``open_saved_file`` is for the person who draws the file or changes its colors: they must be
able to open the file in its conversation now. ``open_saved_file_on_map`` is for whoever can open the map it is
drawn on, whose access to the map was already checked. Both read the file's message each time, so a file that
was deleted, or that waits for approval, is given to nobody.

Only files an action's function saved are read (``functions_action_files``). No other generated file is a map.
"""

import json
import os
import tempfile
import threading
from collections import OrderedDict

from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import CLIENTS, cosmos_messages_container
from functions_generated_file_approvals import assert_generated_file_approval_allows_download
from functions_geojson import GeoJsonValidationError, validate_geojson
from functions_geospatial_operations import GeospatialInputError
from functions_geospatial_store import FeatureStore, build_feature_store
from functions_message_deletion import is_soft_deleted_message
from functions_published_files import PUBLISHED_FILE_CAPABILITY
from functions_temp_files import scratch_file_dir


SAVED_FILE_FORMAT = "geojson"
MAX_SAVED_FILE_BYTES = 16 * 1024 * 1024
_CACHED_FILES = 8
_CACHED_BYTES = 64 * 1024 * 1024


class _SavedStores:
    """The last few files read, by where they are and a digest of what they hold."""

    def __init__(self):
        self._lock, self._stores = threading.Lock(), OrderedDict()

    def get(self, key):
        with self._lock:
            held = self._stores.get(key)
            if held is None:
                return None
            self._stores.move_to_end(key)
            return held[0]

    def put(self, key, store, size):
        with self._lock:
            self._stores[key] = (store, size)
            self._stores.move_to_end(key)
            while len(self._stores) > 1 and (
                len(self._stores) > _CACHED_FILES or sum(item[1] for item in self._stores.values()) > _CACHED_BYTES
            ):
                self._stores.popitem(last=False)


_STORES = _SavedStores()


def _not_found():
    return GeospatialInputError(
        "No saved GeoJSON file with that file_id is available to you in this conversation.", error_type="not_found",
    )


def _is_map_file(message):
    metadata = message.get("metadata") or {}
    return (
        message.get("role") == "file"
        and not is_soft_deleted_message(message)
        and metadata.get("is_generated_chat_artifact") is True
        and metadata.get("generated_artifact_capability") == PUBLISHED_FILE_CAPABILITY
        and metadata.get("generated_artifact_output_format") == SAVED_FILE_FORMAT
        and message.get("file_content_source") == "blob"
        # A file linked to a workspace document is read through that document.
        and not message.get("workspace_document_id")
        and bool(message.get("blob_container") and message.get("blob_path"))
    )


def _read_store(message):
    container, path = message["blob_container"], message["blob_path"]
    key = (container, path, (message.get("metadata") or {}).get("generated_artifact_content_sha256"))
    store = _STORES.get(key)
    if store is not None:
        return store
    client = CLIENTS.get("storage_account_office_docs_client")
    if client is None:
        raise GeospatialInputError("File storage is not available just now.", error_type="features_unavailable")
    try:
        download = client.get_blob_client(container=container, blob=path).download_blob()
        if download.size > MAX_SAVED_FILE_BYTES:
            raise GeospatialInputError(
                f"The file is larger than {MAX_SAVED_FILE_BYTES // (1024 * 1024)} MB. Upload it to a workspace to draw it.",
                error_type="too_large",
            )
        content = download.readall()
    except ResourceNotFoundError as exc:
        raise _not_found() from exc
    try:
        data = json.loads(content)
        validate_geojson(data)
    except (GeoJsonValidationError, ValueError, RecursionError) as exc:
        raise GeospatialInputError("The file isn't valid GeoJSON, so it can't be drawn.") from exc
    with tempfile.TemporaryDirectory(dir=scratch_file_dir()) as directory:
        files = build_feature_store(data, directory)
        with open(files.features_path, "rb") as features, open(files.index_path, "rb") as index:
            lines, described = features.read(), index.read()
    store = FeatureStore(described, lambda offset, length: lines[offset:offset + length])
    _STORES.put(key, store, len(lines))
    return store


def _title(message):
    return os.path.splitext(str(message.get("filename") or ""))[0]


def open_saved_file(file_id, user_id, conversation_id):
    """The features of a saved file this person can open, as ``(store, title)``."""
    # The check brings the storage modules with it, so it loads when a saved file is drawn.
    from functions_chat_artifact_access import _get_authorized_chat_artifact_message

    try:
        message = _get_authorized_chat_artifact_message(user_id, conversation_id, file_id)
    except (LookupError, PermissionError, ValueError) as exc:
        raise _not_found() from exc
    if not _is_map_file(message):
        raise _not_found()
    return _read_store(message), _title(message)


def open_saved_file_on_map(file_id, conversation_id):
    """The same for a map the reader was already let into. Raises when the file is gone or not released."""
    try:
        message = cosmos_messages_container.read_item(item=file_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError as exc:
        raise _not_found() from exc
    if not _is_map_file(message):
        raise _not_found()
    assert_generated_file_approval_allows_download("", message)
    return _read_store(message), _title(message)
