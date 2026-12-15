#!/usr/bin/env python3
# test_web_search_local_dates_and_coverage.py
"""
Functional test for classic chat web search dates in the user's time zone and the
search coverage check.
Version: 1.0.131
Implemented in: 1.0.101

This test ensures that research and web search temporal context is built in the request's
time zone (local date, weekday, time and offset, with UTC beside them), says so when the
request names no valid zone, and that classic chat checks whether its search results
answer the question: one follow-up search when they do not, and a typed not-found fact
for the reply model when that still finds nothing.
"""

import json
import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'application', 'single_app'))

from functions_source_review import (  # noqa: E402
    build_deep_research_query_plan,
    build_research_search_prompt,
    build_research_temporal_context,
    build_source_review_system_message,
    perform_source_review,
)
from functions_web_search_coverage import (  # noqa: E402
    check_web_search_coverage,
    web_search_not_found_message,
)

# 01:03 UTC on Tuesday 8 December 2026 is 19:03 on Monday 7 December in Chicago (run 19, W-02).
RUN19_W02_MOMENT = datetime(2026, 12, 8, 1, 3, tzinfo=timezone.utc)


def test_temporal_context_uses_request_time_zone():
    """The local date, weekday, time and offset lead; UTC is beside them."""
    context = build_research_temporal_context(RUN19_W02_MOMENT, 'America/Chicago')
    assert context['time_zone'] == 'America/Chicago'
    assert context['time_zone_known'] is True
    assert context['current_date'] == '2026-12-07'
    assert context['current_weekday'] == 'Monday'
    assert context['current_time'] == '19:03'
    assert context['utc_offset'] == 'UTC-06:00'
    assert context['current_date_utc'] == '2026-12-08'
    assert context['display_date'] == 'December 7, 2026'

    prompt = build_research_search_prompt('weather in Chicago tomorrow', RUN19_W02_MOMENT, 'America/Chicago')
    assert prompt.startswith(
        'Current date and time for the user: Monday, December 7, 2026, 19:03 (America/Chicago, UTC-06:00). '
        'In UTC it is 2026-12-08T01:03:00+00:00.'
    )
    half_hour = build_research_temporal_context(RUN19_W02_MOMENT, 'Asia/Kolkata')
    assert half_hour['utc_offset'] == 'UTC+05:30'
    assert half_hour['current_weekday'] == 'Tuesday'


def test_temporal_context_without_valid_zone_is_utc_and_says_so():
    """No zone, a folder of zones or a made-up name: UTC dates, and the text says the user's may differ."""
    for zone in (None, '', 'America', 'Not/A_Zone', '../etc/passwd', 'x' * 200):
        context = build_research_temporal_context(RUN19_W02_MOMENT, zone)
        assert context['time_zone'] == 'UTC', zone
        assert context['time_zone_known'] is False, zone
        assert context['current_date'] == '2026-12-08', zone
    prompt = build_research_search_prompt('weather tomorrow', RUN19_W02_MOMENT, 'America')
    assert 'Tuesday, December 8, 2026, 01:03 UTC' in prompt
    assert 'The request named no time zone' in prompt


def test_deep_research_plan_and_source_review_carry_the_zone():
    """The query plan, an empty Source Review result and its evidence message use the request's zone."""
    plan = build_deep_research_query_plan(
        settings={'deep_research_max_search_queries_per_turn': 2, 'deep_research_enable_query_planning': False},
        user_message='upcoming launches', current_datetime=RUN19_W02_MOMENT, time_zone='America/Boise',
    )
    assert plan['temporal_context']['time_zone'] == 'America/Boise'
    assert plan['temporal_context']['current_date'] == '2026-12-07'

    result = perform_source_review(
        settings={}, user_id='user-1', user_email=None, user_message='no links here',
        web_search_citations=[], url_access_only=True, time_zone='America/Chicago',
    )
    assert result['temporal_context']['time_zone'] == 'America/Chicago'

    message = build_source_review_system_message({
        'temporal_context': build_research_temporal_context(RUN19_W02_MOMENT, 'America/Chicago'),
        'pages': [{'url': 'https://example.com/a', 'title': 'A'}],
    })
    assert 'Monday, December 7, 2026, 19:03 (America/Chicago, UTC-06:00)' in message['content']


class _Completions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(reply)))])


