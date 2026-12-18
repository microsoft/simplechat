# functions_orchestration_step_preparers.py

"""
The workflow step preparers the plan validator calls, as one typed object.

``functions_orchestration_schema.validate_dependency_plan`` checks a workflow run, workflow
results, workflow proposal or workflow handoff step with that capability's own preparer. The
preparers live in the modules that run those steps, which import the schema, so the
validator cannot import them. Its callers pass them in instead:
``functions_orchestration_workflow_step_preparers.build_workflow_step_preparers`` builds this
object, and ``validate_dependency_plan``, ``validate_plan`` and ``normalize_plan`` require it.

The fields hold the preparers themselves, so a preparer's frames in a traceback are the same
as when the validator imported it.
"""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class WorkflowStepPreparers:
    """The four workflow step preparers. Every field is required and must be callable."""

    prepare_workflow_run_arguments: Callable
    prepare_workflow_results_arguments: Callable
    prepare_workflow_proposal_arguments: Callable
    prepare_workflow_handoff_arguments: Callable

    def __post_init__(self):
        for name in (
            'prepare_workflow_run_arguments', 'prepare_workflow_results_arguments',
            'prepare_workflow_proposal_arguments', 'prepare_workflow_handoff_arguments',
        ):
            if not callable(getattr(self, name)):
                raise TypeError(f'WorkflowStepPreparers.{name} must be callable.')


def require_workflow_step_preparers(value):
    """Return ``value`` when it is a ``WorkflowStepPreparers``; raise ``TypeError`` otherwise."""
    if type(value) is not WorkflowStepPreparers:
        raise TypeError('workflow_step_preparers must be a WorkflowStepPreparers.')
    return value
