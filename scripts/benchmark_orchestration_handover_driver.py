# benchmark_orchestration_handover_driver.py
"""The scenarios ``benchmark_orchestration_handover.py`` runs in one version of the repository.

Run by that script with pytest, inside the functional tests of the version measured (base ref
or working tree), so the shipped route, recovery, executor and stores of that version run
against the tests' in-memory containers. Each container call is counted, its returned bytes
are measured, and it waits ``BENCH_ROUND_TRIP_MS`` as a Cosmos call over the network would.
From 1.0.166 a result item call also names the record it touched, and each Blob call is
counted (``blobs.<operation>``) and waits the same round trip.
Not a test: it records what it measured in ``BENCH_OUT`` (JSON).
"""

import json
import os
import sys
import threading
import time
from types import SimpleNamespace

TESTS = os.environ["BENCH_TESTS"]
sys.path.insert(0, TESTS)

from test_orchestration_harness_routes import modules, real_http_harness  # noqa: E402,F401 (fixtures)
from test_orchestration_server_continuation import _answer_report, _wait_for_attempts  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

ROUND_TRIP_SECONDS = float(os.environ.get("BENCH_ROUND_TRIP_MS", "6")) / 1000
OUT = os.environ["BENCH_OUT"]
GATHERS = int(os.environ.get("BENCH_GATHERS", "0"))
RESULT_BYTES = int(os.environ.get("BENCH_RESULT_BYTES", "30000"))
PHASES = ("prepare", "admission", "attempt", "context_build")
OPERATIONS = ("read_item", "query_items", "upsert_item", "replace_item", "create_item", "patch_item", "execute_item_batch")
_LOCAL = threading.local()


class _Stop(Exception):
    """Ends the planner's decision at its first model call: what came before is its context."""


def _size(value):
    if not isinstance(value, (dict, list)):
        return 0
    try:
        return len(json.dumps(value, default=str))
    except (TypeError, ValueError):
        # A value JSON cannot encode is not measured; its call is still counted.
        return 0


def _result_record(name, args, kwargs, result):
    """Which stored record of a retained result a result item call touched (from 1.0.166).

    The analysis guard is the result's lifecycle (``lifecycle``); a commit row and a receipt
    are its ``final`` controls, told apart by their key; a manifest and its chunks are the
    stored sections. A query or a write is named by its operation.
    """
    if not name.startswith("results.") or not name.endswith("read_item"):
        return None
    item = kwargs.get("item", args[0] if args else "")
    item = item if isinstance(item, str) else ""
    if item.startswith("analysis-work:"):
        kind = item.split(":")[3] if item.count(":") >= 4 else "control"
        if kind == "lifecycle":
            return "guard"
        if kind == "final":
            key = result.get("key") if isinstance(result, dict) else None
            if isinstance(key, str) and key.startswith("orchestration-result-receipt"):
                return "receipt"
            return "commit row" if isinstance(key, str) else "final (missing)"
        return f"control ({kind})"
    if item.endswith(":manifest"):
        return "manifest"
    if ":chunk:" in item:
        return "chunk"
    return "other"


def _record_calls(harness, monkeypatch, calls, recording):
    """Count each Cosmos call the application makes, once, including those that raise.

    The in-memory containers call one another (a replace reads its item first): only the
    outermost call is a request, so a call made inside another is neither counted nor delayed.
    A call that raises (a missing item, a failed condition) is a request too: it is counted
    with no bytes and its exception is raised unchanged.
    """
    containers = (
        ("runs", harness.runs), ("conversations", harness.conversations), ("messages", harness.messages),
        ("steps", harness.steps), ("results", harness.results.container),
    )
    for name, container in containers:
        for operation in OPERATIONS:
            if not hasattr(container, operation):
                continue
            original = getattr(container, operation)

            def counted(*args, __original=original, __name=f"{name}.{operation}", **kwargs):
                if not recording["on"] or getattr(_LOCAL, "depth", 0):
                    return __original(*args, **kwargs)
                time.sleep(ROUND_TRIP_SECONDS)
                call = {"call": __name, "phase": getattr(_LOCAL, "phase", None) or recording["phase"], "bytes": 0}
                _LOCAL.depth = 1
                try:
                    result = __original(*args, **kwargs)
                    if __name.endswith("query_items"):
                        result = list(result)
                except Exception:
                    call["failed"] = True
                    # A read of a missing item (a receipt not yet committed) is named by its
                    # record as well (from 1.0.166).
                    call["record"] = _result_record(__name, args, kwargs, None)
                    calls.append(call)
                    raise
                finally:
                    _LOCAL.depth = 0
                call["bytes"] = sum(_size(item) for item in result) if isinstance(result, list) else _size(result)
                call["record"] = _result_record(__name, args, kwargs, result)
                calls.append(call)
                return result
            monkeypatch.setattr(container, operation, counted)
    _record_blob_calls(harness, monkeypatch, calls, recording)


