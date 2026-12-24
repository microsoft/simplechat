#!/usr/bin/env python3
# test_orchestration_continuation_offer_paths.py
"""
Functional test for the record of each offer of a next attempt.
Version: 1.0.413
Implemented in: 1.0.19

This test ensures that each record of what the server decided about a failed attempt says
which path wrote it (the end of the attempt's stream, a read of the run or a retry request),
with the failed attempt's number and how long after it ended (item 23 of
ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md). The end of the stream, where the cause is plain,
records its decision once. A read of the run records it only until that decision is saved on
the run, and once per run and answer on a worker. Each new field reaches telemetry as its value,
and so does the offer's recovery reason, which reached it only as a length before.
"""

import importlib.util
import os
import sys
from datetime import datetime, timedelta, timezone
from types import ModuleType
from unittest.mock import Mock

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_automatic_continuation import (  # noqa: E402
    REACTIVE, _progress, _read, _record, _recovery,
)
from test_orchestration_dependency_runtime import runtime  # noqa: E402,F401 (fixture)
from test_support.orchestration_attempt_modules import attempt_source
from test_support.app_stubs import APP_ROOT  # noqa: E402


def _real_telemetry(monkeypatch):
    """The application's own telemetry module, read from its file: the runtime fixture stubs it."""
    monitor = ModuleType('azure.monitor.opentelemetry')
    monitor.configure_azure_monitor = Mock()
    monkeypatch.setitem(sys.modules, 'azure.monitor.opentelemetry', monitor)
    spec = importlib.util.spec_from_file_location(
        'offer_paths_functions_appinsights', os.path.join(str(APP_ROOT), 'functions_appinsights.py'),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _logged(progress, monkeypatch):
    logs = []
    monkeypatch.setattr(progress, 'log_event', lambda message, **kwargs: logs.append(kwargs.get('extra') or {}))
    monkeypatch.setattr(progress, '_OFFERS_LOGGED', set())
    return logs


def test_a_read_records_the_offer_only_until_the_decision_is_saved(runtime, monkeypatch):
    print("Testing the offers recorded by reads of a run...")
    progress = _progress(runtime)
    logs = _logged(progress, monkeypatch)
    ended = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
    record, recovery = _record(completed_at=ended, attempt_index=2), _recovery()
    decision, reason = progress.automatic_continuation(record, recovery, REACTIVE)
    for _read_again in range(3):
        progress.log_continuation_offer(decision, reason, record, recovery)
    assert len(logs) == 1
    assert logs[0]['offer_path'] == progress.OFFER_PATH_RUN_READ == 'run_read'
    assert logs[0]['failed_attempt'] == 2
    assert 89 <= logs[0]['failed_attempt_age_seconds'] <= 120
    # Once the end of the attempt's stream saved its decision, a read records nothing.
    for saved in ({'latest_attempt_run_id': 'run-2'}, {'server_continuation_ended_at': ended}):
        decided = {**_record('run-7'), **saved}
        assert progress.continuation_decided(decided) is True
        progress.log_continuation_offer(decision, reason, decided, recovery)
    assert len(logs) == 1
    assert progress.continuation_decided(_record('run-8')) is False
    print("Test passed!")


def test_the_end_of_the_stream_records_its_decision_where_the_cause_is_plain(runtime, monkeypatch):
    print("Testing the offers recorded at the end of an attempt's stream...")
    progress = _progress(runtime)
    logs = _logged(progress, monkeypatch)
    record = _record(server_continuation_ended_at=datetime.now(timezone.utc).isoformat())
    # The stream end is the one place that decides, so it is recorded whatever a read did.
    progress.log_continuation_offer(None, 'stalled', record, _recovery(), path=progress.OFFER_PATH_STREAM_END)
    progress.log_automatic_continuation(None, 'stalled', record, path=progress.OFFER_PATH_RETRY_REQUEST)
    stream, retry = logs
    assert stream['offer_path'] == 'stream_end' and stream['stage'] == 'automatic_continuation_offer'
    assert retry['offer_path'] == 'retry_request' and retry['stage'] == 'automatic_continuation'
    # A record without a saved end time or attempt number still says which attempt it was.
    assert stream['failed_attempt'] == 1 and stream['failed_attempt_age_seconds'] is None
    print("Test passed!")


def test_the_new_fields_reach_telemetry_as_values(runtime, monkeypatch):
    print("Testing that the offer fields reach telemetry...")
    progress = _progress(runtime)
    logs = _logged(progress, monkeypatch)
    ended = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    progress.log_continuation_offer(
        None, 'stalled', _record(completed_at=ended, attempt_index=3),
        _recovery(eligible=False, reason_code='result_commit_unconfirmed'), path=progress.OFFER_PATH_STREAM_END,
    )
    (extra,) = logs
    properties = _real_telemetry(monkeypatch)._build_logger_extra('Progress recorded.', extra)
    # With why the offered recovery is or is not available: the recovery's own reason code,
    # which reached telemetry only as its length before.
    for key in ('offer_path', 'failed_attempt', 'failed_attempt_age_seconds', 'recovery_reason'):
        assert properties.get(f'sc_{key}') == extra[key], key
    assert properties['sc_offer_path'] == 'stream_end' and properties['sc_failed_attempt'] == 3
    assert properties['sc_recovery_reason'] == 'result_commit_unconfirmed'
    print("Test passed!")


def test_each_route_names_its_own_path():
    print("Testing the paths the routes record...")
    route = attempt_source()
    follow = route[route.index('def _continue_failed_run('):route.index('def _validate_retry_context(')]
    assert 'path=OFFER_PATH_STREAM_END' in follow and 'OFFER_PATH_RUN_READ' not in follow
    assert "log_continuation_offer(decision, reason, record, public.get('recovery'), path=OFFER_PATH_RUN_READ)" in route
    assert route.count('path=OFFER_PATH_RETRY_REQUEST') == 2
    print("Test passed!")


if __name__ == '__main__':
    import pytest

    sys.exit(pytest.main([__file__, '-q']))
