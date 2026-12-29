# functions_orchestration_failures.py
"""The failure vocabulary of orchestration steps: codes, their fixed messages, and what they mean.

Version: 1.0.189
Implemented in: 1.0.181

Only application-owned text may cross a failure boundary. ``build_failure`` is the one way a
failure is made: an unknown code becomes ``step_failed``, and every field a failure carries is
bounded here. ``failure_is_transient`` and ``transient_retry_wait_seconds`` say whether a step
that failed this way is tried again in place, and after how long.

These names were defined in ``functions_orchestration_schema`` until 1.0.181. They live here so
the provider-condition policy and the model-failure helpers can read them without importing the
plan schema, which reaches most of the application. This module imports only the Microsoft 365
source names and the storage failure code, neither of which imports orchestration modules. The
schema module still binds every name defined here, so its readers are unchanged.
"""

import hashlib
import json
import re

from blob_container_readiness import STORAGE_FAILURE_CODE, STORAGE_FAILURE_MESSAGE
from functions_call_outcomes import CALL_FAILED, CALL_NOT_FOUND, CALL_RETURNED
from functions_m365_operations import M365_SOURCES


def _bounded_text(value, limit):
    """A trimmed string, cut to ``limit`` characters."""
    if value is None:
        return ''
    text = str(value).strip()
    if len(text) > limit:
        text = text[:limit].rstrip()
    return text


# Shown wherever a saved plan from the removed legacy contract is opened, rerun, edited,
# restored or continued. One stable sentence, so every surface says the same thing.
LEGACY_PLAN_MESSAGE = (
    "This plan was created by an earlier orchestration version and can't be opened or "
    "rerun. Start a new request."
)
LEGACY_PLAN_CODE = 'legacy_plan'

