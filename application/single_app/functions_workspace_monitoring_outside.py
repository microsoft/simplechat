# functions_workspace_monitoring_outside.py
"""What monitoring asks outside the workspace, what came back, and what was already judged.

There are two kinds of source: the web search, and each of the group's agents the Owner chose. A web
search is sent only a follow-up's search text, or its title when nobody wrote one. An agent is given
the follow-up's title, detail and search text. The group's documents are never sent to either. Every
record says which source it is about, so what one source returned never counts as seen for another.

Three kinds of record in ``group_monitoring_records`` keep track,
and nobody can delete one:

- ``outside_search``: one search, or one request to an agent. It is saved before it is sent, so nothing
  leaves unrecorded;
- ``seen_result``: one result judged for one follow-up: a web page, or what an agent gave a reference
  for. It is not judged for it again, unless the source gives a newer date for it, or a person changed
  the follow-up's wording and asked for that;
- ``outside_check``: when a source was last asked about a follow-up, and with which texts.

``passages_of_search`` reads what a search returned. A finding must quote it, so each web page is kept
only with the text that names it as the source.
"""

import hashlib
import json
import re
import uuid

from cosmos_document_utils import normalize_cosmos_document
from functions_source_review import normalize_review_url
from functions_web_search_results import SOURCE_LIST_HEADING
from functions_workspace_monitoring import monitoring_container, utc_now
from functions_workspace_monitoring_policy import (
    FINDING_DISMISSED, RECORD_FINDING, RECORD_OUTSIDE_CHECK, RECORD_OUTSIDE_SEARCH, RECORD_SEEN_RESULT,
    OUTSIDE_INTERVALS, SOURCE_WEB, looks_outside, sortable_date,
)


TITLE_MAX_LENGTH = 300
# Results a source returned that nothing could rest on: a page without its text, and what an agent gave
# no reference for, or a reference none of its lookups returned.
UNUSABLE_RESULTS = ('without_text', 'without_reference', 'without_source')
AGENT_DETAILS = ('tool_calls', 'refused_calls', 'left_out', 'has_tools', 'without_reference', 'without_source')
JUDGED_FINDING, JUDGED_NOT_RELEVANT, JUDGED_REFUSED = 'finding', 'not_relevant', 'refused'
_LINK = re.compile(r'\[([^\]]*)\]\((https?://[^\s)]+)(?:\s+"[^"]*")?\)')
_ADDRESS = re.compile(r'https?://[^\s)\]">]+')


def _rows(group_id, record_type, conditions=(), parameters=None, tail=''):
    return [normalize_cosmos_document(row) for row in monitoring_container().query_items(
        query=f'SELECT * FROM c WHERE {" AND ".join(("c.record_type = @record_type", *conditions))}{tail}',
        parameters=[
            {'name': name, 'value': value} for name, value in {'@record_type': record_type, **(parameters or {})}.items()
        ],
        partition_key=group_id,
    )]


def _identity(prefix, *parts):
    return f'{prefix}_{hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()}'


def agent_source(agent_id):
    return f'agent:{agent_id}'


# ---------------------------------------------------------------------------
# Which follow-ups to check
# ---------------------------------------------------------------------------

def search_texts(follow_up):
    """Exactly what is sent to the web search for a follow-up, one search each."""
    return follow_up.get('search_text') or [follow_up['title']]


def told_to_agent(follow_up):
    """Exactly what an agent is told about a follow-up."""
    return {
        'title': follow_up['title'], 'detail': follow_up.get('detail') or '',
        'search_terms': follow_up.get('search_text') or [],
    }


def _asked(follow_up, source):
    """Changes when the next check would send something else, or judge earlier results again."""
    sent = search_texts(follow_up) if source == SOURCE_WEB else told_to_agent(follow_up)
    asked = [sent, follow_up.get('outside_round') or 0]
    return hashlib.sha256(json.dumps(asked, ensure_ascii=False).encode('utf-8')).hexdigest()


