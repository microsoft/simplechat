#!/usr/bin/env python3
# test_orchestration_scheduler_person_waits.py
"""
Functional test for the scheduler scan held by runs that wait on their person.
Version: 1.0.324
Implemented in: 1.0.324

This test ensures that a run which pauses on something only its person can end (an agent's own
question, credentials for an action) or that needs the person's session records, when it pauses,
the moment the scheduler can next do something for it: its deadline. Before, such a run was
selected by every scheduler pass and left as it was, without a write, so it kept its place at the
front of the oldest-first scan and four of them kept every other due run out. The moment is
checked against the deadline function itself, the pause is the production executor's (only the
action's call and storage I/O are doubled), and the scan is the production tick over the test
query double. A run the person stopped is still looked at, and the scheduler now sends a record
for every run it selects and cannot move.
"""

import importlib
import logging
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from test_action_credentials_orchestration_continuation import (  # noqa: F401 (fixtures)
    configure_real_credentials, harness, initialized_continuation,
)
from test_action_personal_credentials import CredentialContainer, manifest
from test_orchestration_action_chart_delivery import ACTION, _enable_action, _normalize, _store
from test_orchestration_harness_scheduler import DueQueryContainer, tick
from test_support.orchestration_harness_execution import compose_step, input_binding


DAY = timedelta(seconds=86400)
UTC = timezone.utc
DEFERRED = "[ORCHESTRATION_RUNS] The scheduler selected a run it could not continue."


def _deadline_module():
    return importlib.import_module("action_credential_deadline")


def _forms_module():
    return importlib.import_module("functions_orchestration_field_requests")


# --- the moment ---------------------------------------------------------------------------


@pytest.mark.parametrize("credited", [0, 1800, 86399, 86400, 90000])
@pytest.mark.parametrize("started_after_deadline", [-7200, -1, 0, 1, 7200])
@pytest.mark.parametrize("kind", ["user_input", "action_credentials"])
def test_the_moment_is_where_the_deadline_function_is_first_passed(credited, started_after_deadline, kind):
    clock = _deadline_module()
    deadline = datetime(2030, 1, 1, 12, tzinfo=UTC)
    started = deadline + timedelta(seconds=credited + started_after_deadline)
    record = {
        "status": "waiting", "execution_deadline_at": deadline.isoformat(),
        "credential_wait_seconds": credited, "credential_wait_started_at": started.isoformat(),
        "pending_results": {"step": {"kind": kind, "request_id": "question"}},
    }
    moment = clock.execution_timeout_at(record)

    def passed(at):
        return clock.execution_deadline(record, now=at) <= at

    assert passed(moment)
    assert not passed(moment - timedelta(seconds=1)) or moment <= started
    # Once passed it stays passed: the moment is the first one.
    assert all(passed(moment + timedelta(seconds=step)) for step in (1, 60, 3600, 86400))
    assert moment.utcoffset() == timedelta(0)


def test_a_run_that_waits_on_nobody_has_the_deadline_with_what_was_credited():
    clock = _deadline_module()
    deadline = datetime(2030, 1, 1, 12, tzinfo=UTC)
    record = {"status": "waiting", "execution_deadline_at": deadline.isoformat(), "credential_wait_seconds": 600}
    assert clock.execution_timeout_at(record) == deadline + timedelta(seconds=600)
    assert clock.execution_timeout_at({**record, "execution_deadline_at": "not a time"}) is None
    assert clock.execution_timeout_at({**record, "execution_deadline_at": "2030-01-01T12:00:00"}) is None
    assert clock.execution_timeout_at({**record, "credential_wait_seconds": -1}) is None


# --- which runs get one -------------------------------------------------------------------


def _paused(**changes):
    deadline = datetime(2030, 1, 1, 12, tzinfo=UTC)
    return {
        "id": "run-1", "status": "waiting", "execution_deadline_at": deadline.isoformat(),
        "credential_wait_started_at": (deadline - timedelta(minutes=5)).isoformat(),
        "pending_results": {}, "step_field_requests": [], **changes,
    }


def _form(request_id, expires_at):
    return {"request_id": request_id, "run_id": "run-1", "step_id": "send", "outcome": "pending", "expires_at": expires_at}


