# runtime_usage_recording.py
"""
Record a runtime attempt's usage.

``runtime_usage`` is the bootstrap-free contract for usage records, and
``functions_activity_logging`` builds its records from it. Recording writes through the activity
logger, so it sits above both.
"""

import time
import uuid
from contextlib import contextmanager

from runtime_usage import exception_outcome


def emit_usage(target, **fields):
    # Storage is owned by the initialized activity logger, not this bootstrap-free contract.
    from functions_activity_logging import log_runtime_usage

    log_runtime_usage(target, **fields)


@contextmanager
def usage_attempt(target, *, user_id, attempt_id=None, **context):
    """Emit once when an actual runtime attempt exits, without intercepting its result."""
    started = time.perf_counter()
    attempt_id = attempt_id or str(uuid.uuid4())
    outcome = "succeeded"
    try:
        yield
    except BaseException as error:
        outcome = exception_outcome(error)
        raise
    finally:
        emit_usage(
            target, user_id=user_id, attempt_id=attempt_id, outcome=outcome,
            duration_ms=(time.perf_counter() - started) * 1000, **context,
        )
