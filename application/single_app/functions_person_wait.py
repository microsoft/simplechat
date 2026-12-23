# functions_person_wait.py
"""Waiting on the person: one typed record, saved by the server and shown everywhere (from 1.0.194).

A chat turn, an orchestration run or a workflow run can stop until the person does something:
answer an agent's question, give an action's credentials, review an action that became
unavailable, approve a step, decide what happens after a failed task, sign in again, review an
output, or resume a paused run. Each of those is saved where it is saved today (the question
record, the credential request, the attempt record, the runtime control and its gate). What this
module owns is the one record every reader reports for them:

    {kind, subject: {type, id}, request_id, choices, since, expires_at}

``kind`` and ``choices`` come from the closed vocabulary below. A wait whose kind is not in it is
refused, never guessed. The record carries no text the model or the agent wrote, so the chat
content check can let it through by rule while it still holds back reply text.

The alert raised when a wait starts (``waiting_on_you``) is written by
``functions_person_wait_alerts``; this module holds no storage, so the chat retry owner can read
the record without reaching the application's configuration.
"""

from datetime import datetime, timezone
import hashlib


# Every kind of wait only the person can end, and what they can do about each.
PERSON_WAIT_CHOICES = {
    # An agent asked a question; the person answers it or stops the turn. A form the server wrote
    # before a step also lets the person go on without answering (from 1.0.268).
    'user_input': ('answer', 'continue_without', 'stop'),
    # An action needs the person's credentials before the agent can go on.
    'action_credentials': ('provide', 'stop'),
    # An action the agent was given became unavailable; nothing ran yet.
    'action_recovery': ('continue', 'stop'),
    # A workflow step waits for the person's approval.
    'approval': ('approve', 'reject'),
    # A workflow task failed and its effects need a look before it is retried.
    'recovery_decision': ('retry', 'cancel'),
    # A Microsoft 365 sign-in expired for a workflow run.
    'sign_in': ('reconnect', 'cancel'),
    # A workflow output waits for the person's review on the run page.
    'output_review': ('open',),
    # A workflow run is paused until the person resumes it.
    'paused': ('resume', 'cancel'),
}
PERSON_WAIT_KINDS = tuple(PERSON_WAIT_CHOICES)
# What a wait offers when its own record names no choices, where that is not all of them.
_UNSTATED_CHOICES = {'user_input': ('answer', 'stop')}

# What the wait belongs to. The id is one the reader already holds.
PERSON_WAIT_SUBJECT_TYPES = ('chat_turn', 'orchestration_run', 'workflow_run')

# The stream frame that ends a classic chat turn waiting on the person.
WAITING_FRAME_TYPE = 'waiting_on_person'

# The three frames the classic stream sent before 1.0.194, each naming one kind. They are still
# sent, before the waiting frame, for one release so the classic page keeps working; the V2 page
# reads only the waiting frame.
INTERACTION_FRAME_KINDS = {
    'user_input_required': 'user_input',
    'action_credentials_required': 'action_credentials',
    'action_recovery_required': 'action_recovery',
}

# The workflow runtime's gate kinds and states, as the waits they are.
WORKFLOW_STATE_KINDS = {
    'waiting_approval': 'approval',
    'waiting_recovery': 'recovery_decision',
    'waiting_output': 'output_review',
    'paused': 'paused',
    'awaiting_sign_in': 'sign_in',
    # A Microsoft 365 action the run is about to take waits for the person's approval.
    'awaiting_approval': 'approval',
    'awaiting_sharing_approval': 'approval',
    'awaiting_analysis_approval': 'approval',
    'awaiting_run_as_approval': 'approval',
}

WAITING_NOTIFICATION_TYPE = 'waiting_on_you'

_ID_MAX_LENGTH = 256


class PersonWaitError(ValueError):
    """A wait outside the vocabulary. ``rule`` names the condition, for logs."""

    def __init__(self, rule):
        super().__init__('This wait is not one the server knows.')
        self.rule = rule


def _identifier(value):
    text = str(value or '').strip()
    return text[:_ID_MAX_LENGTH] if text else None


def _timestamp(value):
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    text = str(value).strip()
    return text or None


# Whether the text of what waits was shown to the person (from 1.0.195): in check-before-display
# mode an agent's question passes the reply's content check. A withheld question can only be
# stopped, so its wait offers the kind's stop choice alone.
PERSON_WAIT_DISPLAY_STATES = ('shown', 'withheld')
PERSON_WAIT_DISPLAY_REASONS = ('findings', 'not_checked')
_WITHHELD_CHOICES = {'user_input': ('stop',)}


def _display(value):
    if value is None:
        return None
    if not isinstance(value, dict) or value.get('state') not in PERSON_WAIT_DISPLAY_STATES:
        raise PersonWaitError('display_unknown')
    if value['state'] == 'shown':
        return {'state': 'shown', 'reason': None}
    if value.get('reason') not in PERSON_WAIT_DISPLAY_REASONS:
        raise PersonWaitError('display_reason_unknown')
    return {'state': 'withheld', 'reason': value['reason']}


