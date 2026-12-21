# Plan Reply Context Ring Fix

**Version:** 0.261.536

## Issue

Some conversations showed no context ring in the V2 chat header or composer, and no Context tab. All other conversations showed it once opened. It was first reported against pinned conversations.

## Root Cause

Pinning had nothing to do with it. The ring reads the size of the latest reply's request: the provider's `token_usage.prompt_tokens` for one request, or the server's `history_context.context_usage` estimate. A reply produced by an orchestration plan has neither. Its `token_usage` is the sum of planning, every step and the answer, which is spend and not a request size, so `readContextUsage` skipped plan replies by design. A conversation made only of plan replies therefore had nothing to show. The reported pinned conversation was one: two plan replies with 1.26M and 1.40M summed prompt tokens and no request size.

## Technical Details

### Files Modified

- `application/single_app/functions_orchestration_usage.py`: `ANSWER_COMPOSE_STAGE` names the stage of the request that writes a plan's answer. `answer_context_fill(model, usage, limit)` returns `{model, peak_request, limit, percent}` from that request's provider count, or `None` when there is no count.
- `application/single_app/functions_orchestration_composition.py`: both compose calls use `ANSWER_COMPOSE_STAGE`.
- `application/single_app/functions_orchestration_execution.py`: the harness `invoke_prompt` records the fill of each compose request, so the last one, which wrote the saved answer, is the one kept. Finalize saves it on the reply as `metadata.context_fill`.
- `application/v2_ui/src/lib/contextUsage.ts`: for a plan reply, `replyUsage` reads `metadata.context_fill` as a measured single request against its own model's limit. It never reads the summed counts. `ContextUsageView.plan` marks such a view.
- `application/v2_ui/src/components/chat/ContextUsage.tsx`: for a plan reply, the By type view explains that the size is the request that wrote the answer, which has no breakdown.

### Why The Compose Request

That request carries the conversation and the steps' results, so it is the plan's counterpart of an ordinary reply's request. A step's fullest request is a different measure: one step might read a large document while the conversation stays small. That figure is already shown per step in the plan drawer (`context_fill` on step records), and using it for the ring would warn that the conversation was full when it was not.

### Limitations

Plan replies saved before 0.261.536 have no `context_fill`, so a conversation made only of those still shows no ring until its next plan reply. A plan that resumes a completeness check from a saved result makes no new compose request and records no fill. From 1.0.334 the fill is saved on the answer step's record and carried to an attempt that reuses the step, and it is recorded when Auto routing gives the answer step its own model; see `PLAN_REPLY_CONTEXT_FILL_RECORD_FIX.md`.

## Validation

- `functional_tests/test_orchestration_plan_reply_context_fill.py`: the fill comes from the provider's input count and is `None` without one. The compose stage is a single constant. The fill is recorded on compose requests and saved before the reply document is built. The V2 reader and view handle it.
- `functional_tests/test_v2_context_usage_logic.mjs`: a plan-only conversation now yields a ring when the plan recorded a fill, the latest sized reply wins whether or not it came from a plan, summed counts are never used as a size, and plans without a fill behave as before.
- Before: the reported plan-only conversation showed no ring. After: new plan replies show the ring at the compose request's share of the answer model's limit.
