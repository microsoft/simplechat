# Orchestration Gap Kinds Fix

Version: 1.0.132
Fixed in: 1.0.132

> **Partly superseded in 1.0.145.** The gap kinds stand. The rule that held an information gap
> only while something was left unread (`gather_again_new`, `nothing_new_to_gather`,
> `gather_reads_nothing_new`) was removed: the planner now decides whether another gather can
> fill a gap. See [The Planner Decides Whether Another Gather Can Fill a Gap](ORCHESTRATION_GAP_LOOP_FIX.md).

## Issue

Test run 20 ran 100 cases on build 1.0.105 with "Gather again when the answer states a gap" on.
Fourteen turns held their answer because its check said the answer stated a gap. Every hold was
on the first attempt, and each was followed by a second attempt that gathered again.

- **Three of the fourteen gaps closed.** A held turn took 296 to 1,557 seconds from send to
  settle, with a median of 503 seconds.
- **Two of the three useful second attempts made a missing deliverable, not missing
  information.**
  - W-09's first answer did not show the chart.
  - OWEB-02's first answer said the Word file was not created. Holding the answer had stopped
    the render step that makes the file.

  Another search could make neither. The second attempt made them because it ran the answer step
  and the render step again.
- **OWEB-06's gap was where the exercise takes place**, which only the person knows. Gathering
  again cannot find it.
- **Every held turn's first attempt had read every document the person selected.** Most second
  attempts searched the same documents, or the web, again with another query.
- **The claim check checked two things that are not claims:**
  - **OIG-08:** a part of the answer started with the citation marker that closed the sentence
    before it, and the marker was checked as a claim.
  - **USFS-08 (turn 1, attempt 2):** the line saying who the review was prepared for was checked
    against the sources. It was the only claim not met.

## Root Cause

- **A stated gap had no kind.** `gather_again_decision` reads only facts of the plan: the setting,
  the attempt, the rounds left, acting steps and gather steps. So every first attempt with a gather
  step held every stated gap, whatever would fill it.
- **Since 1.0.96 a plan that follows a held answer must add a new gather step.** A new query over
  sources the attempt had already read counted as one.
- **The claim check found citation markers with a pattern over the answer.** A marker that closed
  one sentence was not part of that sentence, so it stood at the start of the next part.
- **Nothing about the person or the turn was evidence**, so a line about them could only be
  unsupported.

## Technical Details

### Files Modified

- `application/single_app/functions_claim_check.py`
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_progress.py`
- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_plan_successor.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_orchestration_runs.py`
- `application/single_app/functions_orchestration_plan_revisions.py`
- `application/single_app/functions_orchestration_plan_editing.py`
- `application/single_app/config.py` (version 1.0.132)
- `functional_tests/test_orchestration_gap_kinds.py` (new)
- Updated tests:
  - `test_orchestration_gather_again.py`
  - `test_orchestration_gather_again_new_gather.py`
  - `test_orchestration_stated_gaps_gather_again.py`
  - `test_orchestration_claim_check.py`
  - `test_orchestration_contradictions_delivered.py`
  - `test_orchestration_answer_check_caveats.py`
  - `test_orchestration_answer_redesign.py`
  - `test_orchestration_existing_workflow_answer.py`
  - `test_orchestration_workflow_proposal_answer_outcome.py`
  - `test_task_completeness_presentation_findings.py`
- `functional_tests/cosmos_response_boundaries.json` (module digests)
- `docs/explanation/features/ORCHESTRATION_GATHER_AGAIN.md`
- `docs/explanation/features/ORCHESTRATION_CLAIM_CHECK.md`
- `docs/explanation/release_notes.md`

### Each stated gap has a kind

What would fill a gap is one of three kinds:

| Kind | What is missing |
|------|-----------------|
| `deliverable_missing` | A chart, diagram, image or file of the plan. The step that makes it makes it; a search does not. |
| `information_missing` | Something a source could hold. |
| `person_only` | Something only the person can supply, such as their own location, plans or preferences. |

The claim check, which is on by default, types each stated gap from its items and labels, never
from the wording (`gap_of`):

- An item that comes only from deliverables that are not the text answer is
  `deliverable_missing`, with those deliverables' IDs.
- The labels call has a new required field, `person_only`. It lists the parts labeled absence
  whose missing information only the person can supply. Its enum is the call's own unit IDs, and
  `normalize_person_only` keeps only parts labeled absence or a continuation of one. A reply
  without the list is refused (`reply_rule: person_only_invalid`). An item stated as absent by
  such a part is `person_only`.
- Any other stated item is `information_missing`.

The older whole-answer check asks for `gap_kind` on each requirement. The field is required,
with the three kinds or an empty string. A stated gap without a kind is refused
(`report_rule: gap_kind_invalid`).

