# Orchestration: The Answer Check, Claim by Claim

Version: 1.0.414
Implemented in: 1.0.4 (the check); 1.0.8 (corrections from findings, the answer step in as many
calls as its inputs need, on by default); 1.0.51 (the server numbers the answer's parts, items
come from the person's request, each finding counts once, support follows the knowledge basis,
every finding goes back to the answer step, a correction may not empty a structure, a correction
replies as an object, and only a contradiction withholds an answer); 1.0.56 (content fields of a
structured output, proposals, statements about the run's own work, delivered outputs and parts
written for the reader as providing items); 1.0.83 (a contradiction is delivered with the
difference stated, a proposal is not asked of the evidence, a statement about the run's own work
is asked with the results the step reads, a cell is named by its column and row, and an item
stated as not found in part is met by a stated gap); 1.0.96 (a page of the public web stands for
a claim only when it states it of what the claim names, or a piece links the two); 1.0.132 (the
server's own citation markers are found as the exact strings it built, each stated gap has a
kind, and the turn's context is a piece of evidence); 1.0.147 (what a later step of the turn
owns is judged when that step has run); 1.0.201 (the only check, for chat and saved workflow
tasks; the check made on the whole answer, its word lists and its setting removed); 1.0.262 (the
person's words beside the app's reading of them, and a difference with the run's record written
from its values); 1.0.321 (a verdict is kept by the pieces its call held, the items of the same
request scope are kept for another answer, and every call is timed by stage); 1.0.391 (a step of the
run's record says what came of it, and refusals and card decisions are facts of the turn); 1.0.414 (a
statement that something was not found needs a result that was checked)

## Overview

The check of an answer is made claim by claim, every finding goes back to the answer step, and
the answer step writes from its inputs in as many calls as they need. This is section 6 of the
orchestration loop proposal
([ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md), sections
6.3 to 6.5). From 1.0.201 it is the only check of an answer's content, for chat orchestration
and for saved workflow tasks, and it has no setting.

Until 1.0.201 a setting, **Check Answers Claim By Claim**
(`enable_chat_orchestration_claim_check`, on by default from 1.0.8), chose between this check
and the one that existed before, and saved workflow tasks always used the older one. That check
sent the request, the contract, every piece of evidence and the whole answer in one model call
and returned one verdict for "every claim is supported". When a passing verdict quoted text
that was not in the answer, it accepted the verdict if the requirement's wording held one of a
list of words ("no", "without", "concise", "format" and others) and put the answer's first line
in place of the quote. 1.0.201 removed that check, its word lists and the setting
([OLD_ANSWER_CHECK_REMOVED_FIX.md](../fixes/OLD_ANSWER_CHECK_REMOVED_FIX.md)).

History:

- 1.0.4 built the check (6.3), off by default.
- 1.0.8 built the rest of section 6: corrections from findings (6.4), verdicts carried across a
  correction, every part of the answer accounted for (6.7, decision 2), the answer step in as
  many calls as its inputs need (6.5), image tokens read where their author wrote them (item
  51), and the measures of 6.6.
- 1.0.51 rebuilt the check after test run 16
  ([ORCHESTRATION_CLAIM_CHECK_REDESIGN_FIX.md](../fixes/ORCHESTRATION_CLAIM_CHECK_REDESIGN_FIX.md)).
  One call used to copy every claim of the answer and list the requested items from the
  planner's instruction. Copies that differed by a character were errors, the instruction's
  lines were checked and shown to people as requests, one claim was counted twice, values a
  general-knowledge answer was given were unsupported, and an edit that was given no evidence
  emptied tables, charts and sections.
- 1.0.56 removed caveats test run 17 put on correct answers
  ([ORCHESTRATION_ANSWER_CHECK_CAVEATS_FIX.md](../fixes/ORCHESTRATION_ANSWER_CHECK_CAVEATS_FIX.md)).
  Only the fields a structured output's own schema marks `x-content` are parts of the answer, and
  no path is shown to the person. A `proposal` rests on the claims it uses as a conclusion does.
  A `work` statement, about what the run itself did, is asked only with the run's record (its
  plan steps, their states and the files it made). The items call is given the images, charts
  and files the run delivers with the answer, and an item one of them provides is provided. A
  part labeled `address` keeps the items it provides.
- 1.0.83 acted on test run 18
  ([ORCHESTRATION_CONTRADICTIONS_DELIVERED_FIX.md](../fixes/ORCHESTRATION_CONTRADICTIONS_DELIVERED_FIX.md)).
  By the project owner's decision of 2026-12-07 a contradiction is not a failure: the answer is
  delivered, and its note states each difference as information. A proposal is not asked of the
  evidence. A `work` statement is asked with the run's record, which now names what each step
  reads and the file each render step makes, and with the results the answer step reads. A value
  of a records output is named by its column and row. After test run 18A, a requested item the
  answer says, in whole or in part, that what was gathered does not hold is met by a stated gap,
  so Gather Again sees it.
- 1.0.96 acted on test run 19
  ([ORCHESTRATION_GATHER_AGAIN_NEW_GATHER_FIX.md](../fixes/ORCHESTRATION_GATHER_AGAIN_NEW_GATHER_FIX.md)).
  A forecast page for a town supported "the forecast for the exercise area", a place only the
  person's documents named, and nothing linked the two. A verdict that rests on a page of the
  public web now says whether the page states it of what the claim names, or which piece links
  them.
