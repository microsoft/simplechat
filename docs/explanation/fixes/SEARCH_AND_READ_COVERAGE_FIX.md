# What Was Searched Is Recorded, and "Nothing Found" Needs a Search

Version: 1.0.419
Fixed in: 1.0.414; a failed agent call in a reply saved before it, 1.0.419

## Issue

Two saved workflow tasks of run 27 (2026-12-22) ended with an answer nobody could judge.

| Task | What happened | What the person was told |
|---|---|---|
| A weekday search for new notices (WF-09) | The web search returned no source | "No updates were found.", with nothing to say whether the search had worked |
| A weekly count of reports (WF-07) | The service answered both queries with HTTP 404 | "0" and "0", with nothing about how current the service's data is |

A search that worked and returned nothing, a search that failed and a search that was never made
could all reach the answer as the same empty result. The answer check then accepted "nothing was
found" in every case, because no piece of evidence said otherwise.

## Root cause

1. **No record of what a request came to.** Tool calls had a typed outcome from 1.0.316. Web
   searches, page reads, research steps and document searches had none: each kept its own list,
   status or sentence.
2. **An absence held by default.** The claim check asks whether a piece supports or contradicts a
   statement. For "it was not found", silence is the expected reply, so the statement held even
   when nothing had been searched.
3. **The reply said nothing about it.** Only a classic chat search that failed was noted, with
   "Web search returned no results", which is also what a search that worked can say.

## Fix

### One record for every request

`functions_call_outcomes.request_record` states one search, page read or call:

| Field | Meaning |
|---|---|
| `outcome` | `returned`, `not_found`, `not_asked` or `failed` |
| `returned_count` | How many items came back, or null when the result does not state it |
| `no_source` | A search was answered with text that named no source |
| `code`, `provider_signal`, `message` | Why it failed or was not made: closed codes, and the application's own sentence |
| `request`, `request_sha256` | What was asked, bounded, and the digest of all of it |
| `as_of` | How current the data is: `source_stated`, `retrieved_at` or `unknown` |

The producer decides the outcome, once, and nothing changes it later. A search counts its own
results and states `not_found` for none. A function call keeps the outcome of its call record, so an
empty list a function returned is a call that succeeded, on its card and in the record; its count is
0 and it adds no line. A search service that answered with text and named no source `returned`
something: the answer is given that text, and the line says that no source was named.

`request_coverage` sums up a step's
records. It is `returned` when any request returned something, then `not_found`, then `failed`,
then `not_asked`.

| Producer | What it records |
|---|---|
| Web search | One record for each query, or for each result kind with Web IQ. No source and no text is `not_found` |
| Read links | One record for each address. No address is `not_asked`; links given and none opened are `failed` |
| Deep research | One record for each search, and one for the pages read |
| Workspace document search | One record, with the number of passages. Reading a document's comments states how many it holds |
| Conversation search | One record, with the number of conversations |
| Action and agent steps | One record for each tool call |
| Classic chat | The same records for its searches and reviewed pages |

The record is kept with the step's result (`request_coverage`), so it survives a checkpoint, a
retry and reuse. A gather step that failed or was skipped without stating one gets its record from
the executor. It is not sent to the browser: `public_step_record` does not name it.

The other gather capabilities read the one thing the plan names, so they complete only with that
read. `GATHERS_WITHOUT_RECORD` in `functions_orchestration_executor.py` lists each with its reason,
and a test walks the registry, so a new gather capability must be placed.

| Capability | Why its completed step states no record |
|---|---|
| Inspect a document, inspect spreadsheets | Reads the structure of a file the plan names |
| Read conversations | Reads messages of the conversations the person named |
| Workflow results | Reads the saved result of a run the plan names, and its own note says what was read |
| Run a workflow | The workflow's reply carries its own lines |

Every route uses one rule for a failed call that a later one made good (`made_good`):

- The same function called again with the same arguments, and answered with data or with "not
  there". Before, only a workflow task counted "not there".
- For a call refused for what it asked, which did nothing, a later call of the same operation that
  returned: the corrected request. "Not there" does not count here.

The operation is the function. OpenAPI's `call_operation` and MCP's `call_tool` run any operation of
their action, so for them it is also the operation or tool the call names (`called_operation`), as
it was written. Before, a refused write through one of them was made good by any later call through
it, also a read of something else, and the step completed with the write not done.