def due_follow_ups(group_id, follow_ups, setup, now, source=SOURCE_WEB):
    """The ids of the follow-ups this source is due to be asked about, those waiting longest first.

    ``setup`` is what the Owner chose for the source: how often, and for which follow-ups.
    """
    checks = {row['follow_up_id']: row for row in _rows(
        group_id, RECORD_OUTSIDE_CHECK, ['c.source = @source'], {'@source': source},
    )}
    interval = OUTSIDE_INTERVALS[setup['how_often']] * 24 * 60 * 60
    due = []
    for follow_up in follow_ups:
        if not looks_outside(follow_up, setup):
            continue
        check = checks.get(follow_up['id']) or {}
        if check.get('asked') != _asked(follow_up, source) or now - check['checked_at'] >= interval:
            due.append((check.get('tried_at') or 0, follow_up['id']))
    return [identity for _tried_at, identity in sorted(due)]


def note_check(group_id, run_id, follow_up, now, *, complete, source=SOURCE_WEB):
    """Remember that a follow-up was tried now. Only a complete check waits for its next time."""
    identity = _identity('c', group_id, source, follow_up['id'])
    known = next(iter(_rows(
        group_id, RECORD_OUTSIDE_CHECK, ['c.source = @source', 'c.follow_up_id = @follow_up_id'],
        {'@source': source, '@follow_up_id': follow_up['id']},
    )), {})
    monitoring_container().upsert_item(body={
        'id': identity, 'group_id': group_id, 'record_type': RECORD_OUTSIDE_CHECK, 'source': source,
        'follow_up_id': follow_up['id'], 'tried_at': now, 'last_run_id': run_id,
        'asked': _asked(follow_up, source) if complete else known.get('asked') or '',
        'checked_at': now if complete else known.get('checked_at') or 0,
    })


# ---------------------------------------------------------------------------
# What left the workspace
# ---------------------------------------------------------------------------

def start_search(group_id, run_id, follow_up, text, agent=None):
    """Record a search, or a request to ``agent``, before it is sent."""
    record = {
        'id': f'w_{uuid.uuid4()}', 'group_id': group_id, 'record_type': RECORD_OUTSIDE_SEARCH,
        'source': agent_source(agent['id']) if agent else SOURCE_WEB,
        **({'agent_id': agent['id'], 'agent_name': agent['name']} if agent else {}),
        'run_id': run_id, 'follow_up_id': follow_up['id'], 'follow_up_title': follow_up['title'], 'text': text,
        'at': utc_now(), 'state': 'sent', 'failure': None, 'results': None, 'addresses': [],
    }
    monitoring_container().create_item(body=record)
    return record


def finish_search(record, answer):
    """Add what came back. A search that stays ``sent`` was sent, and its run stopped before the answer.

    For an agent that is also how many lookups it made, those that were refused, the actions it had to
    do without, and the results that could not be used.
    """
    monitoring_container().upsert_item(body={
        **record, 'state': 'failed' if answer['failed'] else 'answered', 'failure': answer['failed'],
        'results': None if answer['failed'] else sum(
            (len(answer['results']), *(answer.get(name) or 0 for name in UNUSABLE_RESULTS))
        ),
        'addresses': [result['address'] for result in answer['results']],
        **{name: answer[name] for name in AGENT_DETAILS if name in answer},
    })


def searches_of_run(group_id, run_id):
    """Every search and every request to an agent that a run sent, oldest first, for the run's page."""
    return [
        {name: row.get(name) for name in (
            'id', 'source', 'follow_up_id', 'follow_up_title', 'text', 'at', 'state', 'failure', 'results', 'addresses',
            *(('agent_id', 'agent_name', *AGENT_DETAILS) if row['source'] != SOURCE_WEB else ()),
        )}
        for row in _rows(group_id, RECORD_OUTSIDE_SEARCH, ['c.run_id = @run_id'], {'@run_id': run_id}, ' ORDER BY c.at ASC')
    ]


# ---------------------------------------------------------------------------
# What was already judged
# ---------------------------------------------------------------------------

