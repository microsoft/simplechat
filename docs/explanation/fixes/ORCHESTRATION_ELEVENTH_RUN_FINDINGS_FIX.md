# Findings of the Eleventh Test Run

Version: 1.0.1
Fixed in: 1.0.1

## Issue

The eleventh test run (4 December 2026, build 0.261.555) ran 50 cases chosen from the tenth
run's 120. It was scored 32 passed, 15 partial and 3 failed (31, 15 and 4 for the same 50
cases the run before). It recorded 103 orchestration turns and 131 runs, of which 40 failed.
It was read from Application Insights and from the code at the deployed commit. The saved
runs were not read.

The files that were lost in the tenth run were delivered: no file failed for a missing
sign-in or for a worker that stopped. Most of the new failures came from one change of
0.261.554.

| Group | Evidence | Cause |
| --- | --- | --- |
| A calculation that "could not be written" | 26 failed runs in 7 cases; 4 turns with no answer. 47 calculations were authored: 22 were accepted and 24 ended on the author's statement that no program can compute the step. 20 statements were the author's first call. 4 came after its own program had run and returned records. 11 of those turns were calculated on a later attempt | From 0.261.554 the author could reply that no program can be written, and the reply ended the step as said. Nothing checked it. The planner's revision planned a calculation again each time |
| Programs at the step limit | 4 programs were exactly 32 steps long and 5 were returned for being longer; one step ended on that finding | A program may hold 32 steps. A calculation over eight to ten tables needs more |
| A Word file and a PDF refused three times | 8 file attempts in 2 turns, each `invalid_data`. Other Word files rendered in the same hour | The renderer has about seventy checks of report content and reported every one as the same code. The planner's revision kept the content and gave the file step a new name, so the same content was refused again |
| Web search | 10 searches failed between 19:54 and 20:01 UTC while 8 others succeeded. One step sent the same request 6 times, 8 seconds apart inside an attempt and a minute apart between attempts. One research step ended twice on one failed search among several | The provider says why a run failed in the run's record, as a code. The error that reached the step held it only inside a sentence, so every failure was "the service reported an error" and was tried again at once. A failed search inside a research step ended the step with no reason at all |
| A request that could not be planned | Planning ended at its second attempt of six | The planner returned a step that is not an object, twice. The finding listed the fields a step may have and an empty list of unknown fields |
| A turn that could not finish | One turn failed `context_unavailable` during its answer check | A message of the conversation changed or stopped being readable while the run worked. The error says which; neither log site recorded it. Not established |
| An agent's form | The page said "This response was interrupted" above a form. The answer after the form was listed before the first question, and one was empty | A turn that stopped for a form was saved as interrupted. The answer written after the form had no `timestamp`, and nothing checked that it held anything |
| A failed attempt that was not followed | One turn; the planner's revision had been accepted | The saved configuration changed three times in seven minutes during the run, so the attempt could no longer be continued. By design |

## What changed

### The calculation author's statement

- The statement names one thing: an operation, a column, a dataset or a limit. The server
  checks the name.
  - An operation the schema has, a column or dataset the preparation holds, a limit the
    schema does not have, or a limit no program of this step has reached: the statement is
    returned to its author as a finding, with what the schema or the preparation holds.
  - A statement that names nothing is returned with the four kinds it may name.
  - An operation the schema does not have, a column or dataset the preparation does not
    hold, or a limit a program of this step was returned for: the statement stands, with the
    fact that was checked, and the planner is given it as before.
- A returned statement is a finding like any other. The author is asked again while the
  finding is new, and the same statement twice ends the step.
- After a program has run, the program that ran is the one its author is shown with the
  finding.
- A program may hold 64 steps.

### Files refused for their content

- Every refusal of report content names its rule and the markup names and counts that go
  with it: a table whose rows differ in cell count (with the counts), a tag or an attribute
  that is not supported (with its name and what is allowed), a link scheme, a link to a
  place the file does not have, an image that was not supplied, and the others. No text of
  the content is in a refusal.
- The rule is logged with the file attempt and saved on the failed step.
- The planner is given the rule and which step wrote the content.
- A revised plan in which a file step reads content that the same format was refused for
  is refused (`refused_content_rendered_again`). The planner writes a step that writes the
  content again and makes the file from that.

