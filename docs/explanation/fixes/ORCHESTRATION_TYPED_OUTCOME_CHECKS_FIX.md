# The Answer Check Reads What Each Step Did Fix

**Version:** 1.0.391

## Issue

An orchestrated answer is checked before it is delivered. In test run 27, correct statements about
what a run did were marked as unconfirmed or as different from the run's record:

| Turn | The answer said | The reply's note said |
|---|---|---|
| WF-01, WF-06 and WF-07, the run they started | The workflow is saved and enabled, with its schedule | It could not be confirmed |
| WF-05 turn 1, a proposal | Nothing is created or scheduled until you approve it | The record shows the proposal step completed |
| A proposal over the workflow limit | It cannot be created because the limit is reached | It could not be confirmed |

## Root cause

A statement about the run's own work is asked of the run's record. The record gave each step a
state and nothing about what came of it. The typed facts existed: the answer was written from them.
They were kept with the evidence for other statements, which this kind is not asked of.

"Completed" is also true of a proposal nobody has approved, so the state was read as saying that
the workflow had been created.

## Technical details

### The rule

A step that commits a typed outcome puts it on the run's record, and a statement about the run's
work is checked against it. The code that runs the step writes the outcome: its typed fields, and
one sentence made from them. Nothing reads the answer's or the request's words.

- `workflow_run`: the same entry the answer was given, so the answer and its check cannot differ.
- `workflow_propose`: waiting for approval, unavailable with its reason, or not prepared. A limit
  keeps its numbers.
- `render_file`: the committed file's name, format and number of rows.

What no step stands for is in the turn's context: what the run was refused before it had a step,
and what the person decided on this conversation's earlier proposals.

### Files modified

| File | Change |
|---|---|
| `functions_orchestration_run_record.py` | New. Builds the record, its steps and their outcomes. |
| `functions_claim_check.py` | `outcome` is a field of the record a contradiction can rest on, shown by the outcome's own sentence. |
| `functions_orchestration_composition.py` | `_step_outcomes` gathers the outcomes; `_turn_context_piece` adds `refused` and `earlier_proposals`. |
| `functions_orchestration_workflow_run_outcomes.py` | `workflow_run_step_outcome`. |
| `functions_orchestration_deliverables.py` | `workflow_proposal_step_outcome` and `refused_requests`. |
| `functions_workflow_answer_check.py` | A workflow task's record is built by the same functions. Its content is unchanged. |

### Readers of what changed

| Changed | Readers |
|---|---|
| The run's record | The check's calls for statements about the run, in the compose step and for a retained answer; `record_shows`, which writes a difference; the check that a later step made its file, which reads the state only. |
| The turn's context | Every call that asks for evidence, and the rule that delivers an answer written only from the person's message, which reads the piece's name only. |

A check that is entered again after a restart asks again about a record that changed, because each
verdict is kept by the content of the pieces its call held. The check's version is therefore the
same.

## Limits

- A step whose producer commits no typed outcome, such as a calculation or a search, has the record
  it had.
- The outcome of a file holds no digest: the answer cannot state one.
- A workflow task's record gains outcomes when tasks commit typed results.

## Validation

`functional_tests/test_orchestration_typed_outcome_checks.py`, with statements and plans the run
saved and names and ids replaced:

- WF-01, WF-06, WF-07, WF-05 turn 1 and the limit: with the record as it was, the status the run
  saved; with the outcome, confirmed;
- a statement the outcome contradicts is still stated, in the application's words;
- a refusal and a card decision as facts of the turn;
- a file's rows;
- a passing table turn, whose record and verdicts do not change;
- a plan's execution, whose own facts reach the record.

Updated: `test_orchestration_gap_kinds.py`, for the step the turn's context is built for.
