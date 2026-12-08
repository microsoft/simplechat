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

from functions_action_manifest import action_type_is_read_only, get_action_origin, is_document_search_action

AGENT_SCOPE_VERSION = 1
# Bounds for the scope inside the turn context; the context itself is bounded again.
MAX_SCOPE_ACTIONS = 25
MAX_SCOPE_FUNCTIONS = 40
MAX_SCOPE_TEXT = 600


def _text(value, limit=MAX_SCOPE_TEXT):
    text = str(value or "").strip()
    return text if len(text) <= limit else f"{text[:limit]}... [truncated]"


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


def _action_manifest(plugin):
    """The trusted manifest a configured action's functions are bound to, or ``None``."""
    for function in (getattr(plugin, "functions", None) or {}).values():
        instance = getattr(getattr(function, "method", None), "__self__", None)
        manifest = getattr(instance, "manifest", None)
        if isinstance(manifest, dict) and get_action_origin(manifest) is not None:
            return manifest
    return None


def _kind(manifest):
    """``"document_search"`` for the native Document Search, ``"read"`` for another read-only
    action, ``None`` for an action that can write."""
    try:
        if is_document_search_action(manifest):
            return "document_search"
        return "read" if action_type_is_read_only(manifest) else None
    except (TypeError, ValueError):
        return None


def describe_read_sources(agent):
    """What an agent can read before it asks the person anything (from 1.0.90).

    ``assigned_knowledge`` is the counts and flags of its enabled assigned knowledge, or
    ``None``. ``read_actions`` lists each attached action whose stored type only reads, or
    that is the native Document Search, with the plugin name the model calls it by and whether
    it searches documents. Read from the agent's configuration and loaded manifests; nothing is
    inferred from a request.
    """
    knowledge = getattr(agent, "assigned_knowledge_scope", None)
    read_actions = []
    plugins = getattr(getattr(agent, "kernel", None), "plugins", None) or {}
    for plugin_name, plugin in plugins.items():
        manifest = _action_manifest(plugin)
        kind = None if manifest is None else _kind(manifest)
        if kind is None:
            continue
        read_actions.append({
            "plugin_name": str(plugin_name),
            "name": _text(manifest.get("name") or plugin_name, 200),
            "searches_documents": kind == "document_search",
        })
    return {
        "assigned_knowledge": knowledge if isinstance(knowledge, dict) and knowledge.get("enabled") else None,
        "read_actions": read_actions[:MAX_SCOPE_ACTIONS],
    }


def unconsulted_sources(read_sources, calls, *, knowledge_result_count=None):
    """The agent's own sources, typed, while it has not consulted them (from 1.0.90).

    ``read_sources`` is ``describe_read_sources(agent)``, ``calls`` the invocation's
    ``(plugin, function)`` call record, and ``knowledge_result_count`` how many document results
    the chat's search gave the agent this turn, from the person's selection or its assigned
    knowledge (``None`` when not counted).

    Documents come first. The agent has consulted them when that search gave it results, or when
    it called one of its Document Search actions. An agent with a Document Search action has
    consulted its sources only then, whatever else it called: in run 18A AGT-01 read telemetry,
    then wrote that the handbook its Document Search could read was missing. An agent with no
    Document Search action has consulted them once it called any read action. ``None`` when
    consulted, and when the agent has no read action, since it would then have nothing to search
    with. Nothing here reads a request or a reply.
    """
    sources = read_sources if isinstance(read_sources, dict) else {}
    read_actions = [action for action in sources.get("read_actions") or [] if isinstance(action, dict)]
    if not read_actions:
        return None
    counted = type(knowledge_result_count) is int
    if counted and knowledge_result_count > 0:
        return None
    called = {plugin_name for plugin_name, _function_name in calls or ()}
    document_searches = [action for action in read_actions if action.get("searches_documents") is True]
    if any(action.get("plugin_name") in called for action in document_searches or read_actions):
        return None
    return {
        "assigned_knowledge": sources.get("assigned_knowledge"),
        "knowledge_result_count": knowledge_result_count if counted else None,
        "actions_not_called": [
            {
                "name": action.get("name"), "plugin_name": action.get("plugin_name"),
                "searches_documents": action.get("searches_documents") is True,
            }
            for action in read_actions if action.get("plugin_name") not in called
        ],
    }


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
