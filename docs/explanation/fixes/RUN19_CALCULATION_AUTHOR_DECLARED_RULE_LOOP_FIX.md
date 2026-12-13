# The Calculation Author Is Pointed at What Blocks Its Program, Not at a Rule It Already Declared

Version: 1.0.95
Fixed in: 1.0.95

Group A of run 19 (build 1.0.93). In TRE-14 turn 1 and TRE-10 turns 1 and 3, the calculation
author got stuck repeating a business rule it had already declared. First it declared the
missing rule correctly in `rules_not_defined`. Then its program got a real finding:
`effective_interval_overlap` on an FX-rate join, or `rule_fields`. Instead of fixing that, it
stated the same rule again, five times in TRE-14 turn 1 and about seventeen times in TRE-10
turn 3. The step failed `calculation_program_invalid`. Attempts 2 and 3 started from the
refused statement and ended within one or two calls.

The changes are in the step that writes and runs calculation programs
(`functions_orchestration_native_results.py`) and the relational engine
(`functions_tabular_relational.py`).

## Issue 1: a rule stated again was told only that it was declarable

### Root cause

Since 1.0.88, `_judge_author_statement` refuses a rule that is stated again. The refusal tells
the author two things: that the rule is declarable, and what its last program still lacks to
state the rule (the `rule_fields` gap). In TRE-14 the gap was empty: the program already stated
the rule fully. The refusal had nothing new to say, and it did not mention the finding the
program had actually been returned for. That finding was only in `earlier_rejections`. Each
restatement used another call, and every refusal said the same thing.

### Fix

- Each refused statement keeps the finding of the last program, under `program_finding`.
  This is the finding the program was returned for, stored as category, check, step index,
  location, feedback and the other findings of the same pass. The refusal records it, so a
  second or third restatement still has it.
  - `_program_open_finding` reads it from the correction the author holds.
  - A program that ran and was given for review has no open finding, and neither does a
    reply that was cut off.
- A rule can be refused when it is stated again, when the last program already lists it in
  `rules_not_defined`, and when it has no `rule_fields` gap. In that case the refusal also
  carries:
  - `last_program_states_this_rule: true`;
  - `last_program_finding`, the open finding with its category, check and feedback;
  - `what_blocks_the_last_program`, a fixed sentence saying that the program was returned
    for that finding, not for the rule.
- A rule the last program does not state, or states with a gap, is refused as before.
- The log entry for a checked statement records `last_program_finding_given` as true or false.
  The author's words and the finding's names are not logged.

## Issue 2: `effective_interval_overlap` gave counts only

### Root cause

The finding counted the right keys whose intervals collide and the kinds of collision. It did
not say which rows collide. In TRE-14 the author was told only that 2 pairs overlapped, for 1
of 3 currencies, so it could not tell which rate rows to filter or which interval to close.

### Fix

- The finding's feedback now includes `colliding_right_rows`, with one entry for each of the
  first 5 colliding pairs (`EFFECTIVE_INTERVAL_COLLISIONS_MAX`). Each entry gives:
  - the right key values, with text cut to 80 characters;
  - how the two intervals collide;
  - both rows' `right_row_position`, `start` and `end`.
- `colliding_pairs_not_listed` counts the pairs left out.
- These values go only to the program's author. The finding's closed detail, which is what the
  run log keeps, is unchanged.

## Issue 3: a next attempt started from the refused statement

### Root cause

`_prior_attempt_correction` passes the previous attempt's last failure and program to the next
attempt. In TRE-14 and TRE-10 the last failure was the rule refusal. The next author was asked
to correct a statement, so it made the same statement again. The step then ended because that
finding had already been given.

### Fix

When the previous attempt ended on a refused statement that has a `program_finding`, the next
attempt starts from the program and that finding. The finding is shown as the rejection, and
the earlier findings are carried as before. A refusal made before any program is carried
unchanged.

## Files Modified

- `application/single_app/functions_orchestration_native_results.py`: adds
  `_program_open_finding`, `_declares_rule`, `OPEN_FINDING_KEYS` and `PROGRAM_FINDING`. Also
  changes `_judge_author_statement` (`last_finding=`), the refused-statement path in the
  authoring loop, and `_prior_attempt_correction`.
- `application/single_app/functions_tabular_relational.py`: adds `_feedback_cell`,
  `_interval_row`, `EFFECTIVE_INTERVAL_COLLISIONS_MAX` and `FEEDBACK_CELL_CHARS`. The
  `effective_interval_overlap` feedback in `_join` now names the colliding rows.
- `application/single_app/config.py`: the version is now 1.0.95.

## Testing

- `functional_tests/test_orchestration_relational_results.py` has two new cases:
  - `rule_after_program_finding` replays the TRE-14 turn 1 sequence through the authoring
    loop. The author states the rule, declares it fully in a program with another finding,
    and states it again twice. Both refusals carry that program's finding, and the author's
    next program corrects it.
  - `prior_attempt_refused_after_program` checks that a next attempt starts from the program
    and its finding, and not from the refusal.
- `functional_tests/test_orchestration_run19_calculation_author.py` checks:
  - when the open finding is given, and when it is not (a gap, another rule, a first
    statement);
  - how `_program_open_finding` reads the finding, and that `program_finding` leaves a
    finding's identity unchanged;
  - that the named colliding rows are bounded, with key text cut and nothing added to the
    closed detail.
- `functional_tests/test_orchestration_run12_findings.py`: the expected
  `effective_interval_overlap` feedback now includes the named rows.

## Impact

- An author that repeats a rule its program already declares is now shown what actually
  blocks that program, so a repeated statement now leads to a fix.
- The next attempt continues from the program instead of ending on the same statement.
- No heuristic or word list is involved: every new value is a typed fact the server already
  held.
