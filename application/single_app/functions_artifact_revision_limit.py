# functions_artifact_revision_limit.py
"""How many versions a saved chart, diagram or image keeps.

An administrator chooses a number from 20 to 50. A block that isn't saved keeps the fixed 20 of
``functions_message_block_revisions``, and a shared map's history is the map server's own.
"""

from collections.abc import Mapping

from public_errors import PublicValueError


ARTIFACT_REVISION_LIMIT_SETTING = "artifact_revision_limit"
ARTIFACT_REVISION_LIMIT_MIN = 20
ARTIFACT_REVISION_LIMIT_MAX = 50
ARTIFACT_REVISION_LIMIT_DEFAULT = 30


def validate_artifact_revision_limit(value):
    """The limit as a whole number, refusing anything outside the range."""
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if type(value) is float and value.is_integer():
        value = int(value)
    if type(value) is not int or not ARTIFACT_REVISION_LIMIT_MIN <= value <= ARTIFACT_REVISION_LIMIT_MAX:
        raise PublicValueError(
            f"Versions Kept Per Saved Item must be a whole number from {ARTIFACT_REVISION_LIMIT_MIN} "
            f"to {ARTIFACT_REVISION_LIMIT_MAX}."
        )
    return value


def get_artifact_revision_limit(settings):
    """The limit in force. A missing or damaged value reads as the default."""
    value = settings.get(ARTIFACT_REVISION_LIMIT_SETTING) if isinstance(settings, Mapping) else None
    try:
        return validate_artifact_revision_limit(value)
    except PublicValueError:
        return ARTIFACT_REVISION_LIMIT_DEFAULT


def clamp_artifact_revision_limit(value, settings):
    """The classic form's value held to the range, or the limit in force when it isn't a number."""
    try:
        number = int(str(value).strip())
    except ValueError:
        return get_artifact_revision_limit(settings)
    return min(ARTIFACT_REVISION_LIMIT_MAX, max(ARTIFACT_REVISION_LIMIT_MIN, number))
