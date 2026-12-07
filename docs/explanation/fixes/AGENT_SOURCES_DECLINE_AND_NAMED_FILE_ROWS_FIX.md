# Agents Read Their Own Sources First, Yamcs Names On A Refusal, And A File Holds The Rows The Agent Names

Version: 1.0.80
Fixed in: 1.0.80

## Issue

Run 18 tested the local agent that reviews a fictional spacecraft exercise ("Orbit-1") in
classic chat (Orchestrate off). Its attached actions are `document_search` (the person's own
workspace) and a read-only Yamcs action. Five agent cases failed.

1. **AGT-05 (passed in run 17).**
   - The person turned web search on, and four web results reached the agent.
   - The agent called `AgentScope.decline_request`, added in 1.0.59, and said the lookup was
     outside its scope.
   - In run 17 it answered from the web results.
2. **AGT-02 (passed in run 17).**
   - The agent made one Yamcs call, naming the parameter in words.
   - It got the typed refusal `parameter_name_not_qualified`, which said that
     `list_parameters` returns the qualified names.
   - The agent then asked the person for the name. In run 17 it called `list_parameters`
     after the same refusal.
3. **AGT-01, AGT-06 and NASA-02 turn 3.** Each agent asked the person before reading its own
   sources:
   - AGT-06 asked which handbook to use, and searched only after the answer.
   - AGT-01 opened its form about four seconds after the question function was offered, with
     no search first.
   - NASA-02 turn 3 asked for the CSV's columns before reading anything.
4. **NASA-02 turn 3.**
   - The reply said the exception CSV had been generated. The saved outcome was
     `file_created: false`.
   - The agent had run `filter_rows`, which returned one row, and written prose. The CSV
     guidance had told it that the server serializes the action results and that it should not
     paste rows.

## Root Cause

### 1. A decline was accepted whatever the turn had given the agent

`AgentScopePlugin.decline` accepted any explanation of valid length. Nothing told the agent that
this turn had already given it web results for the question.

### 2. The refusal named a function, not the names

The refusal (from 1.0.46 to 1.0.48) told the agent which function lists the names. It did not
change between runs 17 and 18: the model chose differently on the same data. Reaching the
names cost the agent one more tool choice, and in run 18 it asked the person instead.

### 3. Telling the agent its scope was not enough

1.0.59 added `runtime.agent.scope` to the agent's turn context: its attached actions, as
callable, and its assigned knowledge as counts. The behavior did not change. The question
function opened a form whatever the agent had read in the invocation.

### 4. Phrase lists decided whether action rows could become the file

After the reply, the server chose a file's rows itself:

- It took action rows from this turn, the dominant result group, or earlier turns' results
  (read back from saved citation artifacts).
- It wrote those rows only if `evaluate_generated_file_passthrough_eligibility` allowed it.
  That check matched the request's wording against three lists of phrases:
  - `_question_requests_unchanged_copy`
  - `_question_requires_derived_output`
  - `_question_requests_serialization`

The NASA-02 request ("Put the exceptions in a CSV so the engineer can review them") matched
none of them, so the check returned `no_explicit_passthrough_contract`. The reply had no table,
so no file was made, and nothing in the saved reply contradicted its claim that a file was
attached.

## Fix

### A first decline after web results is returned as a finding (4a)

`semantic_kernel_plugins/agent_scope_plugin.py`.

**When it applies.** All three hold:

- The person turned web search on for the turn.
- The turn gave its results to the agent the turn was sent to (depth 0).
- No decline was made earlier in the same invocation.

**What the agent gets back.** The decline returns a typed finding instead of declining:
`{"error_code": "web_results_provided", "declined": false, "web_result_count": N,
"decline_stands_if_called_again": true}`.

**Records.** The turn ledger gets a finding entry (rule `first_decline_in_invocation`), and the
log record holds flags and counts only.

**A second decline stands.**

**Where the count comes from.** The streaming chat route passes the count to
`prepare_agent_execution(web_result_count=...)`. `AgentExecution` keeps it in the invocation's
continuation descriptor, so an agent continued after a form sees the same count. A delegated
agent (depth 1) was not given the results and declines normally.

### The refusal carries the qualified names (4b)

`semantic_kernel_plugins/yamcs_plugin.py`. A `parameter_name_not_qualified` refusal now reads
the instance's parameter list through the same read `list_parameters` makes.

- **On success** it adds:
  - `qualified_names_listed: true`
  - `qualified_names`: the first 50 names
  - `qualified_names_has_more`
  - `qualified_names_page_size`

  It reads one name past the page, to know whether more remain, and no further.
- **If the list cannot be read**, the refusal still stands. It adds
  `qualified_names_listed: false` and `qualified_names_listing_error_type`, and its message says
  the names could not be listed.

The named parameters are never read on a refusal.

### A first question with unread sources is returned as a finding (4c)

