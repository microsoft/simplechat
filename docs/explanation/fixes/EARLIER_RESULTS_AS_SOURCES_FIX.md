# An Earlier Turn's Kept Result Counts as a Source in Every Plan Rule

Version: 1.0.171
Fixed in: 1.0.171

Class A of the run 22 broad fixes (build 1.0.170). A follow-up turn that asked to export what
the conversation had already worked out got no answer: every plan the planner wrote was
refused, because one family of plan rules did not count the results earlier turns kept.

The changes are in the plan rules (`functions_orchestration_schema.py`), the planner's facts
about earlier results (`functions_orchestration_planner.py`,
`functions_orchestration_services.py`) and the check of an edited plan
(`functions_orchestration_plan_editing.py`, `route_backend_orchestration.py`). The run time,
the planner prompt and the composed answer are not changed.

## Issue

### What happened

FAA-02, turn 3: "Export the summary and the underlying exceptions." Two sources were selected:
a flight operations table and its data dictionary. Turns 1 and 2 had prepared and calculated
the table twice and read the dictionary, and turn 3 was offered those results.

The turn ledger shows three planner calls:

1. The first plan left the dictionary unread, and the planner was told so (an observation).
2. The second plan was refused with `tabular_requirement_sources_invalid`.
3. The third plan got the same refusal (`repeated`), and planning ended on attempt 3 of 6.

The person saw "The plan could not connect its steps or validate their inputs and outputs."

The refused plans are not saved, but the refusal's log record fixes their shape. The export
step's `tabular_requirement` named one document, the table (`named_document_count` 1). One
plan step fed the export (`upstream_producer_count` 1), and it read one document, the
dictionary (`upstream_document_count` 1). So the table reached the export only through an
earlier turn's result (`named_and_read_count` 0).

### Root cause

`_validate_tabular_composition_requirements` worked out which documents reach a compose step
from this plan's own steps only (`_tabular_upstream_producers`). Other parts of the system
already counted earlier results:

- the source coverage note (`effective_plan_document_ids(result_documents)`);
- the Word provenance rule (`input_producer_facts(result_producers)`);
- the calculation rule from 1.0.86 (`earlier_calculation_record_inputs`);
- the run time (`validate_tabular_requirement_readers`), which credits every reader's lineage.

So "export what you already calculated" was refused at planning, although the run would have
accepted it. The correction then told the planner to "bind a step that reads each document",
which it believed it had done by binding the earlier result. It returned the same plan.

The same narrowing was in every rule of that function: complete records (only this plan's
direct producers counted), calculation (one relate step of this plan), calculation answer (a
prepare step of this plan) and overview evidence. It was also in the server derivation that
narrows a requirement before validation (`_narrow_tabular_requirement`). That derivation cut
a document only an earlier result held from the requirement, and removed the requirement when
the step read only earlier results.

An edited plan was checked with no facts about earlier results at all (`validate_edited_plan`).

## Technical details

### One reading of where a step's inputs come from

`step_input_sources(step, steps_by_id, *, result_producers, result_documents,
selected_document_ids)` returns one record per input binding.

- **Which bindings:** those of the step itself (`direct`), and those of the plan steps it
  reads, followed through every producer except a compose step. A composed result is its
  text, not the tables behind it (the 0.261.524 rule).
- **What each record carries:**
  - `origin` (`plan_step` or `earlier_result`) and `source_key`;
  - the producer facts: `capability_id`, `native_operation`, `native_section`, `output_name`,
    `complete` and `producer_key`;
  - `document_ids`;
  - for a direct input, its name, `allow_partial` and `optional`.
- **Where the documents come from:**
  - for a plan step, its own documents (a search that names none reads the selected sources);
  - for an earlier result, the documents the server says it was made from. These already
    include everything behind it, so the result is not followed further.

`retained_result_producers(existing_results, result_details)` builds the earlier-result facts
in one place, for the planner and for plan editing. `producer_key` names the step attempt that
made a result, so the records, lineage and coverage of one earlier calculation read as one
calculation. `_result_detail` now records a native tabular step's `native_operation`
(`prepare` or `relate`), and the bounded details keep it, as they keep `native_section`.

### What reads it

