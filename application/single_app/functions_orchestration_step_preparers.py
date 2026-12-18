# functions_orchestration_step_preparers.py

"""
The workflow step preparers the plan validator calls, as one typed object.

``functions_orchestration_schema.validate_dependency_plan`` checks a workflow run, workflow
results, workflow proposal or workflow handoff step with that capability's own preparer. The
preparers live in the modules that run those steps, which import the schema, so the
validator cannot import them. Its callers pass them in instead:
``functions_orchestration_workflow_step_preparers.build_workflow_step_preparers`` builds this
object, and ``validate_dependency_plan``, ``validate_plan`` and ``normalize_plan`` require it.

Each field loads one preparer: called with no arguments, it returns the step module's own
function. A step module is loaded only when a plan has that step, and the validator calls the
preparer itself, so a refusal's frames are the same as when the validator imported it.
"""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class WorkflowStepPreparers:
    """Loaders for the four workflow step preparers. Every field is required and must be callable."""

    load_workflow_run_preparer: Callable[[], Callable]
    load_workflow_results_preparer: Callable[[], Callable]
    load_workflow_proposal_preparer: Callable[[], Callable]
    load_workflow_handoff_preparer: Callable[[], Callable]

    def __post_init__(self):
        for name in (
            'load_workflow_run_preparer', 'load_workflow_results_preparer',
            'load_workflow_proposal_preparer', 'load_workflow_handoff_preparer',
        ):
            if not callable(getattr(self, name)):
                raise TypeError(f'WorkflowStepPreparers.{name} must be callable.')


def require_workflow_step_preparers(value):
    """Return ``value`` when it is a ``WorkflowStepPreparers``; raise ``TypeError`` otherwise."""
    if type(value) is not WorkflowStepPreparers:
        raise TypeError('workflow_step_preparers must be a WorkflowStepPreparers.')
    return value