@pytest.mark.parametrize("shape,session,expected", [
    # An agent's own question: not one of the run's forms.
    ({"pending_results": {"agent": {"kind": "user_input", "request_id": "agent-question"}}}, False, "timeout"),
    ({"pending_results": {"action": {"kind": "action_credentials", "request_id": "credentials"}}}, False, "timeout"),
    ({"pending_results": {"action": {"kind": "action_credentials", "request_id": "credentials"}}}, True, "timeout"),
    # The run's own form beside an agent's question: the form's end does not free the run.
    ({
        "pending_results": {
            "send": {"kind": "user_input", "request_id": "form"},
            "agent": {"kind": "user_input", "request_id": "agent-question"},
        },
        "step_field_requests": [_form("form", 1893499200)],
    }, False, "timeout"),
    # Waits on nobody, but what it holds can be read only with the person's session.
    ({"pending_results": {"compute": {"kind": "native_tabular_compute"}}}, True, "deadline"),
    # The scheduler's own work: due at once, as before.
    ({"pending_results": {"compute": {"kind": "native_tabular_compute"}}}, False, None),
    ({"pending_results": {"output": {"kind": "orchestration_output", "output_id": "file"}}}, False, None),
    # Only the run's own forms: their end, unchanged from 1.0.268.
    ({
        "pending_results": {"send": {"kind": "user_input", "request_id": "form"}},
        "step_field_requests": [_form("form", 1893499200)],
    }, False, "form"),
    ({
        "pending_results": {"send": {"kind": "user_input", "request_id": "form"}},
        "step_field_requests": [_form("form", 1893499200)],
    }, True, "never"),
])
def test_the_moment_follows_the_typed_wait_and_nothing_else(shape, session, expected):
    forms, clock = _forms_module(), _deadline_module()
    record = _paused(**shape)
    value = forms.scheduler_not_before(record, session)
    deadline = datetime.fromisoformat(record["execution_deadline_at"])
    assert value == {
        None: None,
        "timeout": (deadline + DAY).isoformat(),
        "deadline": deadline.isoformat(),
        "form": datetime.fromtimestamp(1893499200, tz=UTC).isoformat(),
        "never": forms.NO_SCHEDULED_TIME,
    }[expected]
    if expected in {"timeout", "deadline"}:
        assert value == clock.execution_timeout_at(record).isoformat()


def test_the_shape_of_a_run_that_waited_on_an_agents_own_question():
    """Run 25's OWEB-06: an agent step's question, results that need the session, no form of its own.

    The times are the saved run's; nothing else of it is kept. It was saved with no moment, so
    every scheduler pass of its 218 second wait selected it and left it.
    """
    forms, clock = _forms_module(), _deadline_module()
    claimed = datetime(2026, 12, 15, 18, 4, 34, 52589, tzinfo=UTC)
    paused = {
        "id": "run", "status": "waiting", "execution_deadline_at": "2026-12-15T20:00:01.602625+00:00",
        "credential_wait_seconds": 0,
        "credential_wait_started_at": (claimed - timedelta(seconds=218.22052)).isoformat(),
        "pending_results": {"agent_step": {"kind": "user_input", "request_id": "agent-question"}},
        "step_field_requests": [],
    }
    value = forms.scheduler_not_before(paused, True)
    assert value == "2026-12-16T20:00:01.602625+00:00"
    moment = datetime.fromisoformat(value)
    assert clock.execution_deadline(paused, now=moment) <= moment
    assert clock.execution_deadline(paused, now=moment - timedelta(seconds=1)) > moment - timedelta(seconds=1)


# --- a real pause and the real scan -------------------------------------------------------


def _credential_pause(harness, monkeypatch):
    """Pause the harness's run on an action's credentials, through the production executor."""
    state = importlib.import_module("functions_action_credential_state")
    credentials = importlib.import_module("functions_action_credentials")
    adapters = importlib.import_module("functions_orchestration_adapters")
    contracts = importlib.import_module("action_credential_contracts")
    executor = importlib.import_module("functions_orchestration_executor")
    monkeypatch.setattr(state, "_container", CredentialContainer("user_id"))
    _enable_action(harness, monkeypatch, with_chart=False)
    resolver = executor._dependency_adapter
    raw = manifest()
    fingerprint = contracts.credential_fingerprint(raw)
    configure_real_credentials(harness, monkeypatch, raw)

    def action(step, context, **kwargs):
        pending = state.request_for(
            "owner", "conversation-1", credentials.manifest_reference(raw), fingerprint, {"service": "api_key"},
            reason="setup_required", continuation=adapters._credential_step_continuation(step, context),
        )
        return adapters._credential_wait_result(
            contracts.ActionCredentialsRequired(credentials.safe_request(pending, raw)), kwargs.get("emit"),
        )

    monkeypatch.setattr(
        executor, "_dependency_adapter",
        lambda capability_id: action if capability_id == "action_invoke" else resolver(capability_id),
    )
    steps = [
        {"step_id": "read", "capability_id": "action_invoke",
         "arguments": {"action_ref": ACTION["action_ref"], "task": "Read the account"}},
        compose_step("answer", inputs={"read": {"binding": input_binding("read", "prepared"), "allow_partial": False}}),
    ]
    _store(harness, _normalize(harness, {"steps": steps, "final_response": input_binding("answer")}),
           replies=["The account is ready."])
    list(harness.prepare().execute())
    waiting = harness.read()
    assert waiting["status"] == "waiting"
    assert {wait["kind"] for wait in waiting["pending_results"].values()} == {"action_credentials"}
    return waiting


