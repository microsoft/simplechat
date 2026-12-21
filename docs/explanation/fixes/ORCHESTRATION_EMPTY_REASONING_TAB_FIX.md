# Orchestration Empty Reasoning Tab Fix (v1.0.271)

## Issue

Opening **Reasoning** under an orchestrated answer in the V2 chat always said "No reasoning steps
were recorded for this response", although the run had planned and completed several steps.

Fixed in version: **1.0.271**, tracked in `application/single_app/config.py`.

## Root cause

The tab reads `/api/conversations/<id>/messages/<id>/thoughts`, which returns what `ThoughtTracker`
saved. Regular chat and the workflow runner use that tracker. Orchestration streams progress events
of the same shape, and the header of `functions_orchestration_events.py` said the tracker saved
them, but no orchestration code ever called it.

The run's own record holds the same facts: the plan, and each step's status, summary and duration.
The tab did not read it.

## Technical details

### Files modified

- `application/v2_ui/src/lib/orchestrationReasoning.ts` (new) maps a saved run onto the entries
  `ThoughtsList` draws: one planning entry, then one entry per step in the Plan panel's order.
- `application/v2_ui/src/components/chat/MessageInspector.tsx` reads the run when no thoughts were
  recorded and the message names a run, and offers **Open the full plan**.
- `application/v2_ui/src/components/chat/OrchestrationPlanPanel.tsx` reads the run once more when
  another reader stored its copy first. `loadOrchestrationRecovery` returns nothing in that case,
  which the panel reported as "This run did not keep a plan."
- `application/v2_ui/src/lib/orchestrationPlan.ts` now holds the step status labels, so the Plan
  panel and the tab use the same words.
- `application/single_app/functions_orchestration_events.py` header corrected.

### Why the run, not new thoughts

Saving the streamed events would store the same facts twice, add Cosmos writes to every run, and
leave earlier answers empty. Reading the run adds no storage and covers every answer whose run is
still saved.

### Access

No route changed. The tab uses `GET /api/v2/orchestration/runs/<run_id>` and its `/steps` route, the
two the Plan panel uses, so ownership checks and the hiding of summaries for a removed reply apply
unchanged. A run the reader cannot open shows "The saved run behind this response is not available
to you." With `enable_thoughts` off, the run is not read.

### Limitations

- Conversation exports still take reasoning steps from saved thoughts, so they list none for
  orchestrated answers.
- Run notices, such as a saved-memory warning, are shown only until the page is reloaded.

## Validation

- `functional_tests/test_v2_orchestration_reasoning_steps.mjs`: the mapping, unfinished steps, a run
  without a plan, and the read's success, not-found and failure paths.
- `ui_tests/test_v2_orchestration_reasoning_tab.py`: the real tab in a browser, opening the full
  plan, the unavailable run, and the three cases where the run must not be read.

| | Before | After |
|---|---|---|
| Orchestrated answer | "No reasoning steps were recorded" | Planning and every step, with outcomes |
| Reasoning capture off | Says capture is off | Unchanged |
| Regular chat answer | Recorded steps | Unchanged |
