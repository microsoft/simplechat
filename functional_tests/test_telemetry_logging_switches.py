#!/usr/bin/env python3
# test_telemetry_logging_switches.py
"""
Functional test for the two telemetry logging switches.
Version: 0.261.513
Implemented in: 0.261.513

This test ensures that Orchestration Harness Telemetry Logging and Cosmos Throughput Telemetry
Logging each hold back only their detail records while off, always send a summary record, a
warning and an error, have the same turnoff timer as debug logging, and are present on both
admin settings screens with their defaults.
"""

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_appinsights as telemetry  # noqa: E402
from functions_logging_timers import (  # noqa: E402
    LOGGING_TIMERS, is_logging_turnoff_due, resolve_logging_timer_settings,
)

HARNESS = "enable_orchestration_harness_telemetry"
COSMOS = "enable_cosmos_throughput_telemetry"
BINDING = "[ORCHESTRATION_PLANNER] Source binding diagnostic."


@pytest.fixture
def sent(monkeypatch, caplog):
    """The messages log_event hands to the Application Insights logger, under chosen settings."""
    logger = logging.getLogger("test.telemetry.switches")
    # What the application's settings hold after a deployment: both switches, off.
    settings = {HARNESS: False, COSMOS: False}
    monkeypatch.setattr(telemetry, "get_appinsights_logger", lambda: logger)
    monkeypatch.setattr(telemetry, "_load_logging_settings", lambda: settings)
    caplog.set_level(logging.DEBUG, logger=logger.name)

    def messages():
        found = [getattr(record, "sc_message", None) for record in caplog.records]
        caplog.clear()
        return [message for message in found if message]

    return settings, messages


def test_harness_detail_records_are_sent_only_while_the_switch_is_on(sent):
    settings, messages = sent
    telemetry.log_event(BINDING, extra={"attempt": 1})
    telemetry.log_event("[ORCHESTRATION_NATIVE] Calculation program returned to its author.")
    assert messages() == [] and telemetry.is_harness_telemetry_enabled() is False

    # One record a turn, an attempt or a decision is always sent, and so is every warning.
    always = [
        "[ORCHESTRATION] Initial planning question saved.",
        "[ORCHESTRATION_PLANNER] Resolved request with saved memory context.",
        "[ORCHESTRATION_PROGRESS] Progress recorded.",
        "[ORCHESTRATION_LEDGER] Turn recorded.",
        "[CHAT_EXECUTION] Execution outcome recorded.",
        "[DOCUMENT_ANALYSIS] Final findings validated",
    ]
    for message in always:
        telemetry.log_event(message)
    telemetry.log_event("[ORCHESTRATION_EXECUTOR] Answer check did not pass.", level=logging.WARNING)
    telemetry.log_event("[ORCHESTRATION] Could not list runs.", level=logging.ERROR)
    assert messages() == [
        *always, "[ORCHESTRATION_EXECUTOR] Answer check did not pass.", "[ORCHESTRATION] Could not list runs.",
    ]

    settings[HARNESS] = True
    telemetry.log_event(BINDING, extra={"attempt": 1})
    assert messages() == [BINDING] and telemetry.is_harness_telemetry_enabled() is True
    # Debug logging is a different switch: it does not send harness detail records.
    settings.update({HARNESS: False, "enable_debug_logging": True})
    telemetry.log_event(BINDING)
    assert messages() == []
    # A record is held back only on a saved setting: settings that could not be read, or a
    # caller's own that do not hold the switch, hold nothing back.
    settings.clear()
    telemetry.log_event(BINDING)
    assert messages() == [BINDING]

    detail = telemetry.is_harness_detail_record
    assert detail(BINDING, logging.INFO) is True and detail(BINDING, logging.DEBUG) is True
    assert detail(BINDING, logging.WARNING) is False
    assert detail("[ORCHESTRATION_LEDGER] Turn recorded.", logging.INFO) is False
    assert detail("[CosmosThroughput] ARM request starting.", logging.INFO) is False
    assert detail(None, logging.INFO) is False and detail(BINDING, None) is False