FAILURE_CONTRACT_VERSION = 1
# An answer held because its check says it states a gap in what was gathered (from 0.261.555).
ANSWER_STATES_GAP_CODE = 'answer_states_gap'
# What each code says, as the end of a sentence ("Briefing failed: this step timed out"), so the
# words that keep their capital there are the ones written with it here (from 1.0.381).
# ``FAILURE_MESSAGES`` is the same text as a sentence of its own.
_FAILURE_CLAUSES = {
    'user_cancelled': 'you stopped this run. Already submitted external actions may still finish.',
    'step_timeout': (
        'this step did not finish before its time limit. An admin can raise the step timeout '
        'under Admin Settings > Orchestration > Chat Orchestration > Limits.'
    ),
    'run_timeout': 'the run reached its total time limit before all work could finish.',
    # A file step whose file nothing was working on any more (from 1.0.19).
    'output_wait_limit': (
        'this step waited for its file, and nothing was working on that file any more, so the '
        'wait was ended.'
    ),
    # A workflow's wait on its own work that reached its end (from 1.0.381).
    'wait_limit': 'the work this step waited for did not finish in time, so the wait was ended.',
    # The output a workflow task waited for, when it ended without a result to use (from 1.0.381).
    'background_output_unreadable': (
        'the background output this step waited for could not be read as its final result. Nothing was '
        'used in its place.'
    ),
    'background_output_failed': 'the background output this step waited for failed or was cancelled.',
    # A workflow task that can only go on with its person, from 1.0.381: a workflow has no page
    # to ask on, so it is told now instead of at the time limit.
    'person_needed_in_workflow': (
        'this step needs your answer or your sign-in to go on, and a workflow cannot ask for them '
        'while it runs. Ask for it in chat instead.'
    ),
    'step_budget': 'the run reached its step limit before all work could finish.',
    'delegation_timeout': 'the delegated agent did not finish before its time limit.',
    'provider_timeout': 'the service used by this step timed out.',
    'provider_http_error': 'the service used by this step returned an unsuccessful HTTP response.',
    'provider_not_configured': 'the service used by this step is not configured for this deployment.',
    'provider_failed': 'the service used by this step reported an error before returning results.',
    'provider_rate_limited': 'the service used by this step is over its request limit for the moment.',
    'provider_request_refused': 'the service used by this step would not run this request.',
    'provider_quota_exceeded': 'the token quota for the service used by this step is used up for now.',
    # One of the step's requests was never answered and whether it started is unknown, so
    # the step's other results were not used (from 1.0.23).
    'provider_outcome_unknown': (
        'the service used by this step did not answer one of its requests, so whether that '
        "request started is unknown and this step's results were not used."
    ),
    'connection_failed': 'this step could not connect to the service it uses.',
    # A step could not confirm the current configuration or identity of a source a result it
    # reads came from: a read that changes nothing, retried in place (from 1.0.223). Before, the
    # service error ended the attempt as interrupted with its answer step left running.
    'source_verification_unavailable': (
        'the service that confirms the current setup of a source this step reads did not answer.'
    ),
    'execution_interrupted': 'this step stopped unexpectedly. The underlying cause was not recorded.',
    # An answer that was held is given, and the attempt that was to go on from it never ran (from 1.0.413).
    'steps_after_answer_not_run': (
        'the answer was prepared, but the steps that follow it did not run. What they were to make, such '
        'as a file, is missing. Ask for it again.'
    ),
    'execution_expired': 'the execution lease expired before the worker recorded a final outcome.',
    'ownership_lost': 'this execution no longer owns the attempt and cannot publish further results.',
    'context_unavailable': 'the original context or access changed. Review the request and create a new plan.',
    'analysis_result_unavailable': 'the saved Analyze result is unavailable. No answer was generated from an incomplete preview.',
    'analysis_result_not_saved': 'the analysis completed, but its final data could not be saved for reuse.',
    'analysis_input_too_large': 'the complete saved analysis exceeds the selected model input budget. No data was truncated or re-analyzed. Select a larger model or use a supported complete-record reader.',
    'result_unavailable': 'a required retained result is unavailable or changed. No preview was substituted.',
    'integration_unavailable': (
        "this step's agent or action isn't available to you right now, so it didn't run. Check "
        'that it still exists, is enabled and is shared with you, then retry.'
    ),
    'action_initialization_failed': (
        "the action's tools or model could not be initialized. Ask an admin to check the "
        'action and model configuration, then retry.'
    ),
    'document_reader_identity_mismatch': (
        "the document-reading tool did not match the application's expected tool. No "
        'document-reading function ran. Ask an admin to repair or update the application, then retry.'
    ),
    'document_action_read_failed': (
        'the action could not complete the selected document read. Check the file availability '
        'and requested inspection, then retry.'
    ),
    'document_action_read_unsupported': (
        'the requested native inspection is not supported for the selected source or task. '
        "The file's content may still be readable."
    ),
    'action_results_missing': (
        'the action returned no usable function results. No findings from this step were used. '
        'Ask an admin to check the action and model tool support if it keeps failing.'
    ),
    # A call of an action step that can make a change came back with the change not made (from
    # 1.0.259). ``build_failure`` adds what the step's other calls did, from typed counts.
    'action_write_not_done': (
        'this step did not complete a change it was asked to make, so steps that need it did not run.'
    ),
    'operation_recovery_required': (
        'an operation may already have run, or its material changed. Check its saved outgoing '
        'action and the external service before creating a new plan. It was not repeated.'
    ),
    'integration_input_unavailable': (
        'the complete prepared input is unavailable, unauthorized, or exceeds the integration '
        'input budget. No shortened content was substituted. Review the input or choose a larger model.'
    ),
    'external_session_required': (
        'this step continued in the background, where your sign-in is not available to confirm '
        'access to web search, web pages, deep research, agents or actions, or to start a saved '
        'workflow. Send the request again to use them.'
    ),
    'm365_sign_in_required': (
        'Microsoft 365 needs you to sign in or grant access before this step can use your account. '
        'Select Connect Microsoft 365, then Retry from failed step.'
    ),
    'm365_approval_required': (
        'this step needs your approval before it can use Microsoft 365. Review it in Approvals, '
        'then select Retry from failed step.'
    ),
    'm365_unavailable': (
        'Microsoft 365 access for this step could not be confirmed, so no Microsoft 365 data was '
        "read. Check the action's settings and your access to it, then retry."
    ),
    'm365_shared_conversation': (
        "plans can't use Microsoft 365 in a shared conversation. Use Microsoft 365 actions and "
        'agents from your own conversation.'
    ),
    'm365_read_only': (
        "this step only gathers Microsoft 365 information, but the action only sends or changes "
        'data. Ask the planner for an explicit operation step if that is what you want.'
    ),
    'm365_model_limits_required': (
        "this step's model has no verified token limits, so SharePoint and OneDrive file content "
        "couldn't be used safely. Ask an admin to set this model's token limits in Model Endpoints, "
        'then ask again.'
    ),
    'm365_evidence_unavailable': (
        "SharePoint or OneDrive file evidence couldn't be saved or read for this conversation, so "
        'no file content was used. Select Retry from failed step. If it fails again, ask an admin '
        "to check the app's chat storage."
    ),
    'workflow_runtime_unavailable': (
        'saved workflows were temporarily unavailable, so this workflow may not have started. '
        "Retrying is safe: a workflow this plan already started won't start again."
    ),
    'workflow_run_failed': (
        "the workflow this plan waited for didn't finish successfully, so its result wasn't used. "
        'Open its run in Workflows to see what happened.'
    ),
    'workflow_run_cancelled': (
        'the workflow this plan waited for was cancelled before it finished, so its result '
        "wasn't used."
    ),
    'workflow_run_file_not_made': (
        "this file wasn't made, because the saved workflow it is written from hadn't given its result to "
        "this answer. Its result is in its run in Workflows."
    ),
    'workflow_results_unavailable': "your workflow results couldn't be read right now. Try again in a moment.",
    'workflow_result_changed': (
        'a workflow result this answer used changed or is no longer available, so the answer was not '
        'saved. Ask again to read the current result.'
    ),
    'result_invalid': 'the operation did not produce the complete named results declared by the plan.',
    # From 1.0.221: the engine that runs the step stopped and said so. Its record keeps the
    # engine's code, the stage it stopped in and the table, as an ``engine_fault`` observation.
    # Until 1.0.221 this was result_invalid, whose sentence describes a result the bridge
    # refused; in run 24 ten failures of one table were reported that way.
    'engine_fault': (
        'the engine that runs this step stopped before it produced a result, so no result was '
        'published.'
    ),
    # From 1.0.189: a step asked its table for a column, sheet or named table the table does
    # not hold. Run 23 (NASA-09) showed this as result_invalid on four attempts.
    'source_request_mismatch': (
        'a table this step reads does not hold a column, sheet or table the step asked for, so no '
        'result was published.'
    ),
    # From 1.0.86: an answer given two calculations of the same sources, such as this
    # request's and an earlier answer's, cannot tell which figures to answer from.
    'calculation_inputs_not_single': (
        'the answer was given more than one calculation of the same sources, so it could not '
        'tell which figures to use.'
    ),
    # From 1.0.86, on a turn's last attempt: the answer used this request's own calculation
    # and left out an earlier answer's calculation of the same sources.
    'calculation_inputs_left_out': (
        "this answer uses this request's own calculation. An earlier answer's calculation of "
        'the same sources was also given to it and was left out.'
    ),
    'source_schema_mismatch': (
        "the calculation's column assertion does not match the complete source header. "
        'Review the source schema and calculation plan; no result was published.'
    ),
    # From 1.0.58: a step whose filters ask for values its columns do not hold, such as a
    # day the data does not reach. Its record keeps the observation with each column's range.
    'filter_outside_data_range': (
        'the step selected values outside the range its data holds, so no row was kept. '
        'No empty result was published.'
    ),
    # From 1.0.208: a calculation's preparation passed its byte bound. Its record keeps the
    # bound, its limit, the measure and the parts of the largest tables, for the planner.
    'calculation_bound_passed': (
        "the calculation's preparation is larger than one calculation can carry, so it was not "
        'run. No shortened result was used.'
    ),
    STORAGE_FAILURE_CODE: STORAGE_FAILURE_MESSAGE[:1].lower() + STORAGE_FAILURE_MESSAGE[1:],
    'completeness_incomplete': 'part of the response did not pass its final check and was held back.',
    'completeness_unavailable': "I couldn't finish checking the prepared answer. Your progress is saved.",
    'search_result_too_large': (
        'the full search response exceeds the retained-result storage budget. No shortened result was '
        'accepted. Narrow the search or select fewer sources and create a new plan.'
    ),
    'search_result_incomplete': (
        'this saved search contains only a bounded or incomplete result. Its discarded content cannot '
        'be recovered from the checkpoint. Review the source selection and create a new plan.'
    ),
    'result_input_too_large': 'the complete named inputs exceed the selected model budget. No input was truncated. Use a larger model or revise the plan.',
    'result_not_ready': 'required computation is still pending. Its result is not ready to consume.',
    'result_commit_unconfirmed': 'the producer stopped before its retained completion checkpoint was confirmed. Its work will not be repeated automatically.',
    'result_partial': 'required work produced only an explicitly limited partial result.',
    # A calculation of any kind, not only a financial one (from 1.0.88: run 18A showed
    # "financial" on a gate turnaround-time calculation).
    'calculation_program_invalid': (
        'the complete calculation could not be expressed by a valid deterministic program, so no '
        'calculated result was published.'
    ),
    'generation_incomplete': (
        'the calculation program generation did not complete, so no unverified calculation was used.'
    ),
    # What the person can do is in FAILURE_NEXT_STEPS, said only in the reply where they can
    # take it (from 1.0.88; from 1.0.190 written from who acts next).
    'calculation_rule_undefined': (
        "the selected sources don't define a rule this calculation needs, such as how to value an "
        'item or which threshold applies, so no result was published.'
    ),
    'relationship_grain_invalid': (
        'the declared relationship did not match the complete source grains. Valid split or '
        'multi-line records were not treated as duplicate or fraudulent activity.'
    ),
    ANSWER_STATES_GAP_CODE: (
        'the answer was prepared, and it says that part of what was asked is not in what was '
        'gathered. Another search or read may find it.'
    ),
    'narrative_sources_required': (
        'this step reads documents as text, and some of the sources it was given are spreadsheets '
        'or files it cannot read as text, so it did not run. A calculation step reads spreadsheets.'
    ),
    'visual_not_delivered': (
        'a chart or diagram you asked for could not be created or shown.'
    ),
    # An agent's question did not pass the content check a reply passes, after the agent was
    # told and asked again (from 1.0.195). The question was never shown.
    'display_text_withheld': (
        'the agent asked a question that did not meet the application\'s content rules, so it was not shown.'
    ),
    'input_partial_not_accepted': (
        'an earlier step returned only a partial result, and this step requires complete results, so it did not run.'
    ),
    'input_partial_not_recoverable': (
        'the saved analysis has unresolved findings despite complete source coverage. Retrying the same '
        'dependent steps cannot complete this request. Review the unresolved findings and revise the request or sources.'
    ),
    'dependency_unavailable': 'a required dependency did not complete. This operation was not executed.',
    'file_publication_not_allowed': 'gathering and reasoning cannot create downloadable files.',
    'checkpoint_unavailable': 'progress could not be saved or verified. This attempt cannot safely resume.',
    'checkpoint_storage_unavailable': 'saved progress storage is temporarily unavailable. Verification can be retried without repeating completed work.',
    'checkpoint_invalid': 'saved progress could not be verified. Review the request and create a new plan.',
    'recovery_changed': 'saved step inputs changed. Previously completed work will not be repeated.',
    # Something the run held was changed or taken away while it was saved (from 1.0.423).
    'agent_changed': (
        'this run stopped because one of its agents was changed or removed before it finished. '
        'Run it again to use the agent as it is now.'
    ),
    'action_changed': (
        'this run stopped because one of its actions was changed or removed before it finished. '
        'Run it again to use the action as it is now.'
    ),
    'model_changed': (
        'this run stopped because its model was changed or is no longer available. '
        'Run it again to use the current model.'
    ),
    'settings_changed': (
        "this run stopped because the app's settings were changed before it finished. "
        'Run it again to use the current settings.'
    ),
    'model_failed': 'the answering model could not complete the reply.',
    'model_routing_changed': 'the approved model or its capabilities changed. Review a new plan before running.',
    'image_content_refused': 'the image service declined this image prompt under its content policy.',
    'image_generation_unavailable': 'image generation is not available for this deployment right now.',
    'image_request_invalid': 'the image model did not accept the planned image request.',
    'retry_would_repeat': 'a retry would send the same request that was declined. Ask again with a different description instead.',
    'merge_schema_mismatch': (
        "the selected files don't all have the same columns, so nothing was merged. Ask to keep every "
        'column, to line up columns that have different names, or to leave out the files that '
        "don't match."
    ),
    'merge_nothing_to_merge': (
        'none of the selected files had a sheet with column headers that fit the merge, so nothing '
        'was merged.'
    ),
    'merge_columns_invalid': (
        'a selected file has duplicate or overly long column headers, no header row, or too many '
        'columns, so nothing was merged.'
    ),
    'merge_columns_not_found': (
        "a column named for removing duplicates or sorting isn't in the merged files, so nothing "
        'was merged.'
    ),
    'merge_rows_invalid': (
        'a selected file has a row with more values than column headers, or a value longer than a '
        'spreadsheet cell allows, so nothing was merged.'
    ),
    'merge_source_unreadable': (
        "a selected file couldn't be read as a CSV or Excel file. It may be damaged or "
        'password-protected.'
    ),
    'merge_sheet_not_found': "a selected workbook doesn't have the requested sheet, so nothing was merged.",
    'merge_sources_invalid': 'merging needs at least two different CSV or Excel files (.csv, .xlsx, .xlsm or .xls).',
    'merge_options_invalid': "this merge's settings can't be used together, so nothing was merged.",
    'merge_mapping_invalid': "the column mapping prepared for this merge isn't valid, so nothing was merged.",
    'merge_limit_exceeded': (
        'the merge is larger than chat allows. Merge fewer or smaller files, or ask for a workflow '
        'to merge them.'
    ),
    'inspect_sources_invalid': 'only CSV and Excel files (.csv, .xlsx, .xlsm or .xls) can be inspected.',
    'inspect_limit_exceeded': (
        'the selected files have too many sheets or columns to inspect here. Inspect fewer files at '
        'a time.'
    ),
    'document_merge_sources_invalid': (
        'merging needs at least two different files of the kind being merged: PDFs (.pdf), Word '
        'documents (.docx), PowerPoint decks (.pptx), or CSV and Excel files for a workbook.'
    ),
    'document_merge_source_unreadable': (
        "a selected file couldn't be read. It may be damaged, password-protected or macro-enabled, so "
        'nothing was merged.'
    ),
    'document_merge_active_content': (
        'a selected Word document has fields that start other programs (DDE), so nothing was merged.'
    ),
    'document_merge_limit_exceeded': (
        'the merged file would be larger than chat allows. Merge fewer or smaller files, or ask for a '
        'workflow to merge them.'
    ),
    'document_merge_failed': "the selected files couldn't be merged into one file.",
    'document_transform_unsafe': 'this reference contains active content that cannot be safely reused.',
    'document_transform_limit': 'the reference document exceeds the available transformation limits.',
    'document_transform_invalid': 'the reference is not a readable, supported Word or PowerPoint document.',
    'document_transform_unavailable': 'the reference document could not be inspected right now.',
    'step_failed': 'this operation could not complete.',
    'file_sign_in_required': (
        'a file could not be created because the results it uses can only be checked with your '
        "sign-in, which wasn't available where the file was prepared. Select Retry from failed step "
        'to create it again.'
    ),
    'message_not_saved': 'the explanation could not be saved. Reload this run to check its durable status.',
    LEGACY_PLAN_CODE: LEGACY_PLAN_MESSAGE[:1].lower() + LEGACY_PLAN_MESSAGE[1:],
}
FAILURE_MESSAGES = {code: clause[:1].upper() + clause[1:] for code, clause in _FAILURE_CLAUSES.items()}


