# Orchestration Harness Defaults and Run 5 Findings

Version: 0.261.506
Fixed in: 0.261.506

## Issue

A 40-case test run on 30 November 2026 was meant to measure three harness changes: the turn
ledger, sources by short names, and one turn across attempts. Its telemetry showed that none of
the three was on, and three smaller faults.

| Finding | Evidence |
| --- | --- |
| The three new behaviors were off | No turn summary was logged for any of 99 turns. A plan that left a selected source unread was refused 34 times through the path that sources by short names replaces |
| Three turns ended on their first planning call | "The request could not be planned", raised with code `plan_invalid` and no rule |
| The ledger logged a warning 81 times | "A ledger entry was recorded without a fact its field does not allow" |
| The ledger's log records had no text fields | The warning carried no phase, author or kind |

## Root cause

**Defaults.** Each behavior was added off by default behind its own switch. Loading the settings
saves the defaults, so a deployment that ran one of those versions holds a saved "off" for each
switch that nobody chose. Turning Chat Orchestration on did not turn them on.

**The planning refusal.** A step that answers from available information may declare narrative
outputs only. That check raised a refusal with no code. The planner is asked to correct a
refusal only when its code is one the server returns for correction, so this one ended the
turn.

**The ledger warning.** The answer check reports an empty reason code when it has none. The
ledger left out only `None`, so the empty text was checked against the code pattern, failed,
and was counted as a fact that could not be recorded.

**The log fields.** The logger keeps a text field only when its name is one of the code fields
it knows. The ledger's field names were not among them.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `application/single_app/functions_settings.py` | The four defaults are `True`. `normalize_orchestration_harness_settings_upgrade` turns a saved "off" on once and stores `chat_orchestration_harness_settings_version` |
| `application/single_app/admin_settings_fields.py` | The four fields default to on |
| `application/single_app/functions_orchestration_schema.py` | The refusal has code `plan_outputs_invalid`, rule `available_information_outputs_must_be_narrative`, and names the outputs that are not narrative |
| `application/single_app/functions_orchestration_turn_ledger.py` | An empty value is no value. The warning names its phase, author and kind in fields the logger keeps |
| `application/single_app/functions_appinsights.py` | Keeps the ledger's code fields |

### The settings

| Setting | Before | Now |
| --- | --- | --- |
| `enable_chat_orchestration_reactive_loop` | Off | On |
| `enable_chat_orchestration_one_turn` | Off | On |
| `enable_chat_orchestration_turn_ledger` | Off | On |
| `enable_chat_orchestration_sources_by_name` | Off | On |

They have no effect unless Chat Orchestration itself is on. The one-time upgrade runs when a
settings document without the stored version is loaded. After it, a switch an administrator
turns off stays off.

The switches remain so one behavior can be turned off while its effect is measured. They are
meant to be removed, with the code paths for "off", once a run has confirmed each behavior.

## Validation

`functional_tests/test_orchestration_harness_defaults.py` covers:

- the four defaults, in the settings and in the admin field registry;
- the upgrade turning a saved "off" on once, and keeping a later "off";
- the refusal's code, rule and named outputs, and that its code is one the planner is asked to correct;
- an empty value recorded as no value, with no warning;
- the logger keeping the ledger's code fields.

Not yet run through a deployed application.
