# Old Answer Check Removed Fix

**Version:** 1.0.201

## Issue

Two answer checks existed side by side:

- the claim check, which asks about each claim of an answer and sends typed findings back to
  the answer step ([ORCHESTRATION_CLAIM_CHECK.md](../features/ORCHESTRATION_CLAIM_CHECK.md));
- the check made on the whole answer, which sent the request, the contract, all the evidence
  and the answer in one model call and returned one verdict per requirement.

Chat orchestration used the claim check from 1.0.8, unless an administrator had saved
**Check Answers Claim By Claim** off. Saved workflow tasks always used the check made on the
whole answer: their policy never carried the claim check's key.

The check made on the whole answer decided parts of its own report from a requirement's
wording. A passing verdict had to quote the answer. When the quote was not in the answer, the
verdict was still accepted if the requirement's text held one of a list of words: "no",
"not", "without", "avoid" (`_NEGATIVE_REQUIREMENT_MARKERS`), or "concise", "format", "tone",
"style" and others (`_GLOBAL_STYLE_REQUIREMENT_MARKERS`). The answer's first line was then put
in place of the quote. Evidence references named "answer", "candidate" or "response"
(`_SELF_EVIDENCE_REFS`) were dropped. These lists were reachable on every saved workflow task
and on any chat deployment with the setting saved off.

## Root Cause

The claim check was built beside the older check, behind a setting, so that a run could
measure it first (loop proposal, section 6.6). Runs 16 to 23 used it. The older check was not
removed, and saved workflow tasks were never moved onto the claim check, so the word lists
went on deciding whether a workflow task's answer passed.

The project rules allow no word lists that read wording (`CLAUDE.md`, harness rule: typed
findings back to the model, no heuristics, one design with no fallback path).

## Technical Details

### Files Modified

- `application/single_app/functions_task_completeness.py`
  - Removed the check made on the whole answer: `assessment_response_format`,
    `normalize_assessment`, `_resolve_answer_quote`, `_fallback_candidate_quote`,
    `_find_best_candidate_substring`, `_is_negative_or_global_requirement`,
    `_resolve_evidence_refs`, `_evidence_aliases`, `_requirements_changed`, the policy texts
    `CHECK_POLICY` and `STATED_GAPS_CHECK_POLICY`, the word lists, `CLAIM_CHECK_SETTING`,
    `JUDGMENT_FIELDS`, `REQUIREMENT_ASPECTS` and `MET_BY_VALUES`.
  - `completeness_policy` always carries the claim check's key, for every scope.
  - New `answer_again_messages` and `ANSWER_AGAIN_POLICY`: the messages a caller with no answer
    step of its own sends to write an answer again from the check's findings. The request is
    bounded by `MAX_PAYLOAD_BYTES` (`completeness_context_limit`).
  - New `_saved_check`: a check a run saved under the check made on the whole answer. A
    finished one is returned as saved; one still under way is discarded and the check starts
    again from its original answer, claim by claim.
  - `ACTOR_REWRITE` and the `whole_answer` call stage stay, only so saved records still count.
  - The run 14 rule that set aside the check's own information-limits requirement when it
    conflicted with the instruction (`REQUIREMENTS_THAT_YIELD_TO_THE_INSTRUCTION`,
    `requirement_set_aside`) is removed: only the check made on the whole answer could report
    that requirement so. The claim check always marks it satisfied.
- `application/single_app/functions_workflow_runner.py`
  - `_check_workflow_completeness` gives the check the task's instruction as the request
    (`approved_request`) and an `answer_again` that calls the task's own model with
    `answer_again_messages`.
  - A saved check goes on under its own policy only when it was made claim by claim.
  - Every check call, not only the first, may report the model as unavailable for a moment
    (`completeness_checker_unavailable`); before, only `completeness_check` could.
