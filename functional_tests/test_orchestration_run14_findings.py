#!/usr/bin/env python3
# test_orchestration_run14_findings.py
"""
Functional test for the findings of the tenth orchestration test run.
Version: 0.261.554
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
    assert calls["reads"] <= 60, calls["reads"]