class _CountedBlob:
    """One blob client whose calls are counted as ``blobs.<operation>`` (from 1.0.166)."""

    def __init__(self, blob, calls, recording):
        self._blob, self._calls, self._recording = blob, calls, recording

    def __getattr__(self, name):
        value = getattr(self._blob, name)
        if not callable(value) or name.startswith("_"):
            return value

        def counted(*args, **kwargs):
            if not self._recording["on"]:
                return value(*args, **kwargs)
            time.sleep(ROUND_TRIP_SECONDS)
            self._calls.append({
                "call": f"blobs.{name}", "phase": getattr(_LOCAL, "phase", None) or self._recording["phase"],
                "bytes": 0,
            })
            return value(*args, **kwargs)
        return counted


def _record_blob_calls(harness, monkeypatch, calls, recording):
    """Retained results' bytes are in Blob storage, as in a deployment: each call to a blob is
    counted and waits the same round trip. Not part of the Cosmos totals."""
    get_blob_client = harness.blobs.get_blob_client

    def counted_client(*args, **kwargs):
        return _CountedBlob(get_blob_client(*args, **kwargs), calls, recording)
    monkeypatch.setattr(harness.blobs, "get_blob_client", counted_client)


def _phase(name, function):
    def timed(*args, **kwargs):
        previous = getattr(_LOCAL, "phase", None)
        _LOCAL.phase = name
        started = time.perf_counter()
        timed.starts.append(started)
        try:
            return function(*args, **kwargs)
        finally:
            _LOCAL.phase = previous
            timed.seconds.append(time.perf_counter() - started)
    timed.seconds, timed.starts = [], []
    return timed


def _replies():
    return [
        "Evaluation", _answer_report("unsupported"), "Evaluation first", _answer_report("unsupported"),
        "Evaluation final", _answer_report("unsupported"),
        _answer_report("unsupported"), "Evaluation third", _answer_report("unsupported"),
        "Evaluation fourth", _answer_report("unsupported"),
        _answer_report("satisfied"),
    ]


