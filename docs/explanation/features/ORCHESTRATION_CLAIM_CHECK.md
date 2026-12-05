# Orchestration: The Answer Check, Claim by Claim

Version: 1.0.8
Implemented in: 1.0.4 (the check); 1.0.8 (corrections from findings, every part of the answer
accounted for, the answer step in as many calls as its inputs need, on by default)

## Overview

The check of an answer is made claim by claim, its findings decide who corrects the answer,
and the answer step writes from its inputs in as many calls as they need. This is section 6
of the orchestration loop proposal
([ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md), sections
6.3 to 6.5). Every change of behaviour is behind one setting, **Check Answers Claim By Claim**
(`enable_chat_orchestration_claim_check`), which is on by default from 1.0.8. The logging is
added whichever way an answer is checked.

With the setting off, the check that existed before is used. It sends the request, the
contract, every piece of evidence and the whole answer in one model call, and returns one
verdict for "every claim is supported". That call is the first to fail when the evidence is
large. One verdict for all claims gives a correction nothing to act on, and the correction
rewrites the whole answer from all the evidence. The answer step needs all its inputs in one
call.

1.0.4 built the check (6.3), off by default. 1.0.8 builds the rest of section 6:

- Corrections from findings (6.4). A claim that does not hold goes to an edit of the answer,
  which is given no evidence. A requested item no claim addresses sends the answer step back
  to its inputs for it.
- Verdicts carried across an edit. A claim whose wording did not change keeps its verdicts
  while the evidence is the same.
- Every part of the answer is accounted for (6.7, decision 2).
- The answer step in as many calls as its inputs need (6.5).
- Image tokens are read where their author wrote them (item 51).
- The measures of 6.6, and the logging for items 14, 25 and 26.

Dependencies: the answer check (`enable_chat_orchestration_completeness_check`).

## Technical specifications

### The check

| Call | What it is sent | What it returns |
| --- | --- | --- |
| List (`completeness_claims`) | The request, the contract without the answer step's own policy, and the answer. No evidence | The items the request asks for. Every claim of the answer: its exact wording, its kind, the items it addresses and, for a conclusion, the claims it rests on. From 1.0.8, every other part of the answer, which states nothing true or false: a heading, a connective, a citation or an address to the reader |
| Ask the evidence (`completeness_claim_evidence`) | The claims to ask about and some pieces of evidence | For each claim: supports, contradicts or silent, the piece, and for a contradiction the piece's own words |
| Conclusions (`completeness_claim_conclusions`) | Each conclusion and the claims it rests on. No evidence | Whether it follows, and why not |

- All the evidence is given to one call. A call whose input does not fit the model is divided
  in two and asked again, down to one piece. One call is the smallest case of the same
  procedure.
- From 1.0.8 a single piece that does not fit is divided by its own structure (`divide`). A
  list is divided between its items. An object is divided by dividing its largest member, and
  its other members go with both parts, so each part keeps what describes it; otherwise it is
  divided between its members. A text is divided at the line break nearest its middle, or else
  the space nearest it. A part is named after its piece (`contract (part 1.2)`), and a verdict
  that names a part is a verdict of its piece. Nothing is left out: the parts together hold
  all of the piece. Only a part that cannot be divided (a number, a true or false, a text
  with no line break or space) and does not fit ends the check as one that could not be made.
- At most 24 evidence calls are made for one check. A check that would need more ends as one
  that could not be made (`completeness_context_limit`, rule `evidence_call_limit`). It is not
  divided further: smaller groups would only need more calls.
- Every reply is checked. A claim's wording must be found in the answer exactly, every claim
  must have a verdict, and a verdict must name a piece of its own call. A reply that fails
  ends the check, or is asked once more as the existing check does.
- What each call returned is saved as it arrives. A check that is entered again does not
  repeat a call that finished, and a group refused for its size is divided without being
  asked again.
- A check that could not be made ends as `verification_unavailable`, as any such check does.
  It is never a pass.

### The rules

The server decides, from the calls' answers, whether each claim holds.

| Kind of claim | Holds when |
| --- | --- |
| Taken from a source | Some call supports it and no call contradicts it |
| The sources do not contain something | No call finds it |
| Concluded from other claims | It follows, and the claims it rests on hold |
| From the person's message, memory or the conversation | The piece that holds it supports it |
| General knowledge | The contract allows it, or a piece supports it |

A requested item is met when a claim that holds addresses it.

### Every part of the answer is accounted for

Section 6.7, decision 2; from 1.0.8. The listing returns the parts of the answer that state
nothing, and the server confirms by position that the claims and the parts account for every
word and number of the answer. A run of the answer is accounted for when it lies within the
text of a claim or a part, wherever that text occurs in the answer. Nothing else is read.