def _client(*replies):
    completions = _Completions(replies)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def test_coverage_check_returns_a_typed_verdict():
    """One strict-schema call; an answered verdict clears its missing items."""
    client, completions = _client({'answered': True, 'missing_items': [
        {'item': 'x', 'follow_up': 'search', 'query': 'y'},
    ]})
    verdict = check_web_search_coverage(
        client, 'model', question='When is the next crewed launch?', results_text='Web search results: ...',
        temporal_line='Current date and time: ...',
    )
    assert verdict == {'answered': True, 'missing_items': []}
    request = completions.requests[0]
    assert request['response_format']['json_schema']['strict'] is True
    assert json.loads(request['messages'][1]['content'])['question'] == 'When is the next crewed launch?'

    failing, _ = _client(RuntimeError('provider'))
    assert check_web_search_coverage(
        failing, 'model', question='q', results_text='r', temporal_line='t',
    ) is None
    assert check_web_search_coverage(client, 'model', question='q', results_text='  ', temporal_line='t') is None

    message = web_search_not_found_message(
        {'answered': False, 'missing_items': [
            {'item': 'date of the next crewed launch', 'follow_up': 'none', 'query': '', 'source_id': ''},
        ]},
        ['next crewed launch', 'crewed spaceflight schedule December 2026'],
    )
    fact = json.loads(message['content'].split('\n')[1])
    assert fact == {
        'type': 'web_search_coverage', 'question_answered_by_results': False,
        'not_found': ['date of the next crewed launch'],
        'searches_made': ['next crewed launch', 'crewed spaceflight schedule December 2026'],
        'earlier_sources_read': [],
    }


def _run_searches(monkeypatch, replies, *, deep_research_enabled=False):
    import functions_chat_web_search as chats

    searches = []

    def fake_search(**kwargs):
        searches.append(kwargs)
        kwargs['system_messages_for_augmentation'].append({
            'role': 'system', 'content': f"Web search results: found for {kwargs['web_search_query_text']}",
        })
        return True

    monkeypatch.setattr(chats, 'perform_web_search', fake_search)
    client, completions = _client(*replies)
    messages = []
    result = chats.perform_research_web_searches(
        settings={'web_search_provider': 'foundry', 'deep_research_max_search_queries_per_turn': 1,
                  'deep_research_enable_query_planning': False},
        conversation_id='c1', user_id='u1', user_message='When is the next crewed launch planned?',
        user_message_id='m1', chat_type='personal', document_scope='all', active_group_id=None,
        active_public_workspace_id=None, web_search_query_text='When is the next crewed launch planned?',
        system_messages_for_augmentation=messages, agent_citations_list=[], web_search_citations_list=[],
        deep_research_enabled=deep_research_enabled, time_zone='America/Chicago',
        coverage_client=client, coverage_model='model',
    )
    return result, searches, messages, completions


def test_classic_search_follows_up_once_and_states_not_found(monkeypatch):
    """Unanswered results get one follow-up search; still unanswered, the reply model is told."""
    result, searches, messages, completions = _run_searches(monkeypatch, [
        {'answered': False, 'missing_items': [{'item': 'date of the next crewed launch',
         'follow_up': 'search', 'query': 'next crewed spaceflight launch date'}]},
        {'answered': False, 'missing_items': [{'item': 'date of the next crewed launch',
         'follow_up': 'search', 'query': 'another'}]},
    ])
    assert [search['web_search_query_text'] for search in searches] == [
        'When is the next crewed launch planned?', 'next crewed spaceflight launch date',
    ]
    assert all(search['time_zone'] == 'America/Chicago' for search in searches)
    assert searches[1]['search_context_label'] == 'follow-up search'
    assert len(completions.requests) == 2
    assert 'next crewed spaceflight launch date' in json.loads(completions.requests[1]['messages'][1]['content'])['results']
    assert [made['query'] for made in result['coverage']['follow_ups']] == ['next crewed spaceflight launch date']
    assert result['coverage']['final']['answered'] is False
    assert messages[-1]['content'].startswith('[WEB_SEARCH_COVERAGE]')
    fact = json.loads(messages[-1]['content'].split('\n')[1])
    assert fact['searches_made'] == ['When is the next crewed launch planned?', 'next crewed spaceflight launch date']


def test_classic_search_answered_after_follow_up_adds_no_fact(monkeypatch):
    """A follow-up search that answers the question leaves only its results."""
    result, searches, messages, _ = _run_searches(monkeypatch, [
        {'answered': False, 'missing_items': [{'item': 'a date', 'follow_up': 'search',
         'query': 'crewed launch schedule'}]},
        {'answered': True, 'missing_items': []},
    ])
    assert len(searches) == 2
    assert result['coverage']['final']['answered'] is True
    assert not any(message['content'].startswith('[WEB_SEARCH_COVERAGE]') for message in messages)


def test_classic_search_answered_first_time_makes_no_follow_up(monkeypatch):
    """Results that answer the question: one check, no second search, no fact."""
    result, searches, messages, completions = _run_searches(monkeypatch, [
        {'answered': True, 'missing_items': []},
    ])
    assert len(searches) == 1 and len(completions.requests) == 1
    assert result['coverage']['follow_ups'] == []
    assert len(messages) == 1


def test_deep_research_has_no_coverage_step(monkeypatch):
    """Deep Research plans its own searches and reviews pages; the check is for a normal search."""
    result, searches, _, completions = _run_searches(monkeypatch, [], deep_research_enabled=True)
    assert result['coverage'] is None
    assert completions.requests == []
    assert all(search['time_zone'] == 'America/Chicago' for search in searches)


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
