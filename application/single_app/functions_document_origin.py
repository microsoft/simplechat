# functions_document_origin.py
"""The stored ``origin`` record of a document: its shape, its checks and its coarse kind.

``functions_document_provenance`` derives an origin and resolves its labels through workflows and
conversations. The document access checks only need the rules below, so they live in this module.
"""

import re
from collections.abc import Mapping

from flask import g, has_request_context


ORIGIN_FIELD = "origin"
ORIGIN_KIND_FIELD = "origin_kind"
ORIGIN_SUMMARY_FIELD = "origin_summary"
# Which tags a workflow added, and who added each tag, for a reader of one document.
WORKFLOW_TAGS_FIELD = "workflow_tags"
TAG_ORIGINS_FIELD = "tag_origins"
ORIGIN_FIELD_NAMES = (ORIGIN_FIELD, ORIGIN_KIND_FIELD, ORIGIN_SUMMARY_FIELD)
ORIGIN_SCHEMA_VERSION = 1
ORIGIN_KIND_WORKFLOW = "workflow"
ORIGIN_KIND_CHAT = "chat"
_MAX_TEXT_LENGTH = 1024
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_ORIGIN_KEY_NAMES = frozenset({"origin", "originkind", "originsummary"})
_WORKFLOW_SCOPE_TYPES = frozenset({"personal", "group"})
_WORKFLOW_REQUIRED_FIELDS = frozenset({"version", "kind", "workflow_scope", "workflow_id"})
_WORKFLOW_OPTIONAL_FIELDS = frozenset({"run_id", "task_id", "node_id", "output_key", "definition_revision"})
_CHAT_REQUIRED_FIELDS = frozenset({"version", "kind", "conversation_id"})
_CHAT_OPTIONAL_FIELDS = frozenset({
    "message_id",
    "orchestration_run_id",
    "orchestration_step_id",
    "collaboration_conversation_id",
})
_SUMMARY_STASH = "_document_origin_summaries"
_TAG_ORIGINS_STASH = "_document_tag_origins"


class DocumentOriginError(ValueError):
    """Raised when an origin is malformed or when a client tries to supply one."""

    code = "document_origin_server_managed"
    public_message = "Document origin is server-managed."
    status_code = 400

    def __init__(self, message=None):
        super().__init__(message or self.public_message)


def _is_origin_text(value):
    return (
        isinstance(value, str)
        and bool(value)
        and value == value.strip()
        and len(value) <= _MAX_TEXT_LENGTH
        and not _CONTROL_CHARACTERS.search(value)
    )


def _validated_scope(value):
    if not isinstance(value, Mapping) or set(value) != {"type", "id"}:
        raise DocumentOriginError("Workflow origin scope is invalid.")
    scope_type = value.get("type")
    scope_id = value.get("id")
    if scope_type not in _WORKFLOW_SCOPE_TYPES or not _is_origin_text(scope_id):
        raise DocumentOriginError("Workflow origin scope is invalid.")
    return {"type": scope_type, "id": scope_id}


def validate_origin(origin):
    """Return a normalized copy of a server-built or stored origin, or raise DocumentOriginError."""
    if not isinstance(origin, Mapping):
        raise DocumentOriginError("Document origin must be an object.")
    version = origin.get("version")
    if type(version) is not int or version != ORIGIN_SCHEMA_VERSION:
        raise DocumentOriginError("Document origin version is not supported.")
    kind = origin.get("kind")
    if kind == ORIGIN_KIND_WORKFLOW:
        required, optional = _WORKFLOW_REQUIRED_FIELDS, _WORKFLOW_OPTIONAL_FIELDS
    elif kind == ORIGIN_KIND_CHAT:
        required, optional = _CHAT_REQUIRED_FIELDS, _CHAT_OPTIONAL_FIELDS
    else:
        raise DocumentOriginError("Document origin kind is not supported.")
    keys = set(origin)
    if not required <= keys or keys - required - optional:
        raise DocumentOriginError("Document origin fields are invalid.")
    normalized = {"version": ORIGIN_SCHEMA_VERSION, "kind": kind}
    for key in sorted(keys - {"version", "kind"}):
        value = origin[key]
        if key == "workflow_scope":
            normalized[key] = _validated_scope(value)
        elif not _is_origin_text(value):
            raise DocumentOriginError(f"Document origin field {key} is invalid.")
        elif key == "definition_revision" and not _DIGEST.match(value):
            raise DocumentOriginError("Document origin definition revision is invalid.")
        else:
            normalized[key] = value
    if "orchestration_step_id" in normalized and "orchestration_run_id" not in normalized:
        raise DocumentOriginError("A document origin orchestration step needs its run.")
    return normalized


