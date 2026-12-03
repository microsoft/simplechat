# Findings of the Eighth Test Run

Version: 0.261.549
Fixed in: 0.261.549

## Issue

The eighth test run (2 to 3 December 2026, build 0.261.546) repeated the 86 cases of the
seventh. It was scored 64 passed, 14 partial and 8 failed (62, 19 and 5 for the seventh run
on the same rule). It recorded 168 orchestration turns: 154 completed on some attempt, 5
failed, 5 completed after waiting on files, 3 asked a question and 1 could not be planned.
54 findings went back to calculation authors (62 in the seventh run, 90 in the sixth), and
2 calculation steps ended without a program (6, then 18). Six answers that failed their
check were corrected inside their own run. It was read from Application Insights and from
the saved runs.

| Group | Evidence | Cause |
| --- | --- | --- |
| A slide deck that could not be prepared | Three turns asked for a deck. Two delivered none on two attempts each; one delivered on its second attempt. Every failure was the format check of the slide content, with two corrections that changed nothing | The author of the slides was told one sentence that lists every way a slide can fail to fit, or that the content "did not match its schema". Which slide, which shape, which rule and by how much were not said |
| A calculation that found nothing | One answer reported no payment above its order where three earlier runs found about $1,600. Every allocation was classed as unallocated and every amount was zero | The program compared the engine's own `allocation_status` column with `ALLOCATED`. The engine writes `complete` or one of four `unknown_…` values, and the author had not been told which. The result it reviewed said only that the amount and status fields each held one value |
| Two calculation steps that ended on a repeated finding | One turn failed twice before its third attempt answered | Two join findings (date ranges that collide, left rows without a match) gave a count or a step number and nothing to act on, so the author returned the same program |
| A request that could not be planned | The plan was refused twice for `invalid_unavailable_reason` and planning stopped after 2 of 6 attempts. The user got no answer | The planner marked a deliverable unavailable for a reason of its own. The refusal named the list of reasons without stating them or the reason given |
| A native read that ended its step | Two turns failed with `document_action_read_failed`; neither was tried again | The action sent a paging cursor for a Word file. That was reported as a source that could not be read, not as a request to correct, so the action was not asked again |
| "Partial document evidence" on complete answers | 6 answers | Only a search reported a state for its sources. An answer that searched one file and calculated over another had one source "complete" and one "unknown", which was shown as partial |
| "Selected sources this answer did not use" naming used sources | 36 answers, mostly follow-up turns | A result made from an earlier result takes that result's documents. The runs were read newest first and already narrowed to the ones the turn may read, so the earlier run was never there to take them from |
| An image step that was not tried a third time | Rate limited (HTTP 429) on two attempts | Two attempts that fail the same steps for the same reasons are a stall. A rate limit met twice was counted as one |
| An empty answer saved as complete | One agent turn: one successful tool call, then a reply of no characters | The agent path had no check for an empty reply; the plain model path has one |
| A slow run-status read | 732 reads took 2 seconds or longer; 83 took 10 or longer and 9 took 20 or longer, which is longer than the page waits | The time is in projecting the run's files (730 of the 732). The read asked for two lists, each of which read and authorized every file again, and each authorization checked the file's sources twice: about 3 seconds a file |
| A failed turn's message | Five stacked sentences in the harness's words, a step that only waited listed as a second failure, and a pointer to "run details" | The text was assembled from every failure's message under the delivery notes |
| Web search errors | Three classic chat searches failed in the first 80 seconds of the run | The search agent's model was rate limited (two) or returned a provider error (one). Nothing made the search again |
| The sign-in session | Every request redirected to sign-in from about 80 minutes into the run until a page was reloaded; one sent message was lost | The platform's sign-in layer ends its session after a fixed time, eight hours by default, however active the page is. The browser had been signed in since the run before. From then on it redirects every request, which a page request cannot follow, so the request fails before the application receives it. The page did not renew the session |
| A turn that ended with nothing | Two turns gathered what they needed, could not prepare one file, and gave no answer | The server had two ways to follow a failed attempt: the same plan again, and an answer from partial search results. Neither fits a file that cannot be made |