- `application/single_app/functions_orchestration_composition.py`
  - Removed `_saved_check_policy`, the branches that ran only without the claim check, the
    `tokens_read` argument and `IMAGE_PLACED_REPRESENTATION`. Image tokens are always read
    where their author wrote them.
  - Removed the native audit review text the check made on the whole answer was given, and
    that check's JSON-output rule. The claim check's calls carry their own response formats.
- `application/single_app/functions_orchestration_execution.py`: removed the rules for the
  `completeness_check` stage, which no call has any more. A failed or empty reply to one of the
  claim check's calls is handled as every model call's is, as it was before this change.
- `application/single_app/functions_native_audit.py`: removed `NATIVE_AUDIT_REVIEW_POLICY`,
  used only by the check made on the whole answer.
- `application/single_app/functions_settings.py`: `enable_chat_orchestration_claim_check`
  removed from the defaults and added to `RETIRED_SETTING_KEYS`, so a saved value is dropped
  when the settings load.
- `application/single_app/admin_settings_fields.py`,
  `application/single_app/route_frontend_admin_settings.py`,
  `application/single_app/templates/admin/_panes/chat-orchestration.html`: the switch removed.
- `application/single_app/config.py`: version 1.0.201.

### What a workflow task's correction is given

| Field | Content |
| --- | --- |
| `instruction` | `{"approved_request": <the task's instructions>}` |
| `contract` | The task's output contract |
| `evidence` | The task's evidence, as the check was given it |
| `answer` | The answer as it stands |
| `findings` | The check's typed findings: `missing`, `unsupported`, `contradicted`, `does_not_follow` (`FINDING_KINDS`) and `emptied` |

An immutable output (`max_corrections: 0`) is checked and never rewritten, as before.

### Saved checks

Runs saved before 1.0.201 may hold a check made on the whole answer. The policy saved with it
has no claim check key.

| Saved check | What happens |
| --- | --- |
| Finished (`complete`, `incomplete`, `verification_unavailable`) for the same answer | Returned as saved; no model call |
| Under way | Discarded; the check starts again from the original answer, claim by claim |
| For another answer | Ignored, as before |
| Made claim by claim | Goes on from its saved calls, as before |

### Cost of a workflow task's check

Measured with stand-in models on Development's code (1.0.187) and on this change: the same
answer, evidence and verdicts, counting the model calls and the bytes of each request. Three
sizes: small (5 sentences, 1 piece of 2 KB), typical (20 sentences, 5 pieces of 4 KB) and
large (80 sentences, 20 pieces of 10 KB). "Corrected" is an answer with one unsupported
sentence, corrected once.

| Size | Case | Calls before | Calls after | Request bytes before | Request bytes after | Bytes change |
| --- | --- | --- | --- | --- | --- | --- |
| Small | Passes | 1 | 3 | 8,649 | 8,741 | +1.1% |
| Small | Corrected | 3 | 6 | 23,055 | 19,198 | -16.7% |
| Typical | Passes | 1 | 3 | 25,524 | 27,690 | +8.5% |
| Typical | Corrected | 3 | 6 | 73,724 | 74,767 | +1.4% |
| Large | Passes | 1 | 3 | 193,909 | 204,539 | +5.5% |
| Large | Corrected | 3 | 7 | 579,055 | 606,123 | +4.7% |

Totals for the typical task, at one check per user (the bytes are request bytes, about four
per input token):

| Users | Passing: calls before / after | Passing: MB before / after | Corrected: calls before / after | Corrected: MB before / after |
| --- | --- | --- | --- | --- |
| 1 | 1 / 3 | 0.026 / 0.028 | 3 / 6 | 0.074 / 0.075 |
| 10 | 10 / 30 | 0.26 / 0.28 | 30 / 60 | 0.74 / 0.75 |
| 100 | 100 / 300 | 2.6 / 2.8 | 300 / 600 | 7.4 / 7.5 |
| 1,000 | 1,000 / 3,000 | 25.5 / 27.7 | 3,000 / 6,000 | 73.7 / 74.8 |

