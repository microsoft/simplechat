# Chat's Auxiliary Model Calls Work on Reasoning Models Fix

Version: 1.0.159
Fixed in: 1.0.159

## Issue

Besides the answer, the chat route makes three short model calls:

- **History-only check** (`assess_history_only_answerability`): it decides whether earlier
  grounded turns already answer a follow-up, so document search can be skipped. It sent
  `max_tokens=180` and `temperature=0`. Reasoning models (GPT-5 family, o-series) reject
  both. The error was caught and logged as `[HISTORY_FALLBACK] History-only sufficiency
  assessment failed`, so on those models the shortcut never worked and every such
  follow-up searched again.
- **Search-query summary**: it rewrites a follow-up into a search query from the recent
  turns. It sent `max_tokens=100`, which reasoning models reject. The query then fell back
  to the bare message.
- **Older-history summary** (`build_conversation_history_segments`): it decided whether the
  model was a reasoning model by deployment-name prefix (`gpt-5`, `o1`, `o3`, `o4`). Admins
  choose deployment names, so a deployment called, say, `team-chat` was treated as a
  non-reasoning model. The call then failed and was retried blind.

## Root cause

Each call chose its own length and temperature parameters, and none used the app's model
capability lookup. On reasoning models, `max_completion_tokens` also covers hidden
reasoning. A cap sized only for the visible reply (180 or 400 tokens) can therefore be used
up before any text appears, and the call returns empty after a slower round trip.

## Technical details

### Files modified

- `route_backend_chats.py`:
  - new `create_auxiliary_completion(create_callable, *, model, model_name, messages,
    output_tokens, temperature=None)`. All three calls go through it.
    - `functions_model_capabilities.is_reasoning_model(model_name)` decides; deployment
      names are not read.
    - A reasoning model gets `max_completion_tokens` = the call's output budget plus
      `AUXILIARY_REASONING_TOKEN_ALLOWANCE` (2,048). It gets no `temperature`. It gets
      the lowest reasoning effort its allowlisted policy accepts, through
      `model_endpoint_clients.create_completion_with_reasoning`. That helper drops the
      effort once if the provider rejects it.
    - Other models keep `max_tokens` and the requested temperature.
  - `assess_history_only_answerability` takes a keyword `model_name`.
  - `build_conversation_history_segments` takes `gpt_reasoning_model_name`. Both receive
    the route's canonical model name (`modelName` from the model record, else the
    deployment).
  - The name-prefix check and its blind retry are removed.
- `functions_model_capabilities.py`: new `lowest_reasoning_effort(model_name)`. It returns
  the lowest effort in the model's catalog policy, or `None` when the policy is unknown.
  For example: `none` for gpt-5.1, `minimal` for gpt-5, `low` for o3-mini and o4-mini.

### Tests

`functional_tests/test_chat_auxiliary_model_calls_reasoning.py`:

- runs the helper against the real capability lookup and reasoning-effort path for five
  reasoning models and four others;
- shows that an admin-named deployment of gpt-5.1 is still treated as a reasoning model;
- scans the route for any other fixed `max_tokens`, `max_completion_tokens` or
  `temperature` argument, and for the old name-prefix check.

## Impact

- On reasoning models, follow-ups answerable from earlier grounded turns skip document
  search again.
- Search-query rewriting and older-history summaries return text.
- Non-reasoning models send exactly the parameters they sent before.

## Validation

| Model | Before | After |
|---|---|---|
| gpt-5.1 deployment named `team-chat` | `max_tokens` + `temperature`, rejected | `max_completion_tokens=2228`, `reasoning_effort=none` |
| o4-mini | rejected | `max_completion_tokens=2228`, `reasoning_effort=low` |
| gpt-4o | `max_tokens=180`, `temperature=0` | unchanged |

New test: 14 passed.
