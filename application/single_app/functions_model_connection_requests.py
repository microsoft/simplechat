# functions_model_connection_requests.py
"""One model request made for a person outside a chat turn, on the model a chat turn would use.

Ask AI on a diagram or chart (``functions_block_revision_assist``) and the reader that turns an
image instruction into rendering options (``functions_image_instruction_options``) each make one
chat completion for the person asking. Both go through here, so they cannot drift apart:

- The request names the model with the same fields a chat request carries, and chat's own
  resolver binds it for the person asking, or binds the default when the request names none.
- The request options come from what the bound connection declares about its model, never from
  the model's name, and a refused request is not retried with other options.
- A failure is described for the log by codes and the connection's kind: the provider's HTTP
  status and its own error code, type and parameter as single tokens. Never a key, an address,
  a deployment name or the provider's message.

Added in 1.0.47.
"""

import re


# The request fields that name a model, the same ones a chat request carries.
MODEL_SELECTION_FIELDS = (
    'model_deployment', 'model_id', 'model_endpoint_id', 'model_provider',
    'model_scope_type', 'model_scope_id',
)

# The same words chat uses when a selected model cannot be bound.
MODEL_UNAVAILABLE_MESSAGE = 'The selected model is unavailable. Choose an enabled model you can access.'

# A provider's own code, error type or parameter name, or a model connection's provider or
# source, as a log value: one lowercase token, never free text. Anything else is left out.
_LOG_TOKEN_PATTERN = re.compile(r'[a-z][a-z0-9_]{0,79}')


class ModelConnectionUnavailable(RuntimeError):
    """The model a request names, or the default, could not be bound for the person asking.

    ``details`` holds log-safe facts only: the resolver's exception class and whether the
    request named a model.
    """

    def __init__(self, details):
        super().__init__(MODEL_UNAVAILABLE_MESSAGE)
        self.details = dict(details)


def read_model_selection(data):
    """Return the model a request names, read from the fields a chat request uses.

    Only text values are read. An empty result means the request named no model, and the
    default is used: what a chat turn without a selection would get.
    """
    data = data if isinstance(data, dict) else {}
    return {
        field: data[field].strip()
        for field in MODEL_SELECTION_FIELDS
        if isinstance(data.get(field), str) and data[field].strip()
    }


def bind_user_chat_model(settings, *, user_id, model_selection=None):
    """Bind the model a chat turn from this person would use, through chat's own resolver.

    The resolver authorizes the selection for ``user_id`` (a personal connection must be the
    person's own, a group connection needs membership of that group), binds the default when
    nothing is selected, and never substitutes another model for one that cannot be used. A
    group connection is looked up in the group that owns it, which is the selection's scope.

    Returns the binding, which the caller closes. Any failure to bind raises
    ``ModelConnectionUnavailable``.
    """
    selection = read_model_selection(model_selection)
    seeds = {'model': selection or None, 'reasoning_effort': ''}
    if selection.get('model_scope_type', '').lower() == 'group' and selection.get('model_scope_id'):
        seeds['active_group_ids'] = [selection['model_scope_id']]
    try:
        # Lazy: the resolver loads the model clients, which a request that fails validation
        # never needs.
        from functions_orchestration_models import resolve_orchestration_model

        return resolve_orchestration_model(settings or {}, user_id=user_id, seeds=seeds)
    except Exception as exc:
        raise ModelConnectionUnavailable(
            {'exception_type': type(exc).__name__, 'model_requested': bool(selection)}
        ) from exc


