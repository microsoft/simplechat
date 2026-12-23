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

from functions_call_outcomes import (
    CALL_FAILED, CALL_NOT_ASKED, CALL_RETURNED, as_of, coverage_note, request_record,
)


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


# Why no search was asked of the provider at all, by a run's status (functions_call_outcomes).
_NOT_ASKED_CODES = {'disabled': 'search_disabled', 'empty_query': 'empty_query', 'cancelled': 'cancelled'}
_NOT_SEARCHED_STATUSES = frozenset({'disabled', 'empty_query'})
WEB_SEARCH_LABEL = 'Web search'


def search_request_record(run, query, *, count=None, dates=(), result_type=None):
    """What one web search covered, from its run record's typed facts (from 1.0.425).

    ``query`` is the text as sent and ``count`` how many sources came back. ``dates`` are those the
    provider gave of its sources in a field of their own. A failed run states its typed cause.
    """
    run = run if isinstance(run, dict) else {}
    cause = run.get('cause') if isinstance(run.get('cause'), dict) else {}
    not_asked = _NOT_ASKED_CODES.get(run.get('status'))
    outcome = CALL_NOT_ASKED if not_asked else CALL_FAILED if run.get('success') is False else CALL_RETURNED
    return request_record(
        outcome, label=WEB_SEARCH_LABEL, capability_id='web_search',
        request={
            'query': str(query or '').strip(), **({'result_type': result_type} if result_type else {}),
        },
        count=count, current=as_of(stated=dates, retrieved_at=run.get('completed_at')),
        code=not_asked or run.get('failure_code'), message=cause.get('message'),
        provider_signal=run.get('provider_signal'),
    )


PAGE_LABEL = 'Linked page'
RESEARCH_PAGES_LABEL = 'Pages read in research'
PAGE_NOT_READ = 'The page could not be read.'


def page_request_records(review, *, capability_id):
    """What reading each linked page came to, from a source review's typed facts (from 1.0.425).

    A page's date is the one its own metadata states (``stated_date``), never one found in its text.
    """
    review = review if isinstance(review, dict) else {}
    pages = [page for page in review.get('pages') or () if isinstance(page, dict) and page.get('url')]
    skipped = [page for page in review.get('skipped') or () if isinstance(page, dict) and page.get('url')]
    return [
        *(request_record(
            CALL_RETURNED, label=PAGE_LABEL, capability_id=capability_id, request={'url': page['url']},
            current=as_of(stated=[page.get('stated_date')], retrieved_at=page.get('retrieved_at')),
        ) for page in pages),
        *(request_record(
            CALL_FAILED, label=PAGE_LABEL, capability_id=capability_id, request={'url': page['url']},
            code=page.get('skip_reason') or 'unreadable', message=PAGE_NOT_READ,
        ) for page in skipped),
    ]


def review_request_records(review, *, research):
    """The records of a turn's page reads: each page the person linked, or a research step's pages."""
    capability_id = 'deep_research' if research else 'url_fetch'
    if not research:
        return page_request_records(review, capability_id=capability_id)
    record = research_pages_record(review, capability_id=capability_id)
    return [record] if record else []


def research_pages_record(review, *, capability_id):
    """One record for the pages a research step read; None when it opened none.

    A research step chooses its own pages, so one it could not open is not something the person
    asked for: only a step that read none of those it tried has a failed record.
    """
    records = page_request_records(review, capability_id=capability_id)
    read = [record for record in records if record['outcome'] == CALL_RETURNED]
    if not records:
        return None
    if not read:
        return request_record(
            CALL_FAILED, label=RESEARCH_PAGES_LABEL, capability_id=capability_id,
            code='unreadable', message='None of the pages found could be read.',
        )
    return request_record(
        CALL_RETURNED, label=RESEARCH_PAGES_LABEL, capability_id=capability_id, count=len(read),
        current=as_of(stated=[
            page.get('stated_date') for page in review.get('pages') or () if isinstance(page, dict)
        ]),
    )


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
            f"This web search was not completed. {cause['message']} The reply already shows "
            'the user that notice. Answer only from what you were given, and do not present '
            'current information as if it had been searched.'
        ),
    }


def web_search_unavailable_note(runs):
    """The note a reply carries when web searches of its turn gave up, or None.

    Written by the server from the runs' typed causes (``cause``, set when each search gave
    up), so the person is told the cause whatever the reply model wrote: how many of the
    turn's searches were not completed, and the first such search's cause. Before 1.0.425 it said
    they "returned no results", which is what a search that was answered with nothing did.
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
        return f'**Not checked: the web search for this reply was not completed.** {message}'
    return f'**Not checked: {len(failed)} of {len(searched)} web searches were not completed.** {message}'


def note_web_searches(content, runs, call_records=()):
    """``content`` with what the server records of the turn's searches and calls appended.

    A search that gave up is stated by its typed cause (from 1.0.162). From 1.0.425 the reply also
    states each search or read that was answered with nothing, and each date a source gives its
    data (``call_records`` are the turn's other reads, as ``functions_call_outcomes`` records them).
    """
    records = [
        run['request_coverage'] for run in runs or ()
        if isinstance(run, dict) and isinstance(run.get('request_coverage'), dict)
        # What gave up is said by its cause below, once for all of them, and a search that is
        # turned off for the turn is not news to the person who asked.
        and run['request_coverage'].get('outcome') not in (CALL_FAILED, CALL_NOT_ASKED)
    ]
    text = str(content or '').rstrip()
    if not text:
        return content
    noted = text
    for note in (web_search_unavailable_note(runs), coverage_note([*records, *call_records])):
        if note and note not in noted:
            noted = f'{noted}\n\n{note}'
    return noted if noted != text else content
