# functions_workspace_monitoring_findings.py
"""What a group's monitor found, and what people decided about it.

A run only ever adds findings. A finding's id is made from what set it off and what it is about, so
reading the same document again never makes a second one, and a dismissed finding stays dismissed.
A new version of a document is a new document. A finding it makes about something that was dismissed
before is new too, and says which one it follows. ``trigger_key`` says when a web page, or a result from an agent, is new.

Every member sees findings. The Owner and Admins accept or dismiss them. Accepting one about a
follow-up adds a note to that follow-up, which stays open. Nobody can delete a finding.
"""

import uuid

from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosHttpResponseError, CosmosResourceExistsError, CosmosResourceNotFoundError

from cosmos_document_utils import normalize_cosmos_document
from functions_follow_ups import link_finding, open_group
from functions_follow_ups_policy import MANAGER_ROLES
from functions_group import check_group_status_allows_operation
from functions_workspace_archive_state import group_archive
from functions_workspace_monitoring import MonitoringConflictError, monitoring_container, utc_now
from functions_workspace_monitoring_policy import (
    DISMISS_REASONS, EARLIER_RELATIONS, FINDING_ACCEPTED, FINDING_DISMISSED, FINDING_NEW, FINDING_STATES,
    FOLLOW_UP_RELATIONS, RECORD_FINDING, finding_id, trigger_key,
)
from public_errors import PublicError, PublicLookupError, PublicPermissionError, PublicValueError


DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
MAX_REVIEWED_TOGETHER = 50
REVIEW_NOTE_MAX_LENGTH = 2000
READ_ONLY_MESSAGE = 'This group is read-only right now, so findings can\'t be reviewed.'
SUBJECT_FOLLOW_UP, SUBJECT_DOCUMENT = 'follow_up', 'document'
TRIGGERS = ('document', 'web', 'agent')
DECISIONS = {'accept': FINDING_ACCEPTED, 'dismiss': FINDING_DISMISSED}
SHOWN_FIELDS = (
    'id', 'relation', 'statement', 'quotes', 'trigger', 'subject', 'follow_up_id', 'state', 'reviews', 'follows',
    'found_at', 'first_run_id',
)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def _stored_finding(group_id, identity):
    try:
        finding = normalize_cosmos_document(monitoring_container().read_item(item=identity, partition_key=group_id))
    except CosmosResourceNotFoundError:
        finding = {}
    if finding.get('record_type') != RECORD_FINDING:
        raise PublicLookupError('This finding was not found.')
    return finding


def _query(group_id, select, conditions, parameters, tail=''):
    return monitoring_container().query_items(
        query=f'SELECT {select} FROM c WHERE {" AND ".join(("c.record_type = @record_type", *conditions))}{tail}',
        parameters=[
            {'name': name, 'value': value} for name, value in {'@record_type': RECORD_FINDING, **parameters}.items()
        ],
        partition_key=group_id,
    )


def _count(group_id, conditions, parameters):
    return int(next(iter(_query(group_id, 'VALUE COUNT(1)', conditions, parameters)), 0))


def save_finding(group_id, run_id, *, relation, trigger, subject, statement, quotes):
    """Add what a run found. Returns ``False`` when an earlier run had already found it.

    ``trigger`` is the new document, the web page or the record an agent found. ``subject`` is ``{'kind': 'follow_up' or 'document', 'id', 'title'}``.
    """
    identity = finding_id(group_id, trigger_key(trigger), f'{subject["kind"]}:{subject["id"]}')
    finding = {
        'id': identity, 'group_id': group_id, 'record_type': RECORD_FINDING,
        'relation': relation, 'trigger': trigger, 'subject': subject,
        'follow_up_id': subject['id'] if subject['kind'] == SUBJECT_FOLLOW_UP else None,
        'statement': statement, 'quotes': quotes, 'audience_groups': [group_id],
        'state': FINDING_NEW, 'reviews': [], 'follows': _dismissed_before(group_id, identity, trigger, subject),
        'found_at': utc_now(), 'first_run_id': run_id,
    }
    try:
        monitoring_container().create_item(body=finding)
        return True
    except CosmosResourceExistsError:
        # The same run gets here again only when it was restarted before it noted what it had saved.
        return _stored_finding(group_id, identity).get('first_run_id') == run_id


def _dismissed_before(group_id, identity, trigger, subject):
    """The dismissed finding an earlier version of this document, page or record made about the same subject."""
    rows = _query(
        group_id, 'VALUE c.id',
        ['c.state = @state', 'c.trigger.family_id = @family_id', 'c.subject.id = @subject_id',
         'c.id != @identity'],
        {'@state': FINDING_DISMISSED, '@family_id': trigger['family_id'], '@subject_id': subject['id'],
         '@identity': identity},
        ' ORDER BY c.found_at DESC OFFSET 0 LIMIT 1',
    )
    return next(iter(rows), None)


