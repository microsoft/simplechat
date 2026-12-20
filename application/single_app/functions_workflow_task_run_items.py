# functions_workflow_task_run_items.py
"""Stable ids of the run items a workflow task writes.

Version: 1.0.308
Implemented in: 1.0.308

Moved unchanged from ``functions_workflow_runner`` so saved Analyze and the workflow routes can
address a task's run item without importing the workflow runner.
"""

import uuid

__all__ = ['_workflow_task_run_item_id']


def _workflow_task_run_item_id(run_id, task_id, execution_id=None):
    if execution_id is not None:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f'workflow-execution:{run_id}:{execution_id}'))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'workflow-task:{run_id}:{task_id}'))
