# functions_knowledge_graph_records_jobs.py
"""Reads one stored JSON, XML or YAML file for the knowledge graph worker.

The worker (``functions_knowledge_graph_jobs``) decides when a document is read and where the
result is kept. This module fetches the file, reads it as tables of records
(``functions_knowledge_graph_records``), has the model say what the columns hold, and has it read
the passages that hold prose. The rest of the file is never sent to a model. A file whose original
is not stored is read from its indexed text, like any other document.
"""

import hashlib
import json
import os

from functions_knowledge_graph_extraction import KnowledgeGraphExtractionError, classify_table_columns
from functions_knowledge_graph_records import (
    FORMATS,
    MAX_FILE_BYTES,
    KnowledgeGraphRecordsError,
    KnowledgeGraphRecordSource,
)
from functions_knowledge_graph_settings import get_knowledge_graph_tabular_settings
from functions_knowledge_graph_stored_file import has_stored_file, local_copy, stored_file_identity
from functions_knowledge_graph_tabular import build_tabular_extraction, profile_tabular_file
from functions_knowledge_graph_tabular_jobs import _limits, _reading


# Raise it when a file would be read differently than before, so that stored extractions are made again.
READER_REVISION = 1

REASONS = {
    "too_large": "This file is larger than the graph can read: it is over 50 MB or holds over a million values.",
    "not_parsed": "This file could not be read as the format its name says, so the graph leaves it out.",
}


class KnowledgeGraphSourceNotHeldError(Exception):
    """The graph does not hold this file. The message says why, for people."""


def _extension(document):
    return os.path.splitext(str(document.get("file_name") or ""))[1].lower()


def is_record_file(document):
    """Whether this is a JSON, XML or YAML file whose original is stored."""
    return _extension(document) in FORMATS and has_stored_file(document)


def get_record_source_revision(document, text_revision, settings):
    """Identify what would be read: the stored file, its indexed text, the limits and this reader."""
    etag, size = stored_file_identity(document, settings)
    if size > MAX_FILE_BYTES:
        raise KnowledgeGraphSourceNotHeldError(REASONS["too_large"])
    identity = [
        "records", READER_REVISION, etag, size, get_knowledge_graph_tabular_settings(settings), text_revision,
    ]
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def read_record_document(document, text_units, ontology, lease, usage, read_text, *, model_selection, settings,
                         identity_context):
    """Return ``{entities, relationships, tables}`` of one file, for ``graph_extractions``.

    ``read_text(text_units)`` has the model read passages and returns ``(entities, relationships)``.
    ``usage`` is given the tokens spent, also when the reading fails.
    """
    limits = _limits(settings)

    def cancelled():
        lease.keep()  # Raises when the job is no longer this worker's.
        return False

    with local_copy(document, settings) as path, _reading(lease):
        try:
            source = KnowledgeGraphRecordSource(document["id"], _extension(document), path, text_units)
        except KnowledgeGraphRecordsError as error:
            raise KnowledgeGraphSourceNotHeldError(REASONS[error.code]) from error
        entries = profile_tabular_file(source, limits=limits, cancel_requested=cancelled)
    try:
        classification = classify_table_columns(
            [entry["profile"] for entry in entries if entry["profile"]], ontology,
            model_selection=model_selection, settings=settings, identity_context=identity_context,
            on_call=lease.keep,
        )
    except KnowledgeGraphExtractionError as error:
        usage.update(error.token_usage)
        raise
    usage.update(classification["token_usage"])
    with _reading(lease):
        read = build_tabular_extraction(
            source, entries, classification, chunk=source.table_chunk(None), limits=limits,
            cancel_requested=cancelled,
        )
        prose = set()
        for table in classification["tables"]:
            columns = [column["name"] for column in table["columns"] if column["role"] == "text"]
            prose |= source.text_unit_numbers(table["table_key"], columns)
    if prose:
        entities, relationships = read_text([text_units[number] for number in sorted(prose)])
        read["entities"] += entities
        read["relationships"] += relationships
    return read


__all__ = [
    "KnowledgeGraphSourceNotHeldError", "READER_REVISION", "get_record_source_revision", "is_record_file",
    "read_record_document",
]