- The answer's own structure needs nothing: a placement token (`[[chart:...]]`,
  `[[image:...]]`), a Markdown image whose address begins `asset:`, a Markdown list number at
  the start of a line, a Markdown fence line, and every character that is not a letter or a
  digit. These are the fixed grammars of Markdown and of the server's tokens.
- An answer that is the JSON of its declared outputs (records or structured values) has its
  keys, punctuation, escapes and nulls as structure. Its values (the words of a string, a
  number, true or false) are what it states, and each needs a claim or a part.
- A claim that holds nothing but structure states nothing and is left out, counted. A part
  whose text is not in the answer accounts for nothing, counted.
- What is left unaccounted for is quoted back to the listing once, with the rule
  `parts_not_accounted_for`, and the answer is listed again. What is still left after that is
  reported as `unaccounted`: it was not checked. The answer's claims are then `uncertain`: the
  `supported_claims` requirement for an answer written from what is available, otherwise a
  requirement `answer_accounted_for`. An answer is delivered with an uncertain requirement and
  its note, and is never withheld or edited for it: no one edits a sentence because the check
  did not read it.
- Bounds: the listing is asked at most twice for one answer. A listing holds at most 60
  items, 200 claims and 400 parts. At most 40 unaccounted parts are quoted back and in
  findings; all are counted.

### What comes back

- The result has the shape every reader of a check already reads. For an answer written
  from what is available it is the application's three requirements, decided from the
  claims: the requested content (missing when an item is addressed by no claim that holds),
  the supported claims (unsupported or conflicting with the sentences, or uncertain when a
  part was not checked), and the limits. Otherwise it is one requirement for each requested
  item, one for the claims that answer nothing asked for and do not hold, and one for the
  parts not checked.
- The findings are kept beside it, by kind: `unsupported`, `contradicted` (with the piece and
  the source's own wording), `does_not_follow` (with why, and the claims the conclusion rests
  on), `missing` (the requested item) and `unaccounted` (the part).
- With Gather Again on, an item that every claim addressing it only states as not found is
  reported as met by stating a gap.

### Corrections from findings

Section 6.4; from 1.0.8. The kind of finding decides who acts and what they are given.

| Finding | Who acts | Given |
| --- | --- | --- |
| A claim no evidence supports | An edit of the answer (`completeness_edit`) | The request, the contract, the answer and the finding: remove the sentence or say it cannot be established |
| A claim a source contradicts | An edit | The same, with the source's wording |
| A conclusion that does not follow | An edit | The same, with the claims it rests on and why it does not follow |
| A requested item no claim addresses | The answer step, writing again | Its inputs, the earlier answer and the items no claim addressed |
| A part nothing accounts for | No one | Reported with the answer |
| A broken format | The correction that existed before (`completeness_correct`) | As before: the request, all the evidence, the answer and the broken rules |

- An edit is never given evidence, so it has nothing to add a fact from. Whatever it adds is
  a new claim, which the next check asks about.
- Edit findings go first. When a check finds both kinds, the edit acts, and the answer it
  leaves is the one the answer step is given next.
- The answer step writing again reads its inputs for the missing items: when it gathers,
  those items are the focus of every gathering call. Its reply is given the length of the
  answer it rewrites.
- Where the answer step cannot write again from gathered inputs (an answer that carries a
  native audit table, and a document transformation), a missing item is reported and not
  acted on.
- The limits: the correction allowance (`chat_orchestration_completeness_max_corrections`,
  2 unless saved otherwise); a correction that changes nothing ends the corrections
  (`completeness_no_progress`); and a finding the last correction was given that comes back
  unchanged ends them (`completeness_correction_repeated`). Two findings are the same when
  their kind and the words they are about are the same.
- A retained final answer is checked and never corrected. It reports its findings and is not
  edited.

### Verdicts carried across an edit

- What the request asks for is listed once per request. Every later check of an answer to the
  same request is given the same items, and its listing returns only claims and parts.
- A claim whose wording and kind did not change keeps its verdicts while the evidence is the
  same by digest; for a conclusion, the claims it rests on must not have changed either. Only
  new or reworded claims are asked again. A wording the earlier listing held twice is asked
  again.
- A check record saved under the 1.0.4 version of the check is not used: that check starts
  from its listing.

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
6. Each call reserves the reply length it needs: the binding's own and, for a call whose
   reply copies a text (the listing, an edit, a writing again), the length of that text too,
   within the model's output limit.

