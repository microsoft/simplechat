# functions_workflow_chat_cancellation.py
"""Cancelling the chat orchestration runs a workflow run started."""

from functions_workflow_policy_errors import WorkflowStatedFailure


class WorkflowChatExecutionError(WorkflowStatedFailure):
    """A safe workflow failure; never replace required tools with a plain answer.

    ``code`` is the closed code the task's own chat run ended with (from 1.0.376).
    """


def cancel_workflow_chat_executions(workflow, run_id, conversation_id):
    """Fence only this workflow run's children through the existing cancellation owner."""
    import config
    from functions_orchestration_bootstrap import read_owned_conversation
    from functions_orchestration_recovery import fence_publication, request_cancellation
    from functions_orchestration_runs import get_orchestration_run

    user_id = workflow["user_id"]

    def authorize():
        conversation = read_owned_conversation(user_id, conversation_id)
        if conversation.get("workflow_id") != workflow["id"]:
            raise PermissionError("The workflow conversation is unavailable.")
        return conversation

    authorize()
    selectors = config.cosmos_orchestration_runs_container.query_items(
        query=(
            "SELECT c.id FROM c WHERE c.user_id = @user_id "
            "AND c.workflow_execution.workflow_id = @workflow_id "
            "AND c.workflow_execution.workflow_run_id = @workflow_run_id"
        ),
        parameters=[
            {"name": "@user_id", "value": user_id},
            {"name": "@workflow_id", "value": workflow["id"]},
            {"name": "@workflow_run_id", "value": run_id},
        ],
        partition_key=conversation_id,
    )
    for selector in selectors:
        record = get_orchestration_run(selector["id"], user_id, conversation_id, strict=True)
        binding = (record or {}).get("workflow_execution") or {}
        if binding.get("workflow_id") != workflow["id"] or binding.get("workflow_run_id") != run_id:
            raise WorkflowChatExecutionError("The saved chat execution does not match this task.")
        record = request_cancellation(record["id"], user_id, conversation_id, authorize)
        fence_publication(record, config.cosmos_messages_container)
