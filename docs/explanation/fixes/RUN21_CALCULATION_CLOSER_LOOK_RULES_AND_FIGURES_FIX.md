# A Calculation Author Gets a Closer Look, Keeps Its Results, and Keeps Published Figures

Version: 1.0.152
Fixed in: 1.0.152

Class 6 of the run 21 broad fixes (build 1.0.139). Three kinds of calculation failure, found
in the saved turn ledgers of TRE-14 and TRE-09:

1. A finding the author had been given before ended the step, even when the finding said
   nothing the author could act on.
2. A rule statement cost a result that had already run, and a rule statement stood while its
   author held a program with something to correct.
3. A later turn redefined a figure an earlier turn had published.

The changes are in the relational engine (`functions_tabular_relational.py`), the step that
writes and runs calculation programs (`functions_orchestration_native_results.py`) and the
turn ledger (`functions_orchestration_turn_ledger.py`). The planner, the plan revision and the
answer check are not changed.

## Issue 1: a finding given before ended the step

### What happened

TRE-14 turn 1, attempt 1. The author wrote a 39-step program. Step 9, a `project` step, wrote
two fields as `"expression": null, "nullable": true` to leave them without a value. The
schema accepted that. The shared transformation grammar reads a field with no mode and a
null expression as one a model fills in, so the engine returned
`relational_expression_invalid`, check `transform`, with a step index and nothing else. The
ledger marks all four findings `detail=false`. The author never learned which field was
wrong or that `{"value": null}` is how a field holds no value. It changed a different field
each time, and the fourth finding repeated the third, so the step ended after 4 of its 24
calls.

Across run 21's 30 calculation steps, five ended on a repeated finding. FDA-06 t1 ended after
2 calls.

### Root cause

- A field of a calculation program cannot be written by a model: the program schema admits no
  other mode. The engine still let the shared grammar decide the mode from the expression.
- The correction rule asks the author again only while a finding is new. A finding that gives
  the author nothing to work with comes back unchanged, so the rule ends the step at the
  point where the author most needs more.

### Fix

- `_precise_spec` states each field's mode (`deterministic`) before the grammar reads it. A
  field written with a null expression holds no value, exactly as `{"value": null}` does.
  The remaining check, for a field with no expression at all, now names its fields
  (`fields_left_to_a_model`), the rule, and `expression_for_no_value`.
