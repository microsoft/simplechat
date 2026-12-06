# Orchestration Claim Check Redesign Fix

Version: 1.0.49
Fixed in: 1.0.49

## Issue

In test run 16, on 1.0.28, the check that reads an answer claim by claim
(`enable_chat_orchestration_claim_check`, on by default) passed 29 of its 448 checks. It ended
137 of the run's 159 failed runs, as `completeness_incomplete` or `completeness_unavailable`.
The answers it did let through had three more problems:

- **Raw JSON answers.** Three answers were saved and shown as `{"candidate": "..."}`: the reply
  of a correction, in the shape of its input.
- **Empty content.** Delivered answers had an empty chart fence, table columns with no values,
  explanations reduced to bare citations, and headings with nothing under them.
- **Wrong caveats.** The caveat after an answer ("A final check of this answer could not confirm
  all of it:") listed the planner's own instruction lines, such as "Create a self-contained
  Markdown answer.", as things the person had asked for. Other caveats named content that was
  there.

The repeated checks also made the run about 1.5 times as long per turn as run 15.

## Root cause

Six structural causes, each confirmed on saved steps:

1. **Claims were copied word for word.** One listing call copied every claim of the answer and
   had to account for every word of it. A copy that differed by a character was an invalid
   reference (`answer_quote_not_in_candidate`, 197 of the run's 216 unavailable checks), and a
   word left out was a part nothing checked.
2. **Items came from the planner's instruction to the step, not from the person's request.**
   The instruction's lines were checked as requests, found missing, and shown in the caveat.
3. **One claim was counted twice.** An item counted as addressed only by claims that held, so an
   unsupported claim was one finding as a claim and a second as its item, missing. The missing
   item sent the answer step back for content that was already there.
4. **A claim's kind decided whether it needed a source, not the step's knowledge basis.** A
   general-knowledge answer that was given its values had them judged unsupported.
5. **The edit had no evidence.** It was told to remove or hedge what was not supported, so it
   deleted values and left the structure behind. The same finding came back, and the check ended
   as `completeness_correction_repeated` (174 checks).
6. **A correction's reply had no edge the server could read.** For a single text output the
   reply was used as it came, so a reply that copied its input's shape back was saved as the
   answer.

## What changed

### 1. The server numbers the answer's parts

`number_answer` divides the answer by the grammar of Markdown: a fenced block whole, each table
cell with its column and row, each heading, each sentence of a paragraph line or a list item,
and each chart or image token. A JSON answer is divided at its values, with their paths. The
server's citation markers and text the server wrote into the answer hold no part. The answer is
sent with each part marked `⟦u1⟧`, and the labels call names parts by id. Its response format
names every part of the call, so nothing is copied and nothing can be left unchecked. The
listing call (`completeness_claims`) is replaced by an items call and labels calls.

### 2. Requirements come from the person's request

The items call (`completeness_claim_items`) reads the person's own request, divided and marked
the same way (`⟦r1⟧`), and what the approved plan has this answer provide
(`_claim_scope` in `functions_orchestration_composition.py`):

- `this_step_delivers`: the deliverables this step delivers, renders or places as images.
- `other_steps_deliver`: what the plan's other steps provide, and a workflow proposal, which the
  card after the answer shows.
- `not_available`: what the person asked for that cannot be provided here, which the delivery
  note already states.

Each item must name parts of the request or deliverables; one that names neither is left out and
counted. What an item says to the person is their own words or the plan's description of the
deliverable. The step's instruction is not read. Items listed by an earlier version of the check
are listed again.

### 3. Each finding counts once

A requested item is missing only when no part of the answer addresses it: a claim, whether or
not it holds, or a chart or image the answer places. A claim that does not hold is its own
finding.

### 4. The knowledge basis decides what needs a source

| Knowledge basis | Needs a supporting piece |
| --- | --- |
| `general_knowledge` | What the answer says the person or the conversation said |
| `sources_and_general_knowledge` | Statements taken from sources, and the above |
| Any other | Statements from sources, the above, and general knowledge |

A contradicted claim never holds under any basis.

### 5. Corrections get the evidence and cannot empty content

- Every finding goes back to the answer step, which writes the answer again from its inputs, as
  a missing item already did. It is given the earlier answer and the findings in the answer's
  own words: the sentence, where it is, and for a contradiction the source's words and its
  piece. The edit (`completeness_edit`) is removed.
- When the answer step gathers from inputs that do not fit one call, the findings' sentences
  and missing items are the focus of its gathering calls.
- A correction that leaves a structure without content (a fenced block, a table column, the
  section under a heading, a list item, rows of a table that lost its header, a JSON value) is
  found by comparing the corrected answer with the one it corrected (`emptied_structures`). What
  it emptied goes back to its author once in a check as `emptied` findings. A correction that
  empties again is set aside, and the answer it corrected is kept with its findings
  (`completeness_correction_emptied`).

### 6. Only a contradiction withholds an answer

The project owner's decision. Under the check made claim by claim, an answer whose check left
missing items, unsupported claims or uncertain requirements is delivered with the caveat;
only a claim a source contradicts withholds it (`CLAIM_CHECK_DELIVERABLE_STATUSES`). The check
made on the whole answer keeps its rule: missing and uncertain requirements are delivered with
the caveat, and an unsupported or conflicting one withholds the answer.

A retained final answer (a report a step other than the answer step wrote, which is never
corrected) is now delivered with its caveat under the rule of the check that was made, as an
answer the answer step wrote is. Before, any finding withheld it.

### 7. A correction replies as an object

A correction of a text answer (`completeness_correct`) and a writing again of one reply with
`{"candidate": text}`, under the strict response format `corrected_answer`
(`CANDIDATE_RESPONSE_FORMAT`), and the server reads the field (`candidate_from_reply`). This
holds under either check, and for the correction of a saved workflow task's text result, which
had the same gap. A reply that is not that object is asked for once more with the rule it broke
(`ask_for_candidate`, shared by both); a second ends the correction as
`completeness_correction_invalid`, logged with `error_code` `candidate_object_required`.

### 8. The caveat names what the person asked for, or the answer's own words

Each unmet requirement carries `shown`: closed words followed by the person's words or the
answer's, never the planner's instruction.

- "Part of what you asked for may not be covered: "When does it renew?"."
- "Some statements could not be confirmed against the sources: "The supplier is Northwind."."
  A table cell is named with its column and row. A fenced block is named as "a chart, diagram or
  code block in the answer".

`unmet_requirements_note` lists `shown` when a requirement has it, and the public report keeps
it.

## Files modified

- `application/single_app/functions_claim_check.py`: the numbering, the items, labels, evidence
  and conclusions calls, the rules by knowledge basis, findings counted once, `shown`,
  `emptied_structures`, `answer_findings`. `CLAIM_CHECK_VERSION` is 3.
- `application/single_app/functions_task_completeness.py`: every finding to the answer step, the
  emptied structures returned once, the reply object (`candidate_from_reply`,
  `ask_for_candidate`), the deliverable statuses, the caveat's `shown` lines, the measures.
- `application/single_app/functions_orchestration_composition.py`: `_claim_scope`, the reply
  object for corrections and writings again, the answer step given every finding, text the
  server wrote passed as `server_owned`, and a retained final answer delivered with its caveat.
- `application/single_app/functions_answer_gathering.py`: what the answer step is told about the
  findings (`ANSWER_AGAIN_POLICY`) and the gathering focus.
- `application/single_app/functions_workflow_runner.py`: the reply object for a saved workflow
  task's text correction.
- `functional_tests/test_orchestration_claim_check.py` (rewritten),
  `functional_tests/test_orchestration_answer_redesign.py` (rewritten),
  `functional_tests/test_task_completeness_runtime.py` (the saved workflow's reply object, a
  retained final report delivered with its caveat),
  `functional_tests/test_orchestration_workflow_proposal_answer_outcome.py`,
  `functional_tests/test_task_completeness_presentation_findings.py`,
  `functional_tests/test_orchestration_prepared_file_content_check.py`,
  `functional_tests/test_orchestration_unfound_source_handling.py`,
  `functional_tests/test_orchestration_attachment_native_evidence.py`,
  `functional_tests/test_orchestration_server_continuation.py`,
  `functional_tests/test_orchestration_turn_ledger_recording.py`.
- `functional_tests/cosmos_response_boundaries.json`: the runner's module digest.
- `docs/explanation/features/ORCHESTRATION_CLAIM_CHECK.md`.

## Impact

- Measures in `Answer check measured.`: `items_call_count` and `labels_call_count` replace
  `listing_call_count`; `edit_call_count` and `edit_correction_count` are gone;
  `emptied_structure_count`, `emptied_returned`, `candidate_reply_asked_again_count`,
  `unit_count`, `placed_count`, `continuation_count`, `label_call_count`,
  `rests_on_dropped_count` and `item_unreferenced_count` are new. A query that reads the old
  fields needs updating.
- A check record saved under the earlier version is not resumed or carried: a check in progress
  during the upgrade starts again from its items.
- More answers are delivered with a caveat, and fewer runs end as `completeness_incomplete`.
- A correction of a text answer, in a chat or a saved workflow, is made with a response format;
  a model that rejects it gets the existing compatible formats, and a reply not in the object's
  shape costs one more call.
- The check costs an items call per request and a labels call per 80 parts, where the listing
  was one call that copied the answer.

## Validation

- `functional_tests/test_orchestration_claim_check.py`: 14 passed.
- `functional_tests/test_orchestration_answer_redesign.py`: 20 passed.
- `functional_tests/test_task_completeness_runtime.py`: 56 passed.
- `functional_tests/test_orchestration_workflow_proposal_answer_outcome.py`: 26 passed.
- `functional_tests/test_task_completeness_presentation_findings.py`: 14 passed.
- `functional_tests/test_orchestration_prepared_file_content_check.py`: 20 passed.
- `functional_tests/test_orchestration_unfound_source_handling.py` (5),
  `functional_tests/test_orchestration_attachment_native_evidence.py` (70),
  `functional_tests/test_orchestration_server_continuation.py` (10) and
  `functional_tests/test_orchestration_turn_ledger_recording.py` (6): passed, with their
  corrections replying as the object.
- `functional_tests/test_task_completeness_engine.py` (57),
  `functional_tests/test_orchestration_available_information.py` (27),
  `functional_tests/test_orchestration_run13_findings.py` (24),
  `functional_tests/test_orchestration_gather_again.py` (9),
  `functional_tests/test_orchestration_reported_not_refused.py` (4),
  `functional_tests/test_orchestration_run14_answer_check.py` (2),
  `functional_tests/test_native_audit_answer_delivery.py` (57),
  `functional_tests/test_native_document_fidelity_http.py` (9),
  `functional_tests/test_orchestration_dependency_runtime.py` (97),
  `functional_tests/test_orchestration_document_action_end_to_end.py` (9),
  `functional_tests/test_orchestration_document_action_lineage.py` (10),
  `functional_tests/test_orchestration_one_turn.py` (7),
  `functional_tests/test_orchestration_render_waiting_runtime.py` (41) and
  `functional_tests/test_workflow_runtime_integration.py` (15): passed unchanged.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.

| | Before (1.0.28) | After (1.0.49) |
| --- | --- | --- |
| What a check reads of the answer | Copies one call made of its claims | Parts the server numbered |
| A copy that differs by a character | The check could not be made | Nothing is copied |
| Where items come from | The planner's instruction to the step | The person's request and the plan's deliverables |
| An unsupported claim | Two findings: the claim, and its item as missing | One finding |
| Values a general-knowledge answer was given | Unsupported | Need no source |
| Who corrects a claim that does not hold | An edit given no evidence | The answer step, from its inputs |
| A correction that empties a table column | Delivered | Returned once, then set aside |
| A reply shaped `{"candidate": ...}` | Saved as the answer | Read as the answer's field, in a chat and in a saved workflow |
| An unsupported claim in the final answer | Withheld | Delivered with a caveat naming it |
| A retained final report with a missing requirement | Withheld | Delivered with a caveat naming it |
| The caveat's lines | Requirement text, including the instruction's lines | The person's words or the answer's |

Not yet measured through the application: the next test run measures it.
