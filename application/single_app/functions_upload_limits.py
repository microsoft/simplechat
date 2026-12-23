# functions_upload_limits.py
"""How large an uploaded file may be, by file type, and the request class that enforces it.

A file's limit is the lower of the general limit (``max_file_size_mb``) and the ceiling of its
category. A category ceiling says what the reader for that type can handle, so a file it could
never read is refused at upload with the reason instead of failing later in processing.

Werkzeug writes every file part of a multipart request to a temporary file the first time a view
reads ``request.files``, before the view can look at the size. ``UploadLimitedRequest`` therefore
applies the limits while the body is parsed: it refuses on ``Content-Length`` before reading when
the header alone settles it, and stops at the byte where one file passes its own limit. Parsing
happens inside the view, after its sign-in checks.

The browser applies the same table before sending (``build_upload_size_limits``).
"""

import math
import os
from collections import namedtuple
from tempfile import SpooledTemporaryFile

from flask import Request, current_app
from werkzeug.exceptions import RequestEntityTooLarge

from config import (
    AUDIO_EXTENSIONS,
    DOCUMENT_EXTENSIONS,
    GEOSPATIAL_EXTENSIONS,
    IMAGE_EXTENSIONS,
    ONENOTE_EXTENSIONS,
    TABULAR_EXTENSIONS,
    VIDEO_EXTENSIONS,
)
from functions_geotiff import TIFF_EXTENSIONS, has_geotiff_tags
from functions_onenote import ONENOTE_MAX_INPUT_BYTES
from functions_settings import (
    DEFAULT_MAX_FILE_SIZE_MB,
    MAX_FILE_SIZE_MB_CEILING,
    UPLOAD_CATEGORY_LIMIT_DEFAULTS,
    get_max_file_size_bytes,
    get_max_file_size_mb,
    is_geotiff_processing_enabled,
    normalize_upload_limit_mb,
)

BYTES_PER_MB = 1024 * 1024

# Multipart boundaries, part headers and the short form fields sent beside a file.
REQUEST_FRAMING_ALLOWANCE_BYTES = 1 * BYTES_PER_MB

# Werkzeug's own threshold for moving a part from memory to disk.
_SPOOL_BYTES = 500 * 1024

# setting is None for a bound that is part of the reader and not an admin choice.
UploadSizeCategory = namedtuple(
    "UploadSizeCategory", "id label extensions setting default_mb max_mb reason",
)

UPLOAD_SIZE_CATEGORIES = (
    UploadSizeCategory(
        "extraction", "Office and PDF files", frozenset(DOCUMENT_EXTENSIONS),
        "upload_limit_extraction_mb", UPLOAD_CATEGORY_LIMIT_DEFAULTS["upload_limit_extraction_mb"],
        500, "can't be read by text extraction",
    ),
    UploadSizeCategory(
        "picture", "Pictures", frozenset(IMAGE_EXTENSIONS),
        "upload_limit_picture_mb", UPLOAD_CATEGORY_LIMIT_DEFAULTS["upload_limit_picture_mb"],
        500,
        "can't be previewed or read by image analysis",
    ),
    UploadSizeCategory(
        "tabular", "Spreadsheets and CSV files", frozenset(TABULAR_EXTENSIONS),
        "upload_limit_tabular_mb", UPLOAD_CATEGORY_LIMIT_DEFAULTS["upload_limit_tabular_mb"],
        MAX_FILE_SIZE_MB_CEILING, "are too large to load for analysis",
    ),
    UploadSizeCategory(
        "geospatial", "Map files", frozenset(GEOSPATIAL_EXTENSIONS),
        "upload_limit_geospatial_mb", UPLOAD_CATEGORY_LIMIT_DEFAULTS["upload_limit_geospatial_mb"],
        MAX_FILE_SIZE_MB_CEILING, "are too large to load for indexing",
    ),
    UploadSizeCategory(
        "audio", "Audio files", frozenset(AUDIO_EXTENSIONS),
        "upload_limit_audio_mb", UPLOAD_CATEGORY_LIMIT_DEFAULTS["upload_limit_audio_mb"],
        500, "can't be transcribed",
    ),
    UploadSizeCategory(
        "video", "Video files", frozenset(VIDEO_EXTENSIONS),
        "upload_limit_video_mb", UPLOAD_CATEGORY_LIMIT_DEFAULTS["upload_limit_video_mb"],
        2000, "can't be sent to the video service",
    ),
    UploadSizeCategory(
        "onenote", "OneNote files", frozenset(ONENOTE_EXTENSIONS),
        None, ONENOTE_MAX_INPUT_BYTES // BYTES_PER_MB, None, "can't be read by the OneNote reader",
    ),
)

_CATEGORY_BY_EXTENSION = {
    extension: category for category in UPLOAD_SIZE_CATEGORIES for extension in category.extensions
}

