# A Research Search That Failed Before Its Run Closes With A Record

Version: 1.0.23
Fixed in: 1.0.23
Builds on: 1.0.19 ([ORCHESTRATION_RESEARCH_FAILED_SEARCH_FIX.md](ORCHESTRATION_RESEARCH_FAILED_SEARCH_FIX.md))

## Issue

This removes the known limit of item 92 of
[ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](../features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md).

Since 1.0.19, a research step keeps what its other searches returned when one search fails.
One case was left. The last search the step started could fail after its agent's definition
was read but before its run existed, for example a 429 or a timeout while the thread, the
message or the run was being created. The step's web configuration was then left unattested.
The results the step kept were refused when they were committed:

- failure: `result_unavailable`, not retried
- reason: `external_configuration_capture_required`

Before 1.0.19, the same case ended the step with a transient failure, and the step was tried
again.

## Root Cause

The attestor kept one verified configuration per step. A definition record withdrew what the
step's earlier runs had verified, and only a run record restored it. No record could say that
an invocation had started no run. So a definition read that never reached a run left the step
unattested, whatever had happened to that invocation.

## What Changed

### Each invocation closes with one record

- Each external invocation of a step opens with its definition record. The record now carries
  the invocation's id (`invocation`: 32 lowercase hex characters, new for each invocation).
- Exactly one record closes it:
  - its observed run (`run`, as before);
  - or the new `not_started`, written only where the engine proves that no run exists for it.
- A definition no longer withdraws what the step's earlier runs verified.
- Nothing else closes an invocation. A record that does not close exactly one open invocation
  is refused with `external_configuration_invocation_unmatched`:
  - a run or `not_started` for an invocation that was never opened;
  - a second opening, or a second `not_started`;
  - `not_started` after its run, or a run after `not_started`.

  The refusal stays for that step, as a changed configuration's does.
- Another observation of the same run repeats its close and is accepted, as before (a poll
  reads the same run again).
- The configuration check is unchanged. A record whose configuration differs, the closing one
  included, is still refused with `external_configuration_invocation_changed`.
- A record that starts the step's acquisition again starts its invocations again. These are
  the step's root record, the research step's root and an agent's resolved record. A step
  retried in place is therefore counted from zero.
- A step holds at most 256 invocations. Past that, its capture fails as a service failure
  (`external_configuration_limit_exceeded`).

### Admission

When the step's results are committed, an invocation that is still open is refused with
`external_configuration_invocation_unresolved`. This is checked after a refusal the step
already has, and before the check that its configuration was verified.

- The step reports it as `provider_outcome_unknown`: "The service used by this step did not
  answer one of its requests, so whether that request started is unknown and this step's
  results were not used."
- That failure is transient. A web search, URL fetch or research step is run again once in
  place.
- When every invocation is closed, the results the step kept are committed. A failed search
  is part of them as an observation, as in 1.0.19.

### When a Foundry search proves it started no run

`_CapturedFoundryRuns` (in `foundry_agent_runtime.py`) observes the only call that creates a
run, `runs.create`. When the invocation fails, `close_after_failure` closes it from what the
provider proves:

| What happened | What is read | How the invocation closes |
| --- | --- | --- |
| The thread or its message failed, so no create was sent | Nothing | `not_started` |
| The create failed, and the invocation's thread holds a run | The thread's latest run | That run, through the same check as an observed run. The run is then cancelled if it can still act (queued, in progress or requires action), since its output is not used. |
| The create failed with an answer to every attempt, and the thread holds no run | The thread's latest run | `not_started` |
| The create failed without an answer (no response, a timeout or any other failure), and the thread holds no run | The thread's latest run | It stays open |
| The thread's runs could not be read within 5 seconds | Tried | It stays open |

Why an answer covers every attempt: the Azure SDK sends a create again only after the service
answered it (a 500, 503 or 504, or a `Retry-After`). It raises a failure to send the create, or
to hear back, without sending it again. So an error that carries the service's response means
the service answered every attempt, and none is still in flight.
`test_sdk_sends_a_run_create_again_only_after_the_service_answered` checks this behavior of the
installed SDK.

The thread is the invocation's own. The runtime creates it for this invocation and deletes it
afterwards, so its runs are only those this invocation could have started.

The SDK's other ways to create a run (`stream`, `create_and_process`) are refused on the
observed operations, so no run can be created where `create` would not see it.

`_last_run_error` is replaced by two functions:

- `_read_latest_run` reads the thread's latest run once. It tells a thread with no run apart
  from a thread that could not be read.
- `_run_error_codes` gives the run's codes. A failed search still carries the provider's run
  codes, as in 1.0.2.

### When a Web IQ search proves it started no run

Web IQ has no run list, so only its answers close a failed search:

- A search it answered with results ran. Its run closes the invocation, even if a later
  request of the same search failed.
