# functions_web_search_results.py
"""Import-light helpers for turning a Foundry web search reply into usable context.

``perform_web_search`` in ``functions_chat_web_search`` owns the Foundry call. These helpers only
read what it returned: they replace Foundry's citation placeholders with links to the
sources they annotate, and they describe a provider failure by its type and HTTP status
without keeping any provider text. Both ordinary chat and orchestration use them.

Version: 1.0.162
Run status, incomplete reason, run read state and cause types in a failure's facts: 1.0.89
The typed cause of a search that gave up, for the reply model and for the reply's note: 1.0.162
"""

import asyncio
import json
import re


# Foundry agent annotation placeholders, e.g. 【3:1†source】. Bounded so ordinary text using
# the same brackets is not consumed.
FOUNDRY_CITATION_MARKER_PATTERN = re.compile(r'【[^】]{0,40}†[^】]{0,80}】')

_CONNECTION_ERROR_NAMES = frozenset({
    'ServiceRequestError', 'APIConnectionError', 'ClientConnectorError', 'ClientConnectionError',
})
# A provider's run code, status or reason is a short word; a type name is an identifier.
_PROVIDER_NAME = re.compile(r'[a-z][a-z0-9_]{0,63}')
_TYPE_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,79}')
# Whether the failed search's run was read (foundry_agent_runtime.RUN_READ_STATES).
_RUN_READ_STATES = frozenset({'run', 'no_run', 'not_started', 'unknown'})
_CAUSE_DEPTH = 6


def link_foundry_citation_markers(content, citations):
    """Replace Foundry citation placeholders with numbered links to the sources they annotate.

    Returns the linked text and the ordered sources, one per distinct URL. A placeholder whose
    annotation carries no usable URL is removed rather than left for the answer to repeat.
    """
    text = str(content or '')
    sources = []
    numbers = {}
    for citation in citations or []:
        if not isinstance(citation, dict):
            continue
        url = str(citation.get('url') or '').strip()
        if not url.lower().startswith(('http://', 'https://')):
            continue
        if url not in numbers:
            numbers[url] = len(numbers) + 1
            sources.append({
                'number': numbers[url],
                'title': str(citation.get('title') or url).strip()[:300] or url,
                'url': url,
            })
        marker = str(citation.get('quote') or citation.get('text') or '').strip()
        if marker and FOUNDRY_CITATION_MARKER_PATTERN.fullmatch(marker):
            text = text.replace(marker, f' [{numbers[url]}]({url})')
    return FOUNDRY_CITATION_MARKER_PATTERN.sub('', text), sources


def format_linked_search_results(heading, content, citations):
    """The augmentation text for one search: linked findings plus a numbered source list."""
    linked, sources = link_foundry_citation_markers(content, citations)
    lines = [f"[{source['number']}] {source['title']} - {source['url']}" for source in sources]
    return f'{heading}:\n{linked}' + (
        '\n\nSources (cite by number as markdown links):\n' + '\n'.join(lines) if lines else ''
    )


def _provider_name(value):
    return value if isinstance(value, str) and _PROVIDER_NAME.fullmatch(value) else None


def describe_web_search_exception(exc):
    """Structured facts about a provider failure: its type and HTTP status, never its text.

    From 1.0.89 also the provider run's status and ``incomplete_details.reason``, whether a
    run was read at all (``provider_run_read``), and the type names along the error's cause
    chain (``cause_types``). In run 18 six searches failed with no status and no provider
    code, and nothing recorded said why (OWEB-02). Every value is a closed name; no text.
    """
    status = None
    timeout = False
    connection = False
    provider_code = None
    run_status = None
    incomplete_reason = None
    run_read = None
    cause_types = []
    seen = set()
    current = exc
    for _depth in range(_CAUSE_DEPTH):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        name = type(current).__name__
        if _TYPE_NAME.fullmatch(name):
            cause_types.append(name)
        if _depth >= 4:
            current = current.__cause__ or current.__context__
            continue
        code = getattr(current, 'status_code', None)
        if not isinstance(code, int):
            code = getattr(getattr(current, 'response', None), 'status_code', None)
        if status is None and isinstance(code, int) and not isinstance(code, bool) and 400 <= code <= 599:
            status = code
        if isinstance(current, (TimeoutError, asyncio.TimeoutError)) or 'Timeout' in name:
            timeout = True
        if isinstance(current, ConnectionError) or name in _CONNECTION_ERROR_NAMES:
            connection = True
        run_error = getattr(current, 'provider_run_error', None)
        if isinstance(run_error, dict):
            if provider_code is None and isinstance(run_error.get('code'), str):
                # Why the provider's own run ended, as the provider names it (from 1.0.2).
                provider_code = run_error['code'][:64]
            run_status = run_status or _provider_name(run_error.get('status'))
            incomplete_reason = incomplete_reason or _provider_name(run_error.get('incomplete_reason'))
        read = getattr(current, 'provider_run_read', None)
        if run_read is None and isinstance(read, str) and read in _RUN_READ_STATES:
            run_read = read
        current = current.__cause__ or current.__context__
    return {
        'error_type': type(exc).__name__,
        'provider_status': status,
        'provider_timeout': timeout,
        'provider_connection': connection,
        'provider_code': provider_code,
        'provider_run_status': run_status,
        'provider_incomplete_reason': incomplete_reason,
        'provider_run_read': run_read,
        'cause_types': cause_types,
    }


# What a web search run's status is when no search was asked of the provider at all.
_NOT_SEARCHED_STATUSES = frozenset({'disabled', 'empty_query'})


def web_search_unavailable_message(cause, *, attempts=1, waited_seconds=0):
    """The fact given to the reply model when a web search gave up, with its typed cause.

    ``cause`` is the provider-condition policy's (``provider_cause``): its code and this
    application's sentence for it. No provider text is passed on (from 1.0.162; before, the
    error's own text was, with a request to say the search "encountered an error").
    """
    fact = {
        'type': 'web_search_unavailable',
        'cause': cause['code'],
        'attempts': int(attempts or 1),
        'waited_seconds': int(waited_seconds or 0),
    }
    return {
        'role': 'system',
        'content': (
            '[WEB_SEARCH_UNAVAILABLE]\n'
            f'{json.dumps(fact)}\n'
            f"This web search returned no results. {cause['message']} The reply already shows "
            'the user that notice. Answer only from what you were given, and do not present '
            'current information as if it had been searched.'
        ),
    }


def web_search_unavailable_note(runs):
    """The note a reply carries when web searches of its turn gave up, or None.

    Written by the server from the runs' typed causes (``cause``, set when each search gave
    up), so the person is told the cause whatever the reply model wrote: how many of the
    turn's searches returned nothing, and the first such search's cause.
    """
    searched = [
        run for run in runs or ()
        if isinstance(run, dict) and run.get('status') not in _NOT_SEARCHED_STATUSES
    ]
    failed = [
        run for run in searched
        if run.get('success') is False and isinstance(run.get('cause'), dict)
        and isinstance(run['cause'].get('message'), str)
    ]
    if not failed:
        return None
    message = failed[0]['cause']['message']
    if len(failed) == len(searched):
        return f'**Web search returned no results for this reply.** {message}'
    return f'**{len(failed)} of {len(searched)} web searches returned no results.** {message}'


def note_web_search_unavailable(content, runs):
    """``content`` with the turn's web search note appended, when a search gave up."""
    note = web_search_unavailable_note(runs)
    text = str(content or '').rstrip()
    if not note or not text or note in text:
        return content
    return f'{text}\n\n{note}'
