# workflow_results.py
"""
Isolated workflow result dependencies for existing sequence unit tests.
Version: 0.261.497
Implemented in: 0.261.106
Non-retryable workflow policy dependencies added in: 0.261.362
Typed failure-summary import dependencies added in: 0.261.430
Completeness-evidence sanitizer added in: 0.261.497
"""

import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from contextvars import copy_context

from azure.core.exceptions import AzureError
from functions_appinsights import workflow_log_context
from content_screening.access import isolate_request_source_fence
from functions_m365_approvals import M365ApprovalRequired
from functions_m365_workflow_checkpoints import (
    m365_workflow_task_context,
    read_m365_task_checkpoint,
    save_m365_task_checkpoint,
)
from m365_interaction import M365SignInRequired
from functions_workflow_result_store import WorkflowResultStorageUnavailableError, WorkflowResultTooLargeError
from functions_workflow_context import (
    WorkflowContextBudgetError,
    WorkflowModelClient,
    invoke_workflow_agent,
    raise_if_workflow_context_blocked,
    workflow_context_budget_scope,
    wrap_workflow_chat_service,
    wrap_workflow_model_client,
)
from functions_workflow_results import (
    WorkflowResultNotReadyError,
    build_workflow_task_result,
    get_workflow_result_text,
    load_workflow_task_input,
    persist_workflow_task_result,
    workflow_result_summary,
    authorize_workflow_task_result_read,
)
from functions_saved_analysis import SavedAnalysisInput, explain_saved_analysis
from functions_analysis_access import AnalysisResultUnavailable
from functions_workflow_bindings import (
    WorkflowInputError,
    attach_workflow_reference_sources,
    load_workflow_reference,
    resolve_workflow_task_inputs,
)
from functions_workflow_alerts import describe_required_record_fields
import functions_call_outcomes
from functions_web_search_results import review_request_records
import functions_workflow_answer_check
from functions_claim_check import TURN_PIECE
from functions_workflow_validation import (
    validate_workflow_task_output,
    workflow_check_contract,
    workflow_output_contract_instruction,
    workflow_run_outcome,
)
from functions_saved_analysis import SavedAnalysisInput, explain_saved_analysis
from functions_workflow_execution import (
    WorkflowSuspended,
    WorkflowWaitEnded,
    assert_workflow_execution_owned,
    current_workflow_execution,
    workflow_checkpoint_scope_guard,
    workflow_unit,
)
from functions_workflow_readiness import (
    WorkflowOutputUnavailable,
    pending_workflow_output_references,
    reconcile_workflow_pending_output,
    reconcile_workflow_publication_output,
)
from functions_workflow_runtime_store import WorkflowRuntimeConflict
from functions_workflow_policy_errors import (
    WORKFLOW_FAILURE_FIELDS, WorkflowStatedFailure, WorkflowTaskPolicyError, safe_workflow_failure_summary,
    workflow_policy_failure, workflow_task_failure,
    workflow_run_error_text,
)
from functions_task_completeness import (
    MAX_PAYLOAD_BYTES, CompletenessError, check_and_correct, completeness_policy, public_completeness_report,
)
from model_endpoint_clients import (
    bind_callable_with_timeout,
    resolve_document_action_timeout_seconds,
    resolve_model_call_max_retries,
    resolve_model_stream_read_timeout_seconds,
)
from runtime_usage import exception_outcome
from semantic_kernel_plugins.plugin_invocation_logger import sanitize_plugin_invocation_value


# AST extraction skips the production executor initializer.
_DOCUMENT_ACTION_MODEL_EXECUTOR = ThreadPoolExecutor(
    max_workers=16, thread_name_prefix="workflow-handoff-test",
)


