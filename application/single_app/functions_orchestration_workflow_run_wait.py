# functions_orchestration_workflow_run_wait.py
"""Waiting inside a chat plan for a quick saved workflow run.

With Wait For Quick Workflows In Chat on, a plan that starts one of the user's saved workflows
with ``workflow_run`` may wait for that run to finish and hand its result to a later ``compose``
step. Only a *quick* workflow qualifies. Whether a workflow is quick is decided here, on the
server, from the saved workflow definition and the deployment's settings, never from anything a
model wrote.

``SAVED_WORKFLOW_RUN_WAIT_KIND`` is the plan step wait kind for such a wait. Other features, such
as plan replay, import it to refuse a step that waits on a saved workflow run.
"""

import logging
from datetime import datetime, timedelta

from functions_m365_workflow_binding import M365_ACTIVE_STATES
from functions_orchestration_workflow_availability import workflow_results_configured, workflow_runs_configured


SAVED_WORKFLOW_RUN_WAIT_KIND = 'saved_workflow_run'
WORKFLOW_RUN_WAIT_SETTING = 'enable_chat_orchestration_workflow_run_wait'

# A plan holds a chat turn's continuation open while it waits, so only a short, single-pass
# workflow is worth waiting for. Five tasks covers the "gather, analyze, summarize" digests users
# start from chat while keeping a run's expected length inside the wait cap.
QUICK_RUN_MAX_TASKS = 5
# How deep the loop check walks a workflow's flow before refusing it as too deep to verify.
QUICK_RUN_FLOW_MAX_DEPTH = 32
QUICK_RUN_LOOP_KINDS = frozenset({'for_each', 'repeat_until'})
# Publication policies that finish a task only after a person approves it or indexing completes.
QUICK_RUN_REVIEW_POLICIES = frozenset({'approved', 'indexed_ready'})
# A waiting plan resumes in the background without the user's sign-in, so a plan that also uses
# any of these, which need the signed-in session or evaluate the caller's roles when they run,
# never waits.
SESSION_NEEDING_CAPABILITIES = frozenset({
    'web_search', 'url_fetch', 'deep_research', 'agent_invoke', 'action_invoke',
    'workflow_handoff', 'workflow_propose',
})
WAIT_MARKER_VERSION = 1

# The wait's bound. A wait never starts with less than a minute left: a shorter one would end before
# most quick runs report back, and the plan would only add a timeout notice.
WAIT_MIN_SECONDS = 60
# Time the plan keeps for itself after the wait: a scheduler tick and a lease for the continuation
# that notices the run finished, before the steps that use the result each get a step timeout.
WAIT_RESERVE_SECONDS = 90
# How long the chat post-back stays held after the wait's deadline. The continuation that ends the
# wait comes back within a tick and a lease of the deadline, about 75 seconds, so the hold outlives
# that, and it lapses on its own if the plan never comes back.
WAIT_HOLD_GRACE_SECONDS = 120

QUICK_RUN_REASON_WAIT_DISABLED = 'wait_disabled'
QUICK_RUN_REASON_INVALID = 'invalid_workflow'
QUICK_RUN_REASON_NOT_PERSONAL = 'not_personal'
QUICK_RUN_REASON_NOT_DURABLE = 'not_durable'
QUICK_RUN_REASON_DELETING = 'deleting'
QUICK_RUN_REASON_M365_ACTIVE = 'm365_active'
QUICK_RUN_REASON_ONE_TIME = 'one_time'
QUICK_RUN_REASON_LOOP = 'loop'
QUICK_RUN_REASON_STRUCTURED = 'structured_workflow'
QUICK_RUN_REASON_APPROVAL = 'approval_required'
QUICK_RUN_REASON_RUN_AS = 'm365_run_as'
QUICK_RUN_REASON_REVIEW = 'publication_review'
QUICK_RUN_REASON_FILE_SYNC = 'file_sync'
QUICK_RUN_REASON_NO_TASKS = 'no_tasks'
QUICK_RUN_REASON_TOO_MANY_TASKS = 'too_many_tasks'

