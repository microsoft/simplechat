# functions_workspace_agreement.py
"""Checking and recording that a person accepted a group's workspace agreement.

``require_workspace_agreement`` is the one check. ``functions_group`` runs it beside the membership
check wherever a person, or something running as them, reads a group's content, adds to it, or uses
it in a chat. Nothing accepts for a person: an agent, a scheduled workflow or File Sync runs as
someone, and it goes on only if that person has accepted the current text. A run with no person
behind it runs as the workspace, and there the current Owner's acceptance counts
(``require_workspace_run_agreement``). Nothing else falls back to the Owner.

The system's own work never asks: legal hold, archive packages, retention, the usage index and
processing a file that was already added. Most of it never reaches the check. File processing reads
through the same functions people do, so it runs inside ``system_work``.

When the check can't be completed the request is refused, because it can be tried again.

Each acceptance keeps the version and the words that were accepted. Nothing here changes or deletes one.
"""

import logging
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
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
_system_work = ContextVar("workspace_agreement_system_work", default=False)


def _container():
    from config import cosmos_workspace_agreements_container

    return cosmos_workspace_agreements_container


def _remember(key):
    _accepted[key] = True
    _accepted.move_to_end(key)
    while len(_accepted) > ACCEPTED_CACHE_SIZE:
        _accepted.popitem(last=False)


@contextmanager
def system_work():
    """Run the system's own processing without asking for the agreement. Membership is still checked.

    Only for a job that finishes something already allowed in, never for one that answers a person.
    """
    token = _system_work.set(True)
    try:
        yield
    finally:
        _system_work.reset(token)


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
    if _system_work.get():
        return
    agreement = _unaccepted(group, user_id, moment, settings)
    if agreement is not None:
        raise WorkspaceAgreementRequired(group, agreement["version"], user_id)


def require_workspace_run_agreement(group, moment, *, settings=None):
    """Refuse a run with no person behind it unless the group's current Owner accepted the current text."""
    owner = group.get("owner")
    owner_id = owner.get("id") if isinstance(owner, dict) else None
    require_workspace_agreement(group, owner_id, moment, settings=settings)


def told_at(group_id, user_id, disclosure):
    """When ``user_id`` first accepted a text that told them ``disclosure``, or ``None`` if never.

    Anything that lets the case team read a member's conversations has to call this for
    ``CASE_TEAM_READS_CONVERSATIONS`` and use only what the member wrote after it. ``None`` means nothing
    at all. A failed read raises ``WorkspaceAgreementUnavailable``: it is not an answer.
    """
    try:
        rows = list(_container().query_items(
            query="SELECT c.user_id, c.accepted_at, c.disclosures FROM c WHERE c.user_id = @user_id",
            parameters=[{"name": "@user_id", "value": user_id}], partition_key=group_id,
        ))
    except Exception as error:  # noqa: BLE001 - any failure to read is a refusal
        raise WorkspaceAgreementUnavailable(group_id) from error
    return min((
        row["accepted_at"] for row in rows
        if row.get("user_id") == user_id and disclosure in (row.get("disclosures") or []) and row.get("accepted_at")
    ), default=None)


def record_acceptance(group, user_id, agreement):
    """Store that ``user_id`` accepted ``agreement``. Accepting again keeps the first record."""
    record_id = acceptance_id(user_id, agreement)
    try:
        _container().create_item({
            "id": record_id, "type": "acceptance", "group_id": group["id"], "user_id": user_id,
            "version": agreement["version"], "text_sha256": agreement["text_sha256"], "text": agreement["text"],
            "disclosures": agreement["disclosures"],
            "accepted_at": datetime.now(timezone.utc).isoformat(),
        })
    except Exception as error:  # noqa: BLE001 - only an existing record is expected
        if getattr(error, "status_code", None) != 409:
            raise
    _remember((group["id"], record_id))
