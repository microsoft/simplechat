#!/usr/bin/env python3
# test_web_search_coverage_earlier_sources_and_targeted_follow_ups.py
"""
Functional test for classic chat web search coverage with earlier cited sources and targeted
follow-ups.
Version: 1.0.131
Implemented in: 1.0.131

This test ensures that the classic chat coverage check sees the web sources earlier replies
cited as typed items, can ask for one of them to be re-read by its id through the URL Access
path, gives each missing item its own follow-up (at most two), runs no follow-up when the first
search answers the question, and tells the reply model only what is still missing.
"""

import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'application', 'single_app'))

from functions_web_search_coverage import (  # noqa: E402
    WEB_SEARCH_COVERAGE_MAX_FOLLOW_UPS,
    check_web_search_coverage,
    earlier_cited_web_sources,
    web_search_not_found_message,
)

TFR_PAGE = 'https://www.faa.gov/pilots/safety/notams_tfr'
TFR_MAP = 'https://tfr.faa.gov/tfr3/'
WEB07_QUESTION = "Stick to the faa.gov source you used and tell me which regulation number it's based on."
WEB06_QUESTION = "Did FEMA's IHP maximum award change between FY 2025 and FY 2026?"


class _Completions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(reply)))])


def _client(*replies):
    completions = _Completions(replies)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def _payload(request):
    return json.loads(request['messages'][1]['content'])


def _schema(request):
    return request['response_format']['json_schema']['schema']


def _web07_earlier_replies():
    return [
        {'web_search_citations': [
            {'url': TFR_PAGE, 'title': 'NOTAMs and TFRs'},
            {'url': TFR_MAP, 'title': 'TFR map'},
        ]},
    ]


def _run(monkeypatch, replies, *, question, earlier_sources=(), reader=None):
    import functions_chat_web_search as chats

    searches = []

    def fake_search(**kwargs):
        searches.append(kwargs)
        kwargs['system_messages_for_augmentation'].append({
            'role': 'system', 'content': f"Web search results: found for {kwargs['web_search_query_text']}",
        })
        kwargs['web_search_citations_list'].append({'url': f"https://example.gov/{len(searches)}"})
        return True

    monkeypatch.setattr(chats, 'perform_web_search', fake_search)
    client, completions = _client(*replies)
    messages = []
    citations = []
    result = chats.perform_research_web_searches(
        settings={'web_search_provider': 'foundry', 'deep_research_max_search_queries_per_turn': 1,
                  'deep_research_enable_query_planning': False},
        conversation_id='c1', user_id='u1', user_message=question, user_message_id='m1',
        chat_type='personal', document_scope='all', active_group_id=None, active_public_workspace_id=None,
        web_search_query_text=question, system_messages_for_augmentation=messages,
        agent_citations_list=[], web_search_citations_list=citations, time_zone='America/Chicago',
        coverage_client=client, coverage_model='model',
        earlier_sources=earlier_sources, read_cited_source=reader,
    )
    return result, searches, messages, citations, completions


def test_earlier_cited_sources_are_typed_items():
    """Earlier replies' web citations become id, url, title and turn; a replaced reply is left out."""
    sources = earlier_cited_web_sources([
        {'web_search_citations': [{'url': TFR_PAGE, 'title': 'NOTAMs and TFRs'}]},
        {'active_thread': False, 'web_search_citations': [{'url': 'https://example.gov/replaced'}]},
        {'web_search_citations': [
            {'url': TFR_MAP, 'title': '  TFR   map '}, {'url': TFR_PAGE, 'title': 'NOTAMs and TFRs'},
            {'url': 'javascript:alert(1)'}, 'not a citation',
        ]},
    ])
    assert sources == [
        {'id': 'S1', 'url': TFR_MAP, 'title': 'TFR map', 'turn': 2},
        {'id': 'S2', 'url': TFR_PAGE, 'title': 'NOTAMs and TFRs', 'turn': 2},
    ]
    assert earlier_cited_web_sources(None) == []


