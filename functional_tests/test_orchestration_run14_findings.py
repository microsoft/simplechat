#!/usr/bin/env python3
# test_orchestration_run14_findings.py
"""
Functional test for the findings of the tenth orchestration test run.
Version: 1.0.381
Implemented in: 0.261.554

This test ensures that a file render reads its run and conversation a bounded number of
times, and that the other findings of the run (build 0.261.553) stay fixed.
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app"))

from functions_orchestration_results import OrchestrationResultAccess  # noqa: E402
from test_orchestration_output_lifecycle import lifecycle, production_modules  # noqa: E402,F401


def _count_authority(monkeypatch, access):
    """Count the real reads of the conversation and run, and who asked for a check."""
    import traceback
    calls = {"reads": 0, "checks": 0, "callers": {}}
    for name in ("read_conversation", "read_run"):
        original = getattr(access, name)

        def counted(*args, _original=original, **kwargs):
            calls["reads"] += 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(access, name, counted)
    producer = OrchestrationResultAccess.authorize_producer

    def counted_producer(self, *args, **kwargs):
        calls["checks"] += 1
        frames = [f"{frame.name}:{frame.lineno}" for frame in traceback.extract_stack()[-9:-1]
                  if "orchestration" in frame.filename]
        key = " < ".join(reversed(frames[-4:]))
        calls["callers"][key] = calls["callers"].get(key, 0) + 1
        return producer(self, *args, **kwargs)

    monkeypatch.setattr(OrchestrationResultAccess, "authorize_producer", counted_producer)
    return calls


def test_one_file_render_reads_its_authority_a_bounded_number_of_times(lifecycle, monkeypatch):
    print("Testing how often one file render reads its run and conversation...")
    output = lifecycle.prepare("csv")
    calls = _count_authority(monkeypatch, lifecycle.service.results.access)
    completed = lifecycle.run(output)
    assert completed["state"] == "completed", completed
    print(f"checks: {calls['checks']}, reads of the run and conversation: {calls['reads']}")
    for key, count in sorted(calls["callers"].items(), key=lambda item: -item[1]):
        print(count, key)
    # 128 before 0.261.554: each check read both documents twice, and each check was made twice.
    assert calls["reads"] <= 45, calls["reads"]



def test_a_file_whose_record_was_written_meanwhile_is_read_again_not_failed():
    print("Testing a write conflict on a file's record...")
    import functions_orchestration_rendering as rendering
    from functions_orchestration_output_store import OUTPUT_FAILURE_MESSAGES, OutputConflictError

    # Another writer or another worker: the file waits and is tried again.
    for reason in (None, "file_claim_expired", "file_claim_replaced"):
        assert rendering.output_failure(OutputConflictError(reason)) == ("output_render_interrupted", True)
    # The run lost its own claim: nothing is retried under it.
    for reason in ("run_claim_expired", "run_claim_replaced"):
        code, retryable = rendering.output_failure(OutputConflictError(reason))
        assert retryable is False and code != "output_render_interrupted", (reason, code)
    # A worker that stopped is reported as that, not as a network fault.
    assert rendering.output_failure(rendering.RenderInterruptedError()) == ("output_render_interrupted", True)
    assert isinstance(rendering.RenderInterruptedError(), TimeoutError)
    assert "output_render_interrupted" in OUTPUT_FAILURE_MESSAGES
    assert rendering.output_failure(TimeoutError("network")) == ("output_transport_unavailable", True)

    with open(rendering.__file__, encoding="utf-8") as source_file:
        source = source_file.read()
    body = source[source.index("def execute_render_file("):]
    assert "for conflict_try in range(1, OUTPUT_CONFLICT_TRIES + 1):" in body
    assert "exc.reason in _RUN_CLAIM_LOST or conflict_try == OUTPUT_CONFLICT_TRIES" in body


def test_the_scheduler_leaves_files_that_need_the_session_to_their_run():
    print("Testing the scheduler does not render a file whose results need the sign-in...")
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app")
    with open(os.path.join(root, "functions_orchestration_scheduler.py"), encoding="utf-8") as source_file:
        scheduler = source_file.read()
    outputs = scheduler[scheduler.index("            if not active:"):scheduler.index('owned = self.claim(selector, "outputs")')]
    # What the tick holds is compared with what the run needs (from 1.0.381).
    assert 'if not self.may_continue(current_run):' in outputs
    assert 'self.deferred(selector, "session_required")' in outputs
    # A paused run with only files left is deferred like one with steps left.
    assert 'record["status"] == "waiting" and terminal is None' in scheduler
    assert 'record["status"] == "waiting" and execution_work and terminal is None' not in scheduler
    with open(os.path.join(root, "functions_orchestration_rendering.py"), encoding="utf-8") as source_file:
        rendering = source_file.read()
    resume = rendering[rendering.index("def resume_render_file("):rendering.index("def execute_render_file(")]
    assert "service.results.lineage_names_external_source([reader.reference])" in resume
    assert "service.render_attempt(output_id, stop=cancel_requested, observe=observe_render)" in resume
