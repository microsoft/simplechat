# "Run It Now" Answer Without an Unavailable Search Fix

**Version: 1.0.408**

Fixed in version: **1.0.408**, recorded in `application/single_app/config.py`.

## Issue

"Run it now." started the saved workflow, but the turn ended with no answer. The plan also searched
the web, and that search failed on all four attempts. The answer step read only the search, so it was
skipped every time as `dependency_unavailable`. (Run 26: WF-09.)

## Root cause

An answer may be written without a web search that stayed unavailable
(`answer_without_when_unavailable`, 1.0.89). Two rules kept that from applying here:

1. `unavailable_gather_answer_plan` gave no plan when the answer had no other input left. That is right
   for most plans, because there is nothing to answer from. A plan that started a saved workflow does
   have something: each answer is told what became of the run (`started_workflows`, 1.0.313).
2. Only a failure that passes, such as an outage, counted as unavailable. A search the provider
   refuses to run (`provider_request_refused`) did not.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `functions_orchestration_schema.py` | `unavailable_gather_answer_plan` keeps an answer step left with no inputs when a completed step started a saved workflow (`completed_workflow_run`). |
| `functions_orchestration_recovery.py` | In such a plan, a search that failed with `provider_request_refused` counts as unavailable. |

Both rules read the step's capability, status and failure code. No text is read. The search is dropped
from the answer's inputs and dependencies, and the answer is told that it wasn't available. The
completed `workflow_run` step is reused, so the workflow isn't started again.

Unchanged: without a completed `workflow_run` step, an answer with nothing left to read has no such
plan, and a refused search is left to the planner, who may ask another way.

## Validation

`functional_tests/test_orchestration_run_now_answer_without_search.py` uses a plan of the same shape
with made-up names and text:

- The first attempt fails, the next completes with an answer that is given `started_workflows`, and the
  workflow is queued once. This is checked for an unavailable and for a refused search.
- The server chooses that plan by itself: after the second attempt for an unavailable search, and after
  the first for a refused one.
- Without a completed `workflow_run` step, there is no such plan.

Before the fix, the turn had no plan that answered. The search itself still fails; this fix is about
what the person is told.