### Web search

- After a failed search the provider's run record is read for its code, within five
  seconds. A code is kept only when it is a short name.
- `rate_limit_exceeded` is a request limit (`provider_rate_limited`): the step waits 60
  seconds before its one retry in place. An HTTP 429 waits the same.
- `invalid_prompt` is a request the provider will not run (`provider_request_refused`):
  the same plan is not run again, and the planner is asked for another.
- Any other code, or none, is a provider failure as before.
- A research step whose search failed reports what the provider said, as a web search step
  does. It ended "could not complete".
- Every failed search is logged with its status, the provider's HTTP status and code.

### Planner

- A step that is not an object is refused with what it was (an array, a string, a number)
  and, for an array or a string, how many items it held.

### An agent's form in chat

- A turn that stopped for a form is recorded as waiting on the person, and the page does
  not say it was interrupted.
- The answer written after a form carries the time the conversation is ordered by. The same
  is added to the answer written after a credential request.
- An answer after a form that holds nothing says the agent wrote no reply. The agent is not
  invoked again.
- While the form's card is continuing the work itself, it says so and shows no button.

### Logging

- What changed in a conversation under a run, and whose message, at the two sites that
  recorded only the refusal.
- What a calculation's author said was missing, by kind, and which check answered it.
- The values of seven new fields are kept by the log layer.

## Files modified

- `application/single_app/functions_orchestration_native_results.py`
- `application/single_app/functions_tabular_relational.py`
- `application/single_app/functions_office_file_renderers.py`
- `application/single_app/functions_orchestration_rendering.py`
- `application/single_app/functions_orchestration_executor.py`
- `application/single_app/functions_orchestration_schema.py`
- `application/single_app/functions_orchestration_plan_successor.py`
- `application/single_app/route_backend_orchestration.py`
- `application/single_app/foundry_agent_runtime.py`
- `application/single_app/functions_web_search_results.py`
- `application/single_app/functions_orchestration_adapters.py`
- `application/single_app/route_backend_chats.py`
- `application/single_app/route_backend_user_input.py`
- `application/single_app/route_backend_action_credentials.py`
- `application/single_app/functions_chat_retry.py`
- `application/single_app/functions_orchestration_context.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_orchestration_execution.py`
- `application/single_app/functions_appinsights.py`
- `application/v2_ui/src/lib/chatRetryAttempts.ts`
- `application/v2_ui/src/components/chat/UserInputCards.tsx`

## Testing

- New `functional_tests/test_orchestration_run15_findings.py` (7 tests).
- `functional_tests/test_orchestration_relational_results.py`: 4 cases added to the test
  that runs a calculation's authoring on the real services: a statement that is refuted and
  followed by a program, one that stands, one that names nothing twice, and one made after
  a program had run.

## What the changes of 0.261.554 and 0.261.555 showed

- File renders: 51 attempts, 43 completed, median 31 seconds (115 the run before). Each
  made 7 to 17 checks of its source result.
- Database calls: 4.06 million in 108 minutes, about 630 a second (about 990 a second the
  run before).
- No file failed for a missing sign-in, no request was refused with `turn_in_progress`,
  and no page was left on Stop.
- Plan revision: asked for 29 times, accepted 28 times, applied 27 times.
- Findings returned without detail: 3 of 72.
- Gather again was off, so it is not measured.

## Not changed, and not established

- The author's stated reasons were not read: the log holds their length only, and the saved
  runs were not read. Whether the step limit was the reason is not established.
- Why ten searches failed is not established. The provider's code is logged from this
  version.
- A research step still ends when one of its searches fails. Reading what the other
  searches returned and reporting the one that failed is not built.
- The checks a Word or PDF file makes are run when the file is rendered. Running them when
  the content is written, as a slide deck's are, is not built: a chart or an image is placed
  in the content between the two.
- The sign-in session: the platform's session ended for every tab in the same second, and
  its renewal address answers 401 once it has. The application received almost no request
  for three minutes and refused none. By the page's code it then says that sign-in is
  required; the test reported no notice. Not reproduced.
- Which message changed under the turn that ended `context_unavailable`.
- None of this is measured until the next run.
