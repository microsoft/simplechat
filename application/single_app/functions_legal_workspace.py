# functions_legal_workspace.py
"""Creating a legal workspace: a group for an investigation or a case.

The group is saved once, already legal and already on legal hold, so there is no moment in which it
exists without its rules. The hold is an ordinary one, in the shape ``place_legal_hold`` writes, so
every rule in ``functions_legal_hold`` applies to it.

Creating one shows nobody anything they could not see before. It changes who can delete, not who can
read.
"""

from datetime import datetime, timezone

from flask import session

from functions_activity_logging import log_legal_workspace_created
from functions_authentication import get_current_user_info
from functions_legal_workspace_policy import (
    LEGAL_HOLD_REQUIRED,
    LEGAL_WORKSPACE_ROLE_REQUIRED,
    LEGAL_WORKSPACES_DISABLED,
    WORKSPACE_TYPE_FIELD,
    WORKSPACE_TYPE_LEGAL,
    legal_workspace_creation_refusal,
)
from functions_settings import get_settings
from functions_simplechat_operations import create_group_for_current_user
from public_errors import PublicPermissionError


LEGAL_WORKSPACE_HOLD_REASON = "Legal workspace"
LEGAL_WORKSPACE_REFUSAL_MESSAGES = {
    LEGAL_WORKSPACES_DISABLED: "Legal workspaces are not turned on.",
    LEGAL_HOLD_REQUIRED: "Legal workspaces need legal hold, which is not turned on.",
    LEGAL_WORKSPACE_ROLE_REQUIRED: "You need the CreateLegalWorkspaces role to create a legal workspace.",
}


class LegalWorkspaceRefusedError(PublicPermissionError):
    """The caller may not create a legal workspace; ``reason`` is the policy's code."""

    def __init__(self, reason):
        super().__init__(LEGAL_WORKSPACE_REFUSAL_MESSAGES[reason])
        self.reason = reason


def build_legal_workspace_fields(user_info):
    """The fields a legal workspace has that a standard group does not."""
    now = datetime.now(timezone.utc).isoformat()
    creator = {
        "user_id": user_info["userId"],
        "email": str(user_info.get("email") or ""),
        "display_name": str(user_info.get("displayName") or ""),
    }
    return {
        WORKSPACE_TYPE_FIELD: WORKSPACE_TYPE_LEGAL,
        "lifecycle": {
            "legal": {"since": now, "origin": "created", "by": creator},
            "hold": {
                "active": True, "reason": LEGAL_WORKSPACE_HOLD_REASON, "case_number": "",
                "placed_at": now, "placed_by": dict(creator), "source": "legal_workspace",
            },
        },
    }


def create_legal_workspace_for_current_user(name, description=""):
    """Create a legal workspace owned by the caller and return the stored group."""
    refusal = legal_workspace_creation_refusal(get_settings(), (session.get("user") or {}).get("roles"))
    if refusal is not None:
        raise LegalWorkspaceRefusedError(refusal)
    user_info = get_current_user_info()
    if not user_info or not user_info.get("userId"):
        raise PublicPermissionError("User not authenticated")
    group = create_group_for_current_user(
        name, description, workspace_fields=build_legal_workspace_fields(user_info),
    )
    log_legal_workspace_created(
        group_id=group["id"], group_name=group["name"], user_id=user_info["userId"],
        user_email=str(user_info.get("email") or ""),
    )
    return group
