# UI Test Suite Repair and Random Ids on Plain-HTTP Hosts Fix

**Version: 1.0.336**

Fixed in version: **1.0.336**, recorded in `application/single_app/config.py`.

## Issue

Two problems, found together.

1. **The UI test suite was not run, and many of its files failed.** No workflow ran most of
   `ui_tests/`: the browser assets workflow ran two files and the staging smoke test ran one.
   Run file by file on Development at 1.0.305, 152 of the 499 `ui_tests/test_*.py` files failed
   (about 1,330 tests), 178 passed and 167 skipped because they need a live deployment.
   `test_v2_orchestration_workflow_handoff_card.py` could not even be collected.
2. **Sending a chat message failed on a plain-HTTP host that is not localhost.** Browsers offer
   `crypto.randomUUID` only in secure contexts (HTTPS and localhost). Nine places in the V2 UI and
   seven in the classic scripts called it without checking that it exists, on the paths that send,
   retry and edit a message, resume a held action, answer a guided question and save a new agent.
   On such a host they threw `crypto.randomUUID is not a function`. Twelve other places in the V2
   UI already checked.

## Root cause

The UI tests fell behind the application because nothing ran them. The failures grouped by cause:

| Cause | Files | What changed |
|---|---|---|
| A request the test's stubbed API did not answer | about 55 | The V2 Admin Settings page reads the document readiness checklist on every load (1.0.53). Several chat harnesses did not use the shared answers for the chat's background polls. One harness did not answer group workflow run steps. |
| Template source read by exact markup | 13 | Admin Settings moved from one template into `templates/admin/_panes/`. |
| Script-style files under pytest | 8 | The page was set only by the `__main__` runner, so under pytest every page check got `None`. |
| `crypto.randomUUID is not a function` | 9 | The application bug above: the tests serve the app from a plain-HTTP test host. |
| An application module imported without its folder on the path, or without a Cosmos client | 4 | The UI conftest did not install the in-memory Cosmos client the functional conftest does. #44: the hand-off card test read `LEGACY_PLAN_MESSAGE` as a literal after it became a re-export of `functions_orchestration_failures`. |
| A control the test waits for is not shown, and one-off assertions | 112 | Page changes, file by file: see "Page changes" below. |

## Technical details

### Random ids

- `application/v2_ui/src/lib/randomUuid.ts` (new): `randomUuid()` returns `crypto.randomUUID()`
  where it exists and otherwise builds the same version 4 UUID from `crypto.getRandomValues`, which
  every context has. `chatStore.ts`, `endpoints.ts`, `chatRetryAttempts.ts`, `actionRecovery.ts` and
  `UserInputCards.tsx` use it.
- `static/js/chat/chat-utils.js`: the same `randomUuid()` for the classic scripts, used by
  `chat-streaming.js`, `chat-retry.js`, `chat-action-recovery.js`, `agent_modal_stepper.js` and
  `workspace/group_agents.js`.
- The ids keep the UUID format, so the server's submission id and nonce checks are unchanged.

### Application fixes found by the runs

The first run on Linux failed three tests that were right, and the local runs that followed (one with
the CPU slowed four times) and the Linux runs after them found four more. Each bug was reproduced locally, and each fix has a regression test that fails
without it.

- **A new identity's form opens with a method it offers.** A new draft started with the API key
  method, and an effect in `IdentityEditorDialog.tsx` corrected it after the first render to a
  method the workspace offers. A public workspace feeds only File Sync, so the correction always
  ran, and a name typed before it committed was written from the earlier draft, putting API key
  back. The method list then showed Username/password (its first option) while the form had no
  username field. `withAllowedAuthType()` (new, `identityFields.ts`) picks a valid method, and
  `IdentityWorkbenchSection.tsx` applies it when the editor opens and when a conflict refresh
  rebases the draft. The dialog applies it in the same change when a capability is turned off.
  A saved identity keeps its method whenever it is offered. The effect stays only as the fallback
  for the offered methods changing while the dialog is open. Personal, group, public and global
  identities all open this one editor. Test: `ui_tests/test_v2_identity_editor_auth_method.py`
  types the name in the same task that renders the editor.
