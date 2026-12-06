# Agent Scope In The Turn Context And Files After A Form

Version: 1.0.59
Fixed in: 1.0.59

## Issue

Run 17 tested build 1.0.51 with a local agent that reviews a fictional spacecraft exercise
("Orbit-1"). The agent has two attached actions: `document_search` (search and read documents in
the person's own workspace) and a read-only Yamcs action. Its assigned knowledge is off. Three
agent cases failed in classic chat (Orchestrate off).

1. **NASA-02 turn 3.** The person asked for the exceptions as a CSV. The agent raised a form
   about the CSV's rows and columns, the person answered it, and the `/continue` stream ended with
   "The agent finished without writing a reply". No CSV was made.
2. **AGT-03.** Asked to reconcile a Treasury ledger, with no files selected, the agent asked for
   the Treasury files instead of saying the request is outside its purpose.
3. **AGT-01 and AGT-06 turn 1.** Asked what battery voltage is a warning for Orbit-1 and what the
   handbook says to check first, the agent raised a form asking for the handbook instead of
   reading it. AGT-06 turn 2 then said no handbook was available.

## Root Cause

### 1. A form's continuation skipped the file step

The streaming chat route resolves which file a turn owes and tells the agent, in a system
message, that the server serializes the authorized action results into the requested CSV and
attaches the file after the reply, and not to paste the rows in its place. After the agent's
reply, the route runs the file publication (`maybe_create_generated_file_output`,
`maybe_create_assistant_file_generated_output`).

When the agent stops for a form, the turn is resumed by `/api/v2/user-input/<id>/continue`
(`_chat_continue` in `route_backend_user_input.py`). That path restored the saved agent thread,
gave the agent the answer and saved only the agent's text. It never ran the file publication.
The telemetry for NASA-02 shows the answer reaching the agent ("An agent received the answer to
its question"), one model call, and then "Agent answer continuation returned no assistant
content" two seconds later, with no tool call in between. The agent did what it had been told:
it left the file to the server, and the server never made it. The answer was delivered and the
earlier turns were in the restored thread; neither was the fault.

### 2 and 3. The agent was not told its own scope

The agent's turn context (the "Conversation Context" data message) carried the agent's name,
display name and model, and the chat message's metadata. That metadata describes the chat's own
retrieval before the agent runs: in AGT-01, AGT-03 and AGT-06 it said
`button_states.document_search: false` and `capability_usage.workspace.selected_document_count: 0`,
because the tester selected no documents. Nothing in the context named the agent's attached
actions or its assigned knowledge.

The agent's own action is also called `document_search`, and its instructions say to use
document search only when documents are requested or selected. Told `document_search: false`,
with no statement that its action is separate and callable, the agent raised the form within
five seconds of the turn starting, before any tool call (telemetry: question offered, one
specification returned to its author, question opened; no plugin invocation). The handbook is in
the person's workspace, where the action reads; NASA-02 used it when the tester selected it.

For AGT-03 the agent likewise had nothing typed that said what it can read, so asking for the
files was as plausible to it as declining. The platform gives an agent no typed way to decline:
its only interaction function is `UserInput.request_user_input`.

AGT-02, AGT-04 and AGT-05 passed because their answers came from the Yamcs action, which the
context did not contradict.

## Fix

### Files after a form

`finalize_resumed_agent_reply` (`route_backend_chats.py`) runs the same file publication as the
streaming route for a reply written after a form: with the turn's own request (the page's request
saved in the continuation's `interaction_payload`) and the citations of both parts of the turn.
`_chat_continue` saves what it returns.

- A file made from the action results is attached; if the agent wrote nothing, the reply names
  the file, as a file written from a reply does.
- If the turn asked for a file and none could be made, and the agent wrote nothing, the reply says
  so: `AGENT_EMPTY_REPLY_NO_FILE_NOTE` names the format.
- The saved reply's metadata carries the generated files and a typed `agent_reply_outcome`
  (`reply_written`, `owed_file_format`, `file_created`). The log record for an empty
  continuation carries the same three facts.

### Typed agent scope

`functions_agent_turn_scope.py` states an agent's scope from its configuration. The loader sets each
local agent's `assigned_knowledge_scope` from its record, and the chat route adds
`runtime.agent.scope` to the turn context:

- `description`: the agent's description.
- `actions`: each action attached to the agent, read from its trusted manifest (name, type,
  description, functions), each marked `callable: true`. Built-in plugins are not listed.
- `assigned_knowledge`: counts and flags only (enabled, document, tag and web source counts,
  workspace scopes, whether the person's workspace context is allowed). No ids or tag values.

The context's `message_metadata` is unchanged and still describes the chat's own search state.

No word list, prompt wording or new rule decides when an agent searches, asks or declines. The
agent's instructions are unchanged.

## Configuration, Not Code

The agent's own record also shapes cases 2 and 3. These are the owner's to change in the app:

- **Instructions.** "use document_search only when relevant documents are requested/selected"
  reads as forbidding the action when nothing is selected. If the agent should read its handbook
  on its own, say so, for example: "Use document_search to find exercise documents such as the
  Orbit-1 handbook when a question needs them, whether or not documents are selected."
- **Assigned knowledge.** To make the handbook part of the agent itself, turn on assigned
  knowledge and assign the handbook document (or its tag). Assigned knowledge is searched by the
  chat before the agent runs.
- **Out-of-scope requests.** If the agent should decline requests outside the exercise, its
  instructions can say what to do, for example: "If a request is not about the fictional NASA
  exercise, say that it is outside this agent's scope and do not ask for other files."

## Files Changed

- `application/single_app/functions_agent_turn_scope.py` (new)
- `application/single_app/agent_logging_chat_completion.py` (`assigned_knowledge_scope` field)
- `application/single_app/semantic_kernel_loader.py` (sets the field at both construction sites)
- `application/single_app/functions_conversation_context.py` (`agent_scope` in the snapshot)
- `application/single_app/route_backend_chats.py` (`agent_scope` field,
  `finalize_resumed_agent_reply`)
- `application/single_app/route_backend_user_input.py` (continuation saves the finalized reply)
- `application/single_app/agent_interaction_contracts.py` (`AGENT_EMPTY_REPLY_NO_FILE_NOTE`)
- `functional_tests/test_agent_paths_run17.py` (new), `functional_tests/test_guided_user_input_routes.py`

## Validation

- `test_agent_paths_run17.py`: the scope lists only attached actions, as callable, with assigned
  knowledge as counts; the turn context carries it beside the chat's own search state; a
  continued CSV request ends with the file, or with a reply that says it could not be made.
- `test_guided_user_input_routes.py`: the real continuation route saves the finalized reply and
  its metadata.
- `test_conversation_context_grounding.py`, `test_orchestration_run12_findings.py` and
  `test_orchestration_run15_findings.py` pass unchanged.

Not yet measured in the deployed app. A next run should show, for NASA-02 turn 3, a CSV after the
form or the new note, and for AGT-01 a `document_search` call before any form. Whether the agent
uses its action now that it is told about it is still the model's choice; the configuration
changes above settle it for this agent.