def test_classic_chat_reads_earlier_sources_from_partitioned_assistant_rows(monkeypatch):
    """The route's query reads plain assistant rows in the conversation's partition, oldest first."""
    import route_backend_chats as chats

    class _Messages:
        def __init__(self):
            self.calls = []

        def query_items(self, **kwargs):
            self.calls.append(kwargs)
            return iter([
                {'web_search_citations': [{'url': TFR_PAGE, 'title': 'NOTAMs and TFRs'}], 'active_thread': True},
                {'web_search_citations': None, 'active_thread': None},
            ])

    container = _Messages()
    monkeypatch.setattr(chats, 'cosmos_messages_container', container)
    assert chats._classic_chat_earlier_web_sources('c1') == [
        {'id': 'S1', 'url': TFR_PAGE, 'title': 'NOTAMs and TFRs', 'turn': 1},
    ]
    call = container.calls[0]
    assert call['partition_key'] == 'c1'
    assert 'ORDER BY c.timestamp ASC' in call['query']
    assert {'name': '@role', 'value': 'assistant'} in call['parameters']

    class _Failing:
        def query_items(self, **kwargs):
            raise RuntimeError('unavailable')

    monkeypatch.setattr(chats, 'cosmos_messages_container', _Failing())
    assert chats._classic_chat_earlier_web_sources('c1') == []


def test_cited_source_reader_uses_url_access_policy(monkeypatch):
    """No reader when URL Access is closed; otherwise the page is read in URL Access mode only."""
    import route_backend_chats as chats

    monkeypatch.setattr(chats, 'is_url_access_enabled_for_user', lambda settings, user_roles=None: False)
    assert chats._classic_chat_cited_source_reader(
        settings={}, user_id='u1', user_email=None, user_roles=[], conversation_id='c1', time_zone=None,
    ) is None

    calls = []

    def fake_review(**kwargs):
        calls.append(kwargs)
        return {'system_message': {'role': 'system', 'content': 'evidence'}, 'citations': [{'url': TFR_PAGE}]}

    monkeypatch.setattr(chats, 'is_url_access_enabled_for_user', lambda settings, user_roles=None: True)
    monkeypatch.setattr(chats, 'perform_source_review', fake_review)
    reader = chats._classic_chat_cited_source_reader(
        settings={}, user_id='u1', user_email=None, user_roles=['UrlAccessUser'], conversation_id='c1',
        time_zone='America/Chicago',
    )
    assert reader(TFR_PAGE) == {'message': {'role': 'system', 'content': 'evidence'}, 'citations': [{'url': TFR_PAGE}]}
    call = calls[0]
    assert call['url_access_only'] is True and call['include_direct_user_urls'] is False
    assert call['additional_seed_urls'] == [TFR_PAGE] and call['web_search_citations'] == []
    assert call['user_roles'] == ['UrlAccessUser']


def test_read_is_offered_only_for_given_ids_when_url_access_is_open():
    """The schema's read branch exists only with readable sources, and its id is an enum of them."""
    sources = earlier_cited_web_sources(_web07_earlier_replies())
    client, completions = _client({'answered': True, 'missing_items': []}, {'answered': True, 'missing_items': []})
    check_web_search_coverage(
        client, 'model', question=WEB07_QUESTION, results_text='Web search results: ...', temporal_line='t',
        earlier_sources=sources, can_read_cited_sources=True,
    )
    check_web_search_coverage(
        client, 'model', question=WEB07_QUESTION, results_text='Web search results: ...', temporal_line='t',
        earlier_sources=sources, can_read_cited_sources=False,
    )
    with_read, without_read = completions.requests
    branches = _schema(with_read)['properties']['missing_items']['items']['anyOf']
    read_branch = [branch for branch in branches if branch['properties']['follow_up']['enum'] == ['read_cited_source']]
    assert read_branch and read_branch[0]['properties']['source_id']['enum'] == ['S1', 'S2']
    assert _payload(with_read)['earlier_cited_sources'] == sources
    assert _payload(with_read)['can_read_cited_sources'] is True
    assert all(
        branch['properties']['follow_up']['enum'] != ['read_cited_source']
        for branch in _schema(without_read)['properties']['missing_items']['items']['anyOf']
    )
    assert _payload(without_read)['earlier_cited_sources'] == sources
    assert _payload(without_read)['can_read_cited_sources'] is False