def _clone(harness, source, run_id, *, updated_at, **changes):
    """Another paused run of the same person and chat, saved as the scan reads it."""
    clone = {key: deepcopy(value) for key, value in source.items() if not key.startswith("_")}
    clone.update(id=run_id, run_id=run_id, updated_at=updated_at.isoformat(), **changes)
    clone["plan"]["run_id"] = run_id
    harness.runs.create_item(clone)
    return clone


def _remove(harness, run_id):
    saved = harness.runs.read_item(run_id, "conversation-1")
    harness.runs.delete_item(run_id, "conversation-1", etag=saved["_etag"])


def _selected(harness, now, limit=4):
    scheduler = importlib.import_module("functions_orchestration_scheduler")
    return [row["run_id"] for row in scheduler.enumerate_due_runs(DueQueryContainer(harness.runs), now=now, limit=limit)]


def test_a_real_pause_on_credentials_writes_its_moment_and_is_selected_at_it(harness, monkeypatch):
    waiting = _credential_pause(harness, monkeypatch)
    clock = _deadline_module()
    moment = clock.execution_timeout_at(waiting)
    assert waiting["scheduler_not_before"] == moment.isoformat()
    assert moment >= datetime.fromisoformat(waiting["execution_deadline_at"]) + DAY

    early, _queries, logs = tick(harness, max_outputs=0)
    assert early["counts"]["run_selectors"] == 0 and early["runs"] == []
    assert not [message for message, _ in logs if message == DEFERRED]
    assert harness.read()["recovery_version"] == waiting["recovery_version"]
    # The scan takes it from the moment its deadline is passed, the one thing left to do for it.
    # (Its close at that time is the existing timeout close; the saved deadline is bound into the
    # run's checkpoint, so it cannot be moved back here to run it.)
    assert _selected(harness, moment - timedelta(seconds=1)) == []
    assert _selected(harness, moment + timedelta(seconds=1)) == ["run-1"]


def test_a_run_that_closes_keeps_no_moment_from_its_pause(harness, monkeypatch):
    from test_orchestration_continuation import replace_record

    waiting = _credential_pause(harness, monkeypatch)
    assert waiting["scheduler_not_before"]
    replace_record(harness.runs, "run-1", "conversation-1",
                   cancellation_requested_at=datetime.now(UTC).isoformat())
    result, _queries, _logs = tick(harness, max_outputs=0)
    assert result["errors"] == [], result["errors"]
    closed = harness.read()
    assert closed["status"] == "cancelled"
    # The claim that closed it cleared the moment, so a finished run whose answer still has to
    # be saved is the scheduler's at once.
    assert closed["scheduler_not_before"] is None


def test_a_stopped_run_is_looked_at_whatever_its_moment(harness, monkeypatch):
    waiting = _credential_pause(harness, monkeypatch)
    now = datetime.now(UTC)
    assert _selected(harness, now) == []
    from test_orchestration_continuation import replace_record

    replace_record(harness.runs, "run-1", "conversation-1", cancellation_requested_at=now.isoformat())
    assert _selected(harness, now) == ["run-1"]
    assert waiting["scheduler_not_before"] > now.isoformat()


def _native_pause_that_needs_the_session(harness, monkeypatch, native):
    """Pause the harness's run on a real calculation whose results need the person's session."""
    harness.settings.update({
        "enable_tabular_generation_plan": False,
        "enable_tabular_completion_driven_checkpointing": False,
        "tabular_generated_output_inline_max_rows": 1,
    })
    # The one fact doubled: the fixture's results name no external source.
    monkeypatch.setattr(
        harness.execution.HarnessExecution, "_continuation_requires_session", lambda self, *args: True,
    )
    harness.create(
        [harness.helpers.native_step()],
        seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
    )
    list(harness.prepare().execute())
    waiting = harness.read()
    assert waiting["status"] == "waiting" and waiting["continuation_requires_session"] is True
    assert waiting["scheduler_not_before"] == waiting["execution_deadline_at"]
    return waiting


def _signed_in_claim(harness):
    """The claim the signed-in request makes, which goes through claim_waiting_continuation."""
    owned = harness.continuation.claim_run_continuation(
        "run-1", "owner", "conversation-1",
        authorize=lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1"),
        message_container=harness.messages,
    )
    assert owned is not None
    record, lease = owned
    assert record["continuation_submission"]["waiting_step_ids"] == ["compute"]
    return record, lease


