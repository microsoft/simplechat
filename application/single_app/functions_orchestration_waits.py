# functions_orchestration_waits.py
"""Every wait of a run: what it is for, who can end it, when to look next and when it is over.

Version: 1.0.381
Implemented in: 1.0.381

A chat run waits on a calculation, a file, a saved workflow's run or its person. A workflow run
waits on a task's own chat run, a background output, a publication or its person. Until 1.0.381
each driver kept its own partial list of these kinds, a workflow took every wait on its own chat
run as finished, and a run whose saved results name an external source was refused to every caller
but a signed-in page, the workflow that had started it included. In run 27 (WF-06) that made one
workflow restart itself 3,352 times in two hours, with a notice to the person each time, while
nothing read the calculation it waited for.

This module holds the one registry of wait kinds and three rules:

- ``open_wait`` builds the record of a wait. ``owner`` says who can end it: ``server`` when the
  awaited work ends by itself, ``person`` when an answer or a decision does. A server's wait has
  an end (``ends_at``); one on the person has none here, because only the person ends it.
- ``child_run_verdict`` says, from the awaited thing's saved state, whether to
  continue now (``ready``), look again later (``not_ready``) or stop (``stuck``, with a code).
- ``can_continue`` compares what the paused run needs with what its caller holds. It only decides
  who tries: every read of a result is still authorized by its own reader.

Nothing here reads or writes storage, calls a model or reads the text of a step.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import MappingProxyType


OWNER_SERVER = "server"
OWNER_PERSON = "person"

# What a server's wait is on, as the person is told: "Running: waiting on a calculation".
WAITS_ON_CALCULATION = "calculation"
WAITS_ON_FILE = "file"
WAITS_ON_RUN = "run"
WAITS_ON_PUBLICATION = "publication"
WAITS_ON = frozenset({WAITS_ON_CALCULATION, WAITS_ON_FILE, WAITS_ON_RUN, WAITS_ON_PUBLICATION})

KIND_CALCULATION = "native_tabular_compute"
KIND_WORKFLOW_RUN = "saved_workflow_run"
KIND_FILE = "orchestration_output"
KIND_RESULT = "orchestration_result"
KIND_CREDENTIALS = "action_credentials"
KIND_QUESTION = "user_input"
KIND_CHILD_RUN = "child_run"
KIND_BACKGROUND_OUTPUT = "background_output"
KIND_PUBLICATION = "artifact_publication"
KIND_TABLE_JOB = "table_job"

# The codes a wait can end with. Their sentences are in functions_orchestration_failures.
WAIT_LIMIT_CODE = "wait_limit"
PERSON_NEEDED_CODE = "person_needed_in_workflow"
WAIT_END_CODES = frozenset({WAIT_LIMIT_CODE, PERSON_NEEDED_CODE})


@dataclass(frozen=True)
class WaitKind:
    """One kind of wait. ``capability_id`` is the step the scheduler claims a continuation for."""

    owner: str
    waits_on: str | None = None
    capability_id: str | None = None


WAIT_KINDS = MappingProxyType({
    # A chat run's waits, saved on its waiting steps and in ``pending_results``.
    KIND_CALCULATION: WaitKind(OWNER_SERVER, WAITS_ON_CALCULATION, "tabular_analyze"),
    KIND_WORKFLOW_RUN: WaitKind(OWNER_SERVER, WAITS_ON_RUN, "workflow_run"),
    KIND_FILE: WaitKind(OWNER_SERVER, WAITS_ON_FILE),
    KIND_RESULT: WaitKind(OWNER_SERVER, WAITS_ON_RUN),
    KIND_CREDENTIALS: WaitKind(OWNER_PERSON),
    KIND_QUESTION: WaitKind(OWNER_PERSON),
    # A workflow run's waits, saved on its gate.
    KIND_CHILD_RUN: WaitKind(OWNER_SERVER, WAITS_ON_RUN),
    KIND_BACKGROUND_OUTPUT: WaitKind(OWNER_SERVER, WAITS_ON_CALCULATION),
    KIND_PUBLICATION: WaitKind(OWNER_SERVER, WAITS_ON_PUBLICATION),
    "approval": WaitKind(OWNER_PERSON),
    "recovery_decision": WaitKind(OWNER_PERSON),
    "sign_in": WaitKind(OWNER_PERSON),
    "paused": WaitKind(OWNER_PERSON),
    # A chat turn's wait on a background table job. ``context`` holds what answers it: the
    # turn's message ids and the references to answer from.
    KIND_TABLE_JOB: WaitKind(OWNER_SERVER, WAITS_ON_CALCULATION),
})
# The waits of a chat run only its person can end: an answer to a question, or credentials.
RUN_PERSON_WAIT_KINDS = frozenset({KIND_CREDENTIALS, KIND_QUESTION})
# The waits the scheduler claims a continuation for, with the capability whose step declares each.
SCHEDULED_WAIT_KINDS = MappingProxyType({
    name: kind.capability_id for name, kind in WAIT_KINDS.items() if kind.capability_id
})

# The first looks come quickly, because most calculations are short; then every 30 seconds.
LOOK_SECONDS = (5, 10, 20, 30)
# A wait on the person moves when they act, and that puts the run back to work at once. This look
# is for the time that did not reach the workflow's record, so it can be slow.
PERSON_LOOK_SECONDS = 600
# The longest a workflow waits on its own work that states no limit.
SERVER_WAIT_LIMIT_SECONDS = 24 * 60 * 60

READY = "ready"
NOT_READY = "not_ready"
STUCK = "stuck"

# What a paused run needs from whoever continues it, and what each caller holds.
NEEDS_NOTHING = "nothing"
NEEDS_ROLES = "roles"
NEEDS_PERSON_SESSION = "person_session"
HOLDS_NOTHING = "nothing"
HOLDS_WORKFLOW_PRINCIPAL = "workflow_principal"
HOLDS_SESSION = "session"
_SATISFIES = MappingProxyType({
    HOLDS_NOTHING: frozenset({NEEDS_NOTHING}),
    HOLDS_WORKFLOW_PRINCIPAL: frozenset({NEEDS_NOTHING, NEEDS_ROLES}),
    HOLDS_SESSION: frozenset({NEEDS_NOTHING, NEEDS_ROLES, NEEDS_PERSON_SESSION}),
})

_WAIT_FIELDS = frozenset({"kind", "owner", "waits_on", "awaits", "opened_at", "ends_at", "context"})
_CONTEXT_FIELDS = frozenset({"message_ids", "references"})
_TERMINAL_RUN_STATES = frozenset({"completed", "failed", "cancelled"})
_ENDED_FILE_STATES = frozenset({"completed", "failed", "cancelled"})


@dataclass(frozen=True)
class WaitVerdict:
    """What to do about a wait now. ``code`` is set only for ``stuck``."""

    state: str
    code: str | None = None


def can_continue(holder, need):
    """Whether a caller that holds ``holder`` may try to continue a run that needs ``need``."""
    if need not in _SATISFIES[HOLDS_SESSION]:
        raise ValueError("The need of a paused run is unknown.")
    return need in _SATISFIES[holder]


def _moment(value):
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return moment.astimezone(timezone.utc) if moment.tzinfo is not None else None


def awaited_digest(awaited):
    """A stable name for what a wait is on. It carries no id, so it can be shown."""
    encoded = json.dumps(awaited, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def open_wait(kind, *, now, awaited, waits_on=None, limit_at=None, previous=None, context=None):
    """The record of one wait, or the earlier record when it is still the same wait.

    ``limit_at`` is a limit that already bounds the wait, such as a run's deadline. Without one,
    a server's wait ends ``SERVER_WAIT_LIMIT_SECONDS`` after it opened. A wait opened again on the
    same awaited thing keeps when it opened and when it ends, so opening it again never extends it.
    """
    entry = WAIT_KINDS[kind]
    waits_on = waits_on or entry.waits_on
    if entry.owner == OWNER_SERVER and waits_on not in WAITS_ON:
        raise ValueError("What the wait is on is unknown.")
    digest = awaited_digest(awaited)
    if isinstance(previous, Mapping) and previous.get("kind") == kind and previous.get("awaits") == digest:
        return {**dict(previous), "waits_on": waits_on}
    moment = _moment(now)
    ends_at = None
    if entry.owner == OWNER_SERVER:
        ends_at = _moment(limit_at) or moment + timedelta(seconds=SERVER_WAIT_LIMIT_SECONDS)
    wait = {
        "kind": kind, "owner": entry.owner, "waits_on": waits_on, "awaits": digest,
        "opened_at": moment.isoformat(), "ends_at": ends_at.isoformat() if ends_at else None,
    }
    if context is not None:
        if not isinstance(context, Mapping) or set(context) - _CONTEXT_FIELDS:
            raise ValueError("The context of the wait is unsupported.")
        wait["context"] = dict(context)
    return wait


def is_wait(value):
    """Whether ``value`` is a record ``open_wait`` builds."""
    if not isinstance(value, Mapping) or set(value) - _WAIT_FIELDS:
        return False
    entry = WAIT_KINDS.get(value.get("kind")) if isinstance(value.get("kind"), str) else None
    if entry is None or value.get("owner") != entry.owner:
        return False
    if entry.owner == OWNER_SERVER and (value.get("waits_on") not in WAITS_ON or _moment(value.get("ends_at")) is None):
        return False
    return _moment(value.get("opened_at")) is not None and isinstance(value.get("awaits"), str)


def wait_ended(wait, now):
    """Whether the wait has reached its end, met or not."""
    ends_at = _moment((wait or {}).get("ends_at"))
    return ends_at is not None and _moment(now) >= ends_at


def look_seconds(opened_at, now):
    """How long to leave between looks, from how long the wait has been open."""
    opened = _moment(opened_at)
    elapsed = max(0.0, (_moment(now) - opened).total_seconds()) if opened else 0.0
    passed = 0
    for seconds in LOOK_SECONDS[:-1]:
        passed += seconds
        if elapsed < passed:
            return seconds
    return LOOK_SECONDS[-1]


def next_look_at(opened_at, now, *, ends_at=None):
    """When to look at the awaited thing next: never later than the wait's own end."""
    moment = _moment(now) + timedelta(seconds=look_seconds(opened_at, now))
    end = _moment(ends_at)
    return (min(moment, end) if end is not None and end > _moment(now) else moment).isoformat()


