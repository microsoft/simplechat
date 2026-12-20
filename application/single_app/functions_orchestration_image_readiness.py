# functions_orchestration_image_readiness.py
"""Whether a plan's image steps can run now, and the image model's exact option values.

The capability registry asks while it lists the capabilities a plan may use, the planning context
asks before it offers reference images, and the image step asks again before it generates. It reads
the selected image operation's projection only, so it sits below the registry and the image step.
"""

import logging

from functions_appinsights import log_event
from functions_image_proposals import image_generation_is_enabled


_OPTION_NAMES = (('size', 'sizes'), ('quality', 'qualities'), ('background', 'backgrounds'))


def image_generation_readiness(settings):
    """Whether planned images can be generated now, and the model's exact option values.

    Reads the selected image operation's projection only. No client is built and no
    credential is resolved, so describing a plan never contacts the image service.
    """
    if not image_generation_is_enabled(settings):
        return {'status': 'unavailable', 'reason': 'image_generation_disabled'}
    try:
        # The image route pulls in connection metadata that only image work needs.
        from functions_image_api_route import resolve_selected_image_capability

        capability = resolve_selected_image_capability(settings)
    except Exception as exc:
        log_event(
            '[IMAGE_GENERATION] The configured image model cannot generate planned images.',
            level=logging.WARNING, debug_only=True, extra={'error_type': type(exc).__name__},
        )
        return {'status': 'unavailable', 'reason': 'image_generation_unavailable'}
    # Reference images need the edit operation; without it, images are still generated from prompts.
    try:
        from functions_image_edit_capability import resolve_image_edit_capability
        from functions_image_references import effective_max_reference_images

        edit_capability = resolve_image_edit_capability(settings)
        if not isinstance(edit_capability, dict) or edit_capability.get('enabled') is False:
            edit_capability = {}
        max_reference_images = effective_max_reference_images(edit_capability)
    except Exception as exc:
        log_event(
            '[IMAGE_GENERATION] Reference images are unavailable for planned images.',
            level=logging.WARNING, debug_only=True, extra={'error_type': type(exc).__name__},
        )
        edit_capability, max_reference_images = {}, 0
    return {
        'status': 'available',
        **{plural: [value for value in capability.get(plural) or () if isinstance(value, str)]
           for _name, plural in _OPTION_NAMES},
        'editing': bool(edit_capability.get('editing')) and max_reference_images > 0,
        'max_reference_images': max_reference_images,
        'input_fidelity': edit_capability.get('input_fidelity') is True,
        'input_formats': [value for value in edit_capability.get('input_formats') or () if isinstance(value, str)],
    }
