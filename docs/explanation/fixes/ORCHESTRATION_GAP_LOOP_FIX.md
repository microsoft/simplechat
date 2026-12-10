# The Planner Decides Whether Another Gather Can Fill a Gap (Run 21, class 1)

Version: 1.0.145
Fixed in: 1.0.145

## Issue

Gather-again held an answer that stated a gap and asked the planner, after the attempt ended,
for a plan that gathered something new. Whether there was anything new to gather was the
server's call, and it was wrong in both directions in test run 21:

- **Futile holds.** OIG-11 turn 1, FAA-02 turn 1 and TRE-14 turn 5 stated gaps in the
  person's own records. The turn could use web search and had not, so the server counted
  the web as something new to gather and held each answer. The planner rightly added no web
  search. Its plan was refused (`no_new_gather_step` for OIG-11 and TRE-14,
  `gather_reads_nothing_new` for FAA-02), the refusal was final, and a second attempt
  delivered the answer the first had already prepared. That took 96 to 275 seconds per turn.
- **A missed hold.** W-09 turn 1 asked for five years of federal deficits. Its one web
  search returned no annual totals for FY 2022 to FY 2025, and the answer said so. The plan
  had read the web once, so the server found nothing new (`nothing_new_to_gather`) and
  delivered the answer at once, although a second, aimed search could have found them.

## Root cause

A server rule decided what a gap needed: "something new" was an unread selected document or
an unused web capability, and another query of a source already read was not new. The
planner's plan was then checked against that rule after its correction allowance was spent,
so a plan the rule did not like was a final refusal, never a finding the planner could act
on. The planner, which had the gap, the plan and what each step returned, was never asked
the actual question: can another gather fill this gap?

## Technical details

### One loop, decided by the planner

`functions_gap_loop.py` (new) holds the loop's rules. It reads no storage and calls no model,
so classic chat's web coverage check can use it later the same way.

1. At the hold point the answer step asks the planner, while it waits
   (`functions_orchestration_composition._gap_step`, `context.gap_decider`). The route gives
   each followed attempt its decider (`route_backend_orchestration._follow_attempt`), which
   runs the planner through the same planning call, checks and bounded correction as every
   plan revision (`_decide_gap`).
2. The planner is given the gap and what each step read and returned
   (`PlanRevision(gap=...)`: `plan_revision.gap`, plus `sources_returned`, `items` and
   `completeness` for each completed step). It replies with exactly one of:
   - a plan that runs a gather step that is not a completed step again, and the answer step
     again; or
   - `{"kind": "cannot_be_filled", "reason": ...}`, with `sources_read_in_full`,
     `not_in_reachable_sources` or `needs_the_person`.
3. "New" means not a repeat: a step whose capability, arguments and inputs are those of a
   completed step reads what was read (`step_definition`). Another query, another source or
   a deeper read is new.
4. A plan that gathers nothing new is a typed finding the planner is given back within its
   correction allowance (`no_new_gather_step`, with `completed_gather_steps` and
   `cannot_be_filled_reasons`), not a final refusal.
5. `cannot_be_filled` delivers the prepared answer at once, from the first attempt. So do a
   planner that gives no accepted plan (`no_plan_accepted`), a spent turn call budget
   (`turn_call_budget`) and a decision that cannot be made (`decision_unavailable`).
6. An accepted plan is saved on the attempt with the round it begins (`gap_round_facts`), and
   the answer is held. The next attempt runs it and carries the round (`gap_round`). A plan
   that adds a capability or a source waits for the person's approval, as every revision does.
7. A later round is asked for only while the round before it returned a source no earlier
   gather of the turn returned, and the gap is still open, within the round limit
   (`returned_new_evidence`; otherwise `no_new_evidence`).
