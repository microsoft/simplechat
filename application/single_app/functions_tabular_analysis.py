# functions_tabular_analysis.py
"""
The tabular analysis functions workflow execution uses, each loaded when it is first called.

The functions themselves live in ``functions_tabular_sk_analysis``,
``functions_tabular_related_documents``, ``functions_tabular_generated_outputs`` and
``functions_mixed_source_tabular_evidence``.
"""

from functions_native_analysis_results import open_native_tabular_result
from functions_native_tabular_compute import (
    NATIVE_TABULAR_DATA_ONLY,
    NativeTabularComputeError,
    build_native_tabular_compute_callback,
)


def _load_tabular_helper(helper_name):
    from functions_mixed_source_tabular_evidence import (
        _execute_mixed_source_tabular_evidence,
        build_tabular_computed_results_system_message,
    )
    from functions_tabular_generated_outputs import (
        maybe_create_tabular_generated_output,
        maybe_queue_direct_tabular_generated_output,
        queue_direct_tabular_generated_output_from_plan,
    )
    from functions_tabular_related_documents import (
        augment_tabular_invocations_with_related_document_evidence,
        build_tabular_related_document_evidence_summary,
    )
    from functions_tabular_sk_analysis import run_tabular_analysis_with_thought_tracking

    helpers = {
        'execute_mixed_source_tabular_evidence': _execute_mixed_source_tabular_evidence,
        'augment_tabular_invocations_with_related_document_evidence': augment_tabular_invocations_with_related_document_evidence,
        'build_tabular_computed_results_system_message': build_tabular_computed_results_system_message,
        'build_tabular_related_document_evidence_summary': build_tabular_related_document_evidence_summary,
        'maybe_create_tabular_generated_output': maybe_create_tabular_generated_output,
        'maybe_queue_direct_tabular_generated_output': maybe_queue_direct_tabular_generated_output,
        'queue_direct_tabular_generated_output_from_plan': queue_direct_tabular_generated_output_from_plan,
        'run_tabular_analysis_with_thought_tracking': run_tabular_analysis_with_thought_tracking,
    }
    return helpers[helper_name]


def _load_orchestration_helper(helper_name):
    from functions_tabular_orchestration import (
        direct_tabular_plan_queues_output,
        execute_tabular_plan,
        orchestrate_tabular_request,
        plan_tabular_request,
    )

    helpers = {
        'direct_tabular_plan_queues_output': direct_tabular_plan_queues_output,
        'execute_tabular_plan': execute_tabular_plan,
        'orchestrate_tabular_request': orchestrate_tabular_request,
        'plan_tabular_request': plan_tabular_request,
    }
    return helpers[helper_name]


def plan_tabular_request(*args, **kwargs):
    return _load_orchestration_helper('plan_tabular_request')(*args, **kwargs)


def execute_tabular_plan(*args, **kwargs):
    return _load_orchestration_helper('execute_tabular_plan')(*args, **kwargs)


def orchestrate_tabular_request(*args, **kwargs):
    return _load_orchestration_helper('orchestrate_tabular_request')(*args, **kwargs)


def direct_tabular_plan_queues_output(plan):
    """Whether an accepted plan queues a background generated-output run (the one rule)."""
    return _load_orchestration_helper('direct_tabular_plan_queues_output')(plan)


def queue_direct_tabular_generated_output_from_plan(*args, **kwargs):
    return _load_tabular_helper('queue_direct_tabular_generated_output_from_plan')(*args, **kwargs)


def execute_mixed_source_tabular_evidence(*args, **kwargs):
    return _load_tabular_helper('execute_mixed_source_tabular_evidence')(*args, **kwargs)


def augment_tabular_invocations_with_related_document_evidence(*args, **kwargs):
    return _load_tabular_helper('augment_tabular_invocations_with_related_document_evidence')(*args, **kwargs)


def build_tabular_computed_results_system_message(*args, **kwargs):
    return _load_tabular_helper('build_tabular_computed_results_system_message')(*args, **kwargs)


def build_tabular_related_document_evidence_summary(*args, **kwargs):
    return _load_tabular_helper('build_tabular_related_document_evidence_summary')(*args, **kwargs)


def get_new_plugin_invocations(invocations, baseline_count):
    """Return only the plugin invocations created after the baseline count."""
    from functions_tabular_invocations import get_new_plugin_invocations as read_new_invocations

    return read_new_invocations(invocations, baseline_count)


async def maybe_create_tabular_generated_output(*args, **kwargs):
    helper = _load_tabular_helper('maybe_create_tabular_generated_output')
    return await helper(*args, **kwargs)


def maybe_queue_direct_tabular_generated_output(*args, **kwargs):
    helper = _load_tabular_helper('maybe_queue_direct_tabular_generated_output')
    return helper(*args, **kwargs)


async def run_tabular_analysis_with_thought_tracking(*args, **kwargs):
    helper = _load_tabular_helper('run_tabular_analysis_with_thought_tracking')
    return await helper(*args, **kwargs)
