# Conversation Context In Orchestrated Web Searches

## Overview

This feature controls what an orchestrated chat turn sends to the web search provider.
Before it, a plain chat turn with Web on sent only the user's current message. An
orchestrated turn could send more: the planner wrote the search request from the
conversation, so a follow-up such as "what about their pricing?" went out with a name
from an earlier message. The web search notice still told users that conversation
history is not sent.

An administrator now decides which applies, and the notice users see says so.

- **Version:** 1.0.93
- **Dependencies:** Web Search (Foundry or Web IQ provider), Chat Orchestration (V2 interface)

## Technical Specifications

### Setting

| Key | Type | Default | Where |
|-----|------|---------|-------|
| `enable_chat_orchestration_web_search_context` | switch | `False` | Admin Settings, Chat Orchestration, Capabilities (V2 and classic) |

The switch is shown when Chat Orchestration and Web Search are both on.

### What a search sends

| Path | Off (default) | On |
|------|---------------|----|
| Plain chat with Web on | The current message | The current message |
| Orchestrated `web_search` step | The current message and the values the user gave to the plan's questions | The search request the planner wrote, which can include details from earlier messages |
| Orchestrated `deep_research` step | Search queries written from the current message and those answers | Search queries written from the resolved request, which can include details from earlier messages |

Under either value, the full conversation history, files, document contents and the
Foundry metadata are never sent. Each search sends one search request.

With the switch off, the outbound text is built by
`build_current_message_search_text()` in `functions_orchestration_context.py`. It holds
the original message and the typed values of accepted answers. It leaves out everything a
model wrote (the resolved request, the planner's query, the question text) and everything
selected rather than typed (file and document answers, prompt snapshots), because those
can carry details from earlier in the conversation. The check is in code, in
`run_web_search()` and `run_deep_research()` in `functions_orchestration_adapters.py`; it
does not depend on the planner following an instruction.

### Workflows

A workflow task runs through the same orchestration steps, so the setting applies to it.
A task's request is not just its instructions: the workflow appends the earlier task's
output, file sync context and the run time. With the switch off, the search sends only the
task's own instructions. The task sets `web_search_request` on the run record (from
`task_search_query`, captured before anything is appended), and the search steps use it in
place of the message. The earlier task's output never goes to the search provider as raw
text.

### User notice

`resolve_web_search_user_notice_text()` in `functions_settings.py` chooses the notice the
V2 interface shows:

- An administrator's own text is shown as written.
- Text left blank or at either built-in wording follows the setting:
  `WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT` when off, and
  `WEB_SEARCH_USER_NOTICE_CONVERSATION_CONTEXT_TEXT` when on and Chat Orchestration is on.

The classic chat page does not orchestrate, so it keeps the current-message wording.

### Admin alerts

- Chat Orchestration: the switch carries an information notice saying what leaves the
  tenant under each value.
- Web Search: the Notice Text field carries an information notice saying what is sent and
  that custom text must be kept in step with the setting. The Enable Web Search help and
  the classic consent dialog name the exception.

### Files

- `functions_settings.py`: default, second notice wording, notice resolver
- `functions_orchestration_context.py`: `build_current_message_search_text()`
- `functions_orchestration_adapters.py`: both search steps read the setting
- `route_backend_v2.py`: the bootstrap notice uses the resolver
- `admin_settings_fields.py`, `route_frontend_admin_settings.py`,
  `templates/admin/_panes/chat-orchestration.html`, `templates/admin/_panes/web-research.html`

## Usage

1. Open Admin Settings, Chat Orchestration, Capabilities.
2. Leave **Allow Conversation Context In Web Searches** off to keep every web search to
   the user's own words, or turn it on so follow-up questions search with the names and
   topics established earlier.
3. If **Show data notice to users when web search is used** is on and the notice text is
   your own, check that it still describes what is sent.

Example, with "Tell me about Contoso" earlier in the conversation and "what about their
pricing?" now:

- Off: the search request is `what about their pricing?`
- On: the search request is written by the planner, for example `Contoso product pricing`

## Testing And Validation

- `functional_tests/test_orchestration_deep_research.py`: both steps, both values, and
  the answer filtering, through the real adapters with the search seam replaced.
- `functional_tests/test_web_search_orchestration_context_setting.py`: the notice
  resolver, the default in the application and both admin interfaces, and the wiring.

Trade-offs with the switch off, which both admin interfaces show next to it:

- A follow-up that depends on earlier messages ("find more like those") is searched with
  just those words, so results can be weaker.
- If a plan has several web search steps, they all send the same text.
