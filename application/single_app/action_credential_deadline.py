# action_credential_deadline.py
"""Account for human credential waits without changing retained deadline guards."""

from datetime import datetime, timedelta, timezone
from collections.abc import Mapping
import math


MAX_HUMAN_WAIT_SECONDS = 86400
OUTCOME_PENDING = "pending"


def run_form_waits(record, *, waiting_only=True):
    """The open forms the server wrote for this run before a step (from 1.0.268).

    With ``waiting_only`` the list is empty unless the run waits on the person for nothing else:
    such a run has one way on, whether its form is answered or expires, so it never times out.
    """
    getter = record.get if isinstance(record, Mapping) else lambda key, default=None: getattr(record, key, default)
    entries = {
        entry.get("request_id"): entry for entry in getter("step_field_requests", None) or ()
        if isinstance(entry, Mapping) and entry.get("outcome") == OUTCOME_PENDING
        and entry.get("run_id") == getter("id", None)
    }
    if not waiting_only:
        return list(entries.values())
    asked = [
        wait.get("request_id") for wait in (getter("pending_results", None) or {}).values()
        if wait.get("kind") in {"action_credentials", "user_input"}
    ]
    if not asked or any(request_id not in entries for request_id in asked):
        return []
    return [entries[request_id] for request_id in dict.fromkeys(asked)]


def form_waits_over(record, *, now=None):
    """Whether the only waits this run holds on the person are its own forms, and none is open.

    A form is over once its outcome is settled, or once its time to be answered has passed. The run
    can then be continued by whoever comes first, without the person's request.
    """
    entries = {
        entry.get("request_id"): entry for entry in record.get("step_field_requests") or ()
        if isinstance(entry, Mapping) and entry.get("run_id") == record.get("id")
    }
    asked = [
        wait.get("request_id") for wait in (record.get("pending_results") or {}).values()
        if wait.get("kind") in {"action_credentials", "user_input"}
    ]
    moment = (now or datetime.now(timezone.utc)).timestamp()
    return bool(asked) and all(
        request_id in entries and (
            entries[request_id].get("outcome") != OUTCOME_PENDING or moment >= entries[request_id]["expires_at"]
        ) for request_id in asked
    )


def execution_deadline(value, *, now=None):
    getter = value.get if isinstance(value, Mapping) else lambda key, default=None: getattr(value, key, default)
    deadline = datetime.fromisoformat(getter("execution_deadline_at"))
    if deadline.tzinfo is None:
        raise ValueError("An aware execution deadline is required.")
    seconds = getter("credential_wait_seconds", 0)
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("Invalid credential wait accounting.")
    started = getter("credential_wait_started_at")
    if started and getter("status") == "waiting":
        waits = getter("pending_results", {}) or {}
        if any(wait.get("kind") in {"action_credentials", "user_input"} for wait in waits.values()):
            moment = datetime.fromisoformat(started)
            if moment.tzinfo is None:
                raise ValueError("An aware credential wait timestamp is required.")
            waited = seconds + max(0, ((now or datetime.now(timezone.utc)) - moment).total_seconds())
            # The server's own form is completed whenever its run is next continued, so all of that
            # wait is the person's. Any other wait keeps its bound, beside what is already credited.
            seconds = waited if run_form_waits(value) else max(seconds, min(MAX_HUMAN_WAIT_SECONDS, waited))
    return deadline + timedelta(seconds=seconds)


def finish_human_wait(record, *, now):
    """Only the owned continuation CAS admits this server-recorded clock adjustment."""
    deadline = execution_deadline(record, now=now)
    original = datetime.fromisoformat(record["execution_deadline_at"])
    return {
        "credential_wait_seconds": (deadline - original).total_seconds(),
        "credential_wait_started_at": None,
    }
