# Run 17: Settings Binding, Attempts That Cannot Start, and Azure SDK Logging

**Version:** 1.0.54
**Fixed in:** 1.0.54

## Issue Description

Three problems from test run 17 (deployed at 1.0.51):

1. **An Appearance setting saved mid-run refused the next attempt of every turn in flight.** At 18:53:08 an administrator turned off the app title on public pages. Two turns (TRE-10, FDA-10) then failed an attempt, and the server prepared the next one. Execution admission refused it with `recovery_unavailable` / `recovery_changed`: the run's `settings_digest` no longer matched. That was the only part of the saved binding that differed.
2. **The refused attempt then waited for an approval no page asked for.** The server handed it back to the person as a manual retry (`awaiting_approval`). The V2 page follows the newest attempt, so it showed TRE-10 as working for 50 minutes. Running that attempt would have been refused again in the same way.
3. **The Azure SDK filled the logs.** In 2 hours 17 minutes, Application Insights received 5,331,871 records from the Azure SDK's own loggers and 26,270 from the application. Every Cosmos DB, Search and identity request wrote one, and so did each telemetry export, which also logged its own upload. That added cost and delay to every request and made the run's telemetry slow to query.

## Root Cause

1. `_execution_settings_fingerprint` hashed every configuration setting. That included the Appearance group: branding, notices, the landing page, custom pages and external links. None of these is read by any module that plans, runs, checks or answers an orchestration turn.
2. `_release_server_continuation` handed back every attempt that admission refused, whether or not the refusal could ever pass.
3. Azure Monitor sets the root logger to INFO. Every Azure SDK logger with no level of its own inherits that level.

## Technical Details

### Files Modified

| File | Change |
|------|--------|
| `functions_settings_runtime_state.py` | `PRESENTATION_NAV_GROUP`, `PRESENTATION_SETTING_KEYS` (the 48 settings of the Appearance group) and `execution_settings(settings)`, which returns the configuration settings without them. |
| `functions_orchestration_checkpoints.py` | `_execution_settings_fingerprint` hashes `execution_settings(settings)`. |
| `functions_orchestration_recovery.py` | `close_server_continuation`: ends an attempt that the server prepared and that has not started. It sets the attempt to failed (`context_unavailable`), with `completed_at` set and `server_continuation` false. It is fenced on the record's etag, like `hand_back_server_continuation`. |
| `route_backend_orchestration.py` | The 409 `recovery_unavailable` response now gives the checkpoint's `reason_code`. `ADMISSION_REFUSALS_THAT_END_AN_ATTEMPT` lists the refusals that can never pass, and only `('recovery_unavailable', 'recovery_changed')` is in it. `_release_server_continuation` ends those attempts and hands back every other one. It logs `An attempt the server could not start was ended.` with `validation_rule`. |
| `functions_appinsights.py` | `AZURE_SDK_REQUEST_LOGGERS` and `quiet_azure_sdk_loggers()`, which set those loggers to WARNING. It is called from `setup_appinsights_logging`, which the web app, the scheduler and an admin settings save all use. |
| `config.py` | Version 1.0.54. |

### What Still Changes a Binding

Any setting outside the Appearance group still changes the binding. That includes orchestration limits, workspace and model settings, and agent and action settings. A change to one of them still refuses the next attempt of a run in flight, as before. The settings left out are exactly those the Admin Settings registry places in the Appearance group, and a test keeps the two lists the same. A new Appearance setting must be added to both lists. If an orchestration module ever reads one of these settings, it must be removed from the list.

### Which Refusals End an Attempt

Only `recovery_changed`: the attempt's saved plan, request, settings, model or catalogs no longer match the run it continues. Admission refuses that attempt every time it is run, and only a new plan resolves it. Every other refusal, such as `plan_changed`, storage that could not be read, or a turn already running, is still handed back to the person, who can run the attempt later.

### What the Azure SDK Still Logs

Warnings and errors from these loggers still reach Application Insights. The application's own INFO records are unchanged, and so are request and dependency telemetry, which come from OpenTelemetry instrumentation and not from these loggers.

## Testing

`functional_tests/test_orchestration_run17_settings_binding.py` (12 tests):

- The presentation list equals the settings of the Appearance group in the Admin Settings registry.
- No orchestration module names one of those settings.
- A presentation change leaves both the run binding and the step fingerprint unchanged (three cases).
- A policy change made alongside a presentation change still changes both (two cases).
- Through the real HTTP routes: an attempt refused with `recovery_changed` ends as failed (`context_unavailable`). It never starts, it is not waiting for approval, and no reader counts the turn as still running.
- A `checkpoint_storage_unavailable` refusal is still handed back as `awaiting_approval`.
- The Azure SDK loggers are at WARNING after `setup_appinsights_logging`.

These files still pass: `test_orchestration_settings_runtime_state_binding.py` (16), `test_orchestration_run8_findings.py` (10) and `test_orchestration_server_continuation.py` (10).

`test_orchestration_server_continuation_approval.py` failed on Development itself, because its scripted corrections replied in plain text. Since 1.0.51 a correction must reply with the object `{"candidate": text}`. A plain-text reply ended the first attempt early and left its other replies to the retry. Its scripted corrections, and those of the new test, now reply with that object, and all 7 of its tests pass. The Cosmos boundary inventory has no gaps; only module digests were refreshed.

## Validation

| | Before | After |
|---|---|---|
| Admin saves an Appearance setting mid-run | The next attempt of each turn in flight is refused | The next attempt starts |
| Admin changes an orchestration limit mid-run | The next attempt is refused | Unchanged |
| The server's attempt is refused for a changed context | It waits for approval; the page shows it working | It ends as failed; the page shows the failure |
| Azure SDK records per run | About 5.3 million | Warnings and errors only |

Not yet measured by a test run in the deployed app.
