#!/usr/bin/env python3
# test_workspace_monitoring_findings.py
"""
Functional test for reviewing what a group's monitor found.
Version: 1.0.482
Implemented in: 1.0.472

This test ensures that every member sees findings and only the Owner and Admins decide about them,
that accepting one notes it on its follow-up exactly once and leaves the follow-up open, that a
dismissed finding never comes back for the same document, that a new version of a document says which
dismissed finding it follows, that two people can't overwrite each other's decision, that decisions
stay on the finding, and that no route deletes one.

The services and routes are the production ones over in-memory storage.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

from test_support.offline_cosmos import install_offline_cosmos  # noqa: E402

install_offline_cosmos()

import functions_workspace_monitoring_findings as findings  # noqa: E402
from test_support.monitoring_world import build_world, forget_routes  # noqa: E402

QUOTE = {'document_id': 'd1', 'file_name': 'd1.pdf', 'version': 1, 'page_number': 1, 'chunk_id': 0, 'text': 'Signed.'}


@pytest.fixture
def world(monkeypatch):
    yield build_world(monkeypatch)
    forget_routes()


def save(document='d1', subject=None, run='r1', family='f1', relation='connects_to_earlier', statement='They connect.'):
    return findings.save_finding(
        'gx', run, relation=relation, statement=statement, quotes=[QUOTE],
        trigger={'kind': 'document', 'document_id': document, 'family_id': family, 'version': 1,
                 'file_name': f'{document}.pdf', 'added_at': '2026-09-21T00:00:00Z'},
        subject=subject or {'kind': 'document', 'id': 'e1', 'title': 'e1.pdf'},
    )


def about(follow_up):
    return {'kind': 'follow_up', 'id': follow_up['id'], 'title': follow_up['title']}


def listed(world, user='uma', **query):
    return world.ok('GET', '/monitoring/findings', user=user, query=query)


def review(world, item, decision, user='adam', **body):
    return world.call('POST', f'/monitoring/findings/{item["id"]}/review', user=user,
                      decision=decision, revision=item['revision'], **body)


def test_the_same_document_and_subject_make_one_finding(world):
    assert save(run='r1') is True
    assert save(run='r1') is True, 'a restarted run counts what it saved itself'
    assert save(run='r2', statement='Other words.') is False
    assert save(document='d2', run='r2') is True
    assert listed(world)['counts'] == {'new': 2, 'accepted': 0, 'dismissed': 0}


def test_every_member_reads_findings_and_only_managers_review_them(world):
    save()
    [item] = listed(world)['findings']
    assert item['operations'] == [] and item['quotes'] == [QUOTE]
    for user in ('dora', 'uma'):
        assert review(world, item, 'accept', user=user)[0] == 403
        assert world.call('POST', '/monitoring/findings/review', user=user, ids=[item['id']], decision='accept')[0] == 403
    assert world.call('GET', f'/monitoring/findings/{item["id"]}', user='stranger')[0] == 403
    assert listed(world, user='adam')['findings'][0]['operations'] == ['accept', 'dismiss']


def test_accepting_notes_it_on_the_follow_up_once_and_leaves_it_open(world):
    follow_up = world.add_follow_up('Signed copy')
    save(subject=about(follow_up), relation='answers_follow_up', statement='It arrived.')
    [item] = listed(world, follow_up_id=follow_up['id'])['findings']
    status, payload = review(world, item, 'accept')
    assert status == 200 and payload['finding']['state'] == 'accepted' and payload['finding']['operations'] == ['reopen']
    status, payload = world.call('POST', f'/monitoring/findings/{item["id"]}/reopen', user='olga',
                                 revision=payload['finding']['revision'])
    assert status == 200 and payload['finding']['state'] == 'new'
    status, payload = review(world, payload['finding'], 'accept', user='olga')
    assert [(row['action'], row['by']['user_id']) for row in payload['finding']['reviews']] == [
        ('accept', 'adam'), ('reopen', 'olga'), ('accept', 'olga')]

    shown = world.ok('GET', f'/follow-ups/{follow_up["id"]}', user='uma')
    linked = [entry for entry in shown['history'] if entry['kind'] == 'finding_linked']
    assert shown['follow_up']['status'] == 'open' and len(linked) == 1
    assert (linked[0]['finding_id'], linked[0]['text']) == (item['id'], 'It arrived.')


def test_dismissing_needs_a_reason_and_the_finding_does_not_come_back(world):
    save()
    [item] = listed(world)['findings']
    assert review(world, item, 'dismiss')[0] == 400
    assert review(world, item, 'dismiss', reason='because')[0] == 400
    assert review(world, item, 'accept', reason='wrong')[0] == 400
    status, payload = review(world, item, 'dismiss', reason='already_known', note=' Seen in May. ')
    assert status == 200 and payload['finding']['reviews'][0]['note'] == 'Seen in May.'
    assert save(run='r2') is False
    assert listed(world)['counts'] == {'new': 0, 'accepted': 0, 'dismissed': 1}


def test_a_new_version_says_which_dismissed_finding_it_follows(world):
    save()
    [item] = listed(world)['findings']
    review(world, item, 'dismiss', reason='wrong')
    save(document='d1-v2', run='r2')
    save(document='other', family='f2', run='r2')
    follows = {row['trigger']['document_id']: row['follows'] for row in listed(world)['findings']}
    assert follows == {'d1-v2': item['id'], 'other': None}


def test_two_people_cannot_overwrite_each_others_decision(world):
    save()
    [item] = listed(world)['findings']
    assert review(world, item, 'accept', user='olga')[0] == 200
    assert review(world, item, 'dismiss', reason='wrong')[0] == 409
    [now] = listed(world, state='accepted')['findings']
    assert review(world, now, 'dismiss', reason='wrong')[0] == 409, 'it has to be reopened first'
    assert world.call('POST', f'/monitoring/findings/{item["id"]}/reopen', revision=item['revision'])[0] == 409


def test_reviewing_several_decides_each_and_names_what_was_left(world):
    for number in range(3):
        save(document=f'd{number}')
    items = listed(world)['findings']
    review(world, items[0], 'accept')
    ids = [row['id'] for row in items]
    status, payload = world.call('POST', '/monitoring/findings/review', user='adam',
                                 ids=[*ids, ids[1], 'missing', 'monitor'], decision='dismiss', reason='not_relevant')
    assert status == 200 and [row['id'] for row in payload['reviewed']] == ids[1:]
    assert [row['id'] for row in payload['failed']] == [ids[0], 'missing', 'monitor']
    for wrong in ([], 'all', [f'f{number}' for number in range(51)], [1]):
        assert world.call('POST', '/monitoring/findings/review', ids=wrong, decision='accept')[0] == 400
    kinds = [row['activity_type'] for row in world.activity]
    assert kinds.count('workspace_monitoring_finding_accepted') == 1
    assert kinds.count('workspace_monitoring_finding_dismissed') == 2


def test_lists_can_be_narrowed_and_paged(world):
    for number in range(5):
        save(document=f'd{number}', run=f'r{number % 2}')
    save(document='c', relation='conflicts_with_earlier')
    assert listed(world, relation='conflicts_with_earlier')['total'] == 1
    assert listed(world, run_id='r0')['total'] == 3
    pages = [listed(world, page=page, page_size=4)['findings'] for page in (1, 2)]
    assert [len(page) for page in pages] == [4, 2]
    assert len({row['id'] for page in pages for row in page}) == 6
    assert world.call('GET', '/monitoring/findings', query={'state': 'old'})[0] == 400
    assert world.call('GET', '/monitoring/findings', query={'relation': 'old'})[0] == 400


def test_every_member_sees_how_many_wait_for_a_review_on_each_follow_up(world):
    first, second = world.add_follow_up('Signed amendment'), world.add_follow_up('Receipts')
    for document, subject in (('d1', first), ('d2', first), ('d3', second)):
        save(document=document, subject=about(subject), relation='answers_follow_up')
    save(document='d4')
    path = '/monitoring/findings/summary'
    receipts, amendment = ({'id': row['id'], 'title': row['title']} for row in (second, first))
    assert world.ok('GET', path, user='uma') == {
        'state': 'new', 'total': 4, 'web': 0, 'agents': 0, 'follow_ups': [{**receipts, 'count': 1}, {**amendment, 'count': 2}]}
    [item] = listed(world, user='adam', follow_up_id=second['id'])['findings']
    assert review(world, item, 'accept')[0] == 200
    assert world.ok('GET', path, user='uma') == {
        'state': 'new', 'total': 3, 'web': 0, 'agents': 0, 'follow_ups': [{**amendment, 'count': 2}]}
    assert world.ok('GET', path, query={'state': 'accepted'})['follow_ups'] == [{**receipts, 'count': 1}]
    assert world.call('GET', path, query={'state': 'old'})[0] == 400
    assert listed(world, about='follow_up')['total'] == 2 and listed(world, about='document')['total'] == 1
    assert world.call('GET', '/monitoring/findings', query={'about': 'web'})[0] == 400
    assert world.call('GET', path, user='stranger')[0] == 403


def test_the_monitors_own_record_is_not_a_finding(world):
    world.set_up(turn_on=False)
    assert world.call('GET', '/monitoring/findings/monitor')[0] == 404
    assert world.call('POST', '/monitoring/findings/monitor/reopen')[0] == 404
    assert world.call('GET', '/monitoring/findings/missing')[0] == 404


def test_a_read_only_group_keeps_its_findings_as_they_are(world):
    save()
    [item] = listed(world, user='adam')['findings']
    world.groups['gx']['status'] = 'locked'
    assert review(world, item, 'accept')[0] == 403
    assert listed(world, user='adam')['findings'][0]['operations'] == []


def test_no_route_deletes_a_finding(world):
    rules = [rule for rule in world.app.url_map.iter_rules() if '/monitoring' in rule.rule]
    assert len(rules) == 18 and not any('DELETE' in rule.methods for rule in rules)


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
