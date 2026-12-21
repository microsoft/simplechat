# Calculation Resource Bounds and Hand-off Admission Fix

**Version: 1.0.208**

Fixed in version: **1.0.208**, recorded in `application/single_app/config.py`.

## Issue

A chat calculation over more than 10 tables was refused, and the refusal sent the work to an
unattended workflow that could not deliver it.

In run 23 of the orchestration test set, TRIB-10 asked for a monthly review over 19 selected
documents (17 tables), and then for a council PDF, an internal Word memo, a project CSV and a
review agenda. Both turns went the same way, as the saved turn ledgers show:

1. The planner put the 17 tables in one calculation.
2. The plan rules refused it with `plan_budget_exceeded` / `plan_document_budget`, feedback
   "documents the step names: 17, documents one calculation may read: 10", and a correction that
   said "Reduce the plan, or hand the work off with one workflow_handoff step."
3. The planner could not reduce it: one calculation is two `tabular_analyze` steps (prepare and
   relate) and a plan could hold two, so one plan could hold one calculation. Its saved plan says
   so: "cannot fit the two-step tabular-analysis limit".
4. It handed the work off. A hand-off returns one written report and makes no files, so none of
   the four files could ever have been made, and the reply said only "Prepared a one-time workflow
   for this request."

## Root cause

- **The calculation's table limit was another action's setting.** Calculations reused
  `tabular_merge_limits(settings).max_sources`, the administrator's **Merge** document limit for
  chat (10 by default), as a count of the tables one calculation may read: in the plan rule for
  `relate`, in the preparation step, in the direct relational step and in the engine.
- **The count protected nothing.** Measured on the run's own tables (below), 41 tables load and
  calculate in 0.04 seconds against 0.02 seconds for 10. What does bound a calculation is the
  96 KB preparation, then rows, memory and time, and those already existed.
- **A passed bound returned no facts.** The preparation's 96 KB bound failed as
  `native_relational_limit` ("exceeds its processing limits") with no measure and no table.
- **A per-step limit named hand-off as its way out**, and a per-capability limit named neither
  the capability nor its count.
- **Hand-off was offered as an escape, not admitted on facts.** Nothing checked that the work
  could not be done in chat, or that the person wanted it done later.

