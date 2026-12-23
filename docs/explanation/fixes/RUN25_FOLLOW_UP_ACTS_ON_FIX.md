# A Follow-Up Acts on the Earlier Output It Names

Version: **1.0.262**
Fixed in version: **1.0.262**

## Issue

Three follow-ups in test run 25 were answered about the wrong thing, or with words where an
output was asked for:

- **USFS-03 turn 4** asked to label a whole plan. The turn before had drawn a map. The plan was one
  sentence of text saying the plan was labeled. The map was offered to the planner and not used.
- **FDA-05 turn 3** asked for a chart. The plan's answer step read two earlier answers and no
  data. The 107 records behind the first answer were offered and unread. No chart was made, and
  the reply's note quoted the plan's own description of the chart as what "this run's record
  shows".
- **ARMY-07 turn 3** asked to check "both" layouts. The request had been read as two links of one
  layout. The plan read only the turn that held that layout, and the answer check was given the
  reading as if the person had written it, so it could not find the missing one.

## Root Cause

- **What a follow-up acts on was only words.** The step that reads a follow-up within its
  conversation (the resolver) was shown no output of any turn, and returned a rewritten
  request. Nothing typed said "this map", so no rule could hold the plan to it.
- **Reading an answer looked like reading its data.** An answer step that draws a chart writes it
  from what it reads. Nothing said that an answer it read had records behind it.
- **The reading replaced the person's words.** The answer step and its check received only the
  resolver's version of the request, while the check's instructions called it the person's own
  message.
- **The run's record held the plan's intent.** Each step listed what the plan meant it to deliver,
  and a difference quoted whatever the check's model copied from the record.

## Version

Fixed in **1.0.262**.

## Technical Details

### Files modified

| File | Change |
| --- | --- |
| `functions_orchestration_acts_on.py` | New. What the resolver is shown and may state, what can be bound this turn, and which entries a plan does not meet |
| `functions_orchestration_shown_outputs.py` | `run_named_outputs`: a run's answer, maps, charts, operations, images and files, with the results behind each and its maker |
| `functions_orchestration_planner.py` | The resolver's listing and `acts_on`; the planner contract describes it; the rules are given the turn's available makers |
| `functions_orchestration_schema.py` | Plan rules `changed_output_not_remade`, `acts_on_not_read` and `chart_values_not_bound` |
| `route_backend_orchestration.py` | A run that holds what the request acts on is offered; an answer it acts on is checked from its own current message |
| `functions_orchestration_plan_editing.py` | An edited request no longer carries `acts_on` |
| `functions_orchestration_deliverables.py` | The delivery note for a change that cannot be made |
| `functions_orchestration_executor.py`, `functions_orchestration_execution.py`, `functions_orchestration_composition.py` | The person's words beside the reading; the run's record without the plan's intent |
| `functions_claim_check.py`, `functions_task_completeness.py` | `request_reading`; a difference with the record names a step and a field |
| `config.py` | 1.0.262 |

### What a follow-up acts on

```mermaid
flowchart TD
    L[Each earlier turn the resolver is shown lists its outputs:<br/>answer, map, chart, image, file, operation] --> R[The resolver states acts_on:<br/>which outputs, and change or read]
    R --> V{Every id was listed, once,<br/>with a known relation?}
    V -- no --> A[Asked again with the closed reason]
    V -- yes --> O[The runs that hold those outputs are offered]
    O --> P{The plan reads each one,<br/>or a result it was made from?}
    P -- no --> F[The planner is asked once: acts_on_not_read.<br/>A plan that still does not read it stands]
    P -- yes --> C{For a change: does a step<br/>make the output again?}
    C -- yes, or nothing to change --> G[Plan accepted]
    C -- no, what made it can run --> F2[Refused: changed_output_not_remade.<br/>A plan repeated after that stands, and<br/>the reply says the output was not changed]
    C -- no, what made it is not available --> N[Plan accepted.<br/>The reply says the output was not changed and why]
```

- **The resolver states it.** Each output has an id made for that one call. The resolver names the
  outputs the request is about, each with `change` or `read`, or an empty list when it is about
  none of them. A missing field, an id that was not listed, a repeated id and any other relation
  are refused with a closed reason through the existing correction exchange. The server never
  reads the request for this.
- **A resolver that does not state it usably costs nothing.** It is asked once more. If its next
  reply is no better, or cannot be used at all, the turn goes on from the complete reply it already
  gave, with nothing stated and no rule applied. The turn's ledger records `acts_on_not_stated`.
- **A question states nothing.** When the resolver leaves a question open, nothing is kept.
- **What it names is offered.** The runs that hold those outputs join the turn's offer before the
  lineage of 1.0.250 is followed. An output that is no longer accessible is left out and counted
  for the planner (`acts_on_not_offered`).
- An answer that was edited or masked since is left out and counted the same way. Its kept result
  still holds the original text, which must never be read in its place, so the planner is not told to
  read it. The conversation gives the answer as it stands now.
- That is decided from the answer's own current message, wherever it is in the conversation
  (`_answers_as_they_stand`), with the checks the history applies: ownership, masks, removed and
  blocked messages, and access to a saved analysis. The history given to the models is not widened.
  An answer that is deleted or cannot be checked is left out too, and the turn is still planned.
- **Read.** Some step must bind the output or a result it was made from. A change to an image is
  not held to this: an image is made from its prompt, which the planner already has as a fact.
