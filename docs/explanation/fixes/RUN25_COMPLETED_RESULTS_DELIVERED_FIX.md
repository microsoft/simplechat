# A Turn That Ends With No Answer Delivers What Finished

Version: 1.0.255
Fixed in: 1.0.255

A class found in run 25 (build 1.0.235): a turn whose gather, agent and analysis steps completed,
and whose answer step then failed, showed the person one sentence.

## Issue

OAGT-04 asked two agents for a review each, then for an answer that compares them. Both reviews and
two analyses completed and were saved. The answer step failed on all four attempts. The reply said
the request could not be finished and why. It did not say that four of the five steps had finished,
and nothing on the page opened their results.

1.0.248 removes the cause of that answer step's failure. This change is about every turn that ends
this way, whatever failed.

## Root Cause

The ending (`HarnessExecution._finalize`) writes a failed reply from the failure alone. A completed
step's result was read for a person in three cases only: the answer step's own text, a file's card
and an image. The other results were kept for retries and later steps, and no ending looked at them.

## Technical Details

### Files modified

| File | Change |
| --- | --- |
| `functions_orchestration_completed_results.py` | New. The table of what is shown, the list, the reply's lines, and reading one listed result |
| `functions_orchestration_execution.py` | The ending builds the list, adds the lines to the reply, saves the list on the run and records its counts |
| `route_backend_orchestration.py` | `GET /api/v2/orchestration/runs/<run_id>/results/<step_id>` |
| `functions_display_check.py`, `functions_chat_content_checks.py` | The display check kind `step_result`, checked in both output modes |
| `functions_orchestration_recovery.py` | The list's public fields; a retry starts with no list |
| `functions_orchestration_turn_ledger.py` | `ended_failed_results_shown_count`, `_withheld_count` and `_not_readable_count` in the turn's summary |
| `CompletedResults.tsx`, `MessageList.tsx`, `orchestration.ts` | One card for each result that can be read, under the reply |
| `config.py` | 1.0.255 |

### When a reply lists results

The rule is the ending's own record of who acts next (`turn_disposition`). A failed attempt with no
answer lists its completed results when the person may act or nothing is left to do, and that
includes a reply that offers **Retry from failed step**. When the server goes on to another attempt,
nothing is listed, because the next one may still answer. A stopped run, a waiting run and a run
with an answer list nothing.

The plan's answer step is never listed. The reply names the listed steps first, then the steps that
failed. A step that did not run because an earlier one failed is not named.

### What is shown

| Step | What opens |
| --- | --- |
| Agent, action | Its reply or findings |
| Web search, web page, deep research | The sources, as links |
| Document analysis, document comparison | The report |
| Spreadsheet analysis | The summary |
| A prepared text that is not the answer | The text |

One closed table holds this, and a test fails when a capability is in neither half of it.

A web step's saved notes are instructions for the model around page excerpts, so only its sources
are shown. An agent's or action's later notes are also written for the answer step, so only the
first, its reply, is shown.

These are left out, each for the reason given:

| Step | Reason |
| --- | --- |
| Document search | Passages of the person's own documents, not a result written from them |
| Document or table inspection | A description for the step that uses it |
| Table merge, document merge, changes to a document | The file made from them is the result |
| File, image | Already has its own card or place in the reply |
| Workflow proposal, start, result, hand-off | Already has its own card or note |
| Conversation search and read | Messages of another conversation, not a result written from them |
| Message sent to a conversation | A receipt |

### Access and content checks

- The route serves only a step the reply lists as readable. A request names no output and no saved
  reference, so the route is not a general reader of results.
- Each read confirms the run's owner, the conversation, and the person's access to every source the
  result came from. A source that changed but is still allowed, such as an agent with new settings,
  does not block the read.
- A result is checked like a reply, in both output modes, when the reply is saved. The decision is
  kept and used again until the text or the content settings change.
- A result that did not pass is named as withheld, without its text. A result that could not be read
  is named as no longer readable, and the others are still listed.
- A reply that was removed names no result and serves none.
- At most 60,000 characters of one result are checked and shown, and the card says when it was cut.

## Testing

- `functional_tests/test_orchestration_run25_completed_results.py`: OAGT-04's saved turn through the
  real ending. Attempts 1 to 3 list nothing and attempt 4 lists its four results, names the answer
  step as not finished, and each result opens through the route. Also both output modes, a withheld
  result, a removed reply, another user, a result that cannot be read, and a second close of one run.
- `functional_tests/test_display_text_check.py`, `functional_tests/test_orchestration_turn_ledger.py`.
- `ui_tests/test_v2_orchestration_completed_results.py`: closed cards read nothing, opening reads
  once, a failed read can be tried again, and a masked reply or a conversation that is not personal
  has no cards.

**What the proof does not hold.** The saved records have the turn's steps, outcomes and result
sizes, but not the results' text. The test writes the four results again with the real retention
code and placeholder text of the saved kinds. Who acts next after attempt 4 is also taken from the
saved turn, because its retry checkpoints are not in the fixture.

## Impact

- Nothing about how a run executes, retries or ends changes, and no model is called for content.
- The ending reads each completed result once and checks it once. Both happen only on a turn that
  ends with no answer.

## Known Gaps

- **The next request is not offered these results.** A follow-up such as "use those two reviews" is
  planned without them, because a turn with no answer offers no results. Offering them is separate
  work.
- **A reply corrected after it was saved.** When the server said it would go on and then could not
  start the next attempt, the reply is corrected in place and lists nothing.
- **An attempt ended from outside its own run**, such as one whose server stopped, has no restored
  results to read and lists nothing.
- The cards are in the V2 interface. The reply's text, with the names of the steps, is the same
  everywhere.

## Validation

| OAGT-04, saved turn | Before | After |
| --- | --- | --- |
| Reply after attempts 1 to 3 | The failure; the server goes on | The same |
| Reply after attempt 4 | The failure only | The failure, the four finished steps and the unfinished answer step |
| Agent reviews that open | 0 | 2 |
| Analyses that open | 0 | 2 |
