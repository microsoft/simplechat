# Polled Run Person Wait Form Fix

## Issue

In test run 25's OWEB-06, an agent step inside an orchestrated run asked the person for a latitude and longitude. The V2 page showed "Submitting your answers…" with no fields for about two minutes, though nothing had been sent. A reload showed the form.

**Version:** fixed in 1.0.242.

## Root cause

While an orchestrated turn is being worked on, the page holds a busy state for it (the chat store's `streaming` flag and its orchestration surface). The question form is replaced by its "Submitting" line while that flag is set, so that nobody answers while another reply of the conversation is in flight.

The page follows a run in one of two ways:

| How the page follows the run | What happened when the run started waiting on the person |
|---|---|
| It streams the run | The stream's wait event released the busy state. The form worked. |
| It reads the run's saved record every five seconds (a turn the server manages, a run whose stream dropped, or an attempt the server started by itself) | The read fetched the form and left the busy state up. The form could not be filled in. |

A reload worked because the page, when it starts to follow a run, takes the busy state only for a run that is not waiting on the person. The rule existed and was not applied when a run already being followed changed to waiting.

Showing the fields alone would not have been enough. Continuing the run after the answer (`continueSavedInteraction`) is refused while the busy state is up.

## Technical details

### Files modified

| File | Change |
|---|---|
| `application/v2_ui/src/lib/orchestrationController.ts` | `releaseWaitingSurface` is the one function that gives the page back when a run waits. The streamed path already did this in place and now calls it. `releasePolledPersonWait` calls it from `reconcileOrchestrationRun` when the saved record says the run waits on the person. |
| `application/single_app/config.py` | Version 1.0.242. |

`UserInputCards.tsx` and `ElicitationCard.tsx` are unchanged, so the form is still held while another reply of the conversation is streaming.

The decision uses typed state only: the run's `status` and `waiting_on` from the server, its turn, and whether this page is streaming. The busy state is kept when:

- the run waits on its own work (`waiting_on: work`);
- the busy state belongs to another turn;
- what is streaming is a chat reply, not a run;
- this page is streaming the run right now. A read that the answer's continuation overtook cannot end it.

### What else the busy state held

| Control | With this fix |
|---|---|
| The agent's form, and Cancel on a withheld question | Available while the run waits |
| Continuing a run with saved credentials | Available. It went through the same refused call |
| The composer's Send (it showed Stop) | Available, as after a reload |
| Retry and the attempt arrows on messages | Available, as after a reload |
| Retry buttons for an earlier failed attempt | Still disabled. They also wait for every open run of the conversation, and a waiting run is open |
| Adding a finished saved workflow's result to the chat | Still held, for the same reason |

The planner's own question form and the Microsoft 365 approval cards never depended on the busy state.

### After the answer is sent

The page posts the answer, takes the busy state again and streams the rest of the run. The form goes when the run ends.

## Testing

- `functional_tests/test_v2_orchestration_polled_person_wait.mjs` runs the real stores and controller: the release, the cases that keep the busy state, a conversation the reader left, the continuation after the answer with a read it overtook, and saved credentials.
- `ui_tests/test_v2_orchestration_agent_form_wait.py` runs the shipped message list and composer against scripted HTTP. The run reaches its wait through the page's own read. It checks that the fields appear without a reload, that one answer is posted and the run continues, that the composer and message Retry are free during the wait, that a withheld question can be cancelled, and that a chat reply in flight still holds the form.

Without the fix, four of the seven functional tests and three of the four UI tests fail. The others are the cases where the busy state must stay.

## Validation

| | Before | After |
|---|---|---|
| Agent's form in a run the page reads | "Submitting your answers…", no fields, until a reload | Fields, within one read of the run (five seconds) |
| Answering it | Not possible | One answer is posted and the run continues |

The saved run of OWEB-06 shows a run of four steps that waited on the person for 218 seconds at its agent step and completed after the answer. That its page was reading the run, not streaming it, is **read from code, not shown by data**: saved runs do not record how a page followed them. The UI test reproduces the symptom on that path.

## Known gaps

- **A waiting run that goes back to work without this page streaming it**, because it was answered in another tab or the server's scheduler continued it, does not take the busy state again. The person sees the run's card and the composer's Stop, but no working indicator below the last message, and Retry on messages stays available. This is the same as after a reload.
- **A continuation the server already started is reported as a problem.** If the scheduler continued the run before the page asked to, the page says "The continuation could not be confirmed. Review the saved attempt; no steps were replayed." and that the connection to the run ended. The answer is saved and the run is still followed, so the text is more alarming than the outcome. Follow-up.
- **A run that is already waiting the first time the page reads it** does not fetch its form. The page fetches forms when the conversation opens and when a run it has already read starts or stops waiting. An agent that asks within the first few seconds of a run can still need a reload. Follow-up.
