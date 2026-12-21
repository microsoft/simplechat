# Agent Mode Scheduling Facts and Follow-Up File Rows Fix

**Version:** 1.0.319

## Issue

Two run 26 findings, both with an agent selected in chat.

1. **WF-03.** Asked to monitor something hourly, the agent said it could not schedule and named
   no place where scheduled work is set up.
2. **NASA-02, turn 3.** After a first turn that read battery telemetry and a second about
   contact periods, the request "Put the exceptions in a CSV so the engineer can review them."
   produced a CSV holding one contact-register row instead of the battery warnings.

## Root cause

1. Nothing in an agent turn said where scheduled work lives. The conversation context held the
   message metadata and runtime, and the saved WF-03 context citation had no workflow facts. The
   agent could only say what it could not do.
2. Two gaps, in order:
   - The chat's table step, run before the agent, was given only the current message. It read
     "the exceptions" without the conversation and filtered the contact register for its one
     unusual row.
   - `GeneratedFile.use_action_result` could name only this turn's calls. The saved third turn
     held one row result, that register row, so naming it was the only way to make a file. The
     battery readings were rows of the first turn's calls.

## Technical details

### Files modified

| File | Change |
|---|---|
| `functions_scheduled_work_facts.py` (new) | `build_scheduled_work_facts(settings, user_roles)`: this reply runs once; saved workflows (Workspace > Workflows) and proposals from chat (Orchestrate), each available or a closed reason, from the same gates the workflow pages use. |
| `functions_conversation_context.py` | Snapshot fields `scheduled_work` and `owed_file`, kept whole when the metadata is cut; one policy sentence each. `owed_file` is bounded to 20 results of 12 columns. |
| `route_backend_chats.py` | Every chat turn's context gets `scheduled_work`. The six table-step calls pass `earlier_turns`. History segments return `earlier_action_results`; the streaming agent and its file step get the earlier turns' calls; the context lists what can be named when a file is owed. `finalize_resumed_agent_reply` takes `earlier_turn_results`. |
| `functions_tabular_sk_analysis.py` | `earlier_turns` through the three runners; `bounded_earlier_turns` (8 messages, 6,000 characters each) as chat messages before the question. |
| `functions_tabular_generated_outputs.py` | Mixed-source evidence passes `earlier_turns` and records `computed_for` in coverage. |
| `functions_generated_file_exports.py` | `earlier_turn_action_results`, `describe_nameable_results`; a named result may give `turn`; `turn_not_available`; `other_nameable_results`; memory and context records are never nameable; a typed not-found result holds no row; guidance names earlier turns. |
| `semantic_kernel_plugins/generated_file_plugin.py` | `NamedResult.turn`; `turn_action_results()` adds the invocation's earlier results. |
| `agent_delegation_runtime.py` | `earlier_turn_results` kept on the continuation descriptor when a file is owed. |
| `route_backend_user_input.py` | A form's continuation passes the kept earlier results to the file step. |

### Decisions

- Scheduling is told, not offered: the context states the facts and the agent points to the
  place. No button is added.
- An earlier turn's result is named by the agent with its turn. The server never picks one.
- Earlier results are read from the history window: the last three replies, at most 60 calls.

### Tests

- `test_conversation_context_scheduled_work.py`: each gate state, the snapshot, the minimal
  payload, the policy text, the route wiring.
- `test_table_step_conversation_history.py`: earlier messages reach the table step's model call,
  bounded; every route call passes them; `computed_for` is recorded.
- `test_generated_file_earlier_turn_results.py`: marking and exclusions, the nameable list across
  turns, the NASA-02-shaped exceptions file, turn validation, two turns of one function, the tool
  reading kept results, the route hand-over, the bounded `owed_file`.
- Updated: `test_generated_file_several_named_results.py`, `test_agent_paths_run18.py`,
  `test_assistant_table_csv_artifact.py`, `test_mixed_source_chat_search_consistency.py`.

## Validation

Proved on the saved runs, read only, with a scrubbed local copy:

| Case | Before | After |
|---|---|---|
| WF-03 | The saved context citation holds `application`, `message_metadata`, `runtime` and `schema_version`; nothing about workflows. | Every turn's context holds `scheduled_work` with Workspace > Workflows and Orchestrate, or why each is unavailable. |
| NASA-02 turn 3, nameable | One result: the register `filter_rows`, 1 row. | This turn's `filter_rows`; turn 1 back `query_tabular_data`; turn 2 back three `list_parameter_history` calls (36 rows), `list_events` (6), `list_alarms` (5). |
| NASA-02 turn 3, file | 1 row, the register row. | Naming turn 2's warnings: 17 rows (10 samples, 5 alarms, 2 events), no register row. |
| NASA-02 turn 3, table step | The current message only. | Turns 1 and 2 (four messages) before the question. |

## Follow-ups

- An Orchestrate action in an agent's reply when scheduled work is asked for (not built; the
  facts are told only).
- `evidence_envelope_truncated` is true for every grounded source, so a follow-up re-reads
  sources it already holds.
- An empty table result (`data: []`) is read as one row of its own fields, so it is listed as
  nameable with one row.
