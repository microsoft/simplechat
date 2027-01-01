# functions_agent_scope.py
"""Helpers for resolving agent selection scope."""


def find_agent_by_scope(agents_cfg, selected_agent_data):
    """Return the agent matching the requested name/id within its declared scope."""
    if not isinstance(selected_agent_data, dict) or not agents_cfg:
        return None

    selected_agent_name = selected_agent_data.get("name")
    selected_agent_id = selected_agent_data.get("id")
    is_global_flag = selected_agent_data.get("is_global", False)
    is_group_flag = selected_agent_data.get("is_group", False)
    selected_agent_group_id = selected_agent_data.get("group_id")

    def scope_matches(candidate):
        if is_group_flag:
            if not candidate.get("is_group", False):
                return False
            return selected_agent_group_id is None or candidate.get("group_id") == selected_agent_group_id
        if is_global_flag:
            return candidate.get("is_global", False) and not candidate.get("is_group", False)
        return not candidate.get("is_global", False) and not candidate.get("is_group", False)

    if selected_agent_id:
        found = next((agent for agent in agents_cfg if agent.get("id") == selected_agent_id and scope_matches(agent)), None)
        if found:
            return found

    if selected_agent_name:
        return next((agent for agent in agents_cfg if agent.get("name") == selected_agent_name and scope_matches(agent)), None)

    return None


def is_selected_agent_scope_enabled(settings, selected_agent_data):
    """Return whether app settings allow the selected agent's scope."""
    if not isinstance(selected_agent_data, dict):
        return True

    if selected_agent_data.get("is_group", False):
        return bool((settings or {}).get("allow_group_agents", False))

    if selected_agent_data.get("is_global", False):
        return True

    return bool((settings or {}).get("allow_user_agents", False))


def are_global_agents_available(settings):
    """Return whether global agents are offered alongside a person's or group's own agents.

    They are while Workspace Mode is off. With Workspace Mode on, an administrator also has to
    turn on "Add Global Agents and Actions to Workspaces". Chat and workflows share this rule.
    """
    settings = settings or {}
    return bool(
        not settings.get("per_user_semantic_kernel", False)
        or settings.get("merge_global_semantic_kernel_with_workspace", False)
    )


def get_agent_governance_check(agent, scope_type=None):
    """Return the governance feature, item type and item id that decide who may use an agent."""
    scope = str(scope_type or "").strip().lower()
    if not scope:
        scope = "group" if agent.get("is_group") else "global" if agent.get("is_global") else "personal"
    if scope == "global":
        return "governance_global_agents_usage", "global_agent", str(agent.get("id") or agent.get("name") or "")
    if scope == "group":
        return "governance_group_agents", None, None
    return "governance_user_agents", None, None


def filter_agents_by_governance(user_id, agents, is_access_allowed):
    """Keep the agents whose governance policies let ``user_id`` use them, as chat's list does.

    ``is_access_allowed`` is ``functions_governance.is_governance_access_allowed``, passed in
    because this module sits below it.
    """
    allowed = []
    for agent in agents:
        feature_key, item_type, item_id = get_agent_governance_check(agent)
        if is_access_allowed(feature_key, user_id, item_entity_type=item_type, item_id=item_id):
            allowed.append(agent)
    return allowed
