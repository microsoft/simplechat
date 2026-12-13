# Waiting On The Person Fix

**Version:** 1.0.194

## Issue

Test run 23 found three cases of one fault: work that stopped for the person did not say so.

- **An agent's question never reached the page (NASA-02, turn 3).** The agent asked a question mid-turn. With chat output checks in check-before-display mode, the question frame was held back like reply text. The stream closed "without explicit terminal event" after two frames, its outcome was logged as `completed`, the stream status route answered `error`, and the page said the response ended unexpectedly. The question was only found by reloading.
- **The answered turn lost its own file (NASA-02, turn 3).** Before asking, the turn had queued a 3-row CSV export, which completed. After the answer, the agent wrote no text, and the reply said no CSV file was made: `file_created: false`. The turn's attempt record still said it was waiting after the reply was saved.
- **A blocked workflow read as running (TRIB-10).** A workflow task failed and the run waited on its recovery gate (retry or cancel) for hours. The status route reported the run as `running`, and the card said "Running" and "Recovering after an interruption." Nothing told the person a decision was theirs, and no alert was raised.

## Root Cause

There was no typed record of "waiting on the person". Each kind of wait was a frame name, a flag or a runtime state, and each reader decided on its own what it meant:

1. **The content check held the question back.** `should_withhold_chat_event` lets five frame types through in check-before-display mode. `user_input_required` was not one of them, so it was withheld like reply text, and the turn ended with no terminal frame.
2. **The stream had no waiting end.** A turn that stopped for the person had no terminal status. The session closed as `completed`, and the status route mapped the `interrupted` attempt to `error`.
3. **The resumed turn started empty.** The queued export lived in a list local to the stream generator. The continuation descriptor saved with the question did not carry it, so the reply written after the answer counted no file.
4. **The status row mapped recovery to running.** `_status_and_phase` excluded `waiting_recovery` from the waiting states on purpose: when the route was written, recovery meant an automatic retry after an interruption. Task-failure gates came later and reuse the state, so a gate that needs the person read as running.
5. **No alert for any wait.** None of these waits raised a notification.

## Technical Details

### One typed wait

`functions_person_wait.py` (new) defines the wait every reader reports:

```json
{
  "kind": "user_input",
  "subject": {"type": "chat_turn", "id": "<question message id>"},
  "request_id": "<question, credential request or gate id>",
  "choices": ["answer", "stop"],
  "since": null,
  "expires_at": null
}
```

- **Kinds and their choices:** `user_input` (answer, stop), `action_credentials` (provide, stop), `action_recovery` (continue, stop), `approval` (approve, reject), `recovery_decision` (retry, cancel), `sign_in` (reconnect, cancel), `output_review` and `paused`.
- **Subjects:** `chat_turn`, `orchestration_run`, `workflow_run`.
- `build_person_wait` refuses an unknown kind, subject or choice with a `PersonWaitError` naming the rule. `is_person_wait` accepts only a record of exactly this shape.
- `interaction_person_wait` reads the wait from the three interaction frames the server already sends. `workflow_person_wait` reads it from a workflow runtime state and its gate. A gate's runtime-only choices (such as repeating a step) are left out.

### Chat turns

- **The stream ends on the wait.** Where a turn stops for the person, the server sends the classic frame (`user_input_required`, `action_credentials_required` or `action_recovery_required`) carrying `waiting`, then a terminal `waiting_on_person` frame. This covers the agent's question and credentials, the action review raised in the stream, and the send-time action review.
- **The content check.** A frame that carries a valid wait is never withheld. The rule reads the typed record, not frame names. Reply text and thoughts are still held back in check-before-display mode.
- **Stream status.** A new terminal status `waiting_on_person` holds the wait. The outcome record says `waiting`, and the log says "Stream session ended waiting on the person".
- **Attempt record.** The stored state stays `interrupted`, with the typed `waiting` beside it (and `waiting_on` naming its kind). The status route reads `ChatAttemptStore.waiting_of(record)` first and answers `waiting_on_person` with the wait instead of `error`.
- **The wait ends with the continuation.** `end_chat_turn_wait` finds the turn by its `waiting.request_id` and moves it to how the continuation ended: `completed`, `failed`, or `interrupted` for a stop. A continuation that stops again moves the turn to its new wait.
- **The turn's outputs travel with it.** The continuation descriptor saved with the question now carries the turn's generated outputs (`turn_outputs`, at most 10). When the reply is written after the answer, a queued export's status is read again, so a completed export is the file the reply names, and a running one is the background hand-off. If the agent wrote no text and the turn already has the owed file, the reply names that file.
- **The V2 page.** The stream client treats `waiting_on_person` as a terminal frame. A reconnect that finds a waiting status reports the wait instead of an error. The page then reloads the conversation and shows the form from the server's saved state: pending questions for a question, pending credential requests for credentials. A turn that waits on the person shows no retry line.

### Orchestration runs

- An interaction event from a run carries `waiting` with subject `orchestration_run`.
- The run's summary row carries `waiting` when its first waiting step waits on the person.

### Workflow runs

- Every runtime waiting state now reads as `waiting` / `needs_you`, `waiting_recovery` included.
- A recovery gate's waiting reason is `recovery` with the new action `decide`. Every waiting row carries `choices`, from the gate when it is read live and from the kind otherwise. Action keys (`cancel`, `retry`, `approve`, `open_run`) are unchanged.
- The V2 card labels a decision "Needs your decision", says "A task failed. Review it, then retry the task or cancel the run.", and offers a "Review and decide" link to the run page next to the existing "Cancel run". There is no retry button on the card: the run page shows what failed. The hand-off card, the plan's run summary and the workflow workbench use the same label.