- 1.0.132 acted on test run 20
  ([ORCHESTRATION_GAP_KINDS_FIX.md](../fixes/ORCHESTRATION_GAP_KINDS_FIX.md)). A citation
  marker that closed one sentence began the next part and was checked as a claim. The line saying
  who an answer was prepared for was checked against the sources. Now:
  - the server's citation markers are the exact strings it built, never found by a pattern;
  - the turn's context (the person's display name, and their local date, time and time zone) is
    a piece of evidence;
  - each stated gap has a kind, from which Gather Again decides what follows.
- 1.0.253 acted on test run 25
  ([RUN25_GAP_ROUND_FACTS_FIX.md](../fixes/RUN25_GAP_ROUND_FACTS_FIX.md)). A requirement met by a
  stated gap lists every statement of what was not found (`gap_statements`) with the pieces whose
  verdicts show it. They were already in the check; only a text quoting three of them left it.
- 1.0.262 acted on test run 25
  ([RUN25_FOLLOW_UP_ACTS_ON_FIX.md](../fixes/RUN25_FOLLOW_UP_ACTS_ON_FIX.md)). The request given to
  the check is the person's own message. Where a follow-up was read within its conversation, that
  reading is given beside it as `request_reading`. A contradiction that rests on the run's record
  names a step and a field, and the server writes what the record shows.
- 1.0.201 made this the only check of an answer's content. Saved workflow tasks, which had
  always used the check made on the whole answer, are checked claim by claim, and a finding goes
  back to the task's own model, which writes the answer again from the task's inputs. The check
  made on the whole answer, the word lists it read a requirement's wording with, and the setting
  were removed.

Dependencies: the answer check (`enable_chat_orchestration_completeness_check`; for saved
workflow tasks `enable_workflow_completeness_check`).

## Technical specifications

### The check

The server numbers the parts of the answer (`number_answer`), and four kinds of call ask closed
questions about them. Nothing is copied by a model.

| Call | What it is sent | What it returns |
| --- | --- | --- |
| Items (`completeness_claim_items`, format `requested_items`) | The person's own request, its parts marked `⟦r1⟧`, `⟦r2⟧`; the app's reading of a follow-up where it differs (`request_reading`, from 1.0.262); the deliverables the approved plan gives this answer (`this_step_delivers`); what other steps provide (`other_steps_deliver`); what cannot be provided here (`not_available`). Never the planner's instruction to the step | What the answer must provide. Each item names the parts of the request or the deliverables it comes from, and the condition the request puts on it, if any (`only_when`, from 1.0.273) |
| Labels (`completeness_claim_labels`, format `answer_part_labels`) | The request, the items, the answer with each part marked `⟦u1⟧`, the parts to label (at most 80), and where some of them are | For each part, by its id: its role, the items it provides and, for a conclusion, the parts it rests on. Where an item has a condition, also the items the answer shows are not called for, each with the part that shows it (`not_called_for`, from 1.0.273). The server accepts one only when that part is a claim that holds |
| Evidence (`completeness_claim_evidence`, format `claim_verdicts`) | The marked answer, the claims to ask about (at most 120) and some pieces of evidence | For each claim: supports, contradicts or silent, the piece, and for a contradiction the piece's own words. In a call that holds the run's record, also the record's step and field a contradiction rests on (from 1.0.262) |
| Conclusions (`completeness_claim_conclusions`, format `claim_conclusions`) | Each conclusion and the claims it rests on. No evidence | Whether it follows, and why not |

**The parts.** The server divides the answer by the grammar of Markdown:

- A fenced block is one part, with `{"fenced": info}`.
- Each table cell is a part. A header cell has `{"table_header": true}`; a body cell has its
  column and its row's first cell. A cell of the first column has its row's number instead
  (from 1.0.83), so its own value is not repeated as its row.
- Each heading is a part.
- Each sentence of a paragraph line or a list item is a part.
- A token the server replaces with a chart or an image (`[[chart:...]]`, `[[image:...]]`, and a
  Markdown image whose address begins `asset:`) is a part of its own, labeled `placed`. It
  provides what it shows and is not asked about.
- A JSON answer (records or structured values) is divided at its values, each with its path. A
  text value is divided as Markdown.
- A value of a records output also has its column and its row (from 1.0.83). The column is the
  declared column name, which is the CSV header. The row is named by the value of its key
  column: the first declared column whose values are present, scalar and distinct in every row.
  A cell of the key column, and every cell of rows that have no key column, is named by its
  row's number.
- The server's own citation markers and HTML tags are not parts. Text the server wrote into the
  answer, such as a native audit table, holds no part. From 1.0.180 that section shows a summary
  per file and only the facts the answer cites; each row it could hold is masked on its own. From 1.0.132 a marker is found as the
  exact string the server built for the answer step's inputs (`markers`, from each input's
  `document_citations`), never by a pattern. A part never starts or ends with a marker, and
  neither a part's text nor the marked answer holds one. Before, a pattern found them, and a
  marker that closed one sentence began the next part.

Every other letter and digit lies in one part. At most 800 parts are checked in one answer; an
answer with more ends the check as one that could not be made (rule `unit_limit`).

**The items** are listed once for a request. Every later check of an answer to the same request
is given the same items. An item that names neither a part of the request nor a deliverable is
not from the request: it is left out and counted (`item_unreferenced_count`). What an item says
to the person is the server's: the person's own words, or else the deliverables' descriptions
from the approved plan. At most 60 items.

