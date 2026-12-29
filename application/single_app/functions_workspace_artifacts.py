# functions_workspace_artifacts.py
"""What makes a documents record a workspace artifact, and the rules every document path applies to one.

A workspace artifact is a record in the documents list that isn't an extracted file: today a live
shared map, a chart, a diagram or a generated image. It has no source blob, no document versions and one
search chunk, a text summary. The thing itself lives elsewhere and ``artifact_ref`` names it.

This module only knows the shape of the record. What deleting or renaming an artifact does to the
thing behind it is supplied per ``artifact_type`` by the module that owns that type, through
``register_artifact_handler``, because ``functions_documents`` can't import those modules.

A generated file waiting for approval is also called an artifact elsewhere (``generated_artifact_*``).
That is a different thing: once saved it is an ordinary document.
"""

import os
from collections.abc import Mapping


ARTIFACT_DOCUMENT_KIND = "artifact"
ARTIFACT_TYPE_MAP = "map"
ARTIFACT_TYPE_CHART = "chart"
ARTIFACT_TYPE_DIAGRAM = "diagram"
ARTIFACT_TYPE_IMAGE = "image"
SYSTEM_TAGS_FIELD = "system_tags"
DERIVED_FROM_FIELD = "derived_from"
# Set by the server when it creates or refreshes an artifact, never by an edit.
_PROTECTED_FIELDS = frozenset({SYSTEM_TAGS_FIELD, DERIVED_FROM_FIELD})
_PROTECTED_PREFIX = "artifact_"
# An artifact's file name follows its title, and it never becomes another kind of document.
_FIXED_ON_ARTIFACTS = frozenset({"document_kind", "file_name", "blob_path", "blob_container", "archived_blob_path"})
_TYPE_LABELS = {
    ARTIFACT_TYPE_MAP: "map", ARTIFACT_TYPE_CHART: "chart", ARTIFACT_TYPE_DIAGRAM: "diagram",
    ARTIFACT_TYPE_IMAGE: "image",
}

_handlers = {}


class ArtifactOperationError(ValueError):
    """An operation doesn't apply to an artifact, or couldn't be completed. The message is safe to show."""

    def __init__(self, public_message, *, status_code=400, code="artifact_operation_refused"):
        super().__init__(public_message)
        self.public_message = public_message
        self.status_code = status_code
        self.code = code


def is_artifact_document(document):
    """True for a record that stands for something other than an extracted file."""
    return isinstance(document, Mapping) and document.get("document_kind") == ARTIFACT_DOCUMENT_KIND


# A map has no file to download or read again, and its title and description come from the map.
ARTIFACT_DUPLICATE_OPERATION = "duplicate"
FILE_ONLY_OPERATIONS = frozenset({"download", "extract_metadata", "reprocess"})


def without_file_operations(document, operations):
    """The operations that apply to this record, leaving out the ones that need a source file."""
    if not is_artifact_document(document):
        return operations
    return [operation for operation in operations if operation not in FILE_ONLY_OPERATIONS]


def artifact_type_label(document):
    return _TYPE_LABELS.get((document or {}).get("artifact_type"), "item")


def artifact_not_a_file_message(document):
    return f"This is a {artifact_type_label(document)}, not a file. Open it with View."


def document_name_identity(document):
    """What groups the versions of one document by name. An artifact is always its own document."""
    return f"artifact:{document.get('id')}" if is_artifact_document(document) else document.get("file_name")


def without_artifacts(documents):
    """The records that can be versions of an uploaded file. Titles may repeat, so names alone can't tell."""
    return [document for document in documents if not is_artifact_document(document)]


def without_saved_items_if_asked(documents, query_args):
    """Leave saved items out of a list whose caller can't open them: the classic lists send saved_items=exclude."""
    return without_artifacts(documents) if query_args.get("saved_items") == "exclude" else documents


def build_artifact_file_name(title, uploadable_extensions, type_label="map"):
    """The title, kept apart from any name an uploaded file can have."""
    name = str(title or "").strip() or "Untitled"
    extension = os.path.splitext(name)[1].lstrip(".").lower()
    return f"{name} ({type_label})" if extension and extension in uploadable_extensions else name


# --- System tags ----------------------------------------------------------------------------------


def system_tags_of(document):
    tags = document.get(SYSTEM_TAGS_FIELD) if isinstance(document, Mapping) else None
    return [tag for tag in tags if isinstance(tag, str) and tag] if isinstance(tags, list) else []


def apply_system_tags(document, requested_tags):
    """The tags to save: the ones asked for, with the document's system tags always kept first."""
    system = system_tags_of(document)
    if not system:
        return requested_tags
    return [*system, *(tag for tag in requested_tags or [] if tag not in system)]


def is_system_tag(document, tag):
    return tag in system_tags_of(document)


# --- Edits ----------------------------------------------------------------------------------------


def check_artifact_update(existing_document, changes):
    """Refuse an ordinary edit that names a server-managed artifact field."""
    named = [
        name for name in changes
        if name in _PROTECTED_FIELDS or str(name).startswith(_PROTECTED_PREFIX)
    ]
    if named or changes.get("document_kind") == ARTIFACT_DOCUMENT_KIND:
        raise ArtifactOperationError("Artifact details are server-managed.")
    if is_artifact_document(existing_document) and _FIXED_ON_ARTIFACTS & set(changes):
        raise ArtifactOperationError("Artifact details are server-managed.")


# --- What the owning module does ------------------------------------------------------------------


def register_artifact_handler(artifact_type, *, on_delete, on_rename):
    """``on_delete(document, user_id)`` and ``on_rename(document, user_id, title)`` for one artifact type.

    Each raises ``ArtifactOperationError`` to stop the document change before anything is saved, and
    must be safe to repeat, because a delete that failed half way is retried from the start.
    ``on_rename`` returns the fields to save with the rename.
    """
    _handlers[artifact_type] = {"on_delete": on_delete, "on_rename": on_rename}


def _handler(document):
    handler = _handlers.get(document.get("artifact_type"))
    if handler is None:
        raise RuntimeError("No handler is registered for this artifact type.")
    return handler


def delete_artifact_source(document, user_id):
    _handler(document)["on_delete"](document, user_id)


def rename_artifact_source(document, user_id, title):
    return _handler(document)["on_rename"](document, user_id, title) or {}
