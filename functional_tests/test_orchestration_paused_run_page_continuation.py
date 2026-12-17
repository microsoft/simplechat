#!/usr/bin/env python3
# test_orchestration_paused_run_page_continuation.py
"""
Functional test for the signed-in continue route of a paused run.
Version: 1.0.19
Implemented in: 1.0.19

This test ensures that a run paused on work that needs the person's session, whose continuing
worker was lost, is continued by its own page through the signed-in continue route (item 28 of
ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md). The run read says when a run is due for that (paused
for the session, no live lease, nothing written for longer than its request would pause). The
route checks the session and the run's owner, refuses a run that is not due or that is held or
taken by another continuation, claims the run with the claim every continuation makes, and
prepares it with the session as it is at that moment, on this request's worker, which then
follows the run as its first request did. It also checks what the route logs, as codes, counts
and hashes, and that each field reaches telemetry as its value. The scheduler still never
continues such a run (item 83), as test_orchestration_harness_routes.py checks.
"""

import importlib
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from werkzeug.wrappers import Response

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import (  # noqa: E402,F401 (fixtures)
    APP, _paused_run, login, modules, runtime,
)

CONTINUE = "/api/v2/orchestration/runs/paused-run/continue"


def _ago(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _quiet_run(**changes):
    """A run paused for the session that nothing has written for 90 seconds."""
    return _paused_run(**{
        "updated_at": _ago(90), "conversation_id": "conversation", "attempt_index": 2,
        "plan": {"planner_contract_version": 2, "steps": [{"step_id": "compute", "capability_id": "tabular_analyze"}]},
        **changes,
    })


class _Lease:
    def __init__(self, events):
        self.events = events

    def close(self, release=False):
        self.events.append(("lease_closed", release))


@pytest.fixture
def page(runtime, monkeypatch):
    """The continue route with the run's reads, claim, preparation and stream doubled."""
    route = runtime.modules.route
    continuation = importlib.import_module("functions_orchestration_continuation")
    execution_module = importlib.import_module("functions_orchestration_execution")
    state = SimpleNamespace(
        reads=[_quiet_run()], claims=[], events=[], logs=[], streamed=[], authorized=[],
        claim_results=None, prepare_error=None,
    )

    def read(run_id, user_id, *, conversation_id, strict):
        assert (run_id, user_id, conversation_id, strict) == ("paused-run", "owner", "conversation", True)
        return state.reads.pop(0) if len(state.reads) > 1 else state.reads[0]

    def authorize(conversation_id, user_id):
        state.authorized.append((conversation_id, user_id))
        if user_id != "owner":
            raise PermissionError("not the owner")
        return {"id": conversation_id}

    def claim(run_id, user_id, conversation_id, *, authorize, message_container, **options):
        # The claim every continuation makes, for this run and this session only.
        assert (run_id, user_id, conversation_id, options) == ("paused-run", "owner", "conversation", {})
        assert authorize() == {"id": "conversation"} and message_container is not None
        state.claims.append(run_id)
        if state.claim_results is not None:
            return state.claim_results.pop(0)
        return {**_quiet_run(), "status": "running"}, _Lease(state.events)

    class Execution:
        context = SimpleNamespace()

    def prepare(record, **options):
        state.events.append(("prepared", record["conversation_context"], options))
        if state.prepare_error is not None:
            raise state.prepare_error
        return Execution()

    def stream(execution, **options):
        state.streamed.append((execution, options))
        return Response("data: {}\n\n", status=200, mimetype="text/event-stream")

    monkeypatch.setattr(route, "get_orchestration_run", read)
    monkeypatch.setattr(route, "_authorize_context_conversation", authorize)
    monkeypatch.setattr(route, "_conversation_context_for_run", lambda *args: {"messages": ["now"]})
    monkeypatch.setattr(route, "_request_identity", lambda user_id: {"user_roles": ["User"], "user_id": user_id})
    monkeypatch.setattr(route, "capture_execution_identity", lambda *args: ("identity-now", *args))
    monkeypatch.setattr(route, "_stream_execution", stream)
    monkeypatch.setattr(route, "log_event", lambda message, **kwargs: state.logs.append((message, kwargs)))
    monkeypatch.setattr(continuation, "claim_run_continuation", claim)
    monkeypatch.setattr(execution_module, "prepare_harness_execution", prepare)
    state.route = route
    state.continuation = continuation
    return state


def _post(runtime, body=None):
    return runtime.client.post(CONTINUE, json={"conversation_id": "conversation"} if body is None else body)


@pytest.mark.parametrize("changes,due", [
    ({}, True),
    ({"updated_at": _ago(30)}, False),
    ({"updated_at": "2026-12-05T10:00:00"}, False),
    ({"updated_at": None}, False),
    ({"status": "failed"}, False),
    ({"continuation_requires_session": False}, False),
    ({"execution_lease": {"token": "live", "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()}}, False),
    ({"execution_lease": {"token": "lost", "expires_at": _ago(70)}}, True),
    ({"execution_lease": {"token": "unreadable", "expires_at": "not a time"}}, False),
    ({"execution_lease": None}, True),
])
def test_a_paused_run_is_due_for_its_page_only_when_nothing_advances_it(runtime, changes, due):
    print("Testing when a paused run is due for its page...")
    route = runtime.modules.route
    assert route._PAGE_CONTINUATION_QUIET_SECONDS == 2 * route._SESSION_CONTINUATION_MAX_PAUSE_SECONDS == 60
    assert route._page_continuation_due(_quiet_run(**changes)) is due
    print("Test passed!")


@pytest.mark.parametrize("left,outcome,due", [
    (3600, "pending", False), (-5, "pending", True), (3600, "expired", True),
])
def test_a_form_that_is_over_is_completed_by_its_page_and_never_times_out(runtime, left, outcome, due):
    """A form the server wrote before a step (from 1.0.268), past the run's own time limit."""
    expires_at = datetime.now(timezone.utc).timestamp() + left
    wait = {"kind": "user_input", "request_id": "input_1"}
    run = _quiet_run(
        execution_deadline_at=_ago(3600), credential_wait_started_at=_ago(3700),
        execution_steps=[{"step_id": "mail", "status": "waiting", "wait": wait}], pending_results={"mail": wait},
    )
    run["step_field_requests"] = [{
        "request_id": "input_1", "run_id": run.get("id"), "step_id": "mail", "outcome": outcome, "points": [],
        "asked_at": expires_at - 86400, "expires_at": expires_at,
    }]
    assert runtime.modules.route._page_continuation_due(run) is due


def test_the_page_continues_its_own_paused_run_with_the_session_as_it_is_now(runtime, page):
    print("Testing the page's continuation of its paused run...")
    login(runtime)
    response = _post(runtime)
    assert response.status_code == 200 and response.mimetype == "text/event-stream"
    assert page.claims == ["paused-run"]
    ((_prepared, snapshot, options),) = page.events
    # The session and conversation as they are at this moment, not as they were saved.
    assert snapshot == {"messages": ["now"]}
    assert options["identity_context"] == {"user_roles": ["User"], "user_id": "owner"}
    assert options["execution_identity"] == ("identity-now", "owner", "conversation")
    assert options["checkpoint_factory"] is page.continuation.ContinuationCheckpoints
    assert isinstance(options["lease"], _Lease)
    ((execution, streamed),) = page.streamed
    assert streamed["run_id"] == "paused-run" and streamed["conversation_id"] == "conversation"
    assert callable(streamed["after"]) and execution.context.failure_followed is False
    ((message, kwargs),) = page.logs
    assert message == "[ORCHESTRATION_RUNS] A paused run is continued by its page."
    extra = kwargs["extra"]
    assert extra["stage"] == "session_continuation" and extra["continued_by"] == "page"
    assert 89 <= extra["quiet_seconds"] <= 120 and extra["expired_lease"] is False
    assert extra["deadline_remaining_seconds"] > 0 and extra["attempt_index"] == 2
    for private in ("paused-run", "conversation", "owner"):
        assert private not in str({key: value for key, value in extra.items() if not key.endswith("_hash")})
    telemetry = importlib.import_module("functions_appinsights")
    properties = telemetry._build_logger_extra(message, extra)
    for key in ("stage", "continued_by", "quiet_seconds", "expired_lease", "deadline_remaining_seconds", "attempt_index"):
        assert properties.get(f"sc_{key}") == extra[key], key
    print("Test passed!")


def test_the_page_worker_follows_the_run_as_its_first_request_did(runtime, page, monkeypatch):
    print("Testing what the page's worker does after the continuation...")
    login(runtime)
    runtime.settings["enable_chat_orchestration_reactive_loop"] = True
    followed = []
    monkeypatch.setattr(page.route, "_continue_waiting_run", lambda *args: followed.append(("paused", args)))
    monkeypatch.setattr(
        page.route, "_continue_failed_run", lambda *args: followed.append(("failed", args[:3])) or True,
    )
    assert _post(runtime).status_code == 200
    ((execution, streamed),) = page.streamed
    assert execution.context.failure_followed is True
    streamed["after"]()
    # Paused again: continued from here. Failed: its next attempt is followed.
    assert followed == [
        ("paused", ("paused-run", "conversation", "owner")),
        ("failed", ("paused-run", "conversation", "owner")),
    ]
    print("Test passed!")


def test_the_route_checks_the_session_the_owner_and_the_request(runtime, page):
    print("Testing the route's checks...")
    assert _post(runtime).status_code == 401
    login(runtime, roles=())
    assert _post(runtime).status_code == 403
    login(runtime, user_id="someone-else")
    assert _post(runtime).status_code == 404
    login(runtime)
    for body in ({}, {"conversation_id": ""}, {"conversation_id": "conversation", "user_id": "forged"}, []):
        response = _post(runtime, body)
        assert response.status_code == 400 and response.get_json()["code"] == "invalid_request"
    page.reads[:] = [None]
    assert _post(runtime).status_code == 404
    runtime.settings["enable_chat_orchestration"] = False
    page.reads[:] = [_quiet_run()]
    assert _post(runtime).status_code == 403
    assert page.claims == [] and page.events == []
    print("Test passed!")


def test_a_run_that_is_not_due_held_or_taken_is_never_continued_twice(runtime, page):
    print("Testing the refusals of the continue route...")
    login(runtime)
    live = {"token": "live", "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()}
    for changes in ({"updated_at": _ago(10)}, {"status": "running", "execution_lease": live}, {"status": "completed"}):
        page.reads[:] = [_quiet_run(**changes)]
        response = _post(runtime)
        assert response.status_code == 409 and response.get_json()["code"] == "continuation_not_due"
    assert page.claims == []
    # Taken by another continuation between the read and the claim: asked again only while due.
    page.reads[:] = [_quiet_run(), _quiet_run(), _quiet_run(status="running", execution_lease=live)]
    page.claim_results = [None, None, None]
    response = _post(runtime)
    assert response.status_code == 409 and response.get_json()["code"] == "continuation_claimed"
    assert page.claims == ["paused-run", "paused-run"]
    # Still due after each refused claim: at most three claims, then refused.
    page.claims.clear()
    page.reads[:] = [_quiet_run()]
    page.claim_results = [None, None, None]
    assert _post(runtime).get_json()["code"] == "continuation_claimed"
    assert page.claims == ["paused-run"] * 3
    assert page.events == [] and page.streamed == []
    codes = [kwargs["extra"]["validation_code"] for _message, kwargs in page.logs]
    assert codes == ["continuation_not_due"] * 3 + ["continuation_claimed"] * 2
    assert all(kwargs["level"] == logging.WARNING for _message, kwargs in page.logs)
    print("Test passed!")


def test_a_preparation_that_fails_releases_the_claim_and_says_so(runtime, page):
    print("Testing a continuation that could not be prepared...")
    login(runtime)
    page.prepare_error = RuntimeError("PRIVATE failure text")
    response = _post(runtime)
    assert response.status_code == 503 and response.get_json()["code"] == "recovery_unavailable"
    assert ("lease_closed", True) in page.events
    assert "PRIVATE" not in response.get_data(as_text=True)
    execution_module = importlib.import_module("functions_orchestration_execution")
    page.events.clear()
    page.prepare_error = execution_module.HarnessExecutionError("context_unavailable")
    response = _post(runtime)
    assert response.status_code == 503 and response.get_json()["code"] == "context_unavailable"
    # Preparation saved its own outcome and released its claim: nothing more is released here.
    assert ("lease_closed", True) not in page.events
    assert page.streamed == []
    print("Test passed!")


def test_the_run_read_says_when_the_page_continues_it_and_the_route_is_documented():
    print("Testing the run read and the route's declaration...")
    source = (APP / "route_backend_orchestration.py").read_text(encoding="utf-8")
    detail = source[source.index("if _page_continuation_due(record):"):]
    assert detail.index("public['session_continuation'] = {'due': True, 'since': record.get('updated_at')}") < 400
    route = source[source.index('@bp.route("/api/v2/orchestration/runs/<run_id>/continue", methods=["POST"])'):]
    decorators = route[:route.index("def orchestration_continue_paused_run(")]
    assert decorators.index("@swagger_route(security=get_auth_security())") < decorators.index("@login_required")
    assert decorators.index("@login_required") < decorators.index("@user_required")
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