- Input is about the same: the evidence, which is most of every request, is sent once per
  check either way. The items and labels calls are small.
- Calls double or triple. The labels call and the evidence call each wait on the one before,
  so a check takes longer by about two short model calls. Seconds and tokens through a real
  model are not measured here; the next test run through the application measures them.
- The claim check carries a verdict across a correction for every claim whose wording did not
  change, so the check after a correction asks only about the sentences that changed.
- A large evidence set that a call cannot hold is split by the claim check across up to 24
  evidence calls. The check made on the whole answer failed with `completeness_context_limit`.

## Testing

- `functional_tests/test_task_completeness_claim_check_only.py` (new):
  - every scope's policy is the claim check's;
  - a workflow task's unsupported claim goes back to the task's model with its instruction,
    contract, evidence and typed findings, and the corrected answer passes;
  - a correction request too large for one call is refused;
  - the workflow runner passes the request and `answer_again`;
  - a check saved on the whole answer: finished is returned as saved, under way starts again
    claim by claim, and a check saved claim by claim goes on;
  - no check module tests a lowered text against words, and the removed names are gone;
  - the setting is retired and dropped from saved settings.
- Tests that drove the check made on the whole answer were moved onto the claim check through
  one stand-in (`functional_tests/test_support/claim_check_stand_in.py`), or removed where
  they tested only the removed check.
  - The stand-in answers each of the claim check's calls. A test sets the verdict for every
    claim, or a function of each claim's text, and the answer parts that state a gap and what
    would fill it. The test harness answers claim calls apart from its queued model replies
    (`claim_calls`, `claim_replies`), so a test's model calls count only the answers it writes.
  - Tests of an attempt that fails its check and is continued (server continuation, one
    turn, the turn ledger, settings binding) now fail it by a check that cannot be made: under
    the claim check, what a check finds is delivered with its note.
  - The native audit delivery tests find a forged or false claim contradicted claim by claim.
    A false claim the corrections do not remove is delivered with the note naming it as
    contradicted by a source, never as information the data lacks.
  - Removed, as they tested only the removed check: its report schema and quote rules, the run
    14 set-aside rule, the re-check inside the same run of a check the whole-answer check
    failed, and the rendered-file gap through the whole-answer check (the claim check's
    `deliverable_missing` is covered by its own unit tests).
- 310 test files that touch the changed modules or the test harness were run one process per
  file: all pass. `scripts/check_cosmos_response_boundaries.py` reports no review gaps (the
  module and import digests of the changed modules are carried; no owner body changed).

## Follow-ups

- When the check's model cannot be reached or replies with nothing, a request that supplies its
  own text waits for a retry with its draft saved. The whole-answer check was skipped in that
  case and the draft delivered. Whether a supplied-text draft should be delivered when the
  claim check cannot be made is a product decision, not taken here.

## Impact

- A saved workflow task's answer is checked claim by claim and written again by the task's
  own model from typed findings. No requirement is passed or failed by its wording.
- Administrators no longer see **Check Answers Claim By Claim**. A saved value is dropped on
  load, which changes a saved run's settings fingerprint once, as any administrator save does.
- Log records `sc_answer_quote_chars` and `sc_candidate_chars`, and the rules
  `answer_quote_not_in_candidate` and `answer_quote_missing`, are no longer written.
- What a workflow task, or a chat deployment that had the setting off, now does as chat
  orchestration already did with the claim check on:
  - an answer whose corrections are spent with findings left is delivered with its note, and
    the steps after it run; before, the step failed and they were skipped;
  - a correction cut at its output budget is not used, and the answer it would have replaced is
    delivered with its note; before, the step failed;
  - a request that supplies its own text has its draft held for a retry when the check's model
    cannot be reached or replies with nothing; before, the check made on the whole answer was
    skipped and the draft delivered. A reply that is not a report is still repaired once, and
    the draft is delivered when the repair fails too.