8. Each round records whether its gaps closed: `closed`, `open` or `not_checked`
   (`gap_closure`, on the answer check's report). A gap that was one of the claim check's items
   is found in the next check by what it covers, the request parts and deliverables the round
   saved (`anchors`), not by its id: the claim check numbers its items in the order it lists
   them, and the next attempt's check lists them again.
9. While the planner decides, the answer step's progress line says so.

Kept as they were: `deliverable_missing` and `person_only` gaps never hold; a widened plan
waits for approval; no acting step runs again; and a contradiction is delivered in the note.

### What the decision costs the step

The answer step's own time budget stops while the planner decides
(`context.step_budget_paused`); the run's deadline does not. The step's progress line reads
"Answer prepared; checking whether another search can find what it could not." for that time
(`GAP_DECISION_SUMMARY`). The attempt may hold its answer
only when no step after the answer step runs on its own (`step_after_answer`), because every
step the attempt completes has to have run before the planner reads it.

### Files modified

| File | Change |
| --- | --- |
| `functions_gap_loop.py` | New: reply kinds and reasons, outcomes, step definitions, evidence digests, rounds, what each gap covers (`gap_anchors`) and closure. |
| `functions_orchestration_composition.py` | `_gap_step` and `_ask_about_gap`: ask at the hold point with the progress line, give the decider what each gap covers, record `gap_decision` and `gap_closure`. |
| `functions_orchestration_progress.py` | `gather_again_decision` admits a round's attempt and adds `step_after_answer`; `gap_not_held_reason` takes the gaps only; `gather_again_new` and `nothing_new_to_gather` removed. |
| `functions_orchestration_plan_successor.py` | `PlanRevision(gap=...)`, the gap in what the planner reads, and `no_new_gather_step` inside `check`. `require_gather`, `reads_something_new` and `HELD_ANSWER_RULE` removed. |
| `functions_orchestration_planner.py` | `GAP_REVISION_INSTRUCTIONS`, the `cannot_be_filled` reply and its reason check. |
| `functions_orchestration_plan_editing.py` | Returns the `cannot_be_filled` reply of a revision at a gap. |
| `functions_orchestration_executor.py` | Records what each gather step returned (`gathered`), carries a round's evidence, pauses the step budget. |
| `functions_orchestration_execution.py` | Loads the attempt's `gap_round`. |
| `functions_orchestration_recovery.py` | `accepted_plan_revision(gap=...)`; `prepare_retry` gives the child the round and the parent's evidence. |
| `route_backend_orchestration.py` | `_follow_attempt` and `_decide_gap`. The held-answer branch of the after-attempt revision is removed. |
| `admin_settings_fields.py`, `templates/admin/_panes/chat-orchestration.html`, `functions_settings.py` | The setting's help text and comment describe the planner's decision. |
| `support_menu_config.py` | The 1.0 recovery feature's text, and the docs page built from it, say the planner decides. |

## Where a held answer's time went (run 21)

Measured from the saved turn records, from the moment the answer was held to the end of the
attempt that delivered it:

| Phase | OIG-11 | FAA-02 | TRE-14 |
| --- | --- | --- | --- |
| First attempt ends after the hold | 4.3 s | 2.7 s | 4.9 s |
| Planner: context build | 18.6 s | 8.1 s | 19.7 s |
| Planner: its calls | 10.9 s (1) | 29.4 s (2) | 19.3 s (2) |
| Planner: other | 0.3 s | 0.3 s | 0.5 s |
| Second attempt prepared and started | 32.5 s | 15.7 s | 87.0 s |
| Second attempt reuses its steps and reads the saved check | 52.6 s | 19.5 s | 118.3 s |
| Second attempt ends | 41.0 s | 20.8 s | 25.6 s |
| **Total** | **160.2 s** | **96.5 s** | **275.2 s** |

The planner took 20% of the 532 seconds and the second attempt 78%, which only re-delivered
the prepared answer. The second attempt is gone for all three. What remains is the planner's
decision, made while the answer step waits.

## Validation

### Before and after, on the saved runs

`functional_tests/test_orchestration_gap_loop.py` (17 tests) is built from the four saved
runs (`functional_tests/fixtures/orchestration_gap_loop_cases.json`, every id a placeholder):

| Case | Before (run 21) | After (1.0.145) |
| --- | --- | --- |
| OIG-11 t1 | Held; plan refused `no_new_gather_step`; delivered by attempt 2, 160 s after the hold | The planner's answer-again plan is a finding it is given back; `cannot_be_filled` delivers from attempt 1 |
| FAA-02 t1 | Held; plan refused `gather_reads_nothing_new`; delivered by attempt 2, 96 s after the hold | Another query of the same documents is new and needs no approval; `cannot_be_filled` delivers from attempt 1 |
| TRE-14 t5 | Held; plan refused `no_new_gather_step`; delivered by attempt 2, 275 s after the hold | As OIG-11 |
| W-09 t1 | Delivered at once, `nothing_new_to_gather`, without the FY 2022–25 totals | Asked; an aimed second web search is a new gather inside the approved plan; held for it; the next attempt carries the round, asks again only after new sources, and records the gap closed or open |

Run 21's planner wrote the answer again for OIG-11 and TRE-14; whether it now replies
`cannot_be_filled` or gathers again is its decision, made with the gap in front of it. The
saved runs prove the paths; the next test run through the deployed application measures them.

### Tests

- `test_orchestration_gap_loop.py`: evidence digests and rounds, gap closure, and the four cases
  above, each starting from its saved data. OIG-11's gap is matched to a next check that lists
  its request again as two items in another order: by id it would read `closed`, by what it
  covers it is `open`. The saved step records do not keep the claim items (the check's state
  holds them), so the test numbers OIG-11's request with the server's own numbering
  (`number_answer`). The answer step's progress line is sent before the planner is asked, and
  not when it is not asked (`no_new_evidence`).
- `test_orchestration_gather_again.py`: admission, the decision through the real planning call
  and correction (an answer-again plan, then `cannot_be_filled`; a gather plan saved with its
  round and run by the next attempt), the step budget paused while the planner decides.
- `test_orchestration_gather_again_new_gather.py`: the gather rule (another query is new) and
  the route's decision for each outcome, with its ledger entries; the route saves what each gap
  covers with the round.
- `test_orchestration_gap_kinds.py`, `test_orchestration_stated_gaps_gather_again.py`,
  `test_orchestration_revise_failed_plan_step.py`: updated to the planner's decision.
- `test_orchestration_run13_findings.py`, `test_orchestration_wider_plan_approval.py`: their
  source checks follow the route (the gap decision is a third revision given earlier results;
  the approval wait after a revised plan is unchanged).

### Limitations

- Not measured through the deployed application yet.
- The planner's decision adds its context build and one or two calls (about 30 to 40 seconds
  in run 21) to every turn whose answer states an information gap, including turns that were
  delivered at once before. Those turns no longer wait for a second attempt.
- A plan that gathers with a capability or a source the approved plan does not use still waits
  for the person.
- Classic chat's web coverage check does not use the loop yet.
- With the claim check off, a check that is not a narrative answer's names its requirements
  itself, and a gap is matched by that id. The claim check is on by default.