- **An alert acknowledged elsewhere closes even while its window is opening.** Bootstrap ignores
  `hide()` during a modal's show transition, so `retireWorkflowAlerts()` in `static/js/notifications.js`
  lost the close when a poll or another tab acknowledged the alert in that window. The sound
  stopped and the window stayed. The modal's own `show.bs.modal` and `shown.bs.modal` events now
  track the transition. A close requested during it is held, and runs at `shown.bs.modal` only if
  the window still shows that alert and the alert is not pending again. A held close is cleared once
  used and when the window closes, so it never closes the next alert. Test:
  `ui_tests/test_workflow_alert_classic_ack_during_show.py` slows the opening so the acknowledgment
  lands inside it, by poll and by broadcast, and checks that a new alert shown next stays open.
- **Try again returns the keyboard once the failed read has rendered.** `tryAgain` in
  `NotificationsPage.tsx` waited one animation frame for the explanation and its **Try again** button
  to come back. On a slow device React had not rendered them by then, so the keyboard stayed on the
  list. The press now sets a flag, and an effect on the read's state returns focus once the failed
  read has rendered. It does so only after **Try again**, and only while focus is still where the
  press left it (the list, or the page when the browser dropped it). A successful read, a change of
  view and leaving the page clear the flag. Test: `ui_tests/test_v2_notifications_try_again_focus.py`
  runs it with the CPU slowed four times. A failed read that **Try again** did not start leaves
  focus where it is, and so does focus moved elsewhere in the meantime.
- **Mark read and Dismiss hand the keyboard on once the refreshed list has rendered.** The pressed
  button is disabled while its change is sent, so the browser drops focus on the page, and
  `recoverFocus` in `NotificationsPage.tsx` then waited one animation frame after the list was read
  again. On a slow device that frame came before React rendered the answer, so focus went to the old
  row's **Mark read** button, which the answer then removed, leaving focus on the page. The notice's
  id is now kept in state once the read has answered, and an effect moves focus after the answer
  has rendered: to the row's first control, or to the list when the row has gone, only if focus is
  still on the page. Test: `ui_tests/test_v2_notifications_row_action_focus.py` holds the list read,
  then answers it with React's scheduled renders held back 150 ms, so the frame always comes first.
  It fails 3 of 3 without the fix, for Mark read and for Dismiss.
- **Ask AI's reload steps focus their button once it has rendered.** `focusById` in
  `WorkflowAskAiTab.tsx` focused on the next animation frame after a step change. On a slow device
  **Keep editing** did not exist yet, or **Reload workflow** was still disabled from the reload in
  progress, so the focus call did nothing. The target id is now kept in state and focused from an
  effect after the step has rendered. Test: `test_reload_steps_hand_the_keyboard_on_when_a_slow_device_draws_late`
  in `ui_tests/test_v2_workflow_ask_ai.py` holds React's renders back for both steps; it fails 3 of 3
  without the fix.
- **Choosing an instruction reference no longer takes the keyboard back a frame later.**
  `insertMention` in `AgentInstructionsFields.tsx` refocused Instructions and placed the caret on the
  next animation frame. A reader who moved to the next field within that frame had the keyboard taken
  back, so what they typed went into Instructions: an unthrottled run of
  `test_instruction_references_and_generation_never_overwrite_newer_draft` failed 2 of 5 this way, its
  brief typed into Instructions. The caret is now placed from a layout effect in the commit that
  writes the reference, and only while focus is on Instructions, its suggestions, or dropped with a
  clicked suggestion. Test: `test_moving_on_right_after_choosing_a_reference_keeps_the_keyboard` in
  `ui_tests/test_v2_workspace_authoring.py` delays animation frames and moves to the brief right after
  Tab; it fails 3 of 3 without the fix.
- **An alert that arrives while another is acknowledged is still shown.** Acknowledging an alert also
  marks it read, so the server's unread count falls by one. When another alert arrived before the
  count was read again, the count came back unchanged: `useWorkflowAlertRuntime.ts` only reads the
  alerts when the count rises, so the new alert waited for the five-minute safety read. The same
  happens after a read or dismissal made here. A count read that follows a change made in this tab now
  reads the alerts whenever anything is unread. CI failed
  `test_medium_and_large_sizes_open_directly_and_large_minimizes` this way. Test:
  `test_an_alert_arriving_while_one_is_acknowledged_is_still_shown` in
  `ui_tests/test_v2_workflow_alert_notices.py` holds the acknowledgment's answer until the next alert
  is on the server; it fails 3 of 3 without the fix.

### Test repairs

- `ui_tests/fixtures/v2_pending_action_stubs.py`: `ADMIN_BACKGROUND_READ_PAYLOADS` lists the Admin
  Settings readiness read beside the chat's background polls, answered as a deployment where
  documents are not set up. `answer_background_poll` answers both. The Admin Settings fixture
  (`v2_admin_settings.py`), the notification bell harness (and the workflow run card, run wait
  and hand-off run status suites built on it) and the chat workflow results harness call it.
