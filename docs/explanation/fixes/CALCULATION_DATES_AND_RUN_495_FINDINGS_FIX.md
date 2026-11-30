# Calculation Dates, Correction Loops and 0.261.495 Run Findings Fix

Fixed in version: **0.261.498**

Six changes from the test run on 0.261.495 (230 recorded turns, 195 completed), and a list of
what that run showed that is **not** changed here, with the reason and what is needed to go
further.

No instruction text was added or changed to steer a model. The calculation language gained
operations, and its own description (the schema its author is given) states them as it states
every other operation. Everything else a model is now told, it is told in a typed finding.

The numbers below are counts of log records from that run. A log record holds codes, counts and
positions only, so they say what happened and where, not what any file or message contained.

## 1. A date column could be compared and nothing else

### Issue

22 of the 35 turns that did not complete ended in the calculation step. The largest single
cause was dates: 35 findings in 31 steps, and 20 of those steps failed.

- 29 findings were a `min`, `max` or `sum` measure over a date column, refused as "not a
  number". "The latest date for each group" could not be written.
- 6 findings were arithmetic on a date. There was no way to subtract two dates or to move one.
- A comparison with `value_type: date` reads the calendar day only, so two times on the same
  day could not be told apart.

### Root cause

`aggregate_precise_tabular_values` parsed every value as a decimal. The expression grammar had
no date operation. `_parse_date_value` keeps the first ten characters of a value.

### Change

- **Measures.** An aggregate measure takes an optional `value_type`: `number` (as before, when
  omitted), `date` or `datetime`. A `min` or `max` measure with `date` or `datetime` returns the
  earliest or latest value as ISO 8601 text. Any other operation that declares dates is refused
  when the program is read (`measure_value_type`): a sum or a count of dates is not a date.
- **Differences.** `date_diff{op,start,end,unit}` is the number `end` minus `start`. `days`
  counts calendar days and leaves the time of day out. `seconds` reads the date and time. Both
  are exact, so an author who wants hours divides the seconds inside `round`, as every other
  division that does not terminate is written.
- **Shifts.** `date_add{op,value,amount,unit}` moves a date by a whole number of days or
  seconds. A date stays a date; a date and time stays a date and time.
- **Time of day.** A comparison takes `value_type: datetime`, which orders the date and time.
  `value_type: date` is unchanged.
- **Nothing is inferred.** A date column read as numbers is still a finding. It names the kind
  it found (`date_text`) and the type it expected, and the author declares the type. A cell
  that is empty or is not ISO 8601 text is a finding too, for a date measure exactly as an
  empty cell is for a sum. A date with a time zone offset and one without are never ordered or
  subtracted as if they shared a zone.
- The date operations belong to the precise grammar the calculation language uses. The older
  transformation format other features use is unchanged.

Files: `functions_tabular_transformations.py`, `functions_tabular_relational.py`.

## 2. The program author was stopped while it was still correcting

### Issue

The calculation step gave its author three calls, whatever happened in them. In 48 of the
steps that used all three, no finding repeated the one before it: the author was correcting,
each time something different, and was stopped. In every step where the author was given the
same finding twice in a row, the step failed; the extra call bought nothing.

### Root cause

`LOWERING_MAX_CALLS = 3` counted calls. Nothing looked at whether the author was making
progress.

### Change

One rule, in the new `functions_orchestration_correction.py`, used by this loop and by the
planner's (item 4):

> The author is asked again while the finding it is given is one it has not been given before,
> and never past the loop's ceiling on calls.

- A finding is what the author is told: its category, its check, its position, its location
  and the names it lists. The rejected program is not part of it.
- The ledger of findings is saved with the step's state, so a step that resumes after an
  interruption still knows what its author was told. A state saved before this version reads
  as an empty ledger.
- A finding carried in from the previous attempt of the same step was given to the author too.
  Meeting it again on the first call ends the attempt after one call.
- A stop on a repeated finding is saved. The step entered again does not call its author again.
- The ceiling is 6 calls (`LOWERING_MAX_CALLS`). It bounds cost. It is not how many
  corrections a program is expected to need.

Files: `functions_orchestration_correction.py`, `functions_orchestration_native_results.py`,
`functions_orchestration_checkpoints.py`.

## 3. A reply cut at its output limit was asked for again on the same limit

### Issue

17 replies in 12 calculation steps ended at the output limit before they held a whole program.
Each was asked for again with the same limit. All 12 steps failed.

### Change

A reply cut at its budget is a finding for the server, which set the budget. The next call is
given twice the budget, up to the model's declared output limit.

- The identity of this finding includes the budget it is answered with. When the budget cannot
  grow, the second cut reply is the first finding again and the step stops by the rule in
  item 2, after two calls and not three.
- A response length configured on the model is its owner's limit and is not exceeded. For such
  a model the budget does not grow.
- The harness model call takes `metadata["output_tokens"]` for one call and offers
  `larger_output_tokens(used)`. A request with the larger reply reserved is checked against
  the model's context window by the check that already runs.

