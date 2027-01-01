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
(from 1.0.329): its error result as it was, typed ``outcome: failed``. Before, only the OpenAPI
and MCP plugins reported a failed call to the invocation logger; every other plugin returned its
error unreported. The orchestration action step read any error-shaped result as failed, and an
agent step, a chat agent and a saved workflow read the logger's flag, so the same Blob Storage or
Log Analytics error was a failed call in one route and an answer in the other three. The logger
now sets that flag from ``call_outcome``, so every route reads one rule.

From 1.0.414 the module also owns the record of what each search and call covered
(``request_record``), which results count as read for an answer (``answer_reads``) and the lines a
person reads about them (``coverage_lines``). An outcome is still only what its producer states:
``returned_count`` counts a result that is a list, and never changes what the call came to.

This module imports nothing of the application, so a plugin and every route can use it.
"""

import hashlib
import json
import re
from datetime import date, datetime, timezone


# The call came back with data; the thing it asked for is not there, which is the service's
# answer to it; or the call itself failed.
CALL_RETURNED, CALL_NOT_FOUND, CALL_FAILED = 'returned', 'not_found', 'failed'

# The HTTP statuses that answer the thing asked: it is not there, or no longer there.
NOT_FOUND_HTTP_STATUSES = frozenset({404, 410})

# The words a person reads for each outcome, in an exported conversation (from 1.0.330). The
# browser's are in ``static/js/tool-call-outcome.js`` and V2's ``lib/toolCallOutcome.ts``. From
# 1.0.414 ``not_found`` says what was done, not that nothing is there: it was "Nothing found".
CALL_OUTCOME_LABELS = {
    CALL_RETURNED: 'Tool call succeeded',
    CALL_NOT_FOUND: 'Searched: nothing returned',
    CALL_FAILED: 'Tool call failed',
}


def recorded_outcome(record):
    """The outcome a saved call record states, or ``None`` when it states none (from 1.0.330).

    The invocation logger sets it once, and every record of the call copies it. A record saved
    before 1.0.330, or of something the logger never saw, has none: its ``success`` is all it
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
    """The error result of a call that failed, as the plugin that made it states it (from 1.0.329).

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


# The functions that run any operation of their action, by the argument that names it: the OpenAPI
# plugin's ``call_operation`` and the MCP plugin's ``call_tool``.
_OPERATION_ARGUMENTS = {'call_operation': 'operation_id', 'call_tool': 'tool_name'}


def called_operation(function, arguments):
    """What a call ran, as its function and the operation it names (from 1.0.414).

    The operation is ``None`` for a function that is its own operation. The whole is ``None`` when
    the function can run any operation and the arguments do not say which. The name is compared as
    it was given.
    """
    named = _OPERATION_ARGUMENTS.get(function) if isinstance(function, str) else None
    if named is None:
        return function, None
    operation = arguments.get(named) if isinstance(arguments, dict) else None
    if not isinstance(operation, str) or not operation.strip():
        return None
    return function, operation.strip()


def refused_operation_name(function, value):
    """Whether a call was refused for the operation it named, so it ran none (from 1.0.414).

    Read from the refusal's own ``argument`` (``functions_argument_refusal``): the name the call
    gave is not an operation of the action, or is not one it may run.
    """
    named = _OPERATION_ARGUMENTS.get(function) if isinstance(function, str) else None
    value = result_object(value)
    return (
        named is not None and value.get('error_type') == 'invalid_argument' and value.get('argument') == named
    )


def call_action_key(*, origin=None, delegation_action_id=None, kernel_name=None):
    """Which action a call went to, as one opaque key, or ``None`` for a call outside any action.

    The first of these the call states (from 1.0.414): the configured action's own scope and id
    (``origin``), the id of the action a delegation was made through, or the name its plugin has on
    the agent's kernel, which is all a built-in one has. The key is hashed because it is kept with
    a reply's tool calls, which other people of a shared conversation can read.
    """
    if origin:
        stated = ["action", *origin]
    elif delegation_action_id:
        stated = ["delegation", delegation_action_id]
    elif kernel_name:
        stated = ["plugin", kernel_name]
    else:
        return None
    return hashlib.sha256(json.dumps(stated, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def cited_action_key(citation):
    """Which action a saved tool citation's call went to: its own ``action_key``, or its delegation's.

    A citation saved before 1.0.414 has no key. One of a delegation also holds, under ``delegation``,
    the id of the action it was made through, and its key is made from that. For any other call saved
    then no action is known, and this returns ``None``. So it does for a delegation in a saved reply,
    whose compact citations keep no ``delegation`` (``_same_function`` says what that means).
    """
    delegation = citation.get("delegation")
    return citation.get("action_key") or call_action_key(
        delegation_action_id=delegation.get("action_id") if isinstance(delegation, dict) else None,
    )


# A call to another agent, as its record names it (``agent_delegation_runtime.call_agent``).
_DELEGATION_CALL = ('AgentPlugin', 'call_agent')


def _same_function(call, other):
    """Whether two calls went to the same function of the same action.

    ``action`` is the action's own key (``call_action_key``), or a name that is unique among the
    calls compared. A record that states none is one the application made to its own plugin, or was
    saved before 1.0.414 (``cited_action_key``): it is the same as another that states none, of the
    same ``plugin`` and function, and never the same as one that states an action. A delegation that
    states none is the same as no other call (from 1.0.419): every one made since has a key, so it was
    saved before, and nothing says which agent it called. The label a person reads is not part of it.
    """
    if not call.get('action') and (call.get('plugin'), call.get('function')) == _DELEGATION_CALL:
        return False
    return all(call.get(name) == other.get(name) for name in ('action', 'plugin', 'function'))


def made_good(records, position):
    """Whether a later call made good the failed call at ``position`` (from 1.0.329).

    ``records`` are a route's calls in order, each with ``action``, ``plugin``, ``function``,
    ``outcome`` and ``arguments``, and for a failed call ``refused`` and ``error_type``. Only a
    call of the same function of the same action makes one good (``_same_function``, from
    1.0.414): a delegation to another agent, or the same operation of another action of the same
    type, never does. A failed call is made good by the same call made again and answered, with
    data or with "not there" (from 1.0.414). When it was refused for what it asked and so did nothing, it is also made good by a later call
    of the same operation that returned: that is the corrected request. The operation is the
    function, or for one that runs any operation of its action the one it was told to run
    (``called_operation``; from 1.0.414). Before, a refused write was made good by any later call
    through the same function. That still holds for a call refused for the operation it named
    (``name_refused``, see ``refused_operation_name``): it ran none, so its corrected request
    names another, and the refusal does not say which. A record whose ``arguments`` are not an
    object states ``called`` itself. A call whose answer was lost is never made good, because it may have been carried
    out. The action step, an agent step and a saved workflow's task all read this.
    """
    def called(call):
        return call['called'] if 'called' in call else called_operation(call.get('function'), call.get('arguments'))

    record = records[position]
    if record.get('outcome') != CALL_FAILED or record.get('error_type') == OUTCOME_UNKNOWN_ERROR_TYPE:
        return False
    refused = bool(record.get('refused'))
    ran_none = refused and bool(record.get('name_refused'))
    operation = called(record) if refused else None
    return any(
        _same_function(later, record) and (
            (
                later.get('outcome') in (CALL_RETURNED, CALL_NOT_FOUND)
                and later.get('arguments') == record.get('arguments')
            ) or (
                later.get('outcome') == CALL_RETURNED
                and (ran_none or (operation is not None and called(later) == operation))
            )
        )
        for later in records[position + 1:]
    )


# --------------------------------------------------------------------------------------
# What one search or call covered (from 1.0.414)
# --------------------------------------------------------------------------------------
#
# A result alone does not say what was asked for it. An empty web search, a search that was
# turned off and one the provider refused all reached an answer as "no sources", so "No updates
# were found." was held to be true whether or not anything had been searched (run 27, WF-09). Each
# producer states one record per search or call with ``request_record``: what it came to, what
# was sent, how many things came back and how current they are when the source says so. A step's
# records travel together (``request_coverage``), and the server, not a model, reads from them
# whether "nothing was found" was checked and writes the lines a person reads.

# Nothing was sent: the search is turned off, or there was nothing to send.
CALL_NOT_ASKED = 'not_asked'
# A result with no record: made before 1.0.414, or by a step that is not one search or call. It
# is never read as unchecked.
COVERAGE_NOT_RECORDED = 'not_recorded'
COVERAGE_OUTCOMES = (CALL_RETURNED, CALL_NOT_FOUND, CALL_NOT_ASKED, CALL_FAILED)
# The outcomes in which a source gave no answer to what was asked of it.
UNCHECKED_OUTCOMES = frozenset({CALL_NOT_ASKED, CALL_FAILED})

# Why nothing was sent. Closed; each has this application's sentence for it.
NOT_ASKED_REASONS = {
    'search_disabled': 'Web search is turned off.',
    'empty_query': 'There was no search text to send.',
    'no_link': 'The request held no link to read.',
    'cancelled': 'It was cancelled before it completed.',
    'dependency_unavailable': 'A step it needed did not complete.',
}

# What says how current a result is: the source itself, only the time it was read, or nothing.
AS_OF_SOURCE_STATED, AS_OF_RETRIEVED_AT, AS_OF_UNKNOWN = 'source_stated', 'retrieved_at', 'unknown'
AS_OF_BASES = (AS_OF_SOURCE_STATED, AS_OF_RETRIEVED_AT, AS_OF_UNKNOWN)

REQUEST_COVERAGE_VERSION = 1
MAX_COVERAGE_RECORDS = 20
MAX_REQUEST_FIELDS = 12
MAX_REQUEST_CHARS = 300
# All of a request's names and values together. A call's arguments may hold whole documents.
MAX_REQUEST_TOTAL_CHARS = 600
# The most records a model is given of one step; ``request_count`` says how many there were.
MAX_READER_RECORDS = 10
_MAX_NAME_CHARS = 200
_MAX_FIELD_NAME_CHARS = 60
_CLOSED_CODE = re.compile(r'[a-z][a-z0-9_]{0,79}')

# The application's name for what each capability asks, wherever its record is written.
REQUEST_LABELS = {
    'web_search': 'Web search', 'url_fetch': 'Linked page', 'deep_research': 'Research',
    'document_search': 'Document search', 'conversation_search': 'Conversation search',
    'case_conversation_search': 'Case conversation search', 'own_conversation_search': 'Search of your conversations',
}

COVERAGE_NOTE_HEADING = 'What was checked for this answer:'
SEARCHED_NOTHING_RETURNED = 'Searched: nothing returned'
NOT_CHECKED = 'Not checked'
NO_DATE_STATED = 'The source did not say how current its data is.'
NO_SOURCE_NAMED = 'The search service answered without naming a source.'
MAX_COVERAGE_LINES = 8
_LINE_REQUEST_CHARS = 160


def _short(value, limit=_MAX_NAME_CHARS):
    return ' '.join(value.split())[:limit] if isinstance(value, str) else ''


def _bounded_request(request):
    """The arguments as sent, each within its limit. Nothing in them is interpreted."""
    bounded, left = {}, MAX_REQUEST_TOTAL_CHARS
    for name, value in list((request or {}).items())[:MAX_REQUEST_FIELDS]:
        name = str(name)[:_MAX_FIELD_NAME_CHARS]
        if not (value is None or isinstance(value, (bool, int, float))):
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
            value = text[:max(0, min(MAX_REQUEST_CHARS, left - len(name)))]
        left -= len(name) + len(str(value))
        if left < 0:
            break
        bounded[name] = value
    return bounded


def request_digest(request):
    """A digest of a request as it was sent, whole, so the same request is known again.

    Written from 1.0.414 for the next part of this work, which refuses a plan that repeats a
    request the provider refused; ``provider_signal`` is kept for the same. Nothing reads them yet.
    """
    text = json.dumps(request or {}, ensure_ascii=False, sort_keys=True, default=str, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def stated_date(value):
    """``value`` as an ISO date or date-time when all of it is one, else ``None``.

    A date reaches a line the server writes, so text that is not a date is never kept.
    """
    if not isinstance(value, str) or len(value) > 40:
        return None
    text = value.strip()
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _moment(value):
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def as_of(*, stated=(), retrieved_at=None):
    """How current a result is: the dates its source states, else when it was read, else unknown.

    ``stated`` are dates typed fields of the source gave, never one read from a page's text. With
    several, ``value`` is the latest and ``earliest`` the first, by the day each is written with,
    which is what a line prints, and then by the moment. A value that is not a date or a date-time
    is no date.
    """
    dates = sorted(
        {value for value in map(stated_date, stated or ()) if value}, key=lambda value: (value[:10], _moment(value)),
    )
    if dates:
        return {
            'value': dates[-1], 'basis': AS_OF_SOURCE_STATED,
            **({'earliest': dates[0]} if dates[0] != dates[-1] else {}),
        }
    if stated_date(retrieved_at):
        return {'value': stated_date(retrieved_at), 'basis': AS_OF_RETRIEVED_AT}
    return {'value': None, 'basis': AS_OF_UNKNOWN}


def returned_count(value):
    """How many things a result holds, where its shape alone says it, else ``None``.

    Known only for a result that is itself a list. Which field of an object is its result set is
    the service's to say, and is not guessed.
    """
    if not isinstance(value, (list, str)) and isinstance(getattr(value, 'data', None), (list, str)):
        value = value.data
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    return len(value) if isinstance(value, list) else None


def request_record(
    outcome, *, label, capability_id=None, function=None, request=None, count=None, current=None,
    code=None, message=None, provider_signal=None, reads_only=True, corrected=False, no_source=False,
):
    """One search or call: what was asked, what came back, and how current it is.

    ``label`` is the application's name for what was asked ("Web search"). ``request`` are the
    arguments as sent, with secrets already removed. ``count`` is how many things came back, or
    None when the producer cannot know. ``code`` says why nothing was asked
    (``NOT_ASKED_REASONS``) or is the failure's closed code, whose application-owned sentence is
    ``message``. ``reads_only`` is false for a call not known to have only read: whether it was
    done is not a question of coverage. ``corrected`` is a failed call a later one made good.
    ``no_source`` is a search answered with text that named no source.

    The outcome is the producer's, and is never changed here: a search that counts its own results
    states ``not_found`` for none (``search_outcome``), and a function call's is its call record's.
    """
    if outcome not in COVERAGE_OUTCOMES:
        raise ValueError('A request record states one of the coverage outcomes.')
    count = count if type(count) is int and count >= 0 else None
    record = {
        'outcome': outcome, 'label': _short(label) or 'Request',
        'request': _bounded_request(request), 'request_sha256': request_digest(request),
        'returned_count': 0 if outcome == CALL_NOT_FOUND else count if outcome == CALL_RETURNED else None,
        'as_of': dict(current) if isinstance(current, dict) else as_of(),
    }
    for name, value in (('capability_id', capability_id), ('function', function)):
        if isinstance(value, str) and value:
            record[name] = value[:_MAX_NAME_CHARS]
    if outcome in UNCHECKED_OUTCOMES:
        if isinstance(code, str) and _CLOSED_CODE.fullmatch(code):
            record['code'] = code
        reason = NOT_ASKED_REASONS.get(code) if outcome == CALL_NOT_ASKED else message
        if _short(reason):
            record['message'] = _short(reason, MAX_REQUEST_CHARS)
        if isinstance(provider_signal, str) and _CLOSED_CODE.fullmatch(provider_signal):
            record['provider_signal'] = provider_signal
    if not reads_only:
        record['reads_only'] = False
    if corrected and outcome == CALL_FAILED:
        record['corrected'] = True
    if no_source and outcome == CALL_RETURNED:
        record['no_source'] = True
    return record


def search_outcome(count):
    """What a search that was answered came to, by how many results its producer counted."""
    return CALL_NOT_FOUND if type(count) is int and count == 0 else CALL_RETURNED


def request_coverage(records):
    """What a step's searches and calls covered together, or None when it made none.

    The step's outcome is ``returned`` when anything came back, else ``not_found`` when any source
    answered with nothing, else ``failed`` when any request failed, else ``not_asked``. A failed
    call a later one made good does not count. The list is bounded, and what did not come back is
    kept first.
    """
    records = [record for record in records or () if isinstance(record, dict) and record.get('outcome') in COVERAGE_OUTCOMES]
    if not records:
        return None
    outcomes = {record['outcome'] for record in records if not record.get('corrected')}
    kept = sorted(range(len(records)), key=lambda index: (records[index]['outcome'] == CALL_RETURNED, index))
    return {
        'version': REQUEST_COVERAGE_VERSION,
        'outcome': next(
            outcome for outcome in (CALL_RETURNED, CALL_NOT_FOUND, CALL_FAILED, CALL_NOT_ASKED)
            if outcome in outcomes
        ) if outcomes else CALL_FAILED,
        'request_count': len(records),
        'requests': [dict(records[index]) for index in sorted(kept[:MAX_COVERAGE_RECORDS])],
    }


_READER_FIELDS = ('outcome', 'label', 'function', 'request', 'returned_count', 'code', 'message', 'corrected', 'no_source')


def coverage_for_reader(coverage):
    """A step's coverage as a model reads it beside the step's result, or ``{}``.

    What was asked, what it came to, why, and a date that is known. The digest, the version, the
    capability and the provider's signal are for the server alone. At most ``MAX_READER_RECORDS``
    records are given, what did not come back first; ``request_count`` is of them all.
    """
    records = [
        record for record in ((coverage.get('requests') if isinstance(coverage, dict) else None) or ())
        if isinstance(record, dict)
    ]
    if not records:
        return {}
    first = sorted(range(len(records)), key=lambda index: (records[index].get('outcome') == CALL_RETURNED, index))
    return {
        'outcome': coverage_outcome(coverage), 'request_count': coverage.get('request_count', len(records)),
        'requests': [
            {
                **{name: records[index][name] for name in _READER_FIELDS if records[index].get(name) is not None},
                **({'as_of': dict(records[index]['as_of'])} if (records[index].get('as_of') or {}).get('value') else {}),
            }
            for index in sorted(first[:MAX_READER_RECORDS])
        ],
    }


def value_for_reader(value):
    """A step's saved value as a model reads it: its coverage is the reader's copy, the rest as saved."""
    if not isinstance(value, dict) or not isinstance(value.get('request_coverage'), dict):
        return value
    return {**value, 'request_coverage': coverage_for_reader(value['request_coverage'])}


def source_value(value):
    """A step's value as the server reads it for what a source holds: without the record beside it.

    The record is the server's own: the query as sent, the link asked for, the time a search was
    made. None of it is something a source said. Whatever walks a value without knowing its fields
    reads this, so the record is never taken for a recipient, a time or a citation.
    """
    record = value.get('request_coverage') if isinstance(value, dict) else None
    if not isinstance(record, dict) or not isinstance(record.get('requests'), list):
        return value
    return {name: item for name, item in value.items() if name != 'request_coverage'}


def call_request_record(call, *, label, capability_id=None):
    """The record of one function call an action or an agent made, from its typed outcome.

    ``call`` holds ``function``, ``outcome`` and ``arguments`` (secrets already removed), and where
    they are known ``count``, ``error_type``, ``status_code``, ``reads_only`` and ``corrected``.
    """
    status = call.get('status_code')
    return request_record(
        call['outcome'], label=label, capability_id=capability_id, function=call.get('function'),
        request=call.get('arguments'), count=call.get('count'), code=call.get('error_type'),
        message=(
            f'The service answered with HTTP {status}.' if type(status) is int and 100 <= status <= 599
            else 'The call failed.'
        ),
        reads_only=call.get('reads_only') is True, corrected=call.get('corrected') is True,
    )


def coverage_outcome(coverage):
    """What a step's coverage came to; ``not_recorded`` for a result that has none."""
    outcome = coverage.get('outcome') if isinstance(coverage, dict) else None
    return outcome if isinstance(outcome, str) and outcome in COVERAGE_OUTCOMES else COVERAGE_NOT_RECORDED


