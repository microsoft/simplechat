# Orchestration Harness Review and Reactive Loop Proposal

**Version: 0.261.458** (review of the code at 0.261.446)

Versions below were renumbered after Development was merged, because Development had used
0.261.448 to 0.261.450 for other work. Deployed builds keep the number they ran under in
telemetry: Phase 2 ran as 0.261.449 and the crash fix as 0.261.450.

Phase 2 was deployed and tested overnight on 17 November 2026. A planning crash that
predates this work ended 18 of 40 requests, so the phases below are not yet measured. The
crash is fixed in 0.261.454: see `../fixes/ORCHESTRATION_PREPARED_RELATE_PLANNING_CRASH_FIX.md`.

Implemented so far:

- Phase 0 (0.261.451): crash diagnostics and the telemetry scorecard. The live-model scenario suite is not built.
- Phase 1 (0.261.452): correction feedback for the prepared tabular calculation path only. See `../fixes/ORCHESTRATION_PROGRAM_CORRECTION_FEEDBACK_FIX.md`.
- Phase 2 (0.261.453): intent patterns and scenario wording removed, prompt sections sent by capability, three plan fields derived, corrections named. Strict structured output moved to Phase 3. See `../fixes/ORCHESTRATION_PLANNER_HEURISTICS_AND_DERIVATION_FIX.md`.

- Fix (0.261.456): a multi-file calculation planned without its preparation step is rejected in planning; the prompt now matches the capability. See `../fixes/ORCHESTRATION_PREPARED_CALCULATION_BINDING_FIX.md`.
- Phase 3, first part (0.261.457, on by default from 0.261.506): progress ledger and one typed step recovery inside a run. Model-chosen recoveries, strict structured output and server-derived bindings are not built. See `ORCHESTRATION_PROGRESS_LEDGER.md`.
- Phase 3, second part (0.261.458, same setting): a failed run is followed by its next attempt without sign-off when that attempt stays inside the approved plan. The successors are the two the server already defined; a plan the model rewrites after a failure is not built.
- Fix (0.261.500, not yet run): dates in calculations, correction loops that follow the author's progress (calculation program and planner), and a larger budget after a reply cut at its limit. See `../fixes/CALCULATION_DATES_AND_RUN_495_FINDINGS_FIX.md`.
- Section 7, build 1 (0.261.501, on by default from 0.261.506, not yet run): the turn ledger, one record of what was done to answer each message. It records and changes no behaviour. See `ORCHESTRATION_TURN_LEDGER.md`.
- Section 7, build 2 (0.261.502, on by default from 0.261.506, not yet run): sources by name. The planning model reads and writes a short label in place of each document ID, a step that names no documents is connected to the selected sources, and a selected source the plan does not read is told to the planner once and then stated on the plan and after the answer, not refused. See `ORCHESTRATION_SOURCES_BY_NAME.md`.
- Section 7, build 3, first part (0.261.503, on by default from 0.261.506, not yet run): one turn across its attempts. A failed attempt the server goes on from says so, its saved message is marked as replaced when the next attempt starts, and the page keeps the turn in progress and ends it with one message. See `ORCHESTRATION_ONE_TURN.md`.
- Next (section 7, not built): the planner revising a plan after a failure, and a call budget for a whole turn chosen from the ledger's first run.

Second test run, 17-18 November 2026 (deployed as 0.261.450, 90 requests): no planning
crashes; 2 requests could not be planned (25 of 181 in the baseline); 1 second-round
correction (15 of 64); 50 of 86 runs completed, 58% against 59%. Failures moved from planning
to execution: 19 at the calculation step, 7 where the answer step refused a partial analysis.

Status: proposal for discussion.

## 1. Evidence

### 1.1 Live telemetry, 9-16 November 2026 (versions 0.261.424 to 0.261.444)

Source: Application Insights for the beta deployment. This is test traffic; the same scenarios repeat across versions.

| Stage | Count |
| --- | --- |
| Requests accepted for planning | 181 |
| Requests that could not be planned | 25 |
| Planner correction rounds | 64 (49 first, 15 second) |
| Runs with a recorded outcome | 138 |
| Runs completed | 82 |
| Runs failed or partial | 54 |

Plan rejections sent back to the planner, by rule:

| Rule | Count |
| --- | --- |
| `relational_spec_invalid` | 14 |
| `unknown_argument` | 13 |
| `selected_documents_missing` | 12 |
| `argument_schema_invalid` | 12 |
| `tabular_complete_policy_required` | 5 |
| `step_shape_invalid` | 4 |
| `outputs_list_required` | 2 |
| `native_query_unsupported`, `plan_step_budget` | 1 each |

Run failures, by cause:

| Cause | Count |
| --- | --- |
| `action_invoke`: `document_action_read_failed` | 22 |
| `tabular_analyze`: `result_invalid` (column missing, schema changed, ambiguous match, empty numeric, bad date, incompatible types) | 16 |
| `compose`: `completeness_incomplete` | 7 |
| Other, one or two each | 9 |

### 1.2 Code findings

- **The plan is compiled once and walked once.** `functions_orchestration_executor.py` states that re-planning is "surfaced, not performed". A failed required step fails the run. `chat_orchestration_max_replans` bounds hints that nothing consumes.
- **The planner must author the whole contract before any data is seen.** One JSON reply carries steps, input bindings, output kinds, deliverables, `final_response` and complete tabular relational specs. Two shared corrections are allowed.
- **Prompt size.** `PLANNER_SYSTEM_PROMPT` is about 31,700 characters. The capability registry source is about 69,000 characters across 24 capabilities. Five workflow instruction blocks and `SOURCE_PLANNING_INSTRUCTIONS` are appended on top.
- **Scenario patches in prompts.** Examples: the ride eating-and-drinking timeline, "call signs", "the first three presidents", "exercise labels and evidence rules" (planner prompt); "dated monetary determination" and "exceedance" (`CALCULATION_ANSWER_INSTRUCTIONS`); "call signs" again (`CONVERSATION_POLICY`); the `query_expression="index == index"` recipe appended inline in `plan_request`.
- **Keyword heuristics in code.** `ACKNOWLEDGMENT_PATTERN`, `TRANSFORMATION_PATTERN`, `CONVERSATION_TARGET_PATTERN` and `EXPLICIT_RETRIEVAL_PATTERN` in `functions_orchestration_planner.py` decide whether retrieval is allowed. `functions_tabular_orchestration.py` and `functions_mixed_source_orchestration.py` hold question keyword lists; whether those run on the orchestration path was not verified.
- **Crashes are not diagnosable.** The catch-all in `route_backend_orchestration.py` (`'[ORCHESTRATION] Planning failed.'`) logs only the exception type, which telemetry redacts to its length, with no traceback and no conversation hash. Conversation `d38474f4` failed this way during validation of the second proposal. The exception was not identified.
- **Tests check contracts.** 223 `test_orchestration*` functional files and 34 V2 orchestration UI files, 26 of which intercept network calls. One opt-in script evaluates a real model, for research selection only.

### 1.3 Not yet examined

- Conversation `61979ec2` (no telemetry under its ID in the 7-day window).
- The conversations as rendered in the UI.
- The Copilot worktree history and its scenario catalog.
- GitHub Copilot SDK source (search summaries only).

## 2. What other harnesses do

| Harness | How work proceeds | Failure handling | Policy |
| --- | --- | --- | --- |
| Microsoft Agent Framework, Magentic | Manager writes a task ledger (facts and plan), then a progress ledger each round: request satisfied, in a loop, progress being made, next speaker, instruction | Stall counter; exceeding it resets and replans. Defaults in the docs sample: 10 rounds, 3 stalls, 2 resets | Optional human plan review on the initial plan and on stall-triggered replans; checkpoints at each superstep, with a Cosmos store |
| OpenClaw | Serialized per-session loop: model call, tool call, result, repeat | Failed tools are reported back to the model through the transcript; bounded retry budget; one native correction for a malformed tool call | `before_tool_call` can block a call; arguments validated against each tool's schema |
| GitHub Copilot SDK | Reactive tool loop in the Copilot CLI; the plan is an editable document | Not examined in source | Pre and post tool hooks, permission handler, `ask_user` tool |

Shared shape: the model chooses one action at a time with real results in view, a tool error is an observation the model can act on, and policy is enforced when a tool is called.

SimpleChat already exceeds these in server-owned authorization, typed retained results, re-checks at run time and durable checkpoints. Those stay.

## 3. Proposal

Keep the framework. Change who decides what, and when.

### 3.1 Principles

1. **The plan is a ledger, not a contract.** The planner states intent-level steps: goal, capability, sources. The user approves that. It carries no bindings, output kinds or tool arguments.
2. **Arguments are authored when the step runs.** The model writes a capability's arguments after earlier results exist, through strict function-calling schemas generated from the registry. A tabular relational spec is written after inspection has returned the real headers.
3. **A failure is an observation.** A typed step error goes back to the model, which may correct the arguments, choose another capability, or ask the user. Bounded by per-step retries, a round limit, a stall limit and the existing time budgets.
4. **Policy is code at call time.** Capability gates, source authorization, approval floors and budgets run as one gate before each step. A revision that adds an effectful capability or a source outside the approved scope pauses for approval, using the existing plan revision store.
5. **The server derives what it can know.** Result bindings (by handle from a server-supplied list), deliverables (from render and image steps that ran), `final_response` (the last compose), and selected-source coverage (reported as an observation before finishing, not as a plan rejection).
6. **No heuristics.** No scenario wording in any prompt, no regular expressions or keyword lists that classify user intent. Capability guidance lives only in that capability's registry descriptor and is sent only when the capability is offered.

### 3.2 Loop

```
plan (ledger) -> approve -> repeat:
    assess   : satisfied? progressing? next step      (progress ledger)
    act      : one capability call, schema-checked    (gate, then adapter)
    observe  : typed result summary or typed error    (retained result handle)
    revise   : update ledger; pause if scope grows
until satisfied, stalled past limit, cancelled or out of budget -> render and report
```

Gather, Reason and Render remain the purposes of steps. The loop decides their order from results.

### 3.3 Phases

| Phase | Change | Targets in the baseline |
| --- | --- | --- |
| 0 | Log traceback, exception class and conversation hash on every catch-all; build a scenario suite that drives the real planner and executor against a live model and reports plan rate, completion rate, corrections and rounds per version | The undiagnosable crash; no behavioural measure today |
| 2 | Server derives the plan fields that have one valid value; corrections name what was wrong; prompt sections sent by offered capability; all scenario text and intent patterns removed; a test fails the build when they return | Not investigated. On 0.261.477 an aggregate met text twice (`numeric_value_is_invalid`, `aggregate_measure`); both were returned to the author and neither prompt completed. A comparison between a number and text or an empty cell ended two more attempts. |
| 3 | Round-based controller with a progress ledger and mid-run plan revision, behind a setting, measured against Phase 0 numbers before becoming default. Per-step arguments through strict structured output; server-derived bindings (both moved here from Phase 2) | Remaining failed and partial runs |
| 4 | Retire validator rules and repair paths the loop made unnecessary | Changed in 0.261.477: the three cardinality checks are returned with the side that repeats. Not exercised by the 0.261.477 run: no join contradicted its cardinality. Open until one does. |

Each phase is accepted on the Phase 0 suite's rates, not on contract tests alone.

### 3.4 Build or adopt

Recommendation: build the loop in the existing engine and borrow the Magentic ledger design. Magentic selects among agents; this harness selects among gated capabilities with retained results, which is where its value lies. Agent Framework workflows remain an option for the saved-workflow engine.

## 4. Open decisions

1. Decided 18 November 2026: a change inside the approved scope continues without sign-off; scope growth, external actions and anything needing confirmation wait for the user.
2. Round, stall and retry limits, and whether administrators can set them.
3. Whether Phase 1 ships before the Phase 0 suite exists.

## 5. Open items

A running list. An item is added when a rerun or a review finds it, and marked closed with
the version that closed it once a rerun confirms the fix. "Fixed" without a confirming rerun
stays open.

Last updated: 29 November 2026, from the 0.261.495 run (96 conversations, 14:00 to 18:30 UTC).
Of 230 turns that recorded an outcome, 195 completed and 35 did not. Ten more requests could
not be planned (item 15). 43 turns had a second or third attempt and 14 of those completed.

How the 35 ended, by the last step that failed: 22 on a calculation (items 2, 17 and 38 to
41), 4 on the answer step, 3 on a file step (item 46), 3 with no failed step recorded, and 1
each on an action (item 45), a document comparison and deep research. 263 findings were
returned to the authors of calculation programs and 140 corrections to the planner.

No run ending raised the error of item 34. Changed in 0.261.500 and not yet run: items 38 to
40 and 42, and the question finding of item 30. See `CALCULATION_DATES_AND_RUN_495_FINDINGS_FIX.md`.

Previous update: 28 November 2026, from the 0.261.490 run (59 conversations, 27 November 21:38
to 28 November 05:43 UTC, in two sittings). Of 167 prompts the harness ran, 135 completed, 30
ended partial and 2 failed (221 runs counting next attempts). Eleven more prompts were refused
at planning, and 11 were answered outside the harness (10 completed, 1 `stream_failed`). The
first sitting completed 97 of 105; the second 38 of 62. The 0.261.482 run had 63 of 79
completed.

