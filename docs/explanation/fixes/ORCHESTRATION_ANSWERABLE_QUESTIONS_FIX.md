# Orchestration Answerable Questions Fix

## Issue

In test run 24 (build 1.0.217), a follow-up in the TRE-14 case ("Start with the first five") raised two "name the items" forms in one turn:

- **The second form could not be submitted.** It asked for exactly three free-text items (`minItems: 3, maxItems: 3`) and offered one suggestion plus "Write my own". The page collected the suggestion and one written answer, two values in all, and kept Review disabled with "Choose at least 3 answers". The only way past it was "Continue without answers".
- **The second form should not have been asked.** The person's answer to the first form already said which items to use: two identifiers and "the first five exceptions in the order your previous answer listed them". The planner asked again for "the remaining three".
- **"The first five" had nothing to point at.** The planner was told how each earlier turn ended, but not which list an earlier answer showed or in what order.

**Version:** fixed in 1.0.224.

## Root cause

1. **No admission check for what the page can collect.** `elicitation_schema_problems` kept `minItems` and `maxItems` on a question's list fields as written. Nothing compared them with each other, with the number of offered values, or with what the page's control collects. On the V2 page, a list with suggestions collected each ticked suggestion plus one written answer.
2. **No rule against asking the same point twice in a turn.** The turn's answers were in the planner's context, but nothing refused a further question on a point already answered. A rule keyed on the question's field name would not have helped: the planner names its fields freely, and the second TRE-14 form named its field differently from the first. Each question's typed reason (`clarification_context.reason`) was required only when sources were selected, and it was dropped when the question was saved.
3. **No link from an answer to the list it showed.** Each earlier result the planner may read came with its producer, item count and columns. Nothing said that a turn's shown answer had been written from that result.

## Technical details

### Files modified

| File | Change |
|---|---|
| `application/single_app/elicitation_shapes.py` (new) | `ELICITATION_SHAPES`: the 23 field shapes the server admits, each with the page control that draws it and how many values that control collects. `admission_problem` returns why a field cannot be collected. |
| `application/single_app/functions_orchestration_schema.py` | `normalize_elicitation` refuses a field with no row (`field_shape_not_collectable`), bounds that contradict (`array_bounds_contradict`), or a minimum its control cannot reach (`array_minimum_not_collectable`). The question keeps its typed reason as `clarification_reason`. |
| `application/single_app/functions_orchestration_source_context.py` | `answered_reason_refusal`: every planner question states a reason, and a reason that already has an answer in this turn is refused, with that answer as the finding. |
| `application/single_app/functions_orchestration_planner.py` | The question branch applies the rule, logs each refusal with its reason code, and returns the typed finding to the planner. A question the page cannot draw goes back with its rule and counts. The contract states the reason field and `read_by_shown_answers`. |
| `application/single_app/functions_orchestration_context.py` | `answered_question_record`: the one writer of a turn's answered entry, which now keeps the question's reason. |
| `application/single_app/route_backend_orchestration.py`, `functions_orchestration_plan_editing.py` | Use `answered_question_record`. The server's own source question states `source_selection`. |
| `application/single_app/functions_orchestration_services.py` | `shown_answer_inputs`: each offered earlier result carries `read_by_shown_answers`, the answer messages whose answer step read it. |
| `application/v2_ui/src/lib/elicitationAnswers.ts`, `components/chat/ElicitationCard.tsx` | A list with suggestions takes the person's own answers one per line. A list field states how many answers it takes ("Give 3 answers."). |

### 1. The admission table

A row is looked up by the field's type, item type, whether it is closed (has an enum), its ui hint (`choices`, `files` or none), and its format. Each row names the V2 control (`ElicitationFieldKind`) and what it collects:

| Collects | Controls | Most values |
|---|---|---|
| `one` | text, time, number, yes/no, single choice, one suggestion, one file | 1 |
| `options` | checkboxes, a closed list of suggestions | the offered values |
| `entries` | one value per line, several files | the array limit (100) |
| `options_and_entries` | a list of suggestions plus the person's own lines | the array limit (100) |

