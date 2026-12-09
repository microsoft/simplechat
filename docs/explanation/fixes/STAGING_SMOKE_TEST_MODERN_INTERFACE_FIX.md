# Staging Smoke Test Drives The Modern Interface

## Issue

The Staging UI smoke test failed on every run from the 1.0 release (December 4, 2026) onward. Its screenshot showed the Terms of Use page, never accepted.

## Root Cause

The test was written for the classic interface, and 1.0 made the Modern interface the default.

- The Modern interface shows its terms page at `/v2/terms-of-use`, and opens it in the browser after the app loads. The onboarding helper recognized only `/terms-of-use` and read the address once, right after the page loaded, so it never found the terms page and never accepted it.
- Past the terms, every chat selector the test used (`#user-input`, `#send-btn`, `.ai-message .message-text`, `#new-conversation-btn`) exists only in the classic interface.

## Version

Fixed in 1.0.116 (Node smoke test) and 1.0.126 (Python smoke test).

## Technical Details

### Files modified

- `ui_tests/playwright-workspaces/staging-auth.js`: the helper knows each terms page by its path. `/terms-of-use` (the classic page and the Modern server-rendered page) is read from `.terms-message` or `.ms-terms-message` and accepted with the **Accept and continue** button. `/v2/terms-of-use` (the Modern app) is read and accepted by its test ids, because the accept button's text is an admin setting. `isStagingTermsPath()` is exported for the smoke test. The pin, the CI-identity-only rule, the origin checks and the refusal of terms with links or active content are unchanged.
- `ui_tests/playwright-workspaces/staging-chat-smoke.spec.js`: opens `/v2/chat` and waits for whichever comes first, the terms text or the composer. After accepting the terms it returns to the chat page if needed. It starts a new chat, types into the **Message** composer, selects **Send message**, reads the conversation id from the address bar for cleanup, and waits for a reply that is exactly the unique marker. The prompt contains the marker too, so only an exact match counts as the reply. It then waits for **Stop generating** to go away and checks that the conversation shows no error.
- `functional_tests/test_staging_terms_onboarding.mjs`: new cases for the Modern app's terms page (accepted with the pin, refused when the text changed, refused without the CI identity) and for which paths count as terms pages.
- `functional_tests/test_staging_ui_cicd_workflow.py`: the smoke test's contract names the Modern selectors and fails if a classic-only selector comes back.

### The terms pin

The classic page renders the terms as Markdown; the Modern pages show them as plain text. The pin (`SIMPLECHAT_UI_TERMS_SHA256`) is the SHA-256 of the displayed text with each run of whitespace collapsed to one space and the ends trimmed. A pin taken from the classic page will not match the Modern text. The helper then refuses with "Staging terms changed; review and pin their content before CI accepts them", and the pin has to be recomputed from the text as the Modern interface shows it. This is by design: CI never accepts terms nobody reviewed.

## Validation

- `test_staging_terms_onboarding.mjs`: 19 passed.
- `test_staging_ui_cicd_workflow.py`: 9 passed.
- Playwright loads and lists the smoke test.
- The smoke test itself runs only against the deployed staging app with the CI identity, so its first real run is the next Staging pull request or push.

### Before and after

| | Before | After |
|---|---|---|
| Terms page found | Only `/terms-of-use`, checked once | `/terms-of-use` and `/v2/terms-of-use`, waited for |
| Chat page | Classic `/chats` selectors | Modern `/v2/chat` composer, send button and message list |
| Reply check | Classic `.ai-message` text | Exact unique marker in the Modern message list |

## Follow-up in 1.0.126: The Python Smoke Test

The workflow runs two smoke tests in turn: the Node Playwright test, then `ui_tests/test_staging_chat_smoke.py`. Once the terms pin was recomputed from the Modern page's text, the Node test passed end to end (terms accepted, prompt sent, marker returned) in 16 seconds. The Python test, which had never been reached before, then failed the same way: it opened `/chats` and waited for `#user-input`.

- `ui_tests/staging_auth.py` mirrors `staging-auth.js`: `TERMS_PAGES` maps `/terms-of-use` and `/v2/terms-of-use` to their message and accept locators, and `is_staging_terms_path()` is exported. The guards are unchanged.
- `ui_tests/test_staging_chat_smoke.py` follows the same Modern steps as the Node test, and keeps its trace and failure screenshot.
- `functional_tests/test_staging_terms_onboarding.py` gains the Modern terms cases, and the workflow contract rejects classic-only selectors in the Python test too.

### The pin

`SIMPLECHAT_UI_TERMS_SHA256` in the Staging-Validation environment was recomputed from the stage terms text as the Modern page shows it: whitespace runs collapsed to one space, ends trimmed, then SHA-256.

### Validation

- `test_staging_terms_onboarding.py` and `test_staging_ui_cicd_workflow.py`: 31 passed.
- The smoke test imports and skips cleanly without a staging URL. Its first real run is the next Staging pull request or push.