**The labels.** A role is a kind of claim (`source`, `absence`, `conclusion`, `context`,
`general`, and from 1.0.56 `proposal`, the answer's own recommendation, and `work`, a statement
about what the run itself did), a part that states nothing (`heading`, `connective`,
`citation`, `address`), `continuation` (the rest of the part before it, in the same block,
which the numbering divided) or `placed`. The reply's format names every part of its call, so a
reply that leaves one out does not match the format. A conclusion or a proposal rests on the
claims that hold the parts it names; a part that is no claim's is left out and counted
(`rests_on_dropped_count`).

From 1.0.132 the labels reply also has `person_only`. It lists the parts labeled absence whose
missing information only the person can supply, such as their own location, plans or
preferences, and is empty when there are none. Only a part labeled absence, or the rest of one,
is kept. A reply without the list is asked again (`reply_rule: person_only_invalid`).

A requested item met by a stated gap has a kind (`gap_of`):

- `deliverable_missing`, with the deliverables' IDs, when the item comes only from deliverables
  that are not the text answer;
- `person_only` when an absence claim that states it holds such a part;
- `information_missing` otherwise.

A requirement with a `person_only` item also has `person_only_shown`, the line the reply's note
asks the person with: the requested item and the answer's own words that say what is missing
(`SHOWN_PERSON_ONLY`).

Gather Again reads the kind
([ORCHESTRATION_GATHER_AGAIN.md](ORCHESTRATION_GATHER_AGAIN.md)).

**Who is asked what.** A proposal is not asked of the evidence (from 1.0.83): no source states
the answer's own recommendation, and none states otherwise. A `work` statement is asked with the
run's record and the results the answer step reads, which are the run's own outputs (from 1.0.83;
from 1.0.56 with the record alone). The record lists every step of the approved plan in order,
with its state, what it reads (a result by the name of its piece, another step's output, or a
result an earlier turn made) and the file a render step makes, whether or not it has run; and the
files the run delivers with the answer. From 1.0.391 a step also has its `outcome` (below). Every other claim is asked with the evidence, which does
not hold the run's record.

### What came of each step (from 1.0.391)

A step's state says only whether it ran. A proposal step ends `completed` whether its workflow waits
for approval or cannot be created, and a run step ends `completed` when the workflow was not
started. The record therefore also holds each step's typed `outcome`, written by the code that ran
the step. One builder makes the record, for chat and for a workflow task
(`functions_orchestration_run_record.py`).

| Step | Outcome fields |
| --- | --- |
| `workflow_run` | The entry the answer was given in `started_workflows`: `workflow`, `saved`, `enabled`, `schedule`, `started`, `result`, `not_started` or `not_confirmed` |
| `workflow_propose` | `status` (`ready`, `unavailable`, `not_prepared`), `reason`, `reason_text`, `missing_actions`, and the `finding` with its numbers when a limit refused it |
| `render_file` | `file_name`, `output_format`, and `row_count` for a file made of records |

Each outcome also has a `statement`: one sentence the application writes from the fields. A
contradiction can rest on it (`record_field: outcome`), and the note then shows that sentence. A
step whose producer commits no typed outcome has none, and its record is what it was before.

Two things no step of the plan stands for are in the turn's context (`turn_context`):

- `refused`: each deliverable the plan marks unavailable, with its code and reason, and the limit on
  workflows created from chat when it is reached, with how many are used of how many allowed;
- `earlier_proposals`: each workflow this conversation proposed in an earlier turn, with its card's
  state, such as `pending`, `denied` or `created_enabled`.

See [ORCHESTRATION_TYPED_OUTCOME_CHECKS_FIX.md](../fixes/ORCHESTRATION_TYPED_OUTCOME_CHECKS_FIX.md).

### What the turn delivers (from 1.0.147)

The check runs when the answer step runs, and some of what it judges belongs to a step that runs
afterwards. Each such judgment is typed when the check is made and settled once the run's steps
have run. In run 21 the note said part of the request might be missing while the next step made
the file (ARMY-08), and stated as a difference that the record showed a file's step had not run
(FAA-10). See [ORCHESTRATION_DELIVERED_CHECK_FIX.md](../fixes/ORCHESTRATION_DELIVERED_CHECK_FIX.md).

- **Files a later render step makes.** The outputs the run delivers with the answer include each
  file an enabled render step of the plan makes and has not made yet (`_planned_files`), with the
  step (`awaits`). The items call sees the file's kind and description. An item a delivered file
  provides is provided by it, and an item whose file a later step makes keeps that step.
- **Cards that wait for approval** (from 1.0.270). Each email or invite that a step the answer reads
  put on a card is listed as an `approval_item`, with its subject and that this run did not send it. It
  provides what a request to prepare that email or invite for approval asks for.
- **The run's record.** A step after the answer step is `runs_before_delivery`, and `files` lists
  the files the run delivers, with `made_by` for those a later step makes. A call that holds the
  record while such steps exist asks `awaits` of each verdict, a closed choice of their IDs. A
  `work` statement whose support rests on such a step holds, and waits for it.
- **On the requirement.** `awaits` lists what waits: the step, `item` or `claim`, the file the
  step makes, and the words a note would use.
- **Settled after the steps.** Before the reply's notes are built, `settle_answer_checks` reads
  which steps made their files (the output service's completed, available, committed outputs)
  and which completed. What a step did is recorded as `settled: made`. What it did not do
  becomes a missing item in the person's words, or a difference ("this run's record shows "the
  step that makes <file> did not complete""), and the answer is delivered with it stated. The
  settled step records are saved with the reply.

An answer held to gather again keeps its check as it was made: only a reply that carries the
answer settles it.

From 1.0.132 every claim is also asked with the turn's context, the piece `turn_context`. It
holds:

