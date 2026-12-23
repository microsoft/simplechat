# A "Nothing Found" State for Tool Calls

Version: 1.0.405
Implemented in: 1.0.330
Depends on: the typed "not found" result (1.0.316, `NOT_FOUND_RESULT_ALL_ROUTES_FIX.md`) and the one
rule for action errors (1.0.329, `PLUGIN_ERROR_RESULT_ONE_RULE_FIX.md`)

## Overview

A service can answer a read with "not found": the search matched nothing, or the file or record does
not exist. Since 1.0.316 that is an answer, not a failed call. Each list of tool calls read only
whether the call succeeded, so it showed such a call like one that returned data.

The call now has a state of its own, **Searched: nothing returned** (**Nothing found** before 1.0.405), beside **Tool call succeeded** and **Tool call
failed**.

## Technical specifications

### One typed field, set once

`PluginInvocation.outcome` is `returned`, `not_found` or `failed`, the constants of
`functions_call_outcomes.py`. `log_plugin_invocation` sets it with `call_outcome` when it records the
call. Everything after that copies it. Nothing reads a message, a reply text or a saved result.

| Record | Where it is copied |
|---|---|
| Tool-call records of chat, agent steps, workflows and tabular analysis | `route_backend_chats.py`, `functions_orchestration_adapters.py`, `functions_workflow_runner.py`, `functions_tabular_generated_outputs.py` |
| The compact record saved on the message | `functions_message_artifacts.py` |
| Live progress | `plugin_invocation_thoughts.py`, `functions_tabular_sk_analysis.py`, in the thought's `activity` |
| Workflow activity | `functions_workflow_activity.py` |
| Export | `route_backend_conversation_export.py` |

An activity's `status` stays its lifecycle. A call that found nothing is `status: completed` with
`outcome: not_found`, so progress counts and completion times are unchanged. `success` is also
unchanged: a workflow task does not fail because a search found nothing.

### What each interface shows

The words are the same everywhere. The V2 rule is `lib/toolCallOutcome.ts`, the classic one
`static/js/tool-call-outcome.js`, and the export uses `CALL_OUTCOME_LABELS`.

| Surface | A call that found nothing |
|---|---|
| V2 reply sources | **Searched: nothing returned**, with "The call worked. The service answered that what was asked for was not found." |
| V2 and classic workflow activity | A grey **Searched: nothing returned** badge; the same line is its tooltip and is read by a screen reader |
| Classic tool window | An **Outcome** row with the same label and line. The row is also shown for calls that succeeded or failed |
| Live progress | The step ends "found nothing", and the classic progress card counts "1 found nothing" |
| Markdown and PDF export | "Outcome: Searched: nothing returned" in place of "Success: Yes" |
| JSON export | `"outcome": "not_found"` beside `"success": true` |

The label is always written out beside an icon that assistive technology skips, so the state is never
carried by colour alone.

### Records without the field

A call saved before 1.0.330 has no `outcome` and is shown from `success`, as before. A record of
something the logger never saw, such as a web search source, has none either. The classic tool window
shows no outcome row for these.

## Usage

There is nothing to turn on. Open **Show sources** on a reply and expand a tool call. In the classic
interface, select the tool under the reply.

## Testing and validation

- `functional_tests/test_tool_call_outcome_state.py`: the real OpenAPI plugin and invocation logger
  with a stubbed 200, 404 and 500, every record above, the three export formats, a record without the
  field, and a check that no other module works the outcome out for itself.
- `ui_tests/test_v2_stream_citation_delivery.py`: the state in V2 sources, live and reloaded, an old
  record, and the classic tool window.
- `ui_tests/test_workflow_cancellation_controls.py`, `ui_tests/test_chat_agent_thought_progress.py`:
  the classic workflow activity page and progress card.
- `functional_tests/test_support/workflow_activity_logic_probe.mjs`,
  `functional_tests/test_v2_agent_tabular_progress_cards.mjs`: the V2 rules.

## Limitations

- A 404 can also mean a wrong address. The line under the label says only what the service answered.
- Microsoft 365 actions keep their own closed `not_found` code, which is not typed as this outcome.
  Such a call is still shown as **Tool call succeeded**.
- V2 draws no progress card for agent and tabular work, so it shows the state in the reasoning step,
  the sources and the workflow activity page.