A call can also be refused for the name itself: the action has no such tool, or may not run it. The
refusal says so in its own `argument` (`refused_operation_name`). That call ran no operation, so the
corrected request names another one, and a later call through the same function that returned makes
it good, as before.

The invocation record names each argument by the function's own parameter, whether the call passed it
by name or by position. An MCP tool's own function passes the tool's name to `call_tool` by position,
and that record said `arg_0`, so a corrected call was still listed as failed.

A workflow task counts its failed calls once, where each call's result is known: when its result is
built. The references saved with the result hold no call's result. Counting them again failed a
task whose refused call had been corrected.

### Which action a call went to

A later call corrects a failed one only when both went to the same function of the same action. The
logger writes the action on every call's record, as one key (`action_key`, from `call_action_key`),
and the agent step and a workflow's task compare it. The key is made from the first of these that the
call states:

| What the call states | For |
|---|---|
| The configured action's own scope and id, bound to its functions when it is registered | Every personal, group and global action, and a function that another one of the same action calls. While a delegation runs, every call the delegated agent makes to a built-in plugin too: it has the key of the delegation action |
| The id of the action a delegation was made through | A delegation whose action has no bound origin. Each delegation action calls one agent |
| The name its plugin has on the agent's kernel | A built-in plugin, which has no stored action, called outside a delegation |

- A delegated agent's failed call to a built-in plugin is therefore not corrected when the agent that
  delegated makes the same call itself. The failure is still reported.
- A tool citation saved before this version has no key. One of a delegation holds the id of the action
  it was made through, and its key is made from that when it is read (`cited_action_key`).
- A saved chat reply keeps a shorter citation, without the delegation. A workflow task done by a chat
  run is read again from that reply when its workflow continues after the upgrade, and nothing there
  says which agent was called. From 1.0.419 such a delegation matches no other call, so one that
  failed stays failed, also when the same agent then returned. That is the verdict it had before the
  upgrade. In 1.0.414 to 1.0.418 a call to any agent that returned corrected it, and a task that had
  failed could end as succeeded.
- An action step runs one action. It compares the name of that action's plugin on its own kernel.
- A call to another agent no longer corrects a failed delegation, and the same operation of a second
  API no longer corrects a write the first refused. Before, an agent step took both as corrected.
- The display label is not part of the identity. It can name the call's file, title or person, so a
  refused upload and its correction were taken for two different functions.
- The key is a hash. It is kept with a reply's tool calls, which other people of a shared
  conversation can read, so it does not show an id.
- Two calls alike in everything but the action are kept as two when citations are combined.

### What a model reads

The record is part of the step's saved result, and the model that writes the answer and the model
that checks it both read that result. An action, an agent or an image that is given the result reads
it too. They get a copy made for a reader (`coverage_for_reader`): the outcome, how many requests
there were, and for each its label, function, request, count, date, code and reason. The version, the
digest, the capability and the provider's signal are left out, because they are for the server.

| Step | Characters a model reads | As saved |
|---|---|---|
| One web search | About 270 | About 400 |
| Five calls with three arguments each | About 820 | About 1,600 |
| The most a step can have | Under 16,000 | About 32,000 |

The bounds are 20 records for each step as saved and 10 for a reader, those that did not come back
first. One request holds at most 12 fields, 300 characters for a value and 600 for the whole request,
with field names.

### What the server reads as a source's content

The record is the server's own: a query, a link, the time a search was made. None of it is something
a source said. Code that looks through a step's value without knowing its fields reads the value
without the record, through one function (`source_value`):

| Reader | What it would have taken from the record |
|---|---|
| The check of an email's or invite's fields | The time of a search as an invite's time, or a searched address as a recipient |
| The fingerprint of an operation | A changed record as a changed operation |
| The content of an item that was not made, given in the reply | The query, as prepared content |
| A file made from a step's structured result | The record, as data |
| A statement's citations, and whether the inputs hold citations to copy | A query, as a citation |

So when a search answers in prose, the person is still asked for the time of the invite.

### The absence rule

When the answer says something was not found, and every search, read and call made for it is
`not_asked` or `failed`, the statement is a finding, `absence_not_checked`. The note and the finding
say what the server knows and no more: the answer says something was not found, and no search, read or
call made for this answer completed. The answer step gets the finding back with each of them and its
outcome.

