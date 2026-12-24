# functions_knowledge_graph_sources.py
"""How media files and XML schemas are read into the knowledge graph.

Nothing here opens an original file, reads storage or calls a model. It works on what the upload
pipeline already stored: the indexed chunks and the document record.

- Images, audio and video are read by the model like any other document, from their chunks.
- An XML schema has no prose. What it declares is already on its document record, so its
  entities and relationships are made from there, without a model call.
"""

import hashlib
import json
import os

from config import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS, SCHEMA_EXTENSIONS, VIDEO_EXTENSIONS
from functions_xsd_schema import XsdSchemaError, resolve_xsd_dependency_path


TYPE_SCHEMA = "XML schema"
TYPE_ELEMENT = "XML element"
TYPE_TYPE = "XML type"
TYPE_NAMESPACE = "XML namespace"

# Shown beside the workspace's own types once a graph holds a schema.
SCHEMA_ENTITY_TYPES = (
    {"name": TYPE_SCHEMA, "description": "An XML schema (XSD) file, by its path in the workspace."},
    {"name": TYPE_ELEMENT, "description": "A global element that an XML schema declares."},
    {"name": TYPE_TYPE, "description": "A global type that an XML schema declares."},
    {"name": TYPE_NAMESPACE, "description": "A namespace that an XML schema defines or imports."},
)
SCHEMA_RELATIONSHIP_TYPES = (
    {"name": "declares_element", "description": "The schema declares this global element."},
    {"name": "declares_type", "description": "The schema declares this global type."},
    {"name": "has_target_namespace", "description": "The schema defines names in this namespace."},
    {"name": "imports_namespace", "description": "The schema imports this namespace."},
    {"name": "imports", "description": "The schema imports this schema file."},
    {"name": "includes", "description": "The schema includes this schema file."},
)

REASON_TYPE_NOT_HELD = "The knowledge graph does not read this type of file."
REASON_NO_STORED_FILE = "The original of this spreadsheet is not stored, so the graph cannot read it."
REASON_NO_TEXT = "No text was found in this file."
REASON_NO_DECLARATIONS = "This schema declares no global elements or types and refers to no other schema."
_NO_CONTENT_REASONS = (
    (IMAGE_EXTENSIONS, "No text or description of this image is available."),
    (AUDIO_EXTENSIONS, "No speech was found in this recording."),
    (VIDEO_EXTENSIONS, "No speech, on-screen text or other content was found in this video."),
    (SCHEMA_EXTENSIONS, REASON_NO_DECLARATIONS),
)


def _extension(file_name):
    return os.path.splitext(str(file_name or ""))[1].lower().lstrip(".")


def is_video_file(file_name):
    return _extension(file_name) in VIDEO_EXTENSIONS


def is_audio_file(file_name):
    return _extension(file_name) in AUDIO_EXTENSIONS


def is_schema_file(file_name):
    return _extension(file_name) in SCHEMA_EXTENSIONS


def describe_missing_content(file_name):
    """Why a file of a type the graph holds has nothing for it."""
    extension = _extension(file_name)
    return next((reason for extensions, reason in _NO_CONTENT_REASONS if extension in extensions), REASON_NO_TEXT)


# ---------------------------------------------------------------------------
# Audio and video
# ---------------------------------------------------------------------------

# Stored with the chunks of a recording only, so only a recording asks for them.
AUDIO_CHUNK_FIELDS = ("start_time",)
VIDEO_CHUNK_FIELDS = ("start_time", "video_ocr_chunk_text")


def _seconds(start_time):
    """Whole seconds from a stored ``HH:MM:SS.mmm``, or None."""
    try:
        hours, minutes, seconds = str(start_time or "").split(":")
        return int(hours) * 3600 + int(minutes) * 60 + int(float(seconds))
    except ValueError:
        return None


