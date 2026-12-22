# functions_orchestration_rendering.py
"""Explicit retained-input rendering with durable, independent file attempts.

No producer, composition model, executor, route, or configuration owner is
imported. Runtime owners supply current capability/admission checks and private
transport. Approved deadlines and retry admissions survive worker replacement.
A file whose sources could only be checked with a signed-in session that wasn't
available fails as ``output_sign_in_required`` and says so (0.261.303).
"""

import hashlib
import io
import logging
import math
import random
import re
import time
import uuid
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from datetime import timedelta
from action_credential_deadline import execution_deadline

from azure.core.exceptions import AzureError, ResourceNotFoundError
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from werkzeug.utils import secure_filename

from content_screening.contracts import (
    DocumentHeldError,
    ScreeningError,
    SourceAuthorityUnavailableError,
    SourceAuthorityUnverifiedError,
)
from functions_analysis_access import AnalysisResultUnavailable
from functions_document_transform import (
    DOCUMENT_INSPECTION_VERSION,
    DocumentTransformError,
    validate_document_transform,
)
from functions_export_cleanup import ClosingExportResource
from functions_generated_export_contracts import (
    GeneratedFileExportError,
    GeneratedFileExportLimits,
    GeneratedFileExportReadiness,
    GeneratedFileExportRequest,
    GeneratedFileExportStream,
)
from functions_generated_export_registry import (
    ASSEMBLED_DOCUMENT_PROFILE,
    DOCUMENT_TRANSFORM_PROFILE,
    resolve_generated_file_export_format,
)
from functions_generated_file_events import announce_generated_file_ready
from functions_generated_file_exports import build_generated_file_export
from functions_orchestration_artifacts import (
    OUTPUT_SIGN_IN_REQUIRED,
    OrchestrationArtifactTransport,
    assert_artifact_matches,
    binding_for_intent,
    committed_artifact_card,
    external_authority_failure,
    orchestration_artifact_file_extensions,
    output_storage_failure,
    render_attempt_scope,
    signed_in_session_required,
)
from functions_orchestration_artifact_binding import validate_orchestration_artifact_binding
from functions_orchestration_export_sources import open_orchestration_export_source
from functions_orchestration_output_store import (
    OUTPUT_FAILURE_MESSAGES,
    OUTPUT_UNAVAILABLE_MESSAGES,
    OrchestrationOutputStore,
    OutputClaim,
    OutputConflictError,
    OutputError,
    OutputStorageError,
    OutputUnavailableError,
    _OUTPUT_ID,
    _step_signature,
    parse_time,
    public_output,
)
from functions_orchestration_output_wait import (
    OUTPUT_WAIT_LIMIT_CODE,
    STAGE_WAIT_LIMIT,
    file_wait_limit_reached,
    log_output_wait,
    output_wait_facts,
    output_wait_limit_reached,
)
from functions_orchestration_result_contracts import (
    IMAGE_ASSET_KIND, MAX_IMAGE_ASSET_PIXELS, ProducerIdentity, ResultContractError, ResultRef,
    narrative_result_ready, validate_image_asset_value,
)
from functions_orchestration_results import (
    OrchestrationResultReader,
    OrchestrationResults,
    ResultUnavailableError,
)
from functions_workflow_result_store import AnalysisWorkUnitConflictError, WorkflowResultIntegrityError


MAX_OUTPUT_BYTES = 500 * 1024 * 1024
# A render re-proves its claim, run state, capability admission and result lineage on this
# cadence rather than on every block it writes. Publication boundaries still check in full.
RENDER_FULL_CHECK_INTERVAL_SECONDS = 5.0
_REQUEST_FIELDS = frozenset({"output_format", "profile", "columns", "title", "sheet_name"})
_STOP_CODES = frozenset({
    "output_cancelled", "output_deleted", "output_superseded", "output_plan_changed",
    "output_run_unavailable", "output_conversation_unavailable",
})
_TRANSIENT_RENDER_CODES = frozenset({"render_io", "source_unavailable"})
_VALIDATION_CODES = frozenset({
    "unsupported_format", "unsupported_profile", "unsupported_source", "invalid_options",
    "invalid_source", "invalid_data", "incomplete_source", "count_mismatch", "invalid_limit",
    "output_too_large", "size_limit", "source_limit", "invalid_report", "invalid_deck",
    "layout_overflow", "image_unavailable", "invalid_image", "invalid_structure",
})
# A render refused for the content it was given. The same content renders the same way, so an
# attempt that reuses the prepared content ends the same way. A size rule, such as a table with
# more columns than Word allows or more pages than a file may have, is one (from 1.0.9).
_CONTENT_REFUSAL_CODES = frozenset({
    "invalid_data", "count_mismatch", "invalid_report", "invalid_deck", "layout_overflow",
    "invalid_structure", "size_limit",
})


def render_refuses_content(code):
    """Whether a render's failure code says the prepared content itself was refused."""
    return type(code) is str and code in _CONTENT_REFUSAL_CODES


_OFFICE_ERROR_CODE_MAP = {
    "access_denied": "output_access_denied",
    "source_changed": "output_source_changed",
    "cancelled": "output_cancelled",
    "limit_exceeded": "size_limit",
    "invalid_input": "invalid_data",
    "unsupported_content": "invalid_data",
}
_SOURCE_CONFIGURATION_CODES = frozenset({
    "result_source_reader_required", "result_external_authorizer_required",
})


RENDER_REFUSAL_FACT = "render_refusal"
_REFUSAL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,79}")
REFUSAL_MAX_FACTS = 12


def closed_render_refusal(detail):
    """A renderer's refusal as it may be kept and shown: its rule, names and counts only.

    A value is kept when it is a count, a yes or no, a short name, or a short list of
    those. Anything else is dropped, so no text of the content can be carried here.
    """
    if not isinstance(detail, dict) or not isinstance(detail.get("rule"), str):
        return None
    if not _REFUSAL_NAME.fullmatch(detail["rule"]):
        return None

    def plain(value):
        return (
            type(value) in (int, bool)
            or isinstance(value, str) and _REFUSAL_NAME.fullmatch(value) is not None
        )

    kept = {"rule": detail["rule"]}
    for name, value in detail.items():
        if name == "rule" or not isinstance(name, str) or not _REFUSAL_NAME.fullmatch(name):
            continue
        if len(kept) > REFUSAL_MAX_FACTS:
            break
        if plain(value):
            kept[name] = value
        elif isinstance(value, (list, tuple)) and len(value) <= 40 and all(plain(item) for item in value):
            kept[name] = list(value)
    return kept
_SOURCE_CHANGED_CODES = frozenset({
    "analysis_source_snapshot_changed", "result_source_snapshot_changed",
    "result_external_snapshot_changed",
})
_SOURCE_READ_FAILURES = (
    PermissionError, LookupError, DocumentHeldError, AnalysisWorkUnitConflictError,
    WorkflowResultIntegrityError, ResultContractError, ResourceNotFoundError,
    CosmosResourceNotFoundError, OutputError,
)


# How often a file step reads its file's record again after someone else wrote it.
OUTPUT_CONFLICT_TRIES = 3
OUTPUT_CONFLICT_PAUSE_SECONDS = 0.5
# The run's own claim, not the file's: the run stops, as before.
_RUN_CLAIM_LOST = frozenset({"run_claim_expired", "run_claim_replaced"})


class RenderInterruptedError(TimeoutError):
    """The worker that held a file's attempt stopped before the file was saved.

    Its claim ran out: the worker was slow, was restarted, or lost its turn. Nothing in the
    network failed, so this is not reported as a transport problem. The file is tried again.
    """

    code = "output_render_interrupted"

    def __init__(self):
        super().__init__("The prior render worker did not finish.")


class OutputStepTimeLimitError(RuntimeError):
    """The owning step's time budget ended this attempt before its file was staged.

    Deliberately not a ValueError: the bounded serializers turn a ValueError raised by an
    execution check into a value-limit failure.
    """

    retryable = False
    code = "output_step_time_limit"

    def __init__(self):
        super().__init__("The generated file's step reached its time limit.")


def raise_output_read_infrastructure_failure(error):
    """An authorization wrapper must not disguise a failed backing-store read."""
    authority = external_authority_failure(error)
    if authority is not None:
        raise authority[0]
    storage = output_storage_failure(error)
    if isinstance(storage, OutputStorageError):
        raise storage
    if storage is not None:
        raise OutputStorageError() from error
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (OutputStorageError, TimeoutError, ConnectionError)) or (
            isinstance(current, AzureError)
            and not isinstance(current, (ResourceNotFoundError, CosmosResourceNotFoundError))
        ):
            raise OutputStorageError() from error
        if isinstance(current, ScreeningError) and not isinstance(current, DocumentHeldError):
            raise current
        if isinstance(current, OutputError) and current.code == "output_source_configuration_invalid":
            raise current
        if isinstance(current, ResultUnavailableError) and current.code in _SOURCE_CONFIGURATION_CODES:
            raise current
        if current is not error:
            known_source_failure = isinstance(current, _SOURCE_READ_FAILURES)
            if isinstance(current, LookupError):
                known_source_failure = type(current) is LookupError
            if not known_source_failure:
                raise current
        current = current.__cause__


def _source_visibility_code(error):
    raise_output_read_infrastructure_failure(error)
    if isinstance(error, DocumentHeldError):
        return "output_screening_hold"
    if isinstance(error, OutputUnavailableError):
        return error.code if error.code in OUTPUT_UNAVAILABLE_MESSAGES else None
    if isinstance(error, (ResultUnavailableError, AnalysisResultUnavailable)):
        if error.code in _SOURCE_CONFIGURATION_CODES:
            return None
        if error.code in _SOURCE_CHANGED_CODES:
            return "output_source_changed"
        if error.code in {"result_producer_unavailable", "result_attempt_mismatch", "result_attempt_stopped"}:
            return "output_source_unavailable"
        if signed_in_session_required(error):
            return OUTPUT_SIGN_IN_REQUIRED
        return "output_access_denied"
    if isinstance(error, PermissionError):
        return "output_access_denied"
    if type(error) is LookupError:
        return "output_source_unavailable"
    if isinstance(error, AnalysisWorkUnitConflictError):
        return "output_source_unavailable" if error.code in {"analysis_work_deleted", "analysis_work_missing"} else None
    if isinstance(error, (
        WorkflowResultIntegrityError, ResultContractError, ResourceNotFoundError,
        CosmosResourceNotFoundError,
    )):
        return "output_source_unavailable"
    if isinstance(error, OutputError) and error.code == "output_invalid_result":
        return "output_source_unavailable"
    return None


