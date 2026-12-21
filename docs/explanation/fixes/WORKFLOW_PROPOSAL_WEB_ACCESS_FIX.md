# Workflow proposal web access fix

Fixed in version: **1.0.320**.

Application version tracking: `application/single_app/config.py`.

## Issue

A workflow proposed in chat to check public web pages every weekday was saved as a task on the
default model with no tools. Its run made one model request, with no web search and no page read,
and answered that nothing new was found. The run's answer check found the answer unsupported and a
requirement missing, yet the task was marked succeeded, the run completed, and the alert said
"Run completed". In the same conversation, asking to run it now failed four times: the plan's own
web search step failed with `provider_failed` each time, and the answer that depended on it was
skipped as `dependency_unavailable`.

Three things went wrong:

1. **A proposal could not say a task reads the web.** `task_actions` named only Microsoft 365,
   OpenAPI, MCP and other agent actions. A task on the default model with no kinds was saved
   without tools, and workflows created from chat keep their earlier shape (no `chat_execution`),
   so nothing at run time knew the task needed the web.
2. **A run delivered with gaps read as a plain success.** Since 1.0.273 an answer whose check
   does not pass is delivered with notes saying what was not confirmed, as in chat. The task is
   `succeeded` and the run `completed`, which is right, but the run itself carried nothing that
   said so: not its list row, not its alert, and not what chat read of it.
3. **A search the provider stopped read as unexplained.** The provider's run ended incomplete.
   `describe_web_search_exception` collects the run's status and `incomplete_details.reason`,
   but `provider_condition` never read them, so the search was typed `provider_failed` and made
   again. The log kept only the lengths of the two values (10 and 14 characters). `incomplete`
   and `content_filter` are the provider's names of those lengths; that the value was
   `content_filter` is an inference, since the value itself was not recorded.

## Root cause

- The closed list of task kinds (`WORKFLOW_TASK_ACTION_KINDS`) had no kind for the web, so the
  planner had no typed way to say what the task needed, and the server had nothing to check.
- The run record summarized task errors (`task_error_count`) but not answers delivered with
  points to confirm, although each task's report already had the fact (`task_completeness`).
- `provider_facts` had no field for the provider's incomplete reason, and the log's closed-code
  keys did not include the provider's run status or incomplete reason.

## Technical details

### A. Tasks that read the web

- `functions_orchestration_registry.py`: `WORKFLOW_TASK_ACTION_KINDS` gains `web_search` and
  `url_fetch` (`WORKFLOW_WEB_TASK_KINDS`). `workflow_task_web_kinds(settings, url_access_allowed)` gives
  the kinds this user's workflows may use: the capability must be one orchestration may use, and
  `url_fetch` also needs URL Access for the user. The chat route decides URL Access from the
  request's roles (`is_url_access_enabled_for_user`) and passes it down through
  `build_workflow_planning_context(..., url_access_allowed=...)`, so the registry does not import
  the source review service. It fails closed.
