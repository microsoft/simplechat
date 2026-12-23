# functions_knowledge_graph_failures.py
"""Why a knowledge graph job failed, and whether trying again can help.

The answer comes from the kind of error, its code and its HTTP status, never from its text. A
throttled service, a time-out or an outage passes, so the job is tried again after a wait. A model
that is not available or an item too large to store does not, so the job fails at once and says why.
"""

from azure.core.exceptions import AzureError

from functions_ai_connections import AIConnectionError
from functions_knowledge_graph_extraction import (
    CODE_CALL_FAILED,
    CODE_NO_TEXT,
    CODE_PROVIDER_UNAVAILABLE,
    CODE_THROTTLED,
    CODE_TIMED_OUT,
    FAILURE_MESSAGES,
    KnowledgeGraphExtractionError,
    classify_model_error,
)
from functions_knowledge_graph_store import (
    JOB_BACKFILL_SCOPE,
    JOB_BUILD_VERSION,
    JOB_INDEX_VERSION,
    JOB_SCAN_SOURCES,
    KnowledgeGraphItemTooLargeError,
)


CODE_EMBEDDING_FAILED = "embedding_failed"
CODE_EMBEDDING_UNAVAILABLE = "embedding_unavailable"
CODE_STORAGE_UNAVAILABLE = "storage_unavailable"
CODE_STORAGE_REFUSED = "storage_refused"
CODE_ELEMENT_TOO_LARGE = "element_too_large"
CODE_INTERRUPTED = "interrupted"
CODE_UNEXPECTED = "unexpected"

RETRYABLE_CODES = frozenset({
    CODE_CALL_FAILED, CODE_THROTTLED, CODE_TIMED_OUT, CODE_PROVIDER_UNAVAILABLE, CODE_NO_TEXT,
    CODE_EMBEDDING_FAILED, CODE_STORAGE_UNAVAILABLE, CODE_UNEXPECTED,
})

# The waits before each further try. When they are used up the job has failed.
RETRY_DELAYS_SECONDS = (60, 600)
# Nothing but a change in the workspace asks for a build again, so a build outlasts a longer outage.
BUILD_RETRY_DELAYS_SECONDS = (60, 600, 3_600, 14_400, 43_200)

# Storage answers that the same request gets every time: malformed, not signed in, not allowed, too large.
_REFUSED_STORAGE_STATUSES = frozenset({400, 401, 403, 413})
# Embedding errors that do not come from the connection's settings.
_PASSING_EMBEDDING_CODES = {
    "embedding_rate_limited": CODE_THROTTLED, "embedding_response_invalid": CODE_EMBEDDING_FAILED,
    "embedding_profile_changed": CODE_EMBEDDING_FAILED,
}

BUILD_MESSAGES = {
    **FAILURE_MESSAGES,
    CODE_EMBEDDING_FAILED: "The embedding model gave an answer that could not be used.",
    CODE_EMBEDDING_UNAVAILABLE: "The embedding model is not available. An administrator can check its settings.",
    CODE_STORAGE_UNAVAILABLE: "The graph could not be stored, because the storage service did not respond as expected.",
    CODE_STORAGE_REFUSED: "The graph could not be stored. An administrator can check the application's access to storage.",
    CODE_ELEMENT_TOO_LARGE: "One item of the graph is too large to store.",
    CODE_INTERRUPTED: "Building the graph was interrupted too many times.",
    CODE_UNEXPECTED: "The graph could not be built.",
}
FILE_FAILED_MESSAGE = "This file could not be read for the knowledge graph. It will be tried again when the file changes."
FILE_INTERRUPTED_MESSAGE = "Reading this file for the knowledge graph was interrupted too many times."
CONTENT_FAILED_MESSAGE = "This item could not be read for the knowledge graph. It will be tried again when it changes."
_JOB_MESSAGES = {
    JOB_INDEX_VERSION: "This workspace's graph could not be added to the search index.",
    JOB_BACKFILL_SCOPE: "This workspace's files could not be collected for the graph.",
    JOB_SCAN_SOURCES: "This workspace's conversations and other items could not be checked for changes.",
}


class KnowledgeGraphJobInterruptedError(RuntimeError):
    """The job's process went down with it every time, or the job takes too long."""


def _embedding_code(error):
    passing = _PASSING_EMBEDDING_CODES.get(error.code)
    if passing:
        return passing
    # The embedding module raises its own error from the service's, which says what happened.
    code = classify_model_error(error.__cause__) if error.__cause__ is not None else None
    return code if code in (CODE_THROTTLED, CODE_TIMED_OUT, CODE_PROVIDER_UNAVAILABLE) else CODE_EMBEDDING_UNAVAILABLE


def classify_failure(error):
    """Return the stable code of what stopped a job."""
    if isinstance(error, KnowledgeGraphExtractionError):
        return error.code
    if isinstance(error, KnowledgeGraphJobInterruptedError):
        return CODE_INTERRUPTED
    if isinstance(error, KnowledgeGraphItemTooLargeError):
        return CODE_ELEMENT_TOO_LARGE
    if isinstance(error, AIConnectionError):
        return _embedding_code(error)
    if isinstance(error, AzureError):
        refused = getattr(error, "status_code", None) in _REFUSED_STORAGE_STATUSES
        return CODE_STORAGE_REFUSED if refused else CODE_STORAGE_UNAVAILABLE
    return CODE_UNEXPECTED


def retry_delay_seconds(job_type, code, failures):
    """How long to wait before the next try of a job that failed ``failures`` times before, or None."""
    delays = BUILD_RETRY_DELAYS_SECONDS if job_type == JOB_BUILD_VERSION else RETRY_DELAYS_SECONDS
    return delays[failures] if code in RETRYABLE_CODES and failures < len(delays) else None


def describe_failure(job_type, code, *, is_document=True):
    """A sentence for people about a failed job. It holds nothing from the error itself."""
    if job_type == JOB_BUILD_VERSION:
        return BUILD_MESSAGES.get(code, BUILD_MESSAGES[CODE_UNEXPECTED])
    if job_type in _JOB_MESSAGES:
        return _JOB_MESSAGES[job_type]
    if code == CODE_INTERRUPTED:
        return FILE_INTERRUPTED_MESSAGE if is_document else CONTENT_FAILED_MESSAGE
    return FAILURE_MESSAGES.get(code) or (FILE_FAILED_MESSAGE if is_document else CONTENT_FAILED_MESSAGE)


__all__ = [
    "BUILD_RETRY_DELAYS_SECONDS", "FILE_INTERRUPTED_MESSAGE", "KnowledgeGraphJobInterruptedError",
    "RETRY_DELAYS_SECONDS", "classify_failure", "describe_failure", "retry_delay_seconds",
]