def test_web07_follow_up_rereads_the_earlier_cited_page_by_id(monkeypatch):
    """WEB-07 t2: the fresh search is a different page; the check asks to read t1's page S1."""
    sources = earlier_cited_web_sources(_web07_earlier_replies())
    reads = []

    def reader(url):
        reads.append(url)
        return {
            'message': {'role': 'system', 'content': '[SOURCE_REVIEW_EVIDENCE] 14 CFR 91.137 ...'},
            'citations': [{'url': TFR_PAGE, 'title': 'NOTAMs and TFRs'}],
        }

    result, searches, messages, citations, completions = _run(monkeypatch, [
        {'answered': False, 'missing_items': [
            {'item': 'regulation the faa.gov TFR page is based on', 'follow_up': 'read_cited_source',
             'source_id': 'S1'},
        ]},
        {'answered': True, 'missing_items': []},
    ], question=WEB07_QUESTION, earlier_sources=sources, reader=reader)

    assert reads == [TFR_PAGE]
    assert len(searches) == 1
    assert len(completions.requests) == 2
    assert '14 CFR 91.137' in _payload(completions.requests[1])['results']
    assert result['coverage']['follow_ups'] == [{
        'item': 'regulation the faa.gov TFR page is based on', 'follow_up': 'read_cited_source',
        'source_id': 'S1', 'url': TFR_PAGE, 'succeeded': True,
    }]
    assert result['coverage']['final']['answered'] is True
    assert TFR_PAGE in [citation['url'] for citation in citations]
    assert not any(message['content'].startswith('[WEB_SEARCH_COVERAGE]') for message in messages)


def test_web06_each_missing_figure_gets_its_own_search(monkeypatch):
    """WEB-06: two missing figures, one targeted search each, and no more than two follow-ups."""
    result, searches, messages, _, completions = _run(monkeypatch, [
        {'answered': False, 'missing_items': [
            {'item': 'FY 2025 IHP maximum', 'follow_up': 'search',
             'query': 'FEMA IHP maximum award FY 2025 Federal Register notice'},
            {'item': 'FY 2026 IHP maximum', 'follow_up': 'search',
             'query': 'FEMA IHP maximum award FY 2026 Federal Register notice'},
            {'item': 'FY 2024 IHP maximum', 'follow_up': 'search', 'query': 'FEMA IHP FY 2024'},
        ]},
        {'answered': True, 'missing_items': []},
    ], question=WEB06_QUESTION)

    assert WEB_SEARCH_COVERAGE_MAX_FOLLOW_UPS == 2
    assert [search['web_search_query_text'] for search in searches] == [
        WEB06_QUESTION,
        'FEMA IHP maximum award FY 2025 Federal Register notice',
        'FEMA IHP maximum award FY 2026 Federal Register notice',
    ]
    assert all(search['search_context_label'] == 'follow-up search' for search in searches[1:])
    assert [made['item'] for made in result['coverage']['follow_ups']] == ['FY 2025 IHP maximum', 'FY 2026 IHP maximum']
    assert len(completions.requests) == 2
    final_results = _payload(completions.requests[1])['results']
    assert 'FY 2025 Federal Register' in final_results and 'FY 2026 Federal Register' in final_results
    assert not any(message['content'].startswith('[WEB_SEARCH_COVERAGE]') for message in messages)


def test_answered_first_search_runs_no_follow_up(monkeypatch):
    """A first search that answers: one check, no follow-up, no read, no not-found fact."""
    reads = []
    result, searches, messages, _, completions = _run(
        monkeypatch, [{'answered': True, 'missing_items': []}], question=WEB07_QUESTION,
        earlier_sources=earlier_cited_web_sources(_web07_earlier_replies()), reader=reads.append,
    )
    assert len(searches) == 1 and len(completions.requests) == 1 and reads == []
    assert result['coverage']['follow_ups'] == []
    assert len(messages) == 1