# App-owned text for each reason. None of it names a workflow, so it is safe in any answer.
QUICK_RUN_REASON_TEXT = {
    QUICK_RUN_REASON_WAIT_DISABLED: 'Waiting for a workflow in chat is turned off.',
    QUICK_RUN_REASON_INVALID: "The workflow couldn't be checked, so the plan won't wait for it.",
    QUICK_RUN_REASON_NOT_PERSONAL: 'Only your own personal workflows can be waited for in chat.',
    QUICK_RUN_REASON_NOT_DURABLE: 'Only a workflow with durable execution on can be waited for in chat.',
    QUICK_RUN_REASON_DELETING: 'The workflow is being deleted.',
    QUICK_RUN_REASON_M365_ACTIVE: 'The workflow is waiting on Microsoft 365, so the plan won\'t wait for it.',
    QUICK_RUN_REASON_ONE_TIME: "A one-time hand-off workflow can't be waited for in chat.",
    QUICK_RUN_REASON_LOOP: "A workflow with For each or Repeat until steps can't be waited for in chat.",
    QUICK_RUN_REASON_STRUCTURED: "A structured workflow can't be waited for in chat.",
    QUICK_RUN_REASON_APPROVAL: "A workflow with a task that needs approval can't be waited for in chat.",
    QUICK_RUN_REASON_RUN_AS: "A workflow that runs as a Microsoft 365 user can't be waited for in chat.",
    QUICK_RUN_REASON_REVIEW: "A workflow that waits for a review or for indexing can't be waited for in chat.",
    QUICK_RUN_REASON_FILE_SYNC: "A workflow that uses File Sync can't be waited for in chat.",
    QUICK_RUN_REASON_NO_TASKS: "A workflow with no tasks can't be waited for in chat.",
    QUICK_RUN_REASON_TOO_MANY_TASKS: (
        f'Only a workflow with at most {QUICK_RUN_MAX_TASKS} tasks can be waited for in chat.'
    ),
}


def wait_configured(settings):
    """Whether an administrator turned on waiting for quick workflows, with everything it needs.

    The wait starts a saved workflow, reads its result and, when the wait runs out, relies on the
    run's result being posted back to the chat. So Run Workflows From Chat and Use Workflow Results
    In Chat must be on too. Only a real boolean ``True`` turns the wait on.
    """
    settings = settings if isinstance(settings, dict) else {}
    if settings.get(WORKFLOW_RUN_WAIT_SETTING) is not True or not settings.get('allow_user_workflows'):
        return False
    return workflow_runs_configured(settings) and workflow_results_configured(settings)


def quick_run_reason_text(reason):
    """The app-owned explanation for a quick-run refusal code."""
    return QUICK_RUN_REASON_TEXT.get(reason, QUICK_RUN_REASON_TEXT[QUICK_RUN_REASON_INVALID])


