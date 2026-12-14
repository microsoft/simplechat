# A Turn Ends With a Saved Reply

Version: **1.0.220**
Fixed in version: **1.0.220**

## Issue

In run 24 (build 1.0.217), NASA-02 turn 3 ended with no reply. The agent asked a question
on a form, the person answered, and the agent wrote its reply. One second after the agent's
model response, the continuation stopped with `UnboundLocalError`. The page showed "The
saved work could not finish. It was not automatically replayed." and the conversation kept
nothing for the turn.

## Root cause

- **The defect.** In `route_backend_user_input.py`, `_chat_continue` creates the execution
  frame `frame`. Its inner generator `frames()` reads the turn's citations with
  `capture_citations(frame)`. Version 1.0.194 added `for frame in finish_chat_turn_wait(...)`
  further down the same generator. A name a function binds anywhere is local to the whole
  function in Python, so the earlier read raised `UnboundLocalError`.
- **Why the tests stayed green.** The read only happens when citation capture is configured.
  The V2 runtime configures it; the existing route test did not, so it never read `frame`.
- **Why the turn had no reply.** The resume's failure branch sent an error frame and saved
  no message. The person's message was saved, so the conversation showed a question with
  no answer.

## Technical details

### Files modified

| File | Change |
|---|---|
| `application/single_app/route_backend_user_input.py` | The loop variable is `wait_frame`. The failure branch saves a failure reply and its done frame names it; a reply saved before the failure is named instead |
| `application/single_app/route_backend_action_credentials.py` | The sign-in resume's failure branch does the same. A saved reply that waits for the person's delivery retry keeps its retry frame |
| `application/single_app/functions_chat_turn_end.py` | New: `end_turn_with_failure_reply` and `turn_end_frame` |
| `application/single_app/agent_orchestrator_groupchat.py` | Two `import asyncio` lines inside callback functions removed: the first one made `asyncio` local and the check before it raised `UnboundLocalError` |
| `scripts/check_names_before_assignment.py` | New check: a name read before its function binds it |
| `.github/workflows/python-syntax-check.yml` | Runs the new check; also triggers on `scripts`, `functional_tests` and `ui_tests` changes |
| `scripts/check_turn_ends.py` | New: finds the stream frames that end a turn without naming a saved message, and checks the list only shrinks |
| `.github/workflows/functional-test-suite.yml` | Runs the shrink check on pull requests |
| `functional_tests/turn_end_without_reply.json` | New: the exits that do not follow the rule yet, each with its kind |
| `functional_tests/test_run24_turn_always_replies.py`, `functional_tests/test_names_before_assignment_check.py` | New tests |
| `functional_tests/test_action_credentials_chat_reconstruction.py` | A response-persistence failure now ends with a failed done frame |
| `functional_tests/import_layers.json` | The new module's band |

### The rule

Every terminal stream frame of a chat turn names the saved message that ends it. A turn
whose work fails after the person's message was saved ends with a saved reply that says so,
the way an orchestration run that fails already did.

### The failure reply

```python
end_turn_with_failure_reply(
    *, message_id, conversation_id, user_id, content, code, persist,
    saved=None, publish=None, frame_conversation_id=None, agent_name=None, agent_display_name=None,
) -> dict
```

- `persist(message, user_id)` saves an assistant message and returns the saved document. The
  routes pass `_persist_screened_assistant`, so the reply goes through the same checks as any
  reply. The function imports no route module.
- `saved` is the turn's reply when it was already saved before the failure. It is named and
  never replaced.
- `publish(saved)` copies the reply to the conversation the person sees, when that is a
  shared conversation. If publication fails, the reply is named in the conversation where it
  was saved.
- The reply's metadata has `turn_end: {"state": "failed", "code": <code>}`.
- The frame has the shape of a failed orchestration run's done frame: `done`, `status` and
  `outcome` `"failed"`, `code`, `message_id`, `message_saved: true`, `full_content`, `role`,
  `reload_messages`, and no `error` key. The V2 page reloads the conversation and shows the
  saved reply. No page change was needed.
- When the failure reply cannot be saved, there is nothing to name. The frame then has
  `error`, `message_saved: false`, `message_id: null` and the code `message_not_saved`. This
  is the one stated exception, the same one an orchestration run has.
- `turn_end_frame(saved, *, status, code=None, conversation_id=None)` builds the frame for a
  message that is already saved. Class 7's delivery of a held answer can use it.

Codes: `input_continuation_failed` (the user-input resume), `credential_continuation_failed`
(the sign-in resume).