def stored_document_origin(document):
    """Return the validated origin stored on a document version, or None."""
    if not isinstance(document, Mapping) or document.get(ORIGIN_FIELD) is None:
        return None
    try:
        return validate_origin(document[ORIGIN_FIELD])
    except DocumentOriginError:
        return None


def document_origin_kind(document):
    """Return ``'workflow'``, ``'chat'``, or None for a document version."""
    origin = stored_document_origin(document)
    return origin["kind"] if origin else None


def attached_origin_summary(payload):
    """Return a projected single-document payload with its remembered origin summary attached."""
    if not has_request_context() or not isinstance(payload, dict):
        return payload
    document_id = payload.get("id")
    tag_origins = getattr(g, _TAG_ORIGINS_STASH, None)
    if isinstance(tag_origins, dict) and isinstance(document_id, str) and document_id in tag_origins:
        if payload.get(WORKFLOW_TAGS_FIELD):
            payload = {**payload, TAG_ORIGINS_FIELD: list(tag_origins[document_id])}
    summaries = getattr(g, _SUMMARY_STASH, None)
    if not isinstance(summaries, dict) or not summaries:
        return payload
    summary = summaries.get(document_id) if isinstance(document_id, str) else None
    if not isinstance(summary, dict) or payload.get(ORIGIN_KIND_FIELD) != summary.get("kind"):
        return payload
    return {**payload, ORIGIN_SUMMARY_FIELD: dict(summary)}


def has_origin_details(payload):
    """Whether a projected document has something for a detail read to resolve."""
    return bool(payload.get(ORIGIN_KIND_FIELD) or payload.get(WORKFLOW_TAGS_FIELD))


def _is_origin_key(key):
    return isinstance(key, str) and key.replace("_", "").replace("-", "").lower() in _ORIGIN_KEY_NAMES


def reject_origin_fields(payload):
    """Raise DocumentOriginError when a client payload names an origin field at any depth."""
    pending = [payload]
    while pending:
        current = pending.pop()
        if isinstance(current, Mapping):
            for key, value in current.items():
                if _is_origin_key(key):
                    raise DocumentOriginError()
                if isinstance(value, (Mapping, list, tuple)):
                    pending.append(value)
        elif isinstance(current, (list, tuple)):
            pending.extend(item for item in current if isinstance(item, (Mapping, list, tuple)))


_SERVER_TAG = re.compile(r"[a-z0-9_-]{1,50}\Z")


def apply_document_provenance(metadata, *, origin=None, server_tags=None):
    """Stamp new document-version metadata with its server-derived origin and server tags.

    Any origin fields already present (for example carried from a copied record) are removed
    first, so each version holds only the origin its own creator supplied.
    """
    for field_name in ORIGIN_FIELD_NAMES:
        metadata.pop(field_name, None)
    if origin is not None:
        metadata[ORIGIN_FIELD] = validate_origin(origin)
    tags = [tag for tag in (server_tags or ()) if isinstance(tag, str) and _SERVER_TAG.match(tag)]
    if tags:
        current = metadata.get("tags")
        merged = [tag for tag in current if isinstance(tag, str)] if isinstance(current, list) else []
        for tag in tags:
            if tag not in merged:
                merged.append(tag)
        metadata["tags"] = merged
    return metadata