def workflow_result_helpers():
    stored = {}

    def save_result(workflow, run_id, task_id, result, **kwargs):
        data = json.dumps(result, allow_nan=False)
        digest = hashlib.sha256(data.encode("utf-8")).hexdigest()
        key = (workflow["id"], run_id, task_id, digest)
        stored[key] = data
        return {"task_id": task_id, "size_bytes": len(data), "sha256": digest}

    def load_result(workflow, run_id, task_id, reference):
        assert reference["task_id"] == task_id
        return json.loads(stored[(workflow["id"], run_id, task_id, reference["sha256"])])

    return {
        "describe_required_record_fields": describe_required_record_fields,
        # The runner's own log context, as it imports it: runs carry a hashed run id (from 1.0.282).
        "workflow_log_context": workflow_log_context,
        "M365ApprovalRequired": M365ApprovalRequired,
        "M365SignInRequired": M365SignInRequired,
        "m365_workflow_task_context": m365_workflow_task_context,
        "read_m365_task_checkpoint": read_m365_task_checkpoint,
        "save_m365_task_checkpoint": save_m365_task_checkpoint,
        "AzureError": AzureError,
        "WorkflowResultStorageUnavailableError": WorkflowResultStorageUnavailableError,
        "WorkflowResultTooLargeError": WorkflowResultTooLargeError,
        "WorkflowContextBudgetError": WorkflowContextBudgetError,
        "WorkflowTaskPolicyError": WorkflowTaskPolicyError,
        # A task's stated failure, an ended wait among them, passes the save handler (from 1.0.381).
        "WorkflowStatedFailure": WorkflowStatedFailure,
        "WorkflowWaitEnded": WorkflowWaitEnded,
        "workflow_task_failure": workflow_task_failure,
        "workflow_policy_failure": workflow_policy_failure,
        "workflow_run_error_text": workflow_run_error_text,
        "WORKFLOW_FAILURE_FIELDS": WORKFLOW_FAILURE_FIELDS,
        "safe_workflow_failure_summary": safe_workflow_failure_summary,
        "completeness_policy": completeness_policy,
        "CompletenessError": CompletenessError,
        "MAX_PAYLOAD_BYTES": MAX_PAYLOAD_BYTES,
        "check_and_correct": check_and_correct,
        "public_completeness_report": public_completeness_report,
        "exception_outcome": exception_outcome,
        "time": time,
        "copy_context": copy_context,
        "FutureTimeoutError": FutureTimeoutError,
        "_DOCUMENT_ACTION_MODEL_EXECUTOR": _DOCUMENT_ACTION_MODEL_EXECUTOR,
        "bind_callable_with_timeout": bind_callable_with_timeout,
        "resolve_document_action_timeout_seconds": resolve_document_action_timeout_seconds,
        "resolve_model_call_max_retries": resolve_model_call_max_retries,
        "resolve_model_stream_read_timeout_seconds": resolve_model_stream_read_timeout_seconds,
        "WorkflowResultNotReadyError": WorkflowResultNotReadyError,
        "AnalysisResultUnavailable": AnalysisResultUnavailable,
        "WorkflowInputError": WorkflowInputError,
        "WorkflowSuspended": WorkflowSuspended,
        "WorkflowRuntimeConflict": WorkflowRuntimeConflict,
        "assert_workflow_execution_owned": assert_workflow_execution_owned,
        "current_workflow_execution": current_workflow_execution,
        "workflow_checkpoint_scope_guard": workflow_checkpoint_scope_guard,
        "workflow_unit": workflow_unit,
        "WorkflowOutputUnavailable": WorkflowOutputUnavailable,
        "pending_workflow_output_references": pending_workflow_output_references,
        "reconcile_workflow_pending_output": reconcile_workflow_pending_output,
        "reconcile_workflow_publication_output": reconcile_workflow_publication_output,
        "attach_workflow_reference_sources": attach_workflow_reference_sources,
        "load_workflow_reference": load_workflow_reference,
        "resolve_workflow_task_inputs": resolve_workflow_task_inputs,
        "validate_workflow_task_output": validate_workflow_task_output,
        "workflow_check_contract": workflow_check_contract,
        # The answer check's delivery rule, note, clock and record (from 1.0.273), and the run's
        # count of answers delivered with points to confirm (from 1.0.320).
        **{name: getattr(functions_workflow_answer_check, name) for name in (
            "RUN_CLOCK_FIELD", "RUN_CLOCK_POLICY_KEY", "check_withholds", "mark_delivered",
            "run_clock_piece", "run_points_to_confirm", "task_answer_note", "task_run_record",
        )},
        # What each search, read and page of a task came to (from 1.0.405).
        **{name: getattr(functions_call_outcomes, name) for name in (
            "NOT_CHECKED", "answer_input", "answer_reads", "request_coverage",
        )},
        "review_request_records": review_request_records,
        "TURN_PIECE": TURN_PIECE,
        "workflow_output_contract_instruction": workflow_output_contract_instruction,
        "workflow_run_outcome": workflow_run_outcome,
        "WorkflowModelClient": WorkflowModelClient,
        "SavedAnalysisInput": SavedAnalysisInput,
        "explain_saved_analysis": explain_saved_analysis,
        "invoke_workflow_agent": invoke_workflow_agent,
        "raise_if_workflow_context_blocked": raise_if_workflow_context_blocked,
        "workflow_context_budget_scope": workflow_context_budget_scope,
        "wrap_workflow_chat_service": wrap_workflow_chat_service,
        "wrap_workflow_model_client": wrap_workflow_model_client,
        "build_workflow_task_result": build_workflow_task_result,
        "get_workflow_result_text": get_workflow_result_text,
        "load_workflow_task_input": lambda workflow, run_id, task_id, reference, **kwargs: load_workflow_task_input(
            workflow, run_id, task_id, reference, load_result=load_result, **kwargs,
        ),
        "persist_workflow_task_result": lambda envelope, **kwargs: persist_workflow_task_result(
            envelope, save_result=save_result, **kwargs,
        ),
        "workflow_result_summary": workflow_result_summary,
        "authorize_workflow_task_result_read": lambda *args, **kwargs: authorize_workflow_task_result_read(
            *args, load_result=load_result, **kwargs,
        ),
        "save_workflow_task_result": save_result,
        "load_workflow_task_result": load_result,
        "isolate_request_source_fence": isolate_request_source_fence,
        "logging": logging,
        "log_event": lambda *args, **kwargs: None,
        "sanitize_plugin_invocation_value": sanitize_plugin_invocation_value,
    }
