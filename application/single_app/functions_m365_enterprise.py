# functions_m365_enterprise.py
"""The Microsoft 365 Enterprise Connection: which sources and operations the organization allows.

Each Microsoft 365 source (Calendar, Email, OneDrive, SharePoint Online) is turned on by an
enabled global action of its type, which Admin Settings > Enterprise Connections creates and
edits behind one switch per source. Those enabled global actions are the only record of what
the organization allows; there is no copy in settings to drift from them.

Everything else reads that bound from here:

- personal and group Microsoft 365 actions run only the operations it contains,
- Profile offers sharing preferences and sign-in only for its sources, and
- sign-in asks Microsoft only for the permissions its operations need.

When Admin Settings requires the M365User app role, the bound a signed-in caller gets is
empty unless they hold it, so every one of those readers sees no sources for them. Outside a
request there is no caller to check: background work runs under the bound an administrator
set, through the workflow binding its owner approved while they were signed in.

Import exception: functions_global_actions, functions_settings and functions_appinsights are
imported inside the functions that use them. Sign-in (functions_m365_connections) imports this
module before config, Cosmos DB and App Insights may load, and must not load them itself.
"""

import logging
from copy import deepcopy
from datetime import datetime, timezone

from flask import g, has_request_context, session

from functions_m365_context import M365PolicyError
from functions_m365_operations import (
    M365_ACTION_DEFINITIONS,
    M365_INTERNAL_OPERATION_FUNCTIONS,
    M365_SHARING_DURATIONS,
    M365_SOURCES,
    get_m365_default_config,
    get_m365_operation_source,
    is_m365_action_type,
    orchestration_m365_manifest,
)


M365_SOURCE_ORDER = ("calendar", "email", "onedrive", "spo")
M365_SOURCE_ACTION_TYPES = {
    definition["source"]: action_type for action_type, definition in M365_ACTION_DEFINITIONS.items()
}
M365_SOURCE_LABELS = {
    "calendar": "Calendar",
    "email": "Email",
    "onedrive": "OneDrive",
    "spo": "SharePoint Online",
}
M365_DELIVERY_MODES = ("draft_manual", "draft_delayed", "auto_send")
ENTERPRISE_CONNECTION_MANAGER = "enterprise_connections"
_POLICY_CACHE_ATTRIBUTE = "_m365_enterprise_source_policy"
_ORGANIZATION_POLICY_CACHE_ATTRIBUTE = "_m365_enterprise_organization_policy"


# Why a switch change was refused, by code. Routes answer with these fixed texts, never
# with an exception's own text.
M365_ENTERPRISE_CHANGE_MESSAGES = {
    "unexpected_fields": "Send only enabled, capabilities, maximum_sharing_acknowledgement and delivery.",
    "enabled_invalid": "Say whether the source is on with true or false.",
    "capabilities_invalid": "Capabilities must be this source's operations, each true or false.",
    "sharing_invalid": "The longest sharing acknowledgement must be request, today or always.",
    "delivery_not_offered": "Only Calendar and Email have delivery options.",
    "delivery_fields_invalid": "Delivery takes only mode and delay_seconds.",
    "delivery_mode_invalid": "Delivery mode must be draft_manual, draft_delayed or auto_send.",
    "delivery_delay_invalid": "Delivery delay must be a whole number of seconds from 5 to 600.",
}


class M365EnterpriseChangeRefused(ValueError):
    """An Enterprise Connections switch change that fails validation; ``code`` names why."""

    def __init__(self, code):
        self.code = code
        super().__init__(M365_ENTERPRISE_CHANGE_MESSAGES[code])


class M365SourceNotEnabled(M365PolicyError, ValueError):
    """A request named a Microsoft 365 source the organization has not turned on.

    It is also a ValueError so action save routes answer 400 with this message.
    """

    def __init__(self, sources, *, code="m365_source_not_enabled", message=None):
        if message is None:
            names = ", ".join(M365_SOURCE_LABELS.get(source, source) for source in sources)
            message = f"Your administrator has not turned on Microsoft 365 {names}."
        super().__init__(code, message, sources=sorted(sources))


class M365AccessNotGranted(M365SourceNotEnabled):
    """The caller lacks the M365User app role that Admin Settings requires.

    A subclass of M365SourceNotEnabled so every place that refuses a source that is off
    refuses this caller the same way, with its own code and message.
    """

    def __init__(self, sources=()):
        super().__init__(
            sources,
            code="m365_role_required",
            message="Your administrator has not given you access to Microsoft 365.",
        )


_NO_CALLER_ATTRIBUTE = "m365_no_signed_in_caller"


