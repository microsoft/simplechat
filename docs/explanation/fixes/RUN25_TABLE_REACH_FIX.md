# The Documents That Reach an Answer Step Are Read the Same Way at Plan Time and Run Time

Version: 1.0.248
Fixed in: 1.0.248

Class 1 of run 25 (build 1.0.235): an answer step that could not pass its own table rule. The
plan rule and the run-time check disagreed about which documents reach a step, the step's failure
did not say so, and the rule that stops a repeated request did not recognize the repeat.

## Issue

OAGT-04 asked two agents to review a site plan and a resource table, then compared their reviews.
The plan read the document and the table, gave both to each agent, and gave the two reviews to the
answer step. Every step before the answer completed. The answer step failed on all four attempts,
before any model call, with "The operation did not produce the complete named results declared by
the plan". No result was missing.

| Attempt | Answer step | What the revision changed |
|---|---|---|
| 1 | refused | |
| 2 | refused | the instruction |
| 3 | refused | the instruction and the names of both inputs |
| 4 | refused | the instruction |

On each revision the planner's first reply dropped the table declaration. The plan rule refused
the reply and the planner put the declaration back.

## Root Cause

1. **Two readings of one fact.** At plan time `step_input_sources` follows a step's inputs through
   every producer except a composed answer, so the table behind the agents reached the answer step
   and `tabular_requirement_required` demanded that the step declare it. At run time
   `validate_tabular_requirement_readers` counted only the sources each direct input names itself.
   An agent or action result names none: what it was given is in its lineage, as `upstream`. The
   run refused what the plan rule had required.
2. **The refusal was not passed on.** The check raised `result_tabular_sources_incomplete`. The
   answer step logged that code and returned `result_invalid` with no facts.
3. **The repeat rule compared the whole request.** A reworded instruction or a renamed input made
   the request a different one, though neither changes whether the inputs meet the condition.

## Technical Details

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_registry.py` | `reach_follows`: the one stop rule (a composed answer is its text), below both modules that use it |
| `functions_orchestration_schema.py` | `step_input_sources` uses the rule |
| `functions_orchestration_result_runtime.py` | `_reached_document_ids` follows saved lineage by that rule; every refusal of the tabular check states a rule or its document ids; `answer_preparation_refusal` |
| `functions_orchestration_failures.py` | The observation `answer_preparation_refused` and the facts each code states; the failure's subject leaves input names out |
| `functions_orchestration_composition.py` | A refused answer step returns the observation, the contract's code and the subject |
| `functions_orchestration_executor.py` | The step record keeps the observation |
| `functions_orchestration_plan_successor.py` | `step_condition`; the repeat rule compares it |
| `config.py` | 1.0.248 |

### 1. One reading of what reaches a step

The run-time check follows each input's saved lineage upstream. It stops at a composed answer read
by a step of the plan, as plan time does. Inside an earlier turn's result every parent is followed,
because plan time counts every document such a result was made from. Lineage is read only while a
required document has not been reached, through the same authorized reads, and at most
`MAX_LINEAGE_RESULTS` results.

The modes that need complete records or a calculation still read direct inputs only, as their plan
rules do. A requirement that names a document no input was made from is refused as before.

### 2. A refusal is the step's observation

A contract refusal while an answer step's inputs are resolved and checked is kept on the step's
record:

| Field | Meaning |
|---|---|
| `code` | `answer_preparation_refused` |
| `execution_code` | The contract's closed code |
| `required_document_ids`, `covered_document_ids`, `document_ids_not_reached` | For sources that do not reach the step |
| `document_ids_with_complete_records`, `document_ids_without_complete_records` | For records that are not complete |
| `rule` | Which condition of a preparation or calculation was not met |
| `inputs_read` | Per input: an earlier result or a plan step, its capability, output and completeness |
| `input_names` | The step's own names for its inputs |

The failure carries `execution_code` and a digest of the observation without the input names. The
planner reads the observation on the failed step. The log has the counts and no ids.
`calculation_inputs_not_single` keeps its own code and observation.

### 3. The repeat rule compares the refused condition

For an answer step refused this way, a revision is compared by what the check read: the tabular
requirement, and what each input reads, with no input names and no instruction. A step that would
meet the same condition is refused (`failed_request_repeated`, `same_condition_as`) with the
observation.

When the failure states that the same inputs fail the same way (`repeats_on_retry`), one failure is
enough. Every other failure is still counted twice.

## Testing

`functional_tests/test_orchestration_run25_table_reach.py`:

- Plan rule and run-time check give the same answer for a table read directly, behind one or two
  agents, behind an action, behind a composed answer, and behind an earlier turn's result.
- The contract codes are collected from the source of the preparation functions. Each has an
  observation, and none of the tabular check's codes is raised without facts.
- A refused step's record, log and subject.
- OAGT-04's saved attempts, scrubbed: attempt 1's plan passes the check and writes its answer. With
  the lineage walk turned off it is refused, the planner's context holds the code and the ids, and
  the saved plans of attempts 2, 3 and 4 are refused as the same condition.

## Impact

- An answer step that reads agent or action results made from a table is answered on the first
  attempt.
- `result_invalid` from an answer step now carries the contract's code, so two refusals with
  different codes are two failures to the repeat rule.

## Known Gaps

- **A search that returns nothing from a table it read.** Plan time counts the documents a search
  step is told to read. Run time counts the ones its result returned evidence from. A selected table
  that a search found nothing in can still be required in the declaration and then not reach the
  answer. It has not been seen in a run; the observation names it if it happens.
- **A changed step before the answer.** The condition includes what each step the answer reads asks.
  A revision that rewrites one of those steps is run again.

## Validation

| | Before | After |
|---|---|---|
| OAGT-04, saved plan of attempt 1 | Refused at run time | Answer written |
| What the planner is told about a refused answer step | `result_invalid` | The contract's code, the ids and what each input reads |
| OAGT-04, saved plan of attempt 2, if still refused | Run again | Returned to the planner |

The saved runs do not hold the results' manifests. The test keeps them with the code that writes
them. The next run through the application is the first on a live plan.