How the 32 prompts that did not complete ended: 24 on a calculation (items 2 and 17), 2 on an
answer step whose input did not fit (item 19), 2 on a partial document analysis (item 26), 2 on
an action whose model called no function (item 35), 1 on a composed answer judged incomplete
(item 25) and 1 on a file step that recorded no cause (item 36). All four runs that paused for
a session completed afterwards.

Every run ending on 0.261.490 also raised an error after its answer was saved (item 34).

Changed in 0.261.495 and run on 29 November 2026: items 2, 15, 17, 19, 30, 34, 35 and 36, and
the record of a completeness report with a rejected answer quote. See
`RUN_ENDING_EVENT_AND_RUN_490_FINDINGS_FIX.md`. What that run showed is in each item below.

0.261.476 was written and reviewed as 0.261.474. Development used 0.261.474 and 0.261.475 for
other work before it merged, so it was renumbered.

### 5.1 Open

| # | Item | Found | State |
|---|---|---|---|
| 2 | One tabular scenario does not converge: told three times that an aggregate met a non-numeric value, the author does not correct it, on two attempts. | 0.261.473 rerun | Not investigated. Seen again on 0.261.476: the same aggregate measure met text in two conversations; one completed on its second attempt, one did not. On 0.261.477 a numeric value that is text, empty or boolean was returned 11 times and ended 2 attempts; with a comparison between incompatible types (2) and an empty date (2, item 21) these are the data-fit faults that remain. On 0.261.478 a numeric value that is text was returned 8 times; one attempt was told it three times and ended there, and the prompt ended partial after two attempts. From 0.261.481 the record of a returned finding says where it is and whether it repeats the one the author already held, so the next run shows whether that was one place or three. On 0.261.482 the finding record shows it is one place: in two runs the same aggregate measure at the same step met text, was returned, and was returned again unchanged (`correction_repeated`). A numeric value that is text was returned 13 times and one that is empty or boolean 7 times, of 72 findings; two prompts ended partial on one. On 0.261.490 a numeric value that is text was returned 45 times from an aggregate measure and ended 18 steps, the largest single cause in that run. Changed in 0.261.495: the finding carries the value's kind by the calculation's own reading and, for an aggregate, how many of the measure's values cannot be read, so one stray cell and a column of text are told apart. Not known: whether the author can correct either with the operations it has. On 0.261.495 a numeric value that is text was returned 18 times. The larger cause was a date column read as a number (item 38): the author had no operation that reads a date. |
| 4 | A join whose matches contradict its declared cardinality is not returned to the calculation's author. | 0.261.468 rerun | Changed in 0.261.477: the three cardinality checks are returned with the side that repeats (3 runs on 0.261.476 stopped here). An overlapping effective interval is still refused. Open until a rerun shows it returned and corrected. |
| 5 | An effective-date column must hold `YYYY-MM-DD`; a date written another way is not read as a date. | 0.261.476 review | Known limit. The finding is returned to the author from 0.261.476. From 0.261.500 the same limit applies to date measures, `date_diff` and `date_add`, which read ISO 8601 text with or without a time. Built in 1.0.11: a dataset declares a column's date format (`date_formats`), built from a closed set of elements, and every place a date is read reads that column under it: effective-date joins, comparisons, `date_diff`, `date_add`, minimum and maximum, and cumulative order. The preparation lists the formats that read every cell of a column (`column_values[].date_formats`), as it reports the decimal mark; nothing guesses. A cell the declared format does not read is a finding (`relational_date_format_unread`) with the column, the format and the counts. Open until a run shows a format declared and read. |
| 9 | Three more calculation faults returned to the author (shared column names, datasets that are not the planned documents, a non-date effective value). | 0.261.472 and 0.261.473 reruns | Changed in 0.261.476. Shared column names was returned once and corrected (0.261.476 rerun). The other two have not occurred since. |
| 10 | Eleven functional test files have failures that predate this work, and three more stall or fail the same way on earlier commits (`test_action_credentials_chat_reconstruction.py`, `test_tabular_row_orchestration_scale.py`, `test_orchestration_research_selection.py`). | 0.261.470 to 0.261.476 test runs | Not investigated |
| 11 | Release notes for 0.261.468 to 0.261.476. | | Deferred |
| 12 | A full run of all 30 scenarios. | | Run on 0.261.477 as 28 scenarios: 51 of 62 prompts completed. The two service-now scenarios were left out and have not been run. Run again on 0.261.478: 50 of 61 completed. Run again on 0.261.482: 63 of 79 completed. Run on 0.261.490: 135 of 167. Run on 0.261.495 as 96 cases: 195 of 230 recorded turns completed. |
| 14 | After a calculation's second attempt, compose stops with `result_tabular_calculation_incomplete`, twice, to the round limit. | 0.261.476 rerun (1 conversation) | Not investigated. Not seen on 0.261.477. Logged from 1.0.8: the compose step's failure record names the rule that found the calculation incomplete (`validation_rule`), which of its outputs (`calculation_input`, `outputs_not_produced`), its step, hashed, and its attempt (`producer_step_id_hash`, `calculation_attempt_index`). The next run says which attempt of which calculation left it incomplete. The cause is not changed. |
| 15 | A follow-up is refused at planning with `plan_arguments_invalid` (`tabular_requirement_sources_invalid`). | 0.261.476 rerun (1) | Not investigated. On 0.261.477 one follow-up was refused at planning with `source_binding_required` (`document_sources_required`), and one prompt after three planning tries with `deliverables_invalid` (`available_deliverable_declined`; the first two tries were refused for `invalid_unavailable_reason`). A prompt refused at planning records no execution outcome. Not seen on 0.261.478. On 0.261.490 eleven prompts were refused at planning, eight in the second sitting, under seven rules (`tabular_requirement_sources_incomplete`, `selected_documents_missing`, `tabular_requirement_required` and `prepared_calculation_binding_required` twice each; `step_shape_invalid`, `tabular_requirement_sources_invalid` and a `plan_invalid` with no rule once each). From 0.261.495 the final record says what the earlier attempts were refused for, whether the last repeats the previous, and where it was raised. On 0.261.495 ten requests could not be planned. Eight ended at the third attempt, each on a refusal that differed from the one before (`document_authorization_required`, `document_sources_required` and `selected_documents_missing` twice each; `tabular_requirement_required` and `unknown_argument` once each). One ended at its second attempt on a rule that is not returned for correction (`action_document_reader_required`, item 45), and one when its first reply was cut at its output budget. Changed in 0.261.500 (items 39 and 40). Six of the ten ended on a rule about which documents a step names: section 7.4. |
| 17 | A calculation's author still spends all three calls on program-shape faults (`relational_spec_invalid` for schema, transform or predicate, `relational_source_unused`, `relational_column_missing`), attempt after attempt, to the round limit. The next attempt starts without the last program or its finding. | 0.261.477 run (2 conversations to the round limit, and most second attempts; `relational_column_missing` was returned 12 times and `relational_spec_invalid` 24) | Changed in 0.261.478: the first call of a next attempt is given the previous attempt's last program and its finding. Only the last program is carried. Open until a rerun shows the carried record and fewer repeated findings. On 0.261.478 the program was carried into 11 next attempts: 5 completed and 6 failed again. `relational_spec_invalid` was returned 18 times and `relational_column_missing` 9, of 57 findings. Five prompts still ended partial on a calculation (7 on 0.261.477). On 0.261.482 the program was carried into 13 next attempts: 5 completed and 8 failed again. `relational_spec_invalid` was returned 13 times (4 of them unchanged from the finding the author already held), `relational_column_missing` 12, `relational_match_ambiguous` 9 and `relational_source_unused` 7, of 72 findings. Five prompts ended partial on a calculation. On 0.261.490 a program that failed its schema was returned 46 times, 28 of them repeating the finding the author held, and ended 13 steps: the finding said `schema` and step 0 and nothing else. Changed in 0.261.495: each departure is returned with its keyword, its path, the operation the step names and what the schema allows. Open until a rerun shows fewer repeats. On 0.261.495 the program was carried into 42 next attempts. Of 263 findings, a missing column and a join that contradicted its cardinality were each returned 26 times, a transform that is not valid 22 times, a departure from the schema 31 times (item 41) and an unused source 10 times. 65 calculation steps failed. Changed in 0.261.500: the author is asked while its finding is new (item 39). |
| 19 | The completeness check on a composed answer is unavailable (`completeness_unavailable`), on both attempts. | 0.261.477 run (1 prompt) | Open, and a product decision. Three prompts on 0.261.482, each on both attempts (none on 0.261.478, 1 on 0.261.477). The check's input does not fit the model's input budget (`WorkflowContextBudgetError`; limit known, from the model catalog; 5 or 6 pieces of evidence). Checking again fails the same way and so does the next attempt, which recomposes and meets the same limit. The sizes are still not in telemetry: the counts were logged under names containing `token`, which the telemetry filter treats as a secret and replaces with a present flag. Undecided: whether an answer whose check cannot run is delivered with a note, withheld, or checked against reduced evidence. Decided 25 November 2026: none of the three. The check is to be redesigned so that it does not need all the evidence in one call (section 6); not built. Changed in 0.261.490: the sizes are logged under names telemetry keeps, with how they were counted (`size_estimator`). When a model has no tokenizer known to the application the budget counts UTF-8 bytes as an upper bound, which is several times the token count for ordinary text; whether the three failed checks were counted that way is not known until a run on 0.261.490. On 0.261.490 the sizes are in telemetry. No check failed on its budget; two answer steps did (`result_input_too_large`), both counted in UTF-8 bytes (`utf8_upper_bound`): 1,060,988 and 3,908,035 against an input budget of 903,560 tokens. The installed tokenizer library does not know the model. Changed in 0.261.495: the model catalog declares the tokenizer of 33 OpenAI text models and the budget reads it. The first of those two would fit; the second, about a million tokens, would not, and waits for section 6. Built in 1.0.8 under `enable_chat_orchestration_claim_check`, on by default from 1.0.8: the check asks its evidence in as many calls as it needs and divides a single piece by its structure, and an answer step whose inputs do not fit one call writes from statements gathered from them. `result_input_too_large` remains only for one input that cannot be divided. Not measured. |
| 20 | An action step fails (`step_failed`, `document_action_read_failed`); a next attempt needs confirmation and is not started. | 0.261.477 run (2 prompts) | Partly explained by the existing log. `document_action_read_failed`: the fourth read was refused because the document record's storage revision had changed under a paging cursor (`native_cursor_revision_changed`), with nothing to show the bytes had. Changed in 0.261.478: the cursor is bound to the document, its uploaded version and its bytes, not the record revision. See `NATIVE_INSPECTION_CURSOR_REVISION_FIX.md`. `step_failed`: stopped on the first function call, before any source was read, by a check that did not say which. From 0.261.478 every such stop names its rule (`failure_rule`). Not fixed. On 0.261.478 one action read failed again, not on a cursor: the accessibility report raised a `ValueError` on its first call, 51 ms in, with two documents bound, and logged the class name only. From 0.261.480 that log carries the application frames that raised. No `step_failed` on 0.261.478. On 0.261.482 the same failure twice in one conversation, and the 0.261.480 log names it: the accessibility report was asked for the comments of a Word file together with a non-default `native_section`, a cursor or a worksheet filter, and `get_document_accessibility_payload` refuses that combination with a plain `ValueError`. A plain error ends the step; the neighbouring refusal (comments asked of a format that has none) is typed and is returned to the action's model once for correction before any read. Both prompts failed, and a next attempt needs confirmation. Changed in 0.261.490: the Word refusal is typed, is checked before any read, and is returned to the action's model once with the names of the refused arguments (`WORD_COMMENT_REQUEST_AND_BUDGET_SIZE_TELEMETRY_FIX.md`). Open until a rerun shows it returned and corrected. Still a plain error, and not observed: PDF and PowerPoint inspection refusing a worksheet filter. Not exercised on 0.261.490: all 40 accessibility reads succeeded and no request was refused, so the Word comment correction did not run. |
| 21 | A calculation meets an empty date cell (`date_value_is_empty`): returned to the author once per attempt, on the last call, and not corrected, to the round limit. The first attempt of the same prompt spent its three calls on a missing join key column. | 0.261.477 run (1 prompt, 2 attempts) | Not changed directly. From 0.261.478 the next attempt starts with the program that met the empty cell and that finding (item 17). Same family as item 2. On 0.261.478 an empty date was returned twice; one prompt completed on its second attempt, from the carried program. On 0.261.482 returned 4 times; one prompt completed on its second attempt. |
| 22 | Outside the harness (direct chat), the tabular plugin refuses a selection (`TabularSelectionError`) 177 times in two conversations, 23 to 39 times within one answer, and one of those answers ends `stream_failed`. The event carried no code or operation. | 0.261.477 run | Not investigated. Not harness code. From 0.261.478 the event carries the selection rule, the plugin function and the number of choices offered back. On 0.261.478: 254 refusals in three conversations, each offering back zero choices. The code was dropped by the telemetry allow-list and the operation named a worker closure; both fixed in 0.261.480. On 0.261.482 the fields are there: 243 refusals in three conversations, 142 `table_selection_invalid` and 101 `header_selection_invalid`, across `filter_rows`, `query_tabular_data`, `count_rows`, `search_rows` and `aggregate_column`, each offering back zero choices. The three `stream_failed` answers are a different fault: item 30. |
| 23 | An offer of a next attempt is recorded two or three times for the same run, and again when the conversation is opened later. | 0.261.477 run | Not investigated. Telemetry only as far as seen. Changed in 1.0.19: each record says which path wrote it (`offer_path`: the end of the attempt's stream, a read of the run, or a retry request), with the failed attempt and how long after it ended. The end of the stream records its decision once. A read records it only until that decision is saved on the run, and once per run and answer on each worker. Open until a run shows one record per failed attempt. |
| 24 | A run that fails on the scheduler gets no automatic next attempt, although the server says one is offered: the next attempt is started by a hook bound to the request, which a scheduler failure never reaches. | 0.261.478 run (1 run, offered and never started) | From 0.261.482 a paused run that needs a session ends on its request's worker, so its failure reaches the hook. A run the scheduler resumes and fails is unchanged. On 0.261.482 the one marked run that failed after its pause was followed by its next attempt, as intended. No run failed on the scheduler. Changed in part in 1.0.381: a run the scheduler closes is recorded in its ledger. Built in 1.0.426: the scheduler follows a run it ended, unless the next attempt needs the person or their roles. |
| 25 | A composed answer is judged incomplete (`completeness_incomplete`); checking again does not recover it, on two attempts. | 0.261.478 run (1 prompt) | Not investigated. One of its three inputs had a citation that could not be located. Once on 0.261.482, again on both attempts. Not investigated. From 1.0.8 the claim check is on by default and its findings decide the correction (section 6.4); `Answer check did not pass.` logs which check was made (`checked_by_claims`) and the findings by kind. Not measured. |
| 26 | A document analysis finishes partial on findings the validator refused and its prompt ends `result_partial`. | 0.261.478 run (2 turns in 1 conversation; 4 partial analyses in the run) | Not investigated. The compose step accepted the partial input and the answer was delivered as partial. Three prompts on 0.261.482 (5 partial analyses in the run), each with every source read and one candidate unresolved. Not investigated. Two prompts on 0.261.490 (10 partial analyses in the run). Logged from 1.0.8: `[DOCUMENT_ANALYSIS] Final findings validated` counts the sources assigned and read and the findings the validator refused, by the rule that refused them (`refused_rule_<code>_count`). A stated gap and an adjudicated issue are not counted. The cause is not changed. |
| 27 | An invalid date in the column a cumulative sum is ordered by ended the run with two authoring calls unused: the finding was not one returned to the author. | 0.261.478 run (1 prompt) | Changed in 0.261.481: returned to the author, like the effective-date column. Open until a rerun shows it returned. Not seen on 0.261.482. |
| 28 | A paused run that needs a session is continued only by the worker of the request that started it. If that worker is lost during the pause (a restart, a deploy, a scale event), nothing continues the run and it is closed at its deadline as `run_timeout`. The continuation also uses the identity captured when the run started, so a role removed during the pause is not seen. | 0.261.482 design (not observed in a run; how often a restart lands inside a pause is not measured) | Not built, by decision: wait for a rerun to show the 0.261.482 continuation working first. The follow-up is a signed-in continue route the browser calls for its own paused run, which continues it with the session as it is at that moment. It needs a new route (ownership check, refusal of a run already claimed, no two continuations at once) and a client change in `application/v2_ui`, which is a separate build. The waits for credentials and for the user's answer are already continued this way and are the pattern to follow. On 0.261.482 no worker was lost during a pause. Built in 1.0.19. The run read says when no lease is live and nothing has written such a run for 60 seconds (`session_continuation`). The run's own page then calls `POST /api/v2/orchestration/runs/<run_id>/continue`. The route checks ownership and claims the run as every continuation does, so a held or already claimed run is refused and no two continuations run at once. It continues the run with the session as it is at that moment. The scheduler still never makes these attempts (item 83). Not measured: how often a worker is lost during a pause. From 1.0.381 the chat run of a workflow task is continued by the workflow's own worker, which holds the roles its results need, so it does not depend on a page. |
| 29 | An answer was published and then not found when read back to confirm it (`message_not_saved`, a Cosmos not-found on the read that follows the publish in `_finalize`). The run failed with its answer composed, and no next attempt is offered for this failure. | 0.261.482 run (1 prompt) | Not explained. The storage calls of that second are not in the sampled dependency telemetry. Not seen in earlier runs. Changed in 1.0.9: a read that does not confirm the answer is logged with which read it was, how it ended, its status code, the time since the publish, how the publish ended (which try saved it, create or replace, whether the store acknowledged it and whether its reply held the message) and the attempt. Open until a run records one. |
| 30 | Outside the harness, an agent answer ends `stream_failed` when the agent calls the ask-the-user function: it raises `UserInputError` ("could not be continued") and the stream ends with no content. | 0.261.482 run (3 answers in 2 conversations) | Not investigated. Not harness code. Once on 0.261.490. No question was opened successfully in the five days of telemetry read. Every refusal raises the same message and its code was not logged, so the condition is not known. From 0.261.495 each refusal names its rule and is logged once with how the run stood (mode, resumed, depth, whether the continuation and the request allow a question), and a question offered, opened or answered is logged too, so the next occurrence says which condition and whether the run ever had the state it reads. One candidate, not verified: a kernel that holds the function is used by a later run that may not ask; the offer record says whether a kernel already held it. Also from 0.261.495, by principle 3: a fault in the specification itself (not JSON, a requested schema outside the flat-object restriction, a choice hint its field does not allow) is returned to the model as the function's result, with its rule and position, up to twice in one invocation; the model can then ask again. Refusals about the run's state or the saved request still end the answer. Whether a faulty specification is what refused the questions in the run is not known. On 0.261.495 it is known: the function was offered 20 times and called 5 times, all five specifications had no fields (`fields_missing`), each was returned once, no model called again and no question opened. No answer ended `stream_failed` on it. The kernel candidate is ruled out: no offer found the function already present. Changed in 0.261.500: the finding says where the fields belong and what kind of value was there instead, and the same kinds are logged. Open until a question opens. |
| 31 | Outside the harness, a background spreadsheet export fails on start: its caller passes `semantic_checkpoint_run` to `_generate_and_checkpoint_batch_window_entries`, which does not take it (`TypeError`). | 0.261.482 run (1 export) | Changed in 0.261.490: the keyword is removed; the function already takes the run as its first argument and uses it. Checked by reading every call an application module makes to its own functions (`test_module_call_signatures.py`), not by running an export; open until one runs. Not changed: the other branch calls `_generate_batch_window_entries` without the run that parameter was added for, so it builds its semantic checkpoint context from no run. The one existing test of the function (`test_phase_five_completion_driven_checkpointing_commits_fast_batch_before_straggler`, in a file listed under item 10) fails before and after this change: its loader lacks a helper the function calls and its stand-in generator takes fewer arguments than the function passes. Not harness code. On 0.261.490 forty background exports started and none raised the error; 38 checkpointed a batch. Closed by that run for the call; the other branch is unchanged. |
| 32 | The planner's first proposal leaves out a document the user selected (`selected_documents_missing`), 17 times in the run, each corrected on the second call. | 0.261.482 run | Not investigated. It costs one planner call each time and no prompt failed on it. One prompt was refused at planning after three different corrections (`native_query_unsupported`, `relational_spec_invalid`, `document_sources_required`). On 0.261.495 it was 78 of the 140 corrections, as common in turns with one to three documents selected (26 of 71) as with twenty, and two requests ended on it at the third attempt. Section 7.4 makes it an observation, as principle 5 says. |
| 33 | The answer step, its completeness check and its corrections each need all the evidence in one model call. The check is the first to fail (item 19) because it is the answer step's input plus the answer. | 0.261.482 run and code review, 25 November 2026 | Design recorded in section 6: the check judges each claim, corrections work from findings, and the answer step writes from evidence in as many calls as it needs. Not built. Follows the run on 0.261.490, which gives the sizes. The 0.261.490 run answered the estimator question: sizes were counted in bytes (item 19). The check is built in 1.0.4 behind `enable_chat_orchestration_claim_check`, off by default and not measured (6.3). Corrections from findings (6.4) and the answer step (6.5) are not built. Built in 1.0.8 under the same setting, which is on by default from 1.0.8 by the project owner's decision: corrections from findings (6.4), verdicts carried across an edit, every part of the answer accounted for (6.7, decision 2), and the answer step in as many calls as its inputs need (6.5). Not measured. Described, with the decisions of 6.7, in [ORCHESTRATION_CLAIM_CHECK.md](ORCHESTRATION_CLAIM_CHECK.md). |
| 34 | An error raised after a run is closed is reported to the run's client as a failed run whose message was not saved, although the saved record says completed. On 0.261.490 that turned one missing argument of the final event into a failure sent for every run ending (225 of 225): the answer model's metadata gained `model_scope_type` and `model_scope_id`, which the event did not take. | 0.261.490 run | The argument is fixed in 0.261.495, with a test that ties the metadata's fields to the event's arguments. Open until a rerun shows no such record. Not changed: `_finish` still tells the client a closed run failed when anything after the close raises. What a browser showed was read from the code, not observed. Confirmed on 0.261.495 for the argument: none of 292 run endings raised it (5.2). Open for `_finish`. Changed in 1.0.9: the final event is built from the record as the close saves it, before the close, and the three writes after the close (the outcome log, the question's status, a retried question's state) are guarded and logged with their stage (`outcome_log`, `question_settle`, `retry_attempt_state`). An error between the publish and the close still ends the run as failed. Changed in 1.0.28: the three steps between the publish and the close (refreshing the conversation, mirroring the answer to a shared conversation, reporting token usage) are guarded and logged with their stage (`conversation_touch`, `shared_thread_mirror`, `usage_report`), and the client is told the saved outcome. |
| 35 | An action's model replies once, in prose, and starts no function call; the step ends `action_results_missing` and its next attempt needs confirmation. | 0.261.490 run (2 prompts, one conversation, 10 bound documents) | Changed in 0.261.495: the reply is returned to the action's model once as a typed finding with the functions it was offered. A second reply without a call ends the step. Open until a rerun. On 0.261.495 the reply was returned once, in one run; the model again made no call and the step ended `action_results_missing` (item 45). |
| 36 | A file step ends `step_failed` with no record of why: a render attempt reports itself, a step that fails before one reports nothing. | 0.261.490 run (1 prompt, 2 attempts) | From 0.261.495 the step owner logs the output's code, the error's type and code and whether an output existed. The cause of the one in the run is not known. On 0.261.495 seven file steps failed and each recorded its cause (item 46). |
| 37 | A model the catalog declares no tokenizer for is still counted in UTF-8 bytes: every non-OpenAI model and `gpt-chat-latest`. The context-usage counter looks up its own encoding and does not read the catalog. | 0.261.495 review | Not changed. No encoding is declared without a first-party source naming it. |
| 38 | A date column can only be compared. A minimum, maximum or sum over one is refused as not a number (29 findings), arithmetic on one is refused (6), and a comparison reads the calendar day only. 31 steps, 20 of which failed: the largest single cause of failed calculations in the run. | 0.261.495 run | Changed in 0.261.500: a minimum or maximum measure declares `value_type` `date` or `datetime`; `date_diff` and `date_add`; a comparison takes `value_type` `datetime`. Only ISO 8601 text is read (item 5). Open until a rerun. |
| 39 | Every correction loop counts calls. The calculation's author was stopped at three calls in 48 steps where no finding repeated the one before it. Eight of the ten requests that could not be planned ended on a third refusal that differed from the second. No author that was given the same finding twice went on to succeed. | 0.261.495 run | Changed in 0.261.500 for the calculation program and the planner: the author is asked again while its finding is new, to a ceiling of six calls (`functions_orchestration_correction.py`). The other loops still count. Section 7.3 makes it one rule for the turn. Open until a rerun. |
| 40 | A reply cut at its output budget is asked for again on the same budget: 17 replies in 12 calculation steps, and all 12 failed. One planner reply cut on its first call ended planning. | 0.261.495 run | Changed in 0.261.500: the next call has twice the budget, up to the model's declared output limit. A response length configured on the model is not exceeded. Open until a rerun. Not known: whether the deployed model has a configured response length. |
| 41 | A calculation program departs from its schema: 31 findings (15 a required property, 8 a property the schema does not define, 8 an array longer than allowed). The schema is sent in the request and not enforced by the endpoint, and the expression grammar is text. | 0.261.495 run | Not changed. From 0.261.500 the record says which part of the program (`native_schema_path`), so the next run shows which arrays are too short. Strict output is principle 2 and waits for a check of what the deployed endpoint accepts. |
| 42 | Messages typed while a question is open are not sent: three in one conversation, with no admission and no error on the server. The question came from the request resolution step. | 0.261.495 run (1 conversation) | Cause not established. The page stops a send while it believes a response is in progress, and did so without a word. Changed in 0.261.500: the composer says why a send is refused. Not reproduced. |
| 43 | After a failed attempt the page shows its failure message and a Stop button, and a second failure message when the next attempt fails. | 0.261.495 run (5 cases reported; 43 turns had a next attempt) | By design today. Section 7.5, first part. |
| 44 | The composer shows fewer selected sources after a turn (21 to 7, 34 to 27). The server received the same number on every turn of all 55 conversations with more than one turn. | 0.261.495 run | Not traced. Page only. |
| 45 | An action step is planned for a request about files only. One run bound ten documents to an action whose model made no function call twice (item 35). Two requests could not be planned on an action step's document rules. | 0.261.495 run | Not investigated: the plans are not in the logs. Section 7.5, items 5 and 7. From 1.0.19 each accepted plan is logged once (`plan_accepted`). The record gives each step's capability with its documents, tables, earlier results, actions and step inputs as counts (`step_shapes`). Open until a run shows which plans put an action step on a request about files only. |
| 46 | File steps: two Word files refused as invalid data and one PowerPoint file not found after rendering. Four more had no input because the calculation before them failed. | 0.261.495 run | The three render failures are not traced. Changed in 1.0.9: a refused render's attempt and its failed step's record carry the rule, where it is and the measurements, and the attempt also the format and the renderer's own code (`renderer_code`). A file not found after it was staged says whether its file or its message was missing (`staging_check`). The failures of 0.261.495 and 0.261.555 cannot be traced after the fact; the next ones can. |
| 47 | Answers with wrong or unexpected content: stale shelter and bed counts, "yesterday" read as another day, a debt split, the person's first name. | 0.261.495 run, reported by the test session | Not traceable from logs that hold no content. Section 7.3, item 6 (the export). |
| 48 | A calculation step ends as "told twice" on a finding that said nothing specific. `relational_source_unused` did not name the dataset, so two different omissions were one finding; and each call to the author carried only the latest finding, so a correction could undo an earlier one. | 0.261.508 run (15 of 31 ended calculation steps, 9 on this finding) | Changed in 0.261.509: the finding names the datasets, and the author is given every finding of its step and of the previous attempt. Open until a rerun shows the count. |
| 49 | A join declared `unmatched: error` ends its calculation on the first unmatched row; the finding is not returned. | 0.261.508 run (4 turns, 2 cases that had passed) | Changed in 0.261.509: returned with the side, the counts and the key columns. |
| 50 | One calculation must read every table its step is given, and at planning every selected table must be in the requirement. A single program over eight to ten tables is the largest group of failures in every run. | 0.261.508 run (12 turns ended `calculation_program_invalid`) | Changed in 0.261.510: the author is told once; a program that still leaves a table unread runs and its coverage reports it (`sources_not_read`). Open until a rerun shows the count, and whether any answer needed a table it did not read. |
| 51 | The answer check reads the answer after the server replaced a chart token with its chart, and fails it for not placing the token. | 0.261.508 run (2 turns, both attempts) | Changed in 0.261.509: the check and its corrections read the token. Image tokens follow the same mechanism and are not changed. Changed in 1.0.8, under `enable_chat_orchestration_claim_check`: the check made claim by claim and its corrections read each image token where its author wrote it, and are told that the server places the image there when the answer is delivered. With the setting off the check reads the images placed, as before. |
| 52 | Rows bound to Word comments are refused as "The declared output format is invalid", and the same rows come back. | 0.261.502 and 0.261.508 runs (1 case, both) | Changed in 0.261.509: the rule the rows broke is stated. |
| 53 | A file render refused for its content (`layout_overflow` for a PDF, `invalid_data` for a Word file) is run again unchanged by a second attempt. | 0.261.508 run (2 turns, 10 to 12 minutes each) | Changed in 0.261.509: no second attempt. The refusal still does not go back to the author of the content, as it does for a slide deck at preparation. Section 7.5, second part. Changed in 1.0.9: content prepared for a Word or PDF file is rendered with the file step's own request when it is written, and a refusal goes back to its author with the format, the rule, the place and the measurements, for the same bounded correction a slide deck gets (`enable_chat_orchestration_file_content_check`, on by default). Content still refused once the correction is spent is kept and refused by its file step under the same rule. Examined in 1.0.18 for a report written by a document analysis or comparison (its optional `report` output): no correction can return a refusal to its author. An analysis report is assembled by the server from the saved findings, with no model call, and the analysis's one correction may not change a value; a comparison report is the text of one model call, made once. So it is not checked when it is written. It is kept and refused by its file step, and the failed file step's record names the capability that wrote its content (`producer_capability_id`). |
| 54 | A rendered file takes two to four minutes; most of the time is in checks around the render. | 0.261.508 run (a 45 KB deck: 250 s) | Not traced. Changed in 1.0.9: the render attempt's record holds each phase (`source_open`; `render` and inside it `source_read`, `diagrams`, `content_check`, `layout`, `layout_check` and `write`; `verify`, `intent`, `stage`, `reconcile`, `commit`), the time of the checks around the render (`claim_checks`, `source_checks`), the file's format, size and counts. Not measured until the next run. |
| 55 | An answer the check finds incomplete is withheld, with every file that depends on it. | 0.261.508 run (1 turn: table rows not individually cited, and the correction call failed) | Changed in 0.261.510: delivered with the unmet requirements stated when they are only `missing` or `uncertain`. `unsupported`, `conflicting` and a failed format still withhold it. Open until a rerun. |
| 56 | The web search model's rate limit ends a deep research step, on both attempts within a minute. | 0.261.502 and 0.261.508 runs (1 turn each) | Not harness code: the deployment's quota. The second attempt starts while the limit still applies. |
| 57 | "Selected sources this answer did not use" lists files the answer cites. A follow-up that reads an earlier result counts only the documents its own steps read, not the documents that result was made from. | 0.261.508 run (7 cases reported; confirmed on one saved plan) | Not changed. The lineage of the earlier result holds its source documents; they are to be counted as used. |
| 58 | A calculation's author is told one fault a call, has six calls, and is not given some faults at all. | 0.261.510 run (216 findings over 73 steps; 13 steps at six calls with a new finding; 3 on a finding not returned) | Changed in 0.261.514: every fault of a pass, every located fault returned, the turn's call budget in place of six. Open until a rerun. |
| 59 | A program passes every check and does not answer the question. Nothing after the calculation can tell. | 0.261.510 run (1 wrong answer: no value in the column the question was about) | Changed in 0.261.514: the author reads a profile of the result before it is kept. Open until a rerun shows whether it corrects, and whether it harms a correct program. |
| 60 | A reply cut at its output budget ends the composer, a document comparison or an answer correction. | 0.261.510 run (3 turns, and 3 failed corrections) | Changed in 0.261.514: asked again with a larger budget where the model is called. |
| 61 | A request is planned and run beside an attempt of the turn before it. | 0.261.510 run (1 turn lost, 1 run left `approved`) | Changed in 0.261.514: the page waits while the server says the turn goes on; the server refuses the request (`turn_in_progress`). A queue is not built. Built in 1.0.3 on the page: a refused request is sent again when the turn before it has finished, for up to 20 minutes. Nothing is held on the server. |
| 62 | A reader of run history fails on a checkpoint a retry inherited. | 0.261.510 run (1 conversation, run list 500) | Fixed in 0.261.514. |
| 63 | The request resolver asks the person which source to use when an action could answer. | 0.261.510 run (1 case, in 4 seconds) | Changed in 0.261.514: the resolver's question goes to the planner as an open question, and the planner asks it or plans the work. Open until a rerun. |
| 64 | A document analysis that is partial has no `records` output, and a plan that declared one fails the step. | 0.261.510 run (1 turn, both attempts) | Changed in 0.261.524: an analysis is not partial for findings the evidence check left out, and one with no projection gives its findings as `records` where the plan declared them. Open until a rerun. |
| 65 | The calculation author's reply is not constrained to the program schema. | 0.261.510 run (23 schema findings) | Not changed. The schema as written is not accepted by strict structured output; to be tried in a run. |
| 66 | A calculation's author is told a number could not be read, and not which field, which column or how many rows. Every failed authoring step ends on a finding already given. | 0.261.514 run (88 steps, 59 accepted; 29 ended `repeated`; this finding 83 of 345) | Changed in 0.261.524: the field, its type, its columns, the operand and the row counts are returned; an empty cell is no value in every program (arithmetic gives no value, aggregates leave it out, the coverage counts it), and a column's decimal mark is read from the whole column. Changed in 1.0.11: a reading the program declares that contradicts the column's established reading (a decimal comma over a column a decimal point reads, or a measure's or a comparison's value type of another kind than the column's) is a finding (`relational_reading_contradicted`) with the column, the established reading and the declared one; a column that reads correctly either way stays the program's to declare. Open until a rerun. |
| 67 | Two turns of one conversation give two figures for the same thing. Each calculation is authored from nothing. | 0.261.514 run, reported by the test session | Changed in 0.261.524: the author is given up to three programs accepted earlier in the conversation over the same sources. The planner is told what each earlier result is, so a later turn can read it instead of calculating again. Two conversations asked the same question share the table reading and nothing else. Open until a rerun. |
| 68 | An analysis that read every source is partial because the evidence check left findings out. | 0.261.514 run (117 proposed, 99 kept, in one analysis) | Changed in 0.261.524: left-out findings are adjudication; the analysis is valid and they are not listed. |
| 69 | A step that reads only a composed result is required to declare the tables behind it, and its composer then fails on them. | 0.261.514 run (1 turn, both attempts, `result_tabular_sources_incomplete`) | Changed in 0.261.524: the rule stops at a compose step; the requirement is removed; the failure is not started again. |
| 70 | A file commit loses its lease, is refused as a conflict with the file written, and the run waits to its deadline. | 0.261.514 run (1 turn: 95 s commit, 49 minutes waiting) | Changed in 0.261.524: the commit renews its lease first. A bound on the wait itself is not built, and the log does not say what a waiting run waits on. Built in 1.0.19. A file that is due for an attempt, and that nothing claims for two of its leases (240 seconds), fails with `output_wait_limit`. Its step fails with that typed code, and the planner's revision is given it. A file with a live lease or a retry still to come is not limited, and the run's deadline still comes first. What a waiting run waits on is logged when the step starts waiting and when the limit is reached: the file's hashed key, since when, who holds the claim of its attempt, and the attempt. |
| 71 | The derived tabular requirement (0.261.514) does not apply. | 0.261.514 run (13 planner corrections for `tabular_requirement_sources_invalid`) | Cause not established. One case fixed in 0.261.524 (item 69); the refusal now logs the counts that tell the cases apart. |
| 72 | The approval card shows its controls in the middle of a turn the server is running. | 0.261.514 run (2 reported) | Changed in 0.261.524: hidden while the saved question says planning or running. |
| 73 | New log fields reach the log as a length only. | 0.261.514 run (`refusal_kind`, `review_outcome` and four more) | Fixed in 0.261.524. |
| 74 | The server step that asks the planner for a revised plan after a failed attempt (`_revise_failed_plan`) has no test of its own. | 0.261.552 review | Open. The end-to-end test covers the function the step calls (`build_plan_edit_outcome` with action `revise`), the check, and the next attempt on the real services. The step itself runs for the first time in the next run through the application. It ran 29 times in the run on 0.261.555. Closed in 1.0.3: `test_orchestration_revise_failed_plan_step.py` runs the step with an accepted plan, a plan that cannot be prepared, a refused plan, an unexpected error and a failed save. |
| 75 | A revised plan wider than the approved one, by a capability or a source, is refused. Pausing the turn for the person's approval of it is not built (section 7.5, item 6; decision 1 of section 4). | 0.261.552 review | Open. Not built. Built in 1.0.3 for a capability and a source: the planner is told once, a plan that still adds to the approved one is saved with what it adds, the server never starts it, and the person starts it from the notice under the reply. A step that acts outside the conversation is still refused. See `ORCHESTRATION_PLANNED_WORK_1_0_3.md`. |
| 76 | A question whose plan the person approved by hand keeps `awaiting_review` as its saved planning status after its run ends. | 0.261.552 review | Open. Left out of 0.261.552 on purpose: that status also decides whether the question may be planned again, so that rule has to be looked at first. The question's row is read from the run and is right.  Built in 1.0.3: the question is marked running when its run is prepared for execution, and the run's end is then settled on it. After the run has started the plan is no longer one to review. |
| 77 | A step asks whether its run was stopped inside its loops, and each question reads the conversation and the run record. The calculation engine asks on every row. | 0.261.552 run (1 turn failed three times on the engine's time limit over 300 rows; about 330 reads a second for one run) | Changed in 0.261.553: inside the engine's loop over rows the check reads the run at most once a second; between pieces of work it is still asked every time. Open until a rerun shows the time of each program run, which is now logged. |
| 78 | What each earlier result is, and its documents, are not given to a plan that is revised or edited. | 0.261.552 run (1 revision refused `producer_not_found`; 1 reply listed a used file as not used) | Changed in 0.261.553: worked out again from the conversation's runs for the results the turn holds. |
| 79 | The answer check holds one step to another step's deliverable, and to where an internal image token was written. Its reason is quoted in the reply. | 0.261.552 run (1 turn, both attempts; 2 replies) | Changed in 0.261.553: the check is given the plan's division of the work and what the answer holds in place of a token; the reply states what was asked for. The check by claims (section 6) is still not built. |
| 80 | An action call that returns an error is a completed step with no finding, and an action is chosen by an opaque reference. | 0.261.552 run (2 turns) | Partly changed in 0.261.553: actions are named `act:N` to the planner, a refused argument is a finding the action may correct, and every call is logged. Decided 3 December 2026 and built in 0.261.553: a step whose every call failed now fails, and a step of an action whose functions only read (`READ_ONLY_ACTION_TYPES`, the action's stored type) runs again without confirmation. One type is listed; others are added as their plugins are read. |
| 81 | Nothing judges whether what a gather step returned is enough before the answer is written. | 0.261.552 run (1 web research step: one search, one source) | Built in 0.261.555 behind `enable_chat_orchestration_gather_again` (off by default until 1.0.4, on from 1.0.4), as a judgment after the answer: the answer check says which requirements the answer met only by stating a gap, the answer is held, and the planner is asked once for a plan that gathers more. Not measured. A judgment before the answer is written is still not built. See `ORCHESTRATION_GATHER_AGAIN.md`. |
| 82 | One check of a retained result reads the conversation and the run four times for every result it was prepared from, and a file render makes each check twice. | 0.261.553 run (14.2 million database calls in four hours; one conversation document read 702,839 times; median file render 115 seconds) | Changed in 0.261.554: a check reads each document once, the second check is gone, and a read in progress checks between sections at most once in five seconds. Open until a rerun shows the checks each render makes, which is now logged. |
| 83 | The next attempt at a file is made by the scheduler, which has no signed-in session, and a paused run with only files left is not deferred to its request. | 0.261.553 run (4 turns lost every file to `output_sign_in_required`) | Changed in 0.261.554: the run that owns the step makes the attempt for a file whose results need the session; the scheduler leaves those files and those runs alone; an interrupted attempt is reported as interrupted. From 1.0.381 a workflow's worker makes the attempt for its own chat run, and a run past its deadline is closed even when its files need the session. |
| 84 | A failed attempt the server decided to follow, and then could not prepare, holds new requests and the page for the start grace. | 0.261.553 run (1 request refused, 2 pages left on Stop) | Changed in 0.261.554: the preparation is tried again after a concurrent write, and the end of the turn is recorded on the attempt. |
| 85 | A datetime minimum or maximum is rewritten in one text form and no longer equals its cell; a join that pairs no row is not said to the author. | 0.261.553 run (1 wrong answer) | Changed in 0.261.554. |
| 86 | The calculation's author has no reply for "no program can compute this", and the engine cannot split a cell that holds several values. | 0.261.553 run (1 turn, 3 attempts) | Changed in 0.261.554: the author can say so and the planner is told, and a `split` step gives one row for each value of a cell. |
| 87 | A text-reading step that takes its sources from an earlier result is refused at run time when they hold spreadsheets, with no reason given. | 0.261.553 run (1 turn, 3 attempts) | Partly changed in 0.261.554: the failure states it and the planner is asked for another plan. Reading what it can and reporting the rest (principle 5) is not built. Built in 1.0.3: the step reads the documents it can read and the others are counted and named with its result. A step with nothing it can read is still refused. |
| 88 | A requirement the answer check adds itself can be reported as conflicting with the instruction, and then holds the content back. | 0.261.553 run (2 files) | Changed in 0.261.554 for the requirement about information limits. |
| 89 | The calculation author's statement that no program can be written ends its step as said. | 0.261.555 run (24 of 47 calculations; 20 on the first call, 4 after the program had run; 11 of those turns calculated later) | Changed in 1.0.2: the statement names an operation, a column, a dataset or a limit, the server checks the name, and a statement the schema or the preparation contradicts is returned as a finding. A program may hold 64 steps (32 before). Open until a rerun shows how many statements stand. |
| 90 | A Word or PDF file refused for its content says only that the data is invalid, and a revised plan renders the same content again. | 0.261.555 run (8 file attempts in 2 turns) | Changed in 1.0.2: every refusal names its rule, the planner is given it, and a revised plan that renders the refused content again for the same format is refused. Running the checks when the content is written (item 53) is still not built. Built in 1.0.9 (item 53). A report written by a document analysis or comparison is not checked when it is written: item 53, 1.0.18. |
| 91 | A web search failure reaches its step as one code whatever the provider said, and is tried again at once. | 0.261.555 run (10 failed searches in 7 minutes while 8 succeeded; 2 turns) | Changed in 1.0.2: the provider's code is read from its run record. A request limit waits 60 seconds before the retry in place; a refused request is not run again under the same plan. Open until a rerun shows the codes. |
| 92 | A research step ends when one of its searches fails. | 0.261.555 run (1 turn, twice) | Partly changed in 1.0.2: the step reports what the provider said. Keeping what the other searches returned and reporting the one that failed is not built. Built in 1.0.19: a failed search no longer ends the step. Each failed search is reported as an observation with its position and the provider's code. The step fails only when no search returned anything, and then on the failure with the longest wait. Known limit in 1.0.19: if the last search failed after its agent was read and before its run was created, the kept results were refused at commit (`external_configuration_capture_required`). Removed in 1.0.23: each search closes with one record, its run or `not_started` where the provider's state proves no run exists (no create sent, or a create answered on every attempt with no run on the search's own thread). A run found after a failed create closes the search and is cancelled. The kept results then commit. A search nothing closes refuses the commit (`external_configuration_invocation_unresolved`), and the step fails as `provider_outcome_unknown` and is tried again once. See `ORCHESTRATION_RESEARCH_FAILED_SEARCH_FIX.md` and `ORCHESTRATION_RESEARCH_INVOCATION_CLOSE_FIX.md`. |
| 93 | A plan step that is not an object is refused without saying what it was. | 0.261.555 run (1 request not planned) | Changed in 1.0.2. |
| 94 | A message of the conversation changes under a run and the turn ends `context_unavailable`. | 0.261.555 run (1 turn) | Not established. From 1.0.2 the log says what changed and whose message. |
| 95 | An agent's form in chat: the turn is shown as interrupted, and the answer after it has no time and may be empty. | 0.261.555 run (2 conversations) | Changed in 1.0.2. Not harness code. |
| 96 | The page shows no notice when the platform's sign-in session ends and cannot be renewed. | 0.261.555 run, reported by the test session | Not reproduced. By the page's code the notice is shown. The platform's renewal does not extend its session: it answers 401 once the session has ended. |

### 5.1.1 After the next run

Decided 30 November 2026: 0.261.509 and 0.261.510 are measured by one run of the same 40
cases before anything below is built. That run was made on 1 December 2026 (77 of 100 turns
completed; 72 of 101 before). Its findings are items 58 to 65, built in 0.261.514, which is
measured by the next run. That run was made the same day on 0.261.514 (104 of 121 turns
completed; 59 of 88 authoring steps accepted; 58 of 65 result reviews accepted as they were,
7 revised; 7 of 21 second attempts completed their turn). Its findings are items 66 to 73,
built in 0.261.524. Still to build, in order:

1. **A refused file goes back to the author of its content** (item 53). A slide deck is checked
   when it is prepared and the composer is told. A PDF or Word file is checked only when it is
   rendered, after the composer has finished. Needs the render's content rules to be run on the
   prepared content.
2. **A rate-limited step waits and is tried again in place** (item 56). The web search agent's
   failure reaches the step as text only. Needs the run's error code carried on the exception,
   so the step can be classed as transient without reading wording.
3. **The planner revises the plan after a failed step** (section 7.5, second part; items 45
   and 53). To be designed from the run: which failures reach the planner, and what a revised
   plan may reuse from the failed attempt.
4. **Sources behind an earlier result count as used** (item 57).
5. **The answer check judges each claim** (section 6; items 19, 25, 33).
6. Removing the four switches. Image tokens read by the answer check as chart tokens are
   (item 51). The call budget for a whole turn was built in 0.261.514 (item 58).
7. A request sent while a turn is being worked on waits its turn instead of being refused
   (item 61).
8. The page's sign-in screen stays after one refused request although the next ones succeed.
9. **A run that cannot get an output stops waiting for it** (item 70), and the log says what
   a waiting run waits on.
10. A column's reading is shown to the author and not enforced (item 66): a measure still
    declares what it reads its column as. A column whose cells can all be read with either
    decimal mark is still the program's to declare.

State after the run of 2 to 3 December 2026 on 0.261.546 (157 of 169 runs completed; 54
findings returned to calculation authors, 62 and 90 in the two runs before; 2 calculation
steps without a program, 6 and 18 before; six failed answer checks corrected inside their
own run). Built from it in 0.261.549, described in
[ORCHESTRATION_EIGHTH_RUN_FINDINGS_FIX.md](../fixes/ORCHESTRATION_EIGHTH_RUN_FINDINGS_FIX.md):

- Item 4 is built: the documents behind an earlier result are worked out oldest run first,
  from the conversation's runs before they are narrowed.
- Item 1, the slide deck half: the composer was already told a deck was refused, in one
  sentence that listed every way a slide can fail to fit. It is now told the slide, the
  shape, the rule and the measurements. The PDF and Word half is not built.
- Item 2, in part: an attempt whose failed steps all failed on a provider condition that
  passes is followed to the round limit and is not stopped as a stall. Waiting inside the
  step, and the web search agent's error code, are not built.
- Item 3, in part: a third successor is built for one case. Three turns gathered what they
  needed and then failed to prepare one file; both successors the server had (the same
  plan again, an answer from partial search results) did not fit, and two of the three
  ended with no answer. Where only a file's content or rendering failed, the server now
  derives a plan that writes that content as the reply. It is server-derived, so the
  existing checks on a continuation apply to it unchanged. A failed calculation or search
  is not answered this way; that still needs the planner to revise the plan (section 7.5,
  items 5 to 7).
- A measure for the gaps themselves: every finding records whether it held anything to
  act on, and a turn counts findings without detail and failed steps whose author was
  never asked again. The next run lists the checks to give an observation, by code.

Not in the harness: the web search model's quota, file render time under load (item 54), the
sign-in session that expires without a message, and the agent cases.

Built after it in 0.261.552, from what the same run left open:

- Item 3, the rest: the planner revises a plan after a failed attempt (section 7.5, items 5
  and 6, as built there). It is behind `enable_chat_orchestration_plan_revision`, which is
  on by default by the project owner's decision of 3 December 2026. Described in
  [ORCHESTRATION_PLAN_REVISION.md](ORCHESTRATION_PLAN_REVISION.md).
- A chart that holds no number is told to its author once and is then left out of the
  reply and reported as not delivered. One answer had drawn a chart of five missing values.
- A question's saved planning status follows the latest attempt of its turn. It stayed at
  running after a run that paused for a file, and at failed after a later attempt completed.
- The two clarification questions the test did not expect were read from their saved runs.
  Both are the planner's judgment, and nothing that would have answered them was withheld.
  Decided 3 December 2026: they are left as they are, and the test answers a clarification
  form instead of leaving it. Described in
  [ORCHESTRATION_RUN12_CHART_STATUS_AND_QUESTIONS_FIX.md](../fixes/ORCHESTRATION_RUN12_CHART_STATUS_AND_QUESTIONS_FIX.md).
- What 0.261.552 leaves open is items 74 to 76.

The run on 0.261.552 was made on 3 December 2026 (86 cases: 68 passed, 15 partial, 3 failed;
169 turns, 160 completed, 3 failed, 1 not planned). Plan revision was asked for three times:
two revisions were accepted and both turns completed; one was refused (item 78). Its findings
are items 77 to 81, built in 0.261.553 except where an item says otherwise. The fix document is
`ORCHESTRATION_NINTH_RUN_FINDINGS_FIX.md`.

The run on 0.261.553 was made on 4 December 2026 (120 cases: 96 passed, 20 partial, 4 failed;
the 86 repeated cases 65, 18 and 3; 227 turns, 239 runs, 20 failed). Plan revision was asked
for four times and accepted four times: two turns then completed and two failed the same way
again (items 86 and 87). Its findings are items 82 to 88, built in 0.261.554 except where an
item says otherwise. The fix document is `ORCHESTRATION_TENTH_RUN_FINDINGS_FIX.md`.

The run on 0.261.555 was made on 4 December 2026 (50 of the 120 cases: 32 passed, 15 partial,
3 failed; the same 50 were 31, 15 and 4 the run before; 103 turns, 131 runs, 40 failed). The
files lost in the run before were delivered. Plan revision was asked for 29 times, accepted 28
times and applied 27 times. Its findings are items 89 to 96, built in 1.0.2 except where an
item says otherwise. The fix document is `ORCHESTRATION_ELEVENTH_RUN_FINDINGS_FIX.md`.

None of it is measured until the next run.

5 December 2026, 1.0.8: the rest of section 6 is built under
`enable_chat_orchestration_claim_check`, which is on by default from 1.0.8 by the project
owner's decision (items 19, 33 and 51). Corrections act on the check's findings (6.4), a claim
whose wording did not change keeps its verdicts across an edit, every part of the answer is
accounted for by a claim, a listed part or its structure (6.7, decision 2), and the answer step
writes from its inputs in as many calls as they need (6.5). The decisions of 6.7 are recorded
in [ORCHESTRATION_CLAIM_CHECK.md](ORCHESTRATION_CLAIM_CHECK.md). Items 14, 25 and 26 are
logged, and the measures of 6.6 are one record for each checked answer (`Answer check
measured.`, a harness detail record). None of it is measured until a run through the
application on 1.0.8.

12 December 2026, 1.0.201: the check made on the whole answer is removed, with the word lists
of 6.1 and the setting `enable_chat_orchestration_claim_check`. Saved workflow tasks, which
always used it, are checked claim by claim, and a finding goes back to the task's own model
(`OLD_ANSWER_CHECK_REMOVED_FIX.md`).

Built on 5 December 2026 in 1.0.9, from items 29, 34, 46, 53, 54 and 90. The fix document is
`ORCHESTRATION_FILES_AND_RUN_ENDINGS_FIX.md`. The PDF and Word half of the first item of the
list above (item 53) is built: content prepared for a Word or PDF file is held to that file's
rules when it is written, and a refusal goes back to its author with the rule, where it is and
the measurements, for the same bounded correction a slide deck gets. A run is reported to its
client with the outcome its saved record holds. The log says which read did not confirm an
answer and how its publish ended, each phase of a render with the file's format and size, and
where in the content a refused render's rule is. None of it is measured until the next run.

Built 5 December 2026 in 1.0.11: the calculation pieces the design deferred (section 7.7, and
items 5 and 66). A `stack` step appends tables that hold the same columns and keeps which input
each row came from; inputs whose columns differ are a finding (`relational_columns_differ`) that
names each input and the columns it lacks, holds twice or reads differently. A dataset may
declare a column's date format, which every date reader applies, and the preparation lists the
formats that read every cell. A reading the program declares that contradicts the column's
established reading is a finding. Each finding is returned to the author with its detail and
logged by its code. No setting. The feature document is
`TABULAR_CALCULATION_STACKING_DATE_FORMATS_AND_READINGS.md`. None of it is measured until the
next run.

Examined on 5 December 2026 in 1.0.18, from items 53 and 90. The fix document is
`ORCHESTRATION_ANALYSIS_AND_COMPARISON_REPORT_RULES_FIX.md`. A report written by a document
analysis or comparison is not held to its file's rules when it is written, because no
correction can return a refusal to its author: an analysis report is assembled by the server
from the saved findings, and a comparison report is the text of one model call, made once. It
is kept and refused by its file step, as before, and the planner is given the rule with the
step that wrote it. The failed file step's record now names the capability that wrote its
content, so the next run can count refused files by it. None of it is measured until the next
run.

Built on 5 December 2026 in 1.0.19, from items still open after the run on 0.261.555:

- A research step keeps what its other searches returned (item 92).
- A file nothing works on ends a run's wait after two of its leases (item 70, point 9 of the
  list above).
- A paused run that needs a session is continued by its own page when the worker of its
  request is lost (item 28).
- Each offer of a next attempt says which path recorded it (item 23).
- Each accepted plan is recorded as its steps' capabilities and source counts (item 45).

Described in
[ORCHESTRATION_WAITING_RUNS_AND_THEIR_RECORDS.md](ORCHESTRATION_WAITING_RUNS_AND_THEIR_RECORDS.md)
and
[ORCHESTRATION_RESEARCH_FAILED_SEARCH_FIX.md](../fixes/ORCHESTRATION_RESEARCH_FAILED_SEARCH_FIX.md).
None of it is measured until the next run.

Built on 5 December 2026 in 1.0.23: the known limit of item 92 is removed. Each search a
research step starts closes with one record, its run or a record that none started, and the
results the step kept are committed once every search is closed. A search that nothing closes
fails the step as an unknown outcome, which is tried again once. Described in
[ORCHESTRATION_RESEARCH_INVOCATION_CLOSE_FIX.md](../fixes/ORCHESTRATION_RESEARCH_INVOCATION_CLOSE_FIX.md).
Not measured until the next run.

Built on 5 December 2026 in 1.0.28, from item 34. The fix document is
`ORCHESTRATION_RUN_ENDINGS_AFTER_PUBLISH_FIX.md`. An error in a step between a run's publish
and its close (refreshing the conversation, mirroring the answer to a shared conversation,
reporting token usage) is logged with its type and the step's stage, the next step still runs,
and the run is reported to its client with the outcome its saved record holds. It was found by
reading the code, not in a run.

Built on 9 December 2026 in 1.0.161, from run 21's calculation failures (class 6 of its broad
fixes). The correction rule of `functions_orchestration_correction.py` is unchanged. What the
calculation author is told changed:

- A finding given before, or one with no detail, goes back once more with a closer look at
  the place it names. The step ends when that same closer look comes back.
- A finding's identity leaves out the author's own words.
- A rule statement stands only for an author that holds no program, and a rule the program
  that ran already states keeps its result.
- A figure an earlier turn published over the same sources is given to the author and checked.

Described in
[RUN21_CALCULATION_CLOSER_LOOK_RULES_AND_FIGURES_FIX.md](../fixes/RUN21_CALCULATION_CLOSER_LOOK_RULES_AND_FIGURES_FIX.md).
Not measured until the next run.

### 5.2 Closed

| Item | Closed in | Confirmed by |
|---|---|---|
| The server could not start a next attempt for a run that recalled saved memory (`execution_binding_changed`). | 0.261.468 | 0.261.468 rerun: 10 next attempts prepared, 1 refused |
| A calculation that failed on the data was not told why, and formatted numbers were not numbers. | 0.261.470, 0.261.471 | 0.261.472 and 0.261.473 reruns: findings returned 10 times each, second attempts completing |
| A waiting run could not be resumed for a caller holding an app role (`recovery_changed`). | 0.261.476 | 0.261.476 rerun: 3 runs waited and all 3 resumed; 38 bindings saved, none changed, each with `role_gated_action_count` 1, which confirms the inferred cause |
| Document analysis finished partial on nearly every run, although every source was read, because any gap the model stated made it partial. | 0.261.477 | 0.261.477 run: 1 analysis finished partial (9 on 0.261.476), on a finding the validator refused, and its run completed. No run ended partial on an analysis. Not confirmed directly: a complete analysis does not log its stated-gap count. |
| An attempt that used all its authoring calls on returnable findings had no next attempt (`calculation_program_invalid`). | 0.261.477 | 0.261.477 run: 6 next attempts started after `calculation_program_invalid`; 3 prompts completed on a second or third attempt (a fourth completed on a second attempt after `result_invalid`). |
| New diagnostic fields reached the log as lengths only. | 0.261.473 | 0.261.473 rerun: binding parts, correction categories and output lists readable |
| The model call itself failed in a calculation (`model_failed`), 4 times on 0.261.477. | 0.261.478 | 0.261.478 run: no `model_failed`. Three replies that ended before a whole program were asked again inside the loop. The rule field itself did not reach telemetry until 0.261.480. |
| A finished calculation was refused by the result contract (`result_schema_invalid`). | 0.261.478 | 0.261.478 run: none. |
| An invalid key cell in an allocation ended the run without being returned to the author. | 0.261.478 | 0.261.478 run: `relational_key_invalid` (`event_key`) returned once, and the attempt had a next one. |
| Whether a complete document analysis stated gaps was not logged. | 0.261.478 | 0.261.478 run: 13 complete analyses logged between 1 and 20 stated gaps each. |
| Follow-up prompts were refused at planning for naming a document the request may not read (`document_authorization_required`). | 0.261.481 | 0.261.482 run: refused 3 times, returned to the planner each time, and all 3 turns were then planned. |
| A paused run with a result from an action, agent, memory or the web failed when the scheduler resumed it without a session (`context_unavailable`, `result_unavailable`). | 0.261.482 | 0.261.482 run: 4 runs paused and none failed that way. Two were marked and continued by their own request (one completed; one ended on item 25 and got its next attempt); two were resumed by the scheduler and completed. |
| Diagnostic fields added in 0.261.478 did not reach telemetry. | 0.261.480 | 0.261.482 run: the selection rule and function of a refused spreadsheet selection, and the code location of a failed document inspection, are in the logs. Token counts are still hidden (item 19). |
| Every run ending raised an error after its answer was saved, because the final event did not take two fields of the answer model's metadata (item 34). | 0.261.495 | 0.261.495 run: none of 292 run endings raised it. Not changed: `_finish` still reports a closed run as failed when anything after the close raises. |

## 6. Following work: the answer, its check and its corrections

Recorded 25 November 2026 from the 0.261.482 run and a reading of the code at 0.261.490. Not
built. The agreed direction is one design whose number of model calls grows with the evidence.
No single-call path is kept beside it, and size is not a way to fail.

Terms used here. A **piece** is one named item of evidence: a step's result, the saved memory,
the conversation history, the user's own message. A **claim** is one statement in the answer
that can be true or false. A **finding** is a claim or a requested item that did not pass, with
the reason. A **call** is one model request, which has an input budget.

### 6.1 What exists today

Three model calls sit at the end of a run, in `functions_orchestration_composition.py` and
`functions_task_completeness.py`.

| Call | What it is sent | What it returns |
| --- | --- | --- |
| Answer (`adapter_compose`) | Its policy, memory, history, the request and every named input in full | The answer. Refuses with `result_input_too_large` when the input does not fit. |
| Check (`check_and_correct`, stage `completeness_check`) | The request, the contract, every piece and the whole answer | A verdict per requirement. Ends `completeness_unavailable` when the input does not fit. |
| Correction (stage `completeness_correct`) | The request, the contract, every piece, the answer and the findings | A whole rewritten answer, checked again. Up to two by default, five at most. |

Each needs all the evidence in one call. The check fails first because its input is the answer
step's input plus the answer. What was found in the code:

- **The check repeats what it already holds.** Its contract carries the answer step's whole
  policy text as `generation_policy`. The request can appear three times (`approved_request`,
  `user_provided_content` and the history). The report schema is sent both as the response
  format and inside the message.
- **The check reserves the answer's response length.** The check and the correction pass the
  answer step's `output_tokens` to the budget, although a report is refused above 64 KB.
- **The verdicts are coarse.** Under the "use what is available" policy the check returns
  exactly three verdicts (`NARRATIVE_OBLIGATIONS`), and "every claim is supported" is one of
  them for the whole answer. Otherwise it writes its own list of up to 100 requirements.
- **Word lists decide a report's validity** (removed in 1.0.201 with the check). A passing verdict whose quote does not match the
  answer is accepted when the requirement contains words such as "no", "without", "concise" or
  "format" (`_NEGATIVE_REQUIREMENT_MARKERS`, `_GLOBAL_STYLE_REQUIREMENT_MARKERS`), and the
  answer's first line is substituted for the quote. That is a heuristic under principle 6 of
  section 3.1.
- **The size may be an over-count.** For a model with no tokenizer known to the application the
  budget counts UTF-8 bytes (`utf8_upper_bound`). The 0.261.490 run showed that it did: the two
  requests that did not fit were counted in bytes. From 0.261.495 the model catalog declares the
  tokenizer of the OpenAI text models and the budget reads it (item 19). That corrects the
  count; it does not remove the limit.
- **Three callers.** The answer step, the check of an already retained final answer (which
  cannot be corrected, `immutable_report`), and saved workflows (`functions_workflow_runner.py`).

### 6.2 Principles

1. No call needs all the evidence and the whole answer together.
2. One procedure. The evidence is packed into as many calls as it needs, and one call is the
   smallest case of the same procedure, not a different path.
3. A model answers small closed questions. The server combines the answers by fixed rules.
4. A finding is returned to whoever can act on it (principle 3 of section 3.1).
5. No word lists and no instruction in a prompt that compensates for a rule the code lacks.
6. An error in any step must produce a finding. It must never produce a pass.

### 6.3 The check, claim by claim

1. **List.** One call reads the request, the contract and the answer, with no evidence. It
   returns the items the request asks for, and every claim in the answer with its exact wording,
   its kind, and the requested items it addresses.
2. **Ask the evidence.** The pieces are packed into calls by the input budget. Every call gets
   every claim and answers, for each, whether its pieces support it, contradict it or say
   nothing about it, naming the piece. Small server facts (inputs that could not be read,
   coverage) ride in every call.
3. **Decide in code.**

   | Kind of claim | Holds when |
   | --- | --- |
   | Taken from a source | Some call supports it and no call contradicts it |
   | The sources do not contain something | No call finds it |
   | Concluded from other claims | It follows from the claims it names, judged without evidence, and those hold |
   | From the user's message, memory or history | The piece that holds it supports it |
   | General knowledge | The contract allows it; otherwise it is a finding |

   A requested item is met when a claim that holds addresses it. An item no claim addresses is
   a finding (`missing`).
4. **Return findings.** Each names the sentence, what is wrong, and for a contradiction the
   source's own wording.

Why the rules are sound where a vote across calls is not. Support needs one call, absence
needs every call, and a statement that draws on two sources is listed as one claim per source
plus a conclusion. A statement the listing fails to split is supported by no single call and is
returned as a finding, which is the safe direction. A source disagreement the answer attributes
("A says X, B says Y") is two claims that both hold; an unattributed claim that one source
supports and another contradicts is a finding, as the policy requires today.

What it removes: the word lists, the substituted quote, the repeated policy text, and the
single verdict for all claims. Format validation (`validate`) is unchanged and still runs first.

What it must keep: a saved state from which a paused run resumes without repeating a call that
finished; the report the interface shows (`public_completeness_report`, read by
`static/js/workflow/completeness.js` and the run, plan and map views in `application/v2_ui`),
where requested items take the place of today's requirement list; content-free telemetry.

Cost: two calls in the ordinary case where there is one today, and one more for each further
call the evidence needs.

### 6.4 Corrections from findings

Today a correction rewrites the whole answer from all the evidence. In the redesign the kind of
finding decides who acts and what they are given.

| Finding | Who acts | Given |
| --- | --- | --- |
| A claim no evidence supports | An edit of the answer | The answer and the finding: remove it or say it cannot be established |
| A claim a source contradicts | An edit of the answer | The answer, the finding and the source's wording |
| A conclusion that does not follow | An edit of the answer | The answer and the claims it rests on |
| A requested item no claim addresses | The answer step, as a next attempt | The finding; the evidence is read for that item |
| An invalid format | As today | As today |

- An edit never receives evidence, so it has nothing to add facts from. Anything it adds is a
  new claim and is checked like any other.
- After an edit, a claim whose wording is unchanged keeps its verdict. The evidence is the same
  by its digest, so only new or reworded claims are asked again.
- The existing limits stay: the correction allowance, and stopping when an edit changes nothing.
  A finding returned unchanged after an edit ends the corrections, as a repeated finding does
  for a calculation's author (`correction_repeated`).
- A retained final answer that cannot be corrected reports its findings and is not edited.

### 6.5 The answer step

1. The named inputs are packed as the check packs them. When they fit one call, the answer is
   written from them directly, as today.
2. When they do not, one call per group of inputs returns the statements that bear on the
   request, each naming its piece, and the answer is written from those statements. If the
   statements do not fit, the same step is applied to them.
3. The check asks the original evidence, never the gathered statements. A statement gathered
   wrongly therefore surfaces as a finding and is not passed on unchecked.
4. A next attempt that follows a finding of missing content gathers for that item.
5. Each call reserves the response length it needs, not the answer's.

Nothing is truncated and nothing is dropped without being reported. `result_input_too_large`
remains only for a single item that cannot be divided and does not fit a call.

Not examined: the document analysis capability already works through its sources in parts
(stage `window_analysis`, counted as work units). Whether that machinery can serve the
gathering step is to be read before building one.

### 6.6 Order and measures

1. **Run on 0.261.490.** Done on 27 and 28 November 2026. The sizes were a byte count, and the
   count is corrected in 0.261.495. Of the two answer steps that did not fit, one (1,060,988
   bytes) fits when counted in tokens; the other (3,908,035 bytes, about a million tokens) does
   not, so the limit this section removes is real.
2. **The check (6.3).** Until 6.4 is built, its findings go to today's correction call, which
   can still fail on size. Built in 1.0.4 behind `enable_chat_orchestration_claim_check`, off by
   default, with the decisions of 6.7 it had to take recorded in
   [ORCHESTRATION_CLAIM_CHECK.md](ORCHESTRATION_CLAIM_CHECK.md). The existing check stayed
   beside it while runs 16 to 23 measured it, and saved workflow tasks went on using it. Removed
   in 1.0.201 with its word lists and the setting: the claim check is the only content check,
   for chat and for saved workflow tasks
   ([OLD_ANSWER_CHECK_REMOVED_FIX.md](../fixes/OLD_ANSWER_CHECK_REMOVED_FIX.md)).
3. **Corrections (6.4).**
4. **The answer step (6.5).**

Each is its own version and its own run of the test set. The measures are the counts of
`completeness_unavailable`, `completeness_incomplete` (item 25) and `result_input_too_large`,
calls per check, findings by kind, and corrections per answer. Telemetry carries no content, so
whether a finding was right has to be read from the report in the conversation.

### 6.7 Open decisions

1. Who lists the claims. Built in 1.0.4 as recommended. Recommended: the check, in its own call, so the author of the answer
   does not also say what supports it. The alternative is the answer step emitting its claims
   with the answer, which saves the call.
2. How the server confirms that every part of the answer is accounted for by a claim, for text
   and for outputs that are records or JSON.
3. A single evidence item that does not fit one call and cannot be divided.
4. A check that is saved mid-way under the present report version when the new one is deployed:
   restart it, or finish it under the old rules.
5. Whether saved workflows move to the new check in the same change.
6. A ceiling on calls per check, and what an answer becomes when it is reached.
7. Whether gathered statements are retained as a result, so a next attempt reuses them.

## 7. Next builds: one ledger, sources by name, one run per turn

Recorded 29 November 2026, after the run on 0.261.495 (230 recorded turns, 195 completed) and
the fixes in 0.261.500. Not built. The project owner asked for the three to be built together,
as one line of work. They are three builds in a fixed order, each behind a setting. One run of
the test set through the application follows the last, with all three on.

### 7.1 Why these three

What the 0.261.495 run showed, against the principles of section 3.1:

| Seen in the run | Count | Principle not yet built |
| --- | --- | --- |
| Plans returned to the planner for correction | 118 of 218 planned turns | 1, 2 and 5 |
| Of those corrections, "does not use all selected documents" | 78 of 140 | 5: coverage is an observation |
| Requests that could not be planned, ending on a rule about a step's documents | 6 of 10 | 5: the server binds |
| Turns run again as a new run, each saving its own message | 43, of which 14 then completed | 3: a failure is an observation |
| Loops with their own count and their own state | Planner, request resolution, calculation program, action reply, question, answer check, next attempt | 3, and the ledger of 3.2 |

### 7.2 Terms

- A **turn** is one message from the person and everything done to answer it.
- An **attempt** is one run of one plan revision. It stays fenced to that revision exactly as a
  run is today (plan binding, step fingerprints, checkpoints). A turn has one or more attempts.
- A **finding** is what an author is told about a reply the server did not accept. Its
  **identity** is a digest of what the author reads
  (`functions_orchestration_correction.finding_identity`, from 0.261.500).
- An **observation** is something the server tells a model that is not a refusal. The reply
  stands unless the model changes it.
- The **turn ledger** is the saved, ordered record of a turn's calls, findings, observations,
  attempts and outcomes.

### 7.3 Build 1: the turn ledger

Today `ProgressLedger` holds one run's recoveries in memory and is saved with the run only
when it has an entry. The planner keeps its refusals in a local list. The calculation step
keeps its findings in its checkpoint. The action and question findings are counters on an
object. Nothing spans a turn.

1. **One record per turn.** Record type `turn_ledger` in the orchestration runs container,
   beside `pending_turn`, keyed by conversation and turn, created when the turn is admitted.
   Entries are appended. None is rewritten.
2. **One entry shape**, codes and counts only, so an entry is safe to log.

   | Field | Meaning |
   | --- | --- |
   | `seq`, `at` | Order and time |
   | `phase` | `resolve`, `plan`, `attempt`, `step` or `answer` |
   | `author` | Who was called or told: `planner`, `resolver`, `program_author`, `action_model`, `agent`, `answer`, `checker` or `server` |
   | `kind` | `call`, `finding`, `observation`, `recovery`, `started`, `ended` or `budget` |
   | `run_id`, `step_id`, `capability_id` | Where, when it applies |
   | `code`, `rule`, `outcome` | The server's code for the finding, recovery or outcome |
   | `identity`, `new` | The finding's identity, and whether its author had been given it |
   | `attempt`, `ceiling`, `calls`, `reply_budget` | The call's number, the most calls allowed, model requests made, and the output budget |
   | `artifact` | The digest and store key of what was judged (a plan revision, a program, an answer), never its content |

3. **Every loop writes to it.** Request resolution, the planner, each attempt's start and end,
   each step's outcome, the calculation program, the action reply, the question specification,
   the answer check, each recovery and each next attempt.
4. **One place applies the correction rule.** An *exchange* is one author's calls and
   corrections on one piece of work. It asks the two questions of
   `functions_orchestration_correction.py`: was this author given this finding, and is the
   exchange below its ceiling. It records every call and every finding. The loops' own lists
   and counts go.

   Two things were settled while building it:

   - "Given before" means "is in the messages of the call being made". Its scope is the
     exchange, not the turn. A planner asked again after the person answers a question starts
     a new exchange and has not been given the earlier findings. A finding carried into a
     later exchange (the calculation program on a next attempt) is recorded as given there.
   - A loop that resumes from a checkpoint keeps its exchange's state in that checkpoint, and
     the checkpoint stays the authority a resumed step reads. Recording never fails a turn,
     so a stop rule cannot depend on the record having been saved.
5. **One budget per turn.** Calls made to correct something are counted for the turn. Today
   the ceilings multiply: six planner calls, then six program calls on each of up to three
   attempts. The default is chosen from what this build records in its first run. Until then
   the existing ceilings stand as the bound. Both the call budget and the time budget are
   administrator settings (open decision 2 of section 4).
6. **An export for the owner.** A signed-in route returns the turn's ledger joined with the
   turn's own records: its plan revisions, its programs and the findings as they were told,
   and its answers. The content comes from the person's own stores and goes only to that
   person. Telemetry gets one summary record per turn (calls, findings by code, attempts,
   outcome) with no content.
7. `ProgressLedger` becomes a view of the turn ledger for one attempt, so `progress_ledger` on
   a run result and `scripts/orchestration_scorecard.py` keep working.

Items 1 to 3, 6 and 7 change no behaviour and are built first. Items 4 and 5 change when a
loop stops and follow.

Decided by default, to overrule if wrong: the ledger holds no content and the export does.

Built in 0.261.501, behind `enable_chat_orchestration_turn_ledger` (on by default from 0.261.506). It is
described in [ORCHESTRATION_TURN_LEDGER.md](ORCHESTRATION_TURN_LEDGER.md).

| Item | State |
| --- | --- |
| 1, 2 | Built. An entry is checked against a closed vocabulary, so it cannot hold content. Each entry is saved as it is recorded, under the record's ETag. Two writers of one turn keep each other's entries. A ledger that cannot be read or saved is logged and never fails the turn |
| 3 | Built for every loop named. The question function records only when the agent that calls it runs in a context its step's scope reaches |
| 4 | Built for the planner, request resolution and the calculation program, with no change to when they stop. The action step, the question function and the answer check keep their own limits and report to the ledger |
| 5 | Not built. The existing ceilings stand until a run of the test set says what a turn costs |
| 6 | The export returns the ledger joined with the turn's runs: each plan and how each step ended. The summary record is logged. A reply the server did not accept, and the finding as its author was given it, are not stored anywhere today, so the export names a finding by its code and digest. Storing them is a decision for the project owner: it keeps more of a person's content at rest |
| 7 | Each recovery is entered in the turn's ledger as it is applied and again as it settles. `progress_ledger` on the run is unchanged |

With the setting off the same code records into memory and nothing is written.

### 7.4 Build 2: sources by name

Today the planner is shown document IDs (`user_selected.documents`, `candidate_documents`,
`selected_sources` and the references) and writes them back in step arguments. A step that
reads documents must list every one. `validate_plan_requirements` refuses a plan that leaves
a selected document out, except for a plan edit, where it adds a review note instead.

1. **Labels at the boundary.** Before the planner's messages are built, every document ID in
   its context is replaced by a short label (`d1`, `d2`, ...), stable for the turn. After the
   reply is parsed, labels are replaced by IDs in the fields that name documents: the ones
   `plan_document_ids` reads, a clarification's `document_ids`, and a relational program's
   datasets. The rest of the application never sees a label and the planner never sees an ID.
   A label the turn does not have is a finding that lists the labels it does have.
2. **An absent list means the selected sources.** A step that reads documents and names none
   gets the selected sources its capability reads. `document_search` already works this way,
   and `_with_selected_source_bindings` already does it when one source is selected. This is
   the same rule for any number. The plan records that the server connected them.
3. **Coverage is an observation.** A selected source no step reads is told to the planner
   once. The planner may add it or return the same plan, and the plan is accepted either way.
   The plan carries `source_coverage`, the plan card shows it, the answer step is given it as
   a server fact to state, and the ledger records it. `selected_documents_missing` no longer
   ends planning. A plan edit already works this way.
4. **A calculation's datasets take their document from the preparation.** The program's author
   names the alias and the server fills the document, as it already fills the program's
   version.

Removed as ways to fail planning: `selected_documents_missing`, and
`document_authorization_required` for an ID the planner wrote. `document_sources_required`
remains for a step that needs documents when none is selected.

Behind a new setting until a run confirms it.

Built in 0.261.502, behind `enable_chat_orchestration_sources_by_name` (on by default from 0.261.506). It is
described in [ORCHESTRATION_SOURCES_BY_NAME.md](ORCHESTRATION_SOURCES_BY_NAME.md). What was
settled while building it:

| Item | As built |
| --- | --- |
| 1 | The label is `doc:1`, `doc:2`, ... The mapping is one boundary object, applied to everything a model is sent and to its parsed reply. Outbound, an ID is replaced wherever it is a whole token, so a finding about a refused plan speaks in labels too. Inbound, a label is replaced where it is a whole value or key, with no list of fields to keep up to date. A label inside text the model wrote becomes the file name. To the model a label is the ID, so no instruction to the planner changed. A label the request does not have needs no new finding: it is left as written and the existing check refuses it (`document_authorization_required`), naming it |
| 2 | Built for Analyze (the selected narrative sources) and for an action that searches documents (every selected source). Search is left as written, because it already reads every selected source. If any selected source is unavailable, nothing is connected |
| 3 | Built. The observation is typed data and one sentence that states both accepted outcomes. The plan carries `source_coverage` and a review note that names the files. The line after the answer is written by the server, not asked of a model. A selected operation the plan does not use is still a refusal |
| 4 | Done by the same boundary: the calculation program's author reads and writes labels, so it no longer copies an ID |

The same boundary is used for request resolution. An action's own model and an agent still
receive IDs.

### 7.5 Build 3: one run per turn

Today a failed attempt is closed and its message saved. Then, on the same worker and with no
page listening, the server prepares the next attempt as a new run. The next attempt's message
replaces the earlier one for every reader, but only once it exists
(`functions_orchestration_attempts.py`). Until then the page shows the failure message and,
because a run is live, a Stop button.

First part, the turn as the person sees it:

1. When the next attempt is prepared, the failed attempt's message is marked as replaced
   (`superseded_by_run_id`). Every reader that drops replaced attempts drops it from then on.
   From 1.0.190 the failed attempt's reply also says who acts next (`turn_disposition`), decided
   when it is closed: a followed attempt closes with "The next attempt follows on its own." and
   names no step the person cannot take
   ([fix](../fixes/FAILED_ATTEMPT_REPLY_DISPOSITION_FIX.md)).
2. The stream that carried the failed attempt stays attached and carries the next one. A typed
   event, `orchestration_attempt`, says an attempt of the same turn has started: its run, the
   attempt it follows, its round and the limit, and the ledger's code for why.
3. The page shows the turn as in progress ("Trying another way, 2 of 3"). Stop acts on the
   live attempt. A failure message is shown only for an attempt with no successor. A page
   loaded in the middle of a turn reads the same state from the run records.
4. The turn ends with one message.

Second part, the plan as a ledger (principles 1 and 3):

5. A third successor, `revise_plan`. When an attempt fails and neither server-defined
   successor applies, or both have stalled, the planner is given the approved plan, the typed
   outcome of every step from the ledger, and what remains to do. It returns a revision.
6. The revision is checked as a plan edit is. Inside the approved scope (no new capability
   with an effect outside the plan, no source outside the approved set) it runs as the next
   attempt, and completed steps are reused from their checkpoints. Outside it, the turn pauses
   for the person's approval through the plan revision store. This is decision 1 of section 4.
7. A step may end with a typed "cannot": an action whose functions do not fit the request, a
   file step whose input never arrived. That is an outcome in the ledger for the planner to act
   on, not only a failure code.

Bounded by the ledger of 7.3. The first part runs under the existing setting
(`enable_chat_orchestration_reactive_loop`). The second part has its own.

The first part is built in 0.261.503, behind `enable_chat_orchestration_one_turn` (off by
default; it has no effect unless the reactive loop is on). It is described in
[ORCHESTRATION_ONE_TURN.md](ORCHESTRATION_ONE_TURN.md). What was settled while building it:

| Item | As built |
| --- | --- |
| 1 | Built. The failed attempt's message is marked when the next attempt is admitted, not when it is prepared: an attempt that was prepared and could not start must not hide the only message the turn has. `functions_orchestration_attempts.py` and the page honour the mark |
| 2 | Changed. A turn whose plan is approved automatically has no stream to the page: the planning request's worker runs it and the page follows by reading saved runs. So the server does not carry the next attempt on the failed attempt's stream. It says on the failed attempt that the turn goes on (`turn_continues`), on the attempt's last frame and on its saved run, and the page follows the next attempt as it already did. The last frame is decided after the run is closed and before it is sent, so the page is not told a turn goes on when the server would not go on |
| 3 | Built. A failed attempt that carries `turn_continues` is not shown as the turn's end. The turn stays in progress, a line says another way is being tried, and Stop acts on the next attempt once it is found. If none appears the failure is shown after all. A page loaded during or after a later attempt opens that attempt: the question's saved row follows each attempt to the next one that started |
| 4 | Built: the turn ends with the last attempt's message |

Own setting, not the loop's: the page's behaviour changes, and a second, shorter run can
isolate it. Not built in the first part: a live stream of the next attempt's steps, and Stop
in the moment between two attempts.

The second part is built in 0.261.552, behind `enable_chat_orchestration_plan_revision` (on
by default; it has no effect unless the reactive loop is on). It is described in
[ORCHESTRATION_PLAN_REVISION.md](ORCHESTRATION_PLAN_REVISION.md). What was settled while
building it:

| Item | As built |
| --- | --- |
| 5 | Built, and not as a third sibling. A failed attempt has one kind of successor: a plan, and the completed steps it keeps. The plan has one of three writers: the approved plan again, the server where it can write the plan from the failed attempt alone, and the planner. `automatic_continuation` is the one place that chooses. It takes the approved plan again while that can make progress, the server's plan where there is one (it costs no model call), and asks the planner otherwise. The planner is given the approved plan, how each step ended (the failure in the application's words, the code and rule of the last finding from the ledger, and for a calculation the finding itself), and the deliverables. Its plan goes through the same planning call, checks and bounded correction as a first plan |
| 6 | Built, with a narrower scope than written. Whoever wrote it, a successor plan passes one check (`check_successor_plan`): a completed step is kept exactly as it ran; a new step uses a capability the approved plan uses, or writes from results; no step acts outside the conversation or needs approval to run; no step names a source outside the approved plan's sources and the person's selection; every deliverable is still planned or stated as not delivered; from 1.0.176, every document the approved plan required a calculation for is still required in a calculation mode (`calculation_requirement_dropped`, see `RUN22_RETRY_KEEPS_CALCULATION_FIX.md`). A plan outside that is refused and told to the planner, with the names. Pausing for the person's approval of a wider plan is not built |
| 7 | Not built as a new outcome. A failed step already carries a typed failure and, where its author was corrected, a typed finding. Those are what the planner is given |

