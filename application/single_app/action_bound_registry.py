# action_bound_registry.py
"""The configured actions a kernel registered, with their trusted manifests.

A leaf module: it imports only ``functions_action_manifest``, so the registration point
(``action_runtime_contracts``) and the readers (``functions_agent_turn_scope``) share one record
without either importing the other's dependencies.
"""

from dataclasses import dataclass

from functions_action_manifest import copy_action_manifest, get_action_origin


@dataclass(frozen=True)
class BoundAction:
    """A configured action as registered in a kernel: its runtime plugin name and trusted manifest.

    Every configured action, whatever its origin (personal, group or global), is registered by
    ``action_runtime_contracts.register_action_plugin``, which records it here. It does not depend
    on the kernel function's ``method`` still being bound to the plugin instance: usage binding and
    invocation logging replace ``method`` with wrappers that have no ``__self__`` (run 20,
    AGT-01/AGT-06).
    """

    plugin_name: str
    manifest: dict


_STATE_KEY = "_simplechat_bound_actions"


def record_bound_action(kernel, plugin_name, manifest):
    """Record a registered action whose manifest carries a trusted origin; others are not configured actions."""
    if get_action_origin(manifest) is None:
        return
    # Kernel is a Pydantic model: this private, non-field state is never serialized.
    kernel.__dict__.setdefault(_STATE_KEY, {})[plugin_name] = BoundAction(
        plugin_name=plugin_name,
        manifest=copy_action_manifest(manifest),
    )


def bound_actions(kernel):
    """The configured actions registered in ``kernel`` and still loaded, in registration order."""
    recorded = getattr(kernel, "__dict__", {}).get(_STATE_KEY) or {}
    plugins = getattr(kernel, "plugins", None) or {}
    return [action for name, action in recorded.items() if name in plugins]