- `functions_orchestration_workflow_context.py`: the planning context's
  `model_capabilities.action_kinds`, projected to the planner as `default_model.action_kinds`,
  include those kinds. The links the user gave this turn are kept server-only as `user_urls`
  (`request_urls` finds them the way a chat message's are found).
- `functions_orchestration_planner.py`: the proposal instructions say a task whose work is on the
  public web lists `web_search`, or `url_fetch` for links the user gave, and runs on the default
  model. The hand-off instructions say `default_model` describes proposed workflows only, because
  a hand-off task can't declare web access.
- `functions_orchestration_workflows.py`: the server writes a task's `web_access` from
  `task_actions` for a task on the default model. A task that reads linked pages must name each
  page by its full link, each one the user gave (`workflow_linked_pages_invalid`, one repair). When
  only a web kind is missing, the card's reason is `web_access_unavailable`.
- `functions_workflow_drafts.py`: the blueprint's task field `web_access` becomes the task's
  `chat_execution` in `selected` mode with those capabilities required. A run then goes through
  the chat runtime, and a required capability that is unavailable or fails cannot succeed with a
  model-only answer (the existing `selected` rule). Accepting a proposal, or an edited proposal,
  whose task reads linked pages writes the URL Access grant from the accepting user's roles, as
  the save route does; a payload still cannot supply it.
- `WorkflowProposalCard.tsx`: the reason text and the labels "Web search" and "Reading linked
  pages".
- Workflows already saved are not changed (no migration).

### B. Runs delivered with points to confirm

- `functions_workflow_answer_check.py`: `delivered_with_points_to_confirm(summary)` and
  `run_points_to_confirm(task_results)`. `functions_workflow_run_steps.points_to_confirm` uses the
  same rule.
- `functions_workflow_runner.py`: the run record saves `points_to_confirm`, the number of answers
  delivered with points to confirm. The status is unchanged. A run alert for such a run adds
  "(points to confirm)" to its title and a first line saying the final check could not confirm
  everything in the answer.
- `functions_workflow_result_reader.py` and `functions_workflow_result_followup.py`: an excerpt of
  such an answer is marked, and what chat reads of the run says, below that output, that it was
  delivered with points to confirm.
- `WorkflowRunHistory.tsx`: the run list shows a "Points to confirm" badge next to the status.

### C. A search the provider's content filter stopped

- `functions_provider_conditions.py`: `provider_facts` keeps `incomplete_reason` in its closed
  form, read from the error's cause chain or a run record. `content_filter`
  (`PROVIDER_REFUSED_INCOMPLETE_REASONS`) is `provider_request_refused` with
  `repeats_on_retry`, so the same search is not made again and the plan is told the request was
  refused.
- `functions_appinsights.py`: `provider_run_status`, `provider_incomplete_reason` and
  `provider_run_read` are kept as closed codes in the log, so the value is readable next time.

### Files modified

`functions_orchestration_registry.py`, `functions_orchestration_workflow_context.py`,
`functions_orchestration_workflows.py`, `functions_orchestration_planner.py`,
`route_backend_orchestration.py`, `functions_workflow_drafts.py`,
`functions_workflow_answer_check.py`, `functions_workflow_run_steps.py`,
`functions_workflow_runner.py`, `functions_workflow_result_reader.py`,
`functions_workflow_result_followup.py`, `functions_provider_conditions.py`,
`functions_appinsights.py`, `v2_ui/src/components/chat/WorkflowProposalCard.tsx`,
`v2_ui/src/components/workflows/WorkflowRunHistory.tsx`, `config.py`.

## Testing

- `functional_tests/test_workflow_web_access_proposals.py` (new, 17 tests): the kinds offered to
  the planner with web search on and off and with URL Access off or role-gated; `user_urls` kept
  out of the planner's view; links found as chat finds them; a `web_search` task accepted with
  `web_access` and a ready card; `[[]]` unchanged; `web_access_unavailable`; the linked-page rule;
  the draft's `chat_execution`; an agent task refused; the URL Access grant only from roles; the
  run's count and the alert line; the note chat reads; a content-filtered search refused and the
  log's closed codes.
- `functional_tests/test_workflow_draft_service.py`: a model task that reads the web is created
  with `chat_execution` `selected` and `web_search` required, and refused on an agent.
- `functional_tests/test_run21_provider_condition_policy.py`: the facts shape includes
  `incomplete_reason`.
- Planner goldens recaptured (handoff, results, runs) for the new instructions, the two kinds in
  the `task_actions` schema and `default_model`.

## Validation

Proved on the saved proposal and run of the case that found this, read without changing them:

| | Before | After |
| --- | --- | --- |
| The saved proposal, `task_actions [[]]` | Task saved with no tools | Unchanged: no `web_access` (no migration) |
| The same proposal with `[["web_search"]]` | Not expressible | Task `web_access ["web_search"]`, saved with `chat_execution` `selected`, `web_search` required |
| The saved run (`completed`, task `succeeded`, answer `incomplete`, `delivered_with_gaps`) | Run read as a plain success | `points_to_confirm: 1`, status still `completed`; alert line "Delivered with points to confirm" |
| A web search whose provider run ended incomplete on `content_filter` | `provider_failed`, made again | `provider_request_refused`, not made again |

The saved failed search steps kept only `provider_failed`, so C is proved on the typed facts, not
on that run's own value. The next run's log will show the provider's incomplete reason.
