# functions_call_outcomes.py
"""What one tool call came to, as its plugin states it (from 1.0.316).

A service that answers a read with "the thing asked for is not there" has answered it: the
search matched nothing, or the file or record does not exist. That is a result, not a failed
call. Before 1.0.316 every plugin returned it as an error (OpenAPI: ``HTTP 404``; Blob Storage,
Bitbucket and Log Analytics: ``error_type: not_found``), and the OpenAPI plugin also reported
the call as failed. Only the orchestration action step read those errors back as "not found"
(from 1.0.249). An agent step, a chat agent and a saved workflow saw a failed call: in run 26
(OAGT-05) an agent's two openFDA searches for a product code with no reports were shown to the
answer as "This operation could not complete", and the reply said both searches had failed.

The plugin that made the call now states it, with ``not_found_result``: a result that is not
an error, typed ``outcome: not_found``, whose other parts are what the plugin knows (status,
method, operation). Only a read may state it: a write whose target is not there was not done,
and stays an error. ``call_outcome`` reads that one field. Nothing reads a message or a
service's reply text.

Microsoft 365 keeps its closed ``error`` code (``not_found``): its own functions read that code
from the results of the Graph reads they make inside a write, so it cannot leave the error
shape. Its calls are never reported as failed, and the action step reads that code as before.

A plugin that returns an error states as well that the call failed, with ``failed_result``
(from 1.0.410): its error result as it was, typed ``outcome: failed``. Before, only the OpenAPI
and MCP plugins reported a failed call to the invocation logger; every other plugin returned its
error unreported. The orchestration action step read any error-shaped result as failed, and an
agent step, a chat agent and a saved workflow read the logger's flag, so the same Blob Storage or
Log Analytics error was a failed call in one route and an answer in the other three. The logger
now sets that flag from ``call_outcome``, so every route reads one rule.

This module imports nothing of the application, so a plugin and every route can use it.
"""

import json


# The call came back with data; the thing it asked for is not there, which is the service's
# answer to it; or the call itself failed.
CALL_RETURNED, CALL_NOT_FOUND, CALL_FAILED = 'returned', 'not_found', 'failed'

# The HTTP statuses that answer the thing asked: it is not there, or no longer there.
NOT_FOUND_HTTP_STATUSES = frozenset({404, 410})

# The words a person reads for each outcome, in an exported conversation (from 1.0.411). The
# browser's are in ``static/js/tool-call-outcome.js`` and V2's ``lib/toolCallOutcome.ts``.
CALL_OUTCOME_LABELS = {
    CALL_RETURNED: 'Tool call succeeded',
    CALL_NOT_FOUND: 'Nothing found',
    CALL_FAILED: 'Tool call failed',
}


def recorded_outcome(record):
    """The outcome a saved call record states, or ``None`` when it states none (from 1.0.411).

    The invocation logger sets it once, and every record of the call copies it. A record saved
    before 1.0.411, or of something the logger never saw, has none: its ``success`` is all it
    says, and nothing is read from its result.
    """
    outcome = record.get('outcome') if isinstance(record, dict) else None
    return outcome if isinstance(outcome, str) and outcome in CALL_OUTCOME_LABELS else None


def not_found_result(message, **typed_parts):
    """The result of a read the service answered "not there" (from 1.0.316).

    ``message`` is the plugin's own sentence for the model. ``typed_parts`` are what the plugin
    knows of the call, such as ``status_code``, ``method`` and ``operation_id``, and may carry
    the service's reply as it came, unread. There is no ``error`` key: nothing failed.
    ``reads_only`` is always true, because only a read may be answered this way.
    """
    if not isinstance(message, str) or not message.strip():
        raise ValueError('A not-found result requires a message.')
    for name in ('outcome', 'error', 'reads_only', 'success'):
        if name in typed_parts:
            raise ValueError(f'A not-found result sets {name} itself.')
    return {'outcome': CALL_NOT_FOUND, 'reads_only': True, 'message': message, **typed_parts}