def mark_m365_request_without_caller():
    """Say this request context was made for background work, not for a signed-in person.

    The workflow runner and pending delivery push a synthetic request so the code they call
    can read ``session`` and ``g``. Its session user is assembled for the run, without the
    roles a sign-in token would carry, so the M365User requirement must not be judged
    from it: the work runs under the Run as binding or approval its owner already gave.
    """
    setattr(g, _NO_CALLER_ATTRIBUTE, True)
    forget_m365_source_policy()


def m365_caller_has_access():
    """Whether the signed-in caller passes the M365User requirement.

    Outside a request, or in one made for background work, there is no caller, and the
    bound is the organization's.
    """
    if not has_request_context() or getattr(g, _NO_CALLER_ATTRIBUTE, False):
        return True
    return _caller_admitted()


def _caller_admitted():
    """The settings and the session's roles decide; the caller is in a request."""
    from functions_settings import get_settings, is_m365_enabled_for_user

    user = session.get("user")
    roles = user.get("roles") if isinstance(user, dict) else None
    return is_m365_enabled_for_user(get_settings(), roles)


def _function_source(action_type, function_name):
    name = M365_INTERNAL_OPERATION_FUNCTIONS.get(function_name, function_name)
    return get_m365_operation_source(name, action_type)


def m365_source_policy_from_actions(global_actions):
    """Fold enabled global Microsoft 365 actions into {source: allowed function names}.

    Only enabled actions count. A source appears only when at least one operation is
    allowed for it, so an enabled action with every operation turned off allows nothing.
    """
    allowed = {}
    for action in global_actions or []:
        if not isinstance(action, dict) or action.get("is_enabled") is False:
            continue
        action_type = action.get("type")
        if action_type != "msgraph" and not is_m365_action_type(action_type):
            continue
        for function_name in orchestration_m365_manifest(action)["enabled_functions"]:
            source = _function_source(action_type, function_name)
            if source in M365_SOURCES:
                allowed.setdefault(source, set()).add(function_name)
    return {source: frozenset(functions) for source, functions in allowed.items()}


def _read_source_policy():
    from functions_global_actions import get_global_actions

    return m365_source_policy_from_actions(get_global_actions())


def get_m365_organization_policy():
    """The Microsoft 365 operations the organization allows, whoever asks. Read once per request.

    It says what an action is here, never what a caller may use: that is
    ``get_m365_source_policy`` (from 1.0.423).
    """
    if has_request_context():
        cached = getattr(g, _ORGANIZATION_POLICY_CACHE_ATTRIBUTE, None)
        if cached is not None:
            return cached
    policy = _read_source_policy()
    if has_request_context():
        setattr(g, _ORGANIZATION_POLICY_CACHE_ATTRIBUTE, policy)
    return policy


def get_m365_source_policy():
    """The Microsoft 365 operations this caller may use, read once per request.

    The organization's bound, or nothing for a caller without a required M365User role.
    """
    if has_request_context():
        cached = getattr(g, _POLICY_CACHE_ATTRIBUTE, None)
        if cached is not None:
            return cached
    policy = get_m365_organization_policy() if m365_caller_has_access() else {}
    if has_request_context():
        setattr(g, _POLICY_CACHE_ATTRIBUTE, policy)
    return policy


def forget_m365_source_policy():
    """Drop this request's cached bounds after an administrator changes them."""
    if not has_request_context():
        return
    for attribute in (_POLICY_CACHE_ATTRIBUTE, _ORGANIZATION_POLICY_CACHE_ATTRIBUTE):
        if hasattr(g, attribute):
            delattr(g, attribute)


def m365_enabled_sources(policy=None):
    policy = get_m365_source_policy() if policy is None else policy
    return [source for source in M365_SOURCE_ORDER if policy.get(source)]


def restrict_m365_functions(action_type, function_names, policy=None):
    """Keep only the operations the organization allows for each one's source.

    The switches govern the four sources. A legacy Microsoft Graph operation that reads
    no source (the signed-in profile, security alerts) is outside them and passes.
    """
    policy = get_m365_source_policy() if policy is None else policy
    kept = []
    for name in function_names:
        source = _function_source(action_type, name)
        if source is None and action_type == "msgraph":
            kept.append(name)
        elif name in policy.get(source, frozenset()):
            kept.append(name)
    return kept


def require_m365_sources_enabled(sources, policy=None):
    policy = get_m365_source_policy() if policy is None else policy
    missing = {source for source in sources if not policy.get(source)}
    if missing:
        _raise_not_enabled(missing)


def _raise_not_enabled(missing):
    """Refuse missing sources, saying so when the caller's role, not a switch, is why."""
    if not m365_caller_has_access():
        raise M365AccessNotGranted(missing)
    raise M365SourceNotEnabled(missing)


def require_m365_action_source_enabled(action, policy=None):
    """Refuse to save a personal or group Microsoft 365 action for a source that is off."""
    if not isinstance(action, dict) or not is_m365_action_type(action.get("type")):
        return
    require_m365_sources_enabled([M365_ACTION_DEFINITIONS[action["type"]]["source"]], policy)


