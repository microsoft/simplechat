# functions_workspace_agreement.py
"""Checking and recording that a person accepted a group's workspace agreement.

``require_workspace_agreement`` is the one check. ``functions_group`` runs it beside the membership
check wherever a person, or something running as them, reads a group's content, adds to it, or uses
it in a chat. Nothing accepts for a person: an agent, a scheduled workflow or File Sync runs as
someone, and it goes on only if that person has accepted the current text.

When the check can't be completed the request is refused, because it can be tried again.

Each acceptance keeps the version and the words that were accepted. Nothing here changes or deletes one.
"""

import logging
from collections import OrderedDict
from datetime import datetime, timezone

from functions_appinsights import log_event
from functions_settings import get_settings
from functions_workspace_agreement_policy import (
    WorkspaceAgreementRequired,
    WorkspaceAgreementUnavailable,
    acceptance_id,
    agreement_asks,
    current_agreement,
)

ACCEPTED_CACHE_SIZE = 5000
# An acceptance is never taken back, so one that was read stays true. Only those are remembered.
_accepted = OrderedDict()


def _container():
    from config import cosmos_workspace_agreements_container

    return cosmos_workspace_agreements_container


def _remember(key):
    _accepted[key] = True
    _accepted.move_to_end(key)
    while len(_accepted) > ACCEPTED_CACHE_SIZE:
        _accepted.popitem(last=False)


def has_accepted(group_id, user_id, agreement):
    record_id = acceptance_id(user_id, agreement)
    key = (group_id, record_id)
    if key in _accepted:
        return True
    try:
        record = _container().read_item(item=record_id, partition_key=group_id)
    except Exception as error:  # noqa: BLE001 - any failure to check is a refusal
        if getattr(error, "status_code", None) == 404:
            return False
        log_event(
            "[WORKSPACE_AGREEMENT] An acceptance could not be read, so the request was refused.",
            extra={"group_id": group_id, "error_type": type(error).__name__}, level=logging.ERROR,
        )
        raise WorkspaceAgreementUnavailable(group_id) from error
    if record.get("user_id") != user_id or record.get("group_id") != group_id:
        return False
    _remember(key)
    return True


def _unaccepted(group, user_id, moment, settings):
    """The agreement ``user_id`` still has to accept before ``moment``, or ``None``."""
    agreement = current_agreement(group, settings if settings is not None else get_settings())
    if agreement is None or not agreement_asks(agreement, moment):
        return None
    return None if user_id and has_accepted(group["id"], user_id, agreement) else agreement


def needs_acceptance(group, user_id, moment, *, settings=None):
    return _unaccepted(group, user_id, moment, settings) is not None


def require_workspace_agreement(group, user_id, moment, *, settings=None):
    """Refuse unless ``user_id`` has accepted the text that applies at ``moment``."""
    agreement = _unaccepted(group, user_id, moment, settings)
    if agreement is not None:
        raise WorkspaceAgreementRequired(group, agreement["version"])


def record_acceptance(group, user_id, agreement):
    """Store that ``user_id`` accepted ``agreement``. Accepting again keeps the first record."""
    record_id = acceptance_id(user_id, agreement)
    try:
        _container().create_item({
            "id": record_id, "type": "acceptance", "group_id": group["id"], "user_id": user_id,
            "version": agreement["version"], "text_sha256": agreement["text_sha256"], "text": agreement["text"],
            "accepted_at": datetime.now(timezone.utc).isoformat(),
        })
    except Exception as error:  # noqa: BLE001 - only an existing record is expected
        if getattr(error, "status_code", None) != 409:
            raise
    _remember((group["id"], record_id))