def test_cosmos_per_request_records_are_sent_only_while_the_switch_is_on(sent, monkeypatch):
    settings, messages = sent
    throughput = pytest.importorskip("functions_cosmos_throughput")
    monkeypatch.setattr(throughput, "functions_appinsights", telemetry)
    monkeypatch.setattr(throughput, "log_event", telemetry.log_event)
    record = throughput._log_refresh_event
    record("[CosmosThroughput] ARM request starting.", refresh_id="r1", detail=True)
    record("[CosmosThroughput] ARM request completed.", refresh_id="r1", detail=True)
    assert messages() == []
    # A refresh's own record, a request Azure refused, and a warning are always sent.
    record("[CosmosThroughput] Throughput status refresh completed.", refresh_id="r1")
    record("[CosmosThroughput] ARM request completed.", refresh_id="r1", detail=False)
    record("[CosmosThroughput] ARM request exception.", refresh_id="r1", level=logging.WARNING, detail=True)
    assert messages() == [
        "[CosmosThroughput] Throughput status refresh completed.", "[CosmosThroughput] ARM request completed.",
        "[CosmosThroughput] ARM request exception.",
    ]
    settings[COSMOS] = True
    record("[CosmosThroughput] ARM request starting.", refresh_id="r1", detail=True)
    assert messages() == ["[CosmosThroughput] ARM request starting."]
    # Neither switch stands in for the other.
    settings.update({HARNESS: True, COSMOS: False})
    record("[CosmosThroughput] ARM request starting.", refresh_id="r1", detail=True)
    assert messages() == []
    # Settings that do not hold the switch hold nothing back.
    settings.clear()
    record("[CosmosThroughput] ARM request starting.", refresh_id="r1", detail=True)
    assert messages() == ["[CosmosThroughput] ARM request starting."]

    source = (APP / "functions_cosmos_throughput.py").read_text(encoding="utf-8")
    assert source.count("        detail=True,\n") == 7
    assert "        detail=response.status_code < 400,\n" in source


@pytest.mark.parametrize("kind,enabled,timer,value,unit,turnoff", [
    ("harness", HARNESS, "orchestration_harness_telemetry_timer_enabled", "harness_timer_value",
     "harness_timer_unit", "orchestration_harness_telemetry_turnoff_time"),
    ("cosmos", COSMOS, "cosmos_throughput_telemetry_timer_enabled", "cosmos_timer_value",
     "cosmos_timer_unit", "cosmos_throughput_telemetry_turnoff_time"),
])
def test_each_switch_has_the_turnoff_timer_of_debug_logging(kind, enabled, timer, value, unit, turnoff):
    assert LOGGING_TIMERS[kind] == {
        "enabled_key": enabled, "timer_key": timer, "value_key": value, "unit_key": unit, "turnoff_key": turnoff,
    }
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    saved = resolve_logging_timer_settings(kind, {enabled: True, timer: True, value: 90, unit: "minutes"}, {}, now=now)
    assert saved == {timer: True, value: 90, unit: "minutes", turnoff: "2026-12-01T13:30:00+00:00"}
    assert is_logging_turnoff_due(saved[turnoff], now=now) is False
    assert is_logging_turnoff_due(saved[turnoff], now=datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc)) is True
    # Saving something else does not restart a running timer; switching the log off clears it.
    stored = {enabled: True, **saved}
    later = datetime(2026, 12, 1, 12, 40, tzinfo=timezone.utc)
    assert resolve_logging_timer_settings(kind, {}, stored, now=later)[turnoff] == saved[turnoff]
    assert resolve_logging_timer_settings(kind, {enabled: False}, stored, now=later)[turnoff] is None
    # The background checker walks the same table, so it switches this log off too.
    checker = (APP / "background_tasks.py").read_text(encoding="utf-8")
    assert "for timer_keys in LOGGING_TIMERS.values():" in checker


def test_both_switches_are_on_both_admin_screens_and_default_to_off():
    defaults = (APP / "functions_settings.py").read_text(encoding="utf-8")
    fields = (APP / "admin_settings_fields.py").read_text(encoding="utf-8")
    nav = (APP / "admin_settings_nav.py").read_text(encoding="utf-8")
    pane = (APP / "templates" / "admin" / "_panes" / "logging.html").read_text(encoding="utf-8")
    save = (APP / "route_frontend_admin_settings.py").read_text(encoding="utf-8")
    for kind, section, label in (
        ("harness", "orchestration-harness-telemetry-section", "Enable Orchestration Harness Telemetry Logging"),
        ("cosmos", "cosmos-throughput-telemetry-section", "Enable Cosmos Throughput Telemetry Logging"),
    ):
        keys = LOGGING_TIMERS[kind]
        assert f"'{keys['enabled_key']}': False," in defaults and f"'{keys['timer_key']}': False," in defaults
        assert f"'{keys['turnoff_key']}': None," in defaults
        assert f'"{section}": [' in fields and f'"id": "{section}"' in nav and label in fields
        assert f'LOGGING_TIMERS["{kind}"]' in fields and f'"{keys["turnoff_key"]}": (' in fields
        assert f'id="{section}"' in pane and label in pane
        for key in (keys["enabled_key"], keys["timer_key"], keys["value_key"], keys["unit_key"]):
            assert f'name="{key}"' in pane and f"form_data.get('{key}'" in save
        assert f"resolve_logging_timer_settings(\n                '{kind}'," in save
    # The classic cards hide their timer controls with Bootstrap's class, never an inline style.
    start = pane.index('id="orchestration-harness-telemetry-section"')
    cards = pane[start:pane.index('{% include "admin/_support_log_export.html" %}')]
    assert "display: none" not in cards and "style.display" not in cards and "d-none" in cards


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
