# Guided user input (v0.261.412)

## Overview

V2 chat presents necessary follow-up questions as a focused interview instead of
emphasizing an empty editor. Users can choose a suggestion, select several
applicable answers, or write a custom answer when the question permits it. The
entire set is reviewed and submitted once; Back and Next do not call a model.

Fixed/Implemented in version: **0.261.411**
(`application/single_app/config.py`).

Orchestration already supported schema-based questions. This enhancement improves
their presentation and adds durable questions to interactive local agents,
including local agents invoked by an orchestration step. Foundry-backed agents,
classic chat, and unattended workflows do not gain this tool.

## Architecture and contracts

`ElicitationForm` is shared by orchestration planning, plan editing, and local-agent
questions. Its existing primitive `requested_schema` and `{action, content}`
response remain compatible. Supplemental text, prompts, and authorized references
remain separate answer-local context.

Closed enums are exhaustive. Open suggestions use a string or string-array
without an enum and a validated `ui_hints.fields` entry:

```json
{
  "input": "choices",
  "allow_custom": true,
  "choices": [
    {"value": "Team", "label": "Project team", "description": "People delivering the work"},
    {"value": "Leadership", "label": "Leadership"}
  ]
}
```

The actual custom text becomes the primitive answer, not an `"other"` sentinel.
Custom input is limited to 4,000 characters. Existing question limits remain
12 fields and 40 choices; two to four necessary questions is a generation
guideline, not a truncation rule. Permission, approval, and resource-identity
questions must not be changed into open-ended choices.

`elicitation_choices.py` owns presentation-hint checks. Initialized runtime
composition supplies existing schema/reference validators to `functions_user_input.py`;
the tool does not import application bootstrap to discover services.

## Local-agent pause and continuation

An interactive, request-owned local-agent kernel receives
`UserInput.request_user_input`. The server binds actor, conversation, execution,
and tool-call identity. A typed `user_input_required` event is emitted only after
the Semantic Kernel continuation has retained the tool history.

From 1.0.194 the turn ends on the person's wait
([fix](../fixes/WAITING_ON_PERSON_STATE_FIX.md)):

- The `user_input_required` event carries `waiting`, the typed wait
  (`kind: user_input`, subject the chat turn, `request_id` the question's id,
  choices `answer` and `stop`). A terminal `waiting_on_person` frame follows it.
  Neither is held back in check-before-display mode.
- The stream's status reads `waiting_on_person` with the wait, live and after a
  reload. The turn's attempt record stays `interrupted` with the wait beside it,
  and moves to `completed`, `failed` or `interrupted` (for a stop) when its
  continuation ends.
- V2 shows the form from the pending questions, whichever frame carried the wait.
- The continuation carries the files the turn's steps made or queued before the
  question. The reply written after the answer counts them, so a file the turn
  already made is not reported as missing.

From 1.0.195, in check-before-display mode, the question's own text passes the
content check a reply passes ([fix](../fixes/QUESTION_TEXT_CONTENT_CHECK_FIX.md)):

- `request_user_input` checks every string the agent wrote in the question
  (message, field names, titles, descriptions, defaults, enum values, choice
  values and labels) once, before the question is saved. The decision is saved
  on the question as `display_check`, with the private check record beside it.
- A question that does not pass is not saved. The agent gets the function's
  existing finding, `{"error_code": "input_withheld", "validation_rule":
  "content_check_findings" | "content_check_incomplete", "question_opened": false}`,
  counted against the same limit of two findings. Past the limit the turn ends
  with the removed-reply notice, saved as a `safety` message. An orchestration
  `agent_invoke` step fails with `display_text_withheld`.
- The pending route serves a question from its saved decision with no second
  check. It is checked again once only when its text or the content settings
  changed. A question withheld then is served with `display: {state: withheld,
  reason, notice}` and no `question`. Its wait carries `display` and offers
  `stop` only, and the question can be cancelled but not answered.
- A check that cannot finish follows `chat_content_scan_failure_action`, as a
  reply does. Outside check-before-display mode nothing changes.
- In a personal conversation the question raises a `waiting_on_you`
  notification, removed when the answer's continuation is claimed.

Questions use the existing private, expiring interaction-state container and
conditional writes. No new container, administrator switch, or browser dependency
is required. The standalone agent path does not require orchestration, Microsoft
365, or personal action credentials to be enabled.

The response routes are:

| Route | Purpose |
| --- | --- |
| `GET /api/v2/user-input/pending` | List the actor's pending questions for an authorized conversation and obtain the session CSRF token. |
| `POST /api/v2/user-input/<request_id>/answer` | Validate a response against its stored question and retain the submission identity. |
| `POST /api/v2/user-input/<request_id>/continue` | Claim accepted answers and continue the retained local-agent history. |
| `POST /api/v2/user-input/<request_id>/stop` | Stop the actor's accepted standalone continuation without restarting the task. |
| `GET /api/v2/orchestration/questions` | Recover the latest pending planner question without exposing its private planning context. |
| `POST /api/v2/orchestration/questions/cancel` | Persist cancellation of an identified planner question. |

