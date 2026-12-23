# functions_document_status.py
"""Document terminal-state predicates, independent of application bootstrap.

Status details can contain filenames, sheet names, or retry diagnostics. Only
lifecycle phrases at the start of a status can declare a terminal outcome.
Keep the browser predicates aligned through document_processing_status_cases.json.
"""

import re


_FAILURE = re.compile(
    r"^(?:(?:error|failed)(?:$|[\s:!]|\.(?:$|\s))"
    r"|(?:processing|document processing|approval|content screening) failed(?:$|[\s:;!]|\.(?:$|\s))"
    r"|video:\s*(?:blob upload|auth|upload|indexing) failed(?:$|[\s:!]|\.(?:$|\s)))",
    re.IGNORECASE,
)
_COMPLETE = re.compile(
    r"^(?:(?:ready|complete|completed|processed|finished)[.!]?$"
    r"|processing complete(?:$|[.!]$|\s+[-(]))",
    re.IGNORECASE,
)

# A map file that declares no coordinate system waits here until a person chooses one. The status
# is neither a failure nor progress: nothing more happens until someone acts.
COORDINATE_SYSTEM_NEEDED_STATUS = "Coordinate system needed"
_NEEDS_INPUT = re.compile(r"^coordinate system needed(?:$|[\s:]|\.(?:$|\s))", re.IGNORECASE)


def is_document_waiting_for_input(status):
    """Recognize a document that waits for a person, so nothing polls it or calls it failed."""
    return isinstance(status, str) and _NEEDS_INPUT.match(status.strip()) is not None


def is_document_processing_failure(status):
    """Recognize terminal failures, not error words in processing details."""
    return isinstance(status, str) and _FAILURE.match(status.strip()) is not None


def is_document_processing_complete(status):
    """Recognize final completion, not completion of an intermediate stage."""
    return isinstance(status, str) and _COMPLETE.match(status.strip()) is not None


def resolve_metadata_completion_status(status, metadata_extraction_status):
    """Retire only the legacy metadata warning after a genuinely successful analysis."""
    if (
        metadata_extraction_status == "succeeded"
        and status == "Processing complete (metadata extraction warning)"
    ):
        return "Processing complete - final metadata extracted"
    return status
