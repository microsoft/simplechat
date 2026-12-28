# functions_raster_layers.py
"""An uploaded GeoTIFF on a map: who may see it, the copy its tiles are cut from, and its layer.

A tile is cut when it is asked for. The original is used when it is already stored in blocks with
overviews, or is small. Otherwise a copy that is gets written beside it, in this process and one at a
time: after the upload while imagery layers are on, and else the first time someone puts the file on a
map. The document says where that stands in ``raster_map_status``:

``building``     a copy is being written.
``ready``        tiles can be cut from ``raster_map_blob_path``, or from the original when that is empty.
``unavailable``  the file can't be drawn, for the reason in ``raster_map_reason``.
``failed``       the last try stopped. The next person to ask starts another.

Access is the reader's own access to the document. It is checked again for tiles at most a minute after
the last time, so a shared map never shows a file to someone who can't open it.
"""

import logging
import math
import os
import shutil
import tempfile
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from azure.core.exceptions import AzureError
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import current_app, has_app_context

from config import CLIENTS
from content_screening.access import assert_blob_available
from content_screening.contracts import ScreeningError
from functions_appinsights import log_event
from functions_blob_ranges import BlobRangeBudgetError, BlobRangeOpener
from functions_document_locations import get_document_blob_storage_info
from functions_documents import get_document_metadata, update_document
from functions_geotiff import GEOTIFF_SOURCE_FORMAT, GeoTiffError
from functions_map_layer_tokens import LayerTileError
from functions_raster_tiles import (
    NATURAL,
    RasterioError,
    area_statistics,
    check_view,
    map_layout,
    ramp_legend,
    render_tile,
    value_scale,
    values_at,
    widened,
    write_map_copy,
)
from functions_search_service import resolve_document_context
from functions_settings import get_map_copy_limit_bytes, get_settings
from map_layer_contract import (
    DOCUMENT_SCOPES,
    LAYER_TITLE_MAX,
    MAX_LAYER_ZOOM,
    SOURCE_UPLOADED_RASTER,
    LayerContractError,
    normalize_layer,
)
from planetary_computer_settings import is_map_raster_layers_enabled
from public_errors import PublicValueError

MAP_COPY_FILE_NAME = "map.tif"
BUILDING, READY, UNAVAILABLE, FAILED = "building", "ready", "unavailable", "failed"
REFERENCE_FIELDS = ("document_id", "render", "bands", "title")

# A copy that has been building for longer was cut off by a restart.
BUILD_TIMEOUT = timedelta(hours=3)
MIN_LAYER_MAX_ZOOM = 8
METRES_PER_DEGREE = 111_320
METRES_PER_PIXEL_AT_ZOOM_0 = 156543.03

ACCESS_SECONDS = 60
ACCESS_ENTRIES = 500
OPEN_SECONDS = 600
OPEN_RASTERS = 8
TILE_CACHED_RANGES = 12
READ_TRANSFER_BYTES = 512 * 1024 * 1024
_COPY_STORAGE_OPTIONS = {"max_concurrency": 2, "overwrite": True}

# One copy at a time: each uses temporary disk and a processor for minutes.
_COPIES = ThreadPoolExecutor(max_workers=1, thread_name_prefix="raster-map-copy")
_READ_SLOTS = threading.BoundedSemaphore(2)
_READ_SLOT_SECONDS = 20


class RasterLayerError(PublicValueError):
    """An uploaded raster that can't be used as asked. The message is written for the person asking."""

    def __init__(self, message, error_type="raster_unavailable"):
        super().__init__(message)
        self.error_type = error_type


