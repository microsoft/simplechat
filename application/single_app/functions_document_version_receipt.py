# functions_document_version_receipt.py
"""The receipt of a document version: the SHA-256 of the bytes received, and who, when and how.

A receipt is written once, in the same write that creates the version. It says what arrived, so
it is never recalculated from stored bytes and no update path may change it.
"""

import hashlib
import os
import re

from functions_document_origin import ORIGIN_KIND_WORKFLOW


VERSION_RECEIPT_FIELD = "version_receipt"
VERSION_RECEIPT_SCHEMA = 1
VERSION_HASHES_SETTING = "enable_document_version_hashes"

ARRIVAL_UPLOAD = "upload"
ARRIVAL_FILE_SYNC = "file_sync"
ARRIVAL_CHAT = "chat"
ARRIVAL_GENERATED = "generated"
ARRIVAL_WORKFLOW = "workflow"
ARRIVALS = frozenset({
    ARRIVAL_UPLOAD, ARRIVAL_FILE_SYNC, ARRIVAL_CHAT, ARRIVAL_GENERATED, ARRIVAL_WORKFLOW,
})

_READ_BLOCK_BYTES = 1024 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class DocumentVersionReceiptError(ValueError):
    """Raised when a receipt value is malformed or an update tries to set one."""

    public_message = "A document version's receipt can't be changed."

    def __init__(self, message=None):
        super().__init__(message or self.public_message)


def version_hashes_enabled(settings):
    return (settings or {}).get(VERSION_HASHES_SETTING) is True


def hash_file(path):
    """Return ``(sha256, size in bytes)`` of a file, reading it one block at a time."""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as source:
        while block := source.read(_READ_BLOCK_BYTES):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def content_size(content):
    """Return the size of bytes or an open file, or None when it isn't known.

    A file is measured by seeking, never read, and is left at the position it had.
    """
    if isinstance(content, (bytes, bytearray, memoryview)):
        return memoryview(content).nbytes
    try:
        position = content.tell()
        try:
            return content.seek(0, os.SEEK_END)
        finally:
            content.seek(position)
    except (AttributeError, OSError, ValueError):
        return None


def resolve_arrival(arrival=None, origin=None):
    """Return how a version arrived. A file a workflow made is ``workflow``, whoever saved it."""
    if arrival is not None and arrival not in ARRIVALS:
        raise DocumentVersionReceiptError("The document arrival is not supported.")
    if isinstance(origin, dict) and origin.get("kind") == ORIGIN_KIND_WORKFLOW:
        return ARRIVAL_WORKFLOW
    return arrival or ARRIVAL_UPLOAD


def build_version_receipt(
    *, user_id, received_at, display_name=None, arrival=None, origin=None,
    source_file_path=None, source_sha256=None, source_size=None,
):
    """Build the receipt of a new version.

    ``source_sha256`` is a digest the server already calculated or checked for these exact bytes;
    with it the file is not read again. Without a digest or a file, the receipt still records who,
    when and how, and carries no ``sha256``.
    """
    if source_sha256 is not None:
        if not isinstance(source_sha256, str) or not _SHA256.match(source_sha256):
            raise DocumentVersionReceiptError("The document hash is invalid.")
    elif source_file_path and os.path.isfile(source_file_path):
        source_sha256, source_size = hash_file(source_file_path)
    receipt = {
        "schema": VERSION_RECEIPT_SCHEMA,
        "arrival": resolve_arrival(arrival, origin),
        "received_at": received_at,
        "received_by_user_id": user_id,
    }
    if isinstance(display_name, str) and display_name.strip():
        receipt["received_by_display_name"] = display_name.strip()
    if source_sha256 is not None:
        receipt["sha256"] = source_sha256
    if type(source_size) is int and source_size >= 0:
        receipt["size_bytes"] = source_size
    return receipt