def _raise_source_read_failure(exc):
    """Raise the output failure a failed source read means; return when ``exc`` should be raised as is.

    Call it from an ``except`` block and re-raise when it returns. The checks run in the order
    a source read's failures must be told apart, so infrastructure faults stay retryable.
    """
    if isinstance(exc, ScreeningError):
        raise_output_read_infrastructure_failure(exc)
        return
    if isinstance(exc, (OutputError, OutputUnavailableError, OutputStorageError)):
        authority = external_authority_failure(exc)
        if authority is not None:
            raise authority[0]
        if output_storage_failure(exc) is not None:
            raise_output_read_infrastructure_failure(exc)
        return
    if isinstance(exc, ResultUnavailableError):
        authority = external_authority_failure(exc)
        if authority is not None:
            raise authority[0]
        if exc.code in _SOURCE_CONFIGURATION_CODES:
            raise OutputError("output_source_configuration_invalid") from exc
        raise OutputUnavailableError(_source_visibility_code(exc)) from exc
    if isinstance(exc, PermissionError):
        raise OutputUnavailableError(_source_visibility_code(exc)) from exc
    if isinstance(exc, LookupError):
        authority = external_authority_failure(exc)
        if authority is not None:
            raise authority[0]
        if type(exc) is not LookupError:
            return
        raise OutputUnavailableError("output_source_unavailable") from exc
    if isinstance(exc, (ResourceNotFoundError, CosmosResourceNotFoundError)):
        authority = external_authority_failure(exc)
        if authority is not None:
            raise authority[0]
        raise OutputUnavailableError("output_source_unavailable") from exc
    if isinstance(exc, AnalysisWorkUnitConflictError):
        code = _source_visibility_code(exc)
        if code is None:
            return
        raise OutputUnavailableError(code) from exc
    if isinstance(exc, (AzureError, TimeoutError, ConnectionError)):
        authority = external_authority_failure(exc)
        if authority is not None:
            raise authority[0]
        raise OutputStorageError() from exc
    if isinstance(exc, (ResultContractError, WorkflowResultIntegrityError)):
        authority = external_authority_failure(exc)
        if authority is not None:
            raise authority[0]
        if output_storage_failure(exc) is not None:
            raise_output_read_infrastructure_failure(exc)
        raise OutputError("output_invalid_result") from exc
    if isinstance(exc, (RuntimeError, ValueError, TypeError, AttributeError, OSError)):
        authority = external_authority_failure(exc)
        if authority is not None:
            raise authority[0]
        if output_storage_failure(exc) is not None:
            raise_output_read_infrastructure_failure(exc)


_DIAGNOSTIC_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}")


def output_failure(exc):
    """Classify once without persisting or exposing provider exception messages."""
    if isinstance(exc, OutputStepTimeLimitError):
        return exc.code, False
    if isinstance(exc, RenderInterruptedError):
        return exc.code, True
    if isinstance(exc, OutputConflictError) and exc.reason not in _RUN_CLAIM_LOST:
        # Another worker holds this file's attempt or wrote its record. The file is not lost:
        # it is observed, and tried again when its attempt is due.
        return RenderInterruptedError.code, True
    authority = external_authority_failure(exc)
    if authority is not None:
        return authority[1], authority[2]
    if output_storage_failure(exc) is not None:
        return "output_storage_unavailable", True
    if signed_in_session_required(exc):
        # Automatic and file-only retries render in the background, which has no sign-in.
        return OUTPUT_SIGN_IN_REQUIRED, False
    if isinstance(exc, DocumentHeldError):
        return "output_screening_hold", False
    if isinstance(exc, SourceAuthorityUnavailableError):
        return exc.code, True
    if isinstance(exc, SourceAuthorityUnverifiedError):
        return exc.code, False
    if isinstance(exc, ScreeningError):
        return "output_screening_unavailable", exc.retryable is True
    if isinstance(exc, OutputStorageError):
        return exc.code, True
    if isinstance(exc, (OutputError, OutputUnavailableError)):
        return exc.code, False
    if isinstance(exc, PermissionError):
        return "output_access_denied", False
    if isinstance(exc, ResultContractError):
        return "output_invalid_result", False
    if isinstance(exc, GeneratedFileExportError) or (
        isinstance(exc, ValueError) and type(exc).__name__ == "OfficeRenderError"
    ):
        mapped = _OFFICE_ERROR_CODE_MAP.get(getattr(exc, "code", None), getattr(exc, "code", None))
        if mapped in {"output_access_denied", "output_source_changed", "output_cancelled"}:
            return mapped, False
        code = mapped if mapped in _VALIDATION_CODES | _TRANSIENT_RENDER_CODES else "render_validation_failed"
        return code, bool(getattr(exc, "retryable", False) is True and code in _TRANSIENT_RENDER_CODES)
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "output_transport_unavailable", True
    if isinstance(exc, AzureError):
        status = getattr(exc, "status_code", None)
        retryable = status is None or status in (408, 429) or (type(status) is int and 500 <= status <= 599)
        return "output_storage_unavailable" if retryable else "output_storage_rejected", retryable
    if isinstance(exc, (ValueError, TypeError)):
        return "output_invalid", False
    return "output_failed", False


def _request(spec):
    values = {name: deepcopy(spec[name]) for name in _REQUEST_FIELDS}
    if values["columns"] is not None:
        values["columns"] = tuple(values["columns"])
    return GeneratedFileExportRequest(**values)


def _file_name(value, extensions):
    if (
        type(value) is not str or not value.strip()
        or any(char in value for char in "/\\") or any(ord(char) < 32 for char in value)
    ):
        raise OutputError("output_filename_invalid")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise OutputError("output_filename_invalid") from exc
    if size > 255:
        raise OutputError("output_filename_invalid")
    normalized = secure_filename(value)
    if not normalized or not normalized.lower().endswith(tuple(f".{extension}" for extension in extensions)):
        raise OutputError("output_filename_invalid")
    return normalized


def _render_request(step):
    arguments = step.get("arguments") or {}
    if (
        type(arguments) is not dict
        or set(arguments) - {"file_name", "output_format", "profile", "options"}
        or not {"file_name", "output_format", "profile"}.issubset(arguments)
    ):
        raise OutputError("output_request_invalid")
    options = arguments.get("options") or {}
    if type(options) is not dict or set(options) - {"columns", "title", "sheet_name"}:
        raise OutputError("output_request_invalid")
    options = deepcopy(options)
    if "columns" in options and type(options["columns"]) is list:
        options["columns"] = tuple(options["columns"])
    return arguments["file_name"], GeneratedFileExportRequest(
        arguments["output_format"], arguments["profile"], **options,
    )


# A document embeds each generated image as a rendition the Office renderers accept.
_DOCUMENT_IMAGE_FORMATS = frozenset({"PNG", "JPEG"})
_DOCUMENT_IMAGE_JPEG_QUALITIES = (90, 80)
_DOCUMENT_IMAGE_MIN_SIDE = 64
_DOCUMENT_IMAGE_SCALE_STEP = 0.75


def _encoded_image(image, image_format, **options):
    with io.BytesIO() as buffer:
        image.save(buffer, format=image_format, **options)
        return buffer.getvalue()


def document_image_bytes(content, *, max_bytes, max_pixels):
    """The PNG or JPEG bytes a DOCX, PDF, or PPTX embeds for one verified generated image.

    Chat keeps each image exactly as generated. The Office renderers accept only
    single-frame PNG or JPEG within their byte and pixel limits, so an image that already
    fits is embedded unchanged and anything else, such as WEBP or a large PNG, is re-encoded
    and scaled down only as far as needed. Generation admits only images this can always
    convert, so an image never fails its file for its size or format. Transparency is kept
    in PNG and flattened onto white for JPEG.
    """
    # Pillow is part of the lazily loaded file-rendering stack; see functions_generated_file_exports.
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            if not 0 < width * height <= MAX_IMAGE_ASSET_PIXELS:
                raise OutputError("output_invalid")
            if (
                image.format in _DOCUMENT_IMAGE_FORMATS and getattr(image, "n_frames", 1) == 1
                and len(content) <= max_bytes and width * height <= max_pixels
            ):
                return content
            source_format = image.format
            image.seek(0)
            image.load()
            alpha = "A" in image.getbands() or (image.mode == "P" and "transparency" in image.info)
            working = image.convert("RGBA" if alpha else "RGB")
    except OutputError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
        raise OutputError("output_invalid") from exc
    scale = min(1.0, math.sqrt(max_pixels / (width * height)))
    while True:
        size = (max(1, math.floor(width * scale)), max(1, math.floor(height * scale)))
        frame = working if size == working.size else working.resize(size, Image.Resampling.LANCZOS)
        if source_format != "JPEG":
            data = _encoded_image(frame, "PNG")
            if len(data) <= max_bytes:
                return data
        flat = frame
        if frame.mode == "RGBA":
            flat = Image.new("RGB", frame.size, "white")
            flat.paste(frame, mask=frame.getchannel("A"))
        for quality in _DOCUMENT_IMAGE_JPEG_QUALITIES:
            data = _encoded_image(flat, "JPEG", quality=quality, optimize=True)
            if len(data) <= max_bytes:
                return data
        if min(size) <= _DOCUMENT_IMAGE_MIN_SIDE:
            raise OutputError("output_invalid")
        scale *= _DOCUMENT_IMAGE_SCALE_STEP


def _generated_image_parents(references):
    """The generated images among a result's inputs, by the image step's id (its asset id)."""
    return {
        parent.producer.step_id: parent for parent in references
        if parent.kind == IMAGE_ASSET_KIND and parent.producer.capability_id == "generate_image"
    }


# The counts a rendered file's metadata gives, kept with the render's record (from 1.0.9, item 54).
_RENDERED_COUNT_FIELDS = (
    "page_count", "layouts_tried", "block_count", "table_count", "image_count", "slide_count",
)


def _rendered_counts(rendered):
    """A rendered file's size and counts: integers only, never a name or any of its text."""
    metadata = getattr(rendered, "metadata", None)
    metadata = metadata if isinstance(metadata, dict) else {}
    counts = {name: metadata[name] for name in _RENDERED_COUNT_FIELDS if type(metadata.get(name)) is int}
    if type(getattr(rendered, "size_bytes", None)) is int:
        counts["size_bytes"] = rendered.size_bytes
    return counts


def refusal_log_fields(refusal):
    """Where a refusal is and its measurements, as log fields: counts and yes-or-no facts only.

    The rule is logged as ``render_rule``; a name, such as a tag, stays out of the log.
    """
    if not isinstance(refusal, dict):
        return {}
    return {
        f"refusal_{name}": value for name, value in refusal.items()
        if name != "rule" and type(value) in (int, bool)
    }


class _Phases:
    """Time the named parts of one piece of work, as ``<name>_ms`` facts."""

    def __init__(self, monotonic):
        self._monotonic = monotonic
        self._seconds = {}

    @contextmanager
    def __call__(self, name):
        started = self._monotonic()
        try:
            yield
        finally:
            elapsed = max(0.0, self._monotonic() - started)
            self._seconds[name] = self._seconds.get(name, 0.0) + elapsed

    def facts(self):
        return {f"{name}_ms": int(seconds * 1000) for name, seconds in self._seconds.items()}


