# Workflow Completeness Check Identity Fix

Fixed in version: **0.261.497**

## Issue

In a structured workflow (definition version 3), a model task whose answer was checked for
completeness failed with "The full task result could not be saved. Dependent tasks were not
run." The task's answer was produced, then lost, and the tasks after it did not run.

The completeness check is on unless `enable_workflow_completeness_check` is set to false, so
this affected structured workflows with model tasks on default settings.

## Root cause

Before a task runs, `_build_workflow_task_execution_workflow` prepares a copy of the workflow
for it, and rewrites `task_prompt` with the task's instructions and context. `task_prompt` is
one of the fields that make up the workflow's definition revision, so the prepared copy has a
different revision from the workflow the task was admitted under.

The runner built the task's result envelope from the admitted workflow. It then handed the
prepared copy to `_check_workflow_completeness`, which built the envelope again from that copy.
For a structured workflow, `build_workflow_task_result` checks that the execution ID matches the
workflow, run, node and definition revision. With the prepared copy's revision it did not, and
the check raised "The execution or attempt does not match its authorized producer."

The check has received the prepared copy since it was added in 0.261.380. The tests that
should have caught this were on the known-failures list: the runner namespace they build by
hand lacked names the check imports (`sanitize_plugin_invocation_value`,
`_check_workflow_completeness`), so they failed before reaching it.

## Technical details

### Files modified

| File | Change |
|---|---|
| `application/single_app/functions_workflow_runner.py` | `_check_workflow_completeness` takes `identity_workflow`, the workflow the task was admitted under, and builds both result envelopes from it. The runner passes it. The check still reads the prepared copy's prompt, evidence and model client. |
| `functional_tests/test_task_completeness_runtime.py` | New test: a structured task checked with its prepared copy keeps the identity of the admitted workflow and still sends the prompt the task was given. |
| `functional_tests/cosmos_response_boundaries.json` | The 14 Cosmos owners in `functions_workflow_runner.py` are re-recorded with the new module hash. Their bodies, response consumers and storage calls are unchanged. |

### Impact

Structured workflows with model tasks and the completeness check on now save their checked
answers and run their dependent tasks. Non-structured workflows were not affected: their
envelopes carry no execution identity.

## Validation

* `test_structured_task_check_keeps_the_admitted_identity_of_a_prepared_workflow` passes. It
  asserts that the prepared copy's revision differs, that the checked envelope keeps the
  admitted identity, and that the checker saw the prepared prompt.
* Before the fix, the structured workflow tests that run the check (for example
  `test_workflow_structured_edges.py` and `test_workflow_repeat_dispatcher.py`) failed with
  the producer error once their missing names were supplied. With the fix they reach the
  check. These tests are about dispatching, so they now turn the check off explicitly, as the
  shared `build_inventory_run` fixture already did.