# A georeferenced TIFF is read by its header and never decoded whole, so it isn't held to the
# picture limit. Its name doesn't tell it from a picture: until the bytes have been looked at, a
# TIFF may be as large as either allows.
RASTER_CATEGORY = UploadSizeCategory(
    "raster", "GeoTIFF files", frozenset(TIFF_EXTENSIONS),
    "upload_limit_raster_mb", UPLOAD_CATEGORY_LIMIT_DEFAULTS["upload_limit_raster_mb"],
    MAX_FILE_SIZE_MB_CEILING, "are over the limit set for this application",
)
ALL_UPLOAD_SIZE_CATEGORIES = (*UPLOAD_SIZE_CATEGORIES, RASTER_CATEGORY)

# The chat upload reads a TIFF as a picture whether or not it is georeferenced.
CHAT_UPLOAD_RULE = "/upload"

# Every route that receives a document, and whether its request carries exactly one file. With one
# file, Content-Length alone shows the file is over the general limit. A workspace request may
# carry several files whose total is legitimately larger, so each file is measured as it arrives.
UPLOAD_ROUTE_RULES = {
    "/upload": True,
    "/api/documents/upload": False,
    "/api/group_documents/upload": False,
    "/api/groups/<group_id>/documents/upload": False,
    "/api/public_documents/upload": False,
    "/api/public-workspaces/<workspace_id>/documents/upload": False,
    "/external/public_documents/upload": False,
}

# The app.extensions entry holding the callable that returns the settings for this request.
UPLOAD_SETTINGS_EXTENSION = "upload_limit_settings"

UploadLimit = namedtuple("UploadLimit", "max_bytes category")


class UploadTooLarge(RequestEntityTooLarge):
    """A 413 whose description is the message for the person uploading."""

    def __init__(self, message, limit_bytes):
        super().__init__(description=message)
        self.limit_bytes = limit_bytes


def _category_limit_mb(category, settings):
    if category.setting is None:
        return category.default_mb
    return normalize_upload_limit_mb((settings or {}).get(category.setting), category.default_mb, category.max_mb)


def normalize_upload_limit_settings(submitted, current):
    """The limit settings to store from a submitted form.

    A field the form left out, or one that is not a number, keeps its current value.
    """
    limits = [("max_file_size_mb", DEFAULT_MAX_FILE_SIZE_MB, MAX_FILE_SIZE_MB_CEILING)]
    limits += [
        (category.setting, category.default_mb, category.max_mb)
        for category in ALL_UPLOAD_SIZE_CATEGORIES if category.setting
    ]
    return {
        key: normalize_upload_limit_mb(
            submitted.get(key), normalize_upload_limit_mb(current.get(key), default, maximum), maximum,
        )
        for key, default, maximum in limits
    }


def _category_for_extension(extension, settings, georeferenced=None):
    if extension in TIFF_EXTENSIONS and georeferenced is not False and is_geotiff_processing_enabled(settings):
        picture = _CATEGORY_BY_EXTENSION[extension]
        if georeferenced or _category_limit_mb(RASTER_CATEGORY, settings) > _category_limit_mb(picture, settings):
            return RASTER_CATEGORY
        return picture
    # With enhanced citations on, a PDF over the extraction limit is split into parts that fit.
    if extension == "pdf" and (settings or {}).get("enable_enhanced_citations", False):
        return None
    return _CATEGORY_BY_EXTENSION.get(extension)


def effective_upload_limit(file_name, settings, georeferenced=None):
    """The limit for one file: the lower of the general limit and its category's ceiling.

    ``category`` is None when the general limit is the one that applies. ``georeferenced`` says
    what the bytes of a TIFF showed; None means they haven't been looked at.
    """
    general_bytes = get_max_file_size_bytes(settings)
    extension = os.path.splitext(str(file_name or ""))[1].lstrip(".").lower()
    category = _category_for_extension(extension, settings, georeferenced)
    if category is not None:
        category_bytes = _category_limit_mb(category, settings) * BYTES_PER_MB
        if category_bytes < general_bytes:
            return UploadLimit(category_bytes, category)
    return UploadLimit(general_bytes, None)


def format_megabytes(size_bytes):
    """Megabytes to one decimal, rounded up so a file just over a limit never reads as equal to it."""
    tenths = math.ceil(size_bytes * 10 / BYTES_PER_MB)
    return f"{tenths // 10} MB" if tenths % 10 == 0 else f"{tenths / 10:.1f} MB"


