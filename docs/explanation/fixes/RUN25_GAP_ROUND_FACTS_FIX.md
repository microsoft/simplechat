# Run 25: What the Planner Is Given When an Answer States a Gap

Fixed/Implemented in version: **1.0.253**

## Issue

One turn of test run 25 (OWEB-09) took four attempts and about 34 minutes. The answer said that some
things were not found. The planner was asked whether another gather could find them, chose another
web search three times, and the fourth attempt delivered the answer at the round limit with the gap
still open.

| Round | New search returned | New to the turn | Gap afterwards |
|---|---|---|---|
| 1 | 4 sources | 2 | Open |
| 2 | 4 sources | 1 | Open |
| 3 | 2 sources | 1 | Open |

Most of what was not found was in files the turn had already read in full.

## Root Cause

The planner decides, and it was not given the facts to decide with.

- **One text for 18 statements.** The request was one item, so the answer check returned one gap.
  The planner read the check's report text, which quotes three statements and says "and 15 more".
- **No link from a statement to an input.** The check's verdict on each statement already named the
  input that shows it. That was dropped.
- **No earlier rounds.** A saved round held only itself. The planner did not see that it had already
  searched for this gap, what that returned, or that the gap stayed open.

## Technical Details

### Files modified

- `application/single_app/functions_claim_check.py`
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_gap_loop.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_orchestration_plan_successor.py`
- `application/single_app/functions_orchestration_planner.py`
- `application/single_app/config.py` (version)

### Changes

1. **Statements.** A requirement met by a stated gap has `gap_statements`: every statement, with the
   inputs whose verdicts show it. No question was added to the check. A statement that every input
   was silent on is listed as not attributed.
2. **Reading.** Each input of the answer has a `reading`: `whole`, `partial` or `returned_excerpts`.
   It is read from the closed check its producer recorded on the result. A producer that records
   none gives no reading; nothing is called whole by default.
3. **Rounds.** A saved round carries the rounds before it: the gather steps, the sources each
   returned and how many were new, what became of each gap, and the number of statements by step
   before and after.
4. **The planner's context.** `plan_revision.gap` holds these, and its instructions say what each
   field holds. They do not say what to decide.

The planner's two replies, the round limit, the rule that another round needs new sources, and the
refusal of a plan that gathers nothing new have not changed. The answer check's own calls have not
changed, so a saved check is still used.

## Testing

`functional_tests/test_orchestration_run25_gap_round_facts.py` replays the four saved attempts,
reduced to step ids, codes, counts and verdicts, through the answer step and the planner's context:

- All 18, 11, 10 and 6 statements are given, each with its inputs.
- The second and third decisions hold the rounds before them, with the counts in the table above.
- The gap outcomes and the saved rounds are those run 25 saved, so the same decisions are asked for.
- A reading is never a default, and every check it is read from is one a producer writes.
- The route gives the planner the rounds and saves them with the next.

## Validation

| | Before | After |
|---|---|---|
| Statements given at the first decision | 3 quoted, "and 15 more" | 18 |
| Statements with the input that shows them | 0 | 17 of 18 |
| Known about those inputs | Not given | 13 about files read whole, 4 about one web search's excerpts |
| Earlier rounds given at the third decision | 0 | 2 |

**Whether the planner then stops sooner can only be shown by the next test run.** The test shows what
the planner is given, not what it replies.

## Known Gaps

- **Each round writes the answer again.** The answer step took 360 to 442 seconds in each attempt,
  and the search a round was run for took 26 to 28 seconds. The next attempt starts with no draft and
  checks every statement again. That is a separate change.
- **Statements with no input.** 7 of the 45 statements of the four attempts had no verdict naming an
  input. Attributing them needs another field in the check's reply.
- **Statements are not followed between attempts.** The answer is written again, so only their
  counts by step are compared.