class _RenderAttempt:
    """Pace one claimed attempt's execution checks and time its phases.

    Renderers, digest verification and upload hashing call their check per record or
    block. Re-running the full claim check (owner row, parent run, capability admission
    and source access) on every call made large files spend most of their time
    re-authorizing. A full check still runs first, right before the intent is prepared,
    at least once per ``interval`` while work continues, and whenever the lease needs
    renewing or the deadline arrives. The calls in between do no I/O. The intent, staging
    writes and commit keep their own fenced checks.

    ``stop()`` is consulted only on full checks, until the file is staged. A stop the
    claim check does not explain (a user cancellation or the run deadline surface there
    first) ends the attempt with ``OutputStepTimeLimitError``.
    """

    def __init__(self, service, *, stop=None):
        self.service = service
        self.store = service.store
        self.stop = stop
        self.interval = min(service.full_check_interval, self.store.lease_seconds / 4)
        self.claim = None
        self.full_checks = 0
        self.light_checks = 0
        self.source_rechecks = 0
        self.paced_source_rechecks = 0
        self.stop_observed = False
        self.phases = {}
        self.started = service.monotonic()
        # The source result's checks made and spared so far, to report this attempt's share.
        results = getattr(service, "results", None)
        self._checks_before = (
            getattr(results, "checks_made", 0), getattr(results, "checks_paced", 0),
        )
        self._last_full = None
        self._last_recheck = None
        self._due_at = None
        self.error_type = None
        self.error_reason = None
        self.error_cause_type = None
        self.error_errno = None
        self.error_code = None
        # The file's format and the rendered file's counts, once known (from 1.0.9, item 54).
        self.output_format = None
        self.rendered_facts = {}
        # What the check after staging did not find, when it found nothing (from 1.0.9, item 46).
        self.staging_check = None

    def bind(self, claim):
        self.claim = claim

    def record_error(self, error):
        """Keep the failure's class names and OS error number, never its message.

        The output code alone can hide the cause: a local file-system PermissionError and
        a refused conversation or result access both classify as ``output_access_denied``.
        """
        if self.error_type is not None or not isinstance(error, BaseException):
            return
        self.error_type = type(error).__name__
        # The renderer's own code before it is classified: invalid_input and unsupported_content
        # are both invalid_data once classified (from 1.0.9).
        raw_code = getattr(error, "code", None)
        self.error_code = raw_code if type(raw_code) is str and _DIAGNOSTIC_CODE.fullmatch(raw_code) else None
        # The rule a renderer refused the content for, where it names one (from 1.0.2).
        self.error_refusal = closed_render_refusal(
            getattr(error, "detail", None) or getattr(error.__cause__, "detail", None),
        )
        # Which ownership check an abandoned attempt failed (file or run claim, expired or replaced).
        self.error_reason = getattr(error, "reason", None) if isinstance(
            getattr(error, "reason", None), str,
        ) else None
        chain, current = [], error
        while current is not None and len(chain) < 8 and all(current is not seen for seen in chain):
            chain.append(current)
            current = current.__cause__
        if len(chain) > 1:
            self.error_cause_type = type(chain[-1]).__name__
        for item in chain:
            number = getattr(item, "errno", None) if isinstance(item, OSError) else None
            if type(number) is int:
                self.error_errno = number
                break

    def note_missing(self, reason):
        """Keep the transport's closed reason for a staged file that was not found."""
        self.staging_check = reason if type(reason) is str and _DIAGNOSTIC_CODE.fullmatch(reason) else None

    def release_stop(self):
        """Staged bytes are always committed; a later budget overrun is the owner's to report."""
        self.stop = None

    @contextmanager
    def phase(self, name):
        started = self.service.monotonic()
        try:
            yield
        finally:
            elapsed = max(0.0, self.service.monotonic() - started)
            self.phases[name] = self.phases.get(name, 0.0) + elapsed

    def _stop_requested(self):
        if self.stop is None:
            return False
        if not self.stop_observed:
            try:
                self.stop_observed = bool(self.stop())
            except Exception:
                # A failing owner probe is not a render outcome. The claim check that
                # follows fences this attempt on the output's own ownership evidence.
                return False
        return self.stop_observed

    def full(self, operation="render"):
        stopping = self._stop_requested()
        self.full_checks += 1
        # The time the checks around the render take is its own phase (item 54).
        with self.phase("claim_checks"):
            record = self.service._check_claim(self.claim, operation)
        self._last_full = self.service.monotonic()
        lease_expires = parse_time(record["lease"]["expires_at"])
        deadline = parse_time(record["deadline_at"])
        self._due_at = (
            lease_expires - timedelta(seconds=self.store.lease_seconds / 2)
            if lease_expires < deadline else deadline
        )
        if stopping:
            raise OutputStepTimeLimitError()
        return record

    def __call__(self):
        if (
            self._last_full is None
            or self.service.monotonic() - self._last_full >= self.interval
            or self.store.clock() > self._due_at
        ):
            self.full()
        else:
            self.light_checks += 1

    def paced_recheck(self, recheck):
        now = self.service.monotonic()
        if self._last_recheck is not None and now - self._last_recheck < self.interval:
            self.paced_source_rechecks += 1
            return
        self.source_rechecks += 1
        with self.phase("source_checks"):
            recheck()
        self._last_recheck = self.service.monotonic()

    def facts(self, outcome=None, failure=None):
        """Identifier-free timing, check counts and outcome for diagnostics."""
        facts = {f"{name}_ms": int(seconds * 1000) for name, seconds in self.phases.items()}
        facts.update({
            "total_ms": int(max(0.0, self.service.monotonic() - self.started) * 1000),
            "full_checks": self.full_checks,
            "light_checks": self.light_checks,
            "source_rechecks": self.source_rechecks,
            "paced_source_rechecks": self.paced_source_rechecks,
            "stop_observed": self.stop_observed,
        })
        results = getattr(self.service, "results", None)
        if results is not None:
            # Each check reads the conversation once and every run in the result's lineage once.
            facts["result_checks"] = max(0, getattr(results, "checks_made", 0) - self._checks_before[0])
            facts["result_checks_paced"] = max(
                0, getattr(results, "checks_paced", 0) - self._checks_before[1],
            )
        if type(outcome) is dict:
            facts.update({
                "status": outcome.get("state"),
                "output_code": outcome.get("error_code"),
                "output_format": outcome.get("output_format"),
                "size_bytes": outcome.get("size_bytes"),
            })
        else:
            facts.update({
                "status": "raised",
                "output_code": output_failure(failure)[0] if failure is not None else None,
            })
        # The format is known once the request is read, and the size and counts once the file
        # is written, also for an attempt that ends without its file (from 1.0.9, item 54).
        if facts.get("output_format") is None and self.output_format is not None:
            facts["output_format"] = self.output_format
        for name, value in self.rendered_facts.items():
            if facts.get(name) is None:
                facts[name] = value
        if self.staging_check is not None:
            facts["staging_check"] = self.staging_check
        if self.error_type is not None:
            facts.update({
                "error_type": self.error_type,
                "ownership_reason": self.error_reason,
                "error_cause_type": self.error_cause_type,
                "error_errno": self.error_errno,
                "renderer_code": self.error_code,
            })
            refusal = getattr(self, "error_refusal", None)
            if refusal:
                facts["render_rule"] = refusal["rule"]
                # Where the refusal is and its measurements, as counts (from 1.0.9, item 46).
                facts.update(refusal_log_fields(refusal))
                # For the step's owner, which keeps it on the failed step. Not a log field.
                facts[RENDER_REFUSAL_FACT] = refusal
        return facts


class _PacedSource:
    """The renderer's view of its source: frequent rechecks share the attempt's cadence.

    Only the renderer receives this view. The source's own rechecks at the start and end of
    every read, digest verification and the complete-consumption receipt use the real
    source, so a changed or revoked source is still refused before anything is published.
    """

    def __init__(self, source, attempt):
        self._source = source
        self._attempt = attempt

    def recheck(self):
        self._attempt.paced_recheck(self._source.recheck)

    def __getattr__(self, name):
        if name in {"_source", "_attempt"}:
            raise AttributeError(name)
        return getattr(self._source, name)