- the person's display name;
- the local date, weekday and time when the turn began (its first attempt's creation, which
  every later attempt keeps, so a later attempt resumes the check an earlier one saved), in the
  turn's time zone;
- the time zone;
- from 1.0.391, `refused` and `earlier_proposals`, described above, when there are any.

A statement about the person or about when they asked is supported or contradicted by it. The
display name is never logged. The piece is not a source the answer was written from, so an answer
written only from the person's message keeps the rule that delivers it when its check cannot
finish.

**The evidence.** All the evidence is given to one call. A call whose input does not fit the
model is divided in two and asked again, down to one piece. A single piece that does not fit is
divided by its own structure (`divide`):

- A list is divided between its items.
- An object is divided by dividing its largest member, and its other members go with both
  parts, so each part keeps what describes it; otherwise it is divided between its members.
- A text is divided at the line break nearest its middle, or else the space nearest it.

A part is named after its piece (`contract (part 1.2)`), and a verdict that names a part is a
verdict of its piece. Nothing is left out. Only a part that cannot be divided and does not fit
ends the check as one that could not be made. At most 24 evidence calls are made for one check;
a check that would need more ends as one that could not be made (`completeness_context_limit`,
rule `evidence_call_limit`).

**Pages of the public web** (from 1.0.96). A piece produced by `web_search`, `url_fetch` or
`deep_research` (`public_web_results` in the registry) is a page of the public web, named by the
capability that produced it and never by its content. A call that holds one names it in
`web_pieces`, adds `WEB_PIECES_POLICY` to its policy, and asks two more fields of every verdict:
`same_subject`, whether the page states it of the very place, organization, person, event or
thing the claim names, and `link`, the piece of the call that states that what the page is about
is what the claim names, or an empty string. A verdict of supports or contradicts on a page with
`same_subject` false and no other piece as its link is silent, and the page is kept as
`unlinked`: such a page knows nothing of the person's own material, and does not bear on the
claim. An unsupported claim's finding names its `unlinked` pages, and the answer step is told
what they are. A call with no page of the web is asked as before, with the same schema.

**Every reply is checked.** Every part must have a label, a continuation must follow the part
before it in the same block, every claim must have a verdict, and a verdict must name a piece of
its own call. A reply that fails is asked once more with the rule it broke (`problem`); a second
ends the check as `verification_unavailable`. What each call returned is saved as it arrives,
so a check that is entered again repeats no call that finished. A check that could not be made
is never a pass.

### The rules

The server decides, from the calls' answers, whether each claim holds. From 1.0.51 the step's
knowledge basis decides which kinds of claim need a supporting piece:

| Knowledge basis | Needs a supporting piece |
| --- | --- |
| `general_knowledge` | `context` only: what the answer says the person or the conversation said |
| `sources_and_general_knowledge` | `source` and `context` |
| Any other | `source`, `context` and `general` |

- A claim a piece contradicts never holds.
- A claim that the sources do not contain something holds unless a piece contains it.
- A conclusion holds when a piece states it, or when it follows from the claims it rests on and
  those hold. One that rests on nothing holds unless general knowledge needs a piece.
- A proposal holds when it follows from the claims it rests on and those hold. One that rests on
  nothing holds under every basis (from 1.0.83; before, it was unsupported under a sources-only
  basis, so every record an answer listed to request was shown as unconfirmed).
- A `work` statement needs a supporting piece of the run's record or of the results the step
  reads, under every basis.

A requested item is met when a part of the answer addresses it: a claim, or a chart or image the
answer places. Whether that claim holds is the claims' requirement. So a claim that does not
hold is one finding and never also a missing item (from 1.0.51; before, the same sentence was
counted as unsupported and its item as missing).

### What comes back

- The result has the shape every reader of a check already reads. For an answer written from
  what is available it is the application's three requirements: the requested content
  (missing when no part addresses an item), the supported claims (conflicting or unsupported,
  with the sentences) and the limits. Otherwise it is one requirement for each requested item
  and one, `claims_hold`, for the claims.
- The findings are kept beside it, by kind:
  - `missing`: the item, and what the person asked in their own words (`asked`).
  - `unsupported`: the sentence, and where it is.
  - `contradicted`: the sentence, the piece and the piece's own words.
  - `does_not_follow`: the sentence, the claims it rests on and why.
- Each unmet requirement carries `shown`, what the reply's caveat says of it: closed words
  followed by the person's own words or the answer's, never the planner's instruction.
  - "Part of what you asked for may not be covered: "When does it renew?"."
  - "Some statements could not be confirmed against the sources: "The supplier is Northwind."."
    A table cell or a value of a records output is named with its column and row, as
    `"prior-reviewer-request-signed-closure" (record_id, row 4)`. A fenced block is named as "a
    chart, diagram or code block in the answer".
- From 1.0.83 a requirement with contradicted claims also carries `differences`, one line per
  contradicted claim: what the answer says, in its place, and the words of the piece that states
  otherwise, as `The answer says "Open" (status, FE-S2); a source says "FE-S2 closed on 3
  March.".` A `work` statement names the run's record ("this run's record shows"), and a piece
  that gave no words "says otherwise". What the record shows is the server's own sentence about a
  step's state, what it reads or the file it makes, or about the files delivered (from 1.0.262). A
  contradiction that names none of these is not a difference. `shown` holds only what could not be confirmed, so a
  requirement with both kinds of finding carries both. The status stays `conflicting`.