### The sign-in resume

- A failure before the reply is saved, or in a personal conversation, saves the failure
  reply and names it.
- A failure after the reply was delivered names the delivered reply.
- A reply saved in the source conversation of a shared conversation that could not be
  delivered keeps the existing retry frame: an explicit retry delivers the saved reply without
  running the work again. The inventory lists that frame as a `wait`.

### The static check

`scripts/check_names_before_assignment.py` uses the standard library only, so CI installs
nothing.

- **The rule** is pyflakes' and ruff's F823. A read is reported when it comes before every
  binding of the name in its function and the name is also bound in an enclosing function or
  at module level.
- **What counts as a binding:** assignments, `for` targets, imports, `with` and `except`
  targets, `def` and `class`, and match captures.
- **What is skipped:** names declared `global` or `nonlocal`. Class bodies, comprehensions,
  lambdas and nested functions are their own scopes.
- **Why a script, not a linter package:** ruff 0.17.6 (rule F823) gives the same two
  findings, but adding a linter means a new lock file and release-age evidence.
- **Where it runs:** a step in the Python Syntax Check workflow, over `application/single_app`,
  `scripts`, `functional_tests` and `ui_tests`.

On Development at 1.0.218 it reported two lines in `application/single_app`, both real, and
none in the other folders:

| Site | Name | Fix |
|---|---|---|
| `route_backend_user_input.py:164` | `frame`, bound at 236 | Renamed the loop variable |
| `agent_orchestrator_groupchat.py:134` | `asyncio`, imported at 135 inside the function | Removed the in-function imports (the module imports `asyncio`). The callback raised `UnboundLocalError` whenever a user callback was set |

A wider rule that also reports names no outer scope binds gave false positives (walrus
targets, values read inside loops), so it was not used.

### Where a turn's stream can end

`scripts/check_turn_ends.py` finds the frames of `application/single_app` that end a turn
without naming a saved message. Two read-only audits of every `text/event-stream` response
and every `done` frame were made first.

**How the scan defines a frame.** A frame is sent to a stream when a function does any of
these:

- yields it, directly, through `serialize_sse` or `json.dumps`, or in an f-string;
- passes it to `serialize_sse`, `emit` or `publish_background_event`;
- puts a builder's frame in a list.

A frame is one of these:

- a dict display, also one assigned to a name that is sent;
- a dict display with `"done": True`;
- a call to a frame builder, a function that returns a terminal frame.

A frame is terminal when it has `done` or `error`. It names a saved message when its
`message_id` is not `None` (a conditional with a `None` branch does not count). A builder call
names one only if the builder's frames do, and a builder that takes `message_id` from its
caller must be passed one.

