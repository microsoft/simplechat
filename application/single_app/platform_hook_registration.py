# platform_hook_registration.py
"""Composition root for platform hooks: importing this module registers every hook once.

``app.py`` and ``simplechat_scheduler.py`` import it at the top, before any request or job
runs, and call ``require_registered_platform_hooks`` so a missing hook stops startup. Tests that exercise settings or Key Vault paths without the application import it too.

Each hook imports its owner when called, exactly as the local imports it replaces did, so
registering adds no module to the import order and a test that stubs or patches an owner
module still reaches the stub. The imports are written out so the layering guard sees them.
"""

from platform_hooks import register_platform_hooks, unregistered_platform_hooks


def authorize_analysis_artifact(*args, **kwargs):
    from functions_saved_analysis import authorize_analysis_artifact as owner
    return owner(*args, **kwargs)


def authorize_orchestration_output_artifact(*args, **kwargs):
    from functions_orchestration_artifacts import authorize_orchestration_output_artifact as owner
    return owner(*args, **kwargs)


def authorize_workflow_saved_output_artifact(*args, **kwargs):
    from functions_workflow_artifacts import authorize_workflow_saved_output_artifact as owner
    return owner(*args, **kwargs)


def embedding_settings_write_guard(*args, **kwargs):
    from functions_embedding_compatibility import embedding_settings_write_guard as owner
    return owner(*args, **kwargs)


def generated_file_ready(*args, **kwargs):
    from functions_workspace_saves import generated_file_ready as owner
    return owner(*args, **kwargs)


def get_all_global_agents(*args, **kwargs):
    from functions_global_agents import get_all_global_agents as owner
    return owner(*args, **kwargs)


def get_current_user_id(*args, **kwargs):
    from functions_authentication import get_current_user_id as owner
    return owner(*args, **kwargs)


def get_user_profile_image(*args, **kwargs):
    from functions_authentication import get_user_profile_image as owner
    return owner(*args, **kwargs)


def initialize_screening_policy(*args, **kwargs):
    from content_screening.service import initialize_screening_policy as owner
    return owner(*args, **kwargs)


def load_orchestration_artifact_binding(*args, **kwargs):
    from functions_orchestration_artifacts import load_orchestration_artifact_binding as owner
    return owner(*args, **kwargs)


def load_workflow_artifact_binding(*args, **kwargs):
    from functions_workflow_artifacts import load_workflow_artifact_binding as owner
    return owner(*args, **kwargs)


def mark_key_vault_secret_reminder_disabled(*args, **kwargs):
    from functions_keyvault_reminders import mark_key_vault_secret_reminder_disabled as owner
    return owner(*args, **kwargs)


def prepare_uploaded_raster(*args, **kwargs):
    from functions_raster_layers import prepare_uploaded_raster as owner
    return owner(*args, **kwargs)


def resolve_application_identity_for_use(*args, **kwargs):
    from functions_model_endpoint_app_identity import resolve_application_identity_for_use as owner
    return owner(*args, **kwargs)


def resolve_key_vault_secret_reminder_config(*args, **kwargs):
    from functions_keyvault_reminders import resolve_key_vault_secret_reminder_config as owner
    return owner(*args, **kwargs)


def upsert_key_vault_secret_reminder(*args, **kwargs):
    from functions_keyvault_reminders import upsert_key_vault_secret_reminder as owner
    return owner(*args, **kwargs)


def validate_screening_configuration(*args, **kwargs):
    from content_screening.service import validate_screening_configuration as owner
    return owner(*args, **kwargs)


def validate_workflow_artifact_binding(*args, **kwargs):
    from functions_workflow_artifacts import validate_workflow_artifact_binding as owner
    return owner(*args, **kwargs)


register_platform_hooks(
    authorize_analysis_artifact=authorize_analysis_artifact,
    authorize_orchestration_output_artifact=authorize_orchestration_output_artifact,
    authorize_workflow_saved_output_artifact=authorize_workflow_saved_output_artifact,
    embedding_settings_write_guard=embedding_settings_write_guard,
    generated_file_ready=generated_file_ready,
    get_all_global_agents=get_all_global_agents,
    get_current_user_id=get_current_user_id,
    get_user_profile_image=get_user_profile_image,
    initialize_screening_policy=initialize_screening_policy,
    load_orchestration_artifact_binding=load_orchestration_artifact_binding,
    load_workflow_artifact_binding=load_workflow_artifact_binding,
    mark_key_vault_secret_reminder_disabled=mark_key_vault_secret_reminder_disabled,
    prepare_uploaded_raster=prepare_uploaded_raster,
    resolve_application_identity_for_use=resolve_application_identity_for_use,
    resolve_key_vault_secret_reminder_config=resolve_key_vault_secret_reminder_config,
    upsert_key_vault_secret_reminder=upsert_key_vault_secret_reminder,
    validate_screening_configuration=validate_screening_configuration,
    validate_workflow_artifact_binding=validate_workflow_artifact_binding,
)


def require_registered_platform_hooks():
    """Raise unless every platform hook is registered; each process entry calls this at startup."""
    missing = unregistered_platform_hooks()
    if missing:
        raise RuntimeError(f"Platform hooks left unregistered: {missing}")