## Technical details

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_merge.py` | `tabular_calculation_limits(settings)`: the Merge **row** limit, byte and column bounds, and the program schema's 100-dataset bound; no table count. |
| `functions_orchestration_native_results.py` | The preparation, prepared relational and direct relational steps use it; their count refusals are gone. `CalculationBoundError` and `calculation_bound_observation`: a passed preparation bound fails as `calculation_bound_passed` with a typed observation for the planner. |
| `functions_tabular_merge.py` | `calculation_context_too_large` carries the bound, limit and measure; `prepared_table_parts`. |
| `functions_orchestration_failures.py` | The `calculation_bound_passed` message. |
| `functions_orchestration_schema.py` | The `relate` document-count rule is removed. A per-step document refusal is `document_limit_exceeded` with its measure and never names hand-off. A per-capability limit is `capability_step_limit` with the capability, its count and its limit. The plan intent keeps `delivery`. |
| `functions_orchestration_registry.py` | `tabular_analyze` has no per-plan step limit. |
| `functions_orchestration_planner.py` | The correction for `capability_step_limit` and for `handoff_work_fits_chat`; `intent.delivery` in the plan shape; a plan-wide step budget passed in a turn is recorded for the admission. |
| `functions_orchestration_workflow_handoffs.py` | `handoff_admission`; the `handoff_work_fits_chat` rule and reason; the ready reply says what the run covers and delivers. |
| `functions_orchestration_workflow_context.py` | Each hand-off document's kind (table or narrative) from the server's own table format rule, in the hand-off context's `document_kinds`. |
| `functions_orchestration_plan_successor.py` | A revised plan keeps the approved plan's `delivery`. |

### The bound's facts

```json
{
  "code": "calculation_bound",
  "bound": "preparation_bytes",
  "limit": 98304,
  "measure": 109793,
  "tables": 17,
  "by_table": [
    {"dataset": "receipts", "bytes": 15310, "rows": 18, "context_column_bytes": 9120,
     "column_values_bytes": 5400, "key_profile_bytes": 310}
  ]
}
```

`bound` is `preparation_bytes` (all tables), `table_preparation_bytes` (one table) or
`table_context_values_bytes` (one table's context column cells while it is read). Up to 20 of the
largest tables are listed. The failure repeats on the same inputs, so the next attempt is the
planner's revision, which is given the observation. Row, memory, work and time bounds of the
program were already findings for the calculation's author and are unchanged.

### Hand-off admission

A `workflow_handoff` step is accepted when one of these holds, and refused as
`workflow_handoff_invalid` / `handoff_work_fits_chat` with the facts otherwise:

| Fact | Source |
|---|---|
| `intent.delivery` is `later_or_unattended` | the plan's intent, which the planner states on every plan (`now` otherwise) |
| narrative documents named > `document_analyze` per-step limit x its per-plan limit, or a workspace search bound > 15 candidates | the hand-off's own blueprint and the server's limits |
| the plan-wide step budget was passed earlier in this turn | the planner's own refusal, recorded on the turn's hand-off context |

Tables have no count bound after this fix, so they never make a hand-off necessary by their
number. `delivery` is on the plan intent, not the request resolver, because the resolver does not
run on a conversation's first turn when there is no history or saved memory. Since the planner
then states the fact that admits its own hand-off, the value is held to what it says:

- it is one of two closed values (`plan_intent_invalid` / `delivery_invalid` otherwise); a plan
  that states none reads as `now`, the value that admits nothing by itself;
- `later_or_unattended` requires a `workflow_handoff`, `workflow_propose` or `workflow_run` step
  (`delivery_inconsistent`);
- a revised plan keeps the approved plan's value (`plan_revision_invalid` / `delivery_changed`), so
  a failed chat attempt cannot turn itself into an unattended run;
- the person approves it: the hand-off's reply, shown with its card before acceptance, says the run
  goes on without them and delivers one written report and no files.

The ready reply now says, for example: "Prepared a one-time workflow for this request. It reviews
19 documents. Once you approve it, it runs on its own and posts one written report in this chat
when it finishes. It does not make files. Nothing runs until you approve it on the hand-off card."

## Validation

### Measurements

Run 23's real tables, read through the document download route and run locally through
`prepare_tabular_source_context`, `withdraw_text_column_listings` and
`calculate_relational_sources`. "Keys only" asks one key profile per table; "every column" asks
every column as a context column, as the planner wrote TRE-14's real preparation request.

| Tables | Rows | Source | Before | Preparation, keys only | Preparation, every column | Engine |
|---|---|---|---|---|---|---|
| 10 (TRE-14) | 152 | 46.5 KB | ran | 46.8 KB (48%) | 91.4 KB (93%) | 0.02 s |
| 15 | 154 | 47.3 KB | refused by count | 51.7 KB (53%) | 98.25 KB (99.9%) | 0.02 s |
| 17 (TRIB-10) | 169 | 52.3 KB | refused by count | 58.1 KB (59%) | 109.8 KB, 97.5 KB after 70 value lists give way | 0.02 s |
| 20 | 218 | 63.5 KB | refused by count | 71.7 KB (73%) | 108 KB after lists give way: over | 0.02 s |
| 27 | 321 | 98.9 KB | refused by count | 98.0 KB after 12 lists give way | over | 0.03 s |
| 34 | 432 | 117 KB | refused by count | 98.2 KB after 95 lists give way | over | 0.04 s |
| 41 | 454 | 123 KB | refused by count | 97.6 KB after 163 lists give way | over | 0.04 s |

The 17 tables with every row repeated: 1,690 rows, 0.14 s; 16,900 rows, 1.3 s; 84,500 rows, 6.6 s;
253,500 rows (76 MB), stopped on the memory bound at 14.6 s.

### Saved data

| Input | Before | After |
|---|---|---|
| A 17-table calculation plan (rebuilt from TRE-14's saved prepare and relate steps with TRIB-10's 17 tables; the refused plans themselves are not saved) | refused, `plan_budget_exceeded` / `plan_document_budget`, `{17, 10}`: the code, rule and numbers in both saved ledgers | accepted |
| Two calculations (9 and 8 tables) in one plan | refused, `result_step_limit`, no feedback | accepted |
| TRIB-10's two saved hand-off plans (19 documents: 17 tables, 2 narrative; delivery now) | accepted | refused, `handoff_work_fits_chat`, with the counts and the chat capacity (6 narrative documents; 24 from 1.0.209, when `document_analyze` lost its per-plan count) |

### Tests

- `functional_tests/test_orchestration_calculation_bounds_and_handoff_admission.py` (new).
- Existing plan-rule, hand-off and calculation tests updated where they asserted the removed rule
  or the old reply, and the planner goldens recaptured (the `tabular_analyze` limit and the intent
  shape are in the planner payload).

### Not covered here

- A calculation that reads another calculation's kept records (true staging), and deriving the
  96 KB preparation bound from the author model's input budget: a later change.
- A hand-off that makes files: a feature of its own.
- Run time as an admission fact: a turn whose earlier attempt ended on the run time limit does not
  yet admit a hand-off.
