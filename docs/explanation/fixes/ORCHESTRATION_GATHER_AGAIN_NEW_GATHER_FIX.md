# Orchestration Gather Again Must Gather Fix

Version: 1.0.96
Fixed in: 1.0.96

> **Partly superseded in 1.0.145.** A plan given for a gap must still gather again, and a
> completed step copied under a new step ID is still not new. The planner is now asked while
> the answer waits, `held_answer` is replaced by `plan_revision.gap`, a plan that gathers
> nothing new is a finding the planner is given back rather than a final refusal, and the
> planner may reply that no gather can fill the gap. See
> [The Planner Decides Whether Another Gather Can Fill a Gap](ORCHESTRATION_GAP_LOOP_FIX.md).

## Issue

Test run 19 ran 100 cases on build 1.0.93 with "Gather again when the answer states a gap" on.
Thirteen first attempts held an answer because its check said the answer stated a gap in what
was gathered. The planner was then asked once for a plan that gathers more.

- **Eleven of the thirteen revised plans gathered nothing new.** Ten reused every gather step
  and only wrote the answer again. One ran its answer step again. Two added a gather step: a
  document search and a web search.
- **Ten of the thirteen answers stated the same gap again.** Each such turn took three to 24
  minutes longer and ended where its first attempt had.
- **The record could not say why the other answers were not held.** 134 answers that stated a
  gap were delivered at once. Each was recorded as `attempt_not_admitted`. Most came from plans
  whose only reads were analyses (`document_analyze`, `tabular_analyze`), which are not gather
  steps. That is correct, but the record could not tell them from a later attempt.

### OWEB-06: a web result taken for the person's own subject

The case's first plan ran a document search, to find where an exercise takes place, and a web
search for the forecast at the same time. The web query could not use what the document search
found, so it returned the forecast for a town the documents never name. The first answer said
no forecast for the exercise area itself was available, and was held.

The revision reused both results and wrote "the forecast for the exercise area" over the town's
forecast. The claim check passed it, because the page does state the forecast figures. Nothing
checked that the town is the exercise area.

## Root Cause

- `_revise_failed_plan` in `route_backend_orchestration.py` accepted any revised plan that passed
  the successor check. The planner was told the stated gaps, but no rule required a plan that
  follows a held answer to gather anything.
- `gather_again_admitted` returned a yes or no. The answer step could not record which of its
  conditions was not met.
- The claim check asked whether a piece supports a claim, never whether a page of the public web
  states it of the same subject the claim names. A web page knows nothing of the person's own
  material, so a claim that ties a web result to something only that material names needs a
  piece that makes the link.

## Technical Details

### Files Modified

- `application/single_app/functions_orchestration_plan_successor.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/functions_orchestration_progress.py`
- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_registry.py`
- `application/single_app/functions_claim_check.py`
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_answer_gathering.py`
- `application/single_app/config.py` (version 1.0.96)
- `functional_tests/test_orchestration_gather_again_new_gather.py` (new)
- `functional_tests/test_orchestration_gather_again.py`
- `functional_tests/test_orchestration_stated_gaps_gather_again.py`
- `functional_tests/test_orchestration_revise_failed_plan_step.py`
- `functional_tests/cosmos_response_boundaries.json` (module digests)
- `docs/explanation/features/ORCHESTRATION_GATHER_AGAIN.md`,
  `docs/explanation/features/ORCHESTRATION_CLAIM_CHECK.md`, `docs/explanation/release_notes.md`

### A plan that follows a held answer must gather again

`PlanRevision` reads which steps of the failed attempt hold an answer: failed rows whose code is
`answer_states_gap` (`held`).

When there is one, what the planner reads gains `held_answer`: those step IDs and the rule, as
typed fields.

- A plan runs next only with a step of role gather that runs now and is not a completed step
  again.
- Without one, the held answer is delivered as it stands and the plan does not run.

`PlanRevision.require_gather(plan)` applies the rule after the plan passes `check`. A step
counts when it meets all of these:

- It is enabled.
- Its role is gather.
- It is not a kept step.
- Its capability, arguments and inputs are not those of a step the attempt completed. A completed
  web search written again under a new step ID reads what was read before, so it does not count.

A plan with no such step is refused with code `plan_revision_invalid` and rule
`no_new_gather_step`. Its feedback lists the held answer's steps and the completed gather steps.
The rule is not part of the planner's correction loop, so it costs no model call. The planner
was told the rule before it wrote, so a plan without a new gather step is its answer that
nothing more can be gathered.

`_revise_failed_plan` calls `require_gather` right after `successor.check`. The refusal takes
the existing path:

1. `plan_revision` is saved on the failed attempt as not accepted, with that code and rule.
2. The turn's ledger records the recovery as `not_accepted` with the code and rule.
3. `can_revise_plan` is then false, so `automatic_continuation` decides a retry with
   `retry_scope: check`.
4. That retry delivers the held answer from its saved check. There is no rewrite and no model
   call.

The log line for the revision adds `held_answer` and `new_gather_step_count`. The line
"No plan gathers more; the held answer is delivered as it stands." adds `revision_code` and
`revision_rule`.

An attempt that holds no answer is not affected: its revision is checked exactly as before.

### The gather-again decision is recorded with its reason

