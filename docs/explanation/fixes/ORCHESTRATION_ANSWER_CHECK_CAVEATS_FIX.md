# Orchestration Answer Check Caveats Fix

Version: 1.0.56
Fixed in: 1.0.56

## Issue

In test run 17, on 1.0.51, 30 delivered answers ended with "A final check of this answer could
not confirm all of it:". Many of them were correct. Six saved answers were read through the
application and show the causes:

- **OAGT-07, a slide deck.** The caveat said "Some statements could not be confirmed against the
  sources" and listed `"prepared_slide_deck_v1" (deck.schema_version); "3" (deck.slide_count);
  "wide" (deck.size); and 94 more`. The schema version, the slide count, the slide size, layout
  names and every box's measurements were checked as claims, and their internal paths were
  shown to the person.
- **ARMY-06.** "Organize the support site as a west-to-east functional band: Admin/HQ at the
  west, sleeping centrally, and supplies at the east." This is the layout the person asked the
  assistant to propose. It was judged against the sources as a fact and flagged.
- **TRIB-08, turn 3.** "The separate internal working memo was left unchanged." and "the revised
  council briefing was prepared with restricted site and contact details removed." These say what
  the run did. They were judged against the sources, which say nothing about the run, and the
  caveat added "(answer)", the name of the output field, after each.
- **FEMA-02.** "The source materials are synthetic exercise material, not government records."
- **K-09, an image request.** The illustration was made and shown, and the caveat said "Part of
  what you asked for may not be covered" and quoted the request.
- **OIG-02, turn 1.** The caveat said "Part of what you asked for may not be covered: Reconcile
  them with the payments and credits before we decide what to ask about."

## Root cause

1. **Every value of a structured output was a part of the answer.** `number_answer` divided a
   JSON answer at every leaf value. A slide deck has a few dozen words and many layout values,
   so most of its "claims" were the schema version, counts, enum values and measurements. The
   caveat showed each claim with its path.
2. **No kind for the answer's own proposal.** A recommendation was labeled as a statement taken
   from a source, which had to be found in the sources.
3. **No kind for a statement about the run's own work.** The check had only the sources as
   evidence, and nothing there can confirm what the run prepared or left unchanged.
4. **FEMA-02's sentence came from the planner's instruction.** The answer step was told "State
   that the source materials are synthetic exercise material, not government records." The
   planner saw that label in the selected files (the data sets carry an `exercise_label`
   column, and the occupancy file's stored description says the same). The step's bound inputs
   were the calculated records, coverage and lineage, which do not carry that column, so the
   claim was unsupported against what the step was given. Neither the server nor a prompt
   template supplies the sentence, so it is not `server_owned`: text a planner tells a step to
   state is still a claim the step's inputs have to hold. The remaining gap is upstream (the
   plan did not bind a source that holds the label) and is not changed here.
5. **What the run delivers was not evidence for the items.** The K-09 answer step wrote no image
   token, so the server added the image after the answer, after the check. The checked text
   was two sentences. Nothing in it was the illustration, so the item was missing.
6. **Only a claim could provide an item.** OIG-02's answer had a "Focused questions to ask next"
   section with five questions. A question to the reader is labeled `address`, which states
   nothing true or false, and the server dropped the items such parts provide. Every question
   was there, and the item was shown as not covered. This is a different cause from K-09.

## Technical details

### Files modified

- `application/single_app/functions_claim_check.py`: content fields, the `proposal` and `work`
  kinds, the run record, delivered outputs, parts that provide items, no paths shown,
  `CLAIM_CHECK_VERSION` 4.
- `application/single_app/functions_task_completeness.py`: passes the delivered outputs and the
  run record, reads emptied structures by content field, logs the new counts.
- `application/single_app/functions_orchestration_composition.py`: `_delivered_outputs` and
  `_run_record`, given to the answer check of a composed answer and of a retained final answer.
- `application/single_app/functions_generated_export_registry.py`: the slide deck schema marks
  its content fields.
- `application/single_app/config.py`: version 1.0.56.
- `functional_tests/test_orchestration_answer_check_caveats.py`: new.
- The five planner golden fixtures and their tests: recaptured (the schema's new mark).

### Code changes

**Content fields, declared by each output (OAGT-07).** `answer_content(contract)` reads each
output of a JSON answer. A text or Markdown output is content whole. An output whose profile
schema marks fields with `x-content` is read through that schema: only the marked fields are
parts of the answer. `text` is divided into sentences as an answer is, and `block` is one part,
as a fenced block is. An output whose schema marks nothing, such as records, is content
throughout, as before. The schema walk follows `$ref`, and for `oneOf` and `anyOf` it takes the
branch whose constants the value has, so a deck's text box, table and diagram are told apart by
their `type`. No field names are listed anywhere in the check.

The slide deck schema marks the deck title, each slide's title and notes, paragraph text, table
cells and image and diagram descriptions as `text`, and a diagram's Mermaid source as `block`.
JSON Schema ignores keywords it does not define, so validation does not change. Empty
structures are found among content fields only.

**No path or field name shown.** `_claim_words` shows a claim's own words, and for a Markdown
table cell its column and row. A value's path stays in `where`, which the answer step is given
with each finding.

**`proposal` (ARMY-06).** A new claim kind: the answer's own proposal or recommendation of what
to do. Like a conclusion it names the parts it rests on, holds only when they hold, and is
judged for following from them by the conclusions call. `conclusion` keeps totals, rankings and
comparisons.

**`work` and the run record (TRIB-08).** A new claim kind: a statement about what this run did or
did not do. Work statements are asked about with one piece, `run_record`, and every other claim
is asked about with the evidence only. The compose step builds the record from the approved plan:
each step's id, capability, title, what it delivers, and state (`completed`, `failed`,
`this_step`, `not_run_yet`, `disabled`), and the files the run has made so far. A work statement
needs a supporting piece under every knowledge basis. Without a record it is unsupported. The
caveat names such statements in their own sentence: "Some statements about what this run did
could not be confirmed against its record".

**Delivered outputs (K-09).** The compose step lists what the run delivers with the answer
whatever its text says: each image given to the step, each chart drawn from the results it
reads, and each file made so far. The items call is given them as `delivered` (`d1`, `d2`, ...,
with kind and description), and each item lists the delivered outputs it asks for. An item that
names one is provided, and its requirement says so.

**Parts written for the reader provide items (OIG-02).** A part labeled `address` (a question, an
offer or an instruction written for the reader) keeps the items it provides. Headings,
connectives and citations still provide none.

**Version.** `CLAIM_CHECK_VERSION` is 4. A record or items list saved under 3 is not reused.

### What each example now does

| Example | Before | Now |
|---|---|---|
| OAGT-07 | 97 layout and schema values checked, shown with paths | Only the deck's words are parts; layout values are not checked; no path is shown |
| ARMY-06 | The layout proposal is unsupported against the sources | A `proposal` resting on the region claims holds when they hold and it follows from them |
| TRIB-08 t3 | Both sentences unsupported, shown with "(answer)" | `work` statements asked against the run record (this step prepares the briefing; no step changes the memo) |
| FEMA-02 | Unsupported | Unchanged on purpose: the planner's instruction supplied it, the step's inputs do not hold it, and it is not server text |
| K-09 | "may not be covered" with the request quoted | The illustration is a delivered output that provides the item |
| OIG-02 t1 | "may not be covered" although five questions were there | The questions, labeled `address`, provide the item. A real gap would still be reported |

### Testing

`functional_tests/test_orchestration_answer_check_caveats.py` has a case for each example: deck
content fields with schema validation unchanged, emptied structures among content fields only,
and no path in the caveat; a proposal resting on claims; work statements asked only with the run
record, under every basis; an instructed sentence still checked; a delivered image providing its
item, with the items call's format and payload; questions providing an item while a heading alone
does not; `check_and_correct` passing both new inputs; and the compose step's record and
delivered list.

### Impact

- Fewer caveats on correct answers with slide decks, proposals, statements about the run's own
  work, delivered images, charts and files, and requested questions.
- The planner and compose models see the deck schema with its `x-content` marks.
- A step's checkpoint fingerprint includes its output profile's schema, so a slide deck step
  saved before 1.0.56 is prepared again rather than reused.
- `Answer check measured.` adds `proposal_claim_count`, `work_claim_count`, `delivered_count` and
  `delivered_item_count`.

## Validation

- New test file: 8 passed.
- The test files that use the changed modules, and the five recaptured goldens, run one process
  per file. The results are recorded in the pull request.
- Not yet measured by a test run in the deployed app.
