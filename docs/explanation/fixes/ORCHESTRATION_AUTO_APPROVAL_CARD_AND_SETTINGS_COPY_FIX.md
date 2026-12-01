# Second 30 November 2026 Run: Approval Card, Settings Copy, and Two Planner Findings

Version: 0.261.509
Fixed in: 0.261.509

## Issue

Four faults seen in the second 40-case test run on 30 November 2026.

| Finding | Evidence |
| --- | --- |
| A plan showed Cancel, Review and Approve although approval was set to Auto | The card stayed until the run was picked up by the page. Pressing Approve returned `409 already_run` ("This plan has already been run.") |
| Reading a run returned a server error once | `GET /api/v2/orchestration/runs/<run id>` returned 500 with "OrderedDict mutated during iteration" |
| The planner asked the user for the column headers of two selected CSV files | Ten data files were selected. The planner was shown the columns of eight (`inspected_source_count` 8, `limited_source_count` 2) |
| Two turns could not be planned | Refused under `tabular_requirement_sources_incomplete` and `tabular_requirement_sources_invalid`. The second rule was also the most frequent planner correction in both runs that day (9 times each) |

## Root cause

**The approval card.** With attempts shown as one turn, the server starts an automatically
approved plan itself. The page receives the plan first and only later adopts the run the server
started. The plan card had three layouts: finished, running, and everything else, and
"everything else" was the approval layout. Between the plan arriving and the run being adopted
the card was in neither of the first two, so it asked for an approval nobody had to give.
Approve then asked the server to run a plan that was already running, which was refused, and
replaced the request that was following the turn.

**The server error.** A user settings document read from Cosmos DB is a `dict` subclass that
also carries the response headers. `copy.deepcopy` copies those headers too, and the headers
object is shared with the Cosmos client, which other requests change at the same time. When a
change landed during the copy, the copy failed. The check that runs before every request reads
the user's settings, so any request could fail this way.

**The eight-file limit.** Preparing the selected sources for planning read the structure of
at most eight tabular files and marked the rest "limited". The read was already bounded by
bytes, by time and by the size of what the planner is shown, so the count added nothing but
the gap. For the ninth file onwards the planner had a name and no columns.

**The two refusals.** Both rules compare the documents a `tabular_requirement` names with
the documents the steps feeding that compose step read. The refusal said which rule was
broken and not which documents. A planner told only the rule changed something else, and a
refusal seen twice in a turn ends it.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `application/v2_ui/src/components/chat/OrchestrationPlanCard.tsx` | Renders nothing while the server is starting an automatically approved plan. The signal is the saved question's `planning_status`, which the controller sets to `planning` for such a plan and `awaiting_review` for one that waits |
| `application/single_app/functions_settings.py` | `_clone_user_settings_doc` copies the document's own fields as a plain `dict`, without the response headers |
| `application/single_app/functions_orchestration_source_context.py` | No count of files. When the structure of every table does not fit the planner's context, sample rows are dropped first, then the structure of the last tables, each marked `limited` with reason `planning_context_budget`. Every selected file keeps its identity |
| `application/single_app/functions_orchestration_schema.py` | The two refusals carry feedback naming the documents: the ones the requirement names that no feeding step reads, or the ones a feeding step reads that the requirement leaves out |

A plan that does wait for the reader still shows its card: manual and timed approval, a plan
held by an edit, a plan that needs a fresh review, and a plan with a step that always waits
(starting a workflow, handing off to one, sending to another conversation).

## Validation

`functional_tests/test_orchestration_run6_findings.py` covers:

- a settings document that carries headers which cannot be copied is copied as a plain `dict`,
  independent of the document it came from;
- the card's guard sits after the running layout and before the approval buttons, renders
  nothing, and reads the status the controller sets.

- a refused tabular requirement names the documents, for both rules, and its code is one the
  planner is asked to correct.

`functional_tests/test_orchestration_selected_source_planning.py` covers twelve selected
tables all being inspected, and tables past the context budget keeping their identity and
saying why.

The front end type-checks. Not yet run through a deployed application, and the card change has
no browser test.