class _Recent:
    """The last few values by key, each kept for a set time."""

    def __init__(self, seconds, entries, clock=time.monotonic):
        self._seconds, self._most, self._clock = seconds, entries, clock
        self._lock, self._entries = threading.Lock(), OrderedDict()

    def get(self, key, load):
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] > self._clock():
                self._entries.move_to_end(key)
                return entry[1]
        value = load()
        with self._lock:
            self._entries[key] = (self._clock() + self._seconds, value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._most:
                self._entries.popitem(last=False)
        return value

    def drop(self, key):
        with self._lock:
            self._entries.pop(key, None)

    def clear(self):
        with self._lock:
            self._entries.clear()


_DOCUMENTS = _Recent(ACCESS_SECONDS, ACCESS_ENTRIES)
_OPEN = _Recent(OPEN_SECONDS, OPEN_RASTERS)


# --- The document behind a layer -------------------------------------------------------------------


def _readable_document(document_id, user_id, scope="all"):
    """``(document, scope)`` when this person may read it now, or None."""
    context = resolve_document_context(document_id, user_id, doc_scope=scope, include_content=False)
    document = (context or {}).get("document")
    if not document or context.get("scope") not in DOCUMENT_SCOPES:
        return None
    return document, context["scope"]


def _raster_document(document_id, user_id):
    checked = str(document_id or "").strip()
    if not checked:
        raise RasterLayerError("Give the document_id of an uploaded GeoTIFF.", "invalid_input")
    found = _readable_document(checked, user_id)
    if found is None:
        raise RasterLayerError("No document with that id is available to you.", "not_found")
    document, scope = found
    if document.get("geo_source_format") != GEOTIFF_SOURCE_FORMAT:
        raise RasterLayerError(f"{document.get('file_name') or 'This document'} is not a GeoTIFF.")
    return document, scope


def _original_blob(document):
    """The container and path of the original, as the content screening rules allow it to be read."""
    container, path = get_document_blob_storage_info(
        document, prefer_archived=document.get("is_current_version") is False,
    )
    if not path or CLIENTS.get("storage_account_office_docs_client") is None or not document.get("enhanced_citations", True):
        raise RasterLayerError("The file was not kept. SimpleChat keeps files only while Enhanced Citations is turned on.")
    return container, path


def _available_blob(document, user_id):
    """Where the original is, once content screening has allowed this person to have it."""
    container, path = _original_blob(document)
    try:
        assert_blob_available(container, path, user_id)
    except ScreeningError as error:
        raise RasterLayerError("This file is not available until its review is finished.") from error
    return container, path


def _blob(container, path):
    client = CLIENTS.get("storage_account_office_docs_client")
    if client is None:
        raise RasterLayerError("File storage is not available just now.")
    return client.get_blob_client(container=container, blob=path)


def _scope_ids(document):
    if document.get("public_workspace_id"):
        return {"public_workspace_id": document["public_workspace_id"]}
    return {"group_id": document["group_id"]} if document.get("group_id") else {}


# --- The copy tiles are cut from -------------------------------------------------------------------


def _record(document, **fields):
    update_document(document_id=document["id"], user_id=document["user_id"], **_scope_ids(document), **fields)


def _building_now(document):
    try:
        started = datetime.fromisoformat(document["raster_map_started_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return datetime.now(timezone.utc) - started < BUILD_TIMEOUT


def _unavailable_reason(document):
    bounds = document.get("geo_bbox")
    if not bounds:
        return "Its position on the earth can't be worked out from the file."
    if bounds[0] >= bounds[2]:
        return "It crosses the 180° line, which can't be drawn on a map yet."
    return None


def _size_text(size):
    return f"{size / 1024 ** 3:.1f} GB" if size >= 1024 ** 3 else f"{size / 1024 ** 2:.0f} MB"


def prepare_map_raster(document, settings=None):
    """Where a raster stands for drawing on a map, starting what is needed. Returns its status and reason.

    The file is opened only the first time, to see how it is stored.
    """
    status, reason = document.get("raster_map_status"), document.get("raster_map_reason") or ""
    if status in (READY, UNAVAILABLE) or (status == BUILDING and _building_now(document)):
        return status, reason
    settings = settings or get_settings()
    container, path = _original_blob(document)
    layout, reason = None, _unavailable_reason(document)
    if reason is None:
        try:
            with BlobRangeOpener(_blob(container, path)).reading() as opener:
                layout = map_layout(document["file_name"], opener)
        except GeoTiffError as error:
            reason = str(error)
        except (RasterioError, AzureError, OSError) as error:
            log_event("[RASTER_LAYERS] A stored raster could not be opened.", extra={
                "document_id": document["id"], "error_type": type(error).__name__,
            }, level=logging.WARNING)
            raise RasterLayerError("The stored file can't be read just now. Try again shortly.") from error
    if layout is not None:
        limit = get_map_copy_limit_bytes(settings)
        if layout.drawable:
            _record(document, raster_map_status=READY)
            return READY, ""
        if layout.raw_bytes > limit:
            reason = (
                f"It is {_size_text(layout.raw_bytes)} unpacked, more than the {_size_text(limit)} prepared for maps here. "
                "Save it as a cloud-optimized GeoTIFF and upload that: it needs no preparation at any size."
            )
    if reason is not None:
        _record(document, raster_map_status=UNAVAILABLE, raster_map_reason=reason)
        return UNAVAILABLE, reason
    _record(document, raster_map_status=BUILDING, raster_map_started_at=datetime.now(timezone.utc).isoformat())
    app = current_app._get_current_object() if has_app_context() else None
    _COPIES.submit(_build_map_copy, app, dict(document), container, path, layout.raw_bytes)
    return BUILDING, ""


def _build_map_copy(app, document, container, path, raw_bytes):
    if app is not None:
        with app.app_context():
            _build_map_copy(None, document, container, path, raw_bytes)
        return
    started, reason, stored = time.monotonic(), None, None
    try:
        with tempfile.TemporaryDirectory(prefix="sc_raster_map_") as directory:
            if shutil.disk_usage(directory).free < raw_bytes * 1.5:
                raise OSError("There is not enough temporary disk for the copy.")
            target = os.path.join(directory, MAP_COPY_FILE_NAME)
            with BlobRangeOpener(_blob(container, path)).reading() as opener:
                write_map_copy(document["file_name"], target, opener)
            workspace = document.get("public_workspace_id") or document.get("group_id") or document["user_id"]
            stored = f"{workspace}/geo-rasters/{document['id']}/{MAP_COPY_FILE_NAME}"
            size = os.path.getsize(target)
            with open(target, "rb") as handle:
                _blob(container, stored).upload_blob(handle, metadata={"document_id": str(document["id"])}, **_COPY_STORAGE_OPTIONS)
        _record(document, raster_map_status=READY, raster_map_blob_path=stored, raster_map_size=size)
        log_event("[RASTER_LAYERS] Map copy written", extra={
            "document_id": document["id"], "raw_bytes": raw_bytes, "copy_bytes": size,
            "duration_seconds": round(time.monotonic() - started, 1),
        }, level=logging.INFO)
        return
    except GeoTiffError as error:
        reason = str(error)
    except Exception as error:
        log_event("[RASTER_LAYERS] A map copy could not be written.", extra={
            "document_id": document["id"], "raw_bytes": raw_bytes, "error_type": type(error).__name__,
        }, level=logging.ERROR, exceptionTraceback=True)
    _give_up(document, container, stored, reason)


def _give_up(document, container, stored, reason):
    """Record that there is no copy, and leave no copy behind of a document deleted while it was written."""
    try:
        if stored:
            _blob(container, stored).delete_blob()
    except (RasterLayerError, AzureError):
        pass  # Nothing was stored, or it can't be reached. A later copy overwrites it.
    try:
        _record(document, **({"raster_map_status": UNAVAILABLE, "raster_map_reason": reason} if reason else {"raster_map_status": FAILED}))
    except CosmosResourceNotFoundError:
        pass  # The document was deleted.


def prepare_uploaded_raster(document_id, user_id, group_id=None, public_workspace_id=None):
    """After an upload: start the copy, so the raster is ready by the time someone wants it on a map.

    Never fails the upload. Does nothing while imagery layers are off, or for a file that is not a GeoTIFF.
    """
    try:
        settings = get_settings()
        if not is_map_raster_layers_enabled(settings):
            return
        document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
        if document and document.get("geo_source_format") == GEOTIFF_SOURCE_FORMAT:
            prepare_map_raster(document, settings)
    except Exception as error:
        log_event("[RASTER_LAYERS] An uploaded raster was not prepared for maps.", extra={
            "document_id": document_id, "error_type": type(error).__name__,
        }, level=logging.WARNING)


# --- Opening ---------------------------------------------------------------------------------------


class MapRaster:
    """A raster tiles can be cut from: the copy, or the original when that will do."""

    def __init__(self, document, container, path):
        self.version = f"{container}/{path}"
        self._name = document.get("file_name") or MAP_COPY_FILE_NAME
        self._container, self._path = container, path
        # The preview was drawn at this scale, so a map in the same bands looks like it.
        low, high = document.get("raster_render_low"), document.get("raster_render_high")
        self._scales = {tuple(document.get("raster_render_bands") or ()): list(zip(low, high))} if low and high else {}

    def _opener(self):
        return _OPEN.get(self.version, lambda: BlobRangeOpener(_blob(self._container, self._path), cached_ranges=TILE_CACHED_RANGES))

    def scale(self, bands):
        key = tuple(bands)
        if key not in self._scales:
            with self._opener().reading() as opener:
                self._scales[key] = value_scale(self._name, opener, bands)
        return self._scales[key]

    def tile(self, z, x, y, render, bands):
        """The tile, or None where the raster has nothing. Raises LayerTileError when it can't be read."""
        try:
            scale = self.scale(bands)
            with self._opener().reading() as opener:
                return render_tile(self._name, opener, z, x, y, render, bands, scale)
        except (RasterioError, AzureError, OSError, ValueError) as error:
            _OPEN.drop(self.version)
            log_event("[RASTER_LAYERS] A tile could not be drawn.", extra={"error_type": type(error).__name__}, level=logging.WARNING)
            raise LayerTileError(502, "raster_unreadable", "This file couldn't be read just now.") from error


def _map_raster(document):
    container, original = _original_blob(document)
    return MapRaster(document, container, document.get("raster_map_blob_path") or original)


def _layer_file(source, user_id):
    """Whether this person may read the file behind a layer now, and the raster when it can be drawn too.

    The one check behind both the tiles and the list of layers, so what is hidden is what isn't served.
    """
    def load():
        try:
            found = _readable_document(source["document_id"], user_id, source["document_scope"])
            if found is None:
                return False, None
            document = found[0]
            try:
                container, path = _original_blob(document)
            except RasterLayerError:
                return True, None
            assert_blob_available(container, path, user_id)
        except ScreeningError:
            return False, None
        return True, _map_raster(document) if document.get("raster_map_status") == READY else None

    return _DOCUMENTS.get((user_id, source["document_scope"], source["document_id"]), load)


def may_read_layer_file(source, user_id):
    """Whether this person may read the file behind a layer's source, whether or not it can be drawn just now."""
    return _layer_file(source, user_id)[0]


def open_layer_raster(source, user_id):
    """The raster behind a layer's source, for a person who may read it now. Otherwise a LayerTileError."""
    readable, raster = _layer_file(source, user_id)
    if not readable or raster is None:
        raise LayerTileError(404, "layer_unavailable", "This file isn't available to you.")
    return raster


# --- Making a layer --------------------------------------------------------------------------------


def is_raster_reference(reference):
    return isinstance(reference, dict) and "document_id" in reference


def _max_zoom(document):
    """The zoom at which one pixel of the map is about one pixel of the raster."""
    west, south, east, north = document["geo_bbox"]
    across = (east - west) * METRES_PER_DEGREE * math.cos(math.radians((south + north) / 2)) / max(1, document["raster_width"])
    if across <= 0:
        return MAX_LAYER_ZOOM
    return max(MIN_LAYER_MAX_ZOOM, min(MAX_LAYER_ZOOM, math.ceil(math.log2(METRES_PER_PIXEL_AT_ZOOM_0 / across))))


def raster_layer(user_id, reference, settings):
    """A contract layer for an uploaded GeoTIFF named by ``{"document_id", "render", "bands", "title"}``.

    Only document_id is needed. Everything else about the layer comes from the document.
    """
    unknown = [str(name)[:40] for name in reference if name not in REFERENCE_FIELDS]
    if unknown:
        raise RasterLayerError(f"A layer for an uploaded GeoTIFF takes {', '.join(REFERENCE_FIELDS)}, not {unknown[0]}.")
    document, scope = _raster_document(reference["document_id"], user_id)
    name = document.get("file_name") or "This file"
    _available_blob(document, user_id)
    try:
        render, bands = check_view(document, str(reference.get("render") or "").strip(), reference.get("bands"))
    except GeoTiffError as error:
        raise RasterLayerError(str(error), "invalid_input") from error
    status, reason = prepare_map_raster(document, settings)
    if status == UNAVAILABLE:
        raise RasterLayerError(f"{name} can't be drawn on a map. {reason}")
    if status != READY:
        raise RasterLayerError(
            f"{name} is being prepared for maps, which can take several minutes for a large file. Try again later.", "raster_preparing",
        )
    legend = None
    if render != NATURAL:
        try:
            low, high = widened(*_map_raster(document).scale(bands)[0])
        except (RasterioError, AzureError, OSError) as error:
            _OPEN.clear()
            raise RasterLayerError("The stored file can't be read just now. Try again shortly.") from error
        legend = ramp_legend(render, low, high)
    acquired = document.get("raster_acquired_at")
    try:
        return normalize_layer({
            "title": (str(reference.get("title") or "").strip() or name)[:LAYER_TITLE_MAX],
            "source": {
                "type": SOURCE_UPLOADED_RASTER, "document_id": document["id"], "document_scope": scope,
                "render": render, "bands": bands,
            },
            # The tag that holds it is defined as UTC.
            **({"acquired_at": f"{acquired}Z"} if acquired else {}),
            "bounds": document["geo_bbox"],
            "max_zoom": _max_zoom(document),
            "attribution": "Uploaded file",
            "legend": legend,
        })
    except LayerContractError as error:
        raise RasterLayerError(f"{name} can't be drawn on a map. {error}") from error


# --- Reading values --------------------------------------------------------------------------------


def _read(document_id, user_id, compute, *, from_copy):
    """Run one bounded read of a raster this person may read. Returns what it came to, with the file's name."""
    document, _scope = _raster_document(document_id, user_id)
    container, path = _available_blob(document, user_id)
    used_copy = bool(from_copy and document.get("raster_map_blob_path"))
    if not _READ_SLOTS.acquire(timeout=_READ_SLOT_SECONDS):
        raise RasterLayerError("Several rasters are being read just now. Try again shortly.", "busy")
    try:
        source = _blob(container, document["raster_map_blob_path"] if used_copy else path)
        with BlobRangeOpener(source, max_transfer_bytes=READ_TRANSFER_BYTES).reading() as opener:
            answer = compute(document.get("file_name") or MAP_COPY_FILE_NAME, opener)
    except GeoTiffError as error:
        raise RasterLayerError(str(error), "invalid_input") from error
    except BlobRangeBudgetError as error:
        raise RasterLayerError(
            "Too much of the file would have to be read for that. Ask for a smaller area, or put the file on a map first: "
            "that prepares a copy that can be read quickly.", "too_much_to_read",
        ) from error
    except (RasterioError, AzureError, OSError) as error:
        raise RasterLayerError("The stored file can't be read just now. Try again shortly.") from error
    finally:
        _READ_SLOTS.release()
    return {"document_id": document["id"], "file_name": document.get("file_name"), **answer}, document


def raster_values(document_id, user_id, positions):
    """Each band's value at some positions, from the original file."""
    answer, document = _read(
        document_id, user_id, lambda name, opener: {"locations": values_at(name, opener, positions)}, from_copy=False,
    )
    names = {band["band"]: band["description"] for band in document.get("raster_bands") or [] if band.get("description")}
    return {**answer, **({"band_names": names} if names else {})}


def raster_statistics(document_id, user_id, area, band):
    answer, _document = _read(
        document_id, user_id, lambda name, opener: area_statistics(name, opener, area, band), from_copy=True,
    )
    if not answer["every_pixel_read"]:
        answer["note"] = (
            f"Worked out from about one pixel in {round(answer['pixels_per_sample'] ** 2)}, because the area has more than can be read at "
            "once. Averages are close; the lowest and highest values may be missed."
        )
    return answer
