# Functional Test Selection Follows Node Probes Fix

**Version:** 1.0.184

## Issue

Development failed one test on the Development to Staging pull request #2184: `test_v2_orchestration_workflow_handoff_client.py` reported that `functions_orchestration_schema.LEGACY_PLAN_CODE` could not be evaluated from the server source. The probe itself is fixed by #2195. This fix is for the other half: why the pull request that caused the failure (#2192, 1.0.181) passed CI without running that test.

## Root Cause

Pull requests into Development run only the test files that `scripts/select_tests.py` chooses for the change. #2192 changed `functions_orchestration_schema.py` and 10 other application modules, and 1,148 test files were selected. The hand-off client test was not one of them.

The test is a short Python file that runs `test_support/workflow_handoff_client_probe.mjs` with Node. The probe reads the schema module's constants as text: it names the module in quotes (`'functions_orchestration_schema'`) and the constants it reads (`'LEGACY_PLAN_CODE'`). The selector looked for such references only in the test's own text and in the Python helper code it imports. The probe is a JavaScript file in `test_support`, so neither search covered it, and the test was never linked to the schema module.

## Technical Details

### Files Modified

- `scripts/select_tests.py`
- `functional_tests/test_functional_suite_ci_runner.py`
- `application/single_app/config.py` (version 1.0.184)

### Code Changes

- A new `SupportScripts` class reads every `.mjs`, `.cjs`, `.js` and `.ts` file in `functional_tests/test_support`. A test that names one of these scripts by file name runs it. So does a script it runs that names another script, at any depth.
- `tests_for_modules` treats the text of those scripts as part of the test's own text. The same rules then apply as for anything the test holds: the script must refer to the module (quoted name, import or path) and use one of its changed names, unless the whole module changed.
- Data files in `test_support`, such as the golden JSON files, are not scripts and are not read this way.
- `select_tests.py` is a test infrastructure file, so this pull request runs every test file.

## Validation

- **Replaying #2192:** the old and new selector were each given #2192's application changes, each module compared with its text before the merge. The old selector chose 1,148 test files and the new one 1,149. The only file added is `test_v2_orchestration_workflow_handoff_client.py`, and none was removed.
- **New test:** `test_selector_follows_the_server_modules_a_node_probe_reads` builds a small repository. A test that names a probe is selected when a constant the probe reads changes, including a constant read through a second script the probe imports. A test whose probe names the module but not the changed constant is selected only when the whole module changes.
- `test_functional_suite_ci_runner.py`: 17 passed.

### Before and After

| | Before | After |
|---|---|---|
| A change to a constant a Node probe reads | the probe's test is not selected | the probe's test is selected |
| Files selected for #2192's changes | 1,148 | 1,149 (adds the hand-off client test) |