def failure_clause(code):
    """What a code says as the end of a sentence: no first capital of its own and no final period."""
    return _FAILURE_CLAUSES[code].removesuffix('.')

# Microsoft 365 refusals of an action or agent step. Each names what the user does next.
M365_STEP_FAILURE_CODES = frozenset({
    'm365_sign_in_required', 'm365_approval_required', 'm365_unavailable',
    'm365_shared_conversation', 'm365_read_only',
    'm365_model_limits_required', 'm365_evidence_unavailable',
})
# Failures an exception may carry by code, through its ``orchestration_failure_code``.
EXCEPTION_FAILURE_CODES = M365_STEP_FAILURE_CODES | {
    'external_session_required', 'operation_recovery_required', 'integration_input_unavailable',
    'action_initialization_failed', 'document_reader_identity_mismatch',
    'document_action_read_failed', 'document_action_read_unsupported', 'action_results_missing',
    'action_write_not_done',
    'display_text_withheld', STORAGE_FAILURE_CODE,
}
# Steps that hand work to an integration; input-reading failures have their own code.
INTEGRATION_CAPABILITIES = frozenset({'action_invoke', 'agent_invoke'})


# Why a calculation step ended, as its failure states it. ``calculation_rule_undefined`` (from
# 1.0.55): the program's author stated that the selected sources do not define a business rule
# the calculation needs. Another attempt over the same sources meets the same gap, so it is not
# started by itself; the person is asked for the rule.
CALCULATION_CAUSES = frozenset({
    'generation_incomplete', 'relationship_grain_invalid', 'calculation_program_invalid',
    'calculation_rule_undefined',
})


