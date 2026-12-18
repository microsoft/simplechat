# functions_orchestration_workflow_step_preparers.py

"""
Build the workflow step preparers the plan validator requires.

The executor, the planner and the plan editor call ``build_workflow_step_preparers`` and pass
the result to the validator. The four step modules are imported when it is called, not when
this module loads, so loading a caller does not load them.
"""

from functions_orchestration_step_preparers import WorkflowStepPreparers


def build_workflow_step_preparers():
    """The four workflow step preparers, from the modules that own them."""
    from functions_orchestration_workflow_handoffs import prepare_workflow_handoff_arguments
    from functions_orchestration_workflow_results import prepare_workflow_results_arguments
    from functions_orchestration_workflow_runs import prepare_workflow_run_arguments
    from functions_orchestration_workflows import prepare_workflow_proposal_arguments

    return WorkflowStepPreparers(
        prepare_workflow_run_arguments=prepare_workflow_run_arguments,
        prepare_workflow_results_arguments=prepare_workflow_results_arguments,
        prepare_workflow_proposal_arguments=prepare_workflow_proposal_arguments,
        prepare_workflow_handoff_arguments=prepare_workflow_handoff_arguments,
    )
