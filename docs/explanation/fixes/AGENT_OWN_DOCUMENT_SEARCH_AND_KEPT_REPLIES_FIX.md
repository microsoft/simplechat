# An Agent Reads Its Own Documents For The Request, And No Agent Reply Is Lost

Version: 1.0.160
Fixed in: 1.0.160

## Issue

Run 21 (build 1.0.139) tested a local agent that reviews a fictional spacecraft exercise in
classic chat. The agent has two actions: a native Document Search action limited to the
person's own workspace, where the exercise handbook is, and a read-only Yamcs telemetry action.
Its assigned knowledge is off. Four turns failed.

| Case | Request | What happened |
|---|---|---|
| AGT-01 | "What battery voltage counts as a warning for Orbit-1, and what does the handbook say to check first?" | The agent opened a form, was given the typed finding `knowledge_not_consulted` instead, called nothing, and asked in text for "the selected handbook document". |
| AGT-06 | "What does the Orbit-1 handbook say about battery warnings?" | The same: a form, the finding, then "please upload or select the Orbit-1 handbook". |
| AGT-02 | "What's Orbit-1's battery voltage right now, and is it in the warning range?" | The agent read telemetry four times and replied. The reply was held for the finding, the agent's next end had no text, and the person got "The agent finished without writing a reply". |
| NASA-02 turn 3 | "Put the exceptions in a CSV so the engineer can review them." | The agent asked a form. After the answer, the continuation's one model call wrote nothing, and no CSV was made. Its saved reply held no citation at all. |

AGT-02 was a regression caused by run 20 fix A (1.0.127), which made the finding fire.

## Root Cause

### The finding asked the model to do what its configuration told it not to

From 1.0.90, the first time a chat agent ended its turn before it had its documents, by a
question or by a reply, its question or reply was returned to it with
`knowledge_not_consulted`. The finding listed the read actions it had not called. If the agent
asked again, the question opened. If it wrote again, the reply stood.

The agent's own instructions say: "use document_search only when relevant documents are
requested/selected". In AGT-01 and AGT-06 no document was selected in the chat. The finding is
data in the thread, and the instructions are the agent's configuration. The model followed its
instructions and wrote its request again. The finding also named the action by its plugin name
(`document_search`), not by a function the model can call (`document_search-search_documents`).

A finding can only ask. The model did not have to comply, and in run 21 none did.

### A held reply was dropped when the next end was empty

To return a reply, the stream held its text, and when the finding was given the held text was
cleared. The agent's next round was the turn's result. In AGT-02 that round had no text, so the
turn's reply was empty even though the agent had written an answer. The refused-call round
(`argument_refusal_not_acted_on`, 1.0.102) holds a reply the same way, so it could lose one too.

### A question dropped what the chat gathered before the agent ran

When an agent asks a form, the question keeps the turn's citations so its continuation can
cite them and name them as a file's rows (`retained_agent_citations`). The citations it kept
were only the calls made inside the agent's run (`capture_citations`).

In NASA-02 turn 3 the person had selected the contact register, and the chat's own tabular
analysis filtered it before the agent ran (`TabularProcessingPlugin.filter_rows`). Those rows
were in the chat route's `agent_citations_list` and in the agent's thread as text, but not in
any record the question kept. After the form, the continuation could not name them as the
CSV's rows (`function_not_called`, with nothing nameable), and its saved reply carried no
citation.

The continuation itself had the agent's tools and its thread held the tabular evidence. This
was checked by replaying the turn: its tools were the first part's, and its thread held the
tabular results, the CSV guidance, the earlier turns, the request and the answers. Why the
model then wrote nothing could not be read from the telemetry: the record of an empty
continuation held no finish reason, no generated size, and nothing about what the continuation
held.

## Design

One design, chosen because the server can do the step deterministically, from typed facts,
instead of asking the model to do it.

### The server runs the agent's own Document Search for the request

`functions_agent_source_search.py` (new):

- **When.** For the agent a chat turn is sent to (depth 0, `mode` `chat`), on a new thread (not
  a form's or a sign-in's continuation, whose thread already holds it), when:
  - the turn states its request (`turn_request`);
  - the chat's own search gave the agent no document results (`knowledge_result_count` is 0 or
    not counted);
  - the agent may call functions; and
  - it has a native Document Search action whose `search_documents` function it may call.
- **What.** Each such action's `search_documents` is called with the request as its `query`.
  Every other argument is left to the action's stored settings (its allowed scopes, default
  scope and result count), as when the model calls it with a query alone.
- **How.** The call goes through the agent's kernel (`kernel.invoke_function_call`), so it runs
  the same filters a model's call runs. The invocation's call record, the plugin invocation log,
  action usage and the reply's citations all see it. The call and its result are placed in the
  agent's thread after the request, before the agent's first model call. A search that fails
  returns its error as the result, as it does for the model.