def next_person_look_at(now, *, ends_at=None):
    """When to look again at a run that waits on its person: never later than its deadline."""
    moment = _moment(now) + timedelta(seconds=PERSON_LOOK_SECONDS)
    end = _moment(ends_at)
    return (min(moment, end) if end is not None and end > _moment(now) else moment).isoformat()


def pending_waits(run):
    """The typed waits a paused chat run holds, by step."""
    return {
        step_id: wait for step_id, wait in (run.get("pending_results") or {}).items() if isinstance(wait, Mapping)
    }


def awaited_calculations(run):
    """The background calculations a paused chat run waits on."""
    return sorted({
        str(wait["handle"]["job_id"]) for wait in pending_waits(run).values()
        if wait.get("kind") == KIND_CALCULATION and isinstance(wait.get("handle"), Mapping)
        and wait["handle"].get("job_id")
    })


def _pending_files(run):
    return sorted(
        str(output.get("output_id")) for output in run.get("outputs") or ()
        if isinstance(output, Mapping) and output.get("state") not in _ENDED_FILE_STATES
    )


def child_run_wait(run):
    """What a workflow's chat run is itself waiting on: ``(waits_on, awaited)``.

    ``awaited`` changes when the run starts to wait on something else, so the looks at the new
    thing start quickly again.
    """
    calculations, files = awaited_calculations(run), _pending_files(run)
    waits_on = WAITS_ON_CALCULATION if calculations else WAITS_ON_FILE if files else WAITS_ON_RUN
    return waits_on, {"run_id": run.get("id"), "calculations": calculations, "files": files}