- With Gather Again on, an item is reported as met by stating a gap when a claim that addresses
  it says what was gathered does not hold something, and that claim holds. Other claims may give
  part of the item (from 1.0.83; before, every claim addressing it had to state it as not found,
  so one figure given beside two not found was met by the answer). The requirement's reason
  quotes those statements with their places, and the planner is given it. An absence claim that
  addresses no requested item is not a stated gap, and one a piece contradicts is a difference.
  This is read from the labels, the items each claim addresses and the verdicts, never from the
  wording.
- A claim that something was not found is the finding `absence_not_checked` when every result the
  answer was to use was not asked for or failed (from 1.0.414). The server decides it from the
  record each search, read and call leaves, and the finding names those inputs. The gap it states
  is still a stated gap. See
  [SEARCH_AND_READ_COVERAGE_FIX.md](../fixes/SEARCH_AND_READ_COVERAGE_FIX.md).

### Which findings withhold an answer

From 1.0.83, by the project owner's decision of 2026-12-07, no content finding of the check made
claim by claim withholds an answer: a contradiction is not a failure. Every finding still goes
back to the answer step, within the correction allowance. When a contradiction remains, the
check ends `incomplete`, the answer is delivered in the same attempt, the step does not fail and
no further attempt starts. From 1.0.51 to 1.0.82 a claim a source contradicted withheld the
answer, and the attempt that started next checked the same answer again.

The note after a delivered answer has two parts, and neither says the answer failed:

1. The differences, under "A final check found where this answer differs from what it was
   written from:", one line each.
2. What could not be confirmed, under "A final check of this answer could not confirm all of
   it:", one line per requirement, as from 1.0.51.

Each part holds at most 8 lines of at most 400 characters. Past 8 differences, the eighth line
counts the rest ("And 3 more differences."). The delivered log counts them
(`difference_count`).

A broken format withholds an answer.

A retained final answer (a report a step other than the answer step wrote) is delivered with its
caveat under the same rule, as an answer the answer step wrote is. Before
1.0.51 any finding withheld it.

### Corrections from findings

Section 6.4. From 1.0.51 every finding goes back to the answer step, which writes the answer
again from its inputs. Before, a claim that did not hold went to an edit that was given no
evidence, which removed what it could not confirm and left empty tables, charts and sections.

| Finding | Who acts | Given |
| --- | --- | --- |
| Any finding, in chat | The answer step, writing again (`answer`) | Its inputs, the earlier answer (`previous_answer`) and the findings |
| Any finding, in a saved workflow task (from 1.0.201) | The task's own model, writing again (`answer`, stage `completeness_correct`) | The task's instruction, its output contract, its evidence, the earlier answer and the findings (`ANSWER_AGAIN_POLICY`) |
| A broken format | The correction given everything (`format`, stage `completeness_correct`) | As before: the request, all the evidence, the answer and the broken rules |

Until 1.0.201 a finding of the check made on the whole answer went to the same correction as a
broken format (`rewrite`). Saved records still count it.

- The answer step reads its inputs for what the findings name: when it gathers, the missing
  items' words and the findings' sentences are the focus of every gathering call. Its reply is
  given the length of the answer it rewrites.
- An answer that carries a native audit table, and a document transformation, are written again
  in one call from their whole inputs.
- **The reply is an object.** A correction of a text answer, and a writing again of one, reply
  with `{"candidate": text}` (response format `corrected_answer`), under either check, and so
  does the correction of a saved workflow task's text result. Before, a plain reply had no edge
  the server could read, and an edit that copied its input's shape back was saved and shown as
  the answer. A reply that is not that object is asked for once more with the rule it broke
  (`ask_for_candidate`); a second ends the correction (`completeness_correction_invalid`, rule
  `candidate_object_required`).
- **A correction may not empty a structure.** The server compares the corrected answer with the
  answer it corrected (`emptied_structures`): a fenced block, a table column, the section under
  a heading, a list item that holds only a citation or a marker, rows of a table that lost its
  header or separator, and in a JSON answer a value. A structure counts when the corrected
  answer has more of it without content; one removed with what it held does not. What a
  correction emptied goes back to its author once in a check, as `emptied` findings with the
  structure, its name, the count and the rule. A correction that empties again is set aside,
  the answer it corrected is kept with its findings, and the check ends `incomplete` with
  `completeness_correction_emptied`.
- The limits: the correction allowance (`chat_orchestration_completeness_max_corrections`, 2
  unless saved otherwise); a correction that changes nothing ends the corrections
  (`completeness_no_progress`); and a finding the last correction was given that comes back
  unchanged ends them (`completeness_correction_repeated`). Two findings are the same when
  their kind, their words and their place are the same.
- A retained final answer is checked and never corrected.

### Verdicts carried across a correction

- A claim whose wording, kind and place did not change keeps its verdicts. For a conclusion, the
  claims it rests on must not have changed either. A wording the earlier check held twice is
  asked again.
- From 1.0.321 (`CLAIM_CHECK_VERSION` 12) a verdict is kept by the pieces its call held, not by
  the whole evidence. Each evidence call records the digest of every piece it was given (what the
  piece holds, and whether it is a page of the public web), and a claim keeps the verdicts of
  every earlier call whose pieces are all unchanged. A piece the answer step now names otherwise
  is found by its digest, when exactly one piece holds it. The claim is asked only of the pieces
  of its pool none of its kept verdicts held: a piece a round of the gap loop added, or one whose
  content changed. Before, one new piece changed the digest of the whole evidence, and every claim
  was asked of every piece again. Every claim of a checked answer still has a verdict about every
  piece it is checked with.

  ```mermaid
  flowchart LR
      A[Claim, wording unchanged] --> B{Each earlier call: every piece unchanged by digest?}
      B -- yes --> C[Its verdicts kept]
      B -- no --> D[Its verdicts not kept]
      C --> E{Pieces no kept verdict held}
      D --> E
      E -- none --> F[Not asked]
      E -- a page of the public web, or a kept verdict a page stated of something else --> G[Asked of every piece]
      E -- other pieces --> H[Asked of those pieces only]
  ```

  Two cases ask a claim of every piece again, because only a call that holds both pieces can
  link them: a kept verdict that a page of the public web stated the claim of something else
  (`unlinked`), and a page of the web the claim is still to be asked of. All pieces usually go in
  one call, so that costs input, not calls.
