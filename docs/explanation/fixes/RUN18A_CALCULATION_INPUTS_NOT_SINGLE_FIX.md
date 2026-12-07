# Run 18A: An Answer Given Two Calculations Of The Same Sources

## Issue

In test run 18A (build 1.0.64, 7 December 2026), one turn ended with no answer. Its three attempts went like this:

1. The first attempt failed on a calculation rule (`calculation_rule_undefined`).
2. The planner revised the plan, and the answer step failed with `result_invalid`.
3. The planner revised it again, and the answer step failed the same way.

The reply said only "The operation did not produce the complete named results declared by the plan." Later turns of the same conversation answered.

## Root Cause

The saved runs and the telemetry show what the two revised plans did. Each one bound two calculations of the same ten sources into its answer step, which had `tabular_requirement.mode = "calculation"`:

- the plan's own new calculation step (`records`, `lineage`, `coverage`);
- an earlier turn's saved calculation of the same sources (`established_exception_records` and its lineage and coverage), bound by alias.

In calculation mode, an answer reads the records of exactly one calculation of its sources. At run time the answer step counted two complete calculation records covering every source and refused its inputs. The telemetry shows this: `execution_code: result_tabular_calculation_incomplete`, `validation_rule: calculation_not_single`, `calculation_input_count: 2`.

Two gaps let this happen:

- **The plan check saw only the plan's own steps.** Its calculation-mode rule counted relate producers among the plan's steps. A binding to an earlier result was invisible to it, though the planner already had the server's facts about each earlier result: what produced it and which documents it was made from.
- **The revision was not told why.** The answer step's failure was mapped to the generic `result_invalid` and its record kept no observation. The second revision saw only the generic text and bound the same two calculations again.

## Version

Fixed in **1.0.86**.

## Technical Details

### Files Modified

| File | Change |
|---|---|
| `functions_orchestration_schema.py` | `earlier_calculation_record_inputs` and the `tabular_calculation_not_single` plan rule; `result_documents` reaches the tabular composition check; failure codes `calculation_inputs_not_single` and `calculation_inputs_left_out`; `ANSWER_STATED_FAILURE_CODES` in `failure_explanation` |
| `functions_orchestration_result_runtime.py` | `calculation_not_single` names the inputs it counted (`qualifying_inputs`); `calculation_inputs_left_out`; observation codes |
| `functions_orchestration_composition.py` | The answer step's own failure code and observation for `calculation_not_single`; on the turn's last attempt (`context.final_attempt`), it leaves out the earlier calculation and answers partially |
| `functions_orchestration_executor.py` | A step record keeps the two new observation codes |
| `config.py` | Version 1.0.86 |

### The plan rule

`_validate_tabular_composition_requirements` takes `result_documents` alongside `result_producers`, and both planner paths pass it. In calculation mode, after the existing one-producer check, `earlier_calculation_record_inputs` lists the inputs bound to an earlier result that meets all of these:

- it was produced by `tabular_analyze`;
- its output is `records`;
- it is complete;
- it was made from every document in `tabular_requirement.document_ids`.

If any are listed, the plan is refused with `plan_arguments_invalid` / `tabular_calculation_not_single`. The planner corrects that code like the other tabular rules. Its feedback holds:

- `calculation_record_inputs_of_this_plan`, the plan's own calculation inputs;
- `earlier_calculation_record_inputs`, the earlier ones;
- a correction: bind one calculation's records, lineage and coverage, or use mode `complete_records` to set the two side by side.

Only the server's typed facts about each result are read. Nothing is read from names or text.

### The run-time failure

`validate_tabular_requirement_readers` adds `qualifying_inputs`, the answer step's own input names, to the `calculation_not_single` diagnostics. The run's log does not carry them, because they are the plan's own words.

The answer step maps that rule to `calculation_inputs_not_single`, with `repeats_on_retry`. The failure's text says the answer was given more than one calculation of the same sources. The step's result carries this observation:

```json
{"code": "calculation_inputs_not_single",
 "inputs": [{"input": "established_records", "reads": "earlier_result"},
            {"input": "calculation_records", "reads": "plan_step"}]}
```

The step record keeps it (`_recorded_observation_codes`), and the plan revision shows it to the planner with the failed step.

### The last attempt

The executor marks the turn's last attempt on the context before its steps run: `context.final_attempt = attempt_is_final(settings, attempt_index=...)`, from run 18A N2 (1.0.85). It is true on the attempt that reaches the round limit (`chat_orchestration_max_recovery_rounds`), and on every attempt when that limit is 0. The answer check reads the same mark. This fix adds no reading of its own.

On that attempt the answer step calls `calculation_inputs_left_out`. It returns the inputs to leave out only when both of these hold:

- exactly one counted input is bound to a step of this plan;
- every other counted input is an earlier result, from a different producer.

Every input that reads such an earlier producer is left out, including its lineage and coverage. The requirement is then checked again on what remains, and the answer is written from that.

The step ends `partial`, with this limitation, failure and observation:

- limitation `calculation_inputs_left_out`;
- failure `calculation_inputs_left_out`;
- observation `{"code": "calculation_inputs_left_out", "inputs_left_out": [...]}`.

The run delivers the answer. `failure_explanation` adds the message of any failure in `ANSWER_STATED_FAILURE_CODES` after the usual partial-answer note. So the reply says this answer used this request's own calculation, and an earlier answer's calculation of the same sources was left out.

Every other case still fails, for example two calculations of the plan itself, or an attempt that another can follow.

### Relation to other run 18 changes

- **PR 2110 (1.0.81, calculation rule statements).** It changes how a calculation's rule statements are checked and returned to their author, and their failure texts, in `functions_orchestration_native_results.py`, `functions_tabular_relational.py` and `functions_tabular_merge.py`. That is the first attempt's `calculation_rule_undefined`. This fix covers what followed: the answer step's inputs in the revised plans. The two changes touch no common file.
- **Run 18A N2 (1.0.85, the last attempt delivers when only the answer check failed).** It also delivers on a turn's last attempt, for a different failure (the answer check). Both now read one mark, `context.final_attempt`. Before N2 merged, this fix had its own reading (`no_revision_follows`), which also counted every attempt as the last while the reactive loop or plan revision was off. It was folded into N2's when Development took N2: with the loop off, the person can start the next attempt by hand, so an earlier attempt is not the last.

## Testing

`functional_tests/test_orchestration_run18a_calculation_inputs.py` checks these cases:

- A plan with an earlier calculation of every source beside its own is refused, through the direct check and through `validate_plan_requirements`. The finding names both inputs. A plan without the earlier result stands, and so does one whose earlier result covers only part of the sources or is not complete.
- The run-time rule names the inputs it counted, and the log fields do not carry them.
- `calculation_inputs_left_out` returns the earlier calculation's inputs and nothing in the other cases.
- The answer step reads the executor's last-attempt mark and computes none of its own.
- The reply's note adds the left-out statement, and other causes keep the one sentence.
- The answer step on an attempt a revision can follow fails with `calculation_inputs_not_single` and the observation.
- The answer step on the last attempt is checked again without the earlier input, answers partially and states what it left out.

## Validation

| | Before | After |
|---|---|---|
| Plan binding an earlier calculation beside its own | Accepted, then refused at run time | Refused at planning with a finding that names both inputs |
| Answer step refused for two calculations | `result_invalid`, generic text, no observation | `calculation_inputs_not_single`, plain text, observation for the revision |
| Same refusal on the last attempt | No answer | Answer from the plan's own calculation, with a note saying the earlier one was left out |