# ---------------------------------------------------------------------------
# What a person sees
# ---------------------------------------------------------------------------

def _payload(finding, can_review):
    operations = []
    if can_review:
        operations = ['accept', 'dismiss'] if finding['state'] == FINDING_NEW else ['reopen']
    return {
        **{name: finding.get(name) for name in SHOWN_FIELDS},
        'revision': finding.get('_etag'), 'operations': operations,
    }


def _can_review(group, role):
    return (
        role in MANAGER_ROLES and check_group_status_allows_operation(group, 'upload')[0] and not group_archive(group)
    )


def _whole_number(value, default, limit):
    try:
        return min(max(int(value), 1), limit)
    except (TypeError, ValueError):
        return default


def _clean_state(value):
    state = value or FINDING_NEW
    if state not in FINDING_STATES:
        raise PublicValueError('Findings are new, accepted or dismissed.')
    return state


def list_findings(user_id, group_id, filters):
    """One page of findings, newest first. ``counts`` has how many are in each state, whatever the filters."""
    group, role = open_group(user_id, group_id)
    state = _clean_state(filters.get('state'))
    page = _whole_number(filters.get('page'), 1, 100000)
    page_size = _whole_number(filters.get('page_size'), DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)
    conditions, parameters = [], {}
    if filters.get('follow_up_id'):
        conditions.append('c.follow_up_id = @follow_up_id')
        parameters['@follow_up_id'] = filters['follow_up_id']
    if filters.get('run_id'):
        conditions.append('c.first_run_id = @run_id')
        parameters['@run_id'] = filters['run_id']
    if filters.get('about'):
        if filters['about'] not in (SUBJECT_FOLLOW_UP, SUBJECT_DOCUMENT):
            raise PublicValueError('Findings are about a follow-up or a document.')
        conditions.append('c.subject.kind = @about')
        parameters['@about'] = filters['about']
    if filters.get('source'):
        if filters['source'] not in TRIGGERS:
            raise PublicValueError('Findings come from a document, the web or an agent.')
        conditions.append('c.trigger.kind = @source')
        parameters['@source'] = filters['source']
    if filters.get('relation'):
        if filters['relation'] not in (*FOLLOW_UP_RELATIONS, *EARLIER_RELATIONS):
            raise PublicValueError('Choose a kind of finding from the list.')
        conditions.append('c.relation = @relation')
        parameters['@relation'] = filters['relation']
    in_state = [*conditions, 'c.state = @state']
    counts = {name: _count(group_id, ['c.state = @state'], {'@state': name}) for name in FINDING_STATES}
    total = _count(group_id, in_state, {**parameters, '@state': state}) if conditions else counts[state]
    rows = _query(
        group_id, '*', in_state,
        {**parameters, '@state': state, '@offset': (page - 1) * page_size, '@limit': page_size},
        ' ORDER BY c.found_at DESC OFFSET @offset LIMIT @limit',
    )
    can_review = _can_review(group, role)
    return {
        'findings': [_payload(normalize_cosmos_document(row), can_review) for row in rows],
        'page': page, 'page_size': page_size, 'total': total, 'counts': counts,
    }


def count_findings(user_id, group_id, state):
    """How many findings are in a state: all, those from the web and from agents, and for each follow-up that has any."""
    open_group(user_id, group_id)
    state = _clean_state(state)
    subjects = list(_query(group_id, 'VALUE c.subject', ['c.state = @state'], {'@state': state}))
    follow_ups = {}
    for subject in subjects:
        if subject['kind'] == SUBJECT_FOLLOW_UP:
            entry = follow_ups.setdefault(subject['id'], {'id': subject['id'], 'title': subject['title'], 'count': 0})
            entry['count'] += 1
    return {
        'state': state, 'total': len(subjects),
        **{name: _count(
            group_id, ['c.state = @state', 'c.trigger.kind = @source'], {'@state': state, '@source': kind},
        ) for name, kind in (('web', 'web'), ('agents', 'agent'))},
        'follow_ups': sorted(follow_ups.values(), key=lambda entry: (entry['title'].casefold(), entry['id'])),
    }


def read_finding(user_id, group_id, identity):
    group, role = open_group(user_id, group_id)
    return {'finding': _payload(_stored_finding(group_id, identity), _can_review(group, role))}