class OrchestrationRenderingService:
    """One actor/conversation, no implicit source resolution or client construction.

    ``authorize_execution(record, operation=...)`` must revalidate current
    capabilities and the approved server-owned render/source admission. It must
    raise on denial (or return False); it never receives a browser source path.
    Operations are admit/render/prepare/commit/retry/read/publication.
    """

    def __init__(
        self, store, results, transport, *, authorize_execution,
        max_output_bytes, limits=None, office_limits=None, image_resolver=None,
        image_asset_reader=None, document_bytes_reader=None, document_transform_source_reader=None,
        renderer=build_generated_file_export,
        jitter=random.random, full_check_interval=RENDER_FULL_CHECK_INTERVAL_SECONDS, monotonic=time.monotonic,
    ):
        if (
            not isinstance(store, OrchestrationOutputStore)
            or not isinstance(results, OrchestrationResults)
            or not isinstance(transport, OrchestrationArtifactTransport)
            or not callable(authorize_execution) or not callable(renderer) or not callable(jitter)
            or not callable(monotonic)
            or results.access.user_id != store.user_id
            or results.access.conversation_id != store.conversation_id
            or (image_asset_reader is not None and not callable(image_asset_reader))
            or (document_bytes_reader is not None and not callable(document_bytes_reader))
            or (document_transform_source_reader is not None and not callable(document_transform_source_reader))
        ):
            raise OutputError("output_service_required")
        if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= MAX_OUTPUT_BYTES:
            raise OutputError("output_limit_invalid")
        if limits is not None and type(limits) is not GeneratedFileExportLimits:
            raise OutputError("output_limit_invalid")
        if (
            type(full_check_interval) not in (int, float)
            or not math.isfinite(full_check_interval) or full_check_interval <= 0
        ):
            raise OutputError("output_limit_invalid")
        self.store = store
        self.results = results
        self.transport = transport
        self.authorize_execution = authorize_execution
        self.max_output_bytes = max_output_bytes
        self.limits = limits or GeneratedFileExportLimits()
        self.office_limits = office_limits
        self.image_resolver = image_resolver
        # ``image_asset_reader(asset)`` returns the stored bytes of one retained generated
        # image descriptor; the owner supplies it. The service decides which images a file
        # may contain and verifies every byte it is given.
        self.image_asset_reader = image_asset_reader
        # ``document_bytes_reader(source)`` returns one workspace document's current bytes with
        # the actor's access; the owner supplies it. Only a merged file's own sources are read.
        self.document_bytes_reader = document_bytes_reader
        # The retained inspection binds which document/artifact this callback may read.
        # The owning source resolver must still authorize its exact identity at each read.
        self.document_transform_source_reader = document_transform_source_reader
        self.renderer = renderer
        self.jitter = jitter
        self.full_check_interval = full_check_interval
        self.monotonic = monotonic

    def _image_resolver_for(self, record, entry):
        """Resolve only the generated images the rendered source was prepared from.

        The source's own retained lineage names them: a file can embed an image only when
        its prepared content consumed that image as an input, under the same owner and
        conversation, and only with the exact bytes the image step retained.
        """
        if not entry.rich_media:
            return None
        if self.image_asset_reader is None:
            # A transformation may not bypass retained generate_image lineage with a
            # generic resolver; unsupported optional edits are reported by the core.
            return None if record["render_spec"].get("profile") == DOCUMENT_TRANSFORM_PROFILE else self.image_resolver
        source = ResultRef.from_dict(record["source_ref"])
        cache = {}

        def images():
            if "lineage" not in cache:
                try:
                    reader = self.results.open_result(
                        source, require_current_sources=record["render_spec"]["require_current_sources"],
                    )
                    cache["lineage"] = _generated_image_parents(reader.upstream_references())
                except Exception as exc:
                    _raise_source_read_failure(exc)
                    raise
            return cache["lineage"]

        return self._generated_image_resolver(images)

    def _prepared_image_resolver(self, image_sources, entry):
        """The images prepared content may embed: those its author was given as inputs.

        The same choice as ``_image_resolver_for`` makes for the kept content, whose lineage
        is those inputs (from 1.0.9).
        """
        if not entry.rich_media:
            return None
        if self.image_asset_reader is None:
            return self.image_resolver
        parents = _generated_image_parents(image_sources)
        return self._generated_image_resolver(lambda: parents)

    def check_prepared_report(
        self, text, *, source_kind, export_request, image_sources=(), check=None, phase=None,
    ):
        """Render prepared text as its Word or PDF file will be rendered, and discard the file.

        Items 53 and 90 (from 1.0.9). The render step's own renderer, request, limits and
        image resolution, so content is held to the file's rules, its layout included, before
        it is kept. Returns the rendered file's size and counts. A refusal raises as it would
        when the file step renders the kept content.
        """
        source = _PreparedTextSource(source_kind, text)
        entry = resolve_generated_file_export_format(export_request, source.kind)
        rendered = self.renderer(
            source=source, export_request=export_request, max_output_bytes=self.max_output_bytes,
            check=check, limits=self.limits, office_limits=self.office_limits,
            image_resolver=self._prepared_image_resolver(image_sources, entry), phase=phase,
        )
        with ClosingExportResource(rendered):
            return _rendered_counts(rendered)

    def _generated_image_resolver(self, images):
        """``asset:<id>`` to the rendition a document embeds, for the images ``images()`` names.

        One resolver for the render and for the check of prepared content (from 1.0.9), so an
        image is read, verified and fitted to the renderer's limits the same way at both.
        """
        # The Office stack loads lazily; its limits decide what an embedded image may be.
        from functions_office_file_renderers import OfficeRenderLimits

        office_limits = self.office_limits or OfficeRenderLimits()

        def resolve(reference):
            asset_id = reference[len("asset:"):] if type(reference) is str and reference.startswith("asset:") else None
            parent = images().get(asset_id) if asset_id else None
            if parent is None:
                raise OutputUnavailableError("output_source_unavailable")
            try:
                reader = self.results.open_result(parent, require_current_sources=True)
                asset = validate_image_asset_value(reader.read_value())
                if asset["asset_id"] != asset_id:
                    raise OutputUnavailableError("output_source_changed")
                content = self.image_asset_reader(deepcopy(asset))
                reader.recheck()
            except Exception as exc:
                _raise_source_read_failure(exc)
                raise
            if (
                type(content) is not bytes or len(content) != asset["size_bytes"]
                or hashlib.sha256(content).hexdigest() != asset["content_sha256"]
            ):
                raise OutputUnavailableError("output_source_changed")
            # The exact retained bytes are verified above; the file embeds their rendition.
            # Every image the source consumed shares the renderer's total pixel budget.
            return document_image_bytes(
                content, max_bytes=office_limits.max_image_bytes,
                max_pixels=min(
                    office_limits.max_image_pixels,
                    office_limits.max_total_image_pixels // max(1, len(images())),
                ),
            )

        return resolve

    def _document_reader_for(self, record):
        """Read only the original files a merged file was assembled from, as they are now.

        The merge result's own lineage names them, and any other document is refused. A retained
        result takes its access from its conversation and run, but a merged file is assembled from
        these files when it renders, so each one is read through the owner's reader with the
        actor's current access, and the result's producer chain is checked again after every read.
        The renderer delivers the file only if it assembles to the checked bytes.
        """
        if self.document_bytes_reader is None or record["render_spec"].get("profile") != ASSEMBLED_DOCUMENT_PROFILE:
            return None
        source = ResultRef.from_dict(record["source_ref"])
        cache = {}

        def documents():
            if "documents" not in cache:
                try:
                    reader = self.results.open_result(source, require_current_sources=True)
                    lineage = reader.lineage_sources()
                except Exception as exc:
                    _raise_source_read_failure(exc)
                    raise
                by_id = {item.get("document_id"): item for item in lineage if type(item) is dict}
                if len(by_id) != len(lineage):
                    raise OutputUnavailableError("output_source_unavailable")
                cache.update(reader=reader, documents=by_id)
            return cache["documents"]

        def read(document_id):
            snapshot = documents().get(document_id) if type(document_id) is str else None
            if snapshot is None:
                raise OutputUnavailableError("output_source_unavailable")
            try:
                content = self.document_bytes_reader(deepcopy(snapshot))
                cache["reader"].recheck()
            except Exception as exc:
                # A storage fault while reading a file stays retryable; a revoked or held file doesn't.
                _raise_source_read_failure(exc)
                raise
            if type(content) is not bytes:
                raise OutputUnavailableError("output_source_unavailable")
            return content

        return read

    def _document_transform_source_reader_for(self, record):
        """Bind native reads to an immutable retained document_inspect input, not model ids."""
        if record["render_spec"].get("profile") != DOCUMENT_TRANSFORM_PROFILE:
            return None
        if self.document_transform_source_reader is None:
            raise OutputError("output_source_configuration_invalid")
        source = ResultRef.from_dict(record["source_ref"])

        def read(handle):
            try:
                reader = self.results.open_result(source, require_current_sources=True)
                try:
                    prepared = validate_document_transform(reader.read_value())
                except DocumentTransformError as exc:
                    raise OutputError("output_invalid_result") from exc
                if (
                    prepared["output_format"] != record["render_spec"]["output_format"]
                    or handle != prepared["reference"]["handle"]
                ):
                    raise OutputUnavailableError("output_source_changed")
                inspection_readers = []
                for parent in reader.upstream_references():
                    if (
                        parent.kind != "structured-v1" or parent.output_name != "inspection"
                        or parent.producer.capability_id != "document_inspect"
                    ):
                        continue
                    inspection_reader = self.results.open_result(parent, require_current_sources=True)
                    inspection = inspection_reader.read_value()
                    if (
                        type(inspection) is dict and inspection.get("version") == DOCUMENT_INSPECTION_VERSION
                        and inspection.get("output_format") == prepared["output_format"]
                        and inspection.get("reference") == prepared["reference"]
                    ):
                        inspection_readers.append(inspection_reader)
                if not inspection_readers:
                    raise OutputUnavailableError("output_source_changed")
                content = self.document_transform_source_reader(deepcopy(prepared["reference"]["handle"]))
                reader.recheck()
                for inspection_reader in inspection_readers:
                    inspection_reader.recheck()
            except Exception as exc:
                _raise_source_read_failure(exc)
                raise
            if type(content) is not bytes:
                raise OutputUnavailableError("output_source_unavailable")
            if hashlib.sha256(content).hexdigest() != prepared["reference"]["content_sha256"]:
                raise OutputUnavailableError("output_source_changed")
            return content

        return read

    @staticmethod
    def _read_metadata(read, *args, **kwargs):
        """A metadata I/O permission fault is not a source-access decision."""
        try:
            return read(*args, **kwargs)
        except PermissionError as exc:
            if type(exc) is not PermissionError:
                raise
            raise OutputStorageError() from exc

    def _authorize(self, record, operation):
        """Check the output's run, its capability and its source result, now.

        The reader returned was opened by this call, which checked the result and everything it
        was prepared from. Callers used to check it a second time at once; nothing can have
        changed between the two that the second would see and the first would not.
        """
        live = operation in {"admit", "render", "prepare", "commit", "retry"}
        self._read_metadata(self.store.current_run, record, live=live)
        if record.get("deleted_at") or record["state"] == "cancelled":
            raise OutputUnavailableError("output_deleted" if record.get("deleted_at") else "output_cancelled")
        try:
            if self.authorize_execution(deepcopy(record), operation=operation) is False:
                raise OutputUnavailableError("output_capability_disabled")
            reference = ResultRef.from_dict(record["source_ref"])
            return self.results.open_result(
                reference, require_current_sources=record["render_spec"]["require_current_sources"],
                allow_partial=narrative_result_ready(reference, profile=record["render_spec"]["profile"]),
            )
        except Exception as exc:
            _raise_source_read_failure(exc)
            raise

    def ensure_output(
        self, *, producer, source_ref, export_request, file_name,
        approved_work_id, deadline_at, require_current_sources=True,
    ):
        if type(source_ref) is not ResultRef or type(export_request) is not GeneratedFileExportRequest:
            raise OutputError("output_binding_invalid")
        if type(require_current_sources) is not bool:
            raise OutputError("output_binding_invalid")
        source = open_orchestration_export_source(
            self.results, source_ref, columns=export_request.columns,
            require_current_sources=require_current_sources,
            profile=export_request.profile,
        )
        entry = resolve_generated_file_export_format(export_request, source.kind)
        request = asdict(export_request)
        request["output_format"] = entry.format_id
        if request["columns"] is not None:
            request["columns"] = list(request["columns"])
        spec = {
            **request, "renderer_id": entry.renderer_id, "renderer_version": entry.renderer_version,
            "require_current_sources": require_current_sources,
            "max_output_bytes": self.max_output_bytes, "limits": asdict(self.limits),
        }
        record = self.store.ensure(
            producer=producer, source_ref=source_ref, render_spec=spec,
            file_name=_file_name(file_name, orchestration_artifact_file_extensions(entry.format_id)),
            approved_work_id=approved_work_id, deadline_at=deadline_at,
            check=self._authorize,
        )
        return public_output(record)

    def _check_claim(self, claim, operation="render"):
        record = self.store.owned(claim)
        self._authorize(record, operation)
        remaining = (parse_time(record["lease"]["expires_at"]) - self.store.clock()).total_seconds()
        if remaining < self.store.lease_seconds / 2:
            record = self.store.renew(claim)
        return record

    def _read_record(self, output_id):
        return self._read_record_state(self._read_metadata(self.store.get, output_id))

    def _authorize_read_record(self, record):
        self._authorize(record, "read")
        if record["state"] == "completed" and self._read_metadata(
            self.transport.message, record, committed=True,
        ) is None:
            raise OutputUnavailableError("output_artifact_missing")
        return record

    def _pending_deadline_exceeded(self, record):
        return (
            record["state"] in {"waiting", "rendering", "retry_scheduled"}
            or (record["state"] == "failed" and record["can_retry"])
        ) and parse_time(record["deadline_at"]) <= self.store.clock()

    def _read_record_state(self, record):
        record = self._authorize_read_record(record)
        if self._pending_deadline_exceeded(record):
            record = self.store.fail(
                record["id"], code="output_deadline_exceeded", retryable=False,
            )
        elif file_wait_limit_reached(record, self.store.clock(), lease_seconds=self.store.lease_seconds):
            # Past the limit by its own record. Whether its run holds it is decided where the
            # failure would be written (from 1.0.42).
            record = self._fail_unattended(record)
        return record

    def _fail_unattended(self, record):
        """Fail a pending file that nothing, nor its run, has held for two of its leases.

        From 1.0.19: before, its run waited on it until the run's deadline (49 minutes on
        0.261.514). From 1.0.42 a live execution lease on the file's run holds the file too,
        since the scheduler cannot make the attempt while the run is held: in run 16 a Word file
        was failed while its run was still checking a parallel step's answer. The rule is
        applied to the file and its run as the failure's write reads them, and that write is
        conditional on both, so a claim of either made meanwhile keeps the file.
        """
        decided = {}

        def unattended(current, run):
            decided.clear()
            now = self.store.clock()
            if not output_wait_limit_reached(current, now, run=run, lease_seconds=self.store.lease_seconds):
                return False
            decided["facts"] = output_wait_facts(
                current, now, run=run, lease_seconds=self.store.lease_seconds,
            )
            return True

        try:
            failed = self.store.fail(
                record["id"], code=OUTPUT_WAIT_LIMIT_CODE, retryable=False, admit=unattended,
            )
        except OutputConflictError:
            # Changed on every try: something is working on it after all.
            return record
        if failed.get("error_code") == OUTPUT_WAIT_LIMIT_CODE and decided:
            # Recorded by the read whose write failed it, once.
            log_output_wait(STAGE_WAIT_LIMIT, decided["facts"], level=logging.WARNING)
        return failed

    def read(self, output_id):
        return public_output(self._read_record(output_id))

    def _public_records(self, run_id):
        for candidate in self._read_metadata(self.store.list_outputs, run_id):
            try:
                record = self._read_record(candidate["id"])
            except _SOURCE_READ_FAILURES as exc:
                code = _source_visibility_code(exc)
                if code is None:
                    raise
                yield public_output(candidate, unavailable_code=code), None
            else:
                yield public_output(record), record

    def list_public_outputs(self, run_id):
        """Current per-file state; one unavailable file cannot hide its siblings."""
        return [projection for projection, _ in self._public_records(run_id)]

    def public_outputs_and_artifacts(self, run_id):
        """Current per-file state and the committed files' cards, from one read of each file.

        The page reads a run's detail every few seconds while files are pending. That read
        asked for the two lists one after the other, and each list read and authorized every
        file again: about three seconds a file, up to 27 seconds for three, which is longer
        than the page waits for an answer (run 12: 730 of 732 slow run reads spent their
        time here). The same check of the same file in the same request, made once.

        The files are authorized inside one bounded read of the result service
        (``read_operation``). Files of one run are made from the same earlier results, and
        each file's check walked that whole chain again, twice. Inside the bounded read a
        manifest is loaded once and a chain is checked once, however many files share it,
        and when the read ends everything it relied on is checked again with fresh
        authority. Nothing is remembered from one poll to the next, so access that is
        withdrawn is refused on the next read exactly as before. A file past its deadline
        is closed after the bounded read, which never spans a write.
        """
        read = []
        candidates = self._read_metadata(self.store.list_outputs, run_id)
        with self.results.read_operation():
            for candidate in candidates:
                try:
                    record = self._authorize_read_record(self._read_metadata(self.store.get, candidate["id"]))
                except _SOURCE_READ_FAILURES as exc:
                    code = _source_visibility_code(exc)
                    if code is None:
                        raise
                    read.append((candidate, None, code))
                else:
                    read.append((candidate, record, None))
        outputs, artifacts = [], []
        for candidate, record, code in read:
            if record is None:
                # One unavailable file does not hide its siblings.
                outputs.append(public_output(candidate, unavailable_code=code))
                continue
            if self._pending_deadline_exceeded(record):
                record = self.store.fail(record["id"], code="output_deadline_exceeded", retryable=False)
            projection = public_output(record)
            outputs.append(projection)
            if projection["available"] and record["state"] == "completed":
                artifacts.append(committed_artifact_card(record))
        return outputs, artifacts

    def claim_due(self, output_id, *, worker_id=None):
        record = self.store.get(output_id)
        if record["state"] in {"completed", "cancelled", "failed"}:
            return None
        return self.store.claim_due(
            output_id, worker_id=worker_id or f"render-{uuid.uuid4().hex}",
            check=lambda current: self._authorize(current, "render"),
        )

    def _retry_delay(self, record, exc):
        base = min(30.0, float(2 ** (record["automatic_attempts"] - 1)))
        noise = self.jitter()
        if type(noise) not in (int, float) or not math.isfinite(noise) or not 0 <= noise <= 1:
            raise OutputError("output_retry_invalid")
        delay = base + noise * min(base / 4, 5)
        advice = getattr(exc, "retry_after", None)
        if advice is None:
            headers = getattr(exc, "headers", None) or {}
            advice = headers.get("Retry-After") or headers.get("retry-after")
        if advice is not None and not isinstance(advice, bool):
            try:
                seconds = float(advice)
            except (TypeError, ValueError):
                seconds = 0
            if math.isfinite(seconds) and 0 <= seconds <= 300:
                delay = max(delay, seconds)
        return min(delay, 300)

    def _commit(self, claim):
        record = self._check_claim(claim, "commit")
        # The commit is one call that cannot renew its lease while it runs, so it starts with
        # a whole one (from 0.261.524). ``_check_claim`` renews only below half a lease: a
        # commit that began with 61 of 120 seconds left and took 95 lost its lease, was
        # refused as a conflict with the file already written, and its run then waited on
        # that output until the run's own deadline, 49 minutes later.
        record = self.store.renew(claim)
        committed = self.store.commit(
            claim, intent_id=record["intent"]["intent_id"],
            check=lambda current: self._authorize(current, "commit"),
        )
        self._authorize(committed, "read")
        announce_generated_file_ready(
            committed["user_id"], committed["conversation_id"],
            committed["committed_intent"]["artifact"]["artifact_message_id"],
        )
        return public_output(committed)

    def _verify_rendered(self, rendered, source, record, check):
        request = _request(record["render_spec"])
        entry = resolve_generated_file_export_format(request, source.kind)
        if (
            type(rendered) is not GeneratedFileExportStream
            or rendered.output_format != entry.format_id or rendered.media_type != entry.media_type
            or rendered.file_extension != entry.file_extension or rendered.profile != request.profile
            or rendered.source_kind != source.kind
            or type(rendered.size_bytes) is not int or rendered.size_bytes < 0
            or rendered.size_bytes > min(self.max_output_bytes, record["render_spec"]["max_output_bytes"])
            or type(rendered.record_count) is not int
            or rendered.record_count != (source.record_count if source.kind == "records" else 0)
            or rendered.character_count != (
                source.character_count if source.kind in {"text", "markdown"} else None
            )
            or (
                rendered.size_bytes == 0 and not (
                    entry.format_id in {"txt", "md"} and request.profile == "prepared_text_v1"
                    and rendered.character_count == 0
                )
            )
        ):
            raise OutputError("output_render_contract_invalid")
        source.require_complete_consumption()
        stream = rendered.file_content
        stream.seek(0)
        digest, size = hashlib.sha256(), 0
        while True:
            check()
            block = stream.read(64 * 1024)
            if not block:
                break
            if type(block) is not bytes:
                raise OutputError("output_render_contract_invalid")
            size += len(block)
            if size > rendered.size_bytes:
                raise OutputError("output_digest_mismatch")
            digest.update(block)
        if size != rendered.size_bytes or digest.hexdigest() != rendered.content_sha256:
            raise OutputError("output_digest_mismatch")
        stream.seek(0)
        source.require_complete_consumption()
        check()

    def _observe_output(self, output_id):
        current = self.store.get(output_id)
        return public_output(current) if current["state"] == "cancelled" else self.read(output_id)

    def _record_failure(self, output_id, exc, claim, *, skip_commit_reconciliation=False):
        record = self.store.get(output_id)
        if record["state"] == "completed":
            return self.read(output_id)
        if record["state"] == "cancelled":
            return public_output(record)
        if isinstance(exc, OutputConflictError):
            if (
                claim is not None and (record.get("lease") or {}).get("token") == claim.token
                and parse_time(record["deadline_at"]) <= self.store.clock()
            ):
                stopped = self.store.cancel(output_id, code="output_deadline_exceeded")
                return public_output(stopped)
            return self._observe_output(output_id)
        code, retryable = output_failure(exc)
        if code in _STOP_CODES:
            # An owner stop may close an expired lease, but never advances a live
            # replacement worker. The run's own cancellation/deletion fence wins.
            if claim is not None:
                lease = record.get("lease") or {}
                if lease.get("token") != claim.token:
                    return self._observe_output(output_id)
            try:
                cancelled = self.store.cancel(output_id, code=code)
            except OutputUnavailableError:
                raise OutputUnavailableError(code) from exc
            return public_output(cancelled)
        if retryable and claim is not None and record.get("intent") and not skip_commit_reconciliation:
            # A transport/commit timeout is not evidence of failure. If the
            # authoritative read is also unavailable, leave the attempt leased
            # for recovery instead of admitting another automatic attempt.
            try:
                self._check_claim(claim, "prepare")
                ready = self.transport.reconcile(
                    record, check=lambda: self._check_claim(claim, "prepare"),
                )
                if ready:
                    return self._commit(claim)
            except OutputConflictError:
                return self._observe_output(output_id)
            except Exception as recovery_error:
                # The authoritative row, not an unavailable blob response,
                # decides whether another admitted attempt is safe.
                current = self.store.get(output_id)
                if current["state"] == "completed":
                    return self.read(output_id)
                recovery_code, recovery_retryable = output_failure(recovery_error)
                code, retryable = recovery_code, recovery_retryable
                exc = recovery_error
        if code in _STOP_CODES:
            current = self.store.get(output_id)
            if claim is not None and (current.get("lease") or {}).get("token") != claim.token:
                return self._observe_output(output_id)
            return public_output(self.store.cancel(output_id, code=code))
        if claim is not None:
            current = self.store.get(output_id)
            lease = current.get("lease") or {}
            if lease.get("token") != claim.token:
                return self._observe_output(output_id)
            if parse_time(lease["expires_at"]) <= self.store.clock():
                if parse_time(current["deadline_at"]) <= self.store.clock():
                    stopped = self.store.cancel(output_id, code="output_deadline_exceeded")
                    return public_output(stopped)
                return self._observe_output(output_id)
        delay = self._retry_delay(record, exc) if retryable else 0
        try:
            failed = self.store.fail(
                output_id, code=code, retryable=retryable, retry_delay=delay, claim=claim,
            )
        except OutputConflictError:
            return self._observe_output(output_id)
        if isinstance(failed, dict):
            # Why a file attempt ended without its file and what happens next (from
            # 0.261.540). A run waited 24 minutes on a file marked for automatic retry
            # (run 10, OIG-09) and no record said which attempt failed, why, or when the
            # next was due.
            # Imported here: this module loads without the application's owners.
            import logging
            from functions_appinsights import log_event, workflow_log_context

            producer = failed.get("producer") if isinstance(failed.get("producer"), dict) else {}
            log_event(
                "[ORCHESTRATION_OUTPUT] A file attempt ended without its file.",
                level=logging.WARNING,
                extra={
                    **workflow_log_context(
                        run_id=producer.get("run_id"), conversation_id=producer.get("conversation_id"),
                        step_id=producer.get("step_id"),
                    ),
                    "stage": "file_attempt", "output_code": code, "retryable": retryable,
                    "output_state": failed.get("state"), "retry_delay_seconds": delay,
                    "attempt_count": failed.get("attempt_count"),
                    "automatic_attempts": failed.get("automatic_attempts"),
                    "error_type": type(exc).__name__,
                },
            )
        return public_output(
            failed, unavailable_code=code if code in OUTPUT_UNAVAILABLE_MESSAGES else None,
            withhold_details=external_authority_failure(exc) is not None or (
                isinstance(exc, ScreeningError) and not isinstance(exc, DocumentHeldError)
            ),
        )

    def _stage(self, claim, record, stream, *, check):
        intent_id = record["intent"]["intent_id"]
        staged = self.store.register_staging(claim, intent_id)
        try:
            self.transport.stage(staged, stream, check=check)
        except Exception:
            self.store.rearm_staging_cleanup(claim, intent_id)
            raise
        self.store.rearm_staging_cleanup(claim, intent_id)

    def render_attempt(self, output_id, *, claim=None, worker_id=None, stop=None, observe=None):
        """Run at most one admitted attempt; duplicate/live workers only observe.

        ``stop()`` is the owning step's stop probe. Once it reports a stop before the file
        is staged, the attempt ends as a non-retryable ``output_step_time_limit`` failure
        unless the claim check reports a more specific stop. ``observe(facts)`` receives the
        identifier-free timing and check counts of a claimed attempt.
        """
        if (stop is not None and not callable(stop)) or (observe is not None and not callable(observe)):
            raise OutputError("output_service_required")
        attempt = _RenderAttempt(self, stop=stop)
        outcome = failure = None
        try:
            # Publishing the file rechecks its sources with this service's identity, not a
            # fresh service's, so a signed-in execution can publish what it rendered.
            with render_attempt_scope(self):
                outcome = self._render_attempt(output_id, claim, worker_id, attempt)
            return outcome
        except Exception as exc:
            failure = exc
            attempt.record_error(exc)
            raise
        finally:
            if observe is not None and attempt.claim is not None:
                try:
                    observe(attempt.facts(outcome, failure))
                except Exception:
                    # Diagnostics never change the attempt's durable outcome.
                    pass

    def _render_attempt(self, output_id, claim, worker_id, attempt):
        record = self.store.get(output_id)
        if record["state"] in {"completed", "failed"}:
            return self.read(output_id)
        if record["state"] == "cancelled":
            return public_output(record)
        skip_commit_reconciliation = False
        observing = False
        try:
            claim = claim or self.claim_due(output_id, worker_id=worker_id)
            if claim is None:
                observing = True
                return self.read(output_id)
            attempt.bind(claim)
            record = attempt.full()
            check = attempt
            if claim.recovering:
                skip_commit_reconciliation = True
                if record.get("intent"):
                    self.transport.reconcile(record, check=check)
                interrupted = RenderInterruptedError()
                return self._record_failure(
                    output_id, interrupted, claim, skip_commit_reconciliation=True,
                )
            if record.get("intent"):
                with attempt.phase("stage"):
                    recovered = self.transport.reconcile(
                        record, check=check, restore_message=True,
                        stage=lambda current, stream, **checks: self._stage(claim, current, stream, **checks),
                    )
                if recovered:
                    skip_commit_reconciliation = True
                    attempt.release_stop()
                    with attempt.phase("commit"):
                        return self._commit(claim)
            attempt.output_format = record["render_spec"].get("output_format")
            with attempt.phase("source_open"):
                source = open_orchestration_export_source(
                    self.results, ResultRef.from_dict(record["source_ref"]),
                    columns=record["render_spec"]["columns"],
                    max_value_bytes=min(
                        self.limits.max_value_bytes, record["render_spec"]["limits"]["max_value_bytes"],
                    ),
                    require_current_sources=record["render_spec"]["require_current_sources"],
                    profile=record["render_spec"]["profile"],
                )
            request = _request(record["render_spec"])
            entry = resolve_generated_file_export_format(request, source.kind)
            if (
                entry.renderer_id != record["render_spec"]["renderer_id"]
                or entry.renderer_version != record["render_spec"]["renderer_version"]
            ):
                raise OutputError("output_renderer_changed")
            bounded_limits = GeneratedFileExportLimits(**{
                name: min(value, record["render_spec"]["limits"][name])
                for name, value in asdict(self.limits).items()
            })
            with attempt.phase("render"):
                # The renderer times its own parts as phases of this attempt (item 54).
                rendered = self.renderer(
                    source=_PacedSource(source, attempt), export_request=request,
                    max_output_bytes=min(self.max_output_bytes, record["render_spec"]["max_output_bytes"]),
                    check=check, limits=bounded_limits, office_limits=self.office_limits,
                    image_resolver=self._image_resolver_for(record, entry),
                    **({"document_reader": reader} if (reader := self._document_reader_for(record)) else {}),
                    **(
                        {"document_transform_source_reader": reader}
                        if (reader := self._document_transform_source_reader_for(record)) else {}
                    ),
                    phase=attempt.phase,
                )
            with ClosingExportResource(rendered):
                attempt.rendered_facts = _rendered_counts(rendered)
                with attempt.phase("verify"):
                    self._verify_rendered(rendered, source, record, check)
                descriptor = self.transport.descriptor(record, rendered)
                # The last stop consultation and full claim check before anything is staged.
                attempt.full()
                with attempt.phase("intent"):
                    prepared = self.store.prepare_intent(
                        claim, descriptor, check=lambda current: self._authorize(current, "prepare"),
                        **(
                            {"renderer_metadata": rendered.metadata}
                            if request.profile == DOCUMENT_TRANSFORM_PROFILE else {}
                        ),
                    )
                with attempt.phase("stage"):
                    self._stage(claim, prepared, rendered.file_content, check=check)
                attempt.release_stop()
                source.require_complete_consumption()
                with attempt.phase("reconcile"):
                    staged = self.transport.reconcile(prepared, check=check, missing=attempt.note_missing)
                if not staged:
                    raise OutputError("output_artifact_missing")
                skip_commit_reconciliation = True
                with attempt.phase("commit"):
                    return self._commit(claim)
        except Exception as exc:
            if observing:
                raise
            attempt.record_error(exc)
            return self._record_failure(
                output_id, exc, claim, skip_commit_reconciliation=skip_commit_reconciliation,
            )

    def reconcile(self, output_id, *, worker_id=None):
        record = self.store.get(output_id)
        cleaning_failure = record["state"] == "failed" and not record["retryable"]
        if record.get("cleanup_pending") and (
            record["state"] in {"cancelled", "completed"} or cleaning_failure
        ):
            self.transport.cleanup(record)
            record = self.store.cleanup_finished(
                output_id, generation=record.get("cleanup_generation", 0),
            )
        if record["state"] == "cancelled" or cleaning_failure:
            return public_output(record)
        try:
            self._authorize(record, "read")
        except Exception as exc:
            # A file left rendering whose inputs can no longer be authorized here is closed
            # with that reason (from 0.261.546). Before, the refusal was raised before the
            # file could be closed, so it stayed rendering and was selected again on every
            # scheduler tick: one run was retried every 30 seconds for over an hour.
            if record["state"] != "rendering" or output_failure(exc)[1]:
                raise
            return self._record_failure(output_id, exc, None)
        if record["state"] == "completed":
            ready = self.transport.reconcile(
                record, committed=True,
                check=lambda: self._authorize(self.store.get(output_id), "read"),
            )
            if not ready:
                raise OutputUnavailableError("output_artifact_missing")
            return public_output(record)
        if record["state"] != "rendering":
            return public_output(record)
        claim = self.store.claim_due(
            output_id, worker_id=worker_id or f"reconcile-{uuid.uuid4().hex}",
            reconcile_only=bool(record.get("intent")),
        )
        if claim is None:
            return public_output(self.store.get(output_id))
        try:
            record = self._check_claim(claim, "prepare")
            self.transport.reconcile(
                record, check=lambda: self._check_claim(claim, "prepare"),
            )
            if claim.recovering:
                return self._record_failure(
                    output_id, TimeoutError("The render worker stopped."), claim,
                    skip_commit_reconciliation=True,
                )
            return public_output(self.store.release_reconciliation(claim))
        except Exception as exc:
            return self._record_failure(
                output_id, exc, claim, skip_commit_reconciliation=claim.recovering,
            )

    def manual_retry(self, output_id, request_id):
        # This also checks for a prior completed manifest before reserving a new
        # manual attempt. It never resets or restarts the automatic cycle.
        self.reconcile(output_id)
        record = self.store.get(output_id)
        self._authorize(record, "retry" if record["state"] != "completed" else "read")
        if record["state"] == "completed":
            return public_output(record)
        saved = self.store.manual_retry(
            output_id, request_id, check=lambda current: self._authorize(current, "retry"),
        )
        return public_output(saved)

    def cancel(self, output_id, *, deleted=False):
        record = self.store.cancel(output_id, deleted=deleted)
        if record["state"] == "cancelled" and record.get("cleanup_pending"):
            self.transport.cleanup(record)
            record = self.store.cleanup_finished(
                output_id, generation=record.get("cleanup_generation", 0),
            )
        return public_output(record)

    def authorize_binding(self, value, *, require_ready=True, for_publication=False):
        binding = validate_orchestration_artifact_binding(value)
        record = self.store.get(binding["output_id"])
        descriptor = record.get("committed_intent") if require_ready else record.get("intent")
        if (
            descriptor is None or binding != binding_for_intent(record, descriptor)
            or (require_ready and record["state"] != "completed")
            or (not require_ready and record["state"] != "rendering")
        ):
            raise OutputUnavailableError("output_not_committed")
        self.transport.validate_descriptor(record, descriptor)
        if not require_ready:
            lease = record.get("lease") or {}
            if not lease.get("token") or parse_time(lease["expires_at"]) <= self.store.clock():
                raise OutputUnavailableError("output_ownership_lost")
            self.store.owned(OutputClaim(
                record["id"], lease["token"], record["attempt_count"],
                lease["generation"], "rendering",
            ))
        reader = self._authorize(
            record, "prepare" if not require_ready else "publication" if for_publication else "read",
        )
        return {
            "binding": binding, "descriptor": deepcopy(descriptor), "source": reader,
            "idempotency_key": descriptor["idempotency_key"],
            "output_format": descriptor["output_format"],
        }

    def authorize_cleanup(self, value):
        binding = validate_orchestration_artifact_binding(value)
        record = self.store.get(binding["output_id"])
        self.store.current_run(record, stopping=True)
        matches = [item for item in record["intents"] if item["intent_id"] == binding["intent_id"]]
        if (
            len(matches) != 1 or binding_for_intent(record, matches[0]) != binding
            or (
                not (
                    record["state"] == "cancelled"
                    or (record["state"] == "failed" and not record["retryable"])
                )
                and (
                    (record.get("intent") or {}).get("intent_id") == binding["intent_id"]
                    or (record.get("committed_intent") or {}).get("intent_id") == binding["intent_id"]
                )
            )
        ):
            raise OutputUnavailableError("output_cleanup_denied")
        self.transport.validate_descriptor(record, matches[0])
        return {"binding": binding, "descriptor": deepcopy(matches[0])}

    def invalidate_artifact(self, value, artifact):
        binding = validate_orchestration_artifact_binding(value)
        record = self.store.get(binding["output_id"])
        matches = [item for item in record["intents"] if item["intent_id"] == binding["intent_id"]]
        if len(matches) != 1 or binding_for_intent(record, matches[0]) != binding:
            raise OutputUnavailableError("output_binding_invalid")
        assert_artifact_matches(artifact, binding, matches[0])
        return self.store.cancel(record["id"], deleted=True)

    def withdraw(self, run_id, step_ids):
        """Remove the files these steps of a run made, when what they were written from is gone."""
        withdrawn = 0
        for record in self.store.list_outputs(run_id):
            if record["producer"]["step_id"] in step_ids and not record.get("deleted_at"):
                self.store.cancel(record["id"], deleted=True)
                withdrawn += 1
        return withdrawn

    def committed_artifacts(self, run_id):
        return [
            committed_artifact_card(record)
            for projection, record in self._public_records(run_id)
            if record is not None and projection["available"] and record["state"] == "completed"
        ]

    @contextmanager
    def open_download(self, output_id):
        record = self.store.get(output_id)
        if record["state"] != "completed":
            raise OutputUnavailableError("output_not_committed")
        self._authorize(record, "read")
        artifact = self.transport.message(record, committed=True)
        if artifact is None:
            raise OutputUnavailableError("output_artifact_missing")

        def check():
            current = self.store.get(output_id)
            self.authorize_binding(binding_for_intent(record, record["committed_intent"]))
            if current["committed_intent"] != record["committed_intent"]:
                raise OutputUnavailableError("output_artifact_mismatch")

        with self.transport.open_stream(artifact, check=check) as stream:
            yield stream


