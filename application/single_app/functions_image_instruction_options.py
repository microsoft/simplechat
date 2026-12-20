# functions_image_instruction_options.py
"""Read the rendering options a plain-language image instruction asks for.

The image editor offers two ways to change an image: an instruction ("Ask AI") and the
rendering controls (size, quality, background). Some changes are only possible through the
controls. A transparent background is the clearest case: the image model cannot produce an
alpha channel from prompt text, so "make the background transparent" sent as text alone comes
back as a painted checkerboard. The API's ``background`` option is what makes real
transparency.

This module lets an instruction reach those same options. A chat model reads the instruction
and returns a value for each option the selected image model offers, chosen from that model's
own list or left unset. The values are checked against the capability again before they are
returned, so nothing outside the image model's options can reach the request.

Options the reader set explicitly always win: this only fills options the request left empty.

The chat model is the one a chat turn from the same person would use (from 1.0.47), bound
through chat's own resolver as Ask AI on a diagram or chart binds it
(``functions_model_connection_requests``). The prompt always carries the options schema, so any
chat model can answer; a connection that declares structured output is also held to that schema
with ``response_format``. Length and sampling options come from the declared reasoning
capability. A read that fails is logged with a closed code and leaves the options unset.
"""

import json
import logging

from functions_appinsights import log_event
from functions_model_connection_requests import (
    ModelConnectionUnavailable,
    bind_user_chat_model,
    bound_model_capabilities,
    completion_parameters,
    declared_capability,
    describe_model_connection,
    describe_provider_failure,
    reply_finish_reason,
)


OPTION_FIELDS = (('size', 'sizes'), ('quality', 'qualities'), ('background', 'backgrounds'))

_OPTION_MEANINGS = {
    'size': 'Output dimensions in pixels, width x height.',
    'quality': 'Rendering quality of the output image.',
    'background': (
        'transparent produces a real alpha channel (no background pixels); '
        'opaque produces a solid, filled background.'
    ),
}

_SYSTEM_MESSAGE = (
    'You read an instruction for changing or creating an image and report which image API '
    'rendering options it asks for. Set an option only when the instruction asks for that '
    'rendering property; otherwise return null for it. Return only the JSON object, with no '
    'code fence, matching this JSON schema:\n'
)

# The reply is one small JSON object. Sent as ``max_tokens`` to a model that declares it does
# not reason, with temperature 0 so the same instruction reads the same way.
OPTIONS_REPLY_BUDGET = 200
OPTIONS_TEMPERATURE = 0

# Sent as ``max_completion_tokens`` to a model that declares it reasons: its hidden reasoning is
# spent from the same allowance as the reply.
OPTIONS_REASONING_BUDGET = 8000

# Why a read produced no options. Closed: the log records the code.
READ_FAILURE_MODEL_UNAVAILABLE = 'model_unavailable'
READ_FAILURE_PROVIDER_FAILED = 'provider_failed'
READ_FAILURE_REPLY_TRUNCATED = 'reply_truncated'
READ_FAILURE_REPLY_UNUSABLE = 'reply_unusable'


def offered_options(capability):
    """Return {option: [allowed values]} for the options this image model offers."""
    capability = capability if isinstance(capability, dict) else {}
    offered = {}
    for name, plural in OPTION_FIELDS:
        values = [value for value in capability.get(plural) or () if isinstance(value, str) and value]
        if values:
            offered[name] = values
    return offered


def build_options_schema(offered):
    """A strict JSON schema with one nullable enum per offered option."""
    properties = {
        name: {
            'type': ['string', 'null'],
            'enum': list(values) + [None],
            'description': _OPTION_MEANINGS[name],
        }
        for name, values in offered.items()
    }
    return {
        'type': 'object',
        'properties': properties,
        'required': list(properties),
        'additionalProperties': False,
    }


def parse_options_reply(reply, offered):
    """Keep only values the image model offers; anything else is dropped as unset."""
    try:
        parsed = json.loads(reply or '')
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        name: parsed[name]
        for name, values in offered.items()
        if isinstance(parsed.get(name), str) and parsed[name] in values
    }