Files: `functions_orchestration_execution.py`, `functions_orchestration_native_results.py`.

## 4. The planner was given three attempts, whatever it was told

### Issue

118 of 218 planned turns had their plan returned for correction. 10 turns could not be planned.
8 of those ended on a third refusal that was not the one before it. One ended at its second
attempt on a rule that is not returned for correction. One was cut at its output limit on the
first call and was not asked again. No turn whose planner repeated a refusal was planned.

### Change

- The planner's loop follows the rule in item 2. What the planner is told is the text of its
  correction, so the same correction a second time ends planning, and a new one continues. The
  ceiling is 5 corrections (`PLAN_REPAIR_ATTEMPTS`).
- A planner reply cut at its budget is asked for again with twice what the cut reply had
  spent, within the planner model's declared output limit. What it had spent is read from the
  reply's usage, because the endpoint applies a larger budget than the one requested to models
  that reason.
- The final record of a request that could not be planned carries `attempt_limit`.

20 tests listed in `functional_tests/known_failures.txt` pass again. They script two planner
replies for a plan the planner does not repair, and the planner had asked for a third.

File: `functions_orchestration_planner.py`.

## 5. A question with no fields was told only "fields missing"

### Issue

An agent may ask the person a question through a function that takes one specification. The
function was called 5 times in the run. All 5 specifications had the same fault: no fields
under `requested_schema.properties`. Each was returned to its model once, as 0.261.495
arranged. No model called again, and no question opened. The finding named the rule and
nothing else.

### Change

The finding now says where the fields belong and what was there instead, as kinds and counts:

- `argument_path` (`requested_schema.properties`), `expected_type` and `minimum_properties`
- `requested_schema_kind` and `properties_kind`: `missing`, `null`, `string`, `array`,
  `empty_object` and so on
- `read_names`, the three names a specification is read by, and `unread_name_count`, how many
  names it held that are not read

The kinds and the count are logged, so the next run shows what shape the models wrote. No
part of a question is logged or echoed.

Files: `functions_orchestration_schema.py`, `functions_action_credential_runtime.py`.

## 6. A message that was not sent left no sign

### Issue

In one conversation three messages typed after a question had opened never reached the
server. The server logged no admission and no error for them.

### Change

The composer's `submit` returned without a word in four states: a response in progress, no
permission to post, an upload not ready, and a workflow result still opening. Each now shows a
message that says which it is and what to do.

This makes the refusal visible. It does not establish why the page was in that state; see
open item A.

File: `application/v2_ui/src/components/chat/Composer.tsx`.

## Diagnostics added

- `native_schema_path` on a returned calculation program: which part of the program failed
  its schema, by the schema's own names and positions. The run's 8 `maxItems` findings could
  not be assigned to an array without it.
- `finding_new` and `reply_budget` on a returned calculation program.
- `reply_budget_used` and `reply_budget` when the planner is asked again after a cut reply.

## Not fixed in this change

Each item says what the run showed, why it is not changed here, and what is needed.

### A. Messages lost while a question is open

- **Known.** The question came from the request resolution step. The server admitted nothing
  for the three later messages and returned no error in the whole run, and it does accept a
  new message after a question in other conversations. So the messages were stopped in the
  page. The composer stops a send while the page believes a response is in progress.
- **Why not fixed.** The page state was not reproduced. `settleOrchestrationTurn` has several
  early returns that leave the in-progress flag set; which one applied, if any, is a guess.
- **Needed.** A reproduction in a browser with the console open, or the console and network
  log from the session where it happened. Useful details: whether the Stop button was showing,
  and whether the typed text stayed in the box. From 0.261.498 the message the composer shows
  says which state it was in.

### B. A conversation missing from the chat list, opening blank from its link

- **Known.** The server answered the conversation's type request successfully once.
- **Why not fixed.** Not traced; request records are sampled, so a missing record proves
  nothing.
- **Needed.** The conversation's identifier and the browser's network log for the list and
  the page.

### C. A Stop button beside a failure message, and one failure message per automatic retry

- **Known.** Both are the same behaviour. After a run fails on a step that can be attempted
  again, the server starts the next attempt itself. Each attempt is a run of its own and saves
  its own message, and the next attempt runs with no page listening. 43 turns had two or three
  runs; 14 ended completed.
- **Why not fixed.** It is a change of design, not a defect in the code as written: one
  message for a turn, a visible "trying again" state, and a page that follows the continued
  run. It changes what is saved and what the page shows, and has to be checked in a browser.
- **Needed.** A decision between holding the failure message until the last attempt ends and
  replacing it when the next attempt starts.

### D. The composer shows fewer selected sources after a turn

- **Known.** In all 55 conversations with more than one turn, the server received the same
  number of selected sources on every turn. No turn ran on fewer files.
- **Why not fixed.** Where the composer's smaller number comes from is not traced.
- **Needed.** A reproduction, or the saved selection of the affected messages, which needs
  read access to the conversation's records.

### E. The calculation program's schema is not enforced when the model writes

