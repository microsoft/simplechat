# A Calculation Author's Standing Statement Is the Step's Observation

Version: 1.0.222
Fixed in: 1.0.222

Class 2 of run 24 (build 1.0.217). Eight failed calculation steps ended on their author's own
statement that no program can compute the step: TRE-15 turn 1 three times, TRE-14 turns 3 and
5, FAA-03 turn 2, NASA-11 turn 1 and TRE-13 turn 1. One design covers every statement that
stands: it is the step's observation, with the server's facts and the author's words kept
apart.

## Issue

A calculation author may reply `{"cannot_be_written": {"missing", "name", "reason"}}`. The
server checks the kind and the name (`_judge_author_statement`). A statement it cannot refute
stands, and the step fails `calculation_program_invalid`, or `calculation_rule_undefined`
for a rule.

What the step left for the planner's revision:

- The step's record held a code and a fixed sentence: "The complete calculation could not be
  expressed by a valid deterministic program". No observation.
- The planner's finding for the step (`_step_findings`) took its `author`, `code` and `rule`
  from the last finding the author had been **given**, and its `detail` from the step's
  authoring record, which held the statement. So the statement reached the planner, under
  another finding's code. On TRE-15 turn 1 attempt 2 that was `relational_column_missing` /
  `column_missing`, a finding the author had corrected before it made the statement.
- Nothing said which part was checked by the server and which part was the author's text.
- The turn ledger recorded the planner's finding with `detail: false`, because the flag
  looked only at the step's observation. `finding_without_detail_count` counted these
  findings as empty.

## What the saved run shows (TRE-15 turn 1)

The run 24 analysis inferred from the ledger's count that the planner had not been given the
author's reason. The saved runs and the turn's authoring records, read for this fix, show
otherwise:

| Attempt | Author calls | What the author said stood | What the planner's next question changed |
| --- | --- | --- | --- |
| 1 | 5 | Not named, made again: comparing invoice and order amounts in other currencies needs a conversion rule the sources do not define | Left those comparisons as stated gaps, with no conversion |
| 2 | 7 | Operation `multi_result_output`, after every operation's contract was given: the question asks for complete records at several grains in one result, and the schema has one result relation | Asked for one row per control at a single grain |
| 3 | 2 | Not named, made again: the sources define no threshold or disposition rule for matched versus exception receipts | Asked for factual results only, assigning no matched or exception status where no rule exists |
| 4 | 7 | Completed | |

- **The planner had each reason**, in the finding's detail, and answered each one exactly.
- **The three statements are different.** Each revision removed one thing the engine could
  not compute, and the author then found the next one.
- **The ledger's `finding_without_detail_count` of 3 was the flag's error**, not missing
  detail.