**What the scan does not see.** A frame changed with `.update()` after it was built (the chat
bridge's storage-error rewrite) is not seen.

Streams checked:

| Stream | Ends with a saved, named message | Ends without one (inventory kinds) |
|---|---|---|
| User-input resume (`route_backend_user_input.py`) | Completed, withheld question, and now every failure | Person's Stop (`person_cancel`); failure reply could not be saved (`save_failed`); repeat of an ended request (`not_a_turn`) |
| Sign-in resume (`route_backend_action_credentials.py`) | Completed, and now every failure | Delivery retry (`wait`); failure reply could not be saved (`save_failed`) |
| Orchestration run (`HarnessExecution._finalize`) | Completed, failed, cancelled, hand-off | The run's own reply could not be saved (`save_failed`, 2) |
| Hand-off to a workflow | A plan step: ends through the run's saved reply | None |
| Orchestration planning (`route_backend_orchestration.py`) | None | 18 failures; 4 waits (question, plan review, another submission owns the turn) |
| Orchestration execution stream worker | Through the run | 1 failure ("The execution status could not be confirmed") |
| V2 chat stream (`route_backend_chats.py`: `generate`, the stream bridge, the compatibility stream) | Success, input blocked, question withheld | 44 failures; 13 cancels by the person; 2 waits (sign-in); 1 refusal before saving; 1 reattach replay |
| Document-action, analyze, saved-analysis and workflow-result streams | Their success payloads | 6 failures; 6 cancels by the person |
| Collaboration chat (`route_backend_collaboration.py`) | Success | 3 failures; 2 relays of the source stream (`not_a_turn`) |
| Workflow activity, shared map events, collaboration events | Not chat turns | None found |

### The inventory

`functional_tests/turn_end_without_reply.json` lists 46 exits (107 frames). The test fails
when:

- a frame is not listed: a new exit must save and name its message;
- a listed exit is gone: remove its entry;
- a count changed.

The CI step `check_turn_ends.py --base origin/Development` fails when the list gained an
entry or a count went up.

| Kind | Frames |
|---|---|
| `failure`: the person's message is saved and the work failed | 71 |
| `person_cancel`: the person stopped the turn | 20 |
| `wait`: waits on the person (an answer, a sign-in, a plan review, a delivery retry) or another submission | 7 |
| `save_failed`: the reply's own save failed | 4 |
| `not_a_turn`: replay, relay, repeat of an ended request | 4 |
| `refusal`: refused before anything of the turn was saved | 1 |

### Follow-up, not in this change

- **The 71 `failure` frames**, each to save a failure reply through
  `end_turn_with_failure_reply`:

| Stream | `failure` frames |
|---|---|
| V2 chat stream `generate` (refusals before the model, outer error handlers, screening, uploads pending) | 40 |
| Chat stream bridge `stream_worker` | 2 |
| Compatibility stream | 2 |
| Document-action, analyze, saved-analysis, workflow-result streams | 6 |
| Orchestration planning (`orchestration_plan.generate`, `_stream_planning`, `_elicitation_outcome_events`) | 17 |
| Orchestration execution stream worker | 1 |
| Collaboration chat | 3 |

  Some of the 12 `build_error_event` frames in `orchestration_plan.generate` are refusals
  before the person's message is saved. They share one entry with the failures after it, so
  they are counted as failures.
- **Names never defined.** The same ruff run (rule F821) found 9 names that are never
  defined. Each raises `NameError` on its path:
  - `functions_data_management.py:10271` (`BACKUP_RESOURCE_STATUS_PENDING`)
  - `functions_documents.py:14002` (`log_error`)
  - `functions_group_workflows.py:987` (`datetime`, `timezone`)
  - `functions_mcp_server_config.py:575` (`log_event`)
  - `functions_workflow_runner.py:8122`, `8125` (`copy`)
  - `functions_workflow_runner.py:12492`, `12495`, `12498` (`resolved_workflow`)

## Testing

- `test_run24_turn_always_replies.py` (10 tests):
  - The resume route goes from a saved agent question to a saved reply, with citation capture
    configured as the V2 runtime configures it. The captured citation is on the saved reply,
    and the capture gets the execution frame.
  - A failed resume saves a failure reply and names it.
  - A failure after the reply was saved names that reply and does not replace it.
  - The function says when nothing was saved, and names a reply that could not be published
    where it was saved.
  - The sign-in branch uses the same function.
  - Every exit is listed, the resume routes have no `failure` entry, the scan follows
    builders and named frames, and the inventory may only shrink.
- `test_names_before_assignment_check.py` (12 tests):
  - The check reports the run 24 shape and the in-function import shape.
  - It skips what Python does not make local.
  - The fixed files and the application report nothing.
  - The script fails with an annotation, and the workflow runs it.
- `test_action_credentials_chat_reconstruction.py`: the response-persistence failure now ends
  with a failed done frame that says nothing was saved; changed-execution scenarios check
  that no frame reports success.

## Validation

### Before and after

| | Development 1.0.218 | 1.0.220 |
|---|---|---|
| Resume after a form, citations captured | `{"done": true, "error": "The saved work could not finish..."}`, nothing saved | Saved reply with the captured citation, done frame names it |
| Resume that fails | Error frame, nothing saved | Failure reply saved and named, `status: "failed"` |
| Sign-in resume that fails | `{"error": ...}` with no `done`, nothing saved | Failure reply saved and named |
| A new exit without a saved reply | Nothing notices | The inventory test and the shrink check fail |
| A name read before its function binds it | Found at run time | Reported in CI |

### Proof on run 24's data

- The saved telemetry of NASA-02 turn 3 has "Agent answer continuation stopped" with
  `UnboundLocalError`, one second after the agent's model response.
- On Development's `route_backend_user_input.py` the resume test ends with exactly the frame
  the run showed, `{"done": true, "error": "The saved work could not finish. It was not
  automatically replayed."}`, and nothing saved.
- With only the failure reply added (loop variable not renamed), the turn ends with a saved
  failure reply and the test still fails: the citation read is the cause.
- With the rename, it passes.
- The check reports `route_backend_user_input.py:164` on Development's file and nothing after.
- Not reproduced: NASA-02's own question, answers and citations are not in the saved data, so
  the test uses the fixture's question.