- **Change.** Some step must make the output again: for an action or an agent, the same one; for an
  image or a file, any step that makes images or files, so a spreadsheet may become a PDF; for a
  chart, also an answer step that draws a chart.
- **When what made it is not available**, for example an action that was turned off, no step is
  asked for. The server adds a line to the reply's delivery notes with the reason.
- **Which plans are held.** First plans, and revisions after a failed attempt. Not a plan the
  person edited, since the edit is their later instruction, and not a revision that states a
  deliverable it does not deliver.

### A chart reads the records behind the answer it reads

A step that draws a chart and reads a composed answer must also read each records result that
answer was made from, when those records are offered (`chart_values_not_bound`). Answers are
followed to the first records behind them. The finding names the records and their row counts.
A chart asked for from an answer with no records behind it is accepted as before.

### No refusal by these rules ends a turn

| Rule | What the planner is told | When the plan still does not meet it |
| --- | --- | --- |
| `acts_on_not_read` | Asked once, as an observation: the same plan is accepted if returned | The plan stands |
| `changed_output_not_remade` | Refused, until the planner repeats itself or has no call left (6 calls in one planning) | The plan stands, and the delivery notes say the earlier output was not changed |
| `chart_values_not_bound` | Refused in the same way | The plan stands. A chart the answer does not show is already reported as not delivered |

A plan that stands is checked against every other rule, and another refusal goes back to the
planner as before. Each one is recorded in the turn's ledger as an observation with the rule's code
and the outcome `stands`, and in a log record with the same rule, so a run review can count them. A
plan opened again in the plan editor is not held to the three rules.

One limit: a plan that would have stood is not kept aside. When the planner is asked and every later
reply then fails for another reason, the turn ends on that other reason, as it does after any
correction.

### The person's words

The answer step and the answer check are given the person's message as the request and, only where
it differs, the resolver's reading as `request_reading`. The check lists what was asked for from
the person's message: a part the reading leaves out is still asked for. A request the person
changed in the plan editor stays the approved request. A turn with nothing to resolve is sent
exactly what it was sent before.

### A difference with the run's record

A step in the record no longer says what it `delivers`. A contradiction that rests on the record
names a step and one of `state`, `reads`, `makes_file` or `files`, both closed choices, and the
server writes the line from that step's own values, for example `this run's record shows the step
"Draw the comparison" makes no file`. One that names neither is not a difference. The statement is
then reported as not confirmed, as any other unconfirmed statement is.

## Behavior change: plans accepted before that are now returned to the planner

The rules were run over the 32 saved plans of 12 run 25 cases.

| Rule | Saved plans it refuses |
| --- | --- |
| `chart_values_not_bound` | FDA-05 turn 3 only |
| `changed_output_not_remade`, with the map stated as changed | USFS-03 turn 4 |
| `acts_on_not_read`, with the answers of the named turns stated as read | ARMY-07 turn 2, USFS-03 turn 3, OIG-10 turns 3 and 4 |
| `acts_on_not_read`, with both layouts stated | ARMY-07 turn 3 |

In ARMY-07 turn 2 the plan revised "the second option" without reading the answer that held it. A
reviewer of the next run should expect the planner to be asked once more on turns like these. That
costs one more planner call and never the turn.

## Testing

- `functional_tests/test_orchestration_run25_standing_rules.py`, through the real planner loop: each
  rule's ending, the delivery note, the ledger's record, and that a plan that stands is held to every
  other rule.

- `functional_tests/test_orchestration_run25_acts_on.py`, on the scrubbed saved turns of the three
  cases (`run25_acts_on.json`): what is listed, each refused statement, the correction, the offer,
  an inaccessible output, a fresh content review, each rule both ways, every capability that shows
  outputs, an unavailable maker, the chart rule over every saved plan, and a resolver that
  never states `acts_on` usably.
- `functional_tests/test_orchestration_run25_person_request.py`: full turns through the answer step
  and the check, an edited request, accepted answers, and the record's line for each field.
- `functional_tests/test_orchestration_run25_failed_reply_lines.py`: a reply with no answer that
  lists finished steps (from 1.0.255) and an output that was not changed states each once, in order.
- `functional_tests/test_orchestration_followup_citation_provenance.py`, through the planning route: a
  follow-up on a sourced answer, one on an answer edited since, a resolver that never states
  `acts_on`, and a check that cannot read the answer. An answer that is unchanged, edited, partly or
  wholly masked, blocked or deleted is checked both in the history and far above it.

## Validation

| Claim | Shown on saved data | Only the next test run can show |
| --- | --- | --- |
| USFS-03 turn 4 | The map of turn 3 is listed with its result and its action. The saved plan is refused when the map is stated as changed | That the resolver states a change of the map, that the planner plans the map step, and that the new map carries the label |
| FDA-05 turn 3 | The saved plan is refused and the 107 records are named | That a chart is then made, or that the answer says why it cannot be |
| ARMY-07 turn 3 | Both layouts are listed. A plan that reads one is refused when both are stated. The check holds the person's "both" | Whether the resolver names both layouts or asks. Nothing typed can show that a reading of "both" is wrong, so this fix gives it a place to be stated and does not guarantee it |
| FDA-05's note | The plan's description is no longer in the record, so it cannot be quoted | Nothing |

## Known Limits

- A wrong statement binds the plan to it: a change the person did not mean costs one output made
  again, and a wrong read costs one more input.
- Outputs of turns run before 1.0.230 have no recorded maps, charts, images or files. Their
  answers are still listed.