- The admin source-reading tests read Admin Settings through `read_composed_template` from
  `functional_tests/test_support/templates.py`, which inlines the pane partials, as the functional
  tests already do.
- `ui_tests/fixtures/orchestration/harness_build.py`: `script_page_fixtures` gives a script-style
  file the pytest fixtures that do what its `__main__` runner does: one harness page per module, the
  harness reset before each page check, and the module's `_PAGE` set for its duration. The eight
  files bind it; their `__main__` runners are unchanged.
- `ui_tests/conftest.py` installs the in-memory Cosmos client when no account is configured, as
  `functional_tests/conftest.py` does.
- The hand-off card test reads `LEGACY_PLAN_MESSAGE` from `functions_orchestration_failures`; two
  files put `application/single_app` on the import path.

### Page changes

The remaining 112 files were brought up to date with the pages as they are now, area by area.
The most common changes:

- **Documents readiness.** Since 1.0.53 the V2 UI offers Upload, the composer's Documents control
  and `#` document mentions only when the bootstrap reports `features.documents_available`. The
  stub bootstraps now report it; `ui_tests/fixtures/v2_documents_ready.py` (new) does so for the
  workspace suites built on the shared authoring fixture.
- **Document sources.** The composer's "Search in" select became the Document sources picker, read
  from `/api/v2/document-sources`, and chat requests send one `document_source_selection` instead
  of `selected_document_ids`, `tags` and the scope fields.
- **Moved and renamed controls.** Workflow tasks are edited in the task builder; Admin Settings
  sections moved into new tabs and its sidebar is built from `admin_settings_nav.py`; plan phases
  are "Gather evidence" and "Prepare answer"; guided questions end with "Review answers" and "Use
  these answers"; recovery details sit in collapsed disclosures; on phones the notification bell
  is in the page header and workspace sections sit behind a "Workspace sections" button.
- **New reads the closed stubs did not answer**, such as the agent send preflight
  (`/api/action-recovery/context`, `/api/chat/action-health`), the Preferences tab reads, run steps,
  `/.auth/refresh` and the start-mode preference write.
- **Timing.** The bootstrap is re-read on focus only after 15 seconds, so tests that rely on a
  refocus move the page clock. Races that showed under load (a reply landing before a route change,
  a drag during a canvas animation, a poll scheduled after a single clock jump) now wait for the
  state they need.
- **Classic scripts.** Harnesses serve the ES modules that `workspace_workflows.js`,
  `workflow-activity.js` and `chat-message-export.js` now import.
- **Side-by-side runs.** The workflow run card and notification bell suites, which other files
  import, build their esbuild harness under a per-process name, so files that share them can run at
  the same time without one deleting the bundle another is serving.
- `functional_tests/test_m365_chat_action_cards.py`, which one UI test runs for its transcript,
  patches the model client in `functions_model_endpoint_runtime`, where it is created now.

Tests that were right and found an application bug were left failing and listed in
`ui_tests/known_failures.txt` with a `product:` reason; see "Product bugs found" below.

### Running the suite in CI

- `scripts/run_tests.py ui` runs one `ui_tests/test_*.py` file per pytest process, with `--shard`,
  `--jobs` and `--file-timeout`, as the functional suite does. `--prepare-ui-build` copies the V2
  build to the two `ui_tests/artifacts` folders some tests serve it from.
- `ui_tests/known_failures.txt` (new) lists the UI tests still failing because of an application
  bug, with the functional list's
  format and rules: listed tests run as strict expected failures, and the list may only shrink.
  `ui_tests/conftest.py` applies it; the known-failures plugin is registered once per test folder.
  `scripts/check_known_failures_shrink.py --list` checks either list.
