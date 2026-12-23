# functions_upload_sessions.py
"""Large GeoTIFF uploads: a file sent in blocks, through SimpleChat, into blob storage.

A session names one file for one workspace. Each block is its own small request, checked against the
SHA-256 the browser sent and staged as an uncommitted block of the file's own blob. The block's id is
its number and its digest, so storage's list of uncommitted blocks is the record of what arrived:
nothing is written to Cosmos DB for a block, sending one twice is harmless, and a client that lost its
connection asks which blocks are missing. Completing a session commits the blocks in order, checks that
the result is a georeferenced TIFF of the declared size, and only then creates the document.

The browser never holds a storage address or credential. The blob path is never shared with another
file or version, so discarding an unfinished upload can't touch a document. The file is processed from
storage with ranged reads and is never written to this server's disk.
"""

import base64
import hashlib
import logging
import math
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceExistsError, ResourceModifiedError, ResourceNotFoundError
from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceNotFoundError
from azure.storage.blob import BlobBlock
from flask import current_app

from blob_container_readiness import create_missing_blob_container
from config import CLIENTS, cosmos_upload_sessions_container
from content_screening.contracts import screening_active
from cosmos_document_utils import normalize_cosmos_document
from functions_activity_logging import log_document_upload
from functions_appinsights import log_event
from functions_blob_ranges import BlobRangeOpener
from functions_document_locations import _get_blob_container_name
from functions_documents import (
    attach_uploaded_source,
    create_document,
    get_document_metadata,
    process_stored_geotiff_background,
    update_document,
)
from functions_geotiff import TIFF_EXTENSIONS, read_geotiff
from functions_group_document_access import require_group_document_management_context
from functions_public_document_access import require_public_document_management_context
from functions_settings import get_large_upload_settings, get_settings, is_geotiff_processing_enabled
from public_errors import PublicValueError
from utils_cache import (
    invalidate_group_search_cache,
    invalidate_personal_search_cache,
    invalidate_public_workspace_search_cache,
)

BYTES_PER_MB = 1024 * 1024
WORKSPACE_TYPES = ("personal", "group", "public")
OPEN, COMPLETING, DONE, CANCELLED, FAILED, EXPIRED = "open", "completing", "done", "cancelled", "failed", "expired"

SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
_WORKSPACE_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")
_BLOCK_ID_PATTERN = re.compile(r"(\d{6})-([A-Za-z0-9_-]{43})")
_TIFF_SIGNATURES = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

MAX_FILE_NAME_CHARS = 255
MAX_BLOCKS = 50_000  # What one blob can hold.
MAX_SESSION_AGE = timedelta(days=7)  # Storage itself drops uncommitted blocks after a week.
FINISHED_SESSION_TTL_SECONDS = 30 * 24 * 3600
# A block refreshes the session's last activity at most this often.
ACTIVITY_INTERVAL = timedelta(minutes=5)
ACCESS_CACHE_SECONDS = 60
# Reading a header takes a few ranges. A file that needs more than this isn't a usable raster.
HEADER_TRANSFER_BYTES = 64 * BYTES_PER_MB


class UploadSessionError(Exception):
    """A refusal the person uploading can act on."""

    def __init__(self, message, code, status):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def _now():
    return datetime.now(timezone.utc)


