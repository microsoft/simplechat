# functions_web_search_results.py
"""Import-light helpers for turning a Foundry web search reply into usable context.

``perform_web_search`` in ``route_backend_chats`` owns the Foundry call. These helpers only
read what it returned: they replace Foundry's citation placeholders with links to the
sources they annotate, and they describe a provider failure by its type and HTTP status
without keeping any provider text. Both ordinary chat and orchestration use them.

Version: 1.0.89
Run status, incomplete reason, run read state and cause types in a failure's facts: 1.0.89
"""

import asyncio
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