- The items a check lists are kept for the check of another answer to the same request, with the
  same deliverables and delivered outputs (by digest; from 1.0.321). A round of the gap loop
  revises its held answer, and its check is given the held check's items, so the gaps it set out
  to fill keep their ids.
- A proposal, which has no verdicts, keeps its judgment while it and the claims it rests on are
  unchanged (from 1.0.83).
- A check record saved under an earlier version of the check is neither resumed nor carried,
  and items listed by an earlier version are listed again from the request. That is version 5 or
  lower before 1.0.96, version 6 or lower from 1.0.129, and version 7 or lower from 1.0.132
  (`CLAIM_CHECK_VERSION` 8).

### The answer step in as many calls as its inputs need

Section 6.5; from 1.0.8 (`functions_answer_gathering.py`).

1. When the named inputs fit one call, the answer is written from them directly. That is the
   smallest case, and there is no other path.
2. When they do not, one call per group of inputs (stage `compose_gather`) returns the
   statements that bear on the request. Each statement names its input and the citation
   values it rests on. The answer is written from the statements. The inputs are grouped and
   divided exactly as the check groups and divides its evidence.
3. Statements that do not fit one call are gathered again the same way. Each round must leave
   less to write from than the one before (`result_statements_not_smaller`).
4. Every statement must name a piece of its own call, and each of its citations must be
   copied from that piece. A reply that fails is asked once more with the rule it broke; a
   second ends the step (`result_statements_invalid`).
5. The check asks the original inputs, never the statements. A statement gathered wrongly
   comes back as a finding.
6. Each call reserves the reply length it needs: the binding's own and, for a call whose reply
   copies a text (a correction, a writing again), the length of that text too, within the
   model's output limit.

Nothing is cut off and nothing is dropped without being reported. `result_input_too_large`
remains only for a single input that cannot be divided and does not fit one call.
`result_gather_call_limit` ends a writing that would need more than 24 gathering calls, the
ceiling of the check's evidence calls. The step fails as `result_invalid` marked
`repeats_on_retry`: the same inputs need as many calls again, so the server does not start
that attempt again by itself.

With the setting on, inputs of more than 8 MiB in total are no longer refused as
`result_requires_streaming`. They are gathered, or, where gathering is not used, refused as
`result_input_too_large` when they do not fit one call.

### Image tokens

Item 51; from 1.0.8, under the setting. The check made claim by claim, and its corrections, read
each image token where its author wrote it, as chart tokens are read since 0.261.509, and are
told that the server places each image at its token when the answer is delivered. The format
validation still reads the images placed. From 1.0.51 a token is a part of its own, labeled
`placed`, and it addresses what it shows. With the setting off, the check reads the images
placed and is told so, as before.

### Decisions taken

Section 6.7 of the proposal lists seven open decisions. This build takes these:

1. Who lists the claims: the server numbers the parts, and a call of the check labels them
   (1.0.51). The answer step does not label its own.
2. Every part of the answer is checked: the server's numbering puts every letter and digit in a
   part, and the labels' format names every part (1.0.51; from 1.0.8 to 1.0.38 the server
   confirmed by position that a listing's copies accounted for the answer).
3. A single piece of evidence that does not fit one call is divided by its own structure.
   Only a part that cannot be divided and does not fit ends the check as one that could not
   be made (1.0.8).
4. A check saved before the setting changed finishes under the policy it was saved with. A
   saved policy that differs from the current one only in the claim check is kept, so
   turning the setting on or off does not restart a check part way through. Any other
   difference is a check of something else, as before (1.0.8).
5. Saved workflows keep the existing check: the setting applies to chat orchestration only. A
   saved workflow task's text correction replies as an object, as a chat's does (1.0.51).
6. A check asks the evidence in at most 24 calls, and a writing of the answer gathers in at
   most 24 calls. A check that reaches its ceiling is one that could not be made. A writing
   that reaches it ends the step (`result_gather_call_limit`). Neither is divided further.
7. Gathered statements are not retained as a result and not reused by a next attempt: each
   writing gathers afresh, for its own focus.

### Measures and logging

Section 6.6. Counts, codes, kinds and positions only: never a request's, a claim's, a finding's
or a source's words, and no identifier of a person.

**`Answer check measured.`** One record for each checked answer (stage `task_completeness`),
whichever way it was checked, and for a retained final answer (`retained_final_answer`). It is
a harness detail record: it reaches telemetry only while
`enable_orchestration_harness_telemetry` is on, which is off by default.

