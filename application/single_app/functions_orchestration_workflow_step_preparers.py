# functions_orchestration_workflow_step_preparers.py

"""
Build the workflow step preparers the plan validator requires.

The executor, the planner and the plan editor call ``build_workflow_step_preparers`` and pass
the result to the validator. Each loader imports its step module when the validator first needs
that preparer, as the validator did before it received them.
"""

from functions_orchestration_step_preparers import WorkflowStepPreparers


def _load_workflow_run_preparer():
    from functions_orchestration_workflow_runs import prepare_workflow_run_arguments

    return prepare_workflow_run_arguments


def _load_workflow_results_preparer():
    from functions_orchestration_workflow_results import prepare_workflow_results_arguments

    return prepare_workflow_results_arguments


def _load_workflow_proposal_preparer():
    # The draft service is not needed unless a plan proposes a workflow.
    from functions_orchestration_workflows import prepare_workflow_proposal_arguments

    return prepare_workflow_proposal_arguments


def _load_workflow_handoff_preparer():
    # The draft service is not needed unless a plan hands work off.
    from functions_orchestration_workflow_handoffs import prepare_workflow_handoff_arguments

    return prepare_workflow_handoff_arguments


def build_workflow_step_preparers():
    """Loaders for the four workflow step preparers, from the modules that own them."""
    return WorkflowStepPreparers(
        load_workflow_run_preparer=_load_workflow_run_preparer,
        load_workflow_results_preparer=_load_workflow_results_preparer,
        load_workflow_proposal_preparer=_load_workflow_proposal_preparer,
        load_workflow_handoff_preparer=_load_workflow_handoff_preparer,
    )
