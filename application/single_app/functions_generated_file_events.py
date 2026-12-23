# functions_generated_file_events.py
"""The moment a generated file can be opened, announced by the code that stores it.

The stores sit below the workspace saves that act on it, so the call goes through a platform hook.
A process with no application context can't start a save, and an orchestration task that may not make
files may not save one either; neither reaches the hook.
"""

from flask import has_app_context

from functions_orchestration_execution_policy import generated_file_publication_allowed
from platform_hooks import platform_hook


def announce_generated_file_ready(user_id, conversation_id, message_id):
    """Tell the workspace saves a file is ready for the person who asked for it."""
    if user_id and conversation_id and message_id and has_app_context() and generated_file_publication_allowed():
        platform_hook("generated_file_ready")(user_id, conversation_id, message_id)