def answer_input(name, coverage):
    """One result an answer was to read, with what it covered."""
    return {
        'input': _short(name), 'outcome': coverage_outcome(coverage),
        'requests': [
            record for record in ((coverage.get('requests') if isinstance(coverage, dict) else None) or ())
            if isinstance(record, dict)
        ],
    }


# What an answer is given beside the results of its searches, reads and calls, by the name of its
# evidence piece, in a chat's answer step and in a saved workflow's task. True counts as a source
# read for the answer: "nothing was found" may be about it. False does not, with the reason. A kind
# not listed counts as read, so nothing new is ever taken as unchecked.
ANSWER_EVIDENCE_READ = {
    # Content read for this answer.
    'existing_workflows': True, 'native_audit_contract': True,
    'hybrid_citations': True, 'web_search_citations': True, 'workflow_reference_sources': True,
    'reference': True, 'analysis': True, 'saved': True,
    'earlier_tasks': True,  # A workflow task's own inputs, only when the task was given one.
    # A tool call states what it came to in its own record, which is among the inputs.
    'tool': False,
    # The request itself: every answer has it, and it is what is asked, not where it is looked for.
    'user_provided_content': False, 'submitted_task_context': False,
    # Background most answers have. Counted, it would turn the rule off after a chat's first turn.
    'conversation_history': False, 'saved_memory': False,
    # The server's own facts: the clock, what could not be read, and what the run itself makes.
    'turn_context': False, 'unavailable_inputs': False, 'images': False, 'proposed_workflows': False,
    # What became of each saved workflow the plan started, given whether or not its result is in
    # this answer. A result that is in it is one of the inputs.
    'started_workflows': False,
}


