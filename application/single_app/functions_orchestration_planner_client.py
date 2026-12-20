# functions_orchestration_planner_client.py
"""The legacy planner chat client and the planner's base error.

``resolve_planner_client`` builds the classic single-endpoint or APIM chat client for callers
without an authorized model binding, and ``PlannerError`` is what it, and the planner, raise when
the planner cannot be reached or configured. The planner and the orchestration model resolver both
use them, so they sit below both.
"""

from openai import AzureOpenAI
from azure.identity import DefaultAzureCredential, get_bearer_token_provider

from config import cognitive_services_scope


class PlannerError(RuntimeError):
    """Raised when the planner could not be reached or configured.

    ``code`` falls back to ``reason`` unless ``reason_is_code`` is false: a subclass whose
    reason only describes the failure for logs keeps ``code`` unset.
    """

    def __init__(
        self, message, *, reason=None, code=None, stage=None, rule=None, attempt=None, reason_is_code=True,
    ):
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.code = code or (reason if reason_is_code else None)
        self.stage = stage
        self.rule = rule
        self.attempt = attempt


def resolve_planner_client(settings):
    """Create a legacy chat client and return it with its deployment name.

    Orchestration HTTP requests supply an authorized model binding instead when using
    manual selections or configured model endpoints. This helper retains the classic
    single-endpoint/APIM contract for those bindings and standalone planner callers.

    Falls back to the deployment's ordinary chat configuration when no planner deployment
    is configured, so orchestration works the moment it is switched on rather than
    requiring a second model to be set up first. An administrator who wants planning done
    by something smaller and cheaper sets ``chat_orchestration_planner_deployment``; one
    who does not gets the model they already configured.
    """
    settings = settings or {}
    configured_deployment = str(
        settings.get('chat_orchestration_planner_deployment') or ''
    ).strip()

    if settings.get('enable_gpt_apim', False):
        raw_models = settings.get('azure_apim_gpt_deployment', '') or ''
        apim_models = [model.strip() for model in raw_models.split(',') if model.strip()]
        deployment = configured_deployment or (apim_models[0] if apim_models else '')
        if not deployment:
            raise PlannerError('No chat deployment is configured')
        client = AzureOpenAI(
            api_version=settings.get('azure_apim_gpt_api_version'),
            azure_endpoint=settings.get('azure_apim_gpt_endpoint'),
            api_key=settings.get('azure_apim_gpt_subscription_key'),
        )
        return client, deployment

    deployment = configured_deployment
    if not deployment:
        gpt_model_obj = settings.get('gpt_model', {}) or {}
        if gpt_model_obj.get('selected'):
            deployment = (gpt_model_obj['selected'][0] or {}).get('deploymentName')
    if not deployment:
        raise PlannerError('No chat deployment is configured')

    api_version = settings.get('azure_openai_gpt_api_version')
    endpoint = settings.get('azure_openai_gpt_endpoint')

    if settings.get('azure_openai_gpt_authentication_type') == 'managed_identity':
        token_provider = get_bearer_token_provider(
            DefaultAzureCredential(), cognitive_services_scope
        )
        client = AzureOpenAI(
            api_version=api_version,
            azure_endpoint=endpoint,
            azure_ad_token_provider=token_provider,
        )
    else:
        api_key = settings.get('azure_openai_gpt_key')
        if not api_key:
            raise PlannerError('No chat credentials are configured')
        client = AzureOpenAI(
            api_version=api_version,
            azure_endpoint=endpoint,
            api_key=api_key,
        )

    return client, deployment