_M365_APPROVAL_ID_PREFIX = 'm365-'
_M365_APPROVAL_ID_DIGITS = frozenset('0123456789abcdef')


def _m365_approval_id(value):
    """An application-minted Microsoft 365 approval id (``m365-`` and a SHA-256 hex digest), or None."""
    if type(value) is not str or len(value) != len(_M365_APPROVAL_ID_PREFIX) + 64:
        return None
    if not value.startswith(_M365_APPROVAL_ID_PREFIX):
        return None
    digest = value[len(_M365_APPROVAL_ID_PREFIX):]
    return value if set(digest) <= _M365_APPROVAL_ID_DIGITS else None


def build_failure(
    code='step_failed', *, step_id=None, capability_id=None, provider_status=None, m365_sources=None,
    approval_id=None, calculation_cause=None, calculation_revisable=None, repeats_on_retry=None,
    render_refusal=None, retry_after_seconds=None, execution_code=None, subject_sha256=None,
    action_calls=None,
):
    """Only application-owned text may cross a failure boundary.

    ``retry_after_seconds`` is the wait a provider asked for before the request is made again,
    in whole seconds (from 1.0.89). It is kept only on a failure that passes.

    ``execution_code`` is the closed code of the engine or service that refused the step, and
    ``subject_sha256`` a digest of what the refusal was about (``observation_subject``). With the
    capability and the code they say what failed, so a revised plan whose steps have other names
    is recognized when it fails the same way (``failure_signature``; from 1.0.189).

    ``action_calls`` counts what the calls of an action step came to when a change was not made
    (``action_call_counts``; from 1.0.259). The message is written from the counts, so the reply,
    which is all a later turn is given of this step, says what was done and what was not.
    """
    code = code if code in FAILURE_MESSAGES else 'step_failed'
    result = {'code': code, 'message': FAILURE_MESSAGES[code]}
    if step_id:
        result['step_id'] = _bounded_text(step_id, 200)
    if capability_id:
        result['capability_id'] = _bounded_text(capability_id, 100)
    if isinstance(provider_status, int) and not isinstance(provider_status, bool) and 400 <= provider_status <= 599:
        result['provider_status'] = provider_status
        if code == 'provider_http_error':
            result['message'] = f'The service used by this step returned HTTP {provider_status}.'
    if code in M365_STEP_FAILURE_CODES and isinstance(m365_sources, (list, tuple, set, frozenset)):
        # The browser connects exactly these sources; anything else is dropped, never echoed.
        sources = sorted({source for source in m365_sources if source in M365_SOURCES})
        if sources:
            result['m365_sources'] = sources
    if code == 'm365_approval_required':
        # The chat offers this pending approval inline. The approvals API still checks that
        # the signed-in user is its subject before showing or deciding it.
        approval = _m365_approval_id(approval_id)
        if approval:
            result['approval_id'] = approval
    if calculation_cause in CALCULATION_CAUSES:
        result['calculation_cause'] = calculation_cause
        if calculation_revisable is True:
            # The attempt ended on a finding its author is given: see failure_repeats_on_retry.
            result['calculation_revisable'] = True
    if repeats_on_retry is True:
        # The step's own statement that the same inputs fail the same way.
        result['repeats_on_retry'] = True
    if type(execution_code) is str and _CLOSED_CODE.fullmatch(execution_code):
        result['execution_code'] = execution_code
    if type(subject_sha256) is str and _SHA256_HEX.fullmatch(subject_sha256):
        result['subject_sha256'] = subject_sha256
    counts = _action_call_counts(action_calls) if code == 'action_write_not_done' else None
    if counts:
        result['action_calls'] = counts
        result['message'] = _write_not_done_message(counts)
    refusal = _render_refusal(render_refusal)
    if refusal:
        # The rule a renderer refused a file's content for: names and counts only.
        result['render_refusal'] = refusal
    if (
        type(retry_after_seconds) is int and 0 < retry_after_seconds <= MAX_PROVIDER_RETRY_AFTER_SECONDS
        and failure_is_transient(result)
    ):
        result['retry_after_seconds'] = retry_after_seconds
    return result


