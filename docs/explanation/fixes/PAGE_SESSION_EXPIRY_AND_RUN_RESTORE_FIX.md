# Page Session Expiry And Run Restore Fix

**Version:** 1.0.82
**Area:** V2 UI (`application/v2_ui`), plus one field on the orchestration run rows
**Source:** Test run 18 (build 1.0.64), finding 8 ("Page"); test run 18A (build 1.0.64, gather-again on), finding F3

## Issue

### A. Session expiry

During test run 18 the hosting platform's own sign-in ended for nine open tabs within one minute:

- `/.auth/refresh` returned 401 on every tab, 37 times. The platform's refresh token had expired, so the page could not renew the session.
- The page showed its "session needs to be renewed" banner, but its pollers kept firing. 319 polls failed in that minute: run reads, pending forms, pending questions, the run list, saved turns, the notification count, workflow run status and bootstrap.
- A full reload signed in again without a prompt, and nothing was lost.

### B. A running run is not shown after a reload

- After the reload, three tabs whose runs were still working showed no working state and no Stop button.
- Later, a form that one run was waiting on was answered in another tab. The run's own tab then showed neither the form nor Stop.

### C. "Couldn't finish... Retry" while the server gathers more by itself (run 18A)

- The first attempt of a turn ended `answer_states_gap`: its answer said that part of what was asked was not in what was gathered.
- The reply showed "I couldn't finish all of this request... Another search or read may find it. Retry delivers the answer as it stands."
- The server's next attempt (`automatic_continuation`), which gathers more, started by itself 27 seconds later.

## Root Cause

### A

- Nothing paused the pollers. Each poller treats a failed read as transient and tries again on its own timer, so an ended session meant a steady stream of failures from every tab.
- The banner only offered the app's own sign-in in a new tab (`/login`). That renews SimpleChat's session but not the platform's. The platform's session is renewed by a top-level navigation to the platform's sign-in, which a page's own requests cannot make because they cannot follow the identity provider's redirect.

### B

Reproduced first with `functional_tests/test_v2_page_session_and_run_restore.mjs`, which runs the real stores and restore code against the run states the server reports.

- **Running** and **`finalization_status: pending`**: these restored correctly in isolation.
- **Waiting between automatic continuation attempts**: reproduced. Every `waiting` run was left out of the working state and of Stop ("a durable wait does not own the Stop button"). The page could not tell a run waiting on the person (a form, credentials) from one the server was still advancing, so neither showed Stop.
- **A failed attempt the server goes on from** (`turn_continues`): reproduced. A restored failed attempt was settled as the turn's end and not tracked, so the next attempt the server started was never followed. Runs restored through the saved-planning path (`resumed`) were also excluded from following the next attempt.
- **A form answered in another tab**: reproduced. The form cards were read once, when they opened, so nothing in the other tab cleared them.

### C

- During a live stream the page already held a failed attempt the server goes on from (`turn_continues`): it showed "Trying another way" and followed the next attempt.
- The attempt's saved reply ignored that signal. The server saves the failed attempt's reply and marks it replaced only once the next attempt starts. Until then, a reply read from the server (a messages reload, the conversation opened again, another tab) showed its failure text, and its notice offered Retry, for as long as the server took to prepare the next attempt.
- `normalizeOrchestrationAttempt` left `turn_continues` out when the server stopped saying it. The page merges each read into its saved attempt, so a stale value would have stayed.

## Fix

### A. One gate for every read, and a renew action

- `whenAppSessionUsable()` (`stores/appSessionStore.ts`) is the one gate. `requestWithStatus` (`lib/apiClient.ts`), which every GET and HEAD goes through, waits there while the session status is `required`. Every poller is a read through it, so all of them pause in one place, with no change to any poller.
  - The gate opens when the status becomes `ready` (renewed) or `changed` (another account, which the page reports on its own).
  - A waiting read whose caller aborts is rejected with `AbortError`. It is dropped and never sent later.
  - Reads on a usable session are not delayed: the wait applies only while the status is `required`.
  - Writes are still refused at once (`checkWriteSession`), so nothing is held back silently.
  - The session check itself (`verifyAppSession`) reads directly and is not gated, so the banner's checks still work.