def build_upload_refusal(file_name, limit, size_bytes=None):
    """The message for a file over ``limit``. The size is left out while the file is still arriving."""
    limit_text = format_megabytes(limit.max_bytes)
    size_text = f"is {format_megabytes(size_bytes)}" if size_bytes else "is too large"
    if limit.category is None:
        return f'"{file_name}" {size_text}. The upload limit is {limit_text}.'
    return f'"{file_name}" {size_text}. {limit.category.label} over {limit_text} {limit.category.reason}.'


def upload_size_refusal(file_name, size_bytes, settings, georeferenced=None):
    """The refusal message for a file of known size, or None when it is within its limit."""
    limit = effective_upload_limit(file_name, settings, georeferenced)
    return build_upload_refusal(file_name, limit, size_bytes) if size_bytes > limit.max_bytes else None


def build_upload_size_limits(settings):
    """The limits as the browser needs them: numbers, extensions and wording, nothing else.

    A TIFF is listed twice when a georeferenced one may be larger: first under the category that
    applies in a workspace, then under pictures, which a chat uses.
    """
    categories = []
    for category in (RASTER_CATEGORY, *UPLOAD_SIZE_CATEGORIES):
        extensions = sorted(
            extension for extension in category.extensions
            if category in (
                _category_for_extension(extension, settings),
                _category_for_extension(extension, settings, georeferenced=False),
            )
        )
        categories.append({
            "id": category.id,
            "label": category.label,
            "extensions": extensions,
            "limit_mb": _category_limit_mb(category, settings),
            "reason": category.reason,
            "workspace_only": category is RASTER_CATEGORY,
        })
    return {"max_file_size_mb": get_max_file_size_mb(settings), "categories": categories}


def build_too_large_payload(error, request_ceiling_bytes):
    """The JSON body of a 413, for a refusal made here or by the request ceiling."""
    if isinstance(error, UploadTooLarge):
        message, limit_bytes, code = error.description, error.limit_bytes, "file_too_large"
    else:
        limit_bytes, code = request_ceiling_bytes, "request_too_large"
        message = f"This request is larger than the {format_megabytes(limit_bytes)} the application accepts."
    return {"error": message, "code": code, "limit_mb": limit_bytes // BYTES_PER_MB}


class SizeCappedFile(SpooledTemporaryFile):
    """Werkzeug's spooled upload file, refusing the write that would pass the file's limit."""

    def __init__(self, file_name, limit):
        super().__init__(max_size=_SPOOL_BYTES, mode="rb+")
        self.upload_name = file_name
        self.received_bytes = 0
        self._limit = limit

    def write(self, data):
        self.received_bytes += len(data)
        if self.received_bytes > self._limit.max_bytes:
            self.close()
            raise UploadTooLarge(build_upload_refusal(self.upload_name, self._limit), self._limit.max_bytes)
        return super().write(data)


class UploadLimitedRequest(Request):
    """The application's request class: applies the upload limits on the document upload routes."""

    def _upload_settings(self):
        """This request's settings on an upload route, otherwise None."""
        if self.url_rule is None or self.url_rule.rule not in UPLOAD_ROUTE_RULES:
            return None
        load_settings = current_app.extensions.get(UPLOAD_SETTINGS_EXTENSION)
        return load_settings() if load_settings else None

    def _load_form_data(self):
        if "form" not in self.__dict__ and self.content_length is not None:
            settings = self._upload_settings()
            if settings is not None and UPLOAD_ROUTE_RULES[self.url_rule.rule]:
                limit = UploadLimit(get_max_file_size_bytes(settings), None)
                if self.content_length > limit.max_bytes + REQUEST_FRAMING_ALLOWANCE_BYTES:
                    raise UploadTooLarge(
                        f"This file is {format_megabytes(self.content_length)}. "
                        f"The upload limit is {format_megabytes(limit.max_bytes)}.",
                        limit.max_bytes,
                    )
        already_parsed = "files" in self.__dict__
        super()._load_form_data()
        if not already_parsed:
            self._refuse_oversized_pictures()

    def _refuse_oversized_pictures(self):
        """Hold a TIFF that turned out not to be georeferenced to the picture limit."""
        for _name, file in self.files.items(multi=True):
            stream = file.stream
            if not isinstance(stream, SizeCappedFile):
                continue
            limit = effective_upload_limit(stream.upload_name, self._upload_settings(), georeferenced=False)
            if stream.received_bytes > limit.max_bytes and not has_geotiff_tags(stream):
                for _other, received in self.files.items(multi=True):
                    received.close()
                raise UploadTooLarge(
                    build_upload_refusal(stream.upload_name, limit, stream.received_bytes), limit.max_bytes,
                )

    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None):
        settings = self._upload_settings() if filename else None
        if settings is None:
            return super()._get_file_stream(total_content_length, content_type, filename, content_length)
        georeferenced = False if self.url_rule.rule == CHAT_UPLOAD_RULE else None
        return SizeCappedFile(filename, effective_upload_limit(filename, settings, georeferenced))
