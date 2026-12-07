# functions_orchestration_output_wait.py
"""How long a run waits on a file that nothing is working on, and what it waits on.

Version: 1.0.42
Implemented in: 1.0.19; the file's run counts from 1.0.42

A run whose file step waits on its output (wait kind ``orchestration_output``) waited until
the run's own deadline when nothing advanced that output: on 0.261.514 a commit that lost its
lease left a run waiting 49 minutes, and the log did not say what the run was waiting on (item
70 of docs/explanation/features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md).

An output is advanced only by a claim of its next attempt. The run that owns the step makes
that attempt for a file whose results need its sign-in, trying again every 5 to 30 seconds
while it waits; the scheduler makes it for every other file, every 30 seconds, under a lock a
lost worker holds for one lease at most. A live attempt holds a lease it renews, and a failed
attempt that is tried again names when (``next_retry_at``). So a file that has been due for an
attempt, with no live lease and no retry still to come, for longer than two of its leases has
nothing working on it. Such a file is failed with ``output_wait_limit``; its step fails with the
same code, and the run's next attempt is decided like any other failure's (retry, the
information available, or a revised plan).

Both makers of an attempt work under the file's run. The run makes its attempt under its own
execution lease, and the scheduler claims that lease before it makes one. So while the run's
lease is live, the run is working and the scheduler cannot make the attempt. In run 16 a Word
file was failed 259 seconds after it became due, while its run was still checking a parallel
step's answer: no attempt could have been made in that time. From 1.0.42 the clock therefore
runs only while nothing holds the file or its run, from the latest of the moment the file
became due and the end of the last lease on either. A lease still named on the run ended at its
expiry, so a holder lost with its lease live (an expired lease with no successor) is still
caught. A released lease is gone from the run: it ended no later than the run's last write,
which is the moment taken.

The wait is not bounded by its length alone: a long render that keeps renewing its lease, a
file waiting out a retry delay, or a run still working on its other steps is working. The run's
own deadline bounds them all. Nothing here reads a file's name or content. Only codes, counts,
durations and hashes are logged.
"""

# The rendering service loads this module, and loads without the application's owners: the
# log functions are imported where a record is written.
import hashlib
import logging
from datetime import datetime, timezone


OUTPUT_WAIT_LIMIT_CODE = 'output_wait_limit'
WAIT_KIND_OUTPUT = 'orchestration_output'
PENDING_OUTPUT_STATES = frozenset({'waiting', 'rendering', 'retry_scheduled'})
# A file due for an attempt is claimed within one lease by whatever makes its attempts; two
# leases with no claim is the limit.
OUTPUT_WAIT_LEASES = 2

# Who holds the claim of a waiting file's attempt, as one closed code: nobody, a worker outside
# any claim of the run (the scheduler's), the run's current claim, an earlier claim of the run,
# or a claim of the run that could not be compared because the run could not be read.
CLAIM_NONE = 'none'
CLAIM_WORKER = 'worker_claim'
CLAIM_THIS_RUN = 'this_run_claim'
CLAIM_EARLIER_RUN = 'earlier_run_claim'
CLAIM_UNKNOWN = 'unknown'

_LOG_PREFIX = '[ORCHESTRATION_OUTPUT]'
STAGE_WAIT_STARTED = 'output_wait_started'
STAGE_WAIT_LIMIT = 'output_wait_limit_reached'