`stated_gap_requirements` returns `gap_kinds` and `gap_deliverables` with each stated gap. A gap
saved before 1.0.132 has no kinds and is read as `information_missing`. Under the claim check a
requirement with a `person_only` gap also has `person_only_shown`: one line for each such item,
the requested item and the answer's own words that say what is missing (`SHOWN_PERSON_ONLY`).
The public check report shows all three.

### What follows each kind

`gap_not_held_reason(stated_gaps, new)` decides from the kinds:

| Kinds stated | The answer is | Reason recorded (`gather_again_skipped`) |
|--------------|---------------|------------------------------------------|
| Any `information_missing`, with something new to gather | Held for another gather | (held) |
| Any `information_missing`, with nothing new | Delivered at once, with its gap stated | `nothing_new_to_gather` |
| `person_only`, no information | Delivered on the attempt that found it, with a note that asks the person | `person_only` |
| Only `deliverable_missing` | Delivered at once | `deliverable_made_by_its_step` |

**A missing deliverable.** Once the answer is delivered, a render step that was waiting for it
runs in the same attempt. A held answer had stopped it.

A chart or diagram the delivered answer does not show fails the attempt as
`visual_not_delivered`. The automatic retry then runs only the answer step again
(`redraw_step_ids`). While the answer was held, nothing could draw the chart: `visual_delivery`
had no completed answer step to run again.

**A gap only the person can fill.** It is delivered on the attempt that found it: nothing is
gathered and no other attempt runs. The reply carries a note, after the check's other notes,
that names what only the person can give (`person_only_note`). Which gaps it names is the typed
gap; each line is the requested item and the answer's own words that say what is missing
(`person_only_shown`), or under the whole-answer check the requirement. In chat, that note is the ask: the person gives it in their next message.
The planning form stays the only form, asked before a plan runs; no question path is added
after a run.

**Information.** It is held only while there is something new to gather. A held answer is
handled as before:

- the composition saves `gather_again: held` and `gather_again_new` on the step's report;
- `automatic_continuation` asks the planner for a revised plan.

The held log line adds `gap_kinds`, `unread_source_count` and `unused_capability_count`. Every
answer that states a gap records its kinds in the log line for a gap that was not held.

### Something new to gather

The executor computes `gather_again_new` before the answer step runs, only for an attempt that
may hold its answer. It is a fact the server holds, never read from the answer:

- **`unread_sources`:** the documents the person selected for the turn that the plan does not
  read.
- **`unused_capabilities`:** the capabilities that read the public web, when no enabled step of
  the plan reads it. These are `public_web_capability_ids`: `web_search`, `url_fetch` and
  `deep_research`. They are resolved for the turn exactly as the planner's are
  (`resolve_available_capability_ids`, with the same request context and the administrator's
  capability list).

These are not counted:

- **Another query, or a deeper read, of a source the attempt already read.** A second web search,
  or deep research after a web search, reads the same web.
- **Documents the person did not select.** When the person names no document, the server's
  candidate probe has already searched the library for the planner.
- **Capabilities that read no source of the question:** conversation search and read, document
  and spreadsheet inspection, and workflow results. They are always offered, so counting them
  would hold every gap.
- **Capabilities that act outside the conversation.**

### A plan that follows a held answer reads something new

`PlanRevision` reads `gather_again_new` from the held rows' reports. It gives the planner that
value as `held_answer.something_new`. `HELD_ANSWER_RULE` adds `that_step_reads`.

`require_gather` keeps its 1.0.96 rule (`no_new_gather_step`). It adds a second rule: at least
one new gather step must read something new. A step does when it meets one of these:

- it uses a capability in `unused_capabilities`;
- it names a document in `unread_sources`;
- it is a `document_search` without `document_ids` while a selected document is unread.

Otherwise the plan is refused (`gather_reads_nothing_new`), and its feedback lists the held
steps, the new gather steps and what was new. The held answer is then delivered as it stands
from its saved check, as for any refused revision. A held answer saved before 1.0.132 has no
`gather_again_new`, so nothing is new and any plan is refused.

A step that uses an unused web capability is outside the approved plan. Such a plan waits for
the person's approval (from 1.0.3), so the server never widens a plan by itself. A plan that
reads an unread selected document stays inside the approved plan and runs at once.

The log line for the revision adds `unread_source_count` and `unused_capability_count` for a
held answer.

### The server's citation markers are not claims

`build_inline_citation_marker` writes the marker for each document citation. The composition
collects those exact strings from the answer step's inputs (`_citation_markers`). They go to the
check as `check_and_correct(..., citation_markers=...)`, and on to the claim check as `markers`.