def test_not_found_lists_only_what_is_still_missing(monkeypatch):
    """After the follow-ups the final check names one item; the fact lists that item alone."""
    result, searches, messages, _, _ = _run(monkeypatch, [
        {'answered': False, 'missing_items': [
            {'item': 'FY 2025 IHP maximum', 'follow_up': 'search', 'query': 'FEMA IHP maximum FY 2025'},
            {'item': 'FY 2026 IHP maximum', 'follow_up': 'search', 'query': 'FEMA IHP maximum FY 2026'},
        ]},
        {'answered': False, 'missing_items': [
            {'item': 'FY 2025 IHP maximum', 'follow_up': 'none'},
        ]},
    ], question=WEB06_QUESTION)
    assert len(searches) == 3
    assert messages[-1]['content'].startswith('[WEB_SEARCH_COVERAGE]')
    fact = json.loads(messages[-1]['content'].split('\n')[1])
    assert fact['not_found'] == ['FY 2025 IHP maximum']
    assert fact['searches_made'] == [WEB06_QUESTION, 'FEMA IHP maximum FY 2025', 'FEMA IHP maximum FY 2026']
    assert fact['earlier_sources_read'] == []
    assert result['coverage']['final']['missing_items'] == [
        {'item': 'FY 2025 IHP maximum', 'follow_up': 'none', 'query': '', 'source_id': ''},
    ]

    direct = web_search_not_found_message(
        {'answered': False, 'missing_items': [{'item': 'a', 'follow_up': 'none', 'query': '', 'source_id': ''}]},
        ['q'], [TFR_PAGE],
    )
    assert json.loads(direct['content'].split('\n')[1])['earlier_sources_read'] == [TFR_PAGE]


def test_w08_single_turn_search_still_follows_up_and_states_not_found(monkeypatch):
    """W-08: no earlier sources, no read offered; one targeted search, then the not-found fact."""
    question = 'When is the next crewed launch planned?'
    result, searches, messages, _, completions = _run(monkeypatch, [
        {'answered': False, 'missing_items': [
            {'item': 'date of the next crewed launch', 'follow_up': 'search',
             'query': 'next crewed spaceflight launch date'},
        ]},
        {'answered': False, 'missing_items': [{'item': 'date of the next crewed launch', 'follow_up': 'none'}]},
    ], question=question)
    assert [search['web_search_query_text'] for search in searches] == [question, 'next crewed spaceflight launch date']
    first = completions.requests[0]
    assert _payload(first)['earlier_cited_sources'] == []
    assert all(
        branch['properties']['follow_up']['enum'] != ['read_cited_source']
        for branch in _schema(first)['properties']['missing_items']['items']['anyOf']
    )
    fact = json.loads(messages[-1]['content'].split('\n')[1])
    assert fact['not_found'] == ['date of the next crewed launch']
    assert result['coverage']['final']['answered'] is False


def test_failed_read_is_reported_and_not_rechecked(monkeypatch):
    """A read URL Access refuses adds no evidence; with nothing new, no second check is made."""
    sources = earlier_cited_web_sources(_web07_earlier_replies())
    result, _, messages, _, completions = _run(monkeypatch, [
        {'answered': False, 'missing_items': [
            {'item': 'regulation number', 'follow_up': 'read_cited_source', 'source_id': 'S2'},
        ]},
    ], question=WEB07_QUESTION, earlier_sources=sources, reader=lambda url: {'message': None, 'citations': []})
    assert len(completions.requests) == 1
    assert result['coverage']['follow_ups'][0]['succeeded'] is False
    fact = json.loads(messages[-1]['content'].split('\n')[1])
    assert fact['not_found'] == ['regulation number'] and fact['earlier_sources_read'] == []


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
