# platform_hooks.py
"""Calls up into services from modules below them, registered once at startup.

``functions_settings`` and ``functions_keyvault`` are imported by most of the application, so
they cannot import the services they call without forming import cycles. The generated-file
source dispatch in ``functions_generated_artifact_sources`` is imported by the workflow runner
and the publication paths, so it cannot import the orchestration, workflow and saved analysis
owners it dispatches to either. The code that stores a generated file cannot import the
workspace saves that run once it is ready, and the code that processes an upload cannot import
the map layers that prepare a GeoTIFF for drawing. Each such call is a named hook here. ``platform_hook_registration`` registers the real functions when it is
imported, and every process entry (``app.py`` and ``simplechat_scheduler.py``) imports it
before serving work.

There is no default and no fallback import. A hook called before registration raises
``PlatformHookNotRegisteredError``, which derives from ``BaseException`` so the broad
``except Exception`` handlers around some hook calls cannot log and swallow it.
"""

PLATFORM_HOOK_NAMES = (
    "authorize_analysis_artifact",
    "authorize_orchestration_output_artifact",
    "authorize_workflow_saved_output_artifact",
    "embedding_settings_write_guard",
    "generated_file_ready",
    "get_all_global_agents",
    "get_current_user_id",
    "get_user_profile_image",
    "initialize_screening_policy",
    "load_orchestration_artifact_binding",
    "load_workflow_artifact_binding",
    "mark_key_vault_secret_reminder_disabled",
    "prepare_uploaded_raster",
    "resolve_application_identity_for_use",
    "resolve_key_vault_secret_reminder_config",
    "upsert_key_vault_secret_reminder",
    "validate_screening_configuration",
    "validate_workflow_artifact_binding",
)

_registered_hooks = {}


class PlatformHookNotRegisteredError(BaseException):
    """A platform hook was called in a process that never imported the registration module."""

    def __init__(self, name):
        self.hook_name = name
        super().__init__(
            f"Platform hook '{name}' is not registered. Import platform_hook_registration "
            "in the process entry before calling settings or Key Vault operations."
        )


def register_platform_hooks(**hooks):
    """Register the functions behind the named hooks; every name must be a known hook."""
    unknown = sorted(set(hooks) - set(PLATFORM_HOOK_NAMES))
    if unknown:
        raise ValueError(f"Unknown platform hook(s): {', '.join(unknown)}")
    for name, function in hooks.items():
        if not callable(function):
            raise TypeError(f"Platform hook '{name}' must be callable.")
    _registered_hooks.update(hooks)


def platform_hook(name):
    """Return the registered function for ``name``; raise if the process never registered it."""
    if name not in PLATFORM_HOOK_NAMES:
        raise ValueError(f"Unknown platform hook: {name}")
    try:
        return _registered_hooks[name]
    except KeyError:
        raise PlatformHookNotRegisteredError(name) from None


def unregistered_platform_hooks():
    """Names not yet registered in this process, in declaration order."""
    return tuple(name for name in PLATFORM_HOOK_NAMES if name not in _registered_hooks)