def render_diagnostic(exc, *, attempted):
    """What ended a file step, for the step owner's log only: a type and a closed code.

    ``attempted`` says whether an output record existed, so a failure before any render attempt
    is told apart from one during it. Never saved with the step and never shown.
    """
    code = getattr(exc, "code", None)
    return {
        "error_type": type(exc).__name__,
        "error_code": code if type(code) is str and _DIAGNOSTIC_CODE.fullmatch(code) else None,
        "attempted": bool(attempted),
    }


def render_failure_code(error_code):
    """The step failure a failed file reports when it carries a reason of its own."""
    if error_code == OUTPUT_WAIT_LIMIT_CODE:
        # The step waited on a file nothing was working on (from 1.0.19).
        return OUTPUT_WAIT_LIMIT_CODE
    return "file_sign_in_required" if error_code == OUTPUT_SIGN_IN_REQUIRED else "step_failed"


def _render_step_result(output, record, *, build_step_result, build_failure):
    if output["state"] == "completed":
        result = build_step_result(
            status="completed", summary=output["message"],
            artifacts=[committed_artifact_card(record)],
        )
    elif output["state"] in {"waiting", "rendering", "retry_scheduled"}:
        result = build_step_result(
            status="waiting", summary=output["message"],
            wait={"kind": "orchestration_output", **output},
        )
    elif output["state"] == "cancelled":
        result = build_step_result(status="cancelled", summary=output["message"])
    else:
        # A file its step's time budget stopped reports that budget, with its admin hint.
        failure_code = (
            "step_timeout" if output.get("error_code") == OutputStepTimeLimitError.code
            else render_failure_code(output.get("error_code"))
        )
        result = build_step_result(
            status="failed", summary=output["message"],
            failure=build_failure(failure_code), error=output["message"],
        )
    result["outputs"] = [output]
    return result