def _turn(harness):
    """The turn each scenario runs: N gather steps and the answer step that reads them.

    With no gather step (``hand_over_0``), the answer's check finds a requirement unmet in
    both checks of the first attempt, so the attempt holds its answer, and the server follows
    it with the next attempt, which delivers the held answer from its saved check: run 21's
    hand-over. With gather steps (``hand_over_N``), the first attempt completes them and its
    answer step's model call fails; the server follows it with the next attempt, which reuses
    every gather step and answers again: the hand-over of every attempt that follows a failed
    one with retained steps, as after the planner decides to gather again (1.0.145). Gather
    steps are compose steps standing in for the cases' searches and analyses, each returning
    ``RESULT_BYTES`` of text.
    """
    gathers = [f"gather_{index + 1}" for index in range(GATHERS)]
    text = "Retained evidence line for the review. " * max(1, RESULT_BYTES // 40)
    steps = [compose_step(step_id) for step_id in gathers] + [compose_step("prepare", inputs={
        step_id: {"binding": input_binding(step_id), "allow_partial": False} for step_id in gathers
    })]
    if gathers:
        harness.settings.update(enable_chat_orchestration_completeness_check=False)
        replies = [f"# {step_id}\n\n{text}" for step_id in gathers] + [
            AssertionError("The answering model could not complete the reply."), "The complete answer.",
        ]
    else:
        replies = _replies()
    return harness.create(steps=steps, replies=replies, final_response=input_binding("prepare"))


def _scenario():
    return f"hand_over_{GATHERS}"


def test_handover(real_http_harness, monkeypatch):
    runtime, harness = real_http_harness, real_http_harness.harness
    route = sys.modules["route_backend_orchestration"]
    execution = sys.modules["functions_orchestration_execution"]
    harness.settings.update(
        enable_chat_orchestration_completeness_check=True,
        enable_chat_orchestration_reactive_loop=True,
        chat_orchestration_max_recovery_rounds=1,
    )
    record = _turn(harness)
    calls, recording = [], {"on": False, "phase": None}
    _record_calls(harness, monkeypatch, calls, recording)
    continue_failed_run = route._continue_failed_run
    admission = []

    def continued_run(run_id, conversation_id, user_id, run_plan):
        admitted = _phase("admission", run_plan)
        admission.append(admitted)
        return continue_failed_run(run_id, conversation_id, user_id, admitted)

    continued = _phase("prepare", continued_run)
    attempts = []
    run_attempt = execution.execute_plan
    second_attempt = _phase("attempt", run_attempt)

    def attempt(*args, **kwargs):
        attempts.append(1)
        if len(attempts) < 2:
            return run_attempt(*args, **kwargs)
        return second_attempt(*args, **kwargs)

    def follow(*args, **kwargs):
        recording["on"], recording["phase"] = True, "prepare"
        try:
            return continued(*args, **kwargs)
        finally:
            recording["on"] = False

    monkeypatch.setattr(route, "_continue_failed_run", follow)
    monkeypatch.setattr(execution, "execute_plan", attempt)
    started = time.perf_counter()
    runtime.client.post("/api/v2/orchestration/run", json={
        "run_id": record["id"], "conversation_id": "conversation-1",
    }, buffered=True)
    first, second = _wait_for_attempts(harness, 2, seconds=900)
    outcome = {
        "scenario": _scenario(), "round_trip_ms": ROUND_TRIP_SECONDS * 1000,
        "second_status": second["status"],
        "reused": sum(1 for row in second.get("execution_steps") or () if row.get("reused")),
        "seconds": {
            # From the failed attempt's release check to the next attempt's admission, from
            # its admission to its start, and the attempt itself.
            "prepare": admission[0].starts[0] - continued.starts[0],
            "admission": second_attempt.starts[0] - admission[0].starts[0],
            "attempt": sum(second_attempt.seconds),
        },
        "calls": calls, "elapsed": time.perf_counter() - started,
    }
    with open(OUT, "w", encoding="utf-8") as handle:
        json.dump(outcome, handle)
    assert second["status"] == "completed", second.get("failure")


def test_context_build(real_http_harness, monkeypatch):
    """The planner's decision about a gap the held answer states, up to its first model call."""
    runtime, harness = real_http_harness, real_http_harness.harness
    route = sys.modules["route_backend_orchestration"]
    harness.settings.update(
        enable_chat_orchestration_completeness_check=True,
        enable_chat_orchestration_reactive_loop=True,
        chat_orchestration_max_recovery_rounds=1,
    )
    record = _turn(harness)
    runtime.client.post("/api/v2/orchestration/run", json={
        "run_id": record["id"], "conversation_id": "conversation-1",
    }, buffered=True)
    first, second = _wait_for_attempts(harness, 2, seconds=900)
    calls, recording = [], {"on": False, "phase": "context_build"}
    _record_calls(harness, monkeypatch, calls, recording)
    marks = {}

    def stop(*args, **kwargs):
        marks.setdefault("model", time.perf_counter())
        recording["on"] = False
        raise _Stop()

    planner = sys.modules["functions_orchestration_planner"]
    monkeypatch.setattr(planner, "_call_planner", stop)
    logged = {}
    log_event = route.log_event

    def record_log(message, *args, extra=None, **kwargs):
        if isinstance(extra, dict) and extra.get("stage") == "gap_loop":
            # The build's parts, as the decision logs them from 1.0.165 (absent before).
            logged.update({key: value for key, value in extra.items() if key.startswith("build_")})
        return log_event(message, *args, extra=extra, **kwargs)
    monkeypatch.setattr(route, "log_event", record_log)
    context = SimpleNamespace(turn_id=first.get("turn_id"), attempt_index=1)
    facts = {
        "step_id": "prepare", "gaps": [{"requirement": "details", "gap": "Not in what was gathered."}],
        "gathered": {}, "round": 1,
    }
    with runtime.app.test_request_context("/"):
        from flask import session
        session["user"] = {"oid": "owner", "roles": ["Admin"]}
        recording["on"] = True
        started = time.perf_counter()
        decision = route._decide_gap(first["id"], "conversation-1", "owner", dict(harness.settings), context, facts)
        recording["on"] = False
    outcome = {
        "scenario": f"context_build_{GATHERS}", "round_trip_ms": ROUND_TRIP_SECONDS * 1000,
        "reached_planner": "model" in marks, "decision": decision.get("outcome"),
        "seconds": {"context_build": marks.get("model", time.perf_counter()) - started},
        "calls": calls, "build_phases_ms": logged,
    }
    with open(OUT, "w", encoding="utf-8") as handle:
        json.dump(outcome, handle)
    assert "model" in marks