# --- Workflow tasks -------------------------------------------------------

# A workflow task that runs on the model names the Microsoft 365 sources it reads by these
# keys, and the organization's action behind each switch serves it: no agent is involved.
# The workflow planner's action kinds call SharePoint Online "sharepoint".
M365_WORKFLOW_KIND_SOURCES = {"calendar": "calendar", "email": "email", "onedrive": "onedrive", "sharepoint": "spo"}
M365_SOURCE_WORKFLOW_KINDS = {source: kind for kind, source in M365_WORKFLOW_KIND_SOURCES.items()}


def normalize_m365_task_sources(value):
    """A workflow task's Microsoft 365 sources in source order. Raises ValueError when malformed."""
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) or item not in M365_SOURCE_ORDER for item in value):
        raise ValueError("Microsoft 365 sources must be a list of calendar, email, onedrive or spo.")
    return [source for source in M365_SOURCE_ORDER if source in value]


def m365_source_action(source, global_actions):
    """The enabled global action behind a source's switch, or None.

    A source that only a legacy Microsoft Graph action allows has no switch action, so a
    task cannot use it until an administrator turns the switch on.
    """
    action_type = M365_SOURCE_ACTION_TYPES[source]
    typed = [
        action for action in global_actions
        if isinstance(action, dict) and action.get("type") == action_type and action.get("is_enabled") is not False
    ]
    return _managed_action(typed)


def m365_task_source_actions(sources, global_actions, policy=None):
    """The organization's actions that serve a model task's sources, in source order.

    Raises M365SourceNotEnabled when a source is off or has no switch action.
    """
    policy = get_m365_source_policy() if policy is None else policy
    actions, missing = [], []
    for source in normalize_m365_task_sources(list(sources)):
        action = m365_source_action(source, global_actions) if policy.get(source) else None
        if action is None:
            missing.append(source)
        else:
            actions.append(action)
    if missing:
        _raise_not_enabled(missing)
    return actions


# --- Administration -------------------------------------------------------


def _created_order(action):
    return (str(action.get("created_at") or ""), str(action.get("id") or ""))


def _managed_action(actions):
    """The global action the switch edits: the one it created, else the oldest one."""
    managed = [action for action in actions if action.get("managed_by") == ENTERPRISE_CONNECTION_MANAGER]
    candidates = managed or sorted(
        actions, key=lambda action: (action.get("is_enabled") is False, *_created_order(action)),
    )
    return candidates[0] if candidates else None


def _source_view(source, actions, policy):
    action_type = M365_SOURCE_ACTION_TYPES[source]
    definition = M365_ACTION_DEFINITIONS[action_type]
    typed = [action for action in actions if action.get("type") == action_type]
    managed = _managed_action(typed)
    fields = get_m365_default_config(action_type)["additionalFields"]
    if managed is not None:
        fields = {**fields, **(managed.get("additionalFields") or {})}
    saved = fields.get("m365_capabilities") or {}
    view = {
        "source": source,
        "label": M365_SOURCE_LABELS[source],
        "action_type": action_type,
        "description": definition["description"],
        "enabled": bool(policy.get(source)),
        "action_id": managed.get("id") if managed else None,
        "capabilities": [
            {
                "key": item["key"],
                "label": item["label"],
                "description": item["description"],
                "enabled": bool(saved.get(item["key"], item["default"])),
            }
            for item in definition["capabilities"]
        ],
        "maximum_sharing_acknowledgement": fields.get("maximum_sharing_acknowledgement", "always"),
        "other_actions": [
            {"id": action.get("id"), "name": action.get("displayName") or action.get("name"), "type": action.get("type")}
            for action in actions
            if action is not managed and action.get("is_enabled") is not False and (
                action.get("type") == action_type
                or (action.get("type") == "msgraph" and source in m365_source_policy_from_actions([action]))
            )
        ],
    }
    prefix = {"calendar": "calendar", "email": "mail"}.get(source)
    if prefix:
        view["delivery"] = {
            "mode": fields.get(f"msgraph_{prefix}_send_mode", "draft_manual"),
            "delay_seconds": fields.get(f"msgraph_{prefix}_delay_seconds", 60),
        }
    return view


def describe_m365_enterprise_connection():
    """What the Enterprise Connections pane shows: one entry per source."""
    from functions_global_actions import get_global_actions

    actions = get_global_actions(include_disabled=True)
    policy = m365_source_policy_from_actions(actions)
    return {"sources": [_source_view(source, actions, policy) for source in M365_SOURCE_ORDER]}


