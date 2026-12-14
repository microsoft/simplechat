# platform_hook_registration.py
"""Composition root for platform hooks: importing this module registers every hook once.

``app.py`` and ``simplechat_scheduler.py`` import it at the top, before any request or job
runs. Tests that exercise settings or Key Vault paths without the application import it too.
"""

from content_screening.service import initialize_screening_policy, validate_screening_configuration
from functions_authentication import get_current_user_id, get_user_profile_image
from functions_embedding_compatibility import embedding_settings_write_guard
from functions_global_agents import get_all_global_agents
from functions_keyvault_reminders import (
    mark_key_vault_secret_reminder_disabled,
    resolve_key_vault_secret_reminder_config,
    upsert_key_vault_secret_reminder,
)
from functions_model_endpoint_app_identity import resolve_application_identity_for_use
from platform_hooks import PLATFORM_HOOK_NAMES, register_platform_hooks, unregistered_platform_hooks


register_platform_hooks(
    embedding_settings_write_guard=embedding_settings_write_guard,
    get_all_global_agents=get_all_global_agents,
    get_current_user_id=get_current_user_id,
    get_user_profile_image=get_user_profile_image,
    initialize_screening_policy=initialize_screening_policy,
    mark_key_vault_secret_reminder_disabled=mark_key_vault_secret_reminder_disabled,
    resolve_application_identity_for_use=resolve_application_identity_for_use,
    resolve_key_vault_secret_reminder_config=resolve_key_vault_secret_reminder_config,
    upsert_key_vault_secret_reminder=upsert_key_vault_secret_reminder,
    validate_screening_configuration=validate_screening_configuration,
)

if unregistered_platform_hooks():
    raise RuntimeError(f"Platform hooks left unregistered: {unregistered_platform_hooks()}")
