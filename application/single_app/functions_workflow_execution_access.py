# functions_workflow_execution_access.py
"""Whether a person may still run a workflow, checked again each time its run is admitted."""

from functions_workflow_definitions import validate_workflow_publication_completion
from functions_workflow_runtime_store import WorkflowRuntimeConflict
from functions_workspace_agreement_policy import WorkspaceAgreementRequired
from functions_workspace_monitoring_policy import monitoring_enabled


def authorize_monitor_start(workflow, actor_user_id, settings):
    """A group's monitor starts only as the group's current Owner, and only while monitoring is on.

    Every way to start a run comes through here, so a member can't run the monitor as themselves.
    """
    from functions_group import find_group_by_id

    if not monitoring_enabled(settings):
        raise PermissionError("Workspace monitoring is turned off.")
    owner = (find_group_by_id(workflow["group_id"]) or {}).get("owner") or {}
    if not actor_user_id or owner.get("id") != actor_user_id:
        raise PermissionError("Only the group's Owner can run its monitoring.")


def _authorize_execution(workflow, actor_user_id, settings):
    # Resolve current access helpers at worker admission.
    from functions_group import assert_group_role
    from functions_group_workflow_policy import GROUP_WORKFLOW_MEMBER_ROLES
    from functions_settings import is_group_workflows_enabled_for_group

    validate_workflow_publication_completion(workflow)
    if workflow.get("deleting"):
        raise WorkflowRuntimeConflict("workflow_deleting", "This workflow is being deleted.")
    if workflow.get("group_id"):
        try:
            assert_group_role(
                actor_user_id, workflow["group_id"], allowed_roles=GROUP_WORKFLOW_MEMBER_ROLES, agreement="chat",
            )
        except WorkspaceAgreementRequired as error:
            # A scheduled run has nobody present to accept, and nothing accepts for them.
            from functions_workspace_agreement_notice import notify_agreement_needed

            notify_agreement_needed(error)
            raise
        if not settings.get("enable_group_workspaces") or not is_group_workflows_enabled_for_group(settings, workflow["group_id"]):
            raise PermissionError("Group workflows are no longer available.")
    elif actor_user_id != workflow["user_id"] or not settings.get("allow_user_workflows"):
        raise PermissionError("Personal workflows are no longer available.")