_ACTION_CALL_COUNTS = ('writes_not_done', 'writes_returned', 'reads_returned')


def _action_call_counts(value):
    """The counts a failure may carry of an action step's calls, or None. Bounded here once more."""
    if not isinstance(value, dict):
        return None
    counts = {name: value.get(name) for name in _ACTION_CALL_COUNTS}
    if any(type(count) is not int or not 0 <= count <= 10000 for count in counts.values()) or not counts[
        'writes_not_done'
    ]:
        return None
    status = value.get('status_code')
    return {**counts, **({'status_code': status} if type(status) is int and 100 <= status <= 599 else {})}


def _write_not_done_message(counts):
    """What an action step did and did not do, in fixed words and typed counts."""
    not_done, done, read = (counts[name] for name in _ACTION_CALL_COUNTS)
    status = f' (the service answered HTTP {counts["status_code"]})' if 'status_code' in counts else ''
    changes = 'a change' if not_done == 1 else f'{not_done} changes'
    sentences = [
        f'This step did not complete {changes} it was asked to make{status}, so steps that need it did not run.',
        'Nothing else was changed.' if not done
        else '1 other call that can make changes completed and was not undone.' if done == 1
        else f'{done} other calls that can make changes completed and were not undone.',
    ]
    if read:
        sentences.append(
            'What 1 call read is not shown here.' if read == 1 else f'What {read} calls read is not shown here.'
        )
    return ' '.join(sentences)


def _render_refusal(value):
    """A renderer's refusal as a failure may carry it, or None. Bounded here once more."""
    def plain(item):
        return type(item) in (int, bool) or (isinstance(item, str) and 0 < len(item) <= 80)

    if not isinstance(value, dict) or not plain(value.get('rule')) or not isinstance(value['rule'], str):
        return None
    kept = {}
    for name, item in list(value.items())[:16]:
        if not isinstance(name, str) or not 0 < len(name) <= 80:
            continue
        if plain(item):
            kept[name] = item
        elif isinstance(item, list) and len(item) <= 40 and all(plain(entry) for entry in item):
            kept[name] = list(item)
    return kept