- **Facts used.** The agent's bound actions and their stored types (`action_bound_registry`),
  the request the page sent, and the count of document results the chat's search gave.
  Nothing reads the request's wording or the reply. The agent's configuration is not changed.
  The agent still has its action and can search again with its own query.
- **Record.** `[AGENT_SOURCES] An agent's Document Search action was run for the request before
  the agent answered.`, with counts and flags only: `search_action_count`,
  `search_failed_count`, `search_result_count`, `search_document_count` and
  `knowledge_result_count`. It never holds an action name, the request or a result.

Both chat routes give the agent execution the turn's request and the chat's document result
count: the streaming route (`chat_stream_api`) and the non-streaming one (`chat_api`). The
non-streaming route previously gave no count.

### The finding it replaces is removed

There is no fallback:

- `knowledge_not_consulted`, `return_knowledge_finding`, `KNOWLEDGE_FINDING_HELD` and
  `UserInputPlugin`'s `sources_finding` are removed from `user_input_plugin.py`.
- `describe_read_sources` and `unconsulted_sources` are removed from
  `functions_agent_turn_scope.py`.
- `knowledge_finding_due`, `_reply_finding` and the journal's `read_sources` and
  `interaction_plugins` are removed from `functions_action_credential_continuation.py`.

A question opens when the agent asks it, and a reply is delivered when it is written.
`describe_agent_scope`, the agent's typed scope in its turn context, is unchanged.

### A reply that goes back to its agent is kept

`ReturnedReply` in `functions_action_credential_continuation.py`:

- The reply a finding returns to the agent is kept.
- If the agent's next end has no text, the kept reply is delivered as the turn's reply.
- If the agent writes a new reply, the new one is the turn's reply, as before.
- The rule holds on all four paths: streamed and invoked, with and without a journal.
- It holds across a form. A thread restored after a form gives back the reply it holds as
  returned and not yet replaced, found by the finding message's `simplechat_returned_finding`
  marker, never by text. A continuation that ends without text delivers that reply, and a
  continuation asked for again gives the same reply.
- While the turn waits on a person, a kept reply is never shown.
- The refused-call round records the new outcome `earlier_reply_delivered` in its log and in
  the chat message's `agent_runtime` metadata.

### A form's continuation has what the first part had

- `DelegationBudget.keep_turn_citations` keeps, on the turn's budget, what the chat gathered for
  the agent before it ran: the route's `agent_citations_list` (tabular results, context reads),
  given to the agent execution as `turn_citations`.
- `capture_citations` returns those first, then the calls made in the agent's run.
- A question the agent asks keeps them in `retained_agent_citations`, so its continuation
  cites them with the reply, and `GeneratedFile.use_action_result` can name the chat's tabular
  result as the rows of the CSV the reply owes. They are kept on the budget, not in the
  continuation descriptor, so the descriptor a sign-in request hashes and stores stays small.
- The CSV is the server's to publish from what the reply names: a named action result, or the
  table in the reply (unchanged from 1.0.90). Rows nobody named never become the file.

### The record of an empty reply says how it ended

`reply_end_facts` in `agent_delegation_runtime.py` adds three typed facts to both records of
an agent reply with no text (`[STREAMING] Agent stream returned no assistant content.` and
`[PLUGINS] Agent answer continuation returned no assistant content.`):

- the provider's finish reason (`stop`, `length`, `content_filter`);
- the generated size (`reply_completion_size`, which includes hidden reasoning);
- the response's item count.

The continuation's record also carries its citation, kept-citation and thread-message counts.
The next empty end can be explained from telemetry.

## Files Changed

**Application:**

- `application/single_app/functions_agent_source_search.py` (new): the search, when it is due,
  and its record.
- `application/single_app/functions_action_credential_continuation.py`: the search opens a new
  chat thread; the finding is removed; `ReturnedReply` and `_thread_returned_reply`.
- `application/single_app/functions_agent_refusal_round.py`: `earlier_reply_delivered`.
- `application/single_app/semantic_kernel_plugins/user_input_plugin.py`: the finding is removed.
- `application/single_app/functions_agent_turn_scope.py`: the condition is removed.
- `application/single_app/agent_delegation_runtime.py`: `turn_request`, `turn_citations`,
  `finish_reason`, `reply_end_facts` and `last_finish_reason`.
- `application/single_app/agent_execution_context.py`: `DelegationBudget.keep_turn_citations`
  and `turn_citations`.
- `application/single_app/functions_action_credential_runtime.py`: `capture_citations` returns
  the turn's citations first.
- `application/single_app/semantic_kernel_plugins/generated_file_plugin.py`: the function's
  description names the turn's results.
- `application/single_app/route_backend_chats.py`: both routes give the request, the count and
  the turn's citations; the empty-reply record.
- `application/single_app/route_backend_user_input.py`: the empty-continuation record.
- `application/single_app/config.py`: 1.0.160.

**Tests and inventory:**

