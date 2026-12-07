# functions_chat_model_catalog.py
"""The authorized model catalog shared by chat selection and request replay."""

from functions_ai_connections import (
    filter_model_endpoints_by_capability,
    supports_model_capability,
)
from functions_context_usage import resolve_context_limits
from functions_model_capabilities import REASONING_IDENTIFIER_FIELDS, resolve_model_reasoning_policy
from functions_model_catalog import get_effective_model_profiles, model_profile_projection
from functions_model_endpoint_types import resolve_model_endpoint_request_model


def normalize_chat_model_value(value):
    return str(value or '').strip()


def _normalize_model_endpoints(endpoints):
    from functions_settings import normalize_model_endpoints

    return normalize_model_endpoints(endpoints)


def _sanitize_model_endpoints_for_frontend(endpoints, *, catalog_settings):
    from functions_settings import sanitize_model_endpoints_for_frontend

    return sanitize_model_endpoints_for_frontend(endpoints, catalog_settings=catalog_settings)


def _get_group_model_endpoints(group_id):
    from functions_group import get_group_model_endpoints

    return get_group_model_endpoints(group_id)


def filter_chat_model_endpoints_by_governance(user_id, endpoints, feature_key):
    from functions_governance import ensure_governance_access

    try:
        ensure_governance_access(feature_key, user_id)
    except PermissionError:
        return []

    allowed_endpoints = []
    for endpoint in endpoints or []:
        if not isinstance(endpoint, dict):
            continue
        endpoint_id = str(endpoint.get('id') or '').strip()
        if endpoint_id:
            try:
                ensure_governance_access(
                    feature_key,
                    user_id,
                    item_entity_type='global_endpoint',
                    item_id=endpoint_id,
                )
            except PermissionError:
                continue
        allowed_endpoints.append(endpoint)
    return allowed_endpoints


def chat_model_reasoning_metadata(model):
    model_name = next((
        model[field].strip() for field in REASONING_IDENTIFIER_FIELDS
        if isinstance(model.get(field), str) and model[field].strip()
    ), '')
    return {
        'model_name': model_name,
        'reasoning_capabilities': resolve_model_reasoning_policy(model),
    }


def _classic_chat_model_rows(settings, profiles, scope_fields=None):
    """Catalog rows for the classic single-endpoint chat deployments.

    These rows carry a deployment and no endpoint identity. The chat route sends such a
    selection down its classic path, which is also where it falls back whenever a request
    names no connection.
    """
    if settings.get('enable_gpt_apim', False):
        models = [
            {'deploymentName': name.strip(), 'modelName': name.strip()}
            for name in str(settings.get('azure_apim_gpt_deployment') or '').split(',')
            if name.strip()
        ]
    else:
        models = (settings.get('gpt_model') or {}).get('selected') or []
    rows = []
    provider = 'custom' if settings.get('enable_gpt_apim', False) else 'aoai'
    for model in models:
        if (
            not isinstance(model, dict)
            or not supports_model_capability(model, provider=provider)
        ):
            continue
        deployment = normalize_chat_model_value(model.get('deploymentName'))
        if deployment:
            reasoning_metadata = chat_model_reasoning_metadata(model)
            rows.append({
                'selection_key': deployment,
                'deployment_name': deployment,
                'display_name': reasoning_metadata['model_name'],
                **reasoning_metadata,
                # Lets the context ring measure against a model as soon as it is selected.
                'context_limits': resolve_context_limits(model, provider='aoai'),
                **model_profile_projection(model, {}, settings, profiles),
                **(scope_fields or {}),
            })
    return rows


def _has_global_chat_connection(settings):
    """Whether any enabled global connection publishes an enabled chat model."""
    for endpoint in filter_model_endpoints_by_capability(settings.get('model_endpoints') or []):
        if endpoint.get('enabled', True) is False:
            continue
        if any(model.get('enabled', True) is not False for model in endpoint.get('models') or []):
            return True
    return False