def failed_result(result):
    """The error result of a call that failed, as the plugin that made it states it (from 1.0.410).

    ``result`` is the plugin's error result in its own shape, kept as it is: its ``error``,
    ``error_type``, ``error_code``, ``success: false`` and any other part. It must say what went
    wrong in one of those three typed parts (an ``error`` may be an object with a ``code``, as
    Microsoft 365 file results state it). The result is returned typed ``outcome: failed``.
    """
    if not isinstance(result, dict):
        raise TypeError('A failed result is the plugin\'s error result, a dict.')
    if 'outcome' in result:
        raise ValueError('A failed result sets outcome itself.')
    error = result.get('error')
    if isinstance(error, dict):
        error = error.get('code')
    if not any(isinstance(value, str) and value.strip() for value in (
        error, result.get('error_type'), result.get('error_code'),
    )):
        raise ValueError('A failed result states its error in error, error_type or error_code.')
    return {**result, 'outcome': CALL_FAILED}


def result_object(value):
    """A call's result as an object, when it is one or is the JSON text of one; else ``{}``.

    A result some plugins return paired with server-only metadata (an object holding ``data``
    and ``metadata``) is read by its ``data``.
    """
    if not isinstance(value, (dict, str)) and hasattr(value, 'metadata') and isinstance(
        getattr(value, 'data', None), (dict, str),
    ):
        value = value.data
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    return value if isinstance(value, dict) else {}


def is_not_found_result(value):
    """Whether a call's result is a read the service answered "not there"."""
    value = result_object(value)
    return value.get('outcome') == CALL_NOT_FOUND and value.get('reads_only') is True


def is_failed_result(value):
    """Whether a call's result is an error its plugin typed as a failed call (``failed_result``)."""
    return result_object(value).get('outcome') == CALL_FAILED


def call_outcome(value, *, reported_failure=False):
    """What a call came to: ``returned``, ``not_found`` or ``failed``. The one rule of every route.

    ``reported_failure`` is true when the plugin reported the call as failed to the invocation
    logger or the function raised. Otherwise the result says it: ``outcome: failed`` from
    ``failed_result``, ``outcome: not_found`` from ``not_found_result``, and any other result
    came back with data. The invocation logger sets each record's ``success`` from this, so a
    chat agent, a saved workflow and an agent step follow it. The orchestration action step adds
    only what it alone knows, from the action's definition:
    ``functions_orchestration_actions._function_result_outcome``.
    """
    if reported_failure:
        return CALL_FAILED
    value = result_object(value)
    if value.get('outcome') == CALL_FAILED:
        return CALL_FAILED
    return CALL_NOT_FOUND if is_not_found_result(value) else CALL_RETURNED


# The error type of a write that was sent and whose answer was lost: it may have been carried out.
OUTCOME_UNKNOWN_ERROR_TYPE = 'outcome_unknown'
# The HTTP statuses that refuse a request for what it says: nothing was done, and the same
# function may be called with a corrected request.
REFUSED_REQUEST_HTTP_STATUSES = frozenset({400, 422})
# The error types that say the same for a function that is not one HTTP request: the shared
# argument refusal (``functions_argument_refusal.ARGUMENT_REFUSED``), and ``validation``, which
# plugins gave before that shape existed.
REFUSED_REQUEST_ERROR_TYPES = frozenset({'invalid_argument', 'validation'})


def is_refused_result(value):
    """Whether a failed call was refused for what it asked, so it did nothing."""
    value = result_object(value)
    error_type = value.get('error_type')
    return error_type in REFUSED_REQUEST_ERROR_TYPES or (
        error_type == 'http_status' and value.get('status_code') in REFUSED_REQUEST_HTTP_STATUSES
    )


def made_good(records, position):
    """Whether a later call made good the failed call at ``position`` (from 1.0.410).

    ``records`` are a route's calls in order, each with ``function``, ``outcome`` and
    ``arguments``, and for a failed call ``refused`` and ``error_type``. A failed call is made
    good by a later call that returned and was the same function with the same arguments or,
    when the failed call was refused for what it asked and so did nothing, the same function at
    all: that is the corrected request. A call whose answer was lost is never made good, because
    it may have been carried out. The action step, an agent step and a saved workflow's task all
    read this.
    """
    record = records[position]
    if record.get('outcome') != CALL_FAILED or record.get('error_type') == OUTCOME_UNKNOWN_ERROR_TYPE:
        return False
    return any(
        later.get('outcome') == CALL_RETURNED and later.get('function') == record.get('function')
        and (record.get('refused') or later.get('arguments') == record.get('arguments'))
        for later in records[position + 1:]
    )
