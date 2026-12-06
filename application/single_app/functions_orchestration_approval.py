# functions_orchestration_approval.py
"""Who approved an orchestration attempt, and which approval it runs under.

Version: 1.0.43
Implemented in: 1.0.43

A person approves a plan by running it: the claim that starts the run records them
(``claim_plan_run``). When the server follows a failed attempt with the next one, nobody runs
anything. The server prepares that attempt and starts it itself. Before 1.0.43 the attempt was
prepared as a retry waiting for the person's approval and then claimed as though the person had
approved it, so its record named them as the approver of a run they never saw.

Such an attempt now has its own approval record, written when the server prepares it:

- ``mode`` is ``automatic_continuation``. It is a recorded mode, never one a person, a setting
  or a planner can ask for: ``APPROVAL_MODES`` does not hold it.
- ``state`` is ``approved`` from the start, so the attempt never waits for anyone.
- ``approved_by`` is ``system``.
- ``inherited_approval`` names the approval a person gave that the attempt continues under: the
  run that holds it, its mode and when it was given. A later automatic attempt names the same
  one, so every attempt of a turn points at the approval a person actually gave.

An attempt a person starts (a retry they ask for, or an attempt the server prepared and handed
back to them) records the person, as it always did.
"""

from copy import deepcopy

# The modes a person, a setting or a planner can ask for, and the states of an approval. This
# module imports nothing of the application's, so the schema and every module that reads or
# writes an approval can import it without an import cycle.
APPROVAL_MODE_MANUAL = 'manual'
APPROVAL_MODE_TIMED = 'timed'
APPROVAL_MODE_AUTO = 'auto'
APPROVAL_MODES = (APPROVAL_MODE_MANUAL, APPROVAL_MODE_TIMED, APPROVAL_MODE_AUTO)

APPROVAL_STATE_PENDING = 'pending'
APPROVAL_STATE_APPROVED = 'approved'
APPROVAL_STATE_REJECTED = 'rejected'
APPROVAL_STATE_EXPIRED = 'expired'
APPROVAL_STATES = (
    APPROVAL_STATE_PENDING,
    APPROVAL_STATE_APPROVED,
    APPROVAL_STATE_REJECTED,
    APPROVAL_STATE_EXPIRED,
)

# A recorded mode only: APPROVAL_MODES does not hold it.
APPROVAL_MODE_AUTOMATIC_CONTINUATION = 'automatic_continuation'
APPROVER_SYSTEM = 'system'
# Said in place of the person's id where an attempt's approver is shown to them.
APPROVER_PERSON = 'person'
# The approval an automatic attempt continues under, by the run that holds it.
INHERITED_APPROVAL_FIELDS = ('run_id', 'mode', 'approved_at')
# Facts about the plan, not about who approved it: an attempt keeps them whoever approves it.
_PLAN_APPROVAL_FIELDS = ('edited', 'floor')


def _text(value):
    return value if isinstance(value, str) and value else None


def is_automatic_continuation(approval):
    """Whether an approval record is the server's, for an attempt it continued by itself."""
    return isinstance(approval, dict) and approval.get('mode') == APPROVAL_MODE_AUTOMATIC_CONTINUATION


def granted_approval(value):
    """``value`` as the approval a person gave, or None when it does not name one exactly."""
    if not isinstance(value, dict) or set(value) != set(INHERITED_APPROVAL_FIELDS):
        return None
    run_id, mode, approved_at = (value.get(name) for name in INHERITED_APPROVAL_FIELDS)
    if not _text(run_id) or mode not in APPROVAL_MODES or not _text(approved_at):
        return None
    return {'run_id': run_id, 'mode': mode, 'approved_at': approved_at}


def inherited_approval(record):
    """The approval a person gave that an automatic attempt after ``record`` continues under.

    ``record`` is the failed attempt the server follows. When a person approved it, that is its
    own approval. When the server started it, it is the approval that attempt continued under.
    None when the record names neither: then nothing continues it without the person.
    """
    record = record if isinstance(record, dict) else {}
    approval = record.get('approval')
    if not isinstance(approval, dict) or approval.get('state') != APPROVAL_STATE_APPROVED:
        return None
    if is_automatic_continuation(approval):
        if approval.get('approved_by') != APPROVER_SYSTEM:
            return None
        return granted_approval(approval.get('inherited_approval'))
    approver = _text(approval.get('approved_by'))
    if approver is None or approver == APPROVER_SYSTEM:
        return None
    return granted_approval({
        'run_id': record.get('id'), 'mode': approval.get('mode'), 'approved_at': approval.get('approved_at'),
    })


