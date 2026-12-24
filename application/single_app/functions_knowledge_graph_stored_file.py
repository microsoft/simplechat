# functions_knowledge_graph_stored_file.py
"""The stored original of a document, for the knowledge graph readers that open it.

A file is stored when enhanced citations were on at its upload. The spreadsheet reader and the
email reader both read from it, because what they need is not in the indexed text.
"""

from contextlib import contextmanager
import os
import tempfile

from config import build_enhanced_citations_blob_service_client
from functions_document_locations import get_document_blob_storage_info
from functions_document_revisions import _has_persisted_blob_reference


def has_stored_file(document):
    """Whether the original of this document is in storage."""
    return _has_persisted_blob_reference(document)


def _blob_client(document, settings):
    container_name, blob_path = get_document_blob_storage_info(document)
    return build_enhanced_citations_blob_service_client(settings).get_blob_client(
        container=container_name, blob=blob_path,
    )


def stored_file_identity(document, settings):
    """What changes when the stored file does: ``[etag, size]``."""
    properties = _blob_client(document, settings).get_blob_properties()
    return [properties.etag, properties.size]


@contextmanager
def local_copy(document, settings):
    """Download the stored file and yield its path. The copy is removed afterwards."""
    suffix = os.path.splitext(document["file_name"])[1].lower()
    descriptor, path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            for block in _blob_client(document, settings).download_blob().chunks():
                stream.write(block)
        yield path
    finally:
        os.remove(path)


__all__ = ["has_stored_file", "local_copy", "stored_file_identity"]
