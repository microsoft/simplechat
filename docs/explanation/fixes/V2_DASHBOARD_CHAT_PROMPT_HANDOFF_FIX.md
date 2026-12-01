# V2 Dashboard Chat Prompt Handoff Fix

Fixed/Implemented in version: **0.261.519**

The application version is recorded in `application/single_app/config.py`.

## Issue

On the Control Center dashboard, **Chat with this dashboard** opened a new chat at
`/chat?new=1`, but the composer was empty. The prompt describing the dashboard on
screen, built by `buildDashboardChatPrompt`, never reached the composer, so the person
had nothing to read, edit or send.

The product was broken; the test was not stale.
`ui_tests/test_v2_control_center_dashboard.py::test_ready_dashboard_chat_opens_an_orchestrated_chat_with_the_prompt`
reported it correctly. It failed the same way on unchanged `main` and `Development`
with a freshly built bundle.

## Root cause

The handoff itself was intact. `DashboardChat.startChat` still navigates with
`composerDraftHandoffState(prompt, { orchestrate: true })`, and the composer still read
the handoff from router state during its first render. The text was lost when the
composer applied it.

The composer's draft-handoff effect did two things in one pass:

1. `useChatStore.getState().startNewConversation()`, because the handoff asks for a new
   conversation.
2. `setDraft((current) => ({ ...current, text: handoff.text }))`.

Version 0.261.411 (*Fix V2 conversation attachment isolation*) made the composer's draft
belong to an owner made of account, conversation and **navigation epoch**. In that
change, `setDraft` drops any write whose owner no longer matches the active one, so that
late asynchronous updates cannot land in another chat. `startNewConversation()` moves the
epoch on. The `setDraft` called in step 2 came from the render before the reset, so it
still belonged to the old epoch. It saw a stale owner and dropped the text without an
error.

The dashboard handoff shipped in 0.261.294 and worked until 0.261.411 added the epoch
guard. Nothing about `?new=1` handling or the draft store's shape had changed. The guard
was doing its job; the handoff crossed the epoch boundary it had just created.

## Technical details

### Files modified

| File | Change |
|------|--------|
| `application/v2_ui/src/components/chat/Composer.tsx` | The draft-handoff effect applies a new-conversation handoff in two steps |
| `ui_tests/test_v2_control_center_dashboard.py` | Version header updated; the existing test is the regression test |
| `application/single_app/config.py` | `VERSION` 0.261.518 → 0.261.519 |

### Code change

The single `draftHandoffApplied` flag is now a three-state ref:
`'pending' | 'new-chat-started' | 'applied'`.

- **pending, new conversation requested:** start the new chat, record
  `new-chat-started`, and return without writing the text.
- **Any other unapplied stage:** wait until the render's draft owner carries the current
  epoch (`owner.epoch === currentConversationEpoch()`). Then apply the text, the
  orchestration choice, the router-state clear and the focus, exactly as before.

The effect now depends on `owner` and `setDraft`, so it runs again on the render that
follows the reset. That render always happens: `startNewConversation()` replaces
`messages`, which the composer subscribes to. The text then goes through the new chat's
own `setDraft`, which the isolation guard accepts.

The attachment-isolation guard is unchanged. Stale asynchronous writes are still dropped.

### Impact

- **Chat with this dashboard** opens a new chat with its prompt in the composer again,
  with Orchestrate on where the deployment offers it.
- The handoff still lives only in router state and is cleared once applied, so a reload
  or Back does not apply it again.
- No other caller uses `composerDraftHandoffState`. Any future caller that asks for a new
  conversation gets the same two-step behaviour.

## Validation

### Before

With a fresh `npm run build` of `application/v2_ui`:

```
ui_tests/test_v2_control_center_dashboard.py
E   AssertionError: Locator expected to have Value 'Using the Usage insights action, …'
E   Actual value:
1 failed, 5 passed
```

### After

```
python -m pytest -q ui_tests/test_v2_control_center_dashboard.py
6 passed
```

These neighbouring suites cover the epoch guard and the new-chat reset. They also pass,
against a harness build in `ui_tests/artifacts/orchestration-plan-editor`:

```
python -m pytest -q ui_tests/test_v2_chat_attachment_isolation.py ui_tests/test_v2_new_chat_reset.py
33 passed
```

### Limitations

Both test files serve a git-ignored production bundle, so they need a fresh build first.
No CI workflow runs them. Run them by hand after changing the composer's draft or
new-conversation handling.
