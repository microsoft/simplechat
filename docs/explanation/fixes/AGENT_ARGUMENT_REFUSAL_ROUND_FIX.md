# An Agent Gets One More Round After A Call It Could Have Corrected

Version: 1.0.102
Fixed in: 1.0.102

## Issue

Run 19 case AGT-02 tested the local agent that reviews a fictional spacecraft exercise
("Orbit-1") in classic chat (Orchestrate off). Its attached actions include a read-only Yamcs
action.

1. The agent called Yamcs `get_parameter_values` with the parameter named in words:
   `Orbit-1 battery voltage`.
2. Yamcs refused the call with its typed refusal:
   - `error_type: invalid_argument`
   - `code: parameter_name_not_qualified`
   - `argument: parameters`
   - `qualified_names`, the first page of the instance's qualified names, which included
     `/Exercise/Orbit-1/battery_voltage`.
3. The agent then wrote its answer without calling again. The value was never read, although
   the refusal held the name the call needed.

## Root Cause

### 1. Nothing happened between a correctable refusal and the end of the turn

Since 1.0.90 the refusal carries the qualified names (the run 18 fix,
`AGENT_SOURCES_DECLINE_AND_NAMED_FILE_ROWS_FIX.md`). Whether the agent used them was left to the
model. When the model's next message was a reply, Semantic Kernel ended the invocation and the
reply was delivered. The runtime did not look at the last tool result of the turn.

### 2. Only Yamcs answered an argument check in a typed shape

The orchestration action path already recorded `invalid_argument` as a call the model may make
again (`FUNCTION_REFUSED_ARGUMENTS`). Only Yamcs returned that type. Databricks, Snowflake,
Tableau and MCP returned `error_type: validation` with a message, and the SQL query action
raised `ValueError("Invalid query: ...")`. A runtime could not tell those from other failures,
and none of them said, as data, what would be valid.

## Technical Details

### Build 1: one shared shape for a correctable refusal

New module `functions_argument_refusal.py`:

- `argument_refusal(message, *, code, argument, **facts)` builds
  `{"success": false, "error", "error_type": "invalid_argument", "code", "argument", ...facts}`.
  - `code` and `argument` are lower-case tokens.
  - What is valid goes in the contract's own fields: `allowed_values` (list), `qualified_names`
    (list), `expected_format` (text) or `input_schema` (a JSON Schema).
  - The facts come from the action itself: its configuration, its own checks, its own listing.
    Nothing is guessed or fuzzy-matched.
  - A malformed refusal raises `ValueError`, a fault in the plugin.
- `read_argument_refusal(value)` reads a function result (a dict or JSON text) and returns the
  refusal only when it has this shape. Any other failure is `None`.
- `refusal_correction(refusal)` is the refusal as the model is given it: without `success` and
  `error_type`.

Yamcs `_refused_parameter_names` now calls `argument_refusal`. The answer is the same: the
same keys, in the same order, with the same values.

`functions_orchestration_actions.FUNCTION_REFUSED_ARGUMENTS` is now the shared constant.

### Build 2: one more round, given once per agent turn

New module `functions_agent_refusal_round.py`, used by the shared invocation loop in
`functions_action_credential_continuation.py` (`invoke_credential_agent` and
`stream_credential_agent`). That loop serves:

- classic chat agents, through `AgentExecution`;
- orchestration `agent_invoke` steps, through `invoke_scoped_agent`;
- delegated agents.

How it works:

1. An `AUTO_FUNCTION_INVOCATION` filter, `_refusal_boundary`, records each call the model makes
   and whether its result is an argument refusal. Calls are grouped by the model's request, so
   the runtime knows the results of the model's last round of calls.
2. When the model then replies without another call, and that last round included a refused
   call, the reply is not delivered. The agent is given the typed finding
   `argument_refusal_not_acted_on` as a system message on the same thread:

   ```json
   {"finding": {
     "error_code": "argument_refusal_not_acted_on",
     "refused_calls": [{"function": "<plugin>-<function>", "arguments": {...},
                        "correction": {"error": "...", "code": "...", "argument": "...", ...}}],
     "refused_call_performed_nothing": true,
     "call_admitted_with_corrected_arguments": true,
     "reply_delivered": false,
     "reply_stands_if_written_again": true
   }}
   ```

3. The agent continues the thread. Whatever it writes next stands, whether it calls again or
   writes the same reply.
4. It is given at most once per agent turn. A form does not reset it: when the turn resumes
   after a question, the restored thread's finding marks the round as given.
5. The knowledge finding from 1.0.90 (`knowledge_not_consulted`) comes first, when both are due.
6. Streaming: chunks are held while the round is due. A held reply is never streamed. Text the
   agent writes before a call is delivered once the call is made.

Recorded:

- **Turn ledger:** a `finding` entry with code `argument_refusal_not_acted_on`, rule
  `once_per_agent_turn`, outcome `asked_again` and the count of refused calls.
