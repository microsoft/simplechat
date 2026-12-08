# When Several Sources Are Selected, the Selection Is the Answer Fix

Version: 1.0.115
Fixed in: 1.0.115

## Issue

In test run 20, on 1.0.105, two orchestration turns asked a question that the person's own
selection already answered.

- **TRIB-08, turn 1.** The planner asked "Which project source should I use…?". The only
  sensible answer, and the one given, was "All selected project materials".
- **ARMY-10, turn 1.** The planner asked for "the communications evidence and the single
  training-site preparation file". The case selects five site files, and the form let the
  person choose only one.

Both questions carried the typed reason `source_selection`. Three other questions in the run
were needed or acceptable and must stay: FEMA-11's "Which PDF is the version about to
circulate?" (`source_selection`), FAA-10's existing-or-new workflow question and FEMA-02's
export format.

## Root cause

- A `source_selection` question with selected sources was checked only for its typed shape
  (`validate_source_clarification`): its reason, that the document IDs it names are selected
  and available, and that it does not ask about an attachment the server had already resolved.
  Nothing checked whether the request singled out any source at all. When it did not, the
  selection was the answer, and the question could only be answered "all of them".
- The request resolver, which reads the request against the conversation, says nothing about
  the selected sources, and it does not run on a first turn with no conversation or memory.
  So no stage stated what the request does with the selection.
- A source question's form took whatever field type the planner wrote. A single string field
  allowed one source even when the request could mean several.

## Technical details

### Files modified

- `application/single_app/functions_orchestration_source_context.py`
- `application/single_app/functions_orchestration_planner.py`
- `application/single_app/config.py` (1.0.115)
- `functional_tests/test_orchestration_selection_is_scope.py` (new)

### The typed selection reference

The resolver states what the request does with the selection as one of four scopes
(`SELECTION_SCOPES`), checked by `normalize_selection_reference`:

| Scope | Meaning | `document_ids` |
|---|---|---|
| `whole_selection` | The request works on the selection as given and singles none out | empty |
| `named` | It singles out selected sources and identifies which | exactly those |
| `unnamed` | It singles out selected sources without identifying which | every one it could mean, at least two |
| `other` | What it works on is not a selected source | empty |

A reply that breaks these rules is refused with a typed reason (`selection_scope_required`,
`selection_reference_invalid` or `selection_reference_mismatch`). The resolver is asked again
once with that reason, as with any resolver reply.

### When the reference is resolved

- `resolve_selection_reference` (planner module) asks the resolver with
  `SELECTION_REFERENCE_PROMPT`. It is shown the original and resolved request, the person's
  earlier answers and the selected sources' stored identities (`resolver_source_context`). It
  is never shown the planner's question.
- It runs only when the planner proposes a `source_selection` question and two or more selected
  sources are available (`is_selection_question`), once per request. A later attempt in the
  same request reuses the answer. Requests that propose no such question make no extra call.
- The call is recorded in the turn ledger as the resolver's (`resolve` phase), and logged as
  `Resolved what the request does with the selected sources.` with the scope and counts.
- If no valid reference comes back, planning ends with the reference's typed reason, like any
  other refused reply that cannot be corrected.

### The check on the planner's question

`check_selection_question` runs after `validate_source_clarification`:

- `whole_selection` → `selection_is_scope`: plan over every selected source.
- `named` → `selected_sources_named`: plan over the named sources.
- `unnamed` with no document IDs → `selection_question_not_about_selection`.
- `other` with document IDs → `selection_question_about_selection`.

The planner gets the refusal reason and its correction (`SELECTION_QUESTION_CORRECTIONS`) as a
typed finding, under the same correction rule as every planner refusal.

### The form of a question that stands

`offer_selection_choices` rewrites the field the question names in `clarification_context.field`:

- The field becomes a list (`type: array`, `items.enum` of the source IDs), so the person can
  choose several.
- Its choices are the sources the resolver said the request may mean, written by the server
  and labelled with their stored titles. Choices the planner wrote are dropped, and custom
  answers are off.
- A question without that field is refused with `which_source_field_required`.

`Prepared a selected-source clarification.` now also logs `selection_scope`.

### What is unchanged

- Questions with other reasons (`user_intent`, `conversation_target`, `worksheet_selection`,
  `business_rule`) and source questions with a single selected source.
- **FAA-02's date form.** Decided by the same rule, this question stays. It is not a question
  about which source to use, so the selection does not answer it. The person asked for
  "yesterday", and the selected data does not hold that day. The answer changes the work:
  either report the latest day the data holds as a stand-in, or report that yesterday has no
  data. The planner contract allows either path, asking (`user_intent`) or stating the reading
  in assumptions, which is why runs 18 and 18A went on without asking and runs 19 and 20 asked.
  Both passed.

## Testing

`functional_tests/test_orchestration_selection_is_scope.py`:

- Typed refusals of malformed references, and references kept in selection order.
- Each scope's effect on a question, and which questions are checked.
- A standing question's field accepts several sources, refuses an unoffered answer, and needs
  its field.
- **TRIB-08:** the resolver says `whole_selection`, the planner is told `selection_is_scope`
  and returns a plan. The resolver is not shown the question.
- **ARMY-10:** with five site files, `whole_selection` gives a plan with no question. With
  `unnamed`, the form offers all five and allows several.
- **FEMA-11:** `unnamed` between the two PDFs, so the question is still asked, with both PDFs
  as choices.
- The reference is resolved once per request. A `user_intent` export-format question makes no
  resolver call, and an unreadable reference ends planning with its typed reason.

Related files run in their own processes: `test_orchestration_selected_source_titles.py`,
`test_orchestration_selected_source_planning.py`,
`test_orchestration_attachment_native_evidence.py` and the planner golden files.

## Validation

| | Before | After |
|---|---|---|
| TRIB-08 t1 | "Which project source should I use…?" | No question; the plan covers the selected project materials |
| ARMY-10 t1 | One site file only | No question when the request covers the site files; otherwise a form that allows several |
| FEMA-11 t1 | Asked which PDF | Still asked, with both PDFs as choices |
| FAA-10, FEMA-02 t3, FAA-02 t1 | Asked | Unchanged |