def build_chat_model_catalog(*, user_id, settings, user_settings_dict, user_groups_raw):
    profiles = get_effective_model_profiles(settings)
    if not settings.get('enable_multi_model_endpoints', False):
        return _classic_chat_model_rows(settings, profiles)

    catalog = []
    # AI Connections can be on while no connection serves chat: 0.261.x installed with the
    # switch on by default, so a deployment set up through the classic GPT section never
    # carried that endpoint into a connection, and an embeddings-only import does not count.
    # Chat requests that name no connection run on the classic deployment, so the picker
    # lists it rather than showing nothing. Governance still applies: once a global chat
    # connection exists, the classic rows stay hidden even if governance hides that connection.
    if not _has_global_chat_connection(settings):
        catalog.extend(_classic_chat_model_rows(
            settings, profiles,
            scope_fields={'scope_type': 'global', 'scope_id': 'global', 'scope_name': 'Global'},
        ))

    def append_models(endpoints, scope_type, scope_id=None, scope_name=None):
        sanitized_endpoints = _sanitize_model_endpoints_for_frontend(
            endpoints, catalog_settings=settings,
        )
        normalized_endpoints, _ = _normalize_model_endpoints(sanitized_endpoints)

        for endpoint in filter_model_endpoints_by_capability(normalized_endpoints):
            if not endpoint.get('enabled', True):
                continue

            endpoint_id = endpoint.get('id') or ''
            provider = endpoint.get('provider') or 'aoai'
            models = endpoint.get('models') or []
            for model in models:
                if not isinstance(model, dict) or not model.get('enabled', True):
                    continue

                model_id = model.get('id') or model.get('deploymentName') or model.get('deployment') or model.get('modelName') or model.get('name') or ''
                request_model = resolve_model_endpoint_request_model(endpoint, model)
                deployment_name = request_model
                display_name = model.get('displayName') or model.get('modelName') or request_model or deployment_name or model.get('name') or model_id
                persisted_scope_id = '' if scope_type == 'global' else scope_id or ''
                selection_key = f"{scope_type}:{persisted_scope_id}:{endpoint_id}:{model_id or deployment_name or request_model}"
                catalog.append({
                    'selection_key': selection_key,
                    'model_id': model_id,
                    **chat_model_reasoning_metadata(model),
                    'display_name': display_name,
                    'request_model': request_model,
                    'deployment_name': deployment_name,
                    'endpoint_id': endpoint_id,
                    'provider': provider,
                    'scope_type': scope_type,
                    'scope_id': scope_id,
                    'scope_name': scope_name,
                    'icon': model.get('icon') if isinstance(model.get('icon'), dict) else {},
                    'context_limits': resolve_context_limits(
                        model, endpoint, provider=provider, response_length=model.get('responseLength'),
                    ),
                    'persona_enabled': model.get('persona_enabled') is True,
                    'persona_text_visible': model.get('persona_text_visible', True) is True,
                    'persona_markdown': (
                        model.get('persona_markdown')
                        if model.get('persona_enabled') is True
                        and model.get('persona_text_visible', True) is True
                        and isinstance(model.get('persona_markdown'), str)
                        else ''
                    ),
                    **model_profile_projection(model, endpoint, settings, profiles),
                })

    append_models(
        filter_chat_model_endpoints_by_governance(
            user_id, settings.get('model_endpoints', []) or [], 'governance_global_endpoints',
        ),
        'global', 'global', 'Global',
    )
    if settings.get('allow_user_custom_endpoints', False):
        append_models(
            filter_chat_model_endpoints_by_governance(
                user_id, user_settings_dict.get('personal_model_endpoints', []) or [], 'governance_user_endpoints',
            ),
            'personal', user_id, 'Personal',
        )
    if settings.get('enable_group_workspaces', False) and settings.get('allow_group_custom_endpoints', False):
        for group_doc in user_groups_raw:
            group_id = group_doc.get('id')
            if group_id:
                append_models(
                    filter_chat_model_endpoints_by_governance(
                        user_id, _get_group_model_endpoints(group_id), 'governance_group_endpoints',
                    ),
                    'group', group_id, group_doc.get('name', 'Unnamed Group'),
                )
    return catalog
