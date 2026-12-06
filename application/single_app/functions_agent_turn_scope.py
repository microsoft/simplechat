# functions_agent_turn_scope.py
"""What a local agent can read, as typed data for the agent's own turn context.

An agent used to be told only its name and model. Its turn context also carries the chat's
own retrieval state (``message_metadata.button_states.document_search``,
``capability_usage.workspace``), which describes the application's search before the agent
runs, not the agent's attached actions. An agent whose action is also called
``document_search`` could not tell the two apart, and with no statement of its knowledge it
asked the person for a handbook its own action could read (run 17, AGT-01 and AGT-06), or
asked for files outside its purpose instead of saying the request was outside it (AGT-03).

This module states the agent's scope from its configuration: its description, the actions
attached to it (callable on every turn, whatever the chat's search toggle), and its assigned
knowledge. Values come from the agent's record and the loaded action manifests; nothing is
inferred from the request's text.
"""

from functions_action_manifest import get_action_origin
from functions_assigned_knowledge import get_agent_assigned_knowledge

AGENT_SCOPE_VERSION = 1
# Bounds for the scope inside the turn context; the context itself is bounded again.
MAX_SCOPE_ACTIONS = 25
MAX_SCOPE_FUNCTIONS = 40
MAX_SCOPE_TEXT = 600


def _text(value, limit=MAX_SCOPE_TEXT):
    text = str(value or "").strip()
    return text if len(text) <= limit else f"{text[:limit]}... [truncated]"


def describe_assigned_knowledge(agent_config):
    """The agent's assigned knowledge as counts and flags; never document ids or tag values."""
    if not isinstance(agent_config, dict):
        return None
    if agent_config.get("is_group"):
        agent_scope, group_id = "group", agent_config.get("group_id")
    elif agent_config.get("is_global"):
        agent_scope, group_id = "global", None
    else:
        agent_scope, group_id = "personal", None
    knowledge = get_agent_assigned_knowledge(agent_config, agent_scope=agent_scope, group_id=group_id)
    scopes = knowledge.get("scopes") or {}
    return {
        "enabled": bool(knowledge.get("enabled")),
        "document_count": len(knowledge.get("document_ids") or []),
        "tag_count": len(knowledge.get("tags") or []),
        "personal_workspace": bool(scopes.get("personal")),
        "group_workspace_count": len(scopes.get("group_ids") or []),
        "public_workspace_count": len(scopes.get("public_workspace_ids") or []),
        "web_source_count": len(knowledge.get("web_sources") or []),
        "user_workspace_context_allowed": bool(knowledge.get("allow_user_workspace_context")),
    }


def _attached_actions(kernel):
    """Actions bound to the agent from its configuration, read from their trusted manifests.

    Built-in plugins (time, math, tabular files, charts) have no manifest and are not listed:
    they are the application's, not the agent's configuration.
    """
    actions = {}
    plugins = getattr(kernel, "plugins", None) or {}
    for plugin_name, plugin in plugins.items():
        for function_name, function in (getattr(plugin, "functions", None) or {}).items():
            instance = getattr(getattr(function, "method", None), "__self__", None)
            manifest = getattr(instance, "manifest", None)
            if not isinstance(manifest, dict) or get_action_origin(manifest) is None:
                continue
            action = actions.setdefault(plugin_name, {
                "name": _text(manifest.get("name") or plugin_name, 200),
                "type": _text(manifest.get("type"), 100),
                "description": _text(manifest.get("description")),
                "callable": True,
                "functions": [],
            })
            if len(action["functions"]) < MAX_SCOPE_FUNCTIONS:
                action["functions"].append(_text(function_name, 200))
    return list(actions.values())[:MAX_SCOPE_ACTIONS]


def describe_agent_scope(agent):
    """The agent's typed scope, or ``None`` for an object that is not a configured local agent."""
    if agent is None or isinstance(agent, dict):
        return None
    kernel = getattr(agent, "kernel", None)
    knowledge = getattr(agent, "assigned_knowledge_scope", None)
    if kernel is None and knowledge is None:
        return None
    return {
        "version": AGENT_SCOPE_VERSION,
        "description": _text(getattr(agent, "description", None)),
        # Attached actions are callable on every turn. The chat's own search state in
        # message_metadata (button_states, capability_usage.workspace) does not gate them.
        "actions": _attached_actions(kernel),
        "assigned_knowledge": knowledge if isinstance(knowledge, dict) else None,
    }