Nothing is cut off and nothing is dropped without being reported. `result_input_too_large`
remains only for a single input that cannot be divided and does not fit one call.
`result_gather_call_limit` ends a writing that would need more than 24 gathering calls, the
ceiling of the check's evidence calls. The step fails as `result_invalid` marked
`repeats_on_retry`: the same inputs need as many calls again, so the server does not start
that attempt again by itself.

With the setting on, inputs of more than 8 MiB in total are no longer refused as
`result_requires_streaming`. They are gathered, or, where gathering is not used, refused as
`result_input_too_large` when they do not fit one call. An answer that carries a native audit
table and a document transformation are written in one call, as before.

### Image tokens

Item 51; from 1.0.8, under the setting. The check read the answer after the server had
replaced each image token with its image, and was told that the answer held no image token, so
a correction could not put a token back. The check made claim by claim, and its corrections,
now read each image token where its author wrote it, as chart tokens are read since
0.261.509, and are told that the server places each image at its token when the answer is
delivered. The format validation still reads the images placed. A token is structure and
needs no claim. With the setting off, the check reads the images placed and is told so, as
before.

### Decisions taken

Section 6.7 of the proposal lists seven open decisions. This build takes these:

1. Who lists the claims: the check, in its own call. The answer step does not list its own
   (1.0.4).
2. Every part of the answer is accounted for by position, as described above (1.0.8). For
   records and JSON the keys, punctuation and nulls are structure, and each value needs a
   claim or a part.
3. A single piece of evidence that does not fit one call is divided by its own structure.
   Only a part that cannot be divided and does not fit ends the check as one that could not
   be made (1.0.8; in 1.0.4 any single piece that did not fit ended it).
4. A check saved before the setting changed finishes under the policy it was saved with. A
   saved policy that differs from the current one only in the claim check is kept, so
   turning the setting on or off does not restart a check part way through. Any other
   difference is a check of something else, as before (1.0.8).
5. Saved workflows keep the existing check: the setting applies to chat orchestration only.
6. A check asks the evidence in at most 24 calls, and a writing of the answer gathers in at
   most 24 calls. A check that reaches its ceiling is one that could not be made. A writing
   that reaches it ends the step (`result_gather_call_limit`). Neither is divided further.
7. Gathered statements are not retained as a result and not reused by a next attempt: each
   writing gathers afresh, for its own focus. Document analysis already works through its
   sources in windows (stage `window_analysis`), but that machinery is bound to indexed
   documents, their page windows, work units and checkpoints, and validates findings against
   document evidence. The named inputs of an answer are results of any kind, so it is not
   used for gathering.

### Measures and logging

Section 6.6; from 1.0.8. Counts, codes, kinds and positions only: never a request's, a
claim's, a finding's or a source's words, and no identifier of a person.

**`Answer check measured.`** One record for each checked answer (stage `task_completeness`),
whichever way it was checked, and for a retained final answer (`retained_final_answer`). It is
a harness detail record: it reaches telemetry only while
`enable_orchestration_harness_telemetry` is on, which is off by default.

| Fields | What they count |
| --- | --- |
| `checked_by_claims`, `check_status`, `reason_code` | Which check was made, and how it ended |
| `check_count`, `semantic_check_count`, `correction_count` | Checks made, those of them judged by a model, and corrections |
| `whole_answer_call_count`, `listing_call_count`, `evidence_call_count`, `conclusion_call_count`, `check_call_count` | Model calls of the checks, by stage, and their sum |
| `correction_call_count`, `edit_call_count` | Model calls of the corrections: the correction given everything, and the edit |
| `format_correction_count`, `rewrite_correction_count`, `edit_correction_count`, `answer_correction_count` | Corrections by who made them. `rewrite` is a content correction under the check made on the whole answer |
| `requirement_<status>_count` | The last check's requirements by status |
| `repeated_finding_count` | Findings that came back unchanged, when that ended the corrections |
| `<kind>_finding_count` | Claim by claim: the last check's findings by kind |
| `item_count`, `claim_count`, `<kind>_claim_count`, `carried_claim_count`, `asked_claim_count`, `part_count`, `part_not_found_count`, `structure_claim_count`, `unaccounted_part_count`, `divided_piece_count` | Claim by claim: the last listing, and what its check asked |
| `answer_write_count`, `gather_round_count`, `gather_call_count`, `gather_asked_again_count`, `divided_input_count`, `gathered_statement_count` | Writing the answer: writings (the first and each writing again), gathering rounds and calls, replies asked again, inputs divided, and the statements of the last round |

Added to records that are always sent:

- **`Answer check did not pass.`** (item 25): `checked_by_claims` and the findings by kind.
- **`Task completeness verification unavailable.`** and **`Retained final-answer verification
  unavailable.`**: `validation_rule` names why a check made claim by claim could not be made
  (`input_too_large`, `evidence_call_limit`, or the rule a reply broke), and a correction that
  failed names who made it (`correction_actor`).