- Each marker is found where it stands, never by a pattern.
- A part never starts or ends with a marker.
- A part's text and the marked answer leave markers out.
- A correction that leaves only markers in a list or table has emptied it.

The pattern that guessed at markers (`_MARKER_RE`) is removed; `_TAG_RE` keeps finding HTML tags.
Without markers, text that looks like one is ordinary text. The claim check's counts add
`marker_count`.

### The turn is a piece of evidence

Every claim is asked with a piece named `turn_context` (`TURN_PIECE`), including statements
about the run's own work. It holds:

- `person`: the person's display name.
- `local_date`, `weekday` and `local_time`: when the attempt was created, in the turn's time zone.
- `time_zone`.

The route keeps the display name on the turn context (`user_display_name`, at most 200
characters). It is carried by:

- run creation;
- plan revisions;
- plan edits;
- restored selections.

The run record also keeps `turn_started_at`: the first attempt's creation, which every later
attempt, revision and edit of the turn keeps. `RunContext` gains `user_display_name` and
`turn_started_at`. The display name is never logged.

The time is the turn's, not the attempt's. With each attempt's own creation time, an attempt
the server started in a later minute changed the check's evidence, so the check an earlier
attempt saved was not resumed and was asked again from the start. CI found this in
`test_orchestration_one_turn.py`, where the second attempt ran out of scripted replies.

The piece is not a source the answer was written from. An answer written only from the person's
message keeps the rule that delivers it when its check cannot finish: `turn_context` is allowed
beside the person's message, saved memory and history (`check_and_correct`).

`CLAIM_CHECK_VERSION` is 8 (7 was the 1.0.129 numbering change), so a check saved under an earlier
version is not reused.

## Run 20's held turns under this change

The kind is the one each stated gap would most likely be given: the check types it when it runs.

Every first attempt below read every selected document. "Web" means the plan read the public
web. Times are from the saved runs: the first attempt from creation to completion, and the turn
from the first attempt's creation to the last attempt's completion. The held time saved is the
turn's time less its first attempt's: what the hold added in run 20.

| Turn | Gap the answer stated (paraphrased) | Kind | Selected documents read | Web | Something new | Under 1.0.132 | First attempt | Turn in run 20 | Held time saved |
|------|-------------------------------------|------|-------------------------|-----|---------------|---------------|---------------|----------------|-----------------|
| FDA-04 t1 | A verification reference is missing from the records | `information_missing` | 11 of 11 | No | The web | Held. The planner adds a web read, which waits for approval, or delivers as it stands | 550 s | 1,005 s | — |
| OAGT-05 t1 | The report query's response is not in what was read | `information_missing` | none selected | Yes (deep research) | Nothing | Delivered at once | 538 s | 651 s | 113 s |
| OIG-02 t1 | No cross-link between two invoice families | `information_missing` | 7 of 7 | No | The web | Held, as FDA-04 | 194 s | 448 s | — |
| OIG-08 t1 | The full contract and inspection file are not in the materials | `information_missing` | 15 of 15 | No | The web | Held, as FDA-04. The citation marker is no longer a claim | 112 s | 401 s | — |
| OIG-09 t2 | Some categories were not found in the reviewed passages | `information_missing` | 5 of 5 | No | The web | Held, as FDA-04 | 263 s | 681 s | — |
| OIG-11 t1 | The full memo text is not in the comment review | `information_missing` | 5 of 5 | No | The web | Held, as FDA-04 | 321 s | 460 s | — |
| OWEB-01 t1 | The airspace class's vertical limits are not in the findings | `information_missing` | none selected | Yes | Nothing | Delivered at once with the gap. Run 20's second query found the limits; this rule gives that up | 106 s | 277 s | 171 s |
| OWEB-02 t1 | Coverage the brief lacks; the Word file not created | `information_missing` and `deliverable_missing` | 3 of 3 | Yes | Nothing | Delivered at once; the render step makes the Word file in the same attempt | 440 s | 1,149 s | Up to 709 s, less the render |
| OWEB-03 t1 | The full methodology is not in the excerpts | `information_missing` | none selected | Yes | Nothing | Delivered at once | 227 s | 459 s | 232 s |
| OWEB-06 t1 | No forecast for the exercise area, which only the person can place | `person_only` | 1 of 1 | Yes | Not needed | Delivered on its first attempt, with nothing gathered and no other attempt. The reply's note names what only the person can give | 85 s | 280 s | 195 s |
| OWEB-09 t1 | Procedure titles are not in the excerpts | `information_missing` | 5 of 5 | Yes | Nothing | Delivered at once | 548 s | 1,532 s | 984 s |
| TRIB-03 t2 | One asset has no approved inspection | `information_missing` | 4 of 4 | No | The web | Held, as FDA-04 | 165 s | 446 s | — |
| USFS-08 t1 | Task-level objectives are not in the sources | `information_missing` | 5 of 5 | No | The web | Held, as FDA-04. "Prepared for" the person is supported by the turn | 400 s | 692 s | — |
| W-09 t1 | The final figure for the current year; the chart not shown | `information_missing` and `deliverable_missing` | none selected | Yes | Nothing | Delivered at once; the missing chart fails the attempt, and the automatic retry runs only the answer step | 82 s | 304 s | Up to 222 s, less the retry |

