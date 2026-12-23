# functions_workspace_agreement_notice.py
"""Telling a person that something running as them stopped until they accept an agreement."""

from urllib.parse import quote

from functions_notifications import create_notification

AGREEMENT_NEEDED_NOTIFICATION_TYPE = "workspace_agreement_needed"


def notify_agreement_needed(error):
    """Tell the person a run stopped because of them, once for each group and text. Never raises."""
    user_id = error.user_id
    if not user_id:
        return
    create_notification(
        user_id=user_id,
        notification_type=AGREEMENT_NEEDED_NOTIFICATION_TYPE,
        title="Accept a workspace agreement",
        message=f"Something that runs as you is waiting. {error.public_message}",
        link_url=f"/v2/groups/{quote(error.group_id, safe='')}",
        link_context={"workspace_type": "group", "group_id": error.group_id},
        metadata={"group_id": error.group_id, "agreement_version": error.version},
        idempotency_key=f"workspace_agreement:{error.group_id}:{error.version}:{user_id}",
    )