def safe_failure(value, *, step_id=None, capability_id=None):
    value = value if isinstance(value, dict) else {}
    calculation_cause = value.get('calculation_cause')
    public_code = calculation_cause if calculation_cause in CALCULATION_CAUSES else value.get('code')
    return build_failure(
        public_code, step_id=step_id or value.get('step_id'),
        capability_id=capability_id or value.get('capability_id'),
        provider_status=value.get('provider_status'),
        m365_sources=value.get('m365_sources'),
        approval_id=value.get('approval_id'),
        calculation_cause=calculation_cause,
        calculation_revisable=value.get('calculation_revisable'),
        repeats_on_retry=value.get('repeats_on_retry'),
        render_refusal=value.get('render_refusal'),
        retry_after_seconds=value.get('retry_after_seconds'),
        execution_code=value.get('execution_code'),
        subject_sha256=value.get('subject_sha256'),
        action_calls=value.get('action_calls'),
    )


_CLOSED_CODE = re.compile(r'[a-z][a-z0-9_]{0,79}')
_SHA256_HEX = re.compile(r'[0-9a-f]{64}')

# What a failed step asked of its source that the source does not hold (from 1.0.189): a column
# of a table, a sheet of a workbook, or a named table. Kept on the step's record as its
# observation, which the plan revision shows the planner, and read by the revision's check so a
# plan that asks again for the same missing names is refused before it runs. In run 23 (NASA-09
# t2) a preparation asked for a column the table does not have; the planner was told only
# "result_invalid" and wrote the same request again under new step names.
REQUEST_NAMES_NOT_FOUND = 'request_names_not_found'
REQUEST_NAME_KINDS = ('column', 'sheet', 'table')
# A calculation author's statement that no program can compute its step, which the server's
# check let stand (from 1.0.222). Kept on the step's record as its observation: the kind of thing
# the author said is missing, the name the server checked, what that check established, and the
# author's reason marked as the author's words. Before, the step's record held a code and a fixed
# message; the planner read the statement only as the detail of a different finding.
AUTHOR_STATEMENT_STANDS = 'author_statement_stands'
# Records an answer step wrote whose rows differ from what their plan declares they enumerate
# (from 1.0.232): rows all is one row per item of the input, rows selected at most one. Kept on the
# step's record as its observation, stated in the reply's note, and read by a later plan.
RECORDS_ENUMERATION_DIFFERS = 'records_enumeration_differs'
# Records an answer step wrote with empty cells in columns its plan expects a value in every row
# of (from 1.0.254). The cells are delivered empty; the observation counts the filled ones.
RECORDS_COLUMNS_NOT_FILLED = 'records_columns_not_filled'
# An answer step refused before it wrote anything, for what its inputs are (from 1.0.248). Kept
# on the step's record as its observation: the contract's closed code, the facts it was checked
# against and what each input reads. In run 25 (OAGT-04) the planner was told only
# "result_invalid" and returned the refused shape three times.
ANSWER_PREPARATION_REFUSED = 'answer_preparation_refused'
OBSERVED_NAMES_MAX = 256
OBSERVED_NAME_CHARS = 200


def _observed_names(values):
    names = []
    for value in values or ():
        if isinstance(value, str) and value and value not in names:
            names.append(value[:OBSERVED_NAME_CHARS])
    return names


def request_names_observation(kind, not_found, available, *, document_id=None, dataset=None, engine_code=None):
    """The typed observation of names a step asked for that its source does not hold, or None.

    ``available`` are the names the source does hold, in its own order, so the step's author can
    write the request again from them. Both lists are bounded; a list cut short says so.
    """
    missing = _observed_names(not_found)
    if kind not in REQUEST_NAME_KINDS or not missing:
        return None
    held = _observed_names(available)
    observation = {
        'code': REQUEST_NAMES_NOT_FOUND, 'kind': kind,
        'names_not_found': missing[:OBSERVED_NAMES_MAX], 'names_that_exist': held[:OBSERVED_NAMES_MAX],
    }
    if len(held) > OBSERVED_NAMES_MAX:
        observation['names_that_exist_not_all_listed'] = True
    if isinstance(document_id, str) and document_id:
        observation['document_id'] = document_id[:OBSERVED_NAME_CHARS]
    if isinstance(dataset, str) and dataset:
        observation['dataset'] = dataset[:OBSERVED_NAME_CHARS]
    if type(engine_code) is str and _CLOSED_CODE.fullmatch(engine_code):
        observation['engine_code'] = engine_code
    return observation


# What the calls of an action step came to, when one found nothing there or failed (from 1.0.249).
# Kept on the step's record as its observation, so a plan revision reads which call it was, its
# arguments and the status the service replied with. Before, the record of a failed action step
# held a code and a fixed message (run 25, OAGT-05: one GET answered HTTP 404).
ACTION_CALL_OUTCOMES = 'action_call_outcomes'
# CALL_RETURNED, CALL_NOT_FOUND and CALL_FAILED: the call came back with data; the thing it
# asked for is not there, which is the service's answer to it; or the call itself failed. They
# are defined in functions_call_outcomes, where plugins state them (from 1.0.316).
# The error type of a write that was sent and whose answer was lost.
CALL_OUTCOME_UNKNOWN = 'outcome_unknown'
ACTION_CALLS_MAX = 10
ACTION_CALL_ARGUMENTS_MAX = 12
ACTION_CALL_ARGUMENT_CHARS = 200