def test_a_run_whose_signed_in_worker_is_lost_is_selected_when_its_lease_ends(harness, monkeypatch):
    """The claim takes the run out of its wait, so the wait's moment must not outlive the claim."""
    from test_orchestration_continuation import replace_record

    with harness.native_io() as native:
        waiting = _native_pause_that_needs_the_session(harness, monkeypatch, native)
        assert _selected(harness, datetime.now(UTC)) == []
        record, _lease = _signed_in_claim(harness)
        assert record["status"] == "running"
        lease_end = datetime.fromisoformat(record["execution_lease"]["expires_at"])
        assert lease_end < datetime.fromisoformat(waiting["execution_deadline_at"])
        # The worker is lost here: nothing writes the run again.
        assert _selected(harness, lease_end - timedelta(seconds=1)) == []
        assert _selected(harness, lease_end + timedelta(seconds=1)) == ["run-1"]

        # The scheduler then claims it, rather than deferring it as it does a waiting one.
        now = datetime.now(UTC)
        replace_record(harness.runs, "run-1", "conversation-1", execution_lease={
            **harness.read()["execution_lease"], "expires_at": (now - timedelta(seconds=1)).isoformat(),
        })
        result, _queries, logs = tick(harness, max_outputs=0)
        assert result["errors"] == [], result["errors"]
        assert result["counts"]["runs_executed"] == 1
        assert not [message for message, _ in logs if message == DEFERRED]
        # The calculation is still pending, so it paused again, with that pause's own moment.
        paused = harness.read()
        assert paused["status"] == "waiting"
        assert paused["scheduler_not_before"] == paused["execution_deadline_at"]


@pytest.mark.parametrize("blocking", [4, 40])
@pytest.mark.parametrize("wait_kind", ["agent_question", "credentials", "session"])
def test_older_runs_waiting_on_their_person_no_longer_hold_a_due_run(harness, monkeypatch, blocking, wait_kind):
    waiting = _credential_pause(harness, monkeypatch)
    forms = _forms_module()
    now = datetime.now(UTC)
    changes = {
        "agent_question": {"pending_results": {"agent": {"kind": "user_input", "request_id": "agent-question"}}},
        "credentials": {},
        "session": {"pending_results": {}, "continuation_requires_session": True},
    }[wait_kind]
    for index in range(blocking):
        blocker = {**deepcopy(waiting), **changes}
        moment = forms.scheduler_not_before(blocker, blocker.get("continuation_requires_session") is True)
        assert moment is not None and moment > now.isoformat()
        _clone(harness, blocker, f"blocked-{index:04d}", updated_at=now - timedelta(hours=2, seconds=-index),
               scheduler_not_before=moment)
    # The due run paused after all of them, on a wait the scheduler checks itself.
    _remove(harness, "run-1")
    _clone(harness, waiting, "due-run", updated_at=now - timedelta(minutes=1), scheduler_not_before=None,
           pending_results={"compute": {"kind": "native_tabular_compute"}})
    assert _selected(harness, now) == ["due-run"]


def test_before_the_fix_the_same_runs_fill_every_pass_and_are_left_unwritten(harness, monkeypatch):
    """The saved state before this change: no moment, so each pass selects them and only defers."""
    waiting = _credential_pause(harness, monkeypatch)
    now = datetime.now(UTC)
    _remove(harness, "run-1")
    blockers = [
        _clone(harness, waiting, f"blocked-{index}", updated_at=now - timedelta(hours=2, seconds=-index),
               scheduler_not_before=None)
        for index in range(4)
    ]
    _clone(harness, waiting, "due-run", updated_at=now - timedelta(minutes=1), scheduler_not_before=None,
           pending_results={"compute": {"kind": "native_tabular_compute"}})
    for _pass in range(3):
        result, _queries, logs = tick(harness, max_outputs=0)
        assert [row["run_id"] for row in result["runs"]] == [blocker["id"] for blocker in blockers], result["errors"]
        assert {(row["action"], row["state"]) for row in result["runs"]} == {("deferred", "owned_or_not_due")}
        assert "due-run" not in [row["run_id"] for row in result["runs"]]
        # Each selection it could not move is now a record, always sent.
        records = [kwargs for message, kwargs in logs if message == DEFERRED]
        assert [entry["extra"]["deferral_state"] for entry in records] == ["owned_or_not_due"] * 4
        for blocker in blockers:
            saved = harness.runs.read_item(blocker["id"], "conversation-1")
            assert saved["updated_at"] == blocker["updated_at"]
    appinsights = importlib.import_module("functions_appinsights")
    assert appinsights.is_harness_detail_record(DEFERRED, logging.INFO) is False