So the class is real (a statement shown as another finding, with nothing marking the
author's words, and a ledger count that is wrong) but its effect on TRE-15 was not what the
analysis thought. **This fix does not by itself shorten that path.** See "What would shorten
it" below.

## Fix

### The statement is the step's observation

`_failure` in `functions_orchestration_native_results.py` attaches, for a statement that
stood (`relational_not_expressible`, check `author_statement`):

```json
{
  "code": "author_statement_stands",
  "stated_by": "calculation_author",
  "kind": "operation",
  "name_checked": "multi_result_output",
  "server_check": "not_an_operation_of_the_schema",
  "author_reason": "<the author's reason, at most 800 characters>",
  "author_reason_is": "the_author_s_own_words_not_checked_by_the_server"
}
```

- `server_check` is one closed value per kind, from `STATEMENT_STANDS_BECAUSE`, which sits
  beside the judge and has one entry for each branch of it that lets a statement stand:

  | Kind | `server_check` |
  | --- | --- |
  | `operation` | `not_an_operation_of_the_schema` |
  | `dataset` | `not_a_prepared_dataset` |
  | `column` | `not_a_column_of_the_prepared_datasets` |
  | `limit` | `limit_reached_by_a_program_of_this_step` |
  | `rule` | `rule_not_checkable_and_no_program_held` |
  | `not_named` | `named_nothing_after_told_what_each_kind_names` |

- The name keeps its 200-character bound and the reason its 800-character bound, whitespace
  collapsed.
- The observation's code is in `_recorded_observation_codes()`, so the step record keeps it.
  It is server-only: the public step record does not name observations.
- One `step / server / observation` ledger entry and one log record, closed values and lengths
  only. The name and the reason are never logged.
- **No `subject_sha256`.** Two attempts that end on statements are not the same failure by
  that fact. TRE-15 shows why: three different statements; setting a subject would make the
  repeat rule and the stall test read them as one.
- The failure itself is unchanged: its code, cause, `repeats_on_retry`, signature and the
  continuation decision.

### The planner reads it once

`_step_findings` in `route_backend_orchestration.py` shows no finding for a step whose
observation is a standing statement. The statement was not given to the author, so no
finding's code belongs around it. `PlanRevision.context()` already shows a failed step's
observation; it is not changed. `PLAN_REVISION_INSTRUCTIONS` is not changed: the
observation's keys say what each part is.

### The ledger flag counts either form of detail

`_finding_has_detail` (route): the planner's finding for a failed step has detail when the
step has an observation or the finding has a non-empty `detail`. This applies to every failed
step, not only this path: run 24's `finding_without_detail_count` over-counted every
calculation finding whose detail came from the authoring record.

### Other statements that end a step

Every place a step can end on a model's own statement was checked:

| Statement | Ends | Before this fix |
| --- | --- | --- |
| Calculation author `cannot_be_written` (all kinds, including a rule and a statement that named nothing) | The step | No observation: this fix |
| Planner `cannot_be_filled` at a gap | Nothing fails: the held answer is delivered with the gap stated | Closed reason, delivered |
| Answer check returning a finding already corrected | The step | `repeated_correction_finding` already gives the check's reasons as the finding's detail |
| Answer step refusing its calculation inputs | The step | Already an observation (`calculation_inputs_not_single`) |

No other author or reviewer statement ends a step.

## Files

| File | Change |
| --- | --- |
| `functions_orchestration_failures.py` | `AUTHOR_STATEMENT_STANDS` |
| `functions_orchestration_native_results.py` | `STATEMENT_STANDS_BECAUSE`, `author_statement_observation`, `_with_statement_observation`; one block in `_failure` |
| `functions_orchestration_executor.py` | The code in `_recorded_observation_codes()` |
| `route_backend_orchestration.py` | `_step_findings`, `_finding_has_detail`, the ledger flag in `_revise_failed_plan` |
| `functional_tests/test_orchestration_run24_author_statement.py` | New |
| `functional_tests/fixtures/orchestration_run24_author_statement_cases.json` | TRE-15 turn 1, scrubbed |
| `docs/explanation/features/ORCHESTRATION_PLAN_REVISION.md`, `ORCHESTRATION_TURN_LEDGER.md`, `MULTI_FILE_TABULAR_CALCULATIONS.md` | The observation, the flag |

## Testing

`test_orchestration_run24_author_statement.py`:

- every kind the judge lets stand has its `server_check`, and the judge lets exactly those
  stand; bounds on the name and the reason; nothing of the author's text in the log or the
  ledger;
- the failure, its signature and the continuation decision are the same with and without the
  observation;
- the step record keeps the observation;
- **proof on saved data:** TRE-15 turn 1 attempt 2, rebuilt from the saved step rows and
  authoring record (ids, questions and reasons replaced; each reason paraphrased with its
  saved length kept). The revision context's failed step is exactly the expected one: the
  saved failure and the statement as the observation, shown once, with no finding around it.
  The same rows without the observation give the old shape: the reason under
  `relational_column_missing`;
- across the three attempts the planner is shown three different statements;
- the ledger flag, and a revision whose ledger records `detail: true` and a
  `finding_without_detail_count` of 0.

## What would shorten it (not in this fix)

TRE-15 turn 1 spent 3 attempts and 14 author calls finding, one at a time, three things a
single calculation could not do. Each time the author stated only the first blocker it met.
What the rows suggest:

- **The author states every blocker it finds in one reply.** `cannot_be_written` takes one
  kind and one name. A list of statements, each judged as today, would have given the
  planner all three on attempt 1.
- **Or the author computes what it can and states the rest.** The rule kind already works
  this way (`rules_not_defined`): the program computes everything else and the answer states
  the gap. Extending that to an operation the schema lacks and a missing column would have
  let attempt 1 complete with three stated gaps.

Either is a change to the author's contract, its judge and its goldens, and needs its own
design.

## Validation

- **Not yet measured:** the measure for the next run is that no turn takes more than two
  attempts on this path. Given the saved rows, this fix alone is not expected to meet it for a
  question like TRE-15's; the follow-up above is.
- Measured on the next run: `finding_without_detail_count` on turns whose failed calculation
  steps carry an authoring record should be 0.