def _stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _moment(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def short_session_id(session_id):
    """Enough of an id to follow one session in the logs, and not enough to use it."""
    return str(session_id or "")[:8]


# ---------------------------------------------------------------------------
# Who may upload where
# ---------------------------------------------------------------------------

_access_checks = {}
_access_lock = threading.Lock()


def _require_workspace(user_id, workspace_type, workspace_id, *, fresh):
    """Refuse a person who can't upload to the workspace now.

    ``fresh`` is False for a block, where an answer up to a minute old is used: one file is
    thousands of blocks. Starting and completing always ask again.
    """
    key = (user_id, workspace_type, workspace_id)
    if not fresh:
        with _access_lock:
            if _access_checks.get(key, 0) > time.monotonic():
                return
    if workspace_type == "personal":
        if not get_settings().get("enable_user_workspace", False):
            raise UploadSessionError("Personal workspaces are not enabled.", "workspace_unavailable", 403)
    elif workspace_type == "group":
        require_group_document_management_context(user_id, workspace_id, "upload")
    else:
        require_public_document_management_context(user_id, workspace_id, "upload")
    with _access_lock:
        now = time.monotonic()
        for stale in [item for item, until in _access_checks.items() if until <= now]:
            del _access_checks[stale]
        _access_checks[key] = now + ACCESS_CACHE_SECONDS


def _scope(session):
    """The workspace arguments the document functions take."""
    if session["workspace_type"] == "group":
        return {"group_id": session["workspace_id"]}
    if session["workspace_type"] == "public":
        return {"public_workspace_id": session["workspace_id"]}
    return {}


def _require_enabled(settings):
    limits = get_large_upload_settings(settings)
    if not limits["enabled"] or not is_geotiff_processing_enabled(settings):
        raise UploadSessionError("Large GeoTIFF uploads are not turned on.", "large_uploads_off", 404)
    if screening_active() and settings.get("enable_content_screening") is True:
        # Screening reads a whole file and can't take one this size. Nothing enters unscreened.
        raise UploadSessionError(
            "Large uploads are not available while content screening is on.", "content_screening_on", 409,
        )
    return limits


# ---------------------------------------------------------------------------
# Session records
# ---------------------------------------------------------------------------

def _read_session(user_id, session_id):
    """The person's own session. The partition is the person, so another's id finds nothing."""
    missing = UploadSessionError("This upload was not found. Start it again.", "session_not_found", 404)
    if not SESSION_ID_PATTERN.fullmatch(str(session_id or "")):
        raise missing
    try:
        session = normalize_cosmos_document(
            cosmos_upload_sessions_container.read_item(item=session_id, partition_key=user_id))
    except CosmosResourceNotFoundError:
        raise missing from None
    if session.get("user_id") != user_id:
        raise missing
    return session


def _save_session(session, **changes):
    """Write the session if nobody else has, and return it as stored."""
    updated = {**session, **changes}
    return normalize_cosmos_document(cosmos_upload_sessions_container.replace_item(
        item=session["id"], body=updated,
        etag=session["_etag"], match_condition=MatchConditions.IfNotModified,
    ))


def _expired(session, settings, now=None):
    now = now or _now()
    idle = timedelta(hours=get_large_upload_settings(settings)["idle_hours"])
    return now - _moment(session["updated_at"]) > idle or now - _moment(session["created_at"]) > MAX_SESSION_AGE


def _require_open(session, settings):
    if session["state"] == OPEN and not _expired(session, settings):
        return
    if session["state"] == COMPLETING:
        raise UploadSessionError("This upload is being finished.", "session_completing", 409)
    if session["state"] == DONE:
        raise UploadSessionError("This upload is already finished.", "session_done", 409)
    if session["state"] == FAILED:
        raise UploadSessionError(session.get("error") or "This upload failed. Start it again.", "session_failed", 410)
    raise UploadSessionError("This upload has expired or was cancelled. Start it again.", "session_expired", 410)


def _open_sessions(user_id):
    return [dict(item) for item in cosmos_upload_sessions_container.query_items(
        query="SELECT * FROM c WHERE c.user_id = @user_id AND c.state IN ('open', 'completing')",
        parameters=[{"name": "@user_id", "value": user_id}], partition_key=user_id,
    )]


def _public_session(session, received=None):
    """What the browser is told. The blob path and container stay on the server."""
    payload = {key: session.get(key) for key in (
        "id", "state", "workspace_type", "workspace_id", "file_name", "file_size", "last_modified",
        "block_size", "block_count", "created_at", "updated_at", "error",
    )}
    if session["state"] == DONE:
        payload["document_id"] = session["document_id"]
    if received is not None:
        payload["received_blocks"] = [{"index": index, "sha256": digest} for index, digest in sorted(received)]
    return payload


# ---------------------------------------------------------------------------
# Blocks in storage
# ---------------------------------------------------------------------------

def _blob_client(session):
    service = CLIENTS.get("storage_account_office_docs_client")
    if service is None:
        raise UploadSessionError(
            "File storage is not set up. Large uploads need Enhanced Citations.", "storage_unavailable", 503,
        )
    return service.get_blob_client(container=session["blob_container"], blob=session["blob_path"])


def _block_id(index, digest):
    return f"{index:06d}-{base64.urlsafe_b64encode(bytes.fromhex(digest)).decode().rstrip('=')}"


def _staged_blocks(session):
    """{(index, digest): size} for every block storage holds for the session."""
    try:
        _committed, staged = _blob_client(session).get_block_list("uncommitted")
    except ResourceNotFoundError:
        return {}
    blocks = {}
    for block in staged:
        match = _BLOCK_ID_PATTERN.fullmatch(str(block.id))
        if match:
            blocks[(int(match[1]), base64.urlsafe_b64decode(match[2] + "=").hex())] = block.size
    return blocks


def _block_length(session, index):
    return min(session["block_size"], session["file_size"] - index * session["block_size"])


def _discard_blob(session):
    """Remove what a session stored. Committing an empty list drops the blocks not yet committed."""
    blob = _blob_client(session)
    blob.commit_block_list([])
    blob.delete_blob()


# ---------------------------------------------------------------------------
# What the routes do
# ---------------------------------------------------------------------------

def _checked_request(payload, limits):
    if not isinstance(payload, dict):
        raise UploadSessionError("The request is not valid.", "invalid_request", 400)
    name = payload.get("file_name")
    if (
        not isinstance(name, str) or not name.strip() or len(name) > MAX_FILE_NAME_CHARS
        or any(character in "/\\" or ord(character) < 32 for character in name)
    ):
        raise UploadSessionError("A valid file name is required.", "invalid_file_name", 400)
    if name.rpartition(".")[2].lower() not in TIFF_EXTENSIONS:
        raise UploadSessionError("Only GeoTIFF files (.tif or .tiff) can be uploaded this way.", "file_type", 415)
    size = payload.get("file_size")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise UploadSessionError("The file size is required.", "invalid_request", 400)
    if size > limits["max_file_bytes"]:
        raise UploadSessionError(
            f'"{name}" is larger than the {limits["max_file_bytes"] // BYTES_PER_MB} MB allowed for a GeoTIFF.',
            "file_too_large", 413,
        )
    workspace_type = payload.get("workspace_type")
    workspace_id = payload.get("workspace_id") if workspace_type != "personal" else None
    if workspace_type not in WORKSPACE_TYPES or (
        workspace_type != "personal" and not _WORKSPACE_ID_PATTERN.fullmatch(str(workspace_id or ""))
    ):
        raise UploadSessionError("Choose a workspace for this file.", "invalid_request", 400)
    modified = payload.get("last_modified")
    if modified is not None and (isinstance(modified, bool) or not isinstance(modified, int)):
        raise UploadSessionError("The request is not valid.", "invalid_request", 400)
    return name, size, workspace_type, workspace_id, modified


def start_session(user_id, payload):
    """Start an upload, or return the unfinished one for the same file. Returns (session, is_new)."""
    settings = get_settings()
    limits = _require_enabled(settings)
    name, size, workspace_type, workspace_id, modified = _checked_request(payload, limits)
    _require_workspace(user_id, workspace_type, workspace_id, fresh=True)

    unfinished = [item for item in _open_sessions(user_id) if not _expired(item, settings)]
    for item in unfinished:
        if (item["workspace_type"], item["workspace_id"], item["file_name"]) != (workspace_type, workspace_id, name):
            continue
        if item["state"] == OPEN and (item["file_size"], item["last_modified"]) == (size, modified):
            return _public_session(item, _staged_blocks(item)), False
        raise UploadSessionError(
            f'Another upload of "{name}" is unfinished. Finish or cancel it first.', "session_exists", 409,
        )
    if len(unfinished) >= limits["max_sessions"]:
        raise UploadSessionError(
            f"You can have {limits['max_sessions']} large uploads at a time. Finish or cancel one first.",
            "too_many_sessions", 429,
        )
    if sum(item["file_size"] for item in unfinished) + size > limits["max_pending_bytes"]:
        raise UploadSessionError(
            f"Your unfinished uploads can hold {limits['max_pending_bytes'] // (1024 * BYTES_PER_MB)} GB in all. "
            "Finish or cancel one first.", "pending_limit", 429,
        )

    # Whole megabytes, and large enough that the file fits in one blob.
    block_size = max(limits["block_bytes"], math.ceil(size / MAX_BLOCKS / BYTES_PER_MB) * BYTES_PER_MB)
    document_id = str(uuid.uuid4())
    scope = {"group_id": workspace_id} if workspace_type == "group" else (
        {"public_workspace_id": workspace_id} if workspace_type == "public" else {})
    now = _stamp(_now())
    session = {
        "id": secrets.token_urlsafe(32), "user_id": user_id, "state": OPEN, "staged": True,
        "workspace_type": workspace_type, "workspace_id": workspace_id,
        "file_name": name, "file_size": size, "last_modified": modified,
        "block_size": block_size, "block_count": math.ceil(size / block_size),
        "document_id": document_id, "blob_container": _get_blob_container_name(**scope),
        "blob_path": f"{workspace_id or user_id}/geo-rasters/{document_id}/{name}",
        "created_at": now, "updated_at": now,
    }
    _blob_client(session)  # Refuse now, not at the first block, when there is nowhere to put it.
    create_missing_blob_container(
        CLIENTS["storage_account_office_docs_client"], session["blob_container"], log=log_event)
    cosmos_upload_sessions_container.create_item(session)
    log_event("[LARGE_UPLOAD] Session started", extra={
        "session": short_session_id(session["id"]), "workspace_type": workspace_type,
        "file_size": size, "block_count": session["block_count"],
    }, level=logging.INFO)
    return _public_session(session, {}), True


def expected_block_length(user_id, session_id, index):
    """The exact length of one block, checked before any of its bytes are read."""
    session = _read_session(user_id, session_id)
    settings = get_settings()
    _require_enabled(settings)
    _require_open(session, settings)
    if not 0 <= index < session["block_count"]:
        raise UploadSessionError("This block is not part of the file.", "invalid_block", 400)
    _require_workspace(user_id, session["workspace_type"], session["workspace_id"], fresh=False)
    return session, _block_length(session, index)


def store_block(session, index, content, declared_digest):
    """Check one block against the digest the browser made and stage it."""
    if not _DIGEST_PATTERN.fullmatch(str(declared_digest or "")):
        raise UploadSessionError("The block's SHA-256 is required.", "invalid_block", 400)
    if len(content) != _block_length(session, index):
        raise UploadSessionError("The block is not the expected length. Send it again.", "block_length", 400)
    digest = hashlib.sha256(content).hexdigest()
    if not secrets.compare_digest(digest, declared_digest):
        raise UploadSessionError("The block was damaged on the way. Send it again.", "block_digest", 422)
    if index == 0 and not content.startswith(_TIFF_SIGNATURES):
        _fail(session, "This file is not a TIFF.")
        raise UploadSessionError("This file is not a TIFF.", "not_a_geotiff", 415)
    _blob_client(session).stage_block(_block_id(index, digest), content, length=len(content))
    if _now() - _moment(session["updated_at"]) > ACTIVITY_INTERVAL:
        try:
            _save_session(session, updated_at=_stamp(_now()))
        except CosmosAccessConditionFailedError:
            pass  # Another block of the same file just did.
    return {"index": index, "sha256": digest}


def session_status(user_id, session_id):
    session = _read_session(user_id, session_id)
    if session["state"] == OPEN and _expired(session, get_settings()):
        return _public_session({**session, "state": EXPIRED})
    return _public_session(session, _staged_blocks(session) if session["state"] == OPEN else None)


def list_sessions(user_id):
    settings = get_settings()
    return [_public_session(item) for item in _open_sessions(user_id) if not _expired(item, settings)]


def cancel_session(user_id, session_id):
    session = _read_session(user_id, session_id)
    if session["state"] in (COMPLETING, DONE):
        _require_open(session, get_settings())
    if session["state"] == OPEN:
        session = _save_session(session, state=CANCELLED, updated_at=_stamp(_now()))
        _release(session)
    return _public_session(session)


def _release(session):
    """Discard a finished session's blocks and let the record age out. A failure is retried later."""
    try:
        _discard_blob(session)
        _save_session(session, staged=False, ttl=FINISHED_SESSION_TTL_SECONDS)
        return True
    except (AzureError, UploadSessionError) as error:
        log_event("[LARGE_UPLOAD] An unfinished upload could not be removed yet.", extra={
            "session": short_session_id(session["id"]), "error_type": type(error).__name__,
        }, level=logging.WARNING)
        return False


def _fail(session, message):
    try:
        session = _save_session(session, state=FAILED, error=message, updated_at=_stamp(_now()))
    except CosmosAccessConditionFailedError:
        return  # Someone else moved the session on.
    _release(session)


def _ordered_blocks(session, digests):
    """The blocks to commit, in order, each exactly as the browser says it sent it."""
    if (
        not isinstance(digests, list) or len(digests) != session["block_count"]
        or not all(isinstance(digest, str) and _DIGEST_PATTERN.fullmatch(digest) for digest in digests)
    ):
        raise UploadSessionError("The list of blocks is not valid.", "invalid_request", 400)
    staged = _staged_blocks(session)
    missing = [
        index for index, digest in enumerate(digests)
        if staged.get((index, digest)) != _block_length(session, index)
    ]
    if missing:
        error = UploadSessionError(f"{len(missing)} blocks have not arrived.", "blocks_missing", 409)
        error.details = {"missing_blocks": missing[:1000]}
        raise error
    return [BlobBlock(block_id=_block_id(index, digest)) for index, digest in enumerate(digests)]


def _read_committed(session):
    """The raster's facts, read from storage, or a refusal when the file isn't one."""
    source = BlobRangeOpener(_blob_client(session), max_transfer_bytes=HEADER_TRANSFER_BYTES)
    if source.size_bytes != session["file_size"]:
        raise PublicValueError("The stored file is not the size that was sent.")
    with source.reading():
        details = read_geotiff(session["file_name"], opener=source)
    if details is None:
        raise PublicValueError("This TIFF has no map coordinates that can be read, so it can't be uploaded this way.")
    return details


def complete_session(user_id, session_id, digests):
    """Turn the blocks into a document and queue it for processing."""
    settings = get_settings()
    session = _read_session(user_id, session_id)
    if session["state"] == DONE:
        return _public_session(session)  # The answer to the first request was lost on the way.
    _require_enabled(settings)
    _require_open(session, settings)
    _require_workspace(user_id, session["workspace_type"], session["workspace_id"], fresh=True)
    blocks = _ordered_blocks(session, digests)
    try:
        session = _save_session(session, state=COMPLETING, updated_at=_stamp(_now()))
    except CosmosAccessConditionFailedError:
        raise UploadSessionError("This upload changed. Try again.", "session_changed", 409) from None

    committed = False
    try:
        _blob_client(session).commit_block_list(
            blocks, metadata={"document_id": session["document_id"]},
            match_condition=MatchConditions.IfMissing,
        )
        committed = True
        details = _read_committed(session)
    except PublicValueError as error:
        _fail(session, str(error))
        raise UploadSessionError(str(error), "not_a_geotiff", 422) from error
    except (ResourceExistsError, ResourceModifiedError, AzureError, OSError) as error:
        log_event("[LARGE_UPLOAD] An upload could not be committed.", extra={
            "session": short_session_id(session["id"]), "committed": committed, "error_type": type(error).__name__,
        }, level=logging.ERROR, exceptionTraceback=True)
        if committed:
            _fail(session, "The stored file could not be read. Start the upload again.")
        else:
            _save_session(session, state=OPEN)  # The blocks are still there, so it can be tried again.
        raise UploadSessionError("The file could not be stored. Try again.", "storage_unavailable", 503) from error

    try:
        _create_document(session, details)
    except Exception as error:
        log_event("[LARGE_UPLOAD] The document could not be created.", extra={
            "session": short_session_id(session["id"]), "error_type": type(error).__name__,
        }, level=logging.ERROR, exceptionTraceback=True)
        message = "The document could not be created. Start the upload again."
        if get_document_metadata(session["document_id"], user_id, **_scope(session)):
            update_document(
                document_id=session["document_id"], user_id=user_id, status=f"Error: {message}",
                percentage_complete=0, **_scope(session),
            )
        _fail(session, message)
        raise UploadSessionError(message, "document_failed", 500) from error
    session = _save_session(session, state=DONE, staged=False, updated_at=_stamp(_now()), ttl=FINISHED_SESSION_TTL_SECONDS)
    log_event("[LARGE_UPLOAD] Session completed", extra={
        "session": short_session_id(session["id"]), "document_id": session["document_id"], "file_size": session["file_size"],
    }, level=logging.INFO)
    return _public_session(session)


def _create_document(session, details):
    scope, user_id, document_id = _scope(session), session["user_id"], session["document_id"]
    create_document(
        file_name=session["file_name"], user_id=user_id, document_id=document_id,
        num_file_chunks=0, status="Queued for processing", **scope,
    )
    attach_uploaded_source(document_id, user_id, session["blob_container"], session["blob_path"], **scope)
    try:
        current_app.extensions["executor"].submit_stored(
            f"large-upload:{document_id}", process_stored_geotiff_background,
            document_id=document_id, user_id=user_id, original_filename=session["file_name"],
            details=details, size_bytes=session["file_size"], **scope,
        )
    except Exception as error:
        # The file is stored and has a record; the record says what happened.
        log_event("[LARGE_UPLOAD] Processing could not be queued.", extra={
            "document_id": document_id, "error_type": type(error).__name__,
        }, level=logging.ERROR, exceptionTraceback=True)
        update_document(
            document_id=document_id, user_id=user_id, status="Error: Upload could not be queued.",
            percentage_complete=0, **scope,
        )
    try:
        log_document_upload(
            user_id=user_id, container_type=session["workspace_type"], document_id=document_id,
            file_size=session["file_size"], file_type=".tif",
        )
    except Exception as error:
        log_event("[LARGE_UPLOAD] The upload could not be added to the activity log.", extra={
            "document_id": document_id, "error_type": type(error).__name__,
        }, level=logging.WARNING)
    if session["workspace_type"] == "group":
        invalidate_group_search_cache(session["workspace_id"])
    elif session["workspace_type"] == "public":
        invalidate_public_workspace_search_cache(session["workspace_id"])
    else:
        invalidate_personal_search_cache(user_id)


# ---------------------------------------------------------------------------
# Clearing up
# ---------------------------------------------------------------------------

def clean_up_upload_sessions(settings=None, limit=100):
    """Discard the blocks of uploads that were abandoned, and retry any discard that failed."""
    settings = settings or get_settings()
    now = _now()
    idle_before = _stamp(now - timedelta(hours=get_large_upload_settings(settings)["idle_hours"]))
    waiting = [dict(item) for item in cosmos_upload_sessions_container.query_items(
        query=(
            "SELECT * FROM c WHERE c.staged = true AND (c.updated_at < @idle_before OR c.created_at < @old_before "
            "OR c.state IN ('cancelled', 'failed', 'expired')) OFFSET 0 LIMIT @limit"
        ),
        parameters=[
            {"name": "@idle_before", "value": idle_before},
            {"name": "@old_before", "value": _stamp(now - MAX_SESSION_AGE)},
            {"name": "@limit", "value": limit},
        ],
        enable_cross_partition_query=True,
    )]
    removed = 0
    for session in waiting:
        try:
            if session["state"] == COMPLETING and get_document_metadata(
                session["document_id"], session["user_id"], **_scope(session),
            ):
                # The server stopped after making the document. The file belongs to it now.
                _save_session(session, state=DONE, staged=False, ttl=FINISHED_SESSION_TTL_SECONDS)
                continue
            if session["state"] in (OPEN, COMPLETING):
                session = _save_session(session, state=EXPIRED)
        except CosmosAccessConditionFailedError:
            continue  # It is in use again.
        removed += _release(session)
    if waiting:
        log_event("[LARGE_UPLOAD] Unfinished uploads removed", extra={
            "found": len(waiting), "removed": removed,
        }, level=logging.INFO)
    return removed