`gather_again_decision(settings, steps, attempt_index=..., followed=...)` returns None when the
attempt may hold an answer. Otherwise it returns the first condition that was not met, in this
order:

| Code | Condition not met |
|------|-------------------|
| `setting_off` | The gather-again setting is off, or the reactive loop or plan revision it needs is off. |
| `not_followed` | Nothing follows this attempt when it ends. |
| `not_first_attempt` | The planner is asked once per turn, after the first attempt. |
| `no_rounds` | No further attempt is allowed. |
| `acting_step` | A step acts outside the conversation or needs the person to start it. |
| `no_gather_step` | The plan has no step of role gather. |

`gather_again_decision` replaces `gather_again_admitted`. Before the answer step runs, the
executor saves the reason on the execution context, and whether the attempt may hold its answer
(no reason).

The answer step's check report records the decision whenever the answer states a gap:

- `gather_again: held` for a held answer.
- `gather_again: delivered` with `gather_again_skipped` for an answer delivered at once. The reason
  is one of the codes above, `not_the_turns_answer` or `retained_final_answer`.

`attempt_not_admitted` is no longer written. The turn's ledger observation (`answer_states_gap`)
carries the same outcome and reason.

### A web page states a claim of what the claim names, or a piece links them

Pages of the public web are named by the capability that produced them. In the registry,
`web_search`, `url_fetch` and `deep_research` have `public_web_results: True`, and
`public_web_capability_ids()` returns them. `adapter_compose` passes the answer step's inputs
that came from those capabilities to the check (`public_results`). It reads them from each
input's producer, never from its content.

An evidence call whose pieces include such a page adds three things:

- `web_pieces`, the names of those pieces.
- `WEB_PIECES_POLICY`, appended to `ASK_POLICY`.
- Two required fields on each verdict:
  - `same_subject` (boolean): whether the page states it of the very place, organization,
    person, event or thing the claim names.
  - `link`: the piece of the call that states that the two are the same, or an empty string.

`normalize_verdicts` reads them by fixed rules:

- A verdict of supports or contradicts on a web piece, with `same_subject` false and no other
  piece as `link`, becomes silent. The page's name is kept as `unlinked`.
- With a link, the verdict stands and records the link.

A claim no other piece holds is then unsupported. Its finding names the `unlinked` pages, and
the answer step is told what that field means when it writes the answer again
(`ANSWER_AGAIN_POLICY`). The check's counts add `web_piece_count` and `unlinked_claim_count`.

Evidence with no page of the web is asked exactly as before, with the same schema, policy and
payload. `CLAIM_CHECK_VERSION` is 6, so a check saved under an earlier version is not reused. The
web pieces are part of the evidence digest only when there are some.

## What Was Left

- **A web search cannot take an earlier step's result as its query.** `web_search` takes only
  `query` and `result_types` as arguments, and its `result_input_kinds` is empty. The planner
  therefore cannot bind a web search to a document search that finds the place to search for.
  Adding that would put text from the person's documents into a public web search. The
  **Allow Conversation Context In Web Searches** setting (1.0.93) promises admins that files and
  documents are never sent either way. Whether a search may carry a fact from a document is a
  product decision. If it is made, it needs:
  - an admin setting,
  - a typed input on the capability,
  - an adapter that writes only that typed fact into the query.

  This change does not make that decision.
- The rule for web pages applies to the claim check, which is on by default. The older check,
  which asks about the whole answer at once, is unchanged.
- When a call's evidence has to be divided, the page and the piece that links it must be asked
  in the same call. Otherwise the link is not seen and the claim is unsupported, which is the
  cautious outcome.
- A revision that runs a new gather step can still state the same gap again. This change makes
  sure each such attempt gathers something new. It does not make the gap close.

## Testing

`functional_tests/test_orchestration_gather_again_new_gather.py` covers:

- the six decision codes and the order they are read in;
- `held_answer` in what the planner reads;
- refusal of a plan that only writes the answer again, of a completed read copied under a new
  step ID, and of a gather step that is turned off;
- acceptance of a plan with a new gather step, with the steps it gathers with recorded;
- no change for an attempt that holds no answer;
- the server step with the real revision: the refusal saved with its code and rule, the turn's
  ledger, and the log fields;
- the decision on the step's report and in the turn's ledger;
- web pages in the claim check: an unlinked page, a linked one, a page about the same subject, a
  contradiction from an unlinked page, evidence with no web page, and the strict reading of the
  new fields;
- which inputs are pages of the public web, by producer.

The existing gather-again, stated-gap and revise-step tests now expect the typed reasons in place
of `attempt_not_admitted`.

## Validation

- Before: a revision after a held answer was accepted whatever it ran. Eleven of thirteen in run
  19 wrote the answer again from the same material, and ten stated the same gap again.
- After: such a revision runs only with a new gather step. Without one, the held answer is
  delivered at once from its saved check.
- Before: every answer that stated a gap and was not held was recorded as `attempt_not_admitted`.
- After: the record names the condition, for example `no_gather_step` for a plan whose only reads
  were analyses.
- Before: a forecast page for a town supported "the forecast for the exercise area".
- After: that claim is unsupported unless a piece states the town is the exercise area, and the
  answer step is told which page stated it of something else.