- It is a finding, delivered with its note. It never fails a turn or starts an attempt by itself.
- One result that was read is enough for the rule not to apply. "The file has no such column" over
  a table that was read still holds, also when an optional search beside it failed.
- An absence that a piece states, or that only the person can fill, holds as before.
- The rule reads the labels and the typed records, never the words. The model that checks is not
  asked about it: its instructions do not name it. The two prompts that ask for an answer to be
  written again describe the finding's fields, in the same words.

One function, `answer_reads`, decides what an answer was given to read, for a chat's answer step and
for a workflow's task. `ANSWER_EVIDENCE_READ` lists each kind of evidence beside the results:

| Kind | Counts as read | Why |
|---|---|---|
| Saved workflows the answer states, a native document inspection | Yes | Content read for this answer |
| Cited passages and pages, reference sources, analyses, saved results | Yes | Content read for this answer |
| Earlier tasks | Only when this task was given their result | A task that was given nothing read nothing |
| Tool calls | No | Each states what it came to in its own record |
| The request, with any pasted text | No | Every answer has it, and it is what is asked |
| Conversation history, saved memory | No | Most answers have them, so the rule would rarely apply |
| The clock, what could not be read, images to place, proposed workflows | No | The server's own facts |
| Workflows the plan started | No | What became of each run, given whether or not its result is in the answer. A result that is in it is an input of its own |
| A kind that is not listed | Yes | Nothing new is taken as unchecked |

### What the reply says

The server writes the lines under the answer, with no model:

```text
What was checked for this answer:
- Not checked. Web search "older notices". The web search service is busy right now.
- Searched: nothing returned. Web search "new notices". The source did not say how current its data is.
- Linked page "https://example.test/notice". The source states the date 2026-12-20.
- Web search (news) "storm notices". The search service answered without naming a source.
```

What was not checked comes first, then what returned nothing. At most eight lines are written, and
the last one counts the rest. A request that returned data
and states no date adds no line.

| Before | After |
|---|---|
| "Nothing found" on a tool call | "Searched: nothing returned" |
| "Web search returned no results for this reply." | The same lines as every other route, "Not checked" with the reason |

A date is shown only when a page states it in its own published metadata. A date read from an address
or from the page's text is not used, and neither is the time a search provider last saw a source
change, because that is not the source's own date. The page writes its metadata, so only a value that
is a whole date or date-time is kept (`stated_date`). Any other text is dropped, never shortened into
the line.

### Saved workflow tasks

A task's work is done by a chat run of its own, by an agent or by a model. Before, the task's
check was given the tool calls alone, so it never saw that run's searches.

- `workflow_chat_result` hands over what the chat run's answer was to read and what each came to
  (`answer_inputs`). An agent task's calls and the links a task reads are recorded the same way.
- They are kept with the task's result, and `_check_workflow_completeness` applies the absence rule
  to them, with the same `answer_reads`.
- The lines are written with the task's other notes in the workflow's reply. The chat run of a task
  leaves them out, and leaves out the finding's note, so the reply says each once.
- The chat run hands its finding to the task (`absence_reports`). The task states it when its own
  check does not: when that check is off, when the task's content is written for a file, or when the
  task was given something else to read. When the task's check rewrote the answer, the finding was
  about the earlier text and is dropped, also from the result the task had saved before the check.
- A task's report names the gaps its answer states (`gap_kinds`), as a chat's does with Gather
  Again on. No setting is added, and nothing gathers again in a workflow because of it.
- A task's failed calls are counted from each call's recorded outcome.

## Files

| File | Change |
|---|---|
| `functions_call_outcomes.py` | The record, the summary, the inputs an answer reads, the lines |
| `functions_web_search_results.py`, `functions_chat_web_search.py`, `functions_provider_conditions.py`, `functions_source_review.py` | Records of searches and pages, provider signals, a page's stated date |
| `functions_orchestration_adapters.py`, `functions_orchestration_actions.py`, `functions_orchestration_conversation_capabilities.py` | Each producer's record |
| `functions_orchestration_executor.py`, `functions_orchestration_result_runtime.py` | The record on the step and with the kept result |
| `functions_claim_check.py`, `functions_task_completeness.py`, `functions_orchestration_composition.py`, `functions_answer_gathering.py` | The absence rule |
| `functions_orchestration_operations.py`, `functions_orchestration_images.py` | The reader's copy for an action, an agent or an image |
| `functions_answer_delivery.py`, `functions_orchestration_execution.py`, `route_backend_chats.py` | The lines under the answer |
| `functions_workflow_chat_execution.py`, `functions_workflow_runner.py`, `functions_workflow_results.py`, `functions_workflow_validation.py`, `functions_workflow_answer_check.py` | The workflow side |
| `tool-call-outcome.js`, `toolCallOutcome.ts` | The label |

