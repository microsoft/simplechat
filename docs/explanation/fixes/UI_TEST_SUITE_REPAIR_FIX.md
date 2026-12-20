# UI Test Suite Repair and Random Ids on Plain-HTTP Hosts Fix

**Version: 1.0.309**

Fixed in version: **1.0.309**, recorded in `application/single_app/config.py`.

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
| A control the test waits for is not shown, and one-off assertions | about 100 | Page changes, file by file. Listed, not repaired here. |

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

### Running the suite in CI

- `scripts/run_tests.py ui` runs one `ui_tests/test_*.py` file per pytest process, with `--shard`,
  `--jobs` and `--file-timeout`, as the functional suite does. `--prepare-ui-build` copies the V2
  build to the two `ui_tests/artifacts` folders some tests serve it from.
- `ui_tests/known_failures.txt` (new) lists the UI tests still failing, with the functional list's
  format and rules: listed tests run as strict expected failures, and the list may only shrink.
  `ui_tests/conftest.py` applies it; the known-failures plugin is registered once per test folder.
  `scripts/check_known_failures_shrink.py --list` checks either list.
- `.github/workflows/ui-test-suite.yml` (new): builds the V2 UI once, runs the suite in eight
  shards of three files at a time on pull requests into Development (when the application or the
  tests' shared code changed), Staging and main, and reports one `ui tests` check.

### Files modified

- Application: `v2_ui/src/lib/randomUuid.ts` (new), `stores/chatStore.ts`, `lib/endpoints.ts`,
  `lib/chatRetryAttempts.ts`, `lib/actionRecovery.ts`, `components/chat/UserInputCards.tsx`;
  `static/js/chat/chat-utils.js`, `chat-streaming.js`, `chat-retry.js`, `chat-action-recovery.js`,
  `agent_modal_stepper.js`, `workspace/group_agents.js`.
- Tests: `ui_tests/conftest.py`, `ui_tests/known_failures.txt` (new), the fixtures and test files
  above, `functional_tests/test_support/known_failures.py`,
  `functional_tests/test_random_uuid_plain_http_fallback.py` (new).
- CI and scripts: `.github/workflows/ui-test-suite.yml` (new), `scripts/run_tests.py`,
  `scripts/check_known_failures_shrink.py`.
- Docs: `docs/contributing/testing.md`.

## Validation

- `test_random_uuid_plain_http_fallback.py` runs both helpers in Node with `randomUUID` removed and
  checks they return distinct version 4 UUIDs, that the fixed files use them, and that no file in the
  V2 source or the classic scripts calls `randomUUID()` without checking it exists. Its scan flags
  each of the fixed files as they were before.
- The nine files that failed on `randomUUID` no longer report it.
- UI suite, file by file on Windows: before, 152 files failing; after, see the counts below.