A list field's minimum is its `minItems`, or 1 when the field is required (or shown only for some answers of another field). A field is refused when its maximum is below its minimum, or when its minimum is above what its control collects. The refusal carries the row, the minimum, the maximum and the collectable count, never the author's words. For a planner question, these go back in the correction request. For an agent's form, they go back in the `requested_schema_invalid` refusal, as before.

A later column (for example a typed value for an option) is added to every row. A new shape is a new row, and the shape test fails until the page collects it.

### 2. One question per reason in a turn

- Every planner question states `clarification_context.reason`, one of `source_content`, `source_selection`, `worksheet_selection`, `user_intent`, `business_rule`, `conversation_target` or `workflow_schedule`. A question without one is refused (`question_reason_required`).
- The reason is saved on the question and copied onto its answered entry.
- A question whose reason matches an answered entry of this turn, accepted or declined, is refused (`question_reason_already_answered`). The planner is shown each such answer: its id, its action and, for an accepted one, its content. A question of another reason is still asked.
- Each refusal is logged as `[ORCHESTRATION_PLANNER] Refused a question on a point already answered in this turn.` with `validation_rule`, `reason` and `answered_count`. The answer itself is not logged.
- Answers saved before 1.0.224 have no reason and match nothing.

**Accepted cost:** two questions of one reason can no longer be asked in one turn, for example a second `user_intent` question raised by the answer to the first. The planner either asks every field of that reason in one form (a form can hold several fields) or states an assumption. The refusal count per reason in telemetry shows how often this happens.

### 3. The earlier answer's list as a fact

An offered earlier result carries `read_by_shown_answers`: the ids of the answer messages (newest last, at most four) whose answer step had it as a direct input. The answer read the result's items in stored order, the order any later step reads them in. So "the first five" of that answer are the first five items of that result, and the planner can bind it instead of asking. When no such result exists (TRE-14's first turn produced no list), the question is the right one, and it is asked once.

The rows themselves are not given to the planner. Every offered result is already opened and authorized once while results are offered. Reading rows would authorize each result again and load at least one stored section per result. A read that stops after a few rows also cannot check the result's digest and count, which every other read of a result does.

## Testing

| Test | Covers |
|---|---|
| `test_elicitation_shape_table.py` with `.ts` | Every row is admitted, drawn by the V2 page as its control, filled to its minimum (1 and 3, with and without `maxItems`) by the page's answer builder, and accepted by the server's answer check. Every combination of type, item type, enum, hint and format is either a row or refused. Bounds refusals carry counts. TRE-14's saved form 2. |
| `test_orchestration_question_reason_once.py` | TRE-14's saved form 1 answer refuses the second question, and the finding holds that answer. A declined answer closes its point. Another reason, or an answer saved before 1.0.224, is still asked. A question without a reason is refused. The log carries the reason code and not the answer. |
| `test_orchestration_answer_list_fact.py` | `read_by_shown_answers` for a same-run input and an earlier result read again; nothing for an unread or failed turn; the bound; kept when details are cut; described in the contract. |
| `test_v2_elicitation_answers.ts` | One answer per line for a suggested list, the 4,000-character limit per line, the count hint, and a single suggested answer kept whole. |

## Validation

Proof on run 24's saved data:

- **TRE-14 form 2** (schema from the run session's browser log: one free-text list, `minItems: 3, maxItems: 3`, one suggestion), filled with the suggestion and two written answers:
  - Page code of Development 1.0.218 (unchanged from run 24's 1.0.217): page error "Choose at least 3 answers."; the two written answers arrive as one value; the server check refuses it with "needs at least 3 values". This is the run's failure.
  - This build: no page error; three values; the server accepts them.
- **Refused at admission:** after this fix, the page collects form 2's shape, so form 2 is admitted. What the check now refuses before a form is shown is what no control can collect. Examples are a minimum of three on a closed list of two, `maxItems` below `minItems`, and a required list with `maxItems: 0`.
- **TRE-14 form 1's saved answer** (the two identifiers and "The first five exceptions in the order your previous answer listed them."), as the turn's answered entry with reason `conversation_target`: the second question is refused. The planner is shown that answer and returns a plan.
- **Not verified on saved data:** the reasons TRE-14's two questions declared (saved questions did not keep them before this fix), and `read_by_shown_answers` on TRE-14 (its first turn produced no list). NASA-12 turn 3 stays a question: turn 1 assigned no ranking.