### Alerts

- A new notification type `waiting_on_you` (hourglass icon, warning color). The V2 bell labels it "Waiting on you".
- **Workflow runs:** always, when the run reaches a new gate. The alert links to the run on the Workflow activity page (with the group scope for a group's workflow) and is removed when the gate changes or the wait ends.
- **Chat turns and orchestration runs:** under the rule the reply-complete notification uses, which is personal conversations.
- Each alert's idempotency key is the wait's own key (subject, kind and request), so projecting the same wait twice returns the first alert. Claiming a question's or credential request's continuation removes its alert.
- A send-time action review raises no alert: nothing was saved yet, and the person is on the page.
- Alerts never stop the work that raised them; a failure is logged as a warning.

### When the old frame names can go

The classic chat page reads the three classic frames to show its forms, and does not read `waiting_on_person`. For this release the server sends both. The classic frames can be removed in the first release after 1.0.194 in which the classic page reads `waiting_on_person` and loads its forms from saved state, as V2 does, or no longer runs agent turns. Until then they stay, and they carry `waiting`.

### Not changed in this fix

- The question's text is shown as the agent wrote it. In check-before-display mode the question's text is not scanned before display. Scanning it is a separate change.
- The resumed agent is not told about the turn's earlier outputs as a typed fact. The outputs are counted by the reply and its outcome record only.
- Microsoft 365 approval and sign-in waits in classic chat keep their own frames and cards.

### Files Modified

- `application/single_app/functions_person_wait.py` (new): the typed wait and its builders. It holds no storage, so the chat retry owner, which reads it, keeps its imports clear of the application configuration.
- `application/single_app/functions_person_wait_alerts.py` (new): the `waiting_on_you` alert, raised and removed.
- `application/single_app/functions_chat_content_checks.py`: a frame carrying a valid wait is not withheld.
- `application/single_app/route_backend_chats.py`: the waiting stream status, frames and outcome; the status route's waiting answer; `_person_wait_frames`; the turn's outputs in the continuation; `_current_turn_outputs` and the resumed reply.
- `application/single_app/functions_chat_retry.py`: `waiting` on the attempt record, `waiting_of`, `finish_without_reply(waiting=)`, `end_wait`, `end_chat_turn_wait`.
- `application/single_app/agent_delegation_runtime.py`: `turn_outputs` in the continuation descriptor.
- `application/single_app/route_backend_action_credentials.py`, `route_backend_user_input.py`: end the turn's wait when its continuation ends; remove the alert on claim.
- `application/single_app/functions_orchestration_execution.py`, `route_backend_orchestration.py`: the run's wait on events and summary rows.
- `application/single_app/functions_workflow_chat_delivery_status.py`: recovery as a decision; `choices` on waiting rows.
- `application/single_app/functions_workflow_runtime.py`: the workflow run's alert follows its gate.
- `application/single_app/functions_notifications.py`: the `waiting_on_you` type.
- `application/v2_ui/src/lib/personWait.ts`, `personWaitSync.ts` (new); `sse.ts`, `chatStore.ts`, `chatRetryAttempts.ts`, `workflowRunStatus.ts`, `workflowHandoffs.ts`, `workflowWorkbench.ts`; `notifications.ts`; `components/chat/WorkflowRunCard.tsx`, `WorkflowProposalRunSummary.tsx`.
- `application/single_app/config.py`: version 1.0.194.

## Validation

### Before and after on run 23's saved data

The cases are replayed from the shapes of the saved records (no ids or text from the run).

| Case | Before (Development) | After (1.0.194) |
|------|----------------------|-----------------|
| NASA-02 t3, stream in check-before-display | Question frame withheld; 2 frames; session closed without a terminal frame; status `completed`; outcome `completed`; status route `error` | Classic frame and `waiting_on_person` sent; 4 frames; status `waiting_on_person` with the wait; outcome `waiting`; status route `waiting_on_person` |
| NASA-02 t3, reply after the answer | `file_created: false`; reply is the no-file note; attempt still `interrupted` and waiting | `file_created: true`; reply names `exceptions.csv`; attempt `completed` with no wait |
| TRIB-10, status row for a recovery gate with choices `[retry, cancel]` | `running` / `running`; waiting `{recovery, open_run}`; card "Running" | `waiting` / `needs_you`; waiting `{recovery, decide, choices: [retry, cancel]}`; card "Needs your decision" with "Review and decide" |

The TRIB-10 row was computed from the same saved inputs through the status module of unchanged Development and of this change. No Retry or Cancel was pressed on the blocked runs.

### Tests

- New: `test_person_wait_state.py` (the typed wait, the content check, the attempt record, workflow states, alerts), `test_chat_stream_waiting_terminal.py` (the run 23 stream before and after), `test_agent_resume_turn_outputs.py` (the run 23 reply before and after, a running export, a vanished export, no file).
- Updated: `test_chat_content_streaming.py`, `test_orchestration_run15_findings.py`, `test_workflow_chat_delivery_status_route.py` (including a live recovery gate), `test_workflow_handoff_lifecycle.py`, `test_guided_user_input_routes.py`, `test_agent_paths_run17.py`, `test_orchestration_run_hydration_routes.py`, `test_action_runtime_recovery.py`, `test_v2_workflow_run_status.mjs`, `test_v2_workflow_delivery_messages.mjs`, `workflow_handoff_client_probe.mjs`, `ui_tests/test_v2_workflow_run_card.py`, `ui_tests/test_v2_workflow_status_freshness.py`.
- The test files that use the changed modules were run one process per file. The full suite runs in CI.

### Limitations

- After the merge, NASA-02 turn 3 should be run again on the test deployment: the form should show live, and the answer should end with the file.
