# Findings of the Fourth Test Run

Version: 0.261.514
Fixed in: 0.261.514

## Issue

The fourth test run of the same 40 cases (1 December 2026, build 0.261.510) completed 77 of 100
orchestration turns; the run before it completed 72 of 101. It was read from Application
Insights and from the saved runs. What still failed:

| Group | Failed turns | Cause |
| --- | --- | --- |
| A calculation's program | 11 | The author was sent back 216 times over 73 steps, one finding a call. 13 steps reached six calls with a new finding in hand; 3 ended on a finding it was never given; 14 calls were replies cut for length |
| A model reply cut short or refused | 3 | Only the planner and the calculation author answered a cut reply with a larger budget |
| A file refused for its content | 2 | Not changed here (section 5.1.1 of the proposal, item 1) |
| A turn sent beside an attempt | 1 lost | The page stopped waiting for the next attempt after 21 seconds; the server took 39 to 60 |
| A request that could not be planned | 2 | Two plan rules named no document and no output |
| A wrong answer | 1 | A program passed every check and returned no value for the column the question was about |

One conversation's run list answered HTTP 500 from then on.

## Root cause and change

### The calculation author

| Before | Now |
| --- | --- |
| The validator and the evaluator stopped at the first fault | One pass returns every fault it finds: every step the checks fault, every missing column, every step the data refuses. The first is the correction; the others go with it as `other_rejections` |
| A fault went back only if its check was on a list | Every located fault goes back unless it is a limit, a stop, a changed source or a fault with no place in the program |
| Six calls a step | The turn has one budget of model calls (`chat_orchestration_turn_call_budget`, default 48) over every author and every attempt. A step's author goes on while what it is told is new and the budget is not spent. No attempt follows a failed one once it is spent |
| The first reply had the model binding's own output budget | The author starts one step above it |
| A program that passed every check was run and kept | Its author is shown what it produced: rows read from each dataset, rows after each step, records returned, and for each output field how many records hold no value. It keeps the result or returns another program. Each different result is shown once. A result its author could not be asked about stands |

### A cut or refused reply

The call wrapper (`build_harness_invoke_prompt`) asks again with a doubled output budget when a
reply ends for length, up to the model's output limit, for every caller. A cut reply is not a
call of the caller's own. A refused reply is logged with its kind and, for a content filter,
the categories.

### One turn at a time

- The page waits for the next attempt for as long as the server says the turn goes on.
- A run the server prepared to follow a failed attempt is marked. Until it starts, a reader of
  the failed attempt is still told the turn goes on.
- A new request in a conversation whose last turn has an attempt running, prepared by the
  server, or decided on is answered `409 turn_in_progress`. A worker that died holds the
  conversation for ten minutes at most.
- An attempt the server prepared and could not start is handed back to the person. A plan
  refused at admission is left as saved, as before: it is theirs to retry.
- The turn's summary record is written by its last attempt.

### Reading run history

A reader of a saved run (list, detail, steps, the attempt's last frames, the server's own next
step) no longer proves the checkpoints that run inherited. That proof needs the result service
and is made when a retry is prepared and when it runs. One run that cannot be reconciled is
listed as saved and logged; it no longer fails the list.

### The planner

- `annotation_provenance_records_required`, `tabular_requirement_required` and
  `tabular_complete_records_required` say which outputs or documents, and what satisfies the rule.
- A compose step's tabular requirement is narrowed to the documents a step feeding it reads.
- The request resolver no longer asks the person a question. Its question goes to the planner
  as `request_resolution.open_question`; the planner knows the capabilities, agents and actions,
  and asks it as its own question or plans the work.
- A step that does not produce an output its plan declares is not started again by the server.

### Records added

| Record | What it adds |
| --- | --- |
| `GET /api/v2/orchestration/turns/<turn>/ledger` | Per calculation step: the program and each finding its author was given. Per answer step: the check's verdict on each requirement |
| `Answer check did not pass.` | A count per verdict |
| `The model refused a reply.` | Content filter or model refusal, and the filtered categories |
| `A reply cut at its output budget was asked for again with a larger one.` | Both budgets |
| `The next attempt was prepared and admitted.` | Milliseconds waiting for release, preparing, admitting |
| `Execution admission refused a changed conversation.` | Which message changed, by what happened to it |
| `A listed run could not be reconciled with its saved progress.` | The run and the code |
| `Calculation result given to its author to review.` / `reviewed by its author.` | Whether the author kept the result |
| `Internal comparison work did not complete` | Conversation, turn, run and step |

These are written at INFO or WARNING, so they do not depend on debug logging. The ones at
INFO are harness detail records: they are sent only while Orchestration Harness Telemetry
Logging is on (see `docs/explanation/features/TELEMETRY_LOGGING_SWITCHES.md`).

### Files modified

`functions_tabular_relational.py`, `functions_orchestration_native_results.py`,
`functions_orchestration_correction.py`, `functions_orchestration_checkpoints.py`,
`functions_orchestration_execution.py`, `functions_orchestration_executor.py`,
`functions_orchestration_recovery.py`, `functions_orchestration_context.py`,
`functions_orchestration_schema.py`, `functions_orchestration_planner.py`,
`functions_orchestration_composition.py`, `functions_document_comparison.py`,
`functions_settings.py`, `route_backend_orchestration.py`,
`application/v2_ui/src/lib/orchestrationController.ts`.

### Tests

`functional_tests/test_orchestration_run8_findings.py`, nine tests. Updated:
`test_orchestration_relational_results.py`, `test_orchestration_correction_rule.py`,
`test_orchestration_run7_findings.py`, `test_orchestration_harness_execution.py`.

## Validation

Covered by the tests above. Not run through the deployed application. The measure is the next
run of the same 40 cases.

Not done: constraining the author's reply to the program schema at generation. The schema uses
optional properties and alternatives that strict structured output does not accept as written,
and a format the endpoint refuses costs a call; it needs a run to check.

What to watch in the next run:

- A calculation whose author changes a correct program after reading its result
  (`review_outcome: revised` followed by a failed step).
- Turns that spend the 48-call budget.
- Requests answered `turn_in_progress`.
- Questions the planner asks, or does not ask, where the resolver used to ask.
