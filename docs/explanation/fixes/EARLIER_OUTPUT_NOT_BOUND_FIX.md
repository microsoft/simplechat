# A Follow-Up That Changes an Earlier Output Binds It

Version: **1.0.230**
Fixed in version: **1.0.230**

## Issue

A follow-up that changes something an earlier turn showed could be planned with nothing to
change. In run 24, USFS-03 turn 4 ("label the whole plan") ran the map action with `inputs: {}`.
The action was told in words to update the existing map and was given nothing to update, so it
drew a new map with one marker and no areas or paths. In run 23 the same turn's plan bound an
earlier result and redrew the whole map.

## Root Cause

- The map's content was kept: an action step retains its function calls and their results as
  its `prepared` result, and the next turn is offered that result. What was missing was the fact.
  The planner was told the result was `produced_by: action_invoke`, `output_name: prepared`, and
  nothing marked it as the map the person was shown, said which action made it, or said what it
  was drawn from. Run 24's turn 4 planner was offered every result of turns 1 to 3, five from
  turn 3 alone, with nothing to tell them apart.
- The run ledger the planner reads listed rendered files, but no map, chart, image or operation,
  and nothing about what anything was made from.
- The turn ledger's `artifact` field was defined and never written.
- No rule tied a step that uses an earlier output's maker to that output.

Why run 24's planner chose differently from run 23's is not in the saved data: the planner's
prompt and the offered aliases are not saved.

## Version

Fixed in **1.0.230**.

## Technical Details

### Files modified

| File | Change |
| --- | --- |
| `functions_orchestration_shown_outputs.py` (new) | `CAPABILITY_SHOWN_OUTPUTS` (one row per capability), `RENDER_TYPE_KINDS`, `step_shown_outputs`, `step_maker`, `step_made_from`, `earlier_output_facts`, `run_shown_outputs` |
| `functions_orchestration_executor.py` | The step record keeps `shown_outputs` for a completed step; the turn ledger gets `output_made` and `output_made_from` entries |
| `functions_orchestration_turn_ledger.py` | `producer_run_id` in the vocabulary; `output_count` in the summary; output entries are not counted as told |
| `functions_orchestration_services.py` | `_result_detail` adds `made_by`, `shown_outputs`, `made_from`, `rendered_as`; compaction keeps them |
| `functions_orchestration_context.py` | The run ledger's `artifacts` list non-file outputs with the result that holds each and its sources |
| `functions_orchestration_schema.py` | `retained_result_producers` carries maker and lineage; the rule `validate_earlier_output_bindings` (`earlier_output_not_bound`) runs in `validate_plan_requirements` |
| `functions_orchestration_planner.py` | The contract describes the four members and states the binding rule |
| `config.py` | 1.0.230 |

### The design

1. **One table.** Every registry capability has a row. `action_invoke` and `agent_invoke` read
   outputs from their tool results (`render_type` `azure_maps_openlayers` is a map,
   `shared_map_change` a shared map change, a chart block a chart, operation receipts an
   operation); `generate_image` from its image result; `render_file` from its committed files.
   Every other capability shows nothing a later turn changes in place: a compose answer is
   already marked `shown_to_the_user_as_an_answer`, and workflow results are never offered to a
   later plan. Tests fail when a capability or a tool render type is added without a row.
2. **Recording.** Kinds, digests and keys only, on the step record (`shown_outputs`) and in the
   turn ledger (`artifact`). Content stays where it was.
3. **Facts.** Flat optional members on each offered result, beside class 5's
   `read_by_shown_answers`: `made_by`, `shown_outputs`, `made_from`, `rendered_as`. Maker and
   lineage are read from the saved plan, so results saved before 1.0.230 have them; their kind
   is absent.
4. **The rule.** A step whose capability reads its inputs as context (an action or an agent) and
   whose maker made an offered earlier output must read that output or a result it was made
   from, directly or through any step of the plan. An output is a result whose recorded
   `shown_outputs` is not empty: an earlier document read by the same action is not one, and a
   result saved before 1.0.230 has no recorded kind, so it is not held either. It reads capability ids, the maker's typed
   argument, aliases and bindings, never the task's words. It holds only for outputs that are
   offered, so it can always be met. A step that makes something unrelated is refused once and
   then reads the earlier output as one more input.
5. **Not held to the rule:** image and file steps, whose inputs become the new output's content
   (a prompt, a file's rows), so binding an unrelated earlier output would put it into the new
   one. Their facts are still given. Workflow hand-off files are named on their turn, and are
   not offered to a later plan by design.

### Testing

- `functional_tests/test_orchestration_earlier_output_binding.py` (20 tests): the table's
  completeness against the registry and against every `*_RENDER_TYPE` constant in the app; each
  reader; the step record; the turn ledger entries and counts; the facts and their compaction;
  results saved before this build; the run ledger; the rule (refused, admitted directly, through
  the lineage and through a plan step, an unrelated result, other makers, images, files, disabled
  steps, no offered output) and the rule inside `validate_plan_requirements`.
- `functional_tests/test_orchestration_run24_usfs03_outputs.py` (4 tests): the proof below.
- Updated: `test_orchestration_turn_ledger.py` (summary gains `output_count`), the five planner
  goldens (prompt text and log-site line numbers), and the Cosmos boundary inventory (module
  fingerprints of `functions_orchestration_context.py` and `functions_orchestration_turn_ledger.py`;
  no owner body changed).

### Impact

- A later turn that changes a map, chart or operation an action or agent made now starts from
  it, or from what it was made from.
- One extra planner correction when the same action or agent is used for something unrelated to
  its earlier output.
- No content is stored that was not stored before.

## Validation

### Proof on the saved run 24 and run 23 conversations

The saved plans of USFS-03 in both runs (steps, capabilities, typed arguments, bindings,
declared outputs) and the typed results of the map calls were read read-only and scrubbed into
`functional_tests/run24_usfs03_earlier_outputs.json`.

| | Before | After |
| --- | --- | --- |
| Run 24 turn 4 facts for turn 3's map result | `produced_by: action_invoke`, `output_name: prepared` | adds `made_by: {action_ref}`, `shown_outputs: ["map"]`, `made_from: [turn 3 report]`; the run ledger's turn 3 entry lists the map, its result and its source |
| Run 24 turn 4 saved plan (map action, no inputs) | Admitted; drew one marker | Refused, `earlier_output_not_bound`; the finding names turn 3's map result and the report it was drawn from |
| Run 23 turn 4 saved plan, bound to turn 3's map result | Admitted | Admitted |
| Run 23 turn 4 saved plan, if bound to turn 2's answer | Admitted | Refused: that answer is neither the map nor what it was drawn from |

Run 23's saved alias cannot be read back to its producer (the read routes return no result
references). Its input name and the plan's assumption point at turn 3's map result; both readings
are in the test.

### Not covered

- Run 24 turn 3's missing Track E: no map existed before turn 3, so nothing bound it. Whether the
  source supports Track E was not checked.
- Why run 24's planner bound nothing: not in the saved data.
