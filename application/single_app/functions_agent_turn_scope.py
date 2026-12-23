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
knowledge. Values come from the agent's record and the trusted manifests its actions were
registered with (``action_bound_registry.bound_actions``); nothing is inferred from the
request's text.

Stating the scope did not make an agent read its documents before it asked for them (runs 18
to 21), and neither did a typed finding given at its first end. The agent's own document search
is run for the request before its first model call instead
(``functions_agent_source_search``, from 1.0.160).
"""

from action_bound_registry import bound_actions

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

    Built-in plugins (time, math, tabular files, charts) are not registered as configured actions
    and are not listed: they are the application's, not the agent's configuration.
    """
    actions = []
    plugins = getattr(kernel, "plugins", None) or {}
    for bound in bound_actions(kernel)[:MAX_SCOPE_ACTIONS]:
        manifest = bound.manifest
        functions = getattr(plugins[bound.plugin_name], "functions", None) or {}
        actions.append({
            "name": _text(manifest.get("name") or bound.plugin_name, 200),
            "type": _text(manifest.get("type"), 100),
            "description": _text(manifest.get("description")),
            "callable": True,
            "functions": [_text(name, 200) for name in list(functions)[:MAX_SCOPE_FUNCTIONS]],
        })
    return actions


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