What else was settled:

- **The server owns a completed step.** The planner names a completed step by its ID and
  never rewrites it: whatever the reply holds under that ID is replaced by the saved step,
  and every kept step is in the plan whether or not the reply named it. A step that runs
  now gets an ID no step of the approved plan has, and bindings to it follow.
- **A revised plan is saved on the attempt it follows.** That is what makes it the plan the
  next attempt runs: the existing continuation checks compare a continuation with the plan
  its parent gives, and the parent gives the saved revision. It is checked again every time
  it is read. A revision is asked for once per attempt. One that is not accepted is saved
  as that, so no reader counts the turn as going on.
- **What is not delivered is stated, not dropped.** The planner lists the deliverables its
  plan does not deliver. A deliverable that is neither planned nor listed is a refusal. The
  reply states each one that is listed.
- **A reply states only what a step established.** The revised plan's answer reads step
  results, and the answer check runs on it as on any answer.
- **A calculation is not dropped** (1.0.176). Until then a revision could answer from the
  prepared rows in place of a calculation that ended `calculation_rule_undefined`: run 21
  (TRE-14) and run 22 (TRE-10 turn 1) did, and the answer's figures were the composing
  model's own. Now a document the approved plan required a calculation for stays in a
  `calculation` or `calculation_answer` requirement, read from a calculation step, and the
  planner is told which (`calculation_required_for`). A calculation step that failed may be
  written again with another question. A calculation that keeps failing ends the turn failed
  at the round limit.
