# Question Text Content Check Fix

**Version:** 1.0.195
**Fixed in:** 1.0.195
**Builds on:** [Waiting on the person](WAITING_ON_PERSON_STATE_FIX.md) (1.0.194)

## Issue

The administrator's check-before-display setting says model-written text is checked before a person sees it. An agent's question, with its message, field titles and choices, is model-written. In that mode it still reached the page unchecked, through the pending questions route. The 1.0.194 fix made the question frame visible, so the question's text was shown with no check of its own.

## Root cause

The reply check ran on the assembled reply only. The question was saved by `request_user_input` (`functions_user_input.py`) right after it was normalized, and served by `safe_request`, the one projection the pending route, the answer route and the question frame share. Neither step called the content check. In check-before-display mode the stream filter used to hold the question frame back, which hid the gap until 1.0.194.

## The rule

In check-before-display mode, model-written text shown to the person outside a reply passes the same content check a reply passes, at the point it is saved or first served. This PR applies the rule to the agent's question. The shared function is built so the other surfaces need only an extractor and a call site (see "Follow-ups").

## Technical details

### One check, kept on the item

`check_display_text(kind, document, *, user_id, settings=None, stamp=None)` in `functions_chat_content_checks.py`:

- `display_text_units(kind, document)` reads every string the model wrote in the item by its typed shape. For a question that is every name and string under each top-level field the application does not write: the message, field names, titles, descriptions, defaults, enum values, and choice values and labels. The application's own ids (`elicitation_id`, `contract_version`, `run_id`, `revision`, `turn_id`) are left out. No field is chosen by its content, and a field added later is read without a change here.
- The units are joined and checked once by `check_chat_content(..., "chat_output")`, the reply's own check. The scanners, thresholds, policy, failure action, private record and logs are the reply's.
- It applies only when `chat_content_output_mode` is `check_before_display` and an output scanner is on: the two conditions the stream filter reads. Otherwise it returns `not_required` and keeps nothing.
- The decision is a stamp, `display_check = {schema_version, kind, state, reason, content_fingerprint, settings_fingerprint, checked_at, chat_content_checks}`. The last field is private and never served. When the stamp's two fingerprints match, the stamp is the decision and no scanner runs. `content_settings_fingerprint` is now one helper, shared with the input check's cache key.

### At save: the author is told

`request_user_input` checks the normalized question before saving it. When withheld, nothing is saved and it raises `QuestionWithheld` (`agent_interaction_contracts.py`). That is a `UserInputError` with code `input_withheld` and rule `content_check_findings` or `content_check_incomplete`, marked as a fault in the author's specification. The question plugin's existing finding path returns it to the model, counts it against the existing limit of two findings, and writes the ledger entries. The finding holds no part of the question's text. The agent can ask again with other text or go on without asking.

Past the limit the error ends the agent's answer, as every refusal does, with the withheld notice in place of a generic error:

- **Classic chat stream** (`route_backend_chats.py`): the reply is saved as the removed-reply `safety` message through `retract_message_content` and `_persist_screened_assistant`, so history, exports and the administrator's recheck list treat it as a removed reply. An incident is recorded on a finding, and the terminal frame carries the notice.
- **The answer's continuation** (`route_backend_user_input.py`): the same, as the continuation's reply. The question request and the turn's wait end `completed`.
- **Orchestration `agent_invoke` step**: `QuestionWithheld` carries `orchestration_failure_code = "display_text_withheld"`, a new code in the closed vocabulary (`functions_orchestration_failures.py`). `failure_from_exception` already reads that code.

### At serve: no author running

`pending_requests` serves each question through `checked_request`, which uses the saved stamp. The question is checked again, once, only when its text or the content settings changed since it was saved. The new stamp is saved with the record's ETag, and a record another read changed at the same moment keeps that read's decision. A finding then records an incident.

- `safe_request` serves a withheld question with no `question` and with `display: {state: "withheld", reason, notice}`. The notice is the removed reply's (`findings`) or the unchecked reply's (`not_checked`), unchanged. A shown question carries `display: {state: "shown"}`. Outside the mode there is no `display`, and a question whose stamp is from the mode is served as saved.
- The answer route refuses an answer to a withheld question (`input_changed`, rule `question_withheld`). Cancel works as before. The agent is not resumed with a finding.
- The typed wait (`functions_person_wait.py`) gains an optional `display: {state, reason}`, taken from the question. A withheld question's wait offers `stop` only. Other kinds refuse a withheld display. The `waiting_on_person` frame still carries no model text.
- The V2 page (`UserInputCards.tsx`, `userInputStore.ts`, `personWait.ts`) shows the server's notice and **Cancel** in place of the form when `display.state` is `withheld`.

### Decisions

1. The withheld notices are the reply's, unchanged.
2. A question withheld at serve shows the notice with Cancel only. The agent is not resumed.
3. A check that cannot finish follows `chat_content_scan_failure_action`, as a reply does: `allow_unchecked` shows the question with the private not-checked record, and `block` withholds it.
4. A withheld question shares the existing limit of two specification findings.
5. Check-before-display mode only. In stream-then-check mode a question is shown unchecked, as before.

### What was settled in code before building

- **How a `UserInputError` past the limit ends a classic turn:** the credential journal records it as the invocation's failure and raises it out of the agent run. It reached the stream's generic handler, which showed the generic stream error. The withheld case is now handled first in that handler.
- **Whether `record_chat_content_incident` accepts an item that is not a saved message:** it does. `record_blocked_chat_attempt` already passes a conversation id and the check record, and gets an `attempt_only` incident. The serve check uses the same form.
- **Two reads writing the stamp at once:** `state.replace` is ETag-conditioned and raises `credential_request_changed` on a conflict. The losing read serves its own decision without writing, so the worst case is one extra check.