| Fields | What they count |
| --- | --- |
| `checked_by_claims`, `check_status`, `reason_code` | Which check was made, and how it ended |
| `check_count`, `semantic_check_count`, `correction_count` | Checks made, those of them judged by a model, and corrections |
| `whole_answer_call_count`, `items_call_count`, `labels_call_count`, `evidence_call_count`, `conclusion_call_count`, `check_call_count` | Model calls of the checks, by stage, and their sum (from 1.0.51 the items and labels calls replace `listing_call_count`) |
| `correction_call_count` | Model calls of the correction given everything |
| `format_correction_count`, `rewrite_correction_count`, `answer_correction_count` | Corrections by who made them (from 1.0.51 `edit_correction_count` and `edit_call_count` are gone) |
| `requirement_<status>_count` | The last check's requirements by status |
| `repeated_finding_count` | Findings that came back unchanged, when that ended the corrections |
| `emptied_structure_count`, `emptied_returned` | Structures a correction left without content, and whether they went back to its author (1.0.51) |
| `<kind>_finding_count` | Claim by claim: the last check's findings by kind |
| `unit_count`, `item_count`, `claim_count`, `<kind>_claim_count`, `part_count`, `placed_count`, `continuation_count`, `label_call_count`, `carried_claim_count`, `asked_claim_count`, `rests_on_dropped_count`, `item_unreferenced_count`, `divided_piece_count` | Claim by claim: the last check's parts, labels and what it asked (1.0.51) |
| `marker_count`, `person_only_claim_count` | Claim by claim: the server's citation markers left out of the parts, and absence claims that name what only the person can supply (1.0.132) |
| `answer_write_count`, `gather_round_count`, `gather_call_count`, `gather_asked_again_count`, `divided_input_count`, `gathered_statement_count`, `candidate_reply_asked_again_count` | Writing the answer: writings (the first and each writing again), gathering rounds and calls, replies asked again, inputs divided, the statements of the last round, and replies that were not `{"candidate": text}` |
| `<stage>_call_ms`, `check_call_ms`, `answer_write_ms`, `gather_call_ms` | From 1.0.321: the milliseconds the calls of each stage took, waits for the model service included, the checks' sum, and the answer step's writes and gathering calls |
| `partly_carried_claim_count`, `carried_verdict_set_count`, `reused_item_count`, `continued_held_answer` | From 1.0.321: claims asked only of the pieces their kept verdicts did not hold, the kept verdict sets, the items kept from an earlier check, and whether the check went on from a held answer's check |

From 1.0.321 every answer-check report also has `timing`, the calls and milliseconds by stage
(`write`, `gather`, `items`, `labels`, `evidence`, `conclusion`, `correction`), which the step's
record keeps and the turn's ledger route returns with `answer_check`. It is not a log record, so
it is there with the detailed log off.

Added to records that are always sent:

- **`Answer check did not pass.`** (item 25): `checked_by_claims` and the findings by kind.
- **`Answer delivered with unmet requirements stated.`**: from 1.0.51 also for a retained final
  answer (`retained_final_answer`); from 1.0.83 with `difference_count`, the differences its note
  states.
- **`Task completeness verification unavailable.`** and **`Retained final-answer verification
  unavailable.`**: `validation_rule` names why a check made claim by claim could not be made
  (`input_too_large`, `evidence_call_limit`, `unit_limit`, or the rule a reply broke, such as
  `labels_incomplete`), and a correction that failed names who made it (`correction_actor`)
  and, for a reply that was not the object it is asked for, `error_code`
  `candidate_object_required`.
- **`Content preparation could not complete.`** (item 14): for a calculation a compose step
  cannot answer from, `validation_rule` names the rule, with `calculation_input`,
  `producer_step_id_hash`, `calculation_attempt_index`, `calculation_input_count` and
  `outputs_not_produced`. The gathering counts are added when the answer step had gathered or
  written.
- **`[DOCUMENT_ANALYSIS] Final findings validated`** (item 26): `source_count`,
  `read_source_count`, `refused_finding_count` and `refused_rule_<code>_count`.

Telemetry carries no content, so whether a finding was right is read from the report in the
conversation.

### Configuration

None. From 1.0.201 the check has no setting: **Check Answers Claim By Claim**
(`enable_chat_orchestration_claim_check`) was removed, and a saved value is dropped when the
settings load (`RETIRED_SETTING_KEYS`). Saved workflow tasks follow **Check Workflow Answers**
(`enable_workflow_completeness_check`) and its correction allowance, as before. From 1.0.273 a
workflow task's answer is delivered by the rules of a chat turn's last attempt, with the same notes
(`functions_answer_delivery.py`, which both use), and its check
is given the run's clock and record ([WORKFLOW_ANSWERS_DELIVERED_FIX.md](../fixes/WORKFLOW_ANSWERS_DELIVERED_FIX.md)).

A check a run saved before 1.0.201 under the check made on the whole answer is not gone on
from: a finished one stands as saved, and one still under way starts again from its original
answer, claim by claim.

### Files