- **Telemetry:** `[AGENT_REFUSAL]` events at stage `agent_reply` (given) and
  `agent_reply_round` (how it ended). They hold codes, counts and flags only: the refusal codes,
  the refused argument names, the round's outcome (`called_again`, `answer_stands` or
  `not_completed`), `calls_after_note` and `ended_on_refusal`. Never an action, plugin or
  function name, an argument value or reply text.
- **Message metadata:** `AgentExecution.last_run_metadata` returns
  `{"argument_refusal_round": {...}}`. Both classic chat routes already store that as the
  message's `metadata.agent_runtime`, so `route_backend_chats.py` is unchanged. The record names
  the refused plugin and function, the refusal code and the argument. A delegated agent's round
  is kept out of its parent turn's metadata.

Orchestration `action_invoke` (`functions_orchestration_actions.invoke_action`) runs its own
loop, not the agent loop, so it is unchanged. It already records `invalid_argument` as a call the
model may make again, and the plugins below now return that type.

### Build 3: plugins answer their existing argument checks in the shared shape

Each plugin returns the checks it already made, now in the shared shape, before any outside
call. Messages are unchanged.

| Action | Code | Argument | What is valid |
|---|---|---|---|
| Databricks | `query_required`, `query_not_single_statement`, `statement_not_read_only`, `keyword_blocked_read_only` | `query` | `allowed_values` (the allowed read statements), `expected_format` |
| Databricks | `identifier_not_simple` | `catalog`, `schema`, `table_name` | `expected_format`, `identifier_pattern`, `max_parts` |
| Snowflake | the same, and `system_function_blocked_read_only` | `query`, `database`, `schema`, `table_name` | the same |
| Tableau | `content_type_not_supported` | `content_type` | `allowed_values` (the supported content types) |
| Tableau | `workbook_id_required` | `workbook_id` | `expected_format` |
| MCP | `tool_name_required`, `tool_not_configured`, `tool_not_allowed` | `tool_name` | `allowed_values` (the tools the action can call) |
| MCP | `arguments_failed_input_schema` | `arguments` | the tool's `input_schema`, `validation_errors` |
| SQL query | `query_failed_validation` | `query` | `expected_format`, `issues` |

- The identifier check in Databricks and Snowflake is the one the plugins already made when
  quoting a name, which raised and was answered as `validation`. It now runs on the function's
  arguments before the quoting and is answered as a refusal.
- An MCP tool whose schema is missing or not a valid JSON Schema keeps its old
  `error_type: validation`: there is nothing it can say is valid.
- The SQL query action used to raise `ValueError` for a query that failed its validation; it now
  returns the refusal.

Not covered in this change (listed in the PR):

- `sql_schema_plugin.py` has no argument checks of its own (only configuration checks).
- Plugins with argument checks that were not moved: blob storage, Azure Maps, tabular
  processing, chart, math, RocksDB, Cosmos query, OpenAPI, Control Center, Microsoft decision,
  queue storage, and Yamcs's other checks (missing names, timestamps).

### Files Modified

- New: `functions_argument_refusal.py`, `functions_agent_refusal_round.py`
- `functions_action_credential_continuation.py`, `agent_delegation_runtime.py`
- `functions_orchestration_actions.py`, `functions_mcp_operations.py`
  (`mcp_tool_argument_schema`)
- `semantic_kernel_plugins/`: `yamcs_plugin.py`, `databricks_plugin.py`, `snowflake_plugin.py`,
  `tableau_plugin.py`, `mcp_plugin.py`, `sql_query_plugin.py`
- `config.py` (1.0.102)

### Testing

- `functional_tests/test_agent_argument_refusal_round.py`:
  - The AGT-02 sequence on a real Semantic Kernel agent with a scripted model and a
    Yamcs-shaped action: refused, reply held, finding given, corrected call made.
  - The reply stands when written again; the round is given once per turn; no round after a
    call that was not refused or after a failure of another type.
  - Across a form; streamed (journaled and plain), where the held reply is never streamed;
    without a journal (an orchestration step or delegated agent).
  - The ledger entry; telemetry with no action names or values; the record in
    `AgentExecution.last_run_metadata` for `invoke` and `invoke_stream`, and not in a parent
    turn's.
- `functional_tests/test_action_argument_refusals.py`: the contract, and each plugin's refusal
  shape before any outside call. The Yamcs refusal has the same keys in the same order.
- Updated for the new type: `test_databricks_action_plugin.py`,
  `test_snowflake_action_plugin.py`, `test_tableau_action_plugin.py`,
  `test_mcp_tool_outcomes.py`.

### Impact

- A model that ends its turn right after a correctable refusal is given the correction once.
  This costs one more model request in that case only.
- A reply after a call that was not refused is delivered as before.
- Integrations that read `error_type: validation` from these five actions' argument checks now
  read `invalid_argument`, with a `code`.

## Validation

- Before: in AGT-02 the agent answered after the refusal, and the value was not read.
- After (scripted): the same sequence ends with the corrected call
  (`/Exercise/Orbit-1/battery_voltage`) and the value in the answer. If the agent writes its
  reply again, the reply stands, and the record says `answer_stands`.