def build_options_request(offered, capabilities):
    """Return the messages and options for one read, from the connection's declared capabilities.

    The schema is always in the prompt. ``response_format`` holds the reply to it only when the
    connection declares structured output: a connection with explicit model routing refuses the
    option otherwise, and some clients drop it without a word.
    """
    schema = build_options_schema(offered)
    request = {
        'messages': [
            {'role': 'system', 'content': _SYSTEM_MESSAGE + json.dumps(schema)},
        ],
        **completion_parameters(
            capabilities,
            reply_budget=OPTIONS_REPLY_BUDGET,
            reasoning_budget=OPTIONS_REASONING_BUDGET,
            temperature=OPTIONS_TEMPERATURE,
        ),
    }
    if declared_capability(capabilities, 'structuredOutput') is True:
        request['response_format'] = {
            'type': 'json_schema',
            'json_schema': {'name': 'image_rendering_options', 'strict': True, 'schema': schema},
        }
    return request


def _log_unread(code, details, user_id):
    log_event(
        '[IMAGE_GENERATION] Rendering options could not be read from an image instruction.',
        level=logging.WARNING,
        extra={'failure_code': code, 'user_id': user_id, **details},
    )


def resolve_instruction_image_options(
    settings, instruction, capability, explicit=None, *, user_id, model_selection=None,
):
    """Return {'size', 'quality', 'background'} for an instruction, explicit values first.

    ``explicit`` holds the options the request already set. Those are returned unchanged and
    are not asked about. When every offered option is already set, or the model offers none,
    no model call is made.

    ``user_id`` is the person asking and ``model_selection`` the model their request names, as
    ``read_model_selection`` reads it; the read is made on that model, or on the default.

    A failed read leaves the unset options empty and is logged with its code: the instruction
    itself still reaches the image model, so the edit happens without the rendering option
    rather than not at all.
    """
    explicit = explicit if isinstance(explicit, dict) else {}
    resolved = {name: str(explicit.get(name) or '') for name, _plural in OPTION_FIELDS}
    text = str(instruction or '').strip()
    offered = {
        name: values for name, values in offered_options(capability).items() if not resolved[name]
    }
    if not text or not offered:
        return resolved

    try:
        binding = bind_user_chat_model(settings, user_id=user_id, model_selection=model_selection)
    except ModelConnectionUnavailable as exc:
        _log_unread(READ_FAILURE_MODEL_UNAVAILABLE, exc.details, user_id)
        return resolved
    try:
        capabilities = bound_model_capabilities(binding)
        connection = describe_model_connection(binding, capabilities)
        request = build_options_request(offered, capabilities)
        request['messages'].append({'role': 'user', 'content': text})
        try:
            response = binding.client.chat.completions.create(model=binding.deployment, **request)
        except Exception as exc:
            _log_unread(
                READ_FAILURE_PROVIDER_FAILED, {**connection, **describe_provider_failure(exc)}, user_id,
            )
            return resolved
    finally:
        binding.close()

    choices = getattr(response, 'choices', None) or []
    if not choices:
        _log_unread(READ_FAILURE_REPLY_UNUSABLE, connection, user_id)
        return resolved
    finish_reason = reply_finish_reason(choices[0])
    if finish_reason == 'length':
        _log_unread(
            READ_FAILURE_REPLY_TRUNCATED, {**connection, 'response_finish_reason': finish_reason}, user_id,
        )
        return resolved
    reply = getattr(getattr(choices[0], 'message', None), 'content', None)
    try:
        parsed = json.loads(reply if isinstance(reply, str) else '')
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        _log_unread(READ_FAILURE_REPLY_UNUSABLE, connection, user_id)
        return resolved

    for name, value in parse_options_reply(reply, offered).items():
        resolved[name] = value
    if any(resolved[name] and not explicit.get(name) for name in offered):
        log_event(
            '[IMAGE_GENERATION] Rendering options read from an image instruction.',
            extra={name: resolved[name] for name in offered if resolved[name]},
            debug_only=True,
        )
    return resolved


def resolve_request_image_options(settings, request_text, editing=False, *, user_id, model_selection=None):
    """Rendering options for a chat image request, read against the selected image model.

    ``user_id`` and ``model_selection`` choose the chat model that reads the request, as for
    ``resolve_instruction_image_options``.

    ``editing`` selects the edit capability, used when the request carries reference images.
    The capability is resolved here so the caller does not need the image route's imports; a
    model that cannot be resolved has no options to offer, and the image request that follows
    reports that failure itself.
    """
    try:
        if editing:
            from functions_image_edit_capability import resolve_image_edit_capability

            capability = resolve_image_edit_capability(settings)
        else:
            from functions_image_api_route import resolve_selected_image_capability

            capability = resolve_selected_image_capability(settings)
    except Exception:
        capability = {}
    return resolve_instruction_image_options(
        settings, request_text, capability, user_id=user_id, model_selection=model_selection,
    )
