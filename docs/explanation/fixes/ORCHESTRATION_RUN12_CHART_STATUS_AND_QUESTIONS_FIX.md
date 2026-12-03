# A Chart With No Values, A Question's Planning Status, And Two Unexpected Questions

Version: 0.261.552
Fixed in: 0.261.552

## Issue

Three things the eighth test run (2 to 3 December 2026, build 0.261.546) left open after
0.261.549. Each was read from the saved run and from Application Insights before anything
was changed.

| Finding | Evidence | Cause |
| --- | --- | --- |
| A chart drawn with no values | One turn asked for the federal deficit of five fiscal years and a simple chart. The reply held a bar chart whose five values were all empty, and the chart was reported as delivered | The web search returned excerpts without the annual figures. The answer step is told to include a requested chart and not to invent values, so it wrote the chart with no values. The server checked only that a chart block was there |
| A question's planning status left at running | Five turns of the run paused for a file and then completed. All five questions still read `planning_status: running` in their saved messages, and no other question in those five conversations does. One more question reads `failed` although the second attempt of its turn completed | The planning worker set the status from the frames it read. A run that paused and was finished later, an attempt the server started after a failed one, and a retry the person started all ended where no worker was reading |
| Two clarification questions the test did not expect | One turn was asked how often a "repeatable" review should run. One was asked which of two selected document sets is "the quality file" | The planner's judgment in both. See below |

## What changed

### A chart with no values

- A chart block whose datasets hold no number is found by its shape
  (`charts_without_values`). One number is enough. A block that is not a chart with a list
  of datasets is not judged.
- Its author is told once: the chart's own title, how many labels it has and, for each
  dataset, its label, how many values it lists and how many are numbers. The finding says
  what the server accepts: numbers the supplied results hold, or no chart and a sentence
  saying which values are missing.
- It is an observation, not a refusal. A chart that comes back with numbers is kept. A reply
  that still has none stands, and asking for the chart again is skipped, because that would
  ask for the empty one back.
- A chart that still holds no number is left out of the content. The step's saved record
  says how many were left out.
- The run reports the chart as not delivered: "The results held no values to chart." The
  reply opens as a partial one, and a retry runs the step again.

### A question's planning status

- Every attempt says on its question how it ended, when it ends
  (`settle_planning_attempt`, called where a run is finalized). It does not depend on any
  worker reading the attempt's frames.
- The planning worker uses the same function, so the two cannot disagree.
- A later attempt that completes replaces an earlier failure, and the failure's error text
  goes with it.
- Only a question whose run the server started is settled, and only to how a run ended. A
  question still being planned, waiting for an answer or for review, or whose planning was
  cancelled or interrupted is left alone.
- A question that cannot be read never fails the run that ended.

### The two unexpected questions: left as they are, by decision

| Case | Who asked | What it was given | Reading |
| --- | --- | --- | --- |
| "Build a repeatable readiness review that combines the communications checks and the training-site preparation file" | The planner (reason `user_intent`). The request resolver did not ask | The request, 10 selected sources, and the offer to propose a workflow | The planner read "repeatable" as recurring work, planned a workflow, and asked for its cadence. The workflow instructions tell it to ask for a missing cadence and never invent one. The choices included "Manual only" |
| "Build a repeatable mock-inspection preparation process from the quality file" | The request resolver, whose question went to the planner, which asked (reason `source_selection`) | The request and 21 selected sources from two named sets | The planner named both sets in its question, so it had their names. "The quality file" is singular and two sets were selected |

In both cases the test sent its next prompt as a new message and the question was never
answered.

Nothing that would have answered either question existed and was withheld from the model
that asked. Both are judgment, so no prompt text was added to suppress them.

**Decided 3 December 2026 by the project owner: leave them.** A question is a correct
outcome for a request that reads two ways. The product is unchanged. What changes is the
test:

- A clarification form is answered with the choice that matches the case as written, and
  the question and the choice are recorded with the result. The test's rule had been to
  leave forms unanswered, so a fair question ended its turn.
- A choice that would create, approve or run a workflow or an agent, or write outside the
  conversation, is still not taken.
- Where a case means one document set, only that set is selected.

The test's own catalog lists the second case as a workflow case, which is how the planner
read "repeatable" in both.

Considered and not taken:

- Proceeding on a stated assumption where the answer would change neither the sources read
  nor the steps run. It changes what a question is.
- Counting a turn that ends on a question separately in the test's scoring.

## Files modified

- `application/single_app/functions_orchestration_deliverables.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/functions_orchestration_planning.py`
- `application/single_app/route_backend_orchestration.py`

## Testing

New `functional_tests/test_orchestration_chart_without_values.py` (7 tests) and
`functional_tests/test_orchestration_question_planning_status.py` (10 tests):

- The chart of the run is found, with its title, labels and counts. A chart with one number,
  with points, or of another shape is not.
- An empty chart is taken out of a reply and nothing else is. A reply that is only an empty
  chart is left as it is.
- On the real services: the empty chart, the one correction that states its facts, the reply
  without it, "The results held no values to chart", and the step marked to run again. A
  chart given its numbers after the finding is delivered. A chart that has numbers gets no
  correction.
- A question's status follows a failed attempt and then a retry that no planning worker
  reads. Saying the same thing twice writes nothing. Questions in six other states are left
  alone.

## Not changed, and not established

- A question whose plan the person approved by hand keeps `awaiting_review` after its run
  ends. Its row is read from the run, which is right. Its saved status is not settled,
  because that status also decides whether the question may be planned again.
- A chart drawn by a gathering step from exact rows is not affected: it has numbers.
- None of this is measured until the next run.