- `application/single_app/functions_claim_check.py` (1.0.4; rebuilt in 1.0.51)
- `application/single_app/functions_orchestration_run_record.py` (new in 1.0.391)
- `application/single_app/functions_answer_gathering.py` (new in 1.0.8)
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_result_runtime.py` (item 14)
- `application/single_app/functions_document_analysis.py` (item 26)
- `application/single_app/functions_appinsights.py`
- `application/single_app/functions_settings.py`
- `application/single_app/admin_settings_fields.py`
- `application/single_app/route_frontend_admin_settings.py` (1.0.4)
- `application/single_app/templates/admin/_panes/chat-orchestration.html`

## Usage

The setting is on by default. Every checked answer of a chat orchestration run is checked
claim by claim, written again by the answer step from its findings, and written from its inputs
in as many calls as they need. The reply and the run's check report read as before; a caveat
names the person's own words or the answer's. Turn the setting off to go back to the check,
the correction and the answer step that existed before.

## Testing and validation

- `functional_tests/test_orchestration_claim_check.py` (14 tests): the numbering (Markdown,
  text the server wrote, JSON, the request), the four calls, each rule by kind and knowledge
  basis, items from the request and the plan and never the instruction, evidence divided into
  calls, a check entered again, every kind of reply the check cannot use, an item only stated as
  absent, emptied structures, every finding to the answer step, that no finding of the check
  made claim by claim withholds an answer while the whole-answer check still does, an emptied
  structure returned once and then set aside, the reply object, and the setting. From 1.0.321 a
  check of another answer to the same request is given the items an earlier check listed.
- `functional_tests/test_orchestration_gap_round_speed.py` (12 tests, 1.0.321): verdicts kept by
  the pieces their call held (a piece added, changed or renamed, and the web cases), the check of
  a held answer's revision, the calls and milliseconds by stage, and the saved rounds of run 25.
- `functional_tests/test_orchestration_typed_outcome_checks.py` (13 tests, 1.0.391): the saved
  statements of WF-01, WF-06, WF-07 and WF-05 t1 before and after; the workflow limit; refusals and
  card decisions; a file's rows; and a passing table turn whose record does not change.
- `functional_tests/test_orchestration_delivered_check.py` (14 tests, 1.0.147): ARMY-08 t3 and
  FAA-10 t2 from their saved plans, checks and outputs, before and after; a render step that does
  not make its file, four ways; the typed fields; and two full turns, one whose render step makes
  the file and one whose render step fails.
- `functional_tests/test_orchestration_contradictions_delivered.py` (10 tests, 1.0.83): a full
  turn whose only finding is a contradiction, delivered in the same attempt with the difference
  stated after one correction round; a full turn whose statement about the file a later step
  makes is asked with the run's record and the result the answer step reads; the note's two
  parts; records cells and first-column table cells named by column and row; proposals not
  asked of the evidence, a conclusion still asked, and a proposal's judgment carried; and the
  reads and files of the run's record.
- `functional_tests/test_orchestration_stated_gaps_gather_again.py` (6 tests, 1.0.83): an item
  stated as not found in part is met by a stated gap, with the statements as its reason, and a
  coverage remark or a contradicted statement is not; which checks give their stated gaps; and
  full turns whose answer states a gap and differs from a source, held and then delivered with
  the difference, or delivered at once with the skip recorded.
- `functional_tests/test_orchestration_gather_again_new_gather.py` (1.0.96): a page of the
  public web that states a claim of something else with nothing linking it, a linked page, a page
  of the same subject, a contradiction from an unlinked page, evidence with no page of the web,
  the strict reading of the new fields, and which inputs are pages of the web, by producer.
- `functional_tests/test_orchestration_gap_kinds.py` (1.0.132):
  - the kind of each stated gap from items, deliverables and the labels' `person_only`;
  - the line the reply's note shows for a gap only the person can fill;
  - the server's citation markers left out of the parts, and kept as text without them;
  - a statement about the person supported by the turn's context;
  - the display name kept on the turn for every attempt.
- `functional_tests/test_orchestration_answer_redesign.py` (20 tests): what the answer step is
  given for each kind of finding, a missing item, a finding that comes back unchanged, a
  retained final answer, a broken format, every part numbered and labeled, a labels reply that
  leaves a part out, evidence divided by its structure, the evidence-call ceiling, carried
  verdicts, the gathering rules, an answer written from gathered statements through the compose
  step (its check asks the original inputs, and the writing again is given its finding and
  replies as an object), a contradicted answer delivered with the difference stated (withheld
  before 1.0.83) and an unsupported one delivered with its caveat, an input that cannot be
  divided, a writing that reaches its ceiling of gathering
  calls, each new log field reaching telemetry as its value, image tokens, and the setting's
  default.
- `functional_tests/test_orchestration_workflow_proposal_answer_outcome.py`: a proposal reaches
  the items call as what the card after the answer shows, never as an item.
- `functional_tests/test_task_completeness_runtime.py`: a saved workflow task's text correction
  replies as `{"candidate": text}`, a plain reply is asked for once more, and a second ends the
  correction with the result kept; a retained final report with a missing requirement is
  delivered with its caveat.
- `functional_tests/test_task_completeness_presentation_findings.py`,
  `functional_tests/test_orchestration_prepared_file_content_check.py`,
  `functional_tests/test_orchestration_unfound_source_handling.py`,
  `functional_tests/test_orchestration_attachment_native_evidence.py`,
  `functional_tests/test_orchestration_server_continuation.py` and
  `functional_tests/test_orchestration_turn_ledger_recording.py`: corrections reply as
  `{"candidate": text}`.

Limitations:

- Not measured through the application yet: the next test run measures it.
- It costs more model calls for each checked answer than one whole-answer call did: an items call
  per request, one labels call per 80 parts, at least one evidence call and, for an answer with
  conclusions, a conclusions call; and a writing again for each correction. Each writing of an
  answer whose inputs do not fit one call adds its gathering calls.
- A correction of a broken format is still given all the evidence in one call, so it can fail
  on size.
- The review text the existing check adds for a native audit answer is not sent to the claim
  calls.
- A retained final answer is never corrected.
- Inputs that need more than 24 gathering calls are found out only by making the 24 calls.
- A conclusion the answer draws about its own content, such as a priority it assigns, is still
  judged for following from what it rests on, and can be found not to follow.
- A structured output whose schema marks no content field is content throughout, so its values
  have a path but no column or row.