- **Bounded as before.** A revision is one of the turn's attempts, inside the round limit
  and the turn's call budget. A failed step that acts outside the conversation, or an
  attempt that needs confirmation, is never followed.
- **A failure states its kind where it is made** (1.0.189). `repeats_on_retry` is set by the
  native bridge, the merge, inspect and document-merge steps and reference inspection from one
  table per boundary: a request the same inputs refuse again (a column, sheet or table the
  source does not hold, the table's layout, a limit on the sources, the plan's own arguments)
  is marked; a provider condition, storage, a time or memory limit and an execution the engine
  did not explain are not. A marked failure is never followed by the same plan: the planner is
  asked at once. Before, only six sites set the mark, and in run 23 a preparation that asked
  for a column its table does not have ran four times (NASA-09 t2).
- **The facts of a refusal go to the author of the failing input.** The step's record keeps
  what it asked for that the source does not hold and what the source does hold
  (`request_names_not_found`), and the revision shows it to the planner. A revision whose new
  preparation asks again for the same missing columns is refused (`failed_request_repeated`),
  inside the planner's correction allowance; the same rule runs at planning time from the
  selection's inspection (`preparation_columns_not_found`).
- **The same failure is recognized by what failed** (1.0.189). Attempts are compared by
  `failure_signature`: the capability, the code, the calculation cause, the engine's code and
  a digest of what was refused, not the step's name, which a revision changes. An answer
  check's failures are still compared on their step, so its recheck and gather-again are
  unchanged.
