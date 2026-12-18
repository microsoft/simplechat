# workflow_step_preparers.py
"""The workflow step preparers a test passes to the plan validator (from the stage 7a version).

``validate_dependency_plan``, ``validate_plan`` and ``normalize_plan`` require a
``WorkflowStepPreparers``. A test that calls them directly passes ``workflow_step_preparers()``,
which builds the same object the executor, planner and plan editor build, so a change to the object
is made in one place.
"""

import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "application", "single_app",
))


def workflow_step_preparers():
    """The four workflow step preparers, built as the application builds them."""
    from functions_orchestration_workflow_step_preparers import build_workflow_step_preparers

    return build_workflow_step_preparers()