def bound_model_capabilities(binding):
    """Return the capabilities a request to this binding is held to.

    A connection with explicit model routing carries its route on the client, and the client
    refuses any request that needs a capability the route does not declare; the route's
    capabilities are the binding's. Any other connection's are its model's effective profile:
    the catalog, then the connection's and the model's own declarations
    (``functions_model_catalog.apply_model_profile``).
    """
    route = getattr(getattr(binding, 'client', None), '_simplechat_route_policy', None)
    if isinstance(route, dict) and isinstance(route.get('capabilities'), dict):
        return route['capabilities']
    metadata = getattr(binding, 'model_metadata', None)
    capabilities = metadata.get('capabilities') if isinstance(metadata, dict) else None
    return capabilities if isinstance(capabilities, dict) else {}


def declared_capability(capabilities, name):
    """Return a declared capability: True, False, or None when it is not stated."""
    value = capabilities.get(name) if isinstance(capabilities, dict) else None
    return value if isinstance(value, bool) else None


def completion_parameters(capabilities, *, reply_budget, reasoning_budget, temperature):
    """Return the length and sampling options for one request, from declared capabilities only.

    A model that declares it reasons spends hidden reasoning from its completion allowance and
    accepts only its default temperature, so it is given ``max_completion_tokens`` set to
    ``reasoning_budget``. A model that declares it does not reason is given ``max_tokens`` set
    to ``reply_budget`` and ``temperature``. A model that declares neither is sent neither: its
    own defaults apply, which every chat model accepts. The model's name is never consulted.
    """
    reasoning = declared_capability(capabilities, 'reasoning')
    if reasoning is True:
        return {'max_completion_tokens': reasoning_budget}
    if reasoning is False:
        return {'max_tokens': reply_budget, 'temperature': temperature}
    return {}


def _log_token(value):
    """Return ``value`` as one lowercase log token, or None when it is not one."""
    if not isinstance(value, str):
        return None
    token = value.strip().lower()
    return token if _LOG_TOKEN_PATTERN.fullmatch(token) else None


def describe_model_connection(binding, capabilities=None):
    """Return what kind of model connection served a request, for the log.

    The provider (such as ``aoai`` or ``custom``), how the model was chosen (``request``,
    ``default`` or ``legacy``) and the declared reasoning capability that chose the request
    options. Never the connection's address, its identifiers or the deployment name.
    """
    facts = {}
    for field, value in (
        ('model_provider', getattr(binding, 'provider', None)),
        ('model_source', getattr(binding, 'source', None)),
    ):
        token = _log_token(value)
        if token:
            facts[field] = token
    if capabilities is None:
        capabilities = bound_model_capabilities(binding)
    reasoning = declared_capability(capabilities, 'reasoning')
    if reasoning is not None:
        facts['model_reasoning'] = reasoning
    return facts


def describe_provider_failure(exc):
    """Return the log-safe facts of a failed model call: never the provider's message.

    The provider's HTTP status, and its own error code, error type and the parameter it
    rejected, each kept only as a single lowercase token. Codes are lowercased so a provider's
    ``DeploymentNotFound`` is recorded as ``deploymentnotfound``; a numeric code repeats the
    status and is left out.
    """
    facts = {'exception_type': type(exc).__name__}
    status = getattr(exc, 'status_code', None)
    if not (type(status) is int and 100 <= status <= 599):
        status = getattr(getattr(exc, 'response', None), 'status_code', None)
    if type(status) is int and 100 <= status <= 599:
        facts['provider_status'] = status

    body = getattr(exc, 'body', None)
    detail = body.get('error', body) if isinstance(body, dict) else None
    detail = detail if isinstance(detail, dict) else {}
    for field, attribute in (
        ('provider_code', 'code'),
        ('provider_error_type', 'type'),
        ('provider_param', 'param'),
    ):
        value = detail[attribute] if attribute in detail else getattr(exc, attribute, None)
        token = _log_token(value)
        if token:
            facts[field] = token
    return facts


def reply_finish_reason(choice):
    """Return a choice's finish reason as lowercase text, whatever form the client gave it in."""
    reason = getattr(choice, 'finish_reason', None)
    reason = getattr(reason, 'value', reason)
    return reason.strip().lower() if isinstance(reason, str) else ''