- **A deliverable is its step's** (1.0.189). A chart or diagram an answer step was told in
  place it owed, and that it still did not show once it finished, is delivered as the app's
  note; the attempt does not fail and nothing runs again for it. In run 23 such an attempt was
  replayed until the round limit (NASA-09 t3).
- **A calculation author's statement of no kind is answered once** (1.0.189), with what a
  name of each kind is checked against. Made again, it stands and goes to the planner with
  its reason, instead of a retry of the same plan.
- **An engine that stops says how** (1.0.221). A failed run of the tabular engine records a
  closed code and the stage it stopped in (staging, generation or commit), and the column when
  it names one. The bridge passes them on as the step code `engine_fault` with an
  `engine_fault` observation: the engine's code, the stage, the operation and the tables the
  step read. A stop that states no code is `engine_fault_unstated`, never `result_invalid`.
  In run 24 ten failures of one table reached the planner as `result_invalid` with no facts.
- **The second failure of one signature in a turn is a repeating failure** (1.0.221), whatever
  its kind. The planner's revision is shown, on the failed step, that the same request failed
  the same way before (`failed_the_same_way`: times, attempts, step IDs, capability, code and
  the engine's code). A revision whose step asks for exactly that request again is refused
  (`failed_request_repeated`), compared by capability, arguments and inputs, with each step it
  reads compared by what that step asks: the server renames every step that runs again, so a
  name says nothing. A step that only waited, a provider's passing condition, an answer's
  check and a calculation's program are decided by their own rules and not counted. In run 24
  (ARMY-10 t2) the same table read ran four times under three names. A repeating failure of an
  earlier turn is not yet a fact for the next turn's plan.

See [RUN23_FAILURE_KINDS_FIX.md](../fixes/RUN23_FAILURE_KINDS_FIX.md) and
[RUN24_ENGINE_FAULT_AND_REPEATED_FAILURE_FIX.md](../fixes/RUN24_ENGINE_FAULT_AND_REPEATED_FAILURE_FIX.md).

```mermaid
flowchart TD
    F[Step fails] --> K{Failure marked<br/>repeats_on_retry?}
    K -- yes --> P[Planner revises, shown the<br/>failure and its observation]
    K -- no --> S{Same failure signature<br/>as the attempt before?}
    S -- no --> R[Same plan again<br/>within the round limit]
    S -- yes --> P
    P --> C{Revision check:<br/>asks again for what was refused,<br/>or for a request that failed<br/>twice the same way this turn?}
    C -- yes --> X[Refused, told to the planner<br/>within its correction allowance]
    C -- no --> N[Next attempt runs the revision]
    X --> P
```

### 7.6 Order and measure

Build 1 (recording, then the single rule and budget), build 2, then build 3 (first part, then
second). Each is its own change with its own tests. One run of the test set through the
application follows the last, with every setting on. A setting for each build lets a second,
shorter run isolate one.

The measures: plans returned for correction, requests that could not be planned, attempts per
turn, messages per turn, turns completed, correction calls per turn, and, from the export,
what each failed turn was told.

For the run that follows these builds, in Admin Settings, Chat Orchestration:

| Setting | Build | What the run then shows |
| --- | --- | --- |
| Recover from step failures (`enable_chat_orchestration_reactive_loop`) | Already built | Next attempts are started |
| Keep a record of each turn (`enable_chat_orchestration_turn_ledger`) | 1 | One `[ORCHESTRATION_LEDGER] Turn recorded.` record per turn with calls, findings and attempts. The owner's export of any failed turn |
| Refer to sources by short names (`enable_chat_orchestration_sources_by_name`) | 2 | Plans returned for `selected_documents_missing` should fall to none, and `selected_sources_unused` observations appear in their place |
| Show attempts as one turn (`enable_chat_orchestration_one_turn`) | 3, first part | A turn with a later attempt shows one message. The ledger has an `attempt_replaced` observation for each failed attempt that was followed |

What the run is to decide: the call budget for a turn (from `call_count` and
`step_request_count` per turn), whether the planner should revise a plan after a failure
(from the failure codes of turns whose last attempt failed), and whether refused replies
should be stored for the export.

### 7.7 Not in these builds

Typed replies and strict structured output (principle 2), stacking same-shaped tables and
declared date formats in calculations, the answer check by claims (section 6), and a page that
reads all of its state from the server. Each follows.
