# Telemetry Logging Switches

Version: 0.261.514
Implemented in: 0.261.514

## Overview

Two switches in **Admin Settings > Logging & Health** decide whether two high-volume groups of
records are sent to Application Insights. Each has the same automatic turnoff timer as Debug
Logging. Both are off by default.

| Switch | Setting | What it sends while on |
| --- | --- | --- |
| Orchestration Harness Telemetry Logging | `enable_orchestration_harness_telemetry` | The harness's detail records: what the planner bound to each step, each correction a model was asked for, timings, result reviews |
| Cosmos Throughput Telemetry Logging | `enable_cosmos_throughput_telemetry` | One record for each request the throughput check makes to Azure Resource Manager and Azure Monitor |

Why: in a three-hour test run of 100 chat turns the application sent 85,358 trace records.
About a third were the throughput check's per-request records, which the background check
writes all day whether or not anyone is using the application, and about a third were harness
detail records.

Neither switch depends on **Enable Application Insights Global Logging**. That setting decides
whether other libraries' records are sent; the application's own records are sent whenever a
connection string is configured. Neither depends on Debug Logging.

Dependencies: Application Insights connected (`APPLICATIONINSIGHTS_CONNECTION_STRING`).

## Technical specifications

### What is always sent

| Group | Always sent |
| --- | --- |
| Harness | One record when a turn starts, one for how its request was resolved, one for each attempt's outcome, one for each next-attempt decision, one for the turn, one for each run the scheduler selects and cannot continue; every warning and error (a failed step, a refused reply, an answer check that did not pass, a request that could not be planned) |
| Cosmos throughput | Each refresh completed, each scan completed, each metrics query completed, each background check, each throughput change, each admin action; every warning and error; a request Azure answered with a status of 400 or above |

### The rule

- **Harness.** Applied in `log_event` (`functions_appinsights.py`), where every record passes.
  A record whose message starts with `[ORCHESTRATION`, below WARNING, is a detail record unless
  it is one of `HARNESS_SUMMARY_RECORDS`. No call site decides it.
- **Cosmos throughput.** Applied in `_log_refresh_event` (`functions_cosmos_throughput.py`).
  The eight per-request records pass `detail=True`.

A record is held back only on a saved setting. The application's settings always hold both
switches, off by default. A settings snapshot that does not hold a switch (the settings could
not be read, or a caller supplies its own) holds nothing back.

### Settings

| Key | Default |
| --- | --- |
| `enable_orchestration_harness_telemetry` / `enable_cosmos_throughput_telemetry` | `False` |
| `orchestration_harness_telemetry_timer_enabled` / `cosmos_throughput_telemetry_timer_enabled` | `False` |
| `harness_timer_value` / `cosmos_timer_value` | `1` |
| `harness_timer_unit` / `cosmos_timer_unit` | `hours` |
| `orchestration_harness_telemetry_turnoff_time` / `cosmos_throughput_telemetry_turnoff_time` | `None`, calculated on save |

The timers are two more entries in `LOGGING_TIMERS` (`functions_logging_timers.py`), so the
classic form, the V2 settings PATCH and the background checker apply the same rules as for
Debug Logging: minutes 1-120, hours 1-24, days 1-7, weeks 1-52.

### Files

`functions_appinsights.py`, `functions_cosmos_throughput.py`, `functions_logging_timers.py`,
`functions_settings.py`, `admin_settings_fields.py`, `admin_settings_nav.py`,
`route_frontend_admin_settings.py`, `templates/admin/_panes/logging.html`.

## Usage

1. Open **Admin Settings > Logging & Health**.
2. Turn on the switch for what you are investigating.
3. Turn on **Turn off automatically** and set a duration, so it does not stay on.
4. Save.

Turn Orchestration Harness Telemetry Logging on before a test run whose turns will be read
from Application Insights afterwards. With it off, the turn's own record
(`GET /api/v2/orchestration/turns/<turn>/ledger`) still holds what each author was told, and
from 1.0.321 each answer step's `answer_check.timing`: the calls the step and its check made,
with their milliseconds, by stage.

## Testing and validation

`functional_tests/test_telemetry_logging_switches.py`, five tests: each switch holds back only
its detail records, summary records, warnings and errors are always sent, neither switch
stands in for the other or for Debug Logging, each has the turnoff timer, and both are on both
admin screens.

Not measured through the deployed application. The share each switch saves is from one test
run and will differ with traffic.

Not changed: how often the throughput check calls Azure Resource Manager. It made about 80
requests a minute in that run and fell back to a scan of every container on each cycle.