### Files modified

- `application/single_app/functions_chat_content_checks.py`: `check_display_text`, `display_text_units`, `DisplayTextDecision`, `display_check_required`, `content_settings_fingerprint`.
- `application/single_app/functions_display_check.py` (new): the `display_check` vocabulary, `public_display_check` and the two withheld notices, which `functions_chat_content_checks` imports. It imports no application owner.
- `application/single_app/agent_interaction_contracts.py`: `QuestionWithheld`.
- `application/single_app/functions_user_input.py`: the check at save, `checked_request`, `question_withheld`, the projection, the refused answer. The credential modules import this module, so it imports neither the check nor the review owner: the check reaches it as `UserInputServices.check_display_text`, wired in `functions_action_credential_runtime.py`, and the pending route passes in the incident recorder.
- `application/single_app/functions_person_wait.py`: `display` on the wait.
- `application/single_app/functions_orchestration_failures.py`: `display_text_withheld`.
- `application/single_app/route_backend_chats.py`, `route_backend_user_input.py`: the turn's end past the limit.
- `application/v2_ui/src/stores/userInputStore.ts`, `components/chat/UserInputCards.tsx`, `lib/personWait.ts`.
- `application/single_app/config.py`: version 1.0.195.

### Also in this branch

A follow-up commit to the 1.0.194 change moved `finish_chat_turn_wait`'s runtime imports inside its guard. It never raises, as its docstring says. Before, a missing import (as in a test that stubs the chat route) raised through it.

## Testing

- `functional_tests/test_display_text_check.py` (new, 8 tests):
  - the extractor reads every model-written string and none of the application's ids;
  - outside the mode nothing is checked or kept;
  - each status and failure action gives the reply's decision;
  - a matching stamp makes no scanner call, and a changed text or setting makes exactly one;
  - the settings fingerprint is the one the input check used.
- `functional_tests/test_user_input_question_content_check.py` (new, 9 tests). It runs through the installed Semantic Kernel loop and SDK-default Cosmos doubles.
  - A question with a finding is not saved, and the agent gets the typed finding with no question text. Its corrected question is saved with a `shown` stamp, and each question was checked once, whole.
  - Past the limit, `QuestionWithheld` carries the private check, and nothing is saved.
  - An unfinished check under `allow_unchecked` is shown. Outside the mode nothing changes.
  - Serving: a stamp is used with no call; a settings change re-checks once, saves the new stamp and serves no question; a withheld question can be cancelled but not answered; mode off shows it.
  - The wait's `display` and `stop`-only choice.
  - The orchestration failure code.
  - Both streams end a withheld turn as a removed reply.
- `ui_tests/test_v2_guided_user_input.py`: a withheld question shows the notice and Cancel, never a form, and Cancel sends `cancel`.
- Unchanged and passing: `test_guided_user_input.py`, `test_guided_user_input_routes.py`, `test_guided_user_input_orchestration.py`, `test_chat_content_checks.py`, `test_chat_content_review.py`, `test_chat_content_orchestration.py`, `test_person_wait_state.py`, `test_chat_stream_waiting_terminal.py`, and the orchestration failure vocabulary tests.

## Validation

The run's own question (NASA-02, turn 3) could not be read back. Its saved record expired after 24 hours, and the logs hold no question text by design. The proof runs a question of the same kind (a message with titled fields and suggested choices) through the real save and serve path, with counted scanner stubs.

| | Before (1.0.194) | After (1.0.195) |
|---|---|---|
| Question saved in check-before-display mode | saved and served with no check | checked once before saving; served from its stamp with no further call |
| Question with a finding | shown to the person | not saved; the agent gets `input_withheld` and asks again |
| Past the finding limit | generic "response ended" error | the removed-reply notice, saved as a `safety` message; incident recorded |
| Content settings changed while it waited | served unchecked | checked again once; withheld shows the notice with Cancel only |
| Stream-then-check mode | shown unchecked | unchanged |

### Added time

From the content service's measured text-analysis call (72 hours on the beta, sampled: p50 93 ms, p90 148 ms, p99 242 ms), one call per question, since a question is one window:

| Item | When | Typical | p99 | Worst case |
|---|---|---|---|---|
| Agent question | once, before saving | about 0.1 s | about 0.3 s | the 30 s analysis deadline, then the failure action |
| Same question served again | every pending read | 0 (stamp match) | 0 | one re-check after a settings change |
| Withheld, then corrected | one more model call and one more check | the model call dominates | | two findings, then the notice |

After merge, run NASA-02 turn 3 once on the beta. The form should show, with one content-service call for the question in telemetry beside the reply's.

## Follow-ups (same function, in this order)

- **A. The planner's question and the plan card:** the planner clarification form and its choices, the plan's intent, assumptions, step titles and rationale, deliverable descriptions, and the workflow proposal and hand-off cards. Kinds `planner_question` and `plan`. A withheld plan after the planner's allowance is a planning failure with the notice, never an approvable hidden plan.
- **C. Titles:** a generated image's title and alt text join the prompt in the check that already runs, and a withheld title fails the step with `image_content_refused`.
- **B. Notes:** orchestration step summaries and the model-written part of classic processing notes, kind `step_note`. A note's author has finished by then, so there is no correction round.