def new_results(group_id, follow_up, results, source=SOURCE_WEB):
    """The results this follow-up has not been judged against, each with the round it is judged in."""
    seen = {row['address']: row for row in _rows(
        group_id, RECORD_SEEN_RESULT, ['c.source = @source', 'c.follow_up_id = @follow_up_id'],
        {'@source': source, '@follow_up_id': follow_up['id']},
    )}
    current = follow_up.get('outside_round') or 0
    dismissed = None
    fresh = []
    for result in results:
        before = seen.get(result['address'])
        if before is not None and not (before['source_date'] and result['source_date'] > before['source_date']):
            if before['round'] >= current:
                continue
            if before['judged'] == JUDGED_FINDING:
                if dismissed is None:
                    dismissed = {row['id'] for row in _rows(
                        group_id, RECORD_FINDING, ['c.follow_up_id = @follow_up_id', 'c.state = @state'],
                        {'@follow_up_id': follow_up['id'], '@state': FINDING_DISMISSED},
                    )}
                if before['finding_id'] not in dismissed:
                    continue  # It waits for a review or was accepted, so asking again adds nothing.
        fresh.append({**result, 'round': current})
    return fresh


def note_judged(group_id, run_id, follow_up, result, judged, finding_id=None, source=SOURCE_WEB):
    monitoring_container().upsert_item(body={
        'id': _identity('s', group_id, source, follow_up['id'], result['address']),
        'group_id': group_id, 'record_type': RECORD_SEEN_RESULT, 'source': source,
        'follow_up_id': follow_up['id'], 'address': result['address'], 'title': result['title'],
        'source_date': result['source_date'], 'round': result['round'], 'judged': judged, 'finding_id': finding_id,
        'run_id': run_id, 'at': utc_now(),
    })


# ---------------------------------------------------------------------------
# Reading what a search returned
# ---------------------------------------------------------------------------

def _addresses(text):
    """Every web address in a text, in the one form its page is known by."""
    found = (normalize_review_url(address)[0] for address in _ADDRESS.findall(text))
    return list(dict.fromkeys(address for address in found if address))


def _readable(text):
    """The words alone: a link becomes its label, and a source number or a bare address goes away."""
    text = _LINK.sub(lambda link: '' if link[1].strip().isdecimal() or '://' in link[1] else link[1], text)
    return _ADDRESS.sub('', text).strip()


def _texts_by_address(text):
    """The parts of a search's answer that name each address as their source.

    A paragraph with one address belongs to it. In one with several, only the lines that name an
    address belong to it, so a quote can't be credited to its neighbor in a list.
    """
    texts = {}
    for paragraph in re.split(r'\n\s*\n', text):
        several = len(_addresses(paragraph)) > 1
        for part in paragraph.splitlines() if several else [paragraph]:
            readable = _readable(part)
            for address in _addresses(part) if readable else ():
                texts.setdefault(address, []).append(readable)
    return {address: '\n'.join(parts) for address, parts in texts.items()}


def passages_of_search(messages, citations):
    """What a search returned, as ``(results, without_text)``.

    Each result is one web page: its address, title, date and the text to quote. ``without_text`` counts
    pages the search named without saying anything from them. No finding can rest on those.

    A provider that returns pages gives each one's own text. The other gives one written answer with
    links, so there the text is what the answer says with that page as its source.
    """
    answer = '\n\n'.join(
        str(message.get('content') or '').partition(SOURCE_LIST_HEADING)[0].partition('\n')[2] for message in messages
    )
    linked = _texts_by_address(answer) if any(not citation.get('description') for citation in citations) else {}
    results, without_text = {}, 0
    for citation in citations:
        address = normalize_review_url(citation.get('url'))[0]
        if not address or address in results:
            continue
        text = str(citation.get('description') or linked.get(address) or '').strip()
        if text:
            results[address] = {
                'address': address, 'title': str(citation.get('title') or address)[:TITLE_MAX_LENGTH], 'text': text,
                'source_date': sortable_date(citation.get('last_updated_at')),
            }
        else:
            without_text += 1
    return list(results.values()), without_text