- **A closer look.** When a finding has been given to the author before, or carries no detail
  of its own, it goes back with `feedback.closer_look`:
  - the part of the program the finding is about, exactly as written (the step, the output,
    the stated rules, or the parts that depart from the schema);
  - what the schema allows there (the operation's contract);
  - for a row the data refused, how each column the field reads is read across the whole
    input (kinds and counts, never a cell);
  - for a finding given before, `given_before` and whether that part changed since
    (`part_changed_since_last_given`).

  The closer look is part of what the author is told, so the correction rule still applies
  without change: the step ends when the same closer look comes back (the author returned
  the part as it was), or at the call ceiling. The first few other findings of the same pass
  that hold no detail show their step as written too.
- The step's saved state keeps only which part a closer look showed, not the part itself.
- A finding's identity leaves out the author's own words (`author_reason`). In TRE-14 t3 one
  refusal was given ten times and counted as new each time, because it quoted back a reason
  the author had worded differently.

## Issue 2: a rule statement cost a result, or stood while a program was held

### What happened

- **TRE-14 t1, attempt 2.** The person asked for the *largest* exceptions. The planner's
  question for the step added "severity/rank". The author stated a severity rule the sources
  do not define, then followed the "compute the rest and state the rule" contract: its
  program states the rule in `rules_not_defined`, with `severity` holding no value. That
  program ran four times. Each time the author answered its result by stating the same rule
  again. A statement made at a review was refused as a rule a program can state, which this
  program already did. The step ended with no result after 13 calls.
- **TRE-14 t1, attempt 3.** The author held a program that had been returned for a finding,
  stated a rule under another name, and that stood: `calculation_rule_undefined`. The next
  plan dropped the calculation (attempt 4), because the attempt's failure said the sources
  define no rule.
- **TRE-14 t3, attempt 1.** The author never wrote a program. It stated one rule ten times and
  was refused nine times, because the same name was refused for as long as the reason was
  worded differently.

### Root cause

Whether a rule statement stood was decided by the rule's name. The name is the author's own
text, and it says nothing about whether the author can still calculate something.

### Fix

Whether a statement stands now depends on what the author holds:

- **A rule the program that ran already states fully,** stated again in reply to its result,
  keeps the result (`review_outcome` `rule_already_stated`). It costs no further call.
- **An author that holds a program** is refused with that program, whatever name it gives the
  rule. The refusal carries:
  - the program's `rule_fields` gap;
  - the finding the program was returned for, if there is one (`last_program_finding`), and
    whether the program states this rule;
  - if the program ran, how to keep its result (`{"result_accepted": true}`) or state the
    rule with it. The result stays the author's to keep after the refusal, and still stands
    if the author's next reply cannot be read.
- **An author that holds no program**, once told what a program can do, is taken at its word
  the second time: the statement stands, under any name, as `calculation_rule_undefined`.

A statement that names a column the preparation holds is still refused, as before.

**Plan revision is not changed.** The plan that follows a failed attempt may still leave a
failed step out, as long as every deliverable is planned or stated as not delivered. Attempt
4 dropped the calculation because attempt 3 ended on an unchecked rule statement. That cause
is removed here: an author that holds a program can no longer end the step with a statement.

## Issue 3: a later turn redefined a published figure

### What happened

TRE-09. Turn 1 published the original September baseline: 21 postings, $17,292.02, from
`date_trunc(month, posting_date) = 2026-09-01`. Turn 2's author was given turn 1's accepted
program (`established_programs`) and copied it: sixteen step IDs are shared and five steps
are identical. It changed one step, the filter, to `reporting_period = '2026-09'`, because the
planner's question for turn 2 named that column. The result was 23 postings and $18,392.02,
which the answer called "the original baseline". The person had asked to preserve it.

### Root cause

The author was told to keep shared figures the same, and it was not checked.

### Fix

- **A figure** is a number field that holds one value in every record of a result, such as a
  total or a count.
- At the start of a later calculation step, each established program is run once on the
  step's own tables (at most 30 seconds each). The figures it publishes on today's data are
  given to the author with the program, by name and value, before the author writes anything.
- A result that writes a field under one of those names with another value is the finding
  `relational_established_figure_changed`. The finding gives:
  - both values for each changed figure;
  - the question the established program answered;
  - each step the figure derives from that both programs name and define differently, with
    both definitions.

  A figure that equals any established publication of its name is kept. A different figure
  goes under another field name.

### Known limits

- The redefinition in TRE-09 entered through the planner's question. The author is now held
  to the published figure, but the question can still conflict with it, and the author must
  resolve that conflict in a correction call. A follow-up should give the planner the
  conversation's published calculations.
- A figure by group (one row per program) is not compared.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `functions_tabular_relational.py` | Field mode stated in `_precise_spec`; feedback for `relational_expression_invalid`; `relational_closer_look`; operand readings kept on an evaluation failure; `relational_result_figures` and `relational_established_figure_changes`; output evaluation split out as `_evaluate_output` |
| `functions_orchestration_native_results.py` | Closer look in `given_finding`; what is kept of it in `_told`; `_finding_identity` leaves out the author's words; rule statements judged by what the author holds; a result kept after a rule its program states; established figures read once, given to the author and checked after each run |
| `functions_orchestration_turn_ledger.py` | Entry flag `closer_look`; summary count `closer_look_count` |
| `config.py` | `VERSION = "1.0.152"` |

### Telemetry

These are codes and counts only. No program part, column name, figure or question is logged.

- `Calculation program returned to its author` adds `closer_look_given` and
  `finding_given_before`.
- `Calculation result reviewed by its author` adds `review_outcome` `rule_already_stated` and
  `after_refused_statement`.
- The statement records add `program_ran`.
- A new record, `Established program evaluated for the figures it publishes`, holds
  `evaluation_ms`, `evaluation_outcome`, `figure_count` and `program_step_count`.
- `[ORCHESTRATION_LEDGER] Turn recorded.` adds `closer_look_count`.

### Impact

- A step may now make one more call on a finding given before. The turn's call budget and the
  step's ceiling of 24 calls are unchanged.
- A later calculation over sources an earlier turn calculated runs each established program
  (up to three) once more before its first call.
- No setting, route, schema or planner prompt changed.

## Validation

`functional_tests/test_orchestration_run21_calculations.py` (21 tests) replays the saved data
of both cases from `functional_tests/fixtures/orchestration_run21_calculation_cases.json`.
Document IDs are replaced. Each program part is checked against the digest taken where the
ledgers were read.

| Case | Before (run 21) | Now |
| --- | --- | --- |
| TRE-14 t1 a1, the saved step 9 | `relational_expression_invalid`, no detail, 4 times; step ended on the repeat | The step passes both checks and runs; its two fields hold no value |
| The same finding, given again | Ended the step | Goes back with step 9 as written and the `project` contract; only the same closer look again ends the step |
| TRE-14 t1 a2, four rule statements at a result that states the rule | Refused each time; step ended with no result after 13 calls | Each keeps the result; four reasons worded three ways are one refusal |
| TRE-14 t1 a3, a rule under another name while a returned program is held | Stood: `calculation_rule_undefined` | Refused with the program's finding and gap; a revisable program fault if the step ends |
| TRE-14 t3 a1, one rule, no program | Refused 9 times over 10 calls | Stands on the second statement |
| TRE-09 t2's filter on the t1 data shape | 23 postings, $18,392.02, accepted | Returned: four figures changed, with the filter step as both programs define it; the program with t1's filter passes |

`functional_tests/test_orchestration_relational_results.py` runs the whole authoring loop with
a scripted author. Its new cases are a corrected repeat, a null expression, a rule restated
at review, a rule at review then accepted, a rule under another name while a program is held,
a changed figure and a finding without detail. The run 18 and run 19 calculation tests
change where the rules changed.