- `.github/workflows/ui-test-suite.yml` (new): builds the V2 UI once, runs the suite in eight
  shards of three files at a time on pull requests into Development (when the application or the
  tests' shared code changed), Staging and main, and reports one `ui tests` check.
- For a failed file, `run_tests.py` prints each failing test's summary line before the end of its
  output, so a long failure message cannot hide which test failed.
- `run_tests.py ui --trace-dir FOLDER` keeps a Playwright trace of each failed test, one folder per
  test file. The workflow passes it and uploads the folder only when a shard fails, as
  `ui-test-traces-shard-K`, kept for three days. The tests run against test doubles in a job with
  no secrets.

### Running on Linux

The workflow's first full run was also the suite's first on Linux. Fixes for what differs there:

- On Linux, `esbuild/bin/esbuild` is the native executable; on Windows it is a node script. The two
  harness builders (`fixtures/orchestration/harness_build.py`, `fixtures/agent_delegation/harness_build.py`)
  and two seam checks (`test_v2_group_actions.py`, `test_v2_group_file_sources.py`) started it
  with `node`. They now use `esbuild_command()` from `functional_tests/test_support/node_tools.py`,
  as the functional tests do.
- `test_v2_followup_citations.py` named its functional test with a backslash path.
- Two waits that a faster runner wins: the classic Content Screening toggle turns itself back off
  when the change is refused, before `check()` can read it, so the test clicks it and checks that it
  is off; and the dashboard's stacked-bar drill-through finds its chart again after going back, as
  the charts mount a second time.
- No file reference in `ui_tests` resolves only on a case-insensitive file system.
- `run_tests.py ui` downloads tiktoken's encodings before the run, as the functional run does. UI
  tests that drive the real orchestration routes count tokens, and with a cold cache the network
  guard stopped the download, so their composing step failed (`test_v2_orchestration_recovery_backend.py`,
  `test_v2_followup_citations.py`).
- A faster runner also reached a page before it was ready, each reproduced locally with CDP CPU
  throttling or an earlier action before the fix: the group agent editor sets itself back to step 1
  about 100 ms after opening, so `test_shared_workspace_secret_editing.py` waits for its
  "Step indicators initialized" message; the action editor's leave guard is registered after its
  first render, so `test_v2_agent_action_ask_ai.py` presses Back once the editor can be edited; and
  the notifications filter's read goes out after the summary clears, so
  `test_v2_notifications_page.py` releases it once it is held.
- The second Linux run found three more of the same kind, each reproduced locally before the fix:
  - The group page learns a Call agent draft is unsaved one render after the editor shows it, so
    `test_v2_group_workspace_shell.py` presses Back once the page's unsaved-changes notice shows.
    Delaying React's scheduled work reproduced it.
  - The workflow diagram fits itself a frame or more after its nodes render, and that fit undid an
    earlier keyboard zoom, so `test_v2_workflow_flow_inspection.py` presses the arrow key after the
    first fit. A key press before the fit reproduced it.
  - After a run, the chat reads the conversation's messages again. The closed API of
    `test_v2_orchestration_plan_editor_backend.py` now answers that read from its backend's store,
    for the open conversation only, and the test waits for it. Keeping the page open past the
    assertions reproduced it.
- The orchestration harness's credential-requirements readout wraps anywhere, as its repository
  readout does, so the 390 px overflow check measures the form with wider fonts.

### Reads that ran ahead of the page

Each CI round turned up a few races of one kind: a read straight after a change, with no wait for
the page to show the change. The rest were looked for before the next push.

- A search of `ui_tests` for one-shot reads (`inner_text`, `text_content`, `evaluate`,
  `bounding_box`, `count`, `is_visible`, a recorded request) right after a store seed, a click, a
  fill, a viewport change or a navigation. Unsafe ones now wait with `expect()` or a poll on the
  same condition, never a fixed sleep, and check what they checked before. Among them:
  - The orchestration harness mounts with a scheduled render, so the elicitation, composer, plan
    card, plan editing, drawer, run hydration, approval resume and planning retry files wait for the
    card they read. `test_v2_orchestration_elicitation.py` failed in CI this way; holding React's
    scheduled work back reproduced the exact message.
  - `test_v2_composer_picker_overlays.py` waits for the picker panel to fit the viewport after a
    resize or scroll before measuring it. The panel repositions on the browser's resize event, which
    fires on the frame after `set_viewport_size` returns; a trace of the box read straight after the
    resize showed CI's numbers (height 319 in a 320 px viewport), then the fitted box (height 189).
    The panel is not too tall; the test read it a frame early.
  - Request checks wait for the request a change sends: the member lists' join-request read (sent
    after the member list), Activity Logs' filter reads, the public Activity feed's limit, the
    workflow list read, and the workspace authoring catalogue and agent list.
  - The composer shows Documents, Chat tools or Manual controls by layout, and the chat picker
    helpers chose between them before the composer rendered; they now wait for one of them first.