def automatic_continuation_approval(approval, inherited, approved_at):
    """The approval record of an attempt the server continues by itself.

    ``approval`` is the plan's approval block, of which only the plan's own facts are kept;
    ``inherited`` is what ``inherited_approval`` returned for the failed attempt.
    """
    grant = granted_approval(inherited)
    if grant is None or not _text(approved_at):
        raise ValueError('An automatic continuation needs the approval it continues under.')
    approval = approval if isinstance(approval, dict) else {}
    return {
        **{name: deepcopy(approval[name]) for name in _PLAN_APPROVAL_FIELDS if name in approval},
        'mode': APPROVAL_MODE_AUTOMATIC_CONTINUATION, 'state': APPROVAL_STATE_APPROVED,
        'approved_at': approved_at, 'approved_by': APPROVER_SYSTEM, 'inherited_approval': grant,
    }


def retry_approval(approval):
    """The approval record of an attempt that waits for the person to run it."""
    approval = approval if isinstance(approval, dict) else {}
    return {
        **{name: deepcopy(value) for name, value in approval.items() if name != 'inherited_approval'},
        'mode': APPROVAL_MODE_MANUAL, 'state': APPROVAL_STATE_PENDING, 'approved_at': None, 'approved_by': None,
    }


def person_approval(approval, user_id, approved_at):
    """The approval record of an attempt the person starts now.

    An attempt the server prepared and the person runs instead is theirs: it waited for them
    as any retry does, so it is recorded as one they approved by hand.
    """
    approval = retry_approval(approval) if is_automatic_continuation(approval) else dict(approval or {})
    return {**approval, 'state': APPROVAL_STATE_APPROVED, 'approved_at': approved_at, 'approved_by': user_id}


def automatic_continuation_recorded(record):
    """Whether ``record`` is an attempt the server prepared to start itself, recorded as such.

    The run record and its plan hold the same approval: the server's, with the approval it
    continues under. Anything else was written by another path, and the server does not start it.
    """
    record = record if isinstance(record, dict) else {}
    approval = record.get('approval')
    plan = record.get('plan') if isinstance(record.get('plan'), dict) else {}
    return (
        record.get('server_continuation') is True and bool(_text(record.get('retry_of_run_id')))
        and is_automatic_continuation(approval) and approval == plan.get('approval')
        and approval.get('state') == APPROVAL_STATE_APPROVED and approval.get('approved_by') == APPROVER_SYSTEM
        and bool(_text(approval.get('approved_at')))
        and granted_approval(approval.get('inherited_approval')) == approval.get('inherited_approval')
    )


def approval_meets_floor(approval, floor):
    """Whether an approval meets a plan's approval floor.

    A floor asks that a person run the plan themselves, in the floor's mode. An attempt the
    server continued meets it through the approval it continues under, which a person gave.
    """
    if not isinstance(approval, dict) or not isinstance(floor, dict):
        return False
    if is_automatic_continuation(approval):
        grant = granted_approval(approval.get('inherited_approval'))
        return grant is not None and grant['mode'] == floor.get('mode')
    return approval.get('mode') == floor.get('mode')


def approval_run_id(record):
    """The run whose approval ``record`` runs under: its own, or the one it continues under."""
    record = record if isinstance(record, dict) else {}
    approval = record.get('approval')
    if is_automatic_continuation(approval):
        grant = granted_approval(approval.get('inherited_approval'))
        return grant['run_id'] if grant else None
    return _text(record.get('id'))


def attempt_approval_row(record):
    """How an attempt was approved, for the person whose turn it is: codes, times and run ids.

    ``approver`` is ``person`` or ``system``, or None while nobody has approved the attempt.
    The server is the approver only of an attempt it continued by itself. No user id is in it.
    """
    record = record if isinstance(record, dict) else {}
    approval = record.get('approval') if isinstance(record.get('approval'), dict) else {}
    automatic = is_automatic_continuation(approval)
    approved = approval.get('state') == APPROVAL_STATE_APPROVED and bool(_text(approval.get('approved_by')))
    return {
        'mode': approval.get('mode'), 'state': approval.get('state'),
        'approved_at': approval.get('approved_at'),
        'approver': (APPROVER_SYSTEM if automatic else APPROVER_PERSON) if approved else None,
        'inherited_approval': granted_approval(approval.get('inherited_approval')) if automatic else None,
    }