def _validated_change(source, change):
    if not isinstance(change, dict) or set(change) - {
        "enabled", "capabilities", "maximum_sharing_acknowledgement", "delivery",
    }:
        raise M365EnterpriseChangeRefused("unexpected_fields")
    if not isinstance(change.get("enabled"), bool):
        raise M365EnterpriseChangeRefused("enabled_invalid")
    action_type = M365_SOURCE_ACTION_TYPES[source]
    keys = [item["key"] for item in M365_ACTION_DEFINITIONS[action_type]["capabilities"]]
    capabilities = change.get("capabilities")
    if capabilities is not None and (
        not isinstance(capabilities, dict) or set(capabilities) - set(keys)
        or any(not isinstance(value, bool) for value in capabilities.values())
    ):
        raise M365EnterpriseChangeRefused("capabilities_invalid")
    duration = change.get("maximum_sharing_acknowledgement")
    if duration is not None and duration not in M365_SHARING_DURATIONS:
        raise M365EnterpriseChangeRefused("sharing_invalid")
    delivery = change.get("delivery")
    if delivery is not None:
        if source not in ("calendar", "email"):
            raise M365EnterpriseChangeRefused("delivery_not_offered")
        if not isinstance(delivery, dict) or set(delivery) - {"mode", "delay_seconds"}:
            raise M365EnterpriseChangeRefused("delivery_fields_invalid")
        if "mode" in delivery and delivery["mode"] not in M365_DELIVERY_MODES:
            raise M365EnterpriseChangeRefused("delivery_mode_invalid")
        delay = delivery.get("delay_seconds")
        if delay is not None and (type(delay) is not int or not 5 <= delay <= 600):
            raise M365EnterpriseChangeRefused("delivery_delay_invalid")
    return change


def _managed_payload(source, existing, change):
    action_type = M365_SOURCE_ACTION_TYPES[source]
    definition = M365_ACTION_DEFINITIONS[action_type]
    if existing is not None:
        payload = {
            key: deepcopy(value) for key, value in existing.items()
            if not key.startswith("_") and key not in ("created_at", "created_by", "modified_at", "modified_by", "updated_at")
        }
    else:
        payload = {
            "name": action_type,
            "displayName": definition["display_name"],
            "description": definition["description"],
            "type": action_type,
            "endpoint": "",
            "auth": {"type": "user"},
            "metadata": {},
        }
    fields = {
        **get_m365_default_config(action_type)["additionalFields"],
        **(payload.get("additionalFields") or {}),
    }
    if change.get("capabilities") is not None:
        fields["m365_capabilities"] = {**fields["m365_capabilities"], **change["capabilities"]}
    if change.get("maximum_sharing_acknowledgement") is not None:
        fields["maximum_sharing_acknowledgement"] = change["maximum_sharing_acknowledgement"]
    prefix = {"calendar": "calendar", "email": "mail"}.get(source)
    if prefix and change.get("delivery"):
        if "mode" in change["delivery"]:
            fields[f"msgraph_{prefix}_send_mode"] = change["delivery"]["mode"]
        if "delay_seconds" in change["delivery"]:
            fields[f"msgraph_{prefix}_delay_seconds"] = change["delivery"]["delay_seconds"]
    payload["additionalFields"] = fields
    payload.pop("enabled_functions", None)
    payload.pop("m365_capabilities", None)
    payload["managed_by"] = ENTERPRISE_CONNECTION_MANAGER
    payload["is_enabled"] = change["enabled"]
    return payload


def save_m365_enterprise_source(source, change, user_id):
    """Turn one source on or off and save its options in the global action behind the switch.

    Turning a source off disables every global action of its type, so the switch means
    what it says. A legacy Microsoft Graph action can still allow the source; the result
    lists it under other_actions so the administrator can disable it on the Actions page.
    """
    # Imported here: sign-in (functions_m365_connections) reads this module before
    # config and App Insights may load, so they are reached only when a switch is saved.
    from functions_appinsights import log_event
    from functions_global_actions import (
        get_global_actions,
        save_global_action,
        update_global_action_enabled,
    )

    if source not in M365_SOURCE_ACTION_TYPES:
        raise LookupError("Unknown Microsoft 365 source.")
    change = _validated_change(source, change)
    action_type = M365_SOURCE_ACTION_TYPES[source]
    actions = get_global_actions(include_disabled=True)
    typed = [action for action in actions if action.get("type") == action_type]
    existing = _managed_action(typed)
    if existing is not None or change["enabled"]:
        save_global_action(_managed_payload(source, existing, change), user_id=user_id, managed=True)
    if not change["enabled"]:
        for action in typed:
            if action is not existing and action.get("is_enabled") is not False:
                update_global_action_enabled(action["id"], False, user_id=user_id)
    forget_m365_source_policy()
    log_event(
        "[M365] Enterprise connection source saved",
        extra={"source": source, "enabled": change["enabled"], "changed_at": datetime.now(timezone.utc).isoformat()},
        level=logging.INFO,
    )
    return describe_m365_enterprise_connection()
