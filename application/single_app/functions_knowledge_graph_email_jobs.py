# functions_knowledge_graph_email_jobs.py
"""Reads one stored email for the knowledge graph worker.

The worker (``functions_knowledge_graph_jobs``) has the model read the email's text like any
other document. This module adds what only the file says: sender, recipients, thread and
attachments (``functions_knowledge_graph_email``). An email whose original is not stored is read
from its text alone.
"""

import hashlib
import json
import os

from config import EMAIL_EXTENSIONS
from functions_knowledge_graph_email import KnowledgeGraphEmailError, build_email_extraction, read_email_message
from functions_knowledge_graph_extraction import CODE_EMAIL_UNREADABLE, KnowledgeGraphExtractionError
from functions_knowledge_graph_stored_file import has_stored_file, local_copy, stored_file_identity


# Raise it when a file would be read differently than before, so that stored emails are read again.
READER_REVISION = 1


def is_email_with_file(document):
    """Whether this is an email whose original file is stored, so its structure can be read."""
    extension = os.path.splitext(str(document.get("file_name") or ""))[1].lower().lstrip(".")
    return extension in EMAIL_EXTENSIONS and has_stored_file(document)


def get_email_source_revision(document, text_revision, settings):
    """Identify what would be read: the stored file, its indexed text and this reader."""
    identity = ["email", READER_REVISION, *stored_file_identity(document, settings), text_revision]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()


def split_model_part(extraction):
    """What the model found in an email's text, without what was read from its file."""
    structural = {entity["local_id"] for entity in extraction["entities"] if entity.get("structural")}
    return (
        [entity for entity in extraction["entities"] if entity["local_id"] not in structural],
        [
            relationship for relationship in extraction["relationships"]
            if not structural.intersection((relationship["source_local_id"], relationship["target_local_id"]))
        ],
    )


def read_email_document(document, text_units, named_entities, settings):
    """Return ``{entities, relationships}`` read from the stored file of one email.

    ``named_entities`` are the entities the model found in its text.
    """
    try:
        with local_copy(document, settings) as path:
            message = read_email_message(path)
    except KnowledgeGraphEmailError as error:
        raise KnowledgeGraphExtractionError(CODE_EMAIL_UNREADABLE) from error
    return build_email_extraction(message, document["id"], text_units, named_entities)


__all__ = [
    "READER_REVISION", "get_email_source_revision", "is_email_with_file", "read_email_document", "split_model_part",
]