- `requireSignIn(revision, cause)` records which sign-in ended:
  - `platform`: the platform turned a request away and would not renew itself, or redirected to `/.auth/login/`.
  - `app`: SimpleChat's own session answered `requires_reauth`, the idle-session heartbeat was refused, or there is no platform layer in front of the app.
- For a `platform` cause, the banner (`SessionNotice.tsx`) offers **Renew sign-in**. This is a top-level navigation to `/.auth/login/aad?post_login_redirect_uri=<this page's path, query and hash>`, built by `apiUrl(platformSignInPath())`. The banner says that this reopens the conversation and to copy any unsaved text first. For an `app` cause, the banner keeps the existing sign-in in a new tab.

**Which navigation renews silently.** Checked against the deployment templates:

- `deployers/bicep/modules/appService.bicep` sets `unauthenticatedClientAction` to `RedirectToLoginPage`, or to `AllowAnonymous` when Teams SSO is on.
- A reload renews the platform session only under `RedirectToLoginPage`, which is why the reload worked in run 18.
- The platform's sign-in endpoint with a return path renews it in both configurations. While the identity provider's own session is valid, it does so without a prompt.
- So the banner uses the sign-in endpoint.
- When the API is on its own origin (`VITE_API_BASE`), the return address is this page's full URL. The platform returns there only if that origin is in its allowed external redirect URLs.

### B. Any open run shows as working, with Stop

- **Server** (`route_backend_orchestration.py`): this is the only backend change, kept minimal. Run rows (list and detail) of a `waiting` run carry `waiting_on`.
  - `person`: a waiting step waits on `user_input` or `action_credentials`.
  - `work`: the run is waiting on anything else, such as a scheduled check or the next continuation.
  - The value is read from each waiting step's typed `wait.kind`, the same field the continuation reads.
- **Client** (`lib/orchestration.ts`):
  - `isOrchestrationRunWaitingOnPerson`: true for a `waiting` run unless the server says `work`.
  - `isOrchestrationRunOpen`: true for a pending run, or a failed attempt with `turn_continues`.
  - `isOrchestrationRunWorking`: true for an open run that is not waiting on the person.
- **Stop** (`selectComposerRunInFlight` in `stores/orchestrationStore.ts`, used by `Composer.tsx`): a followed run owns Stop unless it waits on the person.
- **Restore after a reload**:
  - `orchestrationResume.ts` follows the newest run whenever it is open, a failed attempt with `turn_continues` included.
  - `applySavedPlanningTurn` in `orchestrationController.ts` shows the working state for any working run.
  - `reconcileOrchestrationRun` follows the server's next attempt for every followed run, including `resumed` ones. Following only finds the server's next attempt; it never starts one.
- **A form answered in another tab**:
  - `syncUserInput()` (`lib/userInput.ts`) re-reads the conversation's pending forms and drops those the server no longer lists. The form cards use it when they open.
  - `loadOrchestrationRecovery` also calls it whenever a followed run stops or starts waiting on the person. The answered form then clears, and the run shows as working, with Stop.

### C. A failed attempt the server goes on from is shown as still being worked on

- `isOrchestrationAttemptContinuing` (`lib/orchestration.ts`) is true while the server says the turn goes on past the attempt (`turn_continues`, read from the run).
- `OrchestrationRecoveryNotice.tsx`: such an attempt's notice says "Still working on this answer. Another attempt is gathering more and starts on its own." It offers no Retry. Once the next attempt has started, it also links to it.
- `MessageList.tsx`: the attempt's saved failure text is not shown while the turn goes on.
- `normalizeOrchestrationAttempt` always sets `turn_continues`, `undefined` when the server says nothing. `updateRunRecovery` counts it as an attempt change. A newer read on which the turn no longer goes on therefore replaces an older one.
- `holdFailedAttempt` (`orchestrationController.ts`): when no next attempt follows after all, it clears `turn_continues` before it settles the turn. The failure and its Retry then show as before.

### Behaviour change

