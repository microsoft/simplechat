# Every Refusal of the Planner's Own Plan Goes Back to the Planner Fix

Version: 1.0.158
Fixed in: 1.0.158

## Issue

In test run 21, one orchestration turn ended with no answer after a single planner call:

- **USFS-03, turn 3.** A follow-up with no documents selected. The planner's plan invoked the
  person's map action and bound the earlier answer as its input, which was right, but the step
  also carried `document_read_mode`, an argument that applies only to a step that reads
  workspace documents. The validator refused the plan with `source_binding_invalid` /
  `source_binding_required`, and the turn ended "The request could not be planned. Please
  retry." The planner had five more calls in its allowance and was never told.

The next turn's accepted plan for the same action was the same plan without that argument.

## Root cause

- A refusal went back to the planner only when its code was on an allow list
  (`REPAIRABLE_PLAN_CODES`, plus `HANDOFF_REPAIRABLE_PLAN_CODES` and a special case for a
  document action reference). Every refusal not on the list ended planning at once.
- The list grew one code at a time, after each run found a turn lost to a missing entry
  (runs 19, 20 and 21). `source_binding_required` on an action step was the next missing entry.
- The same gap existed at the other planning stages: a calculation refusal at the
  selected-requirements check, a step over its document limit, a budget refusal when hand-off
  is not offered, and a question returned where no question may be asked.

## Technical details

### Files modified

- `application/single_app/functions_orchestration_planner.py`
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/config.py` (version)

### The inversion

`plan_request` already sends a refusal back through one correction path (`_correctable`, an
`Exchange` with a ceiling of six calls; the same finding twice ends planning). That path now
treats **every** `PlanValidationError` against the planner's own plan as correctable, at
clarification, normalization and the selected-requirements check. The allow lists are removed.

The exception is a closed, named list, `UNCORRECTABLE_PLAN_REFUSALS`, of refusals a correction
cannot change. Each entry carries its reason in code:

| Refusal | Reason |
|---|---|
| The four workflow codes with `workflow_context_unavailable` | The server could not load the workflow catalog; the step is dropped at once, as before |
| `source_metadata_invalid` | The server's own record of document kinds is missing |
| `plan_version_unsupported`, legacy plan | The plan contract version is the server's |
| `referenced_source_set_requires_restore` | The route restores the source set and plans again |

`plan_refusal_correctable(code, rule)` answers from that list. A refusal on it is recorded
`not_correctable` in the turn ledger after one call.

No authorization refusal is on the list. A document, agent, action or capability the request
does not offer is a name the plan chose. The planner is told which name, and what the request
does offer; the corrected plan is checked against the same authorized sets, so a correction
never widens access.

### What the planner is told

Refusals that now reach the planner carry typed detail (content-free, never echoed into logs):

- `capability_unavailable`, `agent_unavailable`, `action_unavailable`: the step, the name it
  used and the names the request offers.
- An action step with document arguments: the step, whether the action reads workspace
  documents, and the document arguments the step has. The correction says to remove
  `document_read_mode` (and `document_ids`) when the action does not read documents.
- `document_limit_exceeded`: the step, the argument, the documents named and the documents the
  step may name.
- A budget refusal without hand-off: "Hand-off is not available for this request."
- A question where none may be asked: the planner is told no question can be asked for this
  request.

### What is unchanged

- The correction allowance, and the rule that a repeated finding ends planning.
- The plan revision path after a failed attempt.
- Workflow steps that still fail after correction are dropped, as before.

## Testing

`functional_tests/test_orchestration_run21_plan_refusals_returned.py` (12 tests):

- **USFS-03 t3:** the real refused shape (the next turn's accepted plan plus the one argument
  the refusal names) is returned, and the corrected plan is accepted on the second call. The
  ledger reads call, finding `asked_again`, call, ended `plan`.
- The same refusal twice ends planning (`repeated`).
- An unlisted refusal code is correctable by default at normalization, the document source
  kind check and the selected-requirements check.
- The closed list is exact, and the old allow list is gone.
- An uncorrectable refusal is recorded `not_correctable` after one call; the restore signal
  still reaches the route.
- A question where none may be asked is returned.
- The typed detail for binding, unoffered-name and budget refusals.

Updated to the new behavior: `test_orchestration_action_planning.py`,
`test_orchestration_document_planning_recovery.py`,
`test_orchestration_export_catalog_admission.py`,
`test_orchestration_planner_contract_recovery.py`, `test_orchestration_v2_plan_backend.py`,
`test_orchestration_workflow_handoff_planner.py`, `test_orchestration_harness_defaults.py`,
`test_orchestration_run6_findings.py`, `test_orchestration_run7_findings.py`,
`test_orchestration_research_selection.py` and
`test_orchestration_run13_findings.py`. The hand-off golden
(`orchestration_workflow_handoff_off_golden.json`) was recaptured through pytest: its document
overflow case now gets one correction and plans; every other difference is a log line number.

## Validation

The real turn's data was fetched read-only from the beta app, with ids and names replaced by
placeholders.

| | Before (1.0.142) | After (1.0.158) |
|---|---|---|
| USFS-03 t3 | One planner call of six; `source_binding_invalid` / `source_binding_required`; "The request could not be planned. Please retry." | The planner is told the action does not read workspace documents; the second call's plan is accepted |
| An unlisted refusal code | Ends planning at once | Returned to the planner within its allowance |
| An unoffered capability, agent or action | Ends planning at once | Returned with the names the request offers; never widened |
| A step over its document limit | Ends planning at once | Returned with the counts |
| A refusal on the closed list | Ends planning at once | Unchanged, recorded `not_correctable` |

The new test file fails 11 of 12 tests on unchanged Development and passes all 12 with the fix.
