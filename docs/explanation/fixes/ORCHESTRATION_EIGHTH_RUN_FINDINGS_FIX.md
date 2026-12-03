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
| Web search errors | Three classic chat searches failed in the first 80 seconds of the run | The search agent's model was rate limited (two) or returned a provider error (one). Nothing retries. Not changed here: see below |
| The sign-in session | Every request redirected to sign-in from about 80 minutes into the run until a page was reloaded; one sent message was lost | The platform's sign-in layer redirects a request once its session lapses, and the page does not refresh it. Not changed here: see below |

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

## Testing

- New `functional_tests/test_orchestration_run12_findings.py` (14 tests).

## What the logging added in 0.261.546 showed

- Run-status reads: answered above.
- File attempts that lose their claim: none in this run.
- Where a failed step was raised: used to find the Word paging refusal.
- A prepared answer identical to one of its inputs: none; no follow-up repeated an answer.

## Not changed, and not established

- A turn whose attempts all stall still ends with no answer although its gather steps
  succeeded (the deck turns). The server has two successors for a failed attempt, the same
  plan again and an answer from partial search results; neither fits. Answering from what
  was gathered and stating what was not delivered needs the third successor of the loop
  proposal (section 7.5, second part). Not built.
- Web search: the search agent's failure reaches the application as text only. Retrying it
  as transient needs the run's error code, and the model's quota is a deployment setting.
- The sign-in session: the page would have to refresh the platform session before it
  lapses, and the platform's sign-in settings would have to allow it.
- The page's own notice under a failed reply (its sentence and its buttons) is unchanged.
- Two turns asked a question the test did not expect (how often a "repeatable" review
  should run; which of two selected file sets is "the quality file"). Planner judgment.
- One answer excluded a shelter as stale where another counted it. The two questions read
  the file's own four-hour freshness rule differently; both programs select the latest
  approved report.
- A chart drawn with no values, a constraint-only follow-up answered in two sentences, the
  user message's planning status left at running after a run that waited on files, and
  the agent cases.
- None of this is measured until the next run.
