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
"""

import json
import logging

from functions_appinsights import log_event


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
    'rendering property; otherwise return null for it. Return only the JSON object.'
)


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


def resolve_instruction_image_options(settings, instruction, capability, explicit=None, client_factory=None):
    """Return {'size', 'quality', 'background'} for an instruction, explicit values first.

    ``explicit`` holds the options the request already set. Those are returned unchanged and
    are not asked about. When every offered option is already set, or the model offers none,
    no model call is made.

    A failed call leaves the unset options empty and is logged: the instruction itself still
    reaches the image model, so the edit happens without the rendering option rather than not
    at all.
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
        if client_factory is None:
            # The chat client is only needed when an instruction is read.
            from functions_block_revision_assist import resolve_assist_client

            client_factory = resolve_assist_client
        client, model = client_factory(settings)
        response = client.chat.completions.create(
            model=model,
            messages=[
                {'role': 'system', 'content': _SYSTEM_MESSAGE},
                {'role': 'user', 'content': text},
            ],
            response_format={
                'type': 'json_schema',
                'json_schema': {
                    'name': 'image_rendering_options',
                    'strict': True,
                    'schema': build_options_schema(offered),
                },
            },
        )
        choices = getattr(response, 'choices', None) or []
        reply = getattr(getattr(choices[0], 'message', None), 'content', '') if choices else ''
    except Exception as exc:
        log_event(
            '[IMAGE_GENERATION] Rendering options could not be read from an image instruction.',
            level=logging.WARNING,
            extra={'error_type': type(exc).__name__},
        )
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


def resolve_request_image_options(settings, request_text, editing=False):
    """Rendering options for a chat image request, read against the selected image model.

    ``editing`` selects the edit capability, used when the request carries reference images.
    The capability is resolved here so the caller does not need the image route's imports; a
    model that cannot be resolved has no options to offer, and the image request that follows
    reports that failure itself.
    """
    try:
        if editing:
            from functions_image_edit import resolve_image_edit_capability

            capability = resolve_image_edit_capability(settings)
        else:
            from functions_image_api_route import resolve_selected_image_capability

            capability = resolve_selected_image_capability(settings)
    except Exception:
        capability = {}
    return resolve_instruction_image_options(settings, request_text, capability)