def answer_reads(inputs, evidence=()):
    """What an answer was given to read, each with what it came to: the one rule of both routes.

    ``inputs`` are the results of its searches, reads and calls (``answer_input``). ``evidence`` are
    the names of the other pieces it was given, each a kind, or a kind and a position after a colon.
    """
    kinds = {str(name).partition(':')[0] for name in evidence or ()}
    return [
        *(item for item in inputs or () if isinstance(item, dict)),
        *(answer_input(kind, None) for kind in sorted(kinds) if ANSWER_EVIDENCE_READ.get(kind, True)),
    ]


def unchecked_inputs(inputs):
    """The inputs that show nothing was checked, when that is so of every input; else ``[]``.

    An answer's "nothing was found" was checked when any result it was to read came back, was
    answered with nothing, or has no record. With no result to read there is nothing to say.
    """
    inputs = [item for item in inputs or () if isinstance(item, dict)]
    if not inputs or any(item.get('outcome') not in UNCHECKED_OUTCOMES for item in inputs):
        return []
    return [
        {
            'input': item.get('input') or '', 'outcome': item['outcome'],
            **next(({'code': record['code']} for record in item.get('requests') or () if record.get('code')), {}),
        }
        for item in inputs
    ]


def answer_inputs(steps, step_id, coverage, *, held=()):
    """What an answer step was to read and what each came to (from 1.0.414).

    ``steps`` are the plan's and ``coverage`` each step's record by step ID. A gather step states
    its own record. An answer written from other answers read what those read, so a compose step is
    followed to the steps it reads. A step of any other kind reads its own sources, and a result
    with no record is ``not_recorded``: neither is ever taken as unchecked. ``held`` names the
    inputs the answer step holds: one that is not held counts only when it is a gather step's.
    """
    by_id = {step.get('step_id'): step for step in steps or () if isinstance(step, dict)}
    coverage = coverage if isinstance(coverage, dict) else {}
    found, seen = [], set()

    def follow(consumer, top):
        for name, value in ((consumer or {}).get('inputs') or {}).items():
            binding = value.get('binding') if isinstance(value, dict) else None
            source = binding.get('step_id') if isinstance(binding, dict) else None
            producer = by_id.get(source)
            if producer is None:
                # An earlier turn's result: its own record is the reader's to give.
                if not top or name in held:
                    found.append(answer_input(name, None))
                continue
            if source in seen:
                continue
            seen.add(source)
            if producer.get('capability_id') == 'compose' and producer.get('inputs'):
                follow(producer, False)
            elif producer.get('role') == 'gather' or not top or name in held:
                found.append({**answer_input(name, coverage.get(source)), 'step_id': source})

    follow(by_id.get(step_id), True)
    return found