def _saved_render_output_id(saved_result):
    if type(saved_result) is not dict or saved_result.get("status") not in ("waiting", "completed"):
        raise OutputError("output_binding_invalid")
    candidates = []
    wait = saved_result.get("wait")
    if wait is not None:
        if type(wait) is not dict or wait.get("kind") != "orchestration_output":
            raise OutputError("output_binding_invalid")
        candidate = wait.get("output_id")
        if type(candidate) is not str or _OUTPUT_ID.fullmatch(candidate) is None:
            raise OutputError("output_binding_invalid")
        candidates.append(candidate)
    outputs = saved_result.get("outputs")
    if outputs is not None:
        if type(outputs) is not list or len(outputs) > 1:
            raise OutputError("output_binding_invalid")
        if outputs:
            if type(outputs[0]) is not dict:
                raise OutputError("output_binding_invalid")
            candidate = outputs[0].get("output_id")
            if candidate is not None or not candidates:
                if type(candidate) is not str or _OUTPUT_ID.fullmatch(candidate) is None:
                    raise OutputError("output_binding_invalid")
                candidates.append(candidate)
    if not candidates or any(candidate != candidates[0] for candidate in candidates):
        raise OutputError("output_binding_invalid")
    return candidates[0]


def resume_render_file(
    step, context, pending_result, *, service_factory, resolve_inputs, build_step_result,
    build_failure, settings, user_id, cancel_requested=None, observe_render=None,
    continue_attempt=False,
):
    """Observe a pinned output; operational read failures raise.

    With ``continue_attempt`` the run that owns the step also makes the next attempt at a
    file whose results name an action, the web or an agent, when one is due, with its own
    identity. A file waiting to be tried again was only ever tried by the scheduler, which
    has no signed-in session, so such a file could never be finished after a first attempt
    was interrupted. The scheduler still makes the attempt for every other file. An attempt that is not due, or that another worker holds, is
    only observed.

    From 1.0.42 the run also makes it at every file of a run whose continuation needs the
    person's sign-in. The scheduler leaves all of that run's files to the run
    (``session_required``), so before, such a file whose results named no external source was
    never tried again. The wait limit counts the run's lease as working on its files, which
    holds only while the run, or the scheduler once the run is free, makes their attempts.
    """
    output_id = None
    record = None
    binding_verified = False
    try:
        version = getattr(context, "plan_contract_version", None)
        if type(version) is not int or version != 2:
            raise OutputError("output_contract_unsupported")
        if type(step) is not dict or step.get("capability_id") != "render_file":
            raise OutputError("output_binding_invalid")
        output_id = _saved_render_output_id(pending_result)
        if cancel_requested is not None and cancel_requested():
            raise OutputUnavailableError("output_cancelled")
        producer = context.result_producer(step)
        if (
            type(producer) is not ProducerIdentity or producer.user_id != user_id
            or producer.step_id != step.get("step_id") or producer.capability_id != "render_file"
        ):
            raise OutputError("output_binding_invalid")
        service = service_factory(context, settings=settings, user_id=user_id)
        if not isinstance(service, OrchestrationRenderingService):
            raise OutputError("output_service_required")
        record = service._read_metadata(service.store.get, output_id)
        if (
            record["producer"] != producer.to_dict()
            or record["identity"]["approved_work_id"] != (
                getattr(context, "approved_work_id", None) or producer.run_id
            )
        ):
            raise OutputUnavailableError("output_binding_invalid")
        if record.get("step_signature") != _step_signature(step):
            raise OutputUnavailableError("output_plan_changed")
        file_name, export_request = _render_request(step)
        extensions = orchestration_artifact_file_extensions(record["render_spec"]["output_format"])
        if type(export_request.output_format) is not str or export_request.output_format not in extensions:
            raise OutputUnavailableError("output_binding_invalid")
        requested = asdict(export_request)
        requested["output_format"] = record["render_spec"]["output_format"]
        if requested["columns"] is not None:
            requested["columns"] = list(requested["columns"])
        if (
            any(requested[name] != record["render_spec"][name] for name in _REQUEST_FIELDS)
            or _file_name(file_name, extensions) != record["file_name"]
        ):
            raise OutputUnavailableError("output_binding_invalid")
        if parse_time(getattr(context, "execution_deadline_at", None)).isoformat() != record["deadline_at"]:
            if execution_deadline(context).isoformat() != record["deadline_at"]:
                raise OutputError("output_deadline_invalid")
        run = service._read_metadata(service.store.current_run, record)
        if record["state"] != "completed" and (
            run.get("cancellation_requested_at") or run.get("status") in {"cancelled", "canceled"}
        ):
            raise OutputUnavailableError("output_cancelled")
        if run.get("execution_deadline_at") and execution_deadline(run) < parse_time(
            record["deadline_at"],
        ):
            raise OutputError("output_deadline_invalid")
        readers = resolve_inputs(step, context)
        if type(readers) is not dict or set(readers) != {"source"}:
            raise OutputError("output_binding_invalid")
        reader = readers["source"]
        if not isinstance(reader, OrchestrationResultReader) or type(reader.reference) is not ResultRef:
            raise OutputError("output_binding_invalid")
        if reader.reference.to_dict() != record["source_ref"]:
            raise OutputUnavailableError("output_binding_invalid")
        binding_verified = True
        record = service._authorize_read_record(record)
        if service._pending_deadline_exceeded(record):
            raise OutputError("output_deadline_exceeded")
        if (
            continue_attempt and record["state"] not in {"completed", "failed", "cancelled"}
            and (
                run.get("continuation_requires_session") is True
                or service.results.lineage_names_external_source([reader.reference])
            )
        ):
            # Only this run can make the attempt: the scheduler leaves every file of a run that
            # needs the sign-in to it, and makes it for every other file.
            service.render_attempt(output_id, stop=cancel_requested, observe=observe_render)
            record = service._authorize_read_record(service._read_metadata(service.store.get, output_id))
        return _render_step_result(
            public_output(record), record, build_step_result=build_step_result, build_failure=build_failure,
        )
    except Exception as exc:
        code, retryable = output_failure(exc)
        outputs = []
        if code in {"output_cancelled", "output_deleted"}:
            result = build_step_result(status="cancelled", summary="This file was cancelled.")
        else:
            authority = external_authority_failure(exc)
            if authority is not None:
                raise authority[0]
            if output_storage_failure(exc) is not None:
                raise_output_read_infrastructure_failure(exc)
            if not isinstance(exc, (
                OutputError, OutputUnavailableError, ResultContractError, ResultUnavailableError, DocumentHeldError,
            )):
                raise
            raise_output_read_infrastructure_failure(exc)
            unavailable_code = _source_visibility_code(exc) if binding_verified else None
            if unavailable_code is not None:
                output = public_output(record, unavailable_code=unavailable_code)
                outputs = [output]
                result = build_step_result(
                    status="failed", summary=output["message"], failure=build_failure("result_unavailable"),
                )
            else:
                result = build_step_result(
                    status="failed", summary="This file is unavailable.",
                    failure=build_failure("step_failed"), error="This file is unavailable.",
                )
        result["outputs"] = outputs
        result["output_error"] = {"code": code, "retryable": retryable}
        result["render_diagnostic"] = render_diagnostic(exc, attempted=True)
        return result