def build_person_wait(kind, *, subject_type, subject_id, request_id=None, choices=None,
                      since=None, expires_at=None, display=None):
    """The one record of a wait on the person. Raises ``PersonWaitError`` outside the vocabulary.

    ``choices`` are the saved record's own (a gate's choices); they must be among the kind's.
    Without them the kind's usual choices are used. ``display`` says whether the waiting item's
    text was shown or withheld by the content check; a withheld item can only be stopped.
    """
    if kind not in PERSON_WAIT_CHOICES:
        raise PersonWaitError('kind_unknown')
    if subject_type not in PERSON_WAIT_SUBJECT_TYPES:
        raise PersonWaitError('subject_type_unknown')
    subject = _identifier(subject_id)
    if not subject:
        raise PersonWaitError('subject_id_missing')
    allowed = PERSON_WAIT_CHOICES[kind]
    if choices is None:
        selected = list(_UNSTATED_CHOICES.get(kind, allowed))
    else:
        selected = [choice for choice in allowed if choice in set(choices)]
        if set(choices) - set(allowed):
            raise PersonWaitError('choice_unknown')
    shown = _display(display)
    if shown is not None and shown['state'] == 'withheld':
        if kind not in _WITHHELD_CHOICES:
            raise PersonWaitError('display_not_checked_for_kind')
        selected = [choice for choice in selected if choice in _WITHHELD_CHOICES[kind]]
    return {
        'kind': kind,
        'subject': {'type': subject_type, 'id': subject},
        'request_id': _identifier(request_id),
        'choices': selected,
        'since': _timestamp(since),
        'expires_at': _timestamp(expires_at),
        **({'display': shown} if shown is not None else {}),
    }


def is_person_wait(value):
    """Whether ``value`` is a record this module builds: the content check's one rule for it."""
    if not isinstance(value, dict) or set(value) - {'display'} != {
        'kind', 'subject', 'request_id', 'choices', 'since', 'expires_at',
    }:
        return False
    if 'display' in value:
        try:
            if _display(value['display']) != value['display']:
                return False
        except PersonWaitError:
            return False
    subject = value.get('subject')
    return (
        value.get('kind') in PERSON_WAIT_CHOICES
        and isinstance(subject, dict) and set(subject) == {'type', 'id'}
        and subject.get('type') in PERSON_WAIT_SUBJECT_TYPES
        and isinstance(subject.get('id'), str)
        and isinstance(value.get('choices'), list)
        and set(value['choices']) <= set(PERSON_WAIT_CHOICES[value['kind']])
        and all(value.get(key) is None or isinstance(value[key], str) for key in ('request_id', 'since', 'expires_at'))
    )


def person_wait_key(waiting):
    """A stable key for one wait: its subject and request. The alert is keyed by it."""
    subject = waiting['subject']
    identity = '|'.join((subject['type'], subject['id'], waiting['kind'], waiting.get('request_id') or ''))
    return 'person_wait_' + hashlib.sha256(identity.encode('utf-8')).hexdigest()


def interaction_person_wait(event, *, subject_type, subject_id):
    """The wait a server interaction frame stands for, or None when the frame is not one."""
    if not isinstance(event, dict):
        return None
    kind = INTERACTION_FRAME_KINDS.get(event.get('type'))
    if kind is None:
        return None
    request = event.get('input_request') if kind == 'user_input' else (
        event.get('credential_request') if kind == 'action_credentials' else None
    )
    request = request if isinstance(request, dict) else {}
    return build_person_wait(
        kind, subject_type=subject_type, subject_id=subject_id,
        request_id=request.get('id'), expires_at=request.get('expires_at'),
        choices=request.get('choices') if kind == 'user_input' else None,
        since=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        display=request.get('display') if kind == 'user_input' else None,
    )


def waiting_frames(event, waiting):
    """The frames a classic chat stream ends with when it stops for the person.

    The interaction frame the classic page reads, carrying the typed wait, then the terminal
    waiting frame. Neither carries reply text.
    """
    return [
        {**event, 'waiting': waiting},
        {'type': WAITING_FRAME_TYPE, 'waiting': waiting},
    ]


def is_waiting_frame(payload):
    return isinstance(payload, dict) and payload.get('type') == WAITING_FRAME_TYPE and is_person_wait(
        payload.get('waiting'),
    )


def carries_person_wait(payload):
    """A frame that stands for a wait on the person: it carries a valid typed wait."""
    return isinstance(payload, dict) and is_person_wait(payload.get('waiting'))


def output_needs_review(gate):
    """Whether a workflow's output gate waits on a person, and not on the run's own work.

    Only a publication that awaits its destination's approval does (from 1.0.381). Before, a run
    waiting on a calculation told its person that an output was waiting for their review.
    """
    publication = gate.get('publication') if isinstance(gate, dict) else None
    return isinstance(publication, dict) and publication.get('state') == 'waiting_approval'


def workflow_person_wait(state, *, run_id, gate=None):
    """The wait a workflow runtime state stands for, or None when the run is not waiting on the person."""
    kind = WORKFLOW_STATE_KINDS.get(state)
    if kind is None:
        return None
    gate = gate if isinstance(gate, dict) else {}
    if state == 'waiting_output' and not output_needs_review(gate):
        return None
    gate_choices = gate.get('choices')
    choices = None
    if isinstance(gate_choices, (list, tuple, set, frozenset)) and gate_choices:
        allowed = set(PERSON_WAIT_CHOICES[kind])
        # A gate may hold a runtime-only choice (such as repeating a step) that the page does not
        # offer; only the choices the person is offered are reported.
        choices = [choice for choice in gate_choices if choice in allowed]
    return build_person_wait(
        kind, subject_type='workflow_run', subject_id=run_id,
        request_id=gate.get('id'), choices=choices,
        since=gate.get('opened_at') or gate.get('created_at'), expires_at=gate.get('expires_at'),
    )
