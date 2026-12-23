# functions_artifact_publication_status.py
"""The publication status a reader may see: a fixed set of fields, with the destination reduced."""

from copy import deepcopy


PUBLICATION_STATUS_FIELDS = (
    "version", "id", "document_id", "document_version", "destination", "completion_policy",
    "policy_satisfied", "state", "submission", "approval", "processing", "screening", "index",
    "reason_code", "retryable", "unresolved_stages",
)


def public_publication_status(value):
    if not isinstance(value, dict) or value.get("version") != 1:
        raise ValueError("The publication completion status is unavailable.")
    projected = {key: deepcopy(value[key]) for key in PUBLICATION_STATUS_FIELDS if key in value}
    destination = value.get("destination")
    if not isinstance(destination, dict) or destination.get("workspace_scope") not in {"personal", "group", "public"}:
        raise ValueError("The publication destination is unavailable.")
    projected["destination"] = {key: destination[key] for key in (
        "workspace_scope", "group_id", "public_workspace_id",
    ) if key in destination}
    return projected