## Validation

`test_request_coverage_absence_rule.py` is built from the two saved tasks, with names and
identifiers replaced.

| Case | Before | After |
|---|---|---|
| WF-09, the search returned nothing | The answer held, no line | The answer holds. "Searched: nothing returned" |
| WF-09, the search failed or was off | The answer held, no line | `absence_not_checked`, delivered with its note |
| WF-07, two reads answered 404 | No line | Two lines: nothing returned, and no date stated |
| "The dataset schema does not include those fields" (two answers of the same run) | Held | Held, also beside a failed search |

`test_orchestration_action_not_found_result.py` runs the WF-07 plan through the real action, executor
and result store.

`test_request_coverage_full_turn.py` runs whole turns with the real document search step: a failed
search in a chat, the same in the chat run of a workflow's task, and a search reused by a retry.

`test_held_answer_keeps_its_coverage.py` holds a workflow task's answer to gather again and refuses
every next attempt. The answer the task is then given keeps what its search came to and the finding.

`test_workflow_request_coverage.py` puts the same two cases through a workflow task: its chat run's
result, its saved result, its check and the reply.

`test_request_coverage_is_not_source_content.py` runs the real check of an invite's and an email's
fields on a search answered in prose, with its record and without: both ask the person, and neither
accepts the search's own time or query.

`test_mcp_call_correction_action_step.py` and `test_mcp_call_correction_agent_calls.py` refuse and
correct calls of the real MCP plugin, in an action step and through the kernel as an agent calls it.

`test_call_identity_by_action.py` makes the same calls through two actions of one type: two agents
called by one agent, one operation on two APIs, and a refused tool name corrected on another MCP
action. Each is read by the agent step, and by a workflow's task in the real runner. Two more tests
give that task the records as they were saved before the key, whole and as a chat reply keeps them. The action
step's record, which holds the calls of one action, is tested on the same rule.

## Limits

- **The rule is about the answer, not about each statement**, and it is wrong in both directions
  because of that. A false "No updates were found." is not a finding when anything else was read for
  the answer, whatever it was about. A true "The draft you pasted does not mention pricing." is a
  finding when the one search beside it failed: the note is added, and the answer step may be asked
  to write it again, up to the check's limit of corrections. In both cases the answer is delivered
  and the lines under it say which search did not complete. The two tests named
  `test_limit_...` hold this limit.
- **An answer with nothing to read has no finding and no line.** When no search was offered, the plan
  has no search step, so "No updates were found." is not a finding: there is no record to read.
- An operation is known by the name the call gives. A refused call corrected under another spelling
  of the same operation is still counted as not done.
- The OpenAPI plugin raises an error for an operation it does not have, where the MCP plugin returns a
  typed refusal. In an action step the error ends the step. In an agent's or a workflow task's calls,
  only the same call made again corrects it.
- A record that states no action is compared only with others that state none, by plugin type and
  function. That is a call to a built-in plugin made outside an agent's recorded run, such as the
  application's own table reads, or one saved before this version that is no delegation. Such a
  record of an API or a tool server does not say which action it called. In a run that resumes after
  the upgrade, a call saved for one API can still correct a failed call of the same operation of another.
  It is never matched with a call that states an action, and the display label is never read instead.
- In an action step, a tool of an MCP action called by its own function does not correct a refused
  `call_tool` for the same tool. The step ends with the change named as not done.
- A refused name does not say what the call would have done. When the only later call through the same
  function is a read, the refused call counts as made good, and a change it was to make is not named
  as not done.
- A chat run's other notes are still part of the reply its workflow task receives.
- An agent step's record counts every tool call. One that only read the clock counts as returned,
  so the absence rule does not apply to that step.
- When a service delays its data and does not say so, the line says only that no date was stated.
- A list with no items inside a larger object is not counted, so that call is `returned`.
- The check version is unchanged: the replies the check keeps mean what they did, and the rule is
  applied when they are read.