**Per-invocation call record.** `invocation_calls()` in
`functions_action_credential_continuation.py` lists each call made earlier in the running agent
invocation, as `(plugin, function)` in order.

- The credential journal's function boundary records a call once it returns, fails or stops to
  wait on the person.
- A form's continuation starts from the function results its restored thread holds, the paused
  call included. So the record covers both sides of a form, and a replayed call is never
  counted as the first of its kind.

**The agent's read sources.** `describe_read_sources(agent)` in `functions_agent_turn_scope.py`
lists what the agent can read, from its configuration:

- its enabled assigned knowledge, as counts and flags;
- each attached action whose stored type only reads, or that is the native Document Search,
  with the plugin name the model calls it by.

**When the question is returned.** The continuation builds `UserInputPlugin` with those sources
and the reader of the invocation's call record (`invocation_calls`). It passes the reader in
because the plugin module must not import the continuation, which imports it. The first
`request_user_input` in an invocation returns a typed finding while the agent has assigned
knowledge, or has a read action it has not called in the invocation:
`{"error_code": "knowledge_not_consulted", "question_opened": false, "assigned_knowledge": {...},
"actions_not_called": [{"name", "plugin_name"}], "question_opens_if_asked_again": true}`.

The ledger records the finding (rule `first_question_in_invocation`). The log holds flags and
counts only. Asked again, the question opens.

### One contract for a file's rows (4d)

**The contract.** The file's rows are the rows the agent names:

- the table in its reply, or
- one of its own action results from this turn, named with the new
  `GeneratedFile.use_action_result(function_name, plugin_name="")`
  (`semantic_kernel_plugins/generated_file_plugin.py`).

A named result replaces the reply's table (for JSON and XML, the reply's payload) as the file's
rows. Action rows nobody named never become the file. Earlier turns are never read for rows.

**When the function is offered.**

- Only to the agent a turn was sent to (depth 0).
- Only on a kernel built for that invocation, outside a workflow.
- Only when the turn owes a CSV, JSON, XML, DOCX or PDF file.

`AgentExecution` builds that kernel when a file is owed, in classic chat as well as V2. It keeps
`owed_file_format` in the continuation descriptor, so the function is offered again after a
form.

**How a name resolves.** It resolves against this turn's calls: the citations kept before a
form, then this invocation's.

- Every successful call of the named function contributes its rows, in call order.
- A row an earlier page of the same function gave is not repeated. Repeats inside one response
  are kept.
- `rows_truncated` is set when a call truncated or the last page reports more rows.
- A name that does not resolve goes back to the agent as a typed finding, recorded in the
  ledger: `function_name_missing`, `function_not_called` (with up to 40 `nameable_functions`),
  `function_ambiguous` (with `plugin_names`) or `result_has_no_rows`.

**How the file step reads the selection.** The call is logged through the plugin invocation
logger, so the reply's `agent_citations` carry it as typed data. The file step reads the last
successful selection (`find_named_action_result`) on the streaming route and after a form. A
selection that no longer resolves makes no file; there is no other source of rows. The file
step reads the selection the same way for every format:

- `build_generated_file_export` for CSV, DOCX and PDF;
- `build_structured_artifact_rows_payload` for JSON and XML.

The export payload of a file made from a named result carries `row_source` and the reason code
`named_action_result`.

**The guidance says exactly that.**

- `GENERATED_FILE_ROWS_CONTRACT` is part of the CSV, DOCX and PDF guidance.
- The JSON and XML guidance says to return the complete payload or to name an action result.

**A reply that owed a file and got none says so.** `resolve_owed_file_outcome` gives the typed
outcome: `owed_file_format`, `file_created`, `file_failure_reported` and
`file_export_withheld`. `note_owed_file_not_made` adds `REPLY_NO_FILE_NOTE` to a written reply
when a CSV, JSON, XML, DOCX or PDF file was owed and none was made.

- No note is added when the export failed visibly, was withheld by the request's recorded
  decision, or is a schema-bound XML document that reports its own failure.
- On the streaming route, the saved message's metadata carries the outcome as
  `generated_file_outcome`.
- After a form, `finalize_resumed_agent_reply` (saved by `route_backend_user_input.py`) adds the
  same fields to `agent_reply_outcome`.
- The note for an empty reply now says no file was made.

### Callers mapped before removal

The three phrase functions had one caller, `evaluate_generated_file_passthrough_eligibility`.
That function had three callers, each now on the contract:

| Caller (before) | Now |
|---|---|
| `build_generated_file_export` (CSV, DOCX and PDF from action rows) | The named action result, else the reply's table |
| `build_structured_artifact_rows_payload` (JSON and XML when the reply had no payload) | The named action result only |
| `maybe_create_tabular_generated_output` (the tabular analysis's own complete row result) | `evaluate_generated_file_row_source(rows, public_output_schema)`, typed checks only: rows present, and the public schema satisfied when one is declared |

Removed with them:

- the earlier-turn reach-back: `_load_prior_turn_function_results`,
  `_resolve_prior_turn_history_window`, `_read_agent_citation_artifact_payloads`,
  `select_prior_turn_action_citations` and the `prior_function_results_loader` argument;
- the server's own row choice: `extract_authorized_function_result_rows`, the dominant-group
  selection and the row-count estimates.

There is no fallback path.

## Files Changed

**Application:**

- `application/single_app/semantic_kernel_plugins/agent_scope_plugin.py` (4a)
- `application/single_app/semantic_kernel_plugins/yamcs_plugin.py` (4b)
- `application/single_app/semantic_kernel_plugins/user_input_plugin.py` and
  `application/single_app/functions_agent_turn_scope.py` (4c)
- `application/single_app/functions_action_credential_continuation.py` (`invocation_calls`,
  the thread's calls on a continuation, and the file function offered beside the question form)
- `application/single_app/functions_action_credential_runtime.py` (configures
  `create_file_plugin`)
- `application/single_app/agent_delegation_runtime.py` (`web_result_count`,
  `owed_file_format`)
- `application/single_app/semantic_kernel_plugins/generated_file_plugin.py` (new, 4d)
- `application/single_app/functions_generated_file_exports.py` (the contract, the named-result
  resolver, the guidance; the phrase checks and the server's row choice removed)
- `application/single_app/route_backend_chats.py` (the agent's web result count and owed file,
  the owed-file outcome and note, the reach-back removed)
- `application/single_app/agent_interaction_contracts.py` (`REPLY_NO_FILE_NOTE`)
- `application/single_app/config.py` (1.0.80)

**Tests and inventory:**

- `functional_tests/test_agent_paths_run18.py` (new)
- `functional_tests/test_yamcs_parameter_name_refusal.py`
- Updated for the contract:
  - `functional_tests/test_generated_csv_uses_authorized_action_rows.py`
  - `functional_tests/test_generated_artifact_paging_and_guidance.py`
  - `functional_tests/test_generated_structured_artifact_parity.py`
  - `functional_tests/test_assistant_table_csv_artifact.py`
  - `functional_tests/test_analysis_answer_and_export_data.py`
  - `functional_tests/test_generated_file_structured_renderers.py`
  - `functional_tests/test_tabular_phase3_public_schema_projection.py`
  - `functional_tests/test_agent_paths_run17.py`
  - `functional_tests/test_action_credentials_sk_continuation.py`
  - `functional_tests/test_chat_stream_stop_control.py`
- `functional_tests/cosmos_response_boundaries.json`:
  - The `route_backend_chats.py` module digests are refreshed.
  - `chat_stream_api` and `chat_stream_api.generate` are re-reviewed: no Cosmos call, response
    consumer or ETag condition changed.
  - The removed reader's owner entry is dropped.

## Validation

**`test_agent_paths_run18.py` (12 tests):**

- The first decline with web results is returned and a second stands. Only the agent given web
  results is told.
- Read sources are typed from the agent's configuration.
- The first question with unread sources is returned, and asking again opens it. This holds
  across a form's continuation, with a single finding.
- A question after the agent read its sources opens at once.
- The turn gives its agent the web result count and the owed file. The file function is offered
  only to the agent whose reply owes a file.
- An agent names its action result as the file's rows.
- A reply that owed a file and got none says so, and both routes save the outcome.
- No request phrase or earlier turn chooses a file's rows.

**`test_yamcs_parameter_name_refusal.py`:**

- The refusal carries the first page of names and whether more remain.
- The page comes from the read `list_parameters` makes.
- A listing failure is reported, typed.

**The file contract** is covered by the updated generated-file tests:

- A named result replaces a pasted sample.
- A reply table is the file when nothing is named.
- Unnamed action rows never become the file.
- A name that does not resolve is a typed finding.
- Pages merge.
- JSON, XML, DOCX and PDF read the same selection.

**Targeted runs.** Each file was run in its own pytest process, and all pass, including the
chat route, guided-input, continuation, tabular and workflow-handoff files. The Cosmos boundary
check reports no review gaps.

**Not yet measured in the deployed app.** Whether the model now answers from its web results,
uses the listed names, reads its sources before asking, and names its result for the CSV is
verified in run 19.

## Remaining Phrase Checks (Follow-Up)

These checks read text and still decide file behavior. They are outside this finding:

- `_assistant_reply_requests_clarification`: reply patterns that decide a reply asking for the
  CSV's schema gets no file, and that the format stays owed to the next turn.
- `_assistant_content_disclaims_complete_file`: reply markers that stop a JSON or XML file.
- `question_requests_tabular_structured_object_output`: request phrases on the tabular path.
- The owed format itself is detected from the request's words.

The workflow runner and the non-streaming `/api/chat` route do not offer
`GeneratedFile.use_action_result`. Their files come from a reply's table.