def _time(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _lease(record):
    lease = record.get('lease') if isinstance(record, dict) else None
    return lease if isinstance(lease, dict) and lease.get('token') else None


def _lease_live(record, now):
    lease = _lease(record)
    expires_at = _time(lease.get('expires_at')) if lease else None
    return expires_at is not None and expires_at > now


def _run_lease(run):
    lease = run.get('execution_lease') if isinstance(run, dict) else None
    return lease if isinstance(lease, dict) and lease.get('token') else None


def output_wait_limit_seconds(lease_seconds):
    """The longest a pending file may be due for an attempt that nothing claims."""
    return OUTPUT_WAIT_LEASES * lease_seconds


def _past_limit(due_since, now, lease_seconds):
    return due_since is not None and (now - due_since).total_seconds() > output_wait_limit_seconds(
        lease_seconds,
    )


def run_lease_live(run, now):
    """Whether the file's run holds a live execution lease; ``None`` when the run is unknown.

    A lease whose expiry cannot be read is taken as live, as the run's own lease reader takes it.
    """
    if not isinstance(run, dict):
        return None
    lease = _run_lease(run)
    if lease is None:
        return False
    expires_at = _time(lease.get('expires_at'))
    return expires_at is None or expires_at > now


def run_lease_ended_at(run, now):
    """When the last execution lease on the file's run ended (from 1.0.42).

    ``None`` while one is live or the run is unknown. A lease still named on the run ended at
    its expiry. A released lease is gone from the run: it ended no later than the run's last
    write, which is the moment taken.
    """
    if run_lease_live(run, now) is not False:
        return None
    lease = _run_lease(run)
    return _time(lease.get('expires_at')) if lease else _time(run.get('updated_at'))


def _file_due_since(record, now):
    """Since when the file's own record has been due for an attempt.

    ``None`` while its lease is live or a retry is still to come. Otherwise the latest of its
    last write, its lease's end and its retry time.
    """
    if not isinstance(record, dict) or record.get('state') not in PENDING_OUTPUT_STATES:
        return None
    if _lease_live(record, now):
        return None
    retry_at = _time(record.get('next_retry_at'))
    if retry_at is not None and retry_at > now:
        return None
    lease = _lease(record)
    moments = [
        moment for moment in (
            _time(record.get('updated_at')), retry_at,
            _time(lease.get('expires_at')) if lease else None,
        ) if moment is not None
    ]
    return max(moments) if moments else None


def output_due_since(record, now, *, run):
    """Since when the next attempt at a pending file could have been claimed.

    ``None`` while something is working on it or waiting for it: a live lease on the file, a
    retry whose time has not come, or a live execution lease on its run (from 1.0.42). Also
    ``None`` when its run is unknown, since whether the run holds it cannot be said. Otherwise
    the latest of the file's last write, its lease's end, its retry time and the end of its
    run's last lease.
    """
    due_since = _file_due_since(record, now)
    if due_since is None or run_lease_live(run, now) is not False:
        return None
    ended_at = run_lease_ended_at(run, now)
    return due_since if ended_at is None else max(due_since, ended_at)


def output_wait_limit_reached(record, now, *, run, lease_seconds):
    """Whether nothing has worked on this pending file, nor on its run, for longer than its limit."""
    return _past_limit(output_due_since(record, now, run=run), now, lease_seconds)


def file_wait_limit_reached(record, now, *, lease_seconds):
    """Whether the file's own record has been due for longer than its limit (from 1.0.42).

    Its run is not read for this. A run can only stop the clock or start it later, never
    earlier, so a file within the limit by its own record is within it, and its run need not be
    read. A file past it is decided with its run (``output_wait_limit_reached``), where the
    failure would be written.
    """
    return _past_limit(_file_due_since(record, now), now, lease_seconds)


def _claim_identity(run):
    """The run's current claim id, as the output store fences a file's attempt with it."""
    if not isinstance(run, dict):
        return None
    lease = run.get('execution_lease') if isinstance(run.get('execution_lease'), dict) else {}
    if lease.get('token'):
        return lease.get('claim_id')
    submission = run.get('continuation_submission')
    return submission.get('claim_id') if isinstance(submission, dict) else None


def claim_holder(record, run):
    """Who holds the claim of a file's attempt, live or lapsed, as one of the codes above."""
    lease = _lease(record)
    if lease is None:
        return CLAIM_NONE
    run_claim = lease.get('run_claim_id')
    if not run_claim:
        return CLAIM_WORKER
    if not isinstance(run, dict):
        return CLAIM_UNKNOWN
    return CLAIM_THIS_RUN if run_claim == _claim_identity(run) else CLAIM_EARLIER_RUN


def _seconds(later, earlier):
    if later is None or earlier is None:
        return None
    return max(0, int((later - earlier).total_seconds()))


def output_wait_facts(record, now, *, run, lease_seconds=None):
    """What a run waits on: the file's kind and key, since when, who holds its claim, the attempt.

    ``run`` is the file's run as read with the file, or ``None`` when it could not be read. Codes,
    counts, durations and a hash only. The file's name, its content and every identifier of the
    person are left out.
    """
    record = record if isinstance(record, dict) else {}
    producer = record.get('producer') if isinstance(record.get('producer'), dict) else {}
    render_spec = record.get('render_spec') if isinstance(record.get('render_spec'), dict) else {}
    lease = _lease(record)
    expires_at = _time(lease.get('expires_at')) if lease else None
    due_since = output_due_since(record, now, run=run)
    attempts = record.get('attempts') if isinstance(record.get('attempts'), list) else []
    latest = attempts[-1] if attempts and isinstance(attempts[-1], dict) else {}
    output_id = record.get('id')
    from functions_appinsights import workflow_log_context

    facts = {
        **workflow_log_context(
            run_id=producer.get('run_id'), conversation_id=producer.get('conversation_id'),
            step_id=producer.get('step_id'),
        ),
        'wait_kind': WAIT_KIND_OUTPUT,
        'output_format': render_spec.get('output_format'),
        'output_state': record.get('state'),
        'output_id_hash': (
            hashlib.sha256(output_id.encode('utf-8')).hexdigest() if isinstance(output_id, str) else None
        ),
        'waited_seconds': _seconds(now, _time(record.get('created_at'))),
        'attempt_started_seconds': _seconds(now, _time(latest.get('started_at'))),
        'due_seconds': _seconds(now, due_since),
        'claim_holder': claim_holder(record, run),
        'lease_live': expires_at is not None and expires_at > now,
        'lease_remaining_seconds': _seconds(expires_at, now) if expires_at is not None else None,
        # The run's part of the wait (from 1.0.42): whether it holds its lease, and how long
        # ago its last lease ended.
        'run_lease_live': run_lease_live(run, now),
        'run_lease_ended_seconds': _seconds(now, run_lease_ended_at(run, now)),
        'output_attempt': record.get('attempt_count') if type(record.get('attempt_count')) is int else None,
        'automatic_attempts': (
            record.get('automatic_attempts') if type(record.get('automatic_attempts')) is int else None
        ),
        'run_attempt': (
            producer.get('attempt_index') if type(producer.get('attempt_index')) is int else None
        ),
        'retry_due_seconds': _seconds(_time(record.get('next_retry_at')), now),
    }
    if type(lease_seconds) is int:
        facts['wait_limit_seconds'] = output_wait_limit_seconds(lease_seconds)
    return facts


def log_output_wait(stage, facts, *, level=logging.INFO):
    """One record of what a waiting run waits on. Never raises: a record never changes a wait."""
    try:
        from functions_appinsights import log_event

        log_event(
            f'{_LOG_PREFIX} A run is waiting on a file.' if stage == STAGE_WAIT_STARTED
            else f'{_LOG_PREFIX} A file nothing worked on reached its wait limit.',
            extra={'stage': stage, **(facts or {})}, level=level,
        )
    except Exception:
        # Telemetry only: a record that cannot be written is dropped, so the wait it
        # describes goes on exactly as it would without it.
        pass


def read_output_wait_facts(service, output_id, *, now=None):
    """Read one file and its run to describe the wait; ``None`` when the file cannot be read.

    Only for the two moments the wait is logged: never on every read of a file.
    """
    try:
        store = service.store
        record = store.get(output_id)
        try:
            run = store.current_run(record, stopping=True)
        except Exception:
            run = None
        return output_wait_facts(
            record, now or store.clock(), run=run, lease_seconds=getattr(store, 'lease_seconds', None),
        )
    except Exception:
        return None