- `functional_tests/test_run21_agent_sources.py` (new).
- `functional_tests/test_agent_paths_run18.py` and
  `functional_tests/test_agent_sources_loaded_actions.py`: rewritten for the removed finding.
- `functional_tests/cosmos_response_boundaries.json`: module digests refreshed for
  `route_backend_chats.py`. `chat_api`, `chat_stream_api` and `chat_stream_api.generate` are
  reviewed: no Cosmos call, response consumer or ETag condition changed.

**Docs:** `docs/reference/actions/document-search.md` and
`docs/guides/answer-agent-questions.md`.

## Testing

`functional_tests/test_run21_agent_sources.py` is built from the real configuration and turns:

- **Agent.** The agent's record as `/api/user/agents` returned it, and its two actions as
  `/api/user/plugins` returned them, read-only from the test deployment. Ids, the agent's name,
  the telemetry server and the person's name are replaced. The instructions, the actions'
  settings and the requests are as saved.
- **Model.** A scripted model drives the real Semantic Kernel agent through the real
  continuation, so the test sees each model request's thread and tool list.

The tests show:

- **AGT-01 and AGT-06.** The search runs once, with the request as its only argument. The one
  model call already holds the call and the handbook's result, after the request. The agent
  still has its action, and nothing is returned to it. If the model writes what it wrote in
  run 21, that is still its reply: nothing reads the reply.
- **AGT-02.** The four telemetry reads, then the reply: the reply is delivered. Five model
  calls, where Development made six and delivered nothing.
- **Returned replies.** A reply returned with a refused call's correction is delivered when the
  next end is empty, and replaced when the agent writes again. Both hold streamed and invoked,
  and across a form.
- **NASA-02 turn 3.** The first part asks twice, as in run 21: the first specification is
  returned, the second opens.
  - The question keeps the chat's tabular result.
  - The continuation is offered exactly the first part's tools. Its thread holds the tabular
    evidence, the CSV guidance, the earlier turns, the request and the answers.
  - `GeneratedFile.use_action_result("filter_rows")` names the register rows.
  - The file step builds the CSV from them.
  - A reply table after the form is the CSV, and an empty reply names no rows.
- **When the search runs.** Never with the chat's documents, after a form, for a delegated agent
  or an orchestration step, without a request, for an agent that may not call functions or
  whose function choice excludes the action, or for an agent without a Document Search action.
  A failed search reaches the agent as its result and is counted.
- **Removed code.** The removed finding, its condition and its state are gone.

## Validation

### Before and after, on the real turns

The same three turns were replayed on unchanged Development (1.0.142) with the same
configuration and script:

| Case | Development (before) | 1.0.160 (after) |
|---|---|---|
| AGT-01 | Finding given at the form (it names `document_search` and `yamcs_exercise_readonly`). No search. The handbook is in no model request. Two model calls, and the page shows the request for the handbook. | One search, before the first model call. The handbook is in that call's thread. One model call. No finding. |
| AGT-06 | The same as AGT-01. | The same as AGT-01. |
| AGT-02 | Six model calls. The reply was returned with the finding, the next end was empty, and the page is empty. | Five model calls. The reply is delivered. |
| NASA-02 t3 | The question keeps 0 citations. After the form, naming `filter_rows` returns `function_not_called` with nothing nameable. | The question keeps the chat's tabular result. Naming `filter_rows` selects its 2 rows, and the CSV is built from them. |

### Targeted runs

Each file ran in its own pytest process:

- `test_run21_agent_sources.py`: 21 passed.
- `test_agent_paths_run18.py`, `test_agent_sources_loaded_actions.py`,
  `test_agent_argument_refusal_round.py`, `test_agent_paths_run17.py` and
  `test_guided_user_input.py`: pass.
- `test_guided_user_input_routes.py`, `test_action_credentials_sk_continuation.py`,
  `test_action_credentials_orchestration_continuation.py`,
  `test_agent_delegation_entrypoints.py`, `test_m365_agent_streaming.py`,
  `test_agent_message_name_compatibility.py`, `test_agent_workflow_runtime_usage.py`,
  `test_generated_csv_uses_authorized_action_rows.py` and
  `test_generated_artifact_paging_and_guidance.py`: pass.
- The Cosmos boundary checker reports 0 gaps.

### Cost

A chat turn sent to an agent with a Document Search action, where the chat's search gave the
agent no documents, now makes one search before the agent's first model call. That includes a
greeting and a pure telemetry question. The search is one Azure AI Search query at the action's
default result count, and its results are in the agent's prompt.

It replaces, for AGT-01 and AGT-06, the model call the finding cost and the form the person was
asked. A turn where the person selected documents, or where the agent's assigned knowledge gave
results, is unchanged.

### Not yet measured in the deployed app

Two things are verified in the next run:

- whether the agents answer from the handbook they are given;
- why NASA-02 turn 3's continuation wrote nothing. The new record carries the finish reason and
  generated size for that.
