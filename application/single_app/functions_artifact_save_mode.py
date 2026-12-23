# functions_artifact_save_mode.py
"""The per-user choice of what happens to things a conversation makes.

``always`` saves each one to the workspace when it is ready, ``ask`` shows a Save to workspace
control on it, and ``never`` leaves the control in the item's menu. It is a person's own choice,
stored with their settings, and there is no admin switch for it.
"""

from collections.abc import Mapping


ARTIFACT_SAVE_MODE_SETTING = "artifactSaveMode"
ARTIFACT_SAVE_ALWAYS = "always"
ARTIFACT_SAVE_ASK = "ask"
ARTIFACT_SAVE_NEVER = "never"
ARTIFACT_SAVE_MODES = (ARTIFACT_SAVE_ALWAYS, ARTIFACT_SAVE_ASK, ARTIFACT_SAVE_NEVER)
DEFAULT_ARTIFACT_SAVE_MODE = ARTIFACT_SAVE_ASK


def is_artifact_save_mode(value):
    return isinstance(value, str) and value in ARTIFACT_SAVE_MODES


def read_artifact_save_mode(user_settings):
    """The stored choice, or ``ask`` for someone who never made one."""
    value = user_settings.get(ARTIFACT_SAVE_MODE_SETTING) if isinstance(user_settings, Mapping) else None
    return value if is_artifact_save_mode(value) else DEFAULT_ARTIFACT_SAVE_MODE
