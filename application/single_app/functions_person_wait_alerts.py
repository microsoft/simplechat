# functions_person_wait_alerts.py
"""The ``waiting_on_you`` alert of a wait on the person (from 1.0.194).

Kept apart from ``functions_person_wait`` so the typed record stays free of storage: the chat
retry owner reads the record, and its imports must not reach the application's configuration.
This module is the one that writes and removes notifications. The alert is keyed by the wait, so
it is created once however many times the wait is read, and it is removed when the wait ends.
"""

import logging

from functions_appinsights import log_event
from functions_person_wait import (
    PERSON_WAIT_SUBJECT_TYPES, WAITING_NOTIFICATION_TYPE, _identifier, is_person_wait, person_wait_key,
)


_ALERT_TITLES = {
    'user_input': 'An agent is waiting for your answer',
    'action_credentials': 'An action is waiting for your credentials',
    'action_recovery': 'A chat is waiting for you to review its actions',
    'approval': 'A workflow is waiting for your approval',
    'recovery_decision': 'A workflow task failed and needs your decision',
    'sign_in': 'A workflow is waiting for you to sign in again',
    'output_review': 'A workflow output is waiting for your review',
    'paused': 'A workflow is paused until you resume it',
}


def alert_person_wait(user_id, waiting, *, subject_name='', link_url='', create=None):
    """Raise one ``waiting_on_you`` notification for a wait. Never raises; returns the notice or None."""
    if not user_id or not is_person_wait(waiting):
        return None
    key = person_wait_key(waiting)
    try:
        if create is None:
            from functions_notifications import create_notification as create
        name = str(subject_name or '').strip()[:200]
        return create(
            user_id=user_id,
            notification_type=WAITING_NOTIFICATION_TYPE,
            title=_ALERT_TITLES[waiting['kind']],
            message=name or 'Open it to continue.',
            link_url=link_url,
            link_context={'workspace_type': 'personal'},
            metadata={
                'person_wait_key': key,
                'person_wait_kind': waiting['kind'],
                'subject_type': waiting['subject']['type'],
                'subject_id': waiting['subject']['id'],
                'request_id': waiting.get('request_id'),
            },
            idempotency_key=key,
        )
    except Exception as error:
        log_event(
            '[PERSON_WAIT] The waiting alert was not created.',
            extra={'person_wait_kind': waiting['kind'], 'error_type': type(error).__name__},
            level=logging.WARNING,
        )
        return None


def close_person_wait_alerts(*, subject_type=None, subject_id=None, request_id=None, delete=None):
    """Remove the alerts of waits that ended: one request's, or every wait of one subject.

    Never raises; returns the count removed.
    """
    filters = {}
    if subject_type is not None or subject_id is not None:
        if subject_type not in PERSON_WAIT_SUBJECT_TYPES or not _identifier(subject_id):
            return 0
        filters.update(subject_type=subject_type, subject_id=_identifier(subject_id))
    if request_id is not None:
        if not _identifier(request_id):
            return 0
        filters['request_id'] = _identifier(request_id)
    if not filters:
        return 0
    try:
        if delete is None:
            from functions_notifications import delete_notifications_by_metadata as delete
        return delete(
            metadata_filters=filters, notification_types=[WAITING_NOTIFICATION_TYPE], safe_errors=True,
        )
    except Exception as error:
        log_event(
            '[PERSON_WAIT] A waiting alert was not removed.',
            extra={'subject_type': subject_type, 'error_type': type(error).__name__},
            level=logging.WARNING,
        )
        return 0