**In sum:**

- Seven answers would be delivered at once. In run 20 the hold added 113 to 984 seconds to each
  of them: the turn's time less its first attempt's. Two of them still take a little longer than
  their first attempt:
  - OWEB-02's first attempt now also renders its Word file.
  - W-09 still has one retry, which runs only its answer step.
- Seven document turns would still be held, because the web was open to them and their plans read
  none of it. The planner then decides:
  - it adds a web read, which waits for the person's approval;
  - or it writes no new gather, and the held answer is delivered as it stands.

  Several of these gaps are findings about the person's own records. For example, TRIB-03's
  asset has no approved inspection. The web cannot fill them, and the planner is given the
  stated gaps to judge that.
- Some stated gaps were findings the person asked for, not missing information. Examples are
  OIG-09's absent categories, TRIB-03's missing inspection and the coverage OWEB-02's brief
  lacks. Whether such a line is labeled absence is a question for the check's labels, and this
  change does not alter it.
- OWEB-06 is `person_only`. It is delivered on its first attempt, which saves the 195 seconds the
  hold added in run 20, and the reply's note names what only the person can give: where the
  exercise takes place. Typed as information, it would be delivered at once too: its plan read the
  selected document and the web.

## What Was Left

- **A gap only the person can fill is asked for in the reply, not in a form.** The note names
  what only the person can give, and they give it in their next message. The planning form stays
  the only form, asked before a plan runs. No question path is added after a run, and the planner
  is not changed to ask before a run for something only the person has.
- **A new query of a source already read is no longer a reason to hold.** OWEB-01's useful second
  attempt in run 20 was one: a second web search with another query found the limits.
- **The web counts as new for any turn whose plan read none of it**, when the deployment allows
  web search. The planner decides whether a web read could fill the gap. If it adds one, the
  plan waits for the person's approval.
- **The gap kind is the check model's call.** A gap typed as a missing deliverable or as
  person-only is delivered at once, even when another gather could have filled it.

## Testing

`functional_tests/test_orchestration_gap_kinds.py` covers:

- the three kinds from items, deliverables and labels;
- the labels call's `person_only` field and its strict reading;
- a stated gap saved before 1.0.132 read as information;
- the decision for each kind, with and without something new;
- `gather_again_new`: unread selected documents, and the web when a plan read none of it;
- W-09's chart, redrawn by the answer step once the answer is delivered and not while it is held;
- OWEB-02's file, made by the render step on the first attempt;
- a person-only gap delivered on its first attempt, with nothing gathered and no other attempt,
  and the reply's note naming what only the person can give;
- an information gap with nothing new, delivered at once with no such note;
- the note: one line for each person-only gap, from the typed gap, and none for any other kind;
- an information gap with an unread selected document: held, and only a plan that reads it runs;
- OIG-08's citation marker, not checked as a claim;
- USFS-08's line about the person, supported by the turn;
- the display name kept on the turn for every attempt.

The existing gather-again, stated-gap, claim-check and answer-check tests now give and expect
the new fields: `gap_kind`, `person_only`, `gap_kinds` and `something_new`.
`test_task_completeness_runtime.py` keeps a context-only answer's delivery when its check cannot
finish, now with the turn's context in the evidence.

## Validation

- **Before:** W-09 and OWEB-02 were held for another gather. Their second attempts made the chart
  and the file only because they ran the answer and render steps again.
- **After:** both answers are delivered on the first attempt. The render step makes the file in
  that attempt. The chart is drawn again by a retry that runs only the answer step.
- **Before:** OWEB-06 was held to gather where the exercise takes place.
- **After:** OWEB-06 is delivered on its first attempt, and the reply's note names what only the
  person can give.
- **Before:** a second web search or document search with a new query counted as gathering again.
- **After:** a plan that follows a held answer must read a selected document the attempt did not
  read, or the web when the attempt read none of it.
- **Before:** OIG-08 checked a citation marker as a claim, and USFS-08 checked "prepared for" the
  person against the sources.
- **After:** the marker is not a part, and the line about the person is asked with the turn's
  context.