## What changed

### Slide decks

- A refused layout says which slide and which shape, which rule it broke
  (`box_extends_outside_the_slide`, `box_overlaps_another`, `text_does_not_fit_its_box`,
  `table_does_not_fit_its_box`, `title_does_not_fit_the_title_rectangle`) and the
  measurements: the box, the slide size, the shape or title rectangle it overlaps, or the
  height the text needs at the smallest font beside the height the box may grow to.
- A deck that breaks its schema is told the path, the rule and the names: the shape kinds
  there are, the properties a shape has and the ones it may not have, the declared and
  actual slide counts.
- No slide text is repeated in a finding.

### Calculation engine

- The column rules state the values `allocation_status` and `cumulative_status` hold. A
  functional test pins them to the runtime.
- A comparison of either column with text it never holds is a finding
  (`status_value_never_held`) with the column, its values and the value compared.
- The result an author reviews states, for a field of numbers, its lowest and highest, and
  for a field of short text with at most 12 different values, each value and how many
  records hold it.
- Date ranges that collide in an effective-date join are one finding for the whole join:
  the key and interval columns, how many keys collide, and how many pairs end on the date
  the next starts, end after it, or have no end.
- Left rows without a match say why: an empty key, a key no right row holds, or no
  interval that holds the effective date. The finding also gives the kinds of the key
  cells on each side (text, number, empty).

### Planner

- A deliverable marked unavailable for a reason that is not listed is refused with the
  reason given and the reasons there are, and the rule that a deliverable none of them
  describes is planned.

### Actions

- A paging cursor or a cell range sent for a format without a paged inventory is refused as
  a request (`native_paging_arguments_unsupported`) with the arguments it is about. The
  action is asked again once, as for the other request refusals.
- A request refusal says which arguments it is about and that nothing was read.

### Evidence and sources

- A step that reads its sources itself (a calculation, an analysis, a comparison, a native
  read) states what it read by its own completeness.
- A source no step reported on is listed as unknown and does not make the returned
  evidence partial.
- A listed source takes the file name its run holds for it. A table read by a calculation
  was listed as "Selected source 2".
- The documents behind every result are worked out oldest run first, from the
  conversation's runs before they are narrowed, so a result made from an earlier result
  has that result's documents.

### Attempts

- An attempt whose failed steps all failed on a provider condition that passes (a rate
  limit, a timeout, an outage) is followed until the round limit. It is not stopped as a
  stall.

### Agent replies

- An agent that ends without writing anything is not saved as an empty answer. The reply
  says so. The agent is not invoked again, because that would run its tools again.

### Run-status read

- A run's detail reads each of its files once for both of its lists.
- The files are authorized inside one bounded read of the result service. A manifest is
  loaded once and a chain of earlier results is checked once, however many files share
  it; before, each file's check walked the whole chain, twice. When the read ends,
  everything it relied on is checked again on fresh authority. Nothing is kept from one
  poll to the next, so access that is withdrawn is refused on the next read as before.

### A turn that cannot make a file

- A failed attempt in which only a file's content or its rendering failed can be followed
  by an answer from the completed work. The plan is derived by the server from the failed
  attempt alone: every completed step unchanged, the steps that did not complete left
  out, and one compose step that reads what the content step read and writes it as the
  reply, with the model the content step was given.
- The server takes it when the same plan again would stall or repeat, within the round
  limit. The person can also ask for it ("Use available information").
- It passes the checks a saved plan gets and is checked against its parent like the
  existing continuation, so a continuation that does not match what the server derives
  is refused.
- It is never derived for a plan that writes its own answer, for a step that is not a
  file or its content (a calculation, a search), for a complete export of records, or from
  an attempt that is itself such a continuation.
- The reply states the file that was not created.

### Findings with nothing to act on

- Every finding records whether it held more than the rule it broke (an observation:
  counts by name, values, paths, refused arguments). The judgment is by shape, so it
  covers checks that do not exist yet.
- A turn's record counts findings without detail and failed steps whose author was never
  asked again. Each finding without detail is logged with its author, code and rule.
  Grouped over a run, these are the checks to give an observation, before a step ends on
  one of them.

