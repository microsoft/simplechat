# Code Scanning High-Severity Alerts Fix

**Version:** 1.0.92

## Issue

CodeQL code scanning on `main` reported 120 open high-severity alerts. A review of each one against the code found:

- 89 that are false positives, intended behavior, or in test and maintainer-script code. They were dismissed in GitHub with a reason on each alert.
- 31 that are worth fixing, and this change fixes them:
    - 25 slow regular expressions that run on conversation text and model output.
    - Six places where text is handled unsafely: a global action's name and conversation IDs were inserted into the page as HTML, markdown table cells did not escape backslashes, and the Azure billing plugin chose its sign-in host by searching the whole URL for a substring.

## Root Cause

- **Slow regular expressions.** Several patterns could match the same characters in more than one way: `\s+(.+?)\s*$` for headings, `\s+(.+)$` for bullets, adjacent `\s*` groups in the table separator check, and link, tag, citation and display-math patterns that from each opening character scanned to the end of the text. On a long run of spaces, or many unclosed `[`, `<img`, `[#` or `\[`, the time to match grows with the square of the length. The inputs are a user's own conversation text or model output, but a single such line could tie up a worker.
- **Global action badge.** `agent_modal_stepper.js` built the badge for a global action with `innerHTML`, so markup in the action's name would render for every user who opened the agent modal.
- **Conversation IDs.** `chat-conversation-details.js` escaped the conversation ID in most of the panel, but not in the export, delete and collaboration buttons.
- **Table cells.** `tableCell` in `messageText.ts` escaped `|` but not `\`. In a value with a backslash just before a pipe, the backslash cancelled the pipe's escape and split the row.
- **Billing plugin host.** `azure_billing_plugin.py` tested `"management.usgovcloudapi.net" in endpoint`, which also matches a URL that only contains that text somewhere in it.

## Technical Details

### Files Modified

- `application/single_app/route_backend_conversation_export.py`: heading, bullet, slide-marker, labelled-line, sentence-split, link, `<img>` and tag patterns rewritten. The alt text of an inline image is now read by `_describe_powerpoint_inline_image` from each matched `<img>` tag, in place of two substitutions.
- `application/single_app/functions_simplechat_operations.py`: link, heading, bullet and numbered-item patterns.
- `application/single_app/functions_native_audit.py`: the markdown table separator pattern, and the citation marker pattern, which now cannot contain `[`.
- `application/single_app/functions_message_block_revisions.py`: the fence line pattern.
- `application/single_app/functions_tex_export.py`: `\[ … \]` display math blocks are found by `_iter_display_math_brackets`, a plain string scan, in place of a regular expression. It finds exactly the blocks the old pattern found, including ones with LaTeX `\\` line breaks. Two regex rewrites were tried first and CodeQL still reported both, because a regex body that allows `\\` pairs can still run past a later `\[`.
- `application/single_app/static/js/agent_modal_stepper.js`: the badge sets the name with `textContent` and appends the "global" tag as an element.
- `application/single_app/static/js/chat/chat-conversation-details.js`: the export, delete, accept, decline and add-participant buttons use the escaped conversation ID.
- `application/v2_ui/src/lib/messageText.ts`: backslashes are escaped before pipes.
- `application/community_customizations/actions/azure_billing_retriever/azure_billing_plugin.py`: the endpoint's parsed host name is compared exactly.

### How The Patterns Were Rewritten

Each rewrite matches what the old pattern matched, with one way to match each character:

| Before | After | Why it is equivalent |
|---|---|---|
| `^#{1,6}\s+(.+?)\s*$` | `^#{1,6}\s+(\S(?:.*\S)?)\s*$` | The heading text starts and ends with a non-space character, which is what the lazy group captured. |
| `^[-*+]\s+(.+)$` | `^[-*+]\s+(\S.*)$` | `\s+` already took every space, so the item text started at the first non-space character. |
| `:\s*(.*?)\s*$` | `:(.*)$` | The caller strips the value. |
| `\s*;\s+` | `\s?;\s+` | The text is whitespace-collapsed first, so at most one space precedes a semicolon. |
| `[ \t]*(.*)$` | `[ \t]*([^ \t\n].*\|)$` | The info string started at the first character that is not a space or tab. |
| `\[([^\]]+)\]\(([^)]+)\)` | `\[([^\[\]]+)\]\(([^()]+(?:\([^()]*\)[^()]*)*)\)` | Link text cannot hold another bracket. The target now also keeps one level of balanced parentheses, as in Wikipedia links. |

Two results change on malformed input, which is intended: a citation marker cannot contain `[`, and an HTML tag cannot contain `<`. An unclosed `[#` or `<` no longer swallows the next marker or tag.

### Dismissed Alerts

The 89 dismissed alerts, by reason:

- **False positive (63).**
    - Path injection: the paths are constrained by `is_safe_slug`, by the plugin type normalizer, by a `commonpath` check, or are temp-file suffixes.
    - Reflected XSS: the responses are JSON with `nosniff`, or file downloads.
    - Clear-text logging: the flow ends in the central `log_event` sink, and only plugin names and key IDs are written.
    - Weak hashing: SHA-256 only builds a cache key or a revision fingerprint.
    - URL substring: in the model routes it only chooses whether to skip model discovery.
    - JavaScript: `getUrlParameter` is only called with fixed names, and the title map is keyed by server IDs.
    - Slow regular expressions where the input is short or length-capped.
- **Used in tests (24).** Test and maintainer-script code.
- **Won't fix (2).**
    - Flask debug mode only runs when the local-development setting turns it on.
    - Workflow alert rules are regular expressions by design, and a guard rejects nested quantifiers.

## Validation

- `functional_tests/test_code_scanning_regex_hardening.py`:
    - Checks that each new pattern is the one in the code.
    - Compares old and new patterns on ordinary lines and text, including lines that end in `\r`.
    - Runs each new pattern on the hostile inputs code scanning reported (20,000 characters), each in well under a second. At 5,000 characters the old link pattern already took 0.2 seconds, and the time grows with the square of the length.
    - Checks the four front-end and plugin fixes.
- Existing tests:
    - `test_per_message_powerpoint_export.py` passes. Its list of extracted functions now includes `_describe_powerpoint_inline_image`.
    - Also passing: `test_message_block_revisions.py`, `test_native_audit_reliability.py`, `test_native_audit_answer_delivery.py`, `test_conversation_export_mermaid_tex_images.py`, `test_analysis_answer_and_export_data.py` and `test_per_message_export.py`.
- The V2 UI typechecks.

### Before And After

| Input | Before | After |
|---|---|---|
| 20,000 repetitions of `[a](` | Seconds of backtracking per call | Linear scan |
| Global action named `<img src=x onerror=...>` | Rendered as an image tag | Shown as text |
| Table cell value with a backslash just before a pipe | Row split at the pipe | One cell |
