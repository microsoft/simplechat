# functions_orchestration_workflow_run_outcomes.py
"""How a chat orchestration ``workflow_run`` step ended, and the application-owned text for it.

The run step's statuses, the outcomes of a waited run, and the step summaries the reply's note,
the plan card and the steps that use a waited run's result show. ``functions_orchestration_workflow_runs``
records them and ``functions_orchestration_workflow_results`` reads them, so they sit below both.
"""

from functions_orchestration_run_record import step_outcome


# How a workflow_run step ended. The first three mean a run exists and the step links to it.
WORKFLOW_RUN_STATUS_QUEUED = 'queued'
WORKFLOW_RUN_STATUS_RUNNING = 'running'
WORKFLOW_RUN_STATUS_ALREADY_STARTED = 'already_started'
WORKFLOW_RUN_STATUS_UNAVAILABLE = 'unavailable'
_STEP_SUMMARIES = {
    WORKFLOW_RUN_STATUS_QUEUED: 'Started the saved workflow.',
    WORKFLOW_RUN_STATUS_RUNNING: 'Started the saved workflow.',
    WORKFLOW_RUN_STATUS_ALREADY_STARTED: 'Linked the run this plan already started for the saved workflow.',
    WORKFLOW_RUN_STATUS_UNAVAILABLE: 'The saved workflow was not started.',
}

# How a run step that the server let wait ended. Recorded in the step's retained ``run`` result
# and its sidecar, so the reply's note, the plan card and the steps that use the result agree.
WAIT_OUTCOME_CONSUMED = 'consumed'
WAIT_OUTCOME_TIMEOUT = 'timeout'
WAIT_OUTCOME_POSTED = 'posted'
WAIT_OUTCOME_ENDED = 'ended'
WAIT_OUTCOMES = frozenset({WAIT_OUTCOME_CONSUMED, WAIT_OUTCOME_TIMEOUT, WAIT_OUTCOME_POSTED, WAIT_OUTCOME_ENDED})
# Application-owned step summaries. The waiting one adds the saved name as plain text.
_WAIT_SUMMARIES = {
    WAIT_OUTCOME_CONSUMED: 'The saved workflow finished; its result is ready for this plan.',
    WAIT_OUTCOME_TIMEOUT: 'Still running. Its result will be posted to this chat when it finishes.',
    WAIT_OUTCOME_POSTED: 'The saved workflow finished; its result is posted to this chat separately.',
    WAIT_OUTCOME_ENDED: 'The plan stopped waiting for the saved workflow. Its result will be posted to this chat.',
}
_WAIT_SUMMARIES_UNPOSTED = {
    WAIT_OUTCOME_TIMEOUT: 'Still running. Open its run in Workflows to see the result when it finishes.',
    WAIT_OUTCOME_ENDED: 'The plan stopped waiting for the saved workflow. Open its run in Workflows to see the result.',
}


def _wait_summary(wait):
    outcome = wait.get('outcome') if isinstance(wait, dict) else None
    if outcome not in WAIT_OUTCOMES:
        return _STEP_SUMMARIES[WORKFLOW_RUN_STATUS_QUEUED]
    if outcome in _WAIT_SUMMARIES_UNPOSTED and wait.get('posts_to_chat') is not True:
        return _WAIT_SUMMARIES_UNPOSTED[outcome]
    return _WAIT_SUMMARIES[outcome]


def workflow_run_wait_text(wait):
    """Application-owned text on how a waited run's wait ended, for the step and the steps that use it."""
    return _wait_summary(wait)


# What an answer step is told about each saved workflow its plan started (run 26). The value of
# ``result`` says where the run's result is, so the answer neither invents it nor says it is
# missing. Application-owned codes only. ``in_this_answer`` holds only for a step that reads the
# run; any other step is told ``not_given_to_this_step``.
WORKFLOW_RUN_RESULT_IN_THIS_ANSWER = 'in_this_answer'
WORKFLOW_RUN_RESULT_NOT_GIVEN = 'not_given_to_this_step'
WORKFLOW_RUN_RESULT_POSTED = 'posted_to_this_chat'
WORKFLOW_RUN_RESULT_POSTED_LATER = 'posted_to_this_chat_when_it_finishes'
WORKFLOW_RUN_RESULT_RUN_PAGE = 'on_its_run_page_in_workflows'
WORKFLOW_RUN_RESULT_RUN_FAILED = 'run_failed'
WORKFLOW_RUN_RESULT_RUN_CANCELLED = 'run_cancelled'
WORKFLOW_RUN_RESULT_UNKNOWN = 'unknown'
WORKFLOW_RUN_RESULT_NONE = 'none'


def workflow_run_step_outcome(fact):
    """What came of a workflow_run step, for the run's record (from 1.0.391).

    ``fact`` is what the answer is told of the step (``workflow_run_answer_fact``): the same typed
    values, so an answer and the record it is checked against cannot differ. The sentence states what
    each one says and leaves out what the application does not know.
    """
    name = f'the workflow "{fact["workflow"]}"'
    said = []
    if fact.get('saved') is True:
        said.append(f"{name} is saved and {'enabled' if fact.get('enabled') is True else 'turned off'}")
        if fact.get('schedule'):
            said.append(f"its schedule is {fact['schedule']}")
    subject = 'it' if said else name
    if fact.get('started') is True:
        said.append(f'{subject} was started')
    elif fact.get('started') is False:
        said.append(f"{subject} was not started: {fact.get('not_started') or ''}".rstrip(' :'))
    else:
        said.append(f'whether {subject} started could not be confirmed')
    return step_outcome('; '.join(said), **fact)