def _lease_live(run, moment):
    lease = run.get("execution_lease")
    if not isinstance(lease, Mapping) or not lease.get("token"):
        return False
    expires_at = _moment(lease.get("expires_at"))
    return expires_at is None or expires_at > moment


def publication_pending(run):
    """Whether a run has ended and its reply is still to be written to the conversation (from 1.0.426)."""
    return (run or {}).get("status") in ("completed", "failed") and run.get("finalization_status") == "pending"


def reply_being_written(run, now=None):
    """Whether a worker that holds an ended run is writing its reply (from 1.0.426)."""
    return publication_pending(run) and _lease_live(run, now or datetime.now(timezone.utc))


def child_run_verdict(run, *, holder, need, person_wait_open, deadline_at, job_ended, now):
    """What a workflow does about the chat run its task started, read from that run as saved.

    ``ready`` also covers a run that is over, gone or past its deadline: continuing it is what
    closes it and states the cause. A run that waits on its person, or that needs their session,
    is ``stuck``: a workflow has no page to ask on and never will. ``job_ended(job_id)`` says
    whether a calculation is no longer running, whatever became of it.
    """
    moment = _moment(now)
    if (publication_pending(run) or (run or {}).get("status") == "failed") and _lease_live(run, moment):
        # Its worker is writing the reply or has just closed it, or was lost a moment ago. What
        # follows a failed run can be decided once its lease has ended (from 1.0.426).
        return WaitVerdict(NOT_READY)
    if run is None or run.get("status") in _TERMINAL_RUN_STATES or run.get("cancellation_requested_at"):
        return WaitVerdict(READY)
    deadline = _moment(deadline_at)
    if deadline is not None and deadline <= moment:
        return WaitVerdict(READY)
    if _lease_live(run, moment):
        return WaitVerdict(NOT_READY)
    if run.get("status") == "waiting":
        if person_wait_open or not can_continue(holder, need):
            return WaitVerdict(STUCK, PERSON_NEEDED_CODE)
        calculations = awaited_calculations(run)
        others = [wait for wait in pending_waits(run).values() if wait.get("kind") != KIND_CALCULATION]
        # A file is made by continuing the run, so only a run that waits on nothing but
        # calculations can be left alone until one of them ends.
        if calculations and not others and not _pending_files(run) and not any(map(job_ended, calculations)):
            return WaitVerdict(NOT_READY)
    return WaitVerdict(READY)
