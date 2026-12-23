# Workflow Hand-off Client Probe Reads The Failure Vocabulary Module Fix

## Header

**Version:** 1.0.183
**Fixed in version:** 1.0.183
**Issue:** On the Development to Staging pull request for 1.0.170 (#2184), Python shard 6 failed in `functional_tests/test_v2_orchestration_workflow_handoff_client.py` with `functions_orchestration_schema.LEGACY_PLAN_CODE could not be evaluated from the server source.` It was the only failure in the shard (271 of 272 files passed).

**Root cause:** The test runs `functional_tests/test_support/workflow_handoff_client_probe.mjs`, which reads server constants straight from the Python source with a small evaluator. The evaluator reads literals, other constants it has already read, and names from a `from module import name`. It does not follow an attribute of an imported module.

In 1.0.181 (`DEVELOPMENT_TO_STAGING_1_0_181_CI_AND_CODEQL_FIX.md`) the step failure vocabulary moved from `functions_orchestration_schema.py` into `functions_orchestration_failures.py`. The schema module now binds the moved names as `LEGACY_PLAN_CODE = orchestration_failures.LEGACY_PLAN_CODE`, which the evaluator could not read, so the probe stopped at its first assertion.

## Technical Details

### Files modified

| File | Change |
|------|--------|
| `functional_tests/test_support/workflow_handoff_client_probe.mjs` | Adds `functions_orchestration_failures` to the modules it reads and requests `LEGACY_PLAN_CODE` and `LEGACY_PLAN_MESSAGE` from it, where they are defined. Version header 1.0.183. |
| `functional_tests/test_v2_orchestration_workflow_handoff_client.py` | Version header 1.0.183. |
| `application/single_app/config.py` | `VERSION` 1.0.183. |

### Code changes
The probe compares V2's copy of the legacy-plan refusal with the server's sentence. It now reads that sentence and its code from the module that defines them. The schema module still binds both names, and the route still answers with them. The probe's check of the route's `_legacy_plan_response()` source is unchanged.

No application code changed.

### Impact
- The Development to Staging pull request's shard 6 can pass.
- No other test parsed these constants from source: the other users of `LEGACY_PLAN_CODE` and `LEGACY_PLAN_MESSAGE` import the modules or keep their own copy of the sentence.

## Validation
- Before: `test_v2_orchestration_workflow_handoff_client.py` failed in CI on `aeb2d9908` (Development at 1.0.182) with 18 of 19 probe tests passing.
- After: the same file passes locally (`1 passed`), all 19 probe tests included.
