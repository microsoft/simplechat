# functions_knowledge_graph_tabular_jobs.py
"""Reads one stored spreadsheet for the knowledge graph worker.

The worker (``functions_knowledge_graph_jobs``) decides when a document is read and where the
result is kept. This module fetches the file, has the model classify its columns and reads the
values. Text extraction never sees a spreadsheet: what the search index holds of one is a summary
of its tables, not its rows.
"""

from contextlib import contextmanager
import hashlib
import json
import threading

from functions_knowledge_graph_extraction import (
    CODE_TABULAR_UNREADABLE,
    KnowledgeGraphExtractionError,
    classify_table_columns,
)
from functions_knowledge_graph_queue import is_graph_tabular_type
from functions_knowledge_graph_settings import get_knowledge_graph_tabular_settings
from functions_knowledge_graph_stored_file import has_stored_file, local_copy, stored_file_identity
from functions_knowledge_graph_tabular import (
    KnowledgeGraphTabularError,
    KnowledgeGraphTabularLimits,
    KnowledgeGraphTabularSource,
    build_tabular_extraction,
    profile_tabular_file,
)


# Raise it when a file would be read differently than before, so that stored extractions are made again.
READER_REVISION = 1
FILE_WAIT_SECONDS = 1

# Reading a workbook keeps the interpreter busy, so a process reads one file at a time. The model
# calls between the two passes are outside it.
_file_lock = threading.Lock()


def is_tabular_without_file(document):
    """Whether this is a spreadsheet whose original file is not stored.

    That is one uploaded while enhanced citations were off. No calculation can open it, so the
    graph would have nothing to point at.
    """
    return is_graph_tabular_type(document.get("file_name")) and not has_stored_file(document)


def _limits(settings):
    return KnowledgeGraphTabularLimits(**get_knowledge_graph_tabular_settings(settings))


def get_tabular_source_revision(document, text_units, settings):
    """Identify what would be read: the stored file, its summary, the limits and this reader."""
    identity = [
        READER_REVISION, *stored_file_identity(document, settings), get_knowledge_graph_tabular_settings(settings),
        [[unit["chunk_id"], unit["text"]] for unit in text_units[:1]],
    ]
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


@contextmanager
def _reading(lease):
    while not _file_lock.acquire(timeout=FILE_WAIT_SECONDS):
        lease.keep()
    try:
        yield
    finally:
        _file_lock.release()


def read_tabular_document(document, text_units, ontology, lease, usage, *, model_selection, settings,
                          identity_context):
    """Return ``{entities, relationships, tables}`` of one spreadsheet, for ``graph_extractions``.

    ``usage`` is given the tokens spent, also when the reading fails.
    """
    limits = _limits(settings)
    # Every reference cites the summary, the one passage a search can show of a spreadsheet.
    chunk = {"chunk_id": text_units[0]["chunk_id"], "page_number": text_units[0]["page_number"]}

    def cancelled():
        lease.keep()  # Raises when the job is no longer this worker's.
        return False

    try:
        with local_copy(document, settings) as path, KnowledgeGraphTabularSource(
            document["id"], document["file_name"], path,
        ) as source:
            with _reading(lease):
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
                return build_tabular_extraction(
                    source, entries, classification, chunk=chunk, limits=limits, cancel_requested=cancelled,
                )
    except KnowledgeGraphTabularError as error:
        raise KnowledgeGraphExtractionError(CODE_TABULAR_UNREADABLE, token_usage=usage) from error


__all__ = ["READER_REVISION", "get_tabular_source_revision", "is_tabular_without_file", "read_tabular_document"]