- A run of every file with the CPU slowed four times (CDP `Emulation.setCPUThrottlingRate`, not
  committed) found the two application bugs above and these test races, each reproduced under the
  throttle before the fix and passing after:
  - On a phone, the group's route renders after the address changes, and the workspace closes its
    sections menu when the route renders. The two workflow files opened the menu in between; they
    now open it once the group's section links exist.
  - The members tests changed the server "after loading" before the page had loaded: Priya's request
    was handled elsewhere before it was listed, and a lock, demotion or removal landed during the
    access re-check the workspace makes after loading, which found the change first (a removal) or
    reported it twice (a demotion). They now wait for the control they use next, and for that
    re-check to finish, before the change.
  - The Try again test pressed Refresh while the previous filter's read was still loading, when
    Refresh ignores a press; it now waits for that read to settle.
  - The saved-analysis API double did not answer `/api/v2/document-sources`, which the V2 Documents
    picker reads when it opens; a fast run ended before the read.
  - The Notifications page harness is shared with the Try again and row-focus files. Each test process
    now builds it under its own name, as the bell and run card harnesses do, so one file's teardown
    cannot delete the bundle another is serving.
- `functional_tests/test_source_review_chromium_startup.py`: the stalled-driver test read the shared
  Chromium probe without the lock its first caller holds while starting and storing it. When the
  driver started before the probe was stored, the test found none, never waited for the driver to
  finish, and the next call returned the timed-out answer. The app reads it only under that lock, so
  this was the test's race; it now reads the probe under the lock and checks it found one.
- Two orchestration recovery races CI found:
  - `test_fresh_scoped_step_clears_disconnect_and_fences_delayed_running_poll` held the steps reads
    before the page had finished its own check after the dropped stream. When the page's steps read
    started in between, the hold kept that check open, and the test's reconcile joined it without a
    read of its own. The test now waits for the page's check to finish first.
  - `test_expired_publication_reports_uncertainty_instead_of_an_unsaved_claim` opened the running
    activity just as the page's five-second status poll found the ended run and replaced that
    activity with its outcome. Check saved status is only offered once the run has ended, so the test
    now waits for that before checking. The recovery helper also clicks with short timeouts inside its
    retry loop, so a disclosure replaced while being clicked is found again on the next attempt.
- `test_v2_control_center_groups.py`: after Refresh groups, the filter check waited for the forced
  reload's network answer, not for the page to apply it. A filter change before then rightly carried
  `force_refresh` over, so the check failed when the page was slow to apply the answer. The test now
  gives the group another member once the bulk action's own reload is answered, waits for the page
  to show that count (only the Refresh reload carries it), and checks the read the filter starts.
- Classic modals closed straight after opening: a Bootstrap modal is visible as soon as its show
  begins, but Bootstrap ignores `hide()` until the show's transition ends, so a Close clicked in that
  window is dropped and the modal stays open (`modal fade show`, `aria-modal="true"`: the state a
  failed CI run of `test_classic_safety_review_and_access_restricted.py` recorded, and the state a
  Close clicked during the show leaves locally). `ui_tests/fixtures/bootstrap_modal.py` (new) waits
  until Bootstrap has finished showing a modal. The safety review's `_open_review`,
  `test_content_screening_classic.py` (Cancel on the delete confirmation) and
  `test_workflow_alert_classic_acknowledgment.py` (Close after reopening from the banner) wait for it
  before closing. Five more tests close a modal the same way but run only against a deployment
  (`SIMPLECHAT_UI_BASE_URL`), so they are left unchanged.
- `test_v2_document_provenance.py` (Open run to a workflow the list lacks): the list the tests open
  held a running workflow, so the page polled the list every 2.5 seconds, and a poll landing while
  Open run was followed was counted as one of its reads (1 run in 6 at four times slower). The lists
  these tests open now hold no running workflow.
- `ui_tests/fixtures/workflow_task_builder.py` (`drag_to`): the workflow canvas lays itself out
  again once a drag starts, which moves the drop line by up to 270 pixels. The helper dropped where
  the line had been before the drag and, when the shift was large, missed it, so the move was never
  offered (`test_v2_workflow_loops.py`, 2 runs in 12 at four times slower). It now aims at the
  line's current place until it stays put, then drops.
- `test_v2_composer_picker_overlays.py`: `settle_panel` no longer has an empty `except`; a panel that
  never settles is left to the box checks that follow, which name the edge it crosses.