### Web search

- A web search made directly from chat that fails is made again after 3 seconds and then
  after 10. A search reads and changes nothing. A failure that says the request itself
  was refused is not made again. A search inside an orchestration step is retried by the
  run, as before.

### The sign-in session

- The page's session check no longer follows a redirect, so it sees a redirect to sign in
  as one. It then asks the platform to renew the session. When the platform does, the
  request that was turned away is sent again, once. Any other network error is never
  sent again, because the application may have acted on it.
- While the person is working, the page renews the platform session in the background
  every thirty minutes.
- Where the platform will not renew it, the page says sign-in is required.

### A reply without an answer

- It opens with one sentence ("I couldn't finish all of this request." or "I couldn't
  complete this request."), then states what was not delivered, then the causes.
- A step that only waited on a failed step is not listed as a second failure.
- The sentence that sent the reader to the run details is removed; the run's notice under
  the reply holds the retry control and the details.
- The message for an answer check that did not pass reads "Part of the response did not
  pass its final check and was held back."

## Files modified

- `application/single_app/functions_generated_office_adapters.py`
- `application/single_app/functions_office_file_renderers.py`
- `application/single_app/functions_orchestration_services.py`
- `application/single_app/functions_tabular_relational.py`
- `application/single_app/functions_orchestration_native_results.py`
- `application/single_app/functions_orchestration_deliverables.py`
- `application/single_app/functions_search_service.py`
- `application/single_app/native_document_evidence.py`
- `application/single_app/semantic_kernel_plugins/document_search_plugin.py`
- `application/single_app/functions_orchestration_result_runtime.py`
- `application/single_app/functions_orchestration_progress.py`
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/functions_orchestration_rendering.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/route_backend_chats.py`
- `application/single_app/functions_orchestration_recovery.py`
- `application/single_app/functions_orchestration_turn_ledger.py`
- `application/single_app/functions_appinsights.py`
- `application/v2_ui/src/lib/apiClient.ts`
- `application/v2_ui/src/components/chat/OrchestrationRecoveryNotice.tsx`

## Testing

- New `functional_tests/test_orchestration_run12_findings.py` (17 tests).
- New `functional_tests/test_orchestration_completed_work_answer.py` (7 tests). One runs
  the whole path on the real services: a deck that cannot be prepared, the failed
  attempt, the continuation, and the reply.
- `functional_tests/test_v2_app_session_recovery.mjs`: 4 tests added for the platform
  session.

## What the logging added in 0.261.546 showed

- Run-status reads: answered above.
- File attempts that lose their claim: none in this run.
- Where a failed step was raised: used to find the Word paging refusal.
- A prepared answer identical to one of its inputs: none; no follow-up repeated an answer.

## Not changed, and not established

- The answer from completed work covers one content step and its files. A turn whose
  calculation or search fails still ends without an answer: answering there would put a
  figure in the reply that no step established. The planner revising a plan after such a
  failure (loop proposal, section 7.5, items 5 to 7) is not built.
- Web search: the search model's quota is a deployment setting and is unchanged.
- The sign-in session, as the server saw it: the application received no request from
  the page for seven minutes (one health check apart) while its runs went on working,
  and it answered every request of the run with 200 or 304. It never refused or
  redirected one, and no request for a sign-in path reached it. The lapse was wholly in
  the platform layer in front of the application.
- The sign-in session: the renewal was checked by hand against the test deployment (the
  platform answered 200 and moved the token's expiry forward an hour). Whether it also
  extends the eight-hour session cannot be read from a page and is not established.
- The page's notice under a failed reply no longer repeats that the answer needs revision.
  Its other sentences and its buttons are unchanged.
- Two turns asked a question the test did not expect (how often a "repeatable" review
  should run; which of two selected file sets is "the quality file"). Planner judgment.
- One answer excluded a shelter as stale where another counted it. The two questions read
  the file's own four-hour freshness rule differently; both programs select the latest
  approved report.
- A chart drawn with no values, a constraint-only follow-up answered in two sentences, the
  user message's planning status left at running after a run that waited on files, and
  the agent cases.
- None of this is measured until the next run.