A run waiting on the server's own work now shows Stop and keeps the composer busy, as a running run does. Before, no waiting run did. A run waiting on the person still shows only their form.

## Files Modified

- `application/v2_ui/src/stores/appSessionStore.ts`: the sign-in cause and `whenAppSessionUsable`.
- `application/v2_ui/src/lib/apiClient.ts`: the read gate, `platformSignInPath`, and the cause recorded on each sign-in path.
- `application/v2_ui/src/lib/idleSessionRuntime.ts`: records the `app` cause.
- `application/v2_ui/src/components/layout/SessionNotice.tsx`: the Renew sign-in action.
- `application/v2_ui/src/lib/orchestration.ts`: `waiting_on`, and the open, working and waiting-on-person helpers.
- `application/v2_ui/src/stores/orchestrationStore.ts`: `selectComposerRunInFlight`.
- `application/v2_ui/src/components/chat/Composer.tsx`: uses the selector.
- `application/v2_ui/src/lib/orchestrationResume.ts`: follows open runs.
- `application/v2_ui/src/lib/orchestrationController.ts`: the working state on restore, following the next attempt for restored runs, and re-reading forms on a person-wait change.
- `application/v2_ui/src/lib/userInput.ts`: `syncUserInput`.
- `application/v2_ui/src/components/chat/UserInputCards.tsx`: uses `syncUserInput`.
- `application/v2_ui/src/components/chat/OrchestrationRecoveryNotice.tsx`: the still-working notice for a failed attempt the server goes on from.
- `application/v2_ui/src/components/chat/MessageList.tsx`: hides that attempt's failure text.
- `application/single_app/route_backend_orchestration.py`: `waiting_on` on run rows.
- `functional_tests/test_v2_page_session_and_run_restore.mjs` (new), `functional_tests/test_orchestration_run_hydration_routes.py`, and `functional_tests/test_v2_orchestration_one_turn.mjs` (`turn_continues` is now always present, `undefined` when absent).

## Validation

- `functional_tests/test_v2_page_session_and_run_restore.mjs`, 15 checks, runs the real stores, API client and restore code with only HTTP simulated:
  - Reads wait while the session needs renewing and go on after renewal. Nothing is sent meanwhile.
  - Writes are refused at once.
  - An aborted waiting read is never sent.
  - The gate opens on a changed account.
  - The session check records the `app` and `platform` causes.
  - The renew URL returns to the same conversation.
  - Restore after a reload, for these run states: running, still publishing, waiting between automatic continuation attempts, a failed attempt followed to the next attempt (restored directly and as `resumed`), waiting on a form, settled, and a form answered in another tab.
  - A failed attempt the server goes on from: its notice (rendered with React's server renderer) says another attempt is gathering more and offers no Retry. Without `turn_continues` it shows the failure and Retry. Once the server stops saying the turn goes on and no attempt follows, the page no longer treats the attempt as continuing.
- Mutation check: each fix was reverted in turn, and at least one check failed for each of the seven (Stop selector, restore follow, next-attempt follow, form re-read, read gate, still-working notice, clearing when no attempt follows).
- `functional_tests/test_orchestration_run_hydration_routes.py`: `waiting_on` is `person` for user-input and credential waits, `work` otherwise, and absent on a run that is not waiting.
- The V2 UI type check (`tsc -b`) and build pass.

### Before and after

| Situation | Before | After |
|---|---|---|
| Session needs renewing, nine tabs open | Every poll fails, about 319 a minute | No reads sent until renewed, then polls go on |
| Banner after the platform session ended | Sign in in a new tab (app session only) | Renew sign-in, which returns to this conversation |
| Reload, run waiting on the server's next continuation | No working state, no Stop | Working, with Stop |
| Reload, failed attempt that the turn continues from | Shown as failed; next attempt not followed | Next attempt followed, working, with Stop |
| Form answered in another tab | Form stays here, or neither form nor Stop | Form clears; run working, with Stop |
| Server preparing a gather-again attempt by itself | "I couldn't finish all of this request... Retry" | "Still working on this answer. Another attempt is gathering more and starts on its own." No Retry |