def _flow_has_loop(node, depth=0):
    """Whether a flow holds a For each or Repeat until node, or nests too deep to tell."""
    if depth > QUICK_RUN_FLOW_MAX_DEPTH:
        return True
    if isinstance(node, dict):
        kind = node.get('kind')
        if isinstance(kind, str) and kind in QUICK_RUN_LOOP_KINDS:
            return True
        return any(_flow_has_loop(value, depth + 1) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(_flow_has_loop(value, depth + 1) for value in node)
    return False


def _run_as_set(value):
    if value is None:
        return False
    return not isinstance(value, str) or bool(value.strip())


def _waits_for_review(task):
    publication = task.get('publication')
    if publication is None:
        return False
    if not isinstance(publication, dict):
        return True
    policy = publication.get('completion_policy')
    if policy is None:
        return False
    return not isinstance(policy, str) or policy.strip().lower() in QUICK_RUN_REVIEW_POLICIES


def _uses_file_sync(workflow):
    if str(workflow.get('trigger_type') or '').strip().lower() == 'file_sync':
        return True
    config = workflow.get('file_sync')
    if config is None:
        return False
    return not isinstance(config, dict) or bool(config.get('enabled'))


def quick_run_eligibility(workflow, settings):
    """Return ``(True, None)`` when a plan may wait for a run of ``workflow``, else ``(False, reason)``.

    ``workflow`` is the stored workflow document; ``settings`` the deployment's settings. Pure and
    deterministic: it reads nothing and changes nothing. Every rule must hold, and anything this
    cannot read refuses:

    1. The wait is configured, and the workflow is the user's own personal workflow (no group),
       with durable execution on, not being deleted and not paused on Microsoft 365. Only a
       durable run records its progress where a later continuation can read it; a group workflow
       is not the user's alone to wait for.
    2. It is not a one-time hand-off workflow. A hand-off is large work handed out of the chat on
       purpose, and its result is always posted back.
    3. Its flow has no For each or Repeat until node, whose length depends on the data.
    4. It is not a structured workflow. Its result can't be read back into a chat answer.
    5. No task needs approval, which waits for a person.
    6. It does not run as a Microsoft 365 user, which can pause for that user's sign-in.
    7. No task finishes only after a review or indexing completes.
    8. It neither starts on File Sync nor runs a File Sync first, which waits for files to sync.
    9. It has between one and ``QUICK_RUN_MAX_TASKS`` tasks.
    """
    if not wait_configured(settings):
        return False, QUICK_RUN_REASON_WAIT_DISABLED
    if not isinstance(workflow, dict):
        return False, QUICK_RUN_REASON_INVALID
    if workflow.get('group_id'):
        return False, QUICK_RUN_REASON_NOT_PERSONAL
    if workflow.get('durable_execution') is not True:
        return False, QUICK_RUN_REASON_NOT_DURABLE
    if workflow.get('deleting'):
        return False, QUICK_RUN_REASON_DELETING
    status = workflow.get('status')
    if isinstance(status, str) and status in M365_ACTIVE_STATES:
        return False, QUICK_RUN_REASON_M365_ACTIVE
    origin = workflow.get('origin')
    if workflow.get('one_time') is True or (isinstance(origin, dict) and origin.get('one_time') is True):
        return False, QUICK_RUN_REASON_ONE_TIME
    flow = workflow.get('flow')
    if _flow_has_loop(flow):
        return False, QUICK_RUN_REASON_LOOP
    if workflow.get('definition_version') == 3 or flow not in (None, {}, []):
        return False, QUICK_RUN_REASON_STRUCTURED
    tasks = workflow.get('tasks')
    if not isinstance(tasks, list) or not all(isinstance(task, dict) for task in tasks):
        return False, QUICK_RUN_REASON_INVALID
    if any(isinstance(task.get('approval'), dict) and task['approval'].get('required') for task in tasks):
        return False, QUICK_RUN_REASON_APPROVAL
    if _run_as_set(workflow.get('m365_run_as_user_id')):
        return False, QUICK_RUN_REASON_RUN_AS
    if any(_waits_for_review(task) for task in tasks):
        return False, QUICK_RUN_REASON_REVIEW
    if _uses_file_sync(workflow):
        return False, QUICK_RUN_REASON_FILE_SYNC
    if not tasks:
        return False, QUICK_RUN_REASON_NO_TASKS
    if len(tasks) > QUICK_RUN_MAX_TASKS:
        return False, QUICK_RUN_REASON_TOO_MANY_TASKS
    return True, None


def headless_request_context(request_context):
    """The caller's own request context as a resumed continuation sees it.

    A waiting plan resumes in the background, without the user's sign-in: no roles, no email and
    no native bridge. Everything else is the caller's own context, unchanged.
    """
    context = dict(request_context) if isinstance(request_context, dict) else {}
    context.update({'user_roles': [], 'user_email': None, 'native_bridge_for_step': None})
    return context


def headless_capability_ids(settings, request_context, candidate_ids, *, export_catalog=None):
    """The candidate capabilities a resumed continuation can still use. Any failure returns none."""
    settings = settings if isinstance(settings, dict) else {}
    candidates = {value for value in candidate_ids or () if isinstance(value, str)}
    if not candidates:
        return frozenset()
    try:
        from functions_orchestration_registry import resolve_available_capability_ids

        available = resolve_available_capability_ids(
            settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'),
            request_context=headless_request_context(request_context), candidate_ids=candidates,
            export_catalog=export_catalog,
        )
    except Exception as exc:  # noqa: BLE001 - a plan that can't be checked simply doesn't wait
        from functions_appinsights import log_event

        log_event(
            '[ChatOrchestrationWorkflowRunWait] Headless capability check failed; the plan will not wait.',
            extra={'error_type': type(exc).__name__}, level=logging.WARNING,
        )
        return frozenset()
    return frozenset(value for value in available if value in candidates)


def with_headless_capability_ids(workflow_planning, settings, request_context, available_ids, *,
                                 export_catalog=None):
    """Add what a resumed continuation can still use to a planning context with the wait marker.

    The planner and the plan editor call this with the caller's own request context and the
    capabilities this request offers. A context without the marker comes back unchanged, so with
    waiting off nothing is computed. A plan revision reuses the turn's stored context, so the
    marker is dropped when waiting is no longer configured.
    """
    marker = workflow_planning.get('workflow_run_wait') if isinstance(workflow_planning, dict) else None
    if not isinstance(marker, dict) or marker.get('ready') is not True:
        return workflow_planning
    if not wait_configured(settings) or (isinstance(settings, dict) and settings.get('require_member_of_workflow_user')):
        return {key: value for key, value in workflow_planning.items() if key != 'workflow_run_wait'}
    available = [value for value in available_ids or () if isinstance(value, str)]
    ids = headless_capability_ids(settings, request_context, available, export_catalog=export_catalog)
    return {**workflow_planning, 'workflow_run_wait': {**marker, 'headless_capability_ids': sorted(ids)}}


def workflow_run_wait_ready(workflow_planning):
    """Whether this planning context carries the server's wait marker.

    The marker is added only when an administrator configured the wait and the conversation and
    user allow it, so without it a plan is checked exactly as it was before waits existed.
    """
    marker = workflow_planning.get('workflow_run_wait') if isinstance(workflow_planning, dict) else None
    return isinstance(marker, dict) and marker.get('ready') is True


def workflow_run_wait_possible(workflow_planning):
    """Whether any plan made with this planning context could wait for a workflow run."""
    marker = workflow_planning.get('workflow_run_wait') if isinstance(workflow_planning, dict) else None
    headless = marker.get('headless_capability_ids') if isinstance(marker, dict) else None
    return (
        workflow_run_wait_ready(workflow_planning)
        and isinstance(headless, (list, tuple)) and {'workflow_run', 'compose'} <= set(headless)
    )


def waitable_projection(projection, workflow_planning):
    """The planner's projection, with every ``waitable`` flag removed when no plan could wait.

    The flags are what the planner's wait instructions key on, so the instructions appear only
    when the server would accept a wait. A projection without flags comes back unchanged.
    """
    catalog = projection.get('catalog') if isinstance(projection, dict) else None
    entries = catalog.get('workflows') if isinstance(catalog, dict) else None
    if not isinstance(entries, list) or not any(
        isinstance(entry, dict) and 'waitable' in entry for entry in entries
    ):
        return projection
    if workflow_run_wait_possible(workflow_planning):
        return projection
    stripped = [
        {key: value for key, value in entry.items() if key != 'waitable'} if isinstance(entry, dict) else entry
        for entry in entries
    ]
    return {**projection, 'catalog': {**catalog, 'workflows': stripped}}


def projection_offers_wait(projection):
    """Whether the planner's projection marks any workflow as one a plan may wait for."""
    catalog = projection.get('catalog') if isinstance(projection, dict) else None
    entries = catalog.get('workflows') if isinstance(catalog, dict) else None
    return isinstance(entries, list) and any(
        isinstance(entry, dict) and entry.get('waitable') is True for entry in entries
    )


def _enabled(step):
    return step.get('enabled', True) is not False


def _named_and_bound(step):
    """The step ids a step names, and ``(step_id, output_name, optional)`` for each input binding."""
    names, bindings = set(), []
    depends_on = step.get('depends_on')
    for value in depends_on if isinstance(depends_on, list) else ():
        if isinstance(value, str):
            names.add(value)
    inputs = step.get('inputs')
    for value in inputs.values() if isinstance(inputs, dict) else ():
        binding = value.get('binding') if isinstance(value, dict) else None
        if isinstance(binding, dict) and isinstance(binding.get('step_id'), str):
            names.add(binding['step_id'])
            bindings.append((binding['step_id'], binding.get('output_name'), value.get('optional') is True))
    return names, bindings


def reads_run_step(steps, step, run_step_id, available):
    """Whether a step is given a run step's result, directly or in an answer written from it.

    ``available`` holds the step ids whose results exist: an optional input whose producer did not
    complete gives a step nothing. Only input bindings count, since a dependency alone carries no
    content.
    """
    by_id = {item.get('step_id'): item for item in steps or () if isinstance(item, dict)}
    pending, seen = [step], set()
    while pending:
        for producer, _output, _optional in _named_and_bound(pending.pop())[1]:
            if producer not in available or producer in seen:
                continue
            if producer == run_step_id:
                return True
            seen.add(producer)
            if isinstance(by_id.get(producer), dict):
                pending.append(by_id[producer])
    return False


def waited_run_consumers_valid(steps, final_response, run_step_id):
    """Whether a waited run's result reaches only the answer and its files, and the answer needs it.

    The same masking rule as ``workflow_results``: a step that names the run step, or names a step
    that does, is tainted, and only ``compose`` may name a tainted step, so no analysis, agent or
    action can copy the run's result out of the answer. The one other reader is a ``render_file``
    step whose content is an answer step's text (run 26, WF-02): its file is authorized against the
    same result on every read (``authorize_waited_run_file``), so it is masked as the answer is. It
    never reads the run step itself, and no step names it. The answer must also really need
    the result: the final response selects an enabled ``compose`` step that binds the run's ``run``
    output through a required input, or that reaches such a step through required inputs of
    enabled ``compose`` steps only. A reader whose text never reaches the answer, or reaches it
    only through an optional input, could let the plan finish without the result while the
    post-back is held for the plan, so such a plan does not wait. The final response never selects
    the run step itself.
    """
    steps = [step for step in steps or () if isinstance(step, dict)]
    if not isinstance(run_step_id, str) or not run_step_id:
        return False
    final_step_id = final_response.get('step_id') if isinstance(final_response, dict) else None
    if not isinstance(final_step_id, str) or final_step_id == run_step_id:
        return False
    named, bound = {}, {}
    for step in steps:
        named[id(step)], bound[id(step)] = _named_and_bound(step)
    tainted, files = {run_step_id}, set()
    changed = True
    while changed:
        changed = False
        for step in steps:
            step_id = step.get('step_id')
            if step_id in tainted or step_id in files or not named[id(step)] & tainted:
                continue
            if not isinstance(step_id, str) or step.get('capability_id') not in ('compose', 'render_file'):
                return False
            (tainted if step['capability_id'] == 'compose' else files).add(step_id)
            changed = True
    for step in steps:
        if named[id(step)] & files:
            return False
        if step.get('step_id') in files and any(producer == run_step_id for producer, *_ in bound[id(step)]):
            return False
    readers = set()
    changed = True
    while changed:
        changed = False
        for step in steps:
            step_id = step.get('step_id')
            if (
                step_id in readers or not isinstance(step_id, str) or not _enabled(step)
                or step.get('capability_id') != 'compose'
            ):
                continue
            if any(
                not optional and ((producer == run_step_id and output == 'run') or producer in readers)
                for producer, output, optional in bound[id(step)]
            ):
                readers.add(step_id)
                changed = True
    return final_step_id in readers


def waited_run_file_sources(plan, step):
    """The waited run steps whose result a ``render_file`` step's file holds, by the plan's own bindings."""
    waits = plan.get('workflow_run_waits') if isinstance(plan, dict) else None
    if not isinstance(waits, dict) or not waits or not isinstance(step, dict):
        return []
    if step.get('capability_id') != 'render_file':
        return []
    steps = [item for item in plan.get('steps') or () if isinstance(item, dict)]
    known = {item.get('step_id') for item in steps}
    return [step_id for step_id in waits if reads_run_step(steps, step, step_id, known)]


# Arguments with which a plan asks its answer step for something besides the text it is given.
_ANSWER_ADDING_ARGUMENTS = ('visuals', 'workflows', 'tabular_requirement', 'annotation_provenance_input')
_ANSWER_TEXT_KINDS = frozenset({'text-v1', 'markdown-v1'})


def _run_input_beside_earlier_results(step):
    """The one required input bound to a step's ``run`` output, when every other is an earlier turn's result."""
    found = None
    for name, value in step['inputs'].items():
        binding = value.get('binding') if isinstance(value, dict) else None
        if not isinstance(binding, dict):
            return None
        if isinstance(binding.get('existing_result'), str) and binding.get('step_id') is None:
            continue
        if (
            found is not None or not isinstance(binding.get('step_id'), str)
            or binding.get('output_name') != 'run' or value.get('optional') is True
        ):
            return None
        found = name
    return found


def run_only_answer_input(step, final_step_id):
    """The input holding the run an answer step is given and no other work of its plan, or None.

    The plan adds nothing beside a run's result when that result is the only thing of the plan its
    answer step is given, the step writes one plain text or Markdown output, and it asks for no
    visual, saved workflow, calculation or annotation. An earlier turn's result is not the plan's
    work and may be bound too: each run-now turn of run 26 also bound the message that proposed the
    workflow. Whether such an answer shows the result or works on it can't be
    told from its shape, so the planner states it (``saved_run_result``; from 1.0.409). Only typed
    plan facts are read, never the step's instruction. The caller checks that the input is a
    waited run.
    """
    if (
        not isinstance(step, dict) or step.get('capability_id') != 'compose' or not _enabled(step)
        or not isinstance(final_step_id, str) or step.get('step_id') != final_step_id
    ):
        return None
    inputs, outputs = step.get('inputs'), step.get('outputs')
    if not isinstance(inputs, dict) or not isinstance(outputs, list) or len(outputs) != 1:
        return None
    output = outputs[0] if isinstance(outputs[0], dict) else {}
    if output.get('kind') not in _ANSWER_TEXT_KINDS or output.get('profile'):
        return None
    arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
    if any(arguments.get(name) for name in _ANSWER_ADDING_ARGUMENTS):
        return None
    return _run_input_beside_earlier_results(step)


def as_written_run_input(step, final_step_id):
    """The input whose run's text the plan states is the whole answer as it is, or None.

    Such an answer is the run's own final text, delivered as the workflow wrote it: written again
    by a model, it lost details the workflow had stated (run 26, WF-04). A step that states
    nothing, as every plan saved before 1.0.409, is written by the answer step.
    """
    name = run_only_answer_input(step, final_step_id)
    arguments = step.get('arguments') if name is not None else None
    return name if isinstance(arguments, dict) and arguments.get('saved_run_result') == 'as_is' else None


def run_result_choice_problem(steps, final_response, waits):
    """Which compose step's ``saved_run_result`` choice a new plan has to correct: ``(step, rule)`` or None.

    An answer step given a waited run and no other work of the plan states the choice (``run_result_choice_missing``); its
    values are the closed set the argument's schema checks. ``as_is`` on any other step would be a
    promise the plan can't keep, so it is refused (``run_result_as_is_not_applicable``).
    ``work_on`` there says what the step does anyway and is accepted.
    """
    final_step_id = final_response.get('step_id') if isinstance(final_response, dict) else None
    for step in steps or ():
        if not isinstance(step, dict) or step.get('capability_id') != 'compose' or not _enabled(step):
            continue
        choice = (step.get('arguments') or {}).get('saved_run_result')
        applies = run_only_answer_input(step, final_step_id) is not None and any(
            producer in (waits or {}) for producer, _output, _optional in _named_and_bound(step)[1]
        )
        if applies and choice is None:
            return step, 'run_result_choice_missing'
        if not applies and choice == 'as_is':
            return step, 'run_result_as_is_not_applicable'
    return None


def with_standing_plan(workflow_planning):
    """The planning context for a saved plan checked again, with no planner to ask for a choice."""
    marker = workflow_planning.get('workflow_run_wait') if isinstance(workflow_planning, dict) else None
    if not isinstance(marker, dict):
        return workflow_planning
    return {**workflow_planning, 'workflow_run_wait': {**marker, 'standing_plan': True}}


def _single_run_step(steps):
    """The plan's one enabled workflow_run step and its enabled capabilities, or None.

    A plan waits only when nothing in it needs the user's session, which is checked before
    anything else so the signed-in user's catalogs can't change the outcome, and only when it
    starts exactly one workflow.
    """
    enabled = [step for step in steps if _enabled(step)]
    capability_ids = {step.get('capability_id') for step in enabled}
    if capability_ids & SESSION_NEEDING_CAPABILITIES:
        return None
    runs = [step for step in enabled if step.get('capability_id') == 'workflow_run']
    if len(runs) != 1:
        return None
    run = runs[0]
    arguments = run.get('arguments') if isinstance(run.get('arguments'), dict) else {}
    handle = arguments.get('workflow')
    if not isinstance(run.get('step_id'), str) or run.get('optional') is True or not isinstance(handle, str):
        return None
    return run, handle, capability_ids


def compute_workflow_run_waits(steps, final_response, workflow_planning):
    """Decide, on the server, which workflow_run step of a plan waits for its run.

    Returns ``{step_id: {'version': 1, 'workflow': handle}}`` for the one step that waits, or
    ``{}``. ``workflow_planning`` is the request's server-only planning context: the wait marker
    is present only when an administrator configured the wait, its catalog entries carry
    ``waitable`` only for workflows ``quick_run_eligibility`` accepted, and
    ``headless_capability_ids`` lists what a resumed continuation can still use. Nothing a model
    wrote is read: a step waits only when every rule holds, and anything unreadable refuses.
    """
    wait = workflow_planning.get('workflow_run_wait') if isinstance(workflow_planning, dict) else None
    if not isinstance(wait, dict) or wait.get('ready') is not True:
        return {}
    headless = wait.get('headless_capability_ids')
    if not isinstance(headless, (list, tuple, set, frozenset)):
        return {}
    steps = [step for step in steps or () if isinstance(step, dict)]
    found = _single_run_step(steps)
    if found is None:
        return {}
    run, handle, capability_ids = found
    if not capability_ids <= {value for value in headless if isinstance(value, str)}:
        return {}
    from functions_orchestration_workflow_run_catalog import workflow_run_catalog_entry

    entry = workflow_run_catalog_entry(workflow_planning, handle)
    if not isinstance(entry, dict) or entry.get('waitable') is not True:
        return {}
    if not waited_run_consumers_valid(steps, final_response, run['step_id']):
        return {}
    return {run['step_id']: {'version': WAIT_MARKER_VERSION, 'workflow': handle}}


def stored_workflow_run_waits(marker, steps, final_response):
    """Keep a stored plan's wait marker only where it still fits the plan exactly.

    Used when a saved plan is validated again without a planning context, for example before it
    runs. The marker was computed by the server when the plan was made, and the run step checks
    the workflow and the settings again when it starts.
    """
    if not isinstance(marker, dict) or len(marker) != 1:
        return {}
    steps = [step for step in steps or () if isinstance(step, dict)]
    found = _single_run_step(steps)
    if found is None:
        return {}
    run, handle, _capability_ids = found
    entry = marker.get(run['step_id'])
    if (
        not isinstance(entry, dict) or set(entry) != {'version', 'workflow'}
        or entry.get('version') != WAIT_MARKER_VERSION or entry.get('workflow') != handle
    ):
        return {}
    if not waited_run_consumers_valid(steps, final_response, run['step_id']):
        return {}
    return {run['step_id']: {'version': WAIT_MARKER_VERSION, 'workflow': handle}}


def waited_run_dependents(steps, run_step_id):
    """How many enabled steps use the waited run step's result, directly or through another step."""
    steps = [step for step in steps or () if isinstance(step, dict) and _enabled(step)]
    reached = {run_step_id}
    changed = True
    while changed:
        changed = False
        for step in steps:
            step_id = step.get('step_id')
            if isinstance(step_id, str) and step_id not in reached and _named_and_bound(step)[0] & reached:
                reached.add(step_id)
                changed = True
    return len(reached) - 1


def _aware_moment(value):
    if isinstance(value, str) and value:
        try:
            value = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        return None
    return value


def workflow_run_wait_deadline(*, now, execution_deadline_at, cap_seconds, step_timeout_seconds, dependents):
    """When a plan stops waiting for its run: at the admin cap or the plan's own time budget.

    Before its budget runs out the plan keeps ``WAIT_RESERVE_SECONDS`` plus a step timeout for each
    step that uses the result, so it can still write its answer after the wait. Returns None, so the
    plan doesn't wait, when less than ``WAIT_MIN_SECONDS`` would be left or a bound can't be read.
    """
    moment = _aware_moment(now)
    budget_end = _aware_moment(execution_deadline_at)
    if moment is None or budget_end is None or type(cap_seconds) is not int or cap_seconds <= 0:
        return None
    if type(step_timeout_seconds) not in (int, float) or step_timeout_seconds < 0:
        return None
    count = dependents if type(dependents) is int and dependents > 0 else 1
    reserve = timedelta(seconds=WAIT_RESERVE_SECONDS + step_timeout_seconds * count)
    deadline = min(moment + timedelta(seconds=cap_seconds), budget_end - reserve)
    if deadline - moment < timedelta(seconds=WAIT_MIN_SECONDS):
        return None
    return deadline


def workflow_run_hold_until(deadline):
    """How long the chat post-back stays held for a wait that ends at ``deadline``."""
    moment = _aware_moment(deadline)
    return None if moment is None else moment + timedelta(seconds=WAIT_HOLD_GRACE_SECONDS)


def plan_runs_headless(steps, settings, request_context, *, export_catalog=None):
    """Whether a resumed continuation could still run every enabled step of this plan.

    Checked again when the run step starts, against the settings and catalogs of that moment, so a
    plan that would stall without the user's sign-in never waits. Any doubt returns False.
    """
    single = _single_run_step(steps or [])
    if single is None:
        return False
    if isinstance(settings, dict) and settings.get('require_member_of_workflow_user'):
        return False
    capability_ids = {value for value in single[2] if isinstance(value, str)}
    if not capability_ids:
        return False
    available = headless_capability_ids(settings, request_context, capability_ids, export_catalog=export_catalog)
    return capability_ids <= set(available)


__all__ = [
    'QUICK_RUN_FLOW_MAX_DEPTH',
    'QUICK_RUN_LOOP_KINDS',
    'QUICK_RUN_MAX_TASKS',
    'QUICK_RUN_REASON_APPROVAL',
    'QUICK_RUN_REASON_DELETING',
    'QUICK_RUN_REASON_FILE_SYNC',
    'QUICK_RUN_REASON_INVALID',
    'QUICK_RUN_REASON_LOOP',
    'QUICK_RUN_REASON_M365_ACTIVE',
    'QUICK_RUN_REASON_NOT_DURABLE',
    'QUICK_RUN_REASON_NOT_PERSONAL',
    'QUICK_RUN_REASON_NO_TASKS',
    'QUICK_RUN_REASON_ONE_TIME',
    'QUICK_RUN_REASON_REVIEW',
    'QUICK_RUN_REASON_RUN_AS',
    'QUICK_RUN_REASON_STRUCTURED',
    'QUICK_RUN_REASON_TEXT',
    'QUICK_RUN_REASON_TOO_MANY_TASKS',
    'QUICK_RUN_REASON_WAIT_DISABLED',
    'QUICK_RUN_REVIEW_POLICIES',
    'SAVED_WORKFLOW_RUN_WAIT_KIND',
    'SESSION_NEEDING_CAPABILITIES',
    'WAIT_MARKER_VERSION',
    'WAIT_HOLD_GRACE_SECONDS',
    'WAIT_MIN_SECONDS',
    'WAIT_RESERVE_SECONDS',
    'WORKFLOW_RUN_WAIT_SETTING',
    'as_written_run_input',
    'compute_workflow_run_waits',
    'headless_capability_ids',
    'headless_request_context',
    'plan_runs_headless',
    'projection_offers_wait',
    'quick_run_eligibility',
    'quick_run_reason_text',
    'reads_run_step',
    'run_only_answer_input',
    'run_result_choice_problem',
    'stored_workflow_run_waits',
    'wait_configured',
    'waitable_projection',
    'waited_run_file_sources',
    'waited_run_consumers_valid',
    'waited_run_dependents',
    'with_headless_capability_ids',
    'with_standing_plan',
    'workflow_run_hold_until',
    'workflow_run_wait_deadline',
    'workflow_run_wait_possible',
    'workflow_run_wait_ready',
]
