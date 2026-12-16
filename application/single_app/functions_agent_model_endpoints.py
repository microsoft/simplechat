# functions_agent_model_endpoints.py
"""The saved model endpoints an agent editor may offer: global, group and personal."""

from functions_governance import ensure_governance_access, filter_governed_model_endpoints
from functions_group import get_group_model_endpoints
from functions_settings import get_user_settings


def collect_agent_model_endpoints(settings, user_id=None, group_id=None):
    """Collect scoped saved records for server-side projection, not serialization."""
    endpoints = []
    global_endpoints = settings.get("model_endpoints", []) or []
    if user_id:
        global_endpoints = filter_governed_model_endpoints(
            user_id,
            global_endpoints,
            "governance_global_endpoints",
        )
    for endpoint in global_endpoints:
        enriched = dict(endpoint)
        enriched["scope"] = "global"
        endpoints.append(enriched)

    allow_user_custom_endpoints = settings.get("allow_user_custom_endpoints", False)
    allow_group_custom_endpoints = settings.get("allow_group_custom_endpoints", False)

    if group_id:
        if allow_group_custom_endpoints:
            try:
                ensure_governance_access("governance_group_endpoints", user_id)
                group_endpoints = filter_governed_model_endpoints(
                    user_id,
                    get_group_model_endpoints(group_id),
                    "governance_group_endpoints",
                )
                for endpoint in group_endpoints:
                    enriched = dict(endpoint)
                    enriched["scope"] = "group"
                    enriched["group_id"] = group_id
                    endpoints.append(enriched)
            except PermissionError:
                # Governance blocks group endpoints for this user; omit them from the picker.
                pass
    elif user_id:
        if allow_user_custom_endpoints:
            try:
                ensure_governance_access("governance_user_endpoints", user_id)
                user_settings = get_user_settings(user_id)
                personal = filter_governed_model_endpoints(
                    user_id,
                    user_settings.get("settings", {}).get("personal_model_endpoints", []),
                    "governance_user_endpoints",
                )
                for endpoint in personal:
                    enriched = dict(endpoint)
                    enriched["scope"] = "user"
                    endpoints.append(enriched)
            except PermissionError:
                # Governance blocks personal endpoints for this user; omit them from the picker.
                pass

    return endpoints