def execute_render_file(
    step, context, *, service_factory, resolve_inputs, build_step_result,
    build_failure, settings, user_id, cancel_requested=None, observe_render=None,
):
    """Injected adapter seam returning the real shared StepResult, without cycles.

    ``cancel_requested`` also bounds the attempt: it is consulted on the attempt's paced full
    checks until the file is staged. ``observe_render(facts)`` receives its diagnostics.
    """
    output = None
    try:
        if getattr(context, "plan_contract_version", None) != 2:
            raise OutputError("output_contract_unsupported")
        if cancel_requested is not None and cancel_requested():
            return build_step_result(status="cancelled", summary="This file was cancelled.")
        readers = resolve_inputs(step, context)
        if type(readers) is not dict or len(readers) != 1:
            raise OutputError("output_binding_invalid")
        reader = next(iter(readers.values()))
        if not isinstance(reader, OrchestrationResultReader):
            raise OutputError("output_binding_invalid")
        source_ref = reader.reference
        if type(source_ref) is not ResultRef:
            raise OutputError("output_binding_invalid")
        file_name, export_request = _render_request(step)
        service = service_factory(context, settings=settings, user_id=user_id)
        producer = context.result_producer(step)
        for conflict_try in range(1, OUTPUT_CONFLICT_TRIES + 1):
            try:
                output = service.ensure_output(
                    producer=producer, source_ref=source_ref,
                    export_request=export_request,
                    file_name=file_name,
                    approved_work_id=getattr(context, "approved_work_id", None) or producer.run_id,
                    deadline_at=execution_deadline(context).isoformat(),
                )
                output = service.render_attempt(
                    output["output_id"], stop=cancel_requested, observe=observe_render,
                )
                break
            except OutputConflictError as exc:
                # The file's record was written by someone else between this step's read and
                # its write: a status read, the scheduler, another worker. That is read again
                # and tried again (from 0.261.554). In run 14 one such write ended a file step
                # for good before any rendering had begun. A run that lost its own claim stops.
                if exc.reason in _RUN_CLAIM_LOST or conflict_try == OUTPUT_CONFLICT_TRIES:
                    raise
                time.sleep(OUTPUT_CONFLICT_PAUSE_SECONDS * conflict_try)
        record = service.store.get(output["output_id"]) if output["state"] == "completed" else None
        return _render_step_result(
            output, record, build_step_result=build_step_result, build_failure=build_failure,
        )
    except Exception as exc:
        code, retryable = output_failure(exc)
        if code == "output_cancelled":
            result = build_step_result(status="cancelled", summary="This file was cancelled.")
            result["outputs"] = []
            result["output_error"] = {"code": code, "retryable": False}
            return result
        uncertain_authority = external_authority_failure(exc) is not None or (
            isinstance(exc, ScreeningError) and not isinstance(exc, DocumentHeldError)
        )
        if retryable and output is not None:
            result = build_step_result(
                status="waiting", summary="The file's saved state is being checked.",
                wait={
                    "kind": "orchestration_output", "output_id": output["output_id"],
                    "error_code": code,
                },
            )
            result["outputs"] = [] if uncertain_authority or output["state"] == "completed" else [output]
            result["output_error"] = {"code": code, "retryable": retryable}
            return result
        message = (
            OUTPUT_FAILURE_MESSAGES[code] if code == OUTPUT_SIGN_IN_REQUIRED
            else "This file could not be created."
        )
        result = build_step_result(
            status="failed", summary=message,
            failure=build_failure(render_failure_code(code)), error=message,
        )
        result["output_error"] = {"code": code, "retryable": retryable}
        result["render_diagnostic"] = render_diagnostic(exc, attempted=output is not None)
        return result