# ---------------------------------------------------------------------------
# Reviews. ``user`` is the signed-in person: ``{'user_id', 'display_name'}``.
# ---------------------------------------------------------------------------

def _open_to_review(user, group_id):
    _group, role = open_group(user['user_id'], group_id, write=True, read_only_message=READ_ONLY_MESSAGE)
    if role not in MANAGER_ROLES:
        raise PublicPermissionError('Only the Owner and Admins can review findings.')


def _clean_review(body, extra=()):
    if not isinstance(body, dict) or set(body) - {'decision', 'reason', 'note', *extra}:
        raise PublicValueError('Send the decision for this finding.')
    decision, reason, note = body.get('decision'), body.get('reason') or '', body.get('note') or ''
    if not isinstance(decision, str) or decision not in DECISIONS:
        raise PublicValueError('Accept or dismiss the finding.')
    if (reason not in DISMISS_REASONS) if decision == 'dismiss' else reason:
        raise PublicValueError('Choose why the finding is dismissed.')
    if not isinstance(note, str) or len(note.strip()) > REVIEW_NOTE_MAX_LENGTH:
        raise PublicValueError(f'The note can have up to {REVIEW_NOTE_MAX_LENGTH:,} characters.')
    return decision, reason, note.strip()


def _save_review(user, finding, action, state, *, reason='', note=''):
    """Record the decision with who made it. Earlier decisions stay on the finding."""
    body = {key: value for key, value in finding.items() if not key.startswith('_')}
    body['state'] = state
    body['reviews'] = [*finding['reviews'], {
        'id': str(uuid.uuid4()), 'action': action, 'reason': reason, 'note': note, 'at': utc_now(),
        'by': {'user_id': user['user_id'], 'display_name': user.get('display_name') or 'Unknown member'},
    }]
    try:
        return normalize_cosmos_document(monitoring_container().replace_item(
            item=body['id'], body=body, etag=finding['_etag'], match_condition=MatchConditions.IfNotModified,
        ))
    except CosmosHttpResponseError as error:
        if error.status_code == 412:
            raise MonitoringConflictError('Someone else reviewed this finding. Refresh to see their decision.') from error
        raise


def _review(user, group_id, finding, decision, reason, note):
    if finding['state'] != FINDING_NEW:
        raise MonitoringConflictError('This finding was already reviewed.')
    if decision == 'accept' and finding['follow_up_id']:
        # First, so an accepted finding is never missing from its follow-up. Linking again adds nothing.
        link_finding(user, group_id, finding['follow_up_id'], finding['id'], finding['statement'])
    return _save_review(user, finding, decision, DECISIONS[decision], reason=reason, note=note)


def review_finding(user, group_id, identity, body):
    _open_to_review(user, group_id)
    decision, reason, note = _clean_review(body, ('revision',))
    finding = _stored_finding(group_id, identity)
    if body.get('revision') != finding.get('_etag'):
        raise MonitoringConflictError('Someone else reviewed this finding. Refresh to see their decision.')
    return {'finding': _payload(_review(user, group_id, finding, decision, reason, note), True)}


def review_findings(user, group_id, body):
    """The same decision for several findings. Each one is decided by itself, and the answer names any left."""
    _open_to_review(user, group_id)
    decision, reason, note = _clean_review(body, ('ids',))
    identities = body.get('ids')
    if (
        not isinstance(identities, list) or not all(isinstance(identity, str) for identity in identities)
        or not 1 <= len(set(identities)) <= MAX_REVIEWED_TOGETHER
    ):
        raise PublicValueError(f'Choose from 1 to {MAX_REVIEWED_TOGETHER} findings.')
    reviewed, failed = [], []
    for identity in dict.fromkeys(identities):
        try:
            finding = _review(user, group_id, _stored_finding(group_id, identity), decision, reason, note)
            reviewed.append(_payload(finding, True))
        except PublicError as error:
            failed.append({'id': identity, 'error': error.public_message})
    return {'reviewed': reviewed, 'failed': failed}


def reopen_finding(user, group_id, identity, body):
    """Put a reviewed finding back with the new ones. The earlier decision stays on it."""
    _open_to_review(user, group_id)
    if not isinstance(body, dict) or set(body) - {'revision'}:
        raise PublicValueError('The request has a field that is not recognized.')
    finding = _stored_finding(group_id, identity)
    if body.get('revision') != finding.get('_etag'):
        raise MonitoringConflictError('Someone else reviewed this finding. Refresh to see their decision.')
    if finding['state'] == FINDING_NEW:
        raise MonitoringConflictError('This finding has not been reviewed yet.')
    return {'finding': _payload(_save_review(user, finding, 'reopen', FINDING_NEW), True)}
