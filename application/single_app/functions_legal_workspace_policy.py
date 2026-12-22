# functions_legal_workspace_policy.py
"""What makes a group a legal workspace, and who may create one.

A group is a legal workspace when its stored ``workspace_type`` is exactly ``"legal"``. Every other
group, including every group saved before the type existed, is a standard one.

``lifecycle.legal.since`` is when the group became legal. Nothing a member did before then was done
under the rules of a legal workspace, so anything that later lets a case team read conversations has
to start from it. Nothing reads conversations by it today.

This module is pure: it reads only the values it is given.
"""

from datetime import datetime

WORKSPACE_TYPE_FIELD = "workspace_type"
WORKSPACE_TYPE_STANDARD = "standard"
WORKSPACE_TYPE_LEGAL = "legal"
WORKSPACE_TYPES = (WORKSPACE_TYPE_STANDARD, WORKSPACE_TYPE_LEGAL)

LEGAL_WORKSPACES_ENABLED_SETTING = "enable_legal_workspaces"
LEGAL_WORKSPACE_CREATORS_SETTING = "require_member_of_create_legal_workspace"
LEGAL_WORKSPACE_CREATION_APP_ROLE = "CreateLegalWorkspaces"
# A legal workspace is on legal hold from its first moment, and a hold needs the record of which
# conversations used the group's documents. Both names belong to functions_legal_hold.
LEGAL_WORKSPACE_NEEDS = ("enable_legal_hold", "enable_workspace_conversation_usage_index")

# Reason codes. Each is also the ``error_code`` a route refuses creation with.
LEGAL_WORKSPACES_DISABLED = "legal_workspaces_disabled"
LEGAL_HOLD_REQUIRED = "legal_hold_required"
LEGAL_WORKSPACE_ROLE_REQUIRED = "create_legal_workspaces_role_required"


def workspace_type(group):
    """``"legal"`` or ``"standard"``."""
    stored = group.get(WORKSPACE_TYPE_FIELD) if isinstance(group, dict) else None
    return WORKSPACE_TYPE_LEGAL if stored == WORKSPACE_TYPE_LEGAL else WORKSPACE_TYPE_STANDARD


def is_legal_workspace(group):
    return workspace_type(group) == WORKSPACE_TYPE_LEGAL


def legal_since(group):
    """When a legal workspace became one, as stored, or ``None``.

    ``None`` for a standard group, and for a legal one whose time is missing or can't be read. A
    reader that needs the time must treat ``None`` as "nothing yet", never as "always".
    """
    if not is_legal_workspace(group):
        return None
    lifecycle = group.get("lifecycle")
    legal = lifecycle.get("legal") if isinstance(lifecycle, dict) else None
    since = legal.get("since") if isinstance(legal, dict) else None
    try:
        return since if datetime.fromisoformat(since).tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def legal_workspace_creation_refusal(settings, roles):
    """Why the caller may not create a legal workspace, or ``None``.

    Creating any group has its own rules, which the caller checks as well.
    """
    source = settings if isinstance(settings, dict) else {}
    if source.get(LEGAL_WORKSPACES_ENABLED_SETTING) is not True:
        return LEGAL_WORKSPACES_DISABLED
    if any(source.get(name) is not True for name in LEGAL_WORKSPACE_NEEDS):
        return LEGAL_HOLD_REQUIRED
    held_roles = roles if isinstance(roles, (list, tuple, set, frozenset)) else ()
    if source.get(LEGAL_WORKSPACE_CREATORS_SETTING, False) and LEGAL_WORKSPACE_CREATION_APP_ROLE not in held_roles:
        return LEGAL_WORKSPACE_ROLE_REQUIRED
    return None


def legal_workspace_setting_errors(updates, current_settings):
    """Field errors for a settings save that would leave legal workspaces on without legal hold."""
    needed = (LEGAL_WORKSPACES_ENABLED_SETTING, *LEGAL_WORKSPACE_NEEDS)
    if not any(name in updates for name in needed):
        return {}
    after = {**(current_settings or {}), **updates}
    if after.get(LEGAL_WORKSPACES_ENABLED_SETTING) is not True:
        return {}
    missing = [name for name in LEGAL_WORKSPACE_NEEDS if after.get(name) is not True]
    if not missing:
        return {}
    if updates.get(LEGAL_WORKSPACES_ENABLED_SETTING) is True:
        return {LEGAL_WORKSPACES_ENABLED_SETTING: "Turn on legal hold and conversation recording first."}
    return {name: "Turn off legal workspaces first." for name in missing if name in updates}
