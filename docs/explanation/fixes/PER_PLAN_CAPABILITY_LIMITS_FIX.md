# Per-Plan Capability Limits Fix

**Version: 1.0.209**

Fixed in version: **1.0.209**, recorded in `application/single_app/config.py`.

## Issue

Most orchestration capabilities had a fixed count of steps one plan may hold (`max_per_plan`,
from 1 to 4), on top of the plan's own step budget and run time limit. For a capability that only
reads, searches, inspects, calculates, merges or composes, the count bounded nothing the step budget
and run time did not already bound, and it stopped real work: one calculation is two
`tabular_analyze` steps, so a limit of two allowed one calculation per plan, and run 23's TRIB-10
work over 17 tables had no chat path at all (1.0.208 lifted that one). The person asked: "why any
limit beyond the step limit?"

## Root cause

The counts were set per capability when each was added, as a guard on cost, and were never
revisited once the plan gained a step budget, a run time limit and per-step resource bounds.

## Technical details

### Every per-plan count, before and after

| Capability | Before | After | Why |
|---|---|---|---|
| `document_inspect` | 4 | none | reads one document |
| `document_search` | 3 | none | searches the request's sources |
| `document_analyze` | 2 | none | reads documents; each step keeps its administrator document limit |
| `document_compare` | 1 | none | reads documents; each step keeps its document limit |
| `tabular_analyze` | 2 (none from 1.0.208) | none | calculates; bounded by rows, bytes, preparation, memory and time |
| `tabular_inspect` | 2 | none | inspects tables; each step keeps its document limit |
| `tabular_merge` | 2 | none | merges into a kept result; each step keeps its document and row limits |
| `document_merge` | 2 | none | merges into a kept file; each step keeps its document limit |
| `web_search` | 2 | none | reads the web |
| `url_fetch` | 1 | none | reads one page |
| `deep_research` | 1 | none | reads the web; its own run has a time limit |
| `workflow_results` | 2 | none | reads saved workflow results; each read stays unique |
| `conversation_search` | 2 | none | searches the person's conversations |
| `conversation_read` | 2 | none | reads selected conversations |
| `compose`, `agent_invoke`, `action_invoke`, `render_file`, `document_create_from_reference`, `document_refresh` | none | none | unchanged |
| `generate_image` | 4 | **4, kept** | each image is a generation the person pays for and sees on the plan card |
| `workflow_propose` | 1 | **1, kept** | each step proposes a workflow the person decides on |
| `workflow_run` | 3 | **3, kept** | each step starts a saved workflow, work outside this conversation |
| `workflow_handoff` | 1 | **1, kept** | a hand-off is one run outside this conversation that the person accepts |
| `conversation_send` | 1 | **1, kept** | each step posts into another conversation |

The resource bounds that exist per step stay and are what is enforced: the document limits of the
document actions (with their measure in the refusal), a calculation's rows, bytes, preparation,
memory and time (returned as a typed `calculation_bound` observation since 1.0.208), and each
model call's own token budget.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_registry.py` | 13 counts removed, each with its reason; the 5 kept counts say why. `WORKFLOW_RESULTS_MAX_PER_PLAN` is gone. |
| `functions_orchestration_workflow_results.py` | Its own count of reads per plan is removed; a read must still be unique. |
| `functions_orchestration_planner.py` | The workflow results instructions and correction no longer state a count. |
| `functions_orchestration_schema.py` | A per-step document refusal states a capability's per-plan count only when one exists. |
| `functions_orchestration_checkpoints.py` | A step's checkpoint fingerprint holds its capability's per-plan count. `CHECKPOINT_RECORDED_MAX_PER_PLAN` keeps the count each capability had when fingerprints were recorded, for every count removed in 1.0.208 and 1.0.209, so a turn saved before the upgrade (one waiting on a background result, say) still matches its step instead of failing recovery as changed. |
| `functional_tests/cosmos_response_boundaries.json` | The source review of the saved-results module's two Cosmos owners (`_point_read`, `_query_runs`) is renewed: their own code is unchanged, and only the module's fingerprint moved when its count check was removed. |

What else reads `max_per_plan`, checked: the step checkpoint's capability binding (changes with the
registry, as any registry change does), the planner's capability projection (goldens recaptured),
the deliverables for images and workflow proposals (their counts are kept), and the hand-off
admission's chat capacity, which is now `document_analyze`'s per-step limit times the plan's step
budget (3 x 8 = 24 narrative documents by default).

## Validation

### One plan, several calculations (run 23 tables)

Three calculations in one plan, over TRIB-10's 17 tables, TRE-14's 10 and 14 others, prepared and
calculated locally:

| Calculation | Tables | Rows | Preparation, keys only | Preparation, every column | Engine |
|---|---|---|---|---|---|
| 1 | 17 | 169 | 58 KB (59%) | 97.5 KB after 70 value lists give way | 0.03 s |
| 2 | 10 | 152 | 47 KB (48%) | 91 KB (93%) | 0.03 s |
| 3 | 14 | 133 | 31 KB (32%) | 59 KB (60%) | 0.02 s |
| All three | 41 | 454 | | | 0.26 to 0.31 s in total |

With every column asked for, the 41 tables are over the 96 KB preparation bound in one calculation
(209 KB after value lists give way) but fit as three. A plan of three calculations (six
`tabular_analyze` steps and one compose step, 7 of the default 8 steps) is accepted; before 1.0.208
it was refused as `result_step_limit`.

### Tests

- `functional_tests/test_orchestration_per_plan_limits.py` (new): exactly the five kept
  capabilities have a count, each with its reason in the registry; every reading or computing
  capability has none, in the registry and in the planner's projection.
- Updated: the agent-limit, research-selection, workflow-results and hand-off admission tests.
- Planner goldens recaptured through pytest.