def _line_text(value, limit=_LINE_REQUEST_CHARS):
    """Text of a request as one plain line: no Markdown of it is rendered."""
    text = _short(value, limit + 1)
    text = text if len(text) <= limit else text[:limit - 1].rstrip() + '…'
    for character in '\\`*_[]<>|':
        text = text.replace(character, '\\' + character)
    return text


def _asked(record):
    """What was asked, in the application's name for it and the arguments as sent."""
    request = record.get('request') if isinstance(record.get('request'), dict) else {}
    label = _line_text(record.get('label') or 'Request')
    kind = request.get('result_type')
    if isinstance(kind, str) and kind:
        label = f'{label} ({_line_text(kind)})'  # One search may ask for several kinds of result.
    function = record.get('function')
    if not function:
        text = next((request[name] for name in ('query', 'url') if isinstance(request.get(name), str)), '')
        return f'{label} "{_line_text(text)}"' if text.strip() else label
    values = ', '.join(
        f'{name}: {value}' for name, value in request.items() if value is not None and str(value).strip()
    )
    return f'{label}, {_line_text(function)}' + (f' ({_line_text(values)})' if values else '')


def coverage_lines(records):
    """The lines a person reads about what was checked, from the records alone.

    One for each read that returned nothing, was not made or failed, and one for each source that
    states how current it is. A failed call made good, and a call not known to have only read, have
    none. The same request is said once. What was not checked comes first, then what returned
    nothing, so neither is among the lines left out when there are many.
    """
    lines = []
    stated = [
        record for record in records or ()
        if isinstance(record, dict) and not record.get('corrected') and record.get('reads_only') is not False
    ]
    for record in sorted(stated, key=lambda record: (
        0 if record.get('outcome') in UNCHECKED_OUTCOMES else 1 if record.get('outcome') == CALL_NOT_FOUND else 2
    )):
        outcome, current = record.get('outcome'), record.get('as_of')
        current = current if isinstance(current, dict) else {}
        dated = ''
        latest = stated_date(current.get('value')) if current.get('basis') == AS_OF_SOURCE_STATED else None
        if latest:
            earliest = stated_date(current.get('earliest'))
            dated = (
                f'The sources state dates from {earliest[:10]} to {latest[:10]}.'
                if earliest and earliest[:10] != latest[:10] else f'The source states the date {latest[:10]}.'
            )
        if outcome == CALL_NOT_FOUND:
            line = f'{SEARCHED_NOTHING_RETURNED}. {_asked(record)}. {dated or NO_DATE_STATED}'
        elif outcome in UNCHECKED_OUTCOMES:
            reason = record.get('message')
            line = f'{NOT_CHECKED}. {_asked(record)}.' + (f' {_short(reason, 300)}' if reason else '')
        elif outcome == CALL_RETURNED and record.get('no_source'):
            line = f'{_asked(record)}. {NO_SOURCE_NAMED}'
        elif outcome == CALL_RETURNED and dated:
            line = f'{_asked(record)}. {dated}'
        else:
            continue
        if line not in lines:
            lines.append(line)
    if len(lines) > MAX_COVERAGE_LINES:
        rest = len(lines) - MAX_COVERAGE_LINES + 1
        lines = [*lines[:MAX_COVERAGE_LINES - 1], f'And {rest} more.']
    return lines


def coverage_note(records):
    """The note a reply carries about what was checked for it, or ``''``."""
    lines = coverage_lines(records)
    return COVERAGE_NOTE_HEADING + '\n' + '\n'.join(f'- {line}' for line in lines) if lines else ''