# Prepared content held to its Word or PDF file's rules before it is kept (from 1.0.9, items 53
# and 90). The setting is on by default; off, the rules apply only when the file is rendered.
FILE_CONTENT_CHECK_SETTING = "enable_chat_orchestration_file_content_check"
FILE_CONTENT_REFUSED = "result_file_content_refused"
_PREPARED_REPORT_KINDS = {"markdown-v1": "markdown", "text-v1": "text"}
_PREPARED_REPORT_FORMATS = frozenset({"docx", "pdf"})


class _PreparedTextSource:
    """Prepared text that is not kept yet, read the way a renderer reads kept text."""

    readiness = GeneratedFileExportReadiness()

    def __init__(self, kind, text):
        self.kind = kind
        self._text = text
        self.character_count = len(text)

    def iter_text(self):
        yield self._text

    def recheck(self):
        """The text is in hand and nothing else reads it, so there is nothing to recheck."""


class _CheckStopped(Exception):
    """The run asked to stop, or could not be asked, while prepared content was checked."""


def _paced_stop(service, cancel_requested):
    """The run's stop probe, asked at most once per full-check interval of a render."""
    if not callable(cancel_requested):
        return None
    asked = {"at": None}

    def check():
        now = service.monotonic()
        if asked["at"] is not None and now - asked["at"] < service.full_check_interval:
            return
        asked["at"] = now
        try:
            stopped = cancel_requested()
        except Exception as exc:
            # The step's own checks report why the run could not be asked.
            raise _CheckStopped() from exc
        if stopped:
            raise _CheckStopped()

    return check


def _file_steps_reading(context, step_id, output_name):
    """The plan's enabled file steps that render one output, in plan order."""
    found = []
    for candidate in getattr(context, "plan_steps", None) or ():
        if (
            not isinstance(candidate, dict) or candidate.get("capability_id") != "render_file"
            or candidate.get("enabled", True) is not True or not isinstance(candidate.get("inputs"), dict)
        ):
            continue
        if any(
            isinstance(value, dict) and isinstance(value.get("binding"), dict)
            and value["binding"].get("step_id") == step_id and value["binding"].get("output_name") == output_name
            for value in candidate["inputs"].values()
        ):
            found.append(candidate)
    return found


def check_prepared_file_content(
    step, specification, value, context, *, settings, image_sources=(), cancel_requested=None,
):
    """Hold one prepared output to the rules of each Word or PDF file the plan renders it as.

    Every enabled file step that reads the output as a Word or PDF file renders it here with
    its own request, and the file is discarded: one set of rules, applied by the renderer that
    applies them to the kept content, with the page laid out as it will be. ``value`` is the
    output as it will be kept. A refusal for the content raises ``result_file_content_refused``
    with one validation difference per refused file: its format, the renderer's rule, where in
    the content it is and its measurements, names and counts only. The content's author is
    given it for a bounded correction. Anything else that ends a check is logged as such and
    left to the file step, which applies the same rules when it runs. One log record per check.
    """
    if not (settings or {}).get(FILE_CONTENT_CHECK_SETTING, True):
        return None
    kind = _PREPARED_REPORT_KINDS.get((specification or {}).get("kind"))
    service = getattr(context, "rendering_service", None)
    if (
        kind is None or type(value) is not str or not value.strip()
        or not isinstance(service, OrchestrationRenderingService)
        or service.results is not getattr(context, "result_service", None)
    ):
        return None
    # Imported here: this module loads without the application's owners.
    from functions_appinsights import log_event, workflow_log_context

    issues = []
    for render_step in _file_steps_reading(context, step.get("step_id"), specification.get("name")):
        try:
            _, request = _render_request(render_step)
            entry = resolve_generated_file_export_format(request, kind)
        except (OutputError, GeneratedFileExportError):
            # A request the file step cannot make is refused by that step when it runs.
            continue
        if entry.renderer_id != "office" or entry.format_id not in _PREPARED_REPORT_FORMATS:
            continue
        phases = _Phases(service.monotonic)
        started = service.monotonic()
        facts = {"output_format": entry.format_id}
        refusal = None
        try:
            facts.update(service.check_prepared_report(
                value, source_kind=kind, export_request=request, image_sources=image_sources,
                check=_paced_stop(service, cancel_requested), phase=phases,
            ))
            outcome = "accepted"
        except _CheckStopped:
            outcome = "stopped"
        except Exception as exc:
            code = output_failure(exc)[0]
            raw_code = getattr(exc, "code", None)
            refusal = closed_render_refusal(
                getattr(exc, "detail", None) or getattr(exc.__cause__, "detail", None),
            )
            facts.update({
                "output_code": code, "error_type": type(exc).__name__,
                "renderer_code": raw_code if type(raw_code) is str and _DIAGNOSTIC_CODE.fullmatch(raw_code) else None,
            })
            if refusal and render_refuses_content(code):
                outcome = "refused"
                facts["render_rule"] = refusal["rule"]
                issues.append({"output_format": entry.format_id, **refusal})
            else:
                # Not a rule the content broke: an image or the store could not be read.
                outcome = "not_checked"
                refusal = None
        log_event(
            "[ORCHESTRATION_OUTPUT] Prepared content was checked against its file's rules.",
            level=logging.WARNING if outcome in {"refused", "not_checked"} else logging.INFO,
            extra={
                **workflow_log_context(
                    run_id=getattr(context, "run_id", None),
                    conversation_id=getattr(context, "conversation_id", None),
                    turn_id=getattr(context, "turn_id", None), step_id=render_step.get("step_id"),
                ),
                "producer_step_id_hash": workflow_log_context(step_id=step.get("step_id")).get("step_id_hash"),
                "stage": "file_content_check", "outcome": outcome,
                "check_ms": int(max(0.0, service.monotonic() - started) * 1000),
                **phases.facts(), **facts, **refusal_log_fields(refusal),
            },
        )
        if outcome == "stopped":
            break
    if issues:
        error = ResultContractError(FILE_CONTENT_REFUSED, rule=issues[0]["rule"])
        error.validation_issues = issues
        raise error
    return None