Question-recovery cache handling was fixed in version **0.261.412**, recorded in
`application/single_app/config.py`. All recovery responses, including missing
conversation and storage-failure responses, use `Cache-Control: no-store` so a
retry rechecks the current access and storage state.

Identical answer retries reuse the stored result. A repeated completed continuation
does not execute tools again. A live or uncertain continuation is not automatically
restarted. Orchestration represents a local agent's pause as a `user_input` wait,
retains completed steps, and requires the question's explicit continuation claim
before resuming it. Human wait accounting remains bounded by the existing
one-day interaction allowance.

While an orchestration run waits on the person, V2 releases the turn's busy state, so
the form can be answered. From 1.0.242 this holds whether the page streams the run or
reads its saved record ([fix](../fixes/POLLED_RUN_PERSON_WAIT_FORM_FIX.md)).

Once an answered form's run is being worked on again, the form's card is not shown: the
run's own card shows the work, with Stop. The card stays, with **Refresh saved status**,
only when the page cannot tell from the run that the work goes on. From 1.0.306
([fix](../fixes/ANSWERED_FORM_RUN_STATE_FIX.md)).

The composer's Stop action targets the saved standalone input request during
continuation. A reopened continuing request also offers **Stop saved work**.
Cancellation is checked while waiting for a provider, not only after its next
response. Completed external effects are not rolled back; an uncertain operation
is never automatically repeated. Orchestration continuations retain their existing
run-level Stop control.

The public request carries the current actor's ID as a client display-scope stamp,
not an authorization input. Late events and answer responses from an earlier
sign-in cannot populate another actor's question store or continue their work.

From **1.0.268** the server can also write a question itself, before an orchestration step that
prepares an email or invite
([a form before a step](ORCHESTRATION_STEP_FIELD_FORM.md)). It uses the same record and routes, and
adds `form: step_fields`, the drafts it is `about`, the choice `continue_without`, and a date and
time field (`format: date-time`, answered as `YYYY-MM-DDTHH:MM`). From **1.0.269** a step that is
already running can raise the same question [at a call](ORCHESTRATION_STEP_FIELD_FORM.md#a-form-at-a-call),
and goes on from that call. An agent step's own question no longer ends the step as one whose outcome
is unknown.

## User experience

Choose an answer, use **Write my own** where offered, and move through the
questions with **Next** and **Back**. **Review answers** shows the complete set
with Edit links; **Use these answers** sends it. A question may explicitly group
several existing fields on one page.

From 1.0.224 (`ORCHESTRATION_ANSWERABLE_QUESTIONS_FIX.md`), a question is admitted
only in a field shape the page can collect to its minimum. The shapes and their
controls are listed in `elicitation_shapes.py`, and a functional test runs every
shape through this page. A list with suggestions takes the person's own answers
one per line, and a list states how many answers it takes. Each planner question
states a typed reason, and a second question of a reason already answered in the
same turn is refused, with the answer returned to the planner.

**Add context or a file** reveals the existing rich editor. It does not replace a
required closed choice. File questions retain the authorized picker/upload path.
**Continue without answers** declines the set without forwarding draft content.
**Cancel** abandons the request; it does not undo actions already completed.
Minimizing an agent's questions does not answer or cancel them.

Pending questions and already accepted answers can be recovered after reload.
Unsubmitted drafts survive step navigation and temporary conversation switches in
this tab's memory, but are not written to long-lived browser storage. A refresh
can therefore lose unsent draft text. If answers were saved before a connection
failure, **Continue saved work** uses that submission rather than asking the user
to submit a different answer to an already accepted question.

Answers never grant source access or approve external effects. Existing plan
review, current source permissions, Microsoft 365 interactions, and action
credential requirements continue to apply.

## Validation and limitations

`functional_tests/test_guided_user_input.py` exercises open/closed choices and
real SK pause/resume with side-effect counters. The route suite
`test_guided_user_input_routes.py` covers actor isolation, CSRF, revision checks,
idempotent submission, cancellation, and refusal to restart a live continuation.
The existing credential and M365 continuation suites protect neighboring paths.

`ui_tests/test_v2_guided_user_input.py` drives the shipped components and
transports on desktop and narrow mobile viewports. Existing orchestration UI
coverage includes grouped fields, required answers, optional context, review,
and decline behavior.

A lost or changed checkpoint is an explicit recovery failure, not permission to
replay the original task. These controls do not introduce a mandatory interview:
agents and the planner should ask only for facts needed to continue.