def action_calls_observation(calls):
    """The typed observation of an action step's calls, or None when every one returned data.

    ``calls`` holds every call in order: ``function``, ``outcome``, ``arguments`` (already
    redacted) and, where the result was typed, ``error_type``, ``status_code`` and ``method``.
    Nothing of a service's reply text is kept. The list is bounded and says when it is cut.

    From 1.0.259 the calls that returned are listed too, and ``can_write`` marks each call not
    known to have only read: one that returned is not to be made again, and one that failed is
    a change that was not made (``corrected`` when a later call made it) or, with the error type
    ``outcome_unknown``, one that may have been. When the list is cut, reads that returned are
    left out first.
    """
    calls = list(calls or ())
    if not any(call.get('outcome') in (CALL_NOT_FOUND, CALL_FAILED) for call in calls):
        return None
    listed = [
        (position, call) for position, call in enumerate(calls, start=1)
        if call.get('outcome') in (CALL_RETURNED, CALL_NOT_FOUND, CALL_FAILED)
    ]
    kept = sorted(
        listed, key=lambda item: item[1]['outcome'] == CALL_RETURNED and not item[1].get('can_write'),
    )[:ACTION_CALLS_MAX]
    stated = []
    for position, call in sorted(kept, key=lambda item: item[0]):
        entry = {'position': position, 'outcome': call['outcome']}
        for name in ('can_write', 'corrected'):
            if call.get(name) is True:
                entry[name] = True
        if isinstance(call.get('function'), str) and call['function']:
            entry['function'] = call['function'][:OBSERVED_NAME_CHARS]
        if type(call.get('error_type')) is str and _CLOSED_CODE.fullmatch(call['error_type']):
            entry['error_type'] = call['error_type']
        if type(call.get('status_code')) is int:
            entry['status_code'] = call['status_code']
        if type(call.get('method')) is str and re.fullmatch(r'[A-Z]{3,10}', call['method']):
            entry['method'] = call['method']
        if call['outcome'] == CALL_RETURNED and not call.get('can_write'):
            stated.append(entry)
            continue
        arguments = call.get('arguments') if isinstance(call.get('arguments'), dict) else {}
        entry['arguments'] = {
            str(name)[:OBSERVED_NAME_CHARS]: (
                value if value is None or isinstance(value, (bool, int, float))
                else (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str))[
                    :ACTION_CALL_ARGUMENT_CHARS]
            )
            for name, value in list(arguments.items())[:ACTION_CALL_ARGUMENTS_MAX]
        }
        stated.append(entry)
    observation = {'code': ACTION_CALL_OUTCOMES, 'call_count': len(calls), 'calls': stated}
    if len(listed) > ACTION_CALLS_MAX:
        observation['calls_not_all_listed'] = True
    return observation


# What an engine that stopped said about it (from 1.0.221). ``engine_code`` and ``stage`` are
# the engine's closed values; a stop that stated none has these instead, never another code's.
ENGINE_FAULT = 'engine_fault'
ENGINE_FAULT_UNSTATED = 'engine_fault_unstated'
ENGINE_STAGE_UNSTATED = 'unstated'
ENGINE_FAULT_DOCUMENTS_MAX = 20


def engine_fault_observation(*, engine_code, stage, operation=None, document_ids=(), column=None):
    """The typed observation of a step whose engine stopped (from 1.0.221).

    The engine's closed code and the stage it stopped in, the operation the step asked of it and
    the documents it read, and the column when the engine named one. With the capability and the
    failure code it is the failure's signature: two steps that asked the same thing of the same
    table and stopped the same way have the same subject, whatever they were called. It holds no
    value that differs between two identical requests (no step ID, run, time or message).
    """
    observation = {
        'code': ENGINE_FAULT,
        'engine_code': engine_code if type(engine_code) is str and _CLOSED_CODE.fullmatch(engine_code)
        else ENGINE_FAULT_UNSTATED,
        'stage': stage if type(stage) is str and _CLOSED_CODE.fullmatch(stage) else ENGINE_STAGE_UNSTATED,
    }
    if type(operation) is str and _CLOSED_CODE.fullmatch(operation):
        observation['operation'] = operation
    documents = [
        value[:OBSERVED_NAME_CHARS] for value in (document_ids if isinstance(document_ids, (list, tuple)) else ())
        if isinstance(value, str) and value
    ][:ENGINE_FAULT_DOCUMENTS_MAX]
    if documents:
        observation['document_ids'] = documents
    if isinstance(column, str) and column:
        observation['column'] = column[:OBSERVED_NAME_CHARS]
    return observation


# The facts each refusal of an answer step's preparation states (from 1.0.248), by the contract's
# closed code. A refusal of any other code states its code and what the inputs read.
ANSWER_PREPARATION_FACTS = {
    'result_tabular_sources_incomplete': (
        'required_document_ids', 'covered_document_ids', 'document_ids_not_reached',
    ),
    'result_tabular_records_incomplete': (
        'required_document_ids', 'document_ids_with_complete_records',
        'document_ids_without_complete_records',
    ),
    'result_tabular_preparation_incomplete': ('required_document_ids', 'rule'),
    'result_tabular_calculation_incomplete': ('required_document_ids', 'rule'),
}
# The arguments of an answer step its inputs are checked against before it writes: the
# condition a refusal is about, which a revision's check compares (from 1.0.248).
ANSWER_PREPARATION_ARGUMENTS = ('tabular_requirement',)
ANSWER_PREPARATION_IDS_MAX = 50
ANSWER_PREPARATION_INPUTS_MAX = 20


