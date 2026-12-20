# Answered Form Run State Fix

## Issue

In test run 26's TRE-15, a plan drafted a budget summary and was to email it. The request named no recipient, so the run waited on the form the server writes before such a step. The person chose **Continue without**. The run went back to work at once, and the form's card then showed:

> Your answers are saved. The work is continuing or needs its saved status checked.

with a **Refresh saved status** button, for the rest of the run, about two and a half minutes. It then went by itself. OWEB-06's location form, asked by an agent step, did the same for a shorter time.

Nothing was wrong with the run. The card said it could not tell, in the tab that was doing the work.

**Version:** fixed in 1.0.306.

## Root cause

The card showed the form's saved status. Whether the work goes on is the run's state, and the two differ for the whole of the resumed run.

| Step | What happens |
|---|---|
| 1 | Continuing after an answer marks the form `continuing` on the server. For a form of a run, it stays so until the execution it resumed stops: the run ends, fails, or waits again. |
| 2 | The server lists `pending`, `answered` and `continuing` forms together as the conversation's pending forms. |
| 3 | While the run waited, the page read its saved record every five seconds. The first read after the answer finds the run at work. A run that stops waiting on the person makes the page read the conversation's forms again (from 1.0.82, so a form answered in another tab clears). |
| 4 | That read returns the form as `continuing`. The card checked this status before it checked whether its own tab was continuing the work, so it showed the text written for a tab that cannot tell. |
| 5 | The card was removed only when the continuation's stream ended, which is the end of the run. |

So the page's read of the run did see the resumed run. Seeing it is what brought the uncertain text on screen.

```mermaid
sequenceDiagram
    participant P as Page
    participant S as Server
    P->>S: Answer the form (Continue without)
    P->>S: Continue the run (stream opens)
    S-->>S: Form marked "continuing" until the run stops
    P->>S: Read the run (every five seconds)
    S-->>P: Run is running
    P->>S: Read the conversation's forms
    S-->>P: The form, "continuing"
    Note over P: Before: "continuing or needs its saved status checked"<br/>After: the form's card is not shown
    S-->>P: Stream ends with the run
```

## Technical details

### Files modified

| File | Change |
|---|---|
| `application/v2_ui/src/lib/orchestration.ts` | `isOrchestrationRunPastPersonWait`: whether the page's saved read of a run says it is at work, waiting on its own work, or ended. False for a run not read, one whose saved state could not be reached, and one that still waits on the person. |
| `application/v2_ui/src/lib/userInput.ts` | `answeredFormView`: the one decision of what an answered form's card shows. |
| `application/v2_ui/src/components/chat/UserInputCards.tsx` | The card reads the run's state from the orchestration store and renders from `answeredFormView`. |
| `application/single_app/config.py` | Version 1.0.306. |

No server code changed. The server's list of forms and the form's statuses are as they were.

### What the card shows

| Form | State | Card |
|---|---|---|
| Of a run, `continuing` | The run is at work, waits on its own work, or has ended; or this card is streaming its continuation | Not shown. The run's card shows the work, with Stop |
| Of a run, `continuing` | The run is not read yet, could not be reached, or still waits on the person | "The work is continuing or needs its saved status checked.", with Refresh saved status |
| Of a run, `continuing` | The card holds an error from continuing | Shown, with the error |
| An agent's own question in chat, `continuing` | This tab is continuing the work | "Your answers are saved. The work is continuing.", with Stop saved work |
| An agent's own question in chat, `continuing` | Another tab | As before: the status text, Stop saved work and Refresh saved status |
| `answered` | Any | As before |
| Stop requested | Any | As before |

The decision is made when the card renders, from the run's saved `status` and `waiting_on` and the card's own state. A later read of the forms returns the same `continuing` form and cannot bring the card back.

## Testing

- `functional_tests/test_v2_user_input_card_run_state.mjs` runs the real chat, orchestration and question stores and the controller on the TRE-15 sequence: a run of a draft, an email step and an answer, waiting on its form; the answer; the continuation; the server's form turned `continuing`; the page's next read. It checks that the read does bring `continuing` into the page and that the card is then not shown, in the tab that streams and in one that only reads. It also covers a run not read, a run still waiting, an unreachable saved state, a card with an error, an agent's question in chat, and the unchanged states.
- `ui_tests/test_v2_orchestration_step_field_form.py` has one new case on the shipped components against scripted HTTP: after **Continue without** and the page's next read, there is no saved-answers card, status text or Refresh button. With the fix switched off this case fails.
- Run again, unchanged and passing: `functional_tests/test_v2_orchestration_polled_person_wait.mjs`, `ui_tests/test_v2_orchestration_agent_form_wait.py`, `ui_tests/test_v2_guided_user_input.py`.

## Validation

| | Before | After |
|---|---|---|
| Card of an answered form while its run works, in the tab that continued it | "The work is continuing or needs its saved status checked." and Refresh saved status, until the run ended | No card. The run's card shows the step running |
| The same, in another tab that follows the run | The same text | No card, from that tab's first read of the run at work |
| A `continuing` form whose run is not known to be at work | The status text and Refresh | Unchanged |

The saved run of TRE-15 has three steps. Its last step started 54 seconds after the answer and the run completed 150 seconds after it, with its reply saved. OWEB-06's saved run has four steps, an agent step before its last, and completed the same way. The order of the page's requests is **read from code and reproduced by the tests, not shown by saved data**: saved runs do not record what a page read.

## Known gaps

- **A run-bound form that is `answered` and was never continued** still shows "Continue the paused work when you are ready." That is correct: nothing has taken the answer up.
- **A tab that has not read the run** shows the status card until its first read of the run, at most five seconds for a run it follows.
