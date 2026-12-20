# functions_image_edit_capability.py
"""What an image deployment can edit, and the size limits every image operation shares.

Version: 1.0.402
Implemented in: 1.0.402

Moved unchanged from ``functions_image_edit`` so image generation, image instruction options and
the routes can read the edit capability without importing the image editor.
"""

import io

from PIL import Image

from functions_ai_connections import AIConnectionError
from functions_image_api_route import (
    ImageGenerationError,
    resolve_image_generation_api_version,
    resolve_selected_image_capability,
)

__all__ = ['IMAGE_EDIT_MODE_MASKED', 'IMAGE_EDIT_MODE_REFERENCE', 'IMAGE_EDIT_MODE_REGENERATE', 'IMAGE_EDIT_MODE_UNAVAILABLE', 'ImageEditError', 'MAX_IMAGE_PIXELS', 'MAX_SOURCE_IMAGE_BYTES', 'MIN_IMAGE_EDIT_API_VERSION', '_open_image', 'image_api_version_supports_edit', 'resolve_image_edit_capability']


# A source image larger than this is not something to be round-tripping through an edit.
MAX_SOURCE_IMAGE_BYTES = 20 * 1024 * 1024


# Beyond this an image is not a chat illustration, and decoding it would cost more memory than
# the request is worth. Guards against a decompression bomb as much as against a large picture.
MAX_IMAGE_PIXELS = 12_000_000


class ImageEditError(ImageGenerationError):
    """Safe image-operation failure, retaining the existing shared-editor exception contract."""


# Source edits, region edits, and prompt-only regeneration are distinct operations.
IMAGE_EDIT_MODE_MASKED = 'masked'


IMAGE_EDIT_MODE_REFERENCE = 'edit'


IMAGE_EDIT_MODE_REGENERATE = 'regenerate'


IMAGE_EDIT_MODE_UNAVAILABLE = 'unavailable'


# /images/edits is only routable on a recent preview API version. An older one fails in a way
# that reads like a broken deployment, so it is detected up front and reported against the
# setting that causes it.
MIN_IMAGE_EDIT_API_VERSION = '2025-04-01-preview'


def image_api_version_supports_edit(api_version):
    """Return whether an Azure OpenAI API version can route /images/edits.

    Preview versions are dated, so the leading ``YYYY-MM-DD`` is compared. An unparseable value
    is treated as unsupported: guessing optimistically would trade a clear message here for an
    opaque failure after the reader has already selected a region.
    """
    if str(api_version or '').strip() == 'v1':
        return True
    parts = str(api_version or '').strip().split('-')
    if len(parts) < 3:
        return False
    try:
        candidate = tuple(int(part) for part in parts[:3])
    except (TypeError, ValueError):
        return False
    return candidate >= (2025, 4, 1)


def resolve_image_edit_capability(settings):
    """Describe how images from this deployment may be changed.

    Returned rather than raised, because the answer drives what the editor offers *before* a
    reader does any work. Being told up front that only whole-image regeneration is available is
    a usable experience; painting a mask and then being refused is not.

    Resolving this projection must not initialize runtime clients, read secrets, or turn
    a cleared shared default into a bootstrap failure.
    """
    settings = settings if isinstance(settings, dict) else {}
    unavailable = {
        'mode': IMAGE_EDIT_MODE_UNAVAILABLE, 'enabled': False, 'supported': False,
        'model_name': '', 'reason': '', 'api': '', 'editing': False, 'masking': False,
        'provider_label': '', 'cloud_label': '', 'availability': 'unknown',
        'availability_reason': '', 'sizes': [], 'qualities': [], 'backgrounds': [],
        'input_formats': [], 'output_formats': [],
        'max_reference_images': 0, 'input_fidelity': False,
    }
    if not settings.get('enable_image_generation'):
        return {**unavailable, 'reason': 'Image generation is not enabled.'}
    try:
        capability = resolve_selected_image_capability(settings)
        api_version = resolve_image_generation_api_version(settings)
    except AIConnectionError as exc:
        return {**unavailable, 'reason': exc.public_message}
    capability['enabled'] = True
    if (
        capability['api'] == 'images'
        and capability['provider'] in ('azure_openai', 'foundry')
        and capability['editing']
        and not image_api_version_supports_edit(api_version)
    ):
        capability.update(
            mode=IMAGE_EDIT_MODE_REGENERATE, editing=False, masking=False,
            max_reference_images=0, input_fidelity=False,
            reason=f'Source-image editing requires Images API version {MIN_IMAGE_EDIT_API_VERSION} or newer.',
        )
    elif capability['editing'] and not capability['masking']:
        capability['reason'] = (
            'This model supports whole-image reference edits, but an uploaded-mask operation '
            'is not documented for this integration.'
        )
    elif not capability['editing']:
        capability['reason'] = (
            'This model is configured for generation only. Regeneration creates a new whole image from the prompt.'
        )
    return capability


def _open_image(image_bytes, what):
    """Decode image bytes into a Pillow image, refusing anything implausible.

    The dimension check runs against the header, *before* the raster is decoded. ``Image.open``
    only reads enough to populate ``size``; ``load`` is what allocates the pixels. Checking
    after loading -- which is the obvious way to write this -- would mean a file declaring
    50000x50000 had already been expanded into memory by the time it was rejected, which is
    precisely the attack the limit exists to stop.
    """
    if not image_bytes:
        raise ImageEditError(f'The {what} is empty')

    try:
        image = Image.open(io.BytesIO(image_bytes))
    except Exception as exc:
        raise ImageEditError(f'The {what} could not be read as an image') from exc

    width, height = image.size
    if width <= 0 or height <= 0:
        raise ImageEditError(f'The {what} has no dimensions')
    if width * height > MAX_IMAGE_PIXELS:
        raise ImageEditError(f'The {what} is too large to process')

    try:
        image.load()
    except Exception as exc:
        raise ImageEditError(f'The {what} could not be read as an image') from exc

    return image