- With nothing run, a request that was never answered (a timeout or a lost connection) may
  still run, so the invocation stays open.
- Otherwise `not_started` closes it: every request was refused with an answer, or none was
  sent (authentication failed, or the search was stopped first).

A close that fails is kept by the step's capture, which ends the step. The search still raises
its own error, so the step is still told what the provider said.

### The acquisition preflight

`functions_orchestration_bootstrap` checks current access and configuration before each
acquisition. A `not_started` record acquired nothing, so it is not preflighted. The attestor
still matches it to the invocation it closes and to that invocation's configuration.

### Records

`[FOUNDRY_AGENT] A failed invocation was checked for a run.` is logged once for each failed
Foundry invocation under capture. Its fields:

- `outcome`: `run`, `not_started`, `open` or `refused`;
- `create_sent` and `create_unanswered`;
- `error_type` when the close itself was refused.

It is a warning for `open` and `refused`, and information otherwise. No query, provider text,
identifier or result content is logged.

### Files Modified

| File | Change |
| --- | --- |
| `functions_orchestration_external_configuration.py` | Counts each step's invocations; the `not_started` phase; the unresolved refusal at admission; each step keeps the code of its first refusal |
| `foundry_agent_runtime.py` | The invocation id; `close_after_failure`; `_read_latest_run` and `_run_error_codes`; the close record |
| `functions_web_iq.py` | The invocation id; a failed search closes with what its answers prove |
| `functions_orchestration_bootstrap.py` | A `not_started` record is attested without an acquisition preflight |
| `functions_orchestration_result_contracts.py` | `EXTERNAL_INVOCATION_UNRESOLVED_REASON` |
| `functions_orchestration_schema.py` | `provider_outcome_unknown`: its message, its mapping from the unresolved refusal, and transient |

No setting is added.

## Validation

### Tests

| Test | What it covers |
| --- | --- |
| `test_orchestration_external_configuration.py` | `test_each_new_foundry_invocation_requires_its_own_matching_run`, with its second half: a third invocation closed by `not_started` is admitted with the configuration the first two verified. A closing record must close exactly one open invocation (seven cases, each refusal kept at admission). An invalid invocation id is refused. `not_started` alone never verifies a configuration. A changed closing record is still refused as changed. A new attempt of the step starts its invocations again. |
| `test_orchestration_external_configuration_capture.py` | The real Semantic Kernel agent over doubled SDK operations. Failure before the thread exists; failure before create; create refused with an answer; create unanswered with no run found (open, unresolved, `provider_outcome_unknown`, transient); a run found after an unanswered or answered create (recorded and cancelled); a run found that had already ended (recorded with its codes, not cancelled); a run found that differs (refused, and still cancelled); the read failing (open). The SDK's retry behavior for a run create through its own pipeline. The close record's fields pass the telemetry allow-list. |
| `test_orchestration_research_capture.py` | A research step whose last search fails before its run. With no create sent, the kept results commit, with the failed search as an observation. With its create unanswered and no run, they are refused as unresolved. |
| `test_orchestration_dependency_runtime.py` | A step refused as unresolved is retried once in place, and fails as `provider_outcome_unknown`. The mapping reads only the stable code. |
| `test_web_iq_provider.py` | Web IQ closes: refused; limited, then refused; timeout; lost connection; limited, then timed out; ran, then timed out or refused; authentication failed or stopped before any request. A close that fails never hides the provider's error. |
| `test_orchestration_run15_findings.py` | `_read_latest_run` tells a thread with no run apart from one that could not be read. |
| `test_orchestration_external_metadata.py` | A run record closes the invocation its definition record opened. |

### Before and after

| The last search of a research step | Before (1.0.19) | After (1.0.23) |
| --- | --- | --- |
| Fails before its thread or message exists | The kept results are refused at commit (`result_unavailable`), and the step is not retried | `not_started`. The kept results commit, with the failed search as an observation. |
| Has its create refused with an answer, and no run exists | Refused at commit | `not_started`. The kept results commit. |
| Has its create unanswered, and no run is found | Refused at commit | It stays open. The step fails as `provider_outcome_unknown` and is retried once. |
| Has its create fail, and a run is found | Refused at commit. The runtime did not cancel the run. | The run closes it and is cancelled. The kept results commit. |
| Has its create fail, and the thread cannot be read | Refused at commit | It stays open. The step is retried once. |

### Limits

- A create refused with a body that is not JSON comes out of the SDK as a decoding error,
  without the service's response. It is counted as unanswered. With no run found, the step is
  retried although nothing is in flight. This can add a retry; it never records `not_started`
  without proof.
- A Web IQ request that was never answered leaves its invocation open, although Web IQ keeps
  nothing from a search. Only an answered refusal, or nothing sent, proves `not_started`.
- A step stopped while a search is running leaves that invocation open. A stopped step's
  results are not committed.
- Not measured: none of this has run in the deployed application.
