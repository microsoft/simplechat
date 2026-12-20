# functions_call_outcomes.py
"""What one tool call came to, as its plugin states it (from 1.0.XXX).

A service that answers a read with "the thing asked for is not there" has answered it: the
search matched nothing, or the file or record does not exist. That is a result, not a failed
call. Before 1.0.XXX every plugin returned it as an error (OpenAPI: ``HTTP 404``; Blob Storage,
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

This module imports nothing of the application, so a plugin and every route can use it.
"""

import json


# The call came back with data; the thing it asked for is not there, which is the service's
# answer to it; or the call itself failed.
CALL_RETURNED, CALL_NOT_FOUND, CALL_FAILED = 'returned', 'not_found', 'failed'

# The HTTP statuses that answer the thing asked: it is not there, or no longer there.
NOT_FOUND_HTTP_STATUSES = frozenset({404, 410})


def not_found_result(message, **typed_parts):
    """The result of a read the service answered "not there" (from 1.0.XXX).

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


def result_object(value):
    """A call's result as an object, when it is one or is the JSON text of one; else ``{}``."""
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


def call_outcome(value, *, reported_failure=False):
    """What a call came to, from its invocation record: ``returned``, ``not_found`` or ``failed``.

    ``reported_failure`` is the record's own flag: the plugin reported the call as failed. The
    record of every route (an agent step, a chat agent, a saved workflow) carries it, and a call
    its plugin did not report keeps its result whatever its shape, as those routes have always
    shown it. The orchestration action step reads more than this, from the action's definition:
    ``functions_orchestration_actions._function_result_outcome``.
    """
    if reported_failure:
        return CALL_FAILED
    return CALL_NOT_FOUND if is_not_found_result(value) else CALL_RETURNED