- Only slower than its timeout under the throttle, so left unchanged: `test_model_endpoint_capacity_editor.py`
  (`test_explicit_model_routing_round_trip[admin]` and `test_custom_api_key_header_and_prefix_round_trip`)
  waits 5 seconds for the endpoint editor to finish opening again after a save. A profile shows
  `renderIconPickerOptions` in `agents_common.js` building the full Bootstrap icon list for each
  model's icon editor on every open: 1.3 to 2.8 seconds of DOM work per open unthrottled, past 5
  seconds at four times slower, and long enough at that speed to block the next click for 30 seconds.
  `test_admin_shared_ai_connections_classic.py` failed once the same way at four times slower (its
  endpoint editor's Save button never stable) and passed when run again.

### Files modified

- Application: `v2_ui/src/lib/randomUuid.ts` (new), `lib/identityFields.ts`,
  `components/identities/IdentityWorkbenchSection.tsx`, `IdentityEditorDialog.tsx`,
  `pages/NotificationsPage.tsx`, `components/workflows/WorkflowAskAiTab.tsx`,
  `components/workspaceAgents/AgentInstructionsFields.tsx`, `lib/useWorkflowAlertRuntime.ts`, `static/js/notifications.js`, `stores/chatStore.ts`, `lib/endpoints.ts`,
  `lib/chatRetryAttempts.ts`, `lib/actionRecovery.ts`, `components/chat/UserInputCards.tsx`;
  `static/js/chat/chat-utils.js`, `chat-streaming.js`, `chat-retry.js`, `chat-action-recovery.js`,
  `agent_modal_stepper.js`, `workspace/group_agents.js`.
- Tests: `ui_tests/conftest.py`, `ui_tests/known_failures.txt` (new),
  `ui_tests/fixtures/bootstrap_modal.py` (new),
  `ui_tests/test_v2_notifications_row_action_focus.py` (new),
  `ui_tests/fixtures/v2_documents_ready.py` (new), the fixtures above, the two harness builders, the 119 test files repaired, `functional_tests/test_support/known_failures.py`,
  `functional_tests/test_m365_chat_action_cards.py`,
  `functional_tests/test_random_uuid_plain_http_fallback.py` (new).
- CI and scripts: `.github/workflows/ui-test-suite.yml` (new), `scripts/run_tests.py`,
  `scripts/check_known_failures_shrink.py`.
- Docs: `docs/contributing/testing.md`.

## Product bugs found

These tests are right and the application is not. They are listed in `ui_tests/known_failures.txt`;
each fix removes its lines.

| Test file | What the application does |
|---|---|
| `test_chat_collaboration_invite_toast_button.py` | The pending-invite toast shows its text without the **Review invite** button. |
| `test_chat_workflow_results.py` (4) | A question about a workflow result that the server refuses disappears from the chat. |
| `test_content_screening_classic.py` | With screening off, documents still held for review can be selected for chat and download on the classic page. The server check is unchanged. |
| `test_admin_shared_ai_connections_classic.py` (2) | The classic connection editor repeats two field ids, and stays open when a save finishes during its opening animation. |
| `test_v2_admin_global_agents_actions.py` | Discarding unsaved Admin Settings to open an editor reports a navigation error in the console. |
| `test_v2_group_documents.py` | A legacy group document link into an existing conversation loses its document. |
| `test_v2_workflow_run_wait.py` (2) | A plan waiting for a workflow says only "Waiting for results", not which workflow or for how long. |
| `test_v2_workspace_authoring.py` (3) | Returning from **New action** to an unedited agent makes its next save conflict, and a failed **Process specification** shows no error. |

One more entry is not an application bug: `test_m365_pending_action_cards.py` runs the functional test
`test_m365_chat_action_cards.py` for its transcript, and that test is itself a functional known failure.

## Validation

- `test_random_uuid_plain_http_fallback.py` runs both helpers in Node with `randomUUID` removed and
  checks they return distinct version 4 UUIDs, that the fixed files use them, and that no file in the
  V2 source or the classic scripts calls `randomUUID()` without checking it exists. Its scan flags
  each of the fixed files as they were before.
- The nine files that failed on `randomUUID` no longer report it.
- UI suite, file by file on Windows, on this branch before Development 1.0.324 was merged in: 486 of
  500 files passed or skipped. Nine of the other 14 hold the tests now listed as known failures. Four
  passed when rerun on their own, and `test_v2_orchestration_recovery.py` had races that are fixed here.
- Every changed UI test file passes on its own, and again with the CPU slowed four times (except the
  capacity editor case listed above, unchanged).
- The UI test suite workflow runs every file on the pull request.