- **`Content preparation could not complete.`** (item 14): for a calculation a compose step
  cannot answer from, `validation_rule` names the rule (for example
  `calculation_outputs_missing`, `calculation_input_partial`, `calculation_sources_differ`,
  `calculation_not_single`), with `calculation_input` (records, lineage or coverage),
  `producer_step_id_hash` (SHA-256 of the calculation's step), `calculation_attempt_index`,
  `calculation_input_count` and `outputs_not_produced`. The gathering counts are added when
  the answer step had gathered or written.
- **`[DOCUMENT_ANALYSIS] Final findings validated`** (item 26): `source_count`,
  `read_source_count`, `refused_finding_count` and `refused_rule_<code>_count`, the findings
  the validator refused by the rule that refused them. A stated gap and an adjudicated issue
  are not refusals.

The measures of 6.6 are read from these records:

- `completeness_unavailable`, `completeness_incomplete` and `result_input_too_large`: the
  `failure_code` of `Answer check did not pass.` and `Content preparation could not
  complete.`.
- Calls per check: `check_call_count` against `check_count`.
- Findings by kind: `<kind>_finding_count`.
- Corrections per answer: `correction_count`, and by who made them.

Telemetry carries no content, so whether a finding was right is read from the report in the
conversation.

### Configuration

Admin Settings, Chat Orchestration: **Check Answers Claim By Claim**
(`enable_chat_orchestration_claim_check`), on by default from 1.0.8 by the project owner's
decision. A deployment that saved the Chat Orchestration settings while the setting was off
(1.0.4 to 1.0.7) keeps it off until an administrator turns it on.

### Files

- `application/single_app/functions_claim_check.py` (1.0.4)
- `application/single_app/functions_answer_gathering.py` (new in 1.0.8)
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_composition.py` (also item 51)
- `application/single_app/functions_orchestration_result_runtime.py` (item 14)
- `application/single_app/functions_document_analysis.py` (item 26)
- `application/single_app/functions_appinsights.py` (`correction_actor` and
  `calculation_input` reach telemetry as values)
- `application/single_app/functions_settings.py`
- `application/single_app/admin_settings_fields.py`
- `application/single_app/route_frontend_admin_settings.py` (1.0.4)
- `application/single_app/templates/admin/_panes/chat-orchestration.html`

## Usage

The setting is on by default. Every checked answer of a chat orchestration run is checked
claim by claim, corrected from its findings and written from its inputs in as many calls as
they need. The reply and the run's check report read as before; the reasons name the
sentences. Turn the setting off to go back to the check, the correction and the answer step
that existed before.

## Testing and validation

- `functional_tests/test_orchestration_claim_check.py` (7 tests): the three calls, each rule,
  evidence that needs several calls, a check entered again, replies the check cannot use, an
  item only stated as absent, and the whole check through the answer check with the setting on
  and off.
- `functional_tests/test_orchestration_answer_redesign.py` (19 tests): each correction route
  and what it is given, a finding that comes back unchanged, a retained final answer, a
  broken format, every part accounted for (Markdown, tokens and JSON values), evidence divided
  by its structure, the evidence-call ceiling, carried verdicts, the gathering rules, an answer
  written from gathered statements through the compose step (its check asks the original
  inputs, and the writing again is given the missing item), an input that cannot be divided,
  a writing that reaches its ceiling of gathering calls, each new log field reaching telemetry
  as its value, image tokens, and the setting's default.
- `functional_tests/test_document_analysis_evidence_matching.py`: the analysis summary record
  with its new counts.

Limitations:

- Not measured. No answer has been checked, corrected or written this way through the
  application. It was turned on by default before a test run measured it.
- It costs more model calls for each checked answer: a listing, at least one evidence call
  and, for an answer with conclusions, a conclusions call where there was one call; a second
  listing when it left a part unaccounted for; and an edit or a writing again for each
  correction. Each writing of an answer whose inputs do not fit one call adds its gathering
  calls.
- How often the listing leaves a part unaccounted for twice, which delivers the answer with
  "Some statements could not be confirmed against the sources.", is not known.
- A correction of a broken format is still given all the evidence in one call, so it can fail
  on size.
- An answer that carries a native audit table, and a document transformation, are written in
  one call, and a missing item in them is reported, not acted on. The review text the
  existing check adds for a native audit answer is not sent to the claim calls.
- A retained final answer is never corrected.
- Inputs that need more than 24 gathering calls are found out only by making the 24 calls.
  Before 1.0.8, inputs over 8 MiB in total were refused before any call.
