# legacy_action_validation.py
"""Checks that keep retired combined Microsoft Graph actions from being created.

functions_settings validates saved settings with this module while it loads, so it
imports nothing from the application: no configuration, settings or service module.
"""
import re


LEGACY_ACTION_CREATION_MESSAGE = (
    "Existing Microsoft Graph actions can be edited, but cannot be created, "
    "cloned, imported, or restored after deletion. Choose a Microsoft 365 source action."
)
ACTION_MIGRATION_ID_PREFIX = "__simplechat_action_migration__"


class LegacyActionCreationError(ValueError):
    """A caller attempted to create a retired combined Graph action."""


def is_legacy_msgraph_type(plugin_type):
    """Recognize retired type aliases before schema or runtime normalization."""
    compact_type = re.sub(r'[^a-z0-9]', '', str(plugin_type or '').lower())
    return compact_type in {
        'msgraph', 'microsoftgraph', 'msgraphplugin', 'microsoftgraphplugin',
    }


def validate_legacy_action_update(payload, existing, scope_field=None, scope_id=None):
    """Require a live, exact, scope-bound ID for every legacy write.

    The caller must obtain ``existing`` with a point read, never a name lookup.
    Legacy writes must subsequently use conditional replace, not upsert.
    """
    if not isinstance(payload, dict):
        raise ValueError("Action configuration must be an object.")
    action_id = payload.get('id')
    if (
        payload.get('_action_migration')
        or str(action_id or '').startswith(ACTION_MIGRATION_ID_PREFIX)
        or (isinstance(existing, dict) and existing.get('_action_migration'))
    ):
        raise ValueError("Action migration records are server managed.")
    metadata = payload.get('metadata')
    plugin_type = payload.get('type') or (metadata.get('type') if isinstance(metadata, dict) else None)
    if not is_legacy_msgraph_type(plugin_type):
        return
    additional = payload.get('additionalFields') or {}
    if not isinstance(additional, dict) or additional.get('maximum_sharing_acknowledgement', 'always') not in ('request', 'today', 'always'):
        raise ValueError("Invalid sharing acknowledgement policy.")
    if (
        not isinstance(action_id, str)
        or not action_id
        or not isinstance(existing, dict)
        or existing.get('id') != action_id
        or not is_legacy_msgraph_type(existing.get('type'))
        or (scope_field and existing.get(scope_field) != scope_id)
    ):
        raise LegacyActionCreationError(LEGACY_ACTION_CREATION_MESSAGE)


def validate_legacy_plugin_settings_update(existing_settings, incoming_settings):
    """Prevent settings/import arrays from introducing retired action records."""
    if not isinstance(incoming_settings, dict):
        raise ValueError("Settings must be an object.")
    existing_settings = existing_settings if isinstance(existing_settings, dict) else {}
    for key in ('plugins', 'semantic_kernel_plugins'):
        if key not in incoming_settings:
            continue
        plugins = incoming_settings[key]
        if not isinstance(plugins, list):
            raise ValueError("Plugins must be an array.")
        previous_plugins = existing_settings.get(key) or []
        existing_by_id = {
            plugin['id']: plugin
            for plugin in previous_plugins
            if isinstance(plugin, dict) and isinstance(plugin.get('id'), str)
        }
        for plugin in plugins:
            if not isinstance(plugin, dict):
                raise ValueError("Action configuration must be an object.")
            validate_legacy_action_update(plugin, existing_by_id.get(plugin.get('id')))