def answer_preparation_observation(execution_code, *, facts=None, inputs_read=()):
    """The typed observation of an answer step refused for what its inputs are (from 1.0.248).

    ``facts`` are the ones ``ANSWER_PREPARATION_FACTS`` names for the code: lists of document ids
    and a closed rule. ``inputs_read`` is one ``(input name, what it reads)`` pair per input.
    What is read is listed in an order that does not follow the names, and the names are listed
    apart, so ``observation_subject`` is the same for a step that renamed its inputs.
    """
    code = (
        execution_code if type(execution_code) is str and _CLOSED_CODE.fullmatch(execution_code)
        else 'result_contract_invalid'
    )
    observation = {'code': ANSWER_PREPARATION_REFUSED, 'execution_code': code}
    facts = facts if isinstance(facts, dict) else {}
    for name in ANSWER_PREPARATION_FACTS.get(code, ()):
        value = facts.get(name)
        if name == 'rule':
            if type(value) is str and _CLOSED_CODE.fullmatch(value):
                observation[name] = value
            continue
        identifiers = sorted({item[:OBSERVED_NAME_CHARS] for item in value or () if isinstance(item, str) and item})
        observation[name] = identifiers[:ANSWER_PREPARATION_IDS_MAX]
        if len(identifiers) > ANSWER_PREPARATION_IDS_MAX:
            observation[f'{name}_not_all_listed'] = True
    pairs = [(name, dict(read)) for name, read in inputs_read or () if isinstance(name, str) and isinstance(read, dict)]
    observation['inputs_read'] = sorted(
        (read for _name, read in pairs), key=lambda read: json.dumps(read, sort_keys=True, default=str),
    )[:ANSWER_PREPARATION_INPUTS_MAX]
    observation['input_names'] = sorted(name[:OBSERVED_NAME_CHARS] for name, _read in pairs)[:ANSWER_PREPARATION_INPUTS_MAX]
    if len(pairs) > ANSWER_PREPARATION_INPUTS_MAX:
        observation['inputs_read_not_all_listed'] = True
    return observation


def observation_subject(observation):
    """A digest of what a refusal was about: its observation without the source's own listing.

    Two refusals of the same names in the same document have the same subject, whatever the step
    that asked was called, and (from 1.0.248) whatever it called its inputs. None for no
    observation.
    """
    if not isinstance(observation, dict) or not observation:
        return None
    subject = {
        name: value for name, value in observation.items() if name not in ('names_that_exist', 'input_names')
    }
    try:
        encoded = json.dumps(subject, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def failure_signature(capability_id, failure):
    """What failed, without the name of the step that failed (from 1.0.189).

    The capability, the failure code, the calculation cause, the engine's code and the subject
    of the refusal. A revised plan gives its steps new names; a step of it that fails this way
    failed the way the earlier one did. Until 1.0.189 attempts were compared by step ID and
    code, and in run 23 (NASA-09 t2) a revision that repeated the same request under new names
    was taken for new work and followed by the same plan again.
    """
    failure = failure if isinstance(failure, dict) else {}
    return (
        capability_id if isinstance(capability_id, str) else None, failure.get('code'),
        failure.get('calculation_cause'), failure.get('execution_code'), failure.get('subject_sha256'),
    )


# An answer step's check is judged again from the answer it writes on each attempt; its code
# does not say which requirement was unmet. Its failures are compared on the step (1.0.189).
SIGNATURE_COMPARED_ON_THE_STEP = frozenset({
    ANSWER_STATES_GAP_CODE, 'completeness_incomplete', 'completeness_unavailable',
})


def counted_failure_signature(row, capability_id=None):
    """The signature a failed step counts under for the turn's repeat rule, or None (from 1.0.221).

    Counted: every failure of a step, whatever its kind, except a step that only waited on a
    failed one, a transient condition of a provider, an answer's check (compared on the step)
    and a calculation's program, which is authored again on each attempt by its own rule.
    """
    if not isinstance(row, dict) or row.get('status') != 'failed':
        return None
    failure = row['failure'] if isinstance(row.get('failure'), dict) else {}
    code = failure.get('code')
    if (
        not isinstance(code, str) or code == 'dependency_unavailable' or code in SIGNATURE_COMPARED_ON_THE_STEP
        or failure.get('calculation_cause') or failure_is_transient(failure)
    ):
        return None
    return failure_signature(row.get('capability_id') or capability_id, failure)


# Failures one bounded retry of a read-only step could plausibly outlast. Configuration,
# authorization and validation failures are never retried; they would fail the same way.
TRANSIENT_FAILURE_CODES = frozenset({
    'provider_timeout', 'connection_failed', 'provider_failed', 'workflow_results_unavailable',
    'provider_rate_limited', 'provider_outcome_unknown', 'source_verification_unavailable',
})
# A request limit is counted over a minute. A step that met one waits that long before its
# one retry in place: three attempts of one turn were made inside four minutes of a limit
# and each failed (from 1.0.2).
RATE_LIMIT_FAILURE_CODES = frozenset({'provider_rate_limited'})
RATE_LIMIT_RETRY_WAIT_SECONDS = 60
TRANSIENT_PROVIDER_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
# The longest provider Retry-After a failure keeps (from 1.0.89). It is the same bound the
# model endpoint diagnostics read it with.
MAX_PROVIDER_RETRY_AFTER_SECONDS = 300


def failure_is_transient(failure):
    """Whether an application-owned failure describes a transient provider condition."""
    failure = failure if isinstance(failure, dict) else {}
    code = failure.get('code')
    if code in TRANSIENT_FAILURE_CODES:
        return True
    return code == 'provider_http_error' and failure.get('provider_status') in TRANSIENT_PROVIDER_STATUSES


def transient_retry_wait_seconds(failure, default):
    """How long a step waits before its retry in place.

    The wait the provider asked for, where it gave one (from 1.0.89); otherwise a minute for a
    request limit, and ``default`` for any other failure.
    """
    failure = failure if isinstance(failure, dict) else {}
    asked = failure.get('retry_after_seconds')
    if type(asked) is int and 0 < asked <= MAX_PROVIDER_RETRY_AFTER_SECONDS and failure_is_transient(failure):
        return asked
    limited = failure.get('code') in RATE_LIMIT_FAILURE_CODES or (
        failure.get('code') == 'provider_http_error' and failure.get('provider_status') == 429
    )
    return RATE_LIMIT_RETRY_WAIT_SECONDS if limited else default