- **Known.** The call asks for JSON and carries the schema in the request. 31 findings were
  departures from the schema: 15 a required property, 8 a property the schema does not
  define, 8 an array longer than allowed.
- **Why not fixed.** Enforcement by the endpoint needs every object closed and every property
  required, and has no `oneOf`. The expression grammar has no schema at all: it is described
  in text. A translated schema that the endpoint refuses would cost one of the step's calls
  each time, and it cannot be tried without the deployed model.
- **Needed.** A check against the deployed endpoint of which schema keywords it accepts, then
  the expression grammar written as a schema. For the array limits, the next run's
  `native_schema_path` shows which arrays are too short.

### F. "The plan does not use all selected documents"

- **Known.** 78 corrections, as common with one to three selected documents as with twenty.
  A follow-up turn that needs no file must still use every selected one.
- **Why not fixed.** Letting a plan leave a selected document unused changes what a selection
  means, and how the person is told. That is a product decision.
- **Needed.** The decision. With it, the plan can state which selected documents the request
  does not need, and the server can record and show it.

### G. The question function's single text parameter

- **Known.** The specification's shape is described in the function's description, and the
  whole specification arrives as one text parameter.
- **Why not fixed.** Typed parameters change what the model is shown, and that cannot be
  tried without the deployed model. The logs do not hold what the models wrote, by design.
  Item 5 makes the finding say where, which is the part that can be verified offline.
- **Needed.** The next run's `requested_schema_kind`, `properties_kind` and
  `unread_name_count`, which show the shape the models write.

### H. An action step in a request about files only

- **Known.** One run bound ten documents to an action step; its model made no function call
  twice and the step failed. Two turns could not be planned because of an action step's
  document binding rules.
- **Why not fixed.** Why the planner chose an action is in the plan's content, which the logs
  do not hold. A typed "this action cannot do that" result going back to the planner is a
  change of design.
- **Needed.** The plans of those turns.

### I. File steps

- **Known.** 4 of 7 failed file steps had no input because the calculation before them
  failed; items 1 to 3 address those. 2 Word files were refused as invalid data and 1
  PowerPoint file was not found after rendering.
- **Why not fixed.** The three render failures were not traced.
- **Needed.** The render records of those three runs.

### J. Answers whose content was wrong or unexpected

Stale shelter and bed counts, "yesterday" read as the wrong day, a debt split, the person's
first name appearing in answers, and two agent cases. None can be traced from logs that hold
no content.

- **Needed.** The conversations' answers and plans. For the first name: the saved memory of
  the test account, which is loaded into every turn and is the likely source.

### K. Not verified here

- Nothing was run against the deployed model. Every check is an offline test.
- Whether the overlapping-times case is fixed depends on how its file writes times. ISO 8601
  text is read. "2:30 PM" and "5/3/2026" are not, and are never guessed.
- Whether item 3 helps the 12 steps of this run depends on whether the model has a configured
  response length.
- The request resolution step (2 attempts), the question finding (2) and the action finding
  (1) still count attempts. The run showed no failure caused by those limits.

## Testing

- `functional_tests/test_orchestration_correction_rule.py` (new): the rule, the budget, the
  saved state, the identity of a program finding, and the composer's four refusals.
- `functional_tests/test_tabular_relational_calculations.py`: date measures, differences,
  shifts, date and time comparisons, every refusal and its location, and the grammar the
  author is given pinned to the operations the runtime accepts.
- `functional_tests/test_orchestration_relational_results.py`: four different findings then a
  program (5 calls), the ceiling (6 calls), a repeated finding (2 calls, stop saved), a
  finding carried from the previous attempt (1 call), a budget that grows and one that cannot.
- `functional_tests/test_orchestration_document_planning_recovery.py` and
  `test_orchestration_planner_contract_recovery.py`: a repeated refusal, a third and fourth
  different refusal, the ceiling, and a cut planner reply with and without a known limit.
- `functional_tests/test_orchestration_harness_execution.py`: the per-call output budget and
  a configured response length.
- `functional_tests/test_guided_user_input_orchestration.py` and `test_guided_user_input.py`:
  the located finding for each shape of a specification with no fields.
- Tests that scripted one refused reply three times now expect two calls.

### Before and after

| Case | Before | After |
|------|--------|-------|
| Latest date per group | Refused: not a number | ISO 8601 text |
| Days or seconds between two dates | Not expressible | `date_diff` |
| Two times on one day | Equal under `date` | Ordered under `datetime` |
| Program author, a new finding each call | Stopped at call 3 | Asked up to call 6 |
| Program author, the same finding again | Asked a third time | Stopped at call 2 |
| Reply cut at its budget | Same budget again | Twice the budget, to the model's limit |
| Planner, a new refusal each time | Stopped at attempt 3 | Asked up to attempt 6 |
| Planner reply cut on the first call | Planning failed | Asked again with a larger budget |
| Question with no fields | "fields missing" | Path, kinds and unread names |
| Send refused by the composer | Nothing shown | A message naming the state |