| Rule or check | Earlier results now |
|---|---|
| `tabular_requirement_sources_invalid` | Documents of a non-compose earlier result reach the step |
| `tabular_complete_records_required` | A direct, complete `records` result of `tabular_analyze` or `tabular_merge`, bound with `allow_partial` false, covers its documents |
| `tabular_calculation_required` | The records, lineage and coverage of one earlier calculation answer alone when the plan has none of its own |
| `tabular_calculation_not_single` | Unchanged: this plan's calculation and an earlier one bound together are refused |
| `tabular_preparation_required` / `tabular_calculation_bundle_invalid` | An earlier complete preparation `context` and one earlier calculation bundle are accepted |
| Overview evidence and `tabular_complete_operation_required` | An earlier native tabular result counts |
| `tabular_requirement_required` | Unchanged trigger: only this plan's readers ask a step to declare a requirement; the documents it lists include earlier results' |
| `_narrow_tabular_requirement` | A document an earlier result holds is kept; the requirement is removed only when every input is composed text |
| Source coverage (`effective_plan_document_ids`) | Same documents as before, read through the same records |

Each rule credits an earlier result exactly where the run time already does. No plan that is
accepted today is refused.

### What a correction says

`tabular_requirement_sources_invalid` and `tabular_complete_records_required` now return
`earlier_results_holding_named_documents`. For each named document that does not reach the
step, it lists the offered earlier results that hold it and would satisfy the rule (bounded).
The correction text says to bind a plan step that reads the document or one of those results.
The refusal log adds `upstream_earlier_result_count`. `upstream_producer_count` still counts
this plan's steps only, as before.

### Plan editing

`validate_edited_plan` takes `result_alias_facts`, the reader a revised plan already uses. It
passes `result_producers` and `result_documents` to both plan checks, so an edited plan is
judged like a planned one.

### Files

- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/functions_orchestration_planner.py`
- `application/single_app/functions_orchestration_services.py`
- `application/single_app/functions_orchestration_plan_editing.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/config.py` (1.0.171)
- `functional_tests/test_orchestration_earlier_result_sources.py` (new)

## Validation

### Proof on the saved case

Turns 1 and 2 of FAA-02 were read back from the beta (read-only), with ids replaced. From them,
each offered result's documents were derived with the server's own function. Then each
turn-3 plan that fits the logged counts was run through the planner's derivation and both plan
checks:

| Turn 3 plan | 1.0.170 | 1.0.171 |
|---|---|---|
| Export binds turn 2's calculation (records, lineage, coverage), mode `complete_records` | Refused, counts 1/1/0/1 | Accepted |
| The same, mode `calculation` | Refused, counts 1/1/0/1 | Accepted |
| Export binds turn 2's records only, mode `complete_records` | Refused, counts 1/1/0/1 | Accepted |
| Export binds turn 2's answer and records | Refused, counts 1/1/0/1 | Accepted |
| Export binds only turn 2's composed answer | Refused, counts 1/1/0/1 | Refused, and the correction lists the ten calculation and preparation results that hold the table |

Every shape that fits the log gives 1.0.170 the exact counts run 22 recorded.

### Tests

`test_orchestration_earlier_result_sources.py` covers:

- the export of an earlier calculation in both modes, and the refusal without the server's facts;
- a composed answer not counted as its tables, with the holders listed;
- complete records from an earlier result, which must be complete with `allow_partial` false;
- one earlier calculation answering alone, and a split or incomplete bundle refused;
- a calculation answer from an earlier preparation and calculation;
- no new obligation to declare a requirement;
- the derivation keeping documents an earlier result holds;
- source coverage and the reading agreeing;
- the producer facts and the bounded details;
- the edited-plan checks receiving the facts.

The existing tests of these rules pass unchanged: run 6, 9, 10 and 18A findings, document and
contract recovery, source kinds, plan derivation and feedback, plan revision, V2 plan backend
and the planner goldens.

### Not in this fix

- **Saving a refused plan in the turn ledger.** The ledger keeps codes, not plans. Detail
  telemetry is to be on for run 23.
- **The stop after a repeated refusal (attempt 3 of 6).** With the reading fixed, the
  correction is true, so the stop rule is left as it is.
- **OIG-11 t2.** The earlier answer was not bound because the saved message carries the app's
  own notes, and the server binds selected answers only when no source is selected. That is a
  separate fix.

### Confirmed, not changed

A planning failure is saved on the user's message (`metadata.orchestration.planning_status`,
`planning_error`, `planning_error_code`, `planning_error_rule`). The V2 page shows it after a
reload, with the error code.