def build_recording_text_unit(chunk):
    """One stretch of a recording as a text unit: what was said and shown, and when it starts.

    A recording transcribed before its times were kept has none. On-screen text is indexed in a field of its own, and is part of the chunk's text only when
    nobody spoke.
    """
    text = str(chunk.get("chunk_text") or "").strip()
    shown = str(chunk.get("video_ocr_chunk_text") or "").strip()
    if shown and shown not in text:
        text = f"{text}\n\nVisual text: {shown}".strip()
    unit = {"chunk_id": chunk["id"], "page_number": chunk.get("page_number"), "text": text}
    start = _seconds(chunk.get("start_time"))
    return unit if start is None else {**unit, "start_seconds": start}


# ---------------------------------------------------------------------------
# XML schemas
# ---------------------------------------------------------------------------

class _SchemaGraph:
    def __init__(self, source_refs):
        self.entities, self.relationships = {}, {}
        self._refs = source_refs

    def add(self, entity_type, identity, name, description):
        entity = self.entities.setdefault((entity_type, identity), {
            "local_id": f"x{len(self.entities) + 1}", "name": name, "type": entity_type,
            "description": description, "identity": identity, "structural": True, "source_refs": self._refs,
        })
        return entity["local_id"]

    def link(self, source, target, relationship_type):
        self.relationships.setdefault((source, target, relationship_type), {
            "source_local_id": source, "target_local_id": target, "type": relationship_type,
            "description": "", "weight": 1, "source_refs": self._refs,
        })


def _dependency_path(schema_path, location):
    """The workspace path a schema refers to, or the reference as written when it leaves the workspace."""
    try:
        return resolve_xsd_dependency_path(schema_path, location)
    except XsdSchemaError:
        return location


def build_schema_extraction(document, text_units):
    """Return ``{entities, relationships}`` of one XML schema, or None when it declares nothing.

    An element or type is the same thing in two files when its namespace and its exact name are
    the same, which is how XML itself tells. ``identity`` carries that; ``name`` is for people.
    Descriptions name no file: a merged entity's description is shown to everyone who can read
    any one of its documents.
    """
    elements, types = document.get("xsd_global_elements") or [], document.get("xsd_global_types") or []
    dependencies = document.get("xsd_dependencies") or []
    if not elements and not types and not dependencies:
        return None

    path = document.get("xsd_logical_path") or document["file_name"]
    namespace = str(document.get("xsd_target_namespace") or "").strip()
    within = f"in the namespace {namespace}" if namespace else "without a namespace"
    graph = _SchemaGraph([
        {"chunk_id": unit["chunk_id"], "page_number": unit.get("page_number")} for unit in text_units
    ])

    def add_schema(schema_path):
        return graph.add(TYPE_SCHEMA, schema_path, schema_path, "XML schema file")

    def add_namespace(name):
        return graph.add(TYPE_NAMESPACE, name, name, "XML namespace")

    schema = add_schema(path)
    if namespace:
        graph.link(schema, add_namespace(namespace), "has_target_namespace")
    for names, entity_type, relationship_type, label in (
        (elements, TYPE_ELEMENT, "declares_element", "Global element"),
        (types, TYPE_TYPE, "declares_type", "Global type"),
    ):
        for name in names:
            declared = graph.add(entity_type, f"{{{namespace}}}{name}", name, f"{label} {within}")
            graph.link(schema, declared, relationship_type)
    for dependency in dependencies:
        location = str(dependency.get("schema_location") or "").strip()
        imported = str(dependency.get("namespace") or "").strip()
        if location:
            other = add_schema(_dependency_path(path, location))
            graph.link(schema, other, "includes" if dependency.get("kind") == "include" else "imports")
        if imported:
            graph.link(schema, add_namespace(imported), "imports_namespace")
    return {"entities": list(graph.entities.values()), "relationships": list(graph.relationships.values())}


def schema_revision(extraction):
    """Identifies what was read from a schema. It changes with the schema and with how it is read."""
    return hashlib.sha256(json.dumps(extraction, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


__all__ = [
    "REASON_NO_STORED_FILE", "REASON_TYPE_NOT_HELD", "SCHEMA_ENTITY_TYPES", "SCHEMA_RELATIONSHIP_TYPES",
    "AUDIO_CHUNK_FIELDS", "VIDEO_CHUNK_FIELDS", "build_recording_text_unit", "build_schema_extraction",
    "describe_missing_content", "is_audio_file", "is_schema_file", "is_video_file", "schema_revision",
]
