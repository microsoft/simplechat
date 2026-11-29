# agent_credentials.py
"""
The real agent credential save helper, for tests that stub functions_keyvault.
Version: 0.261.497
Implemented in: 0.261.497

functions_keyvault.keyvault_agent_save_helper binds each agent credential to its owner
and resource through agent_credential_contracts. Tests that replace functions_keyvault with
a stub still run this real helper over the real contracts. Key Vault storage must be off in
the settings passed in, so the helper stores nothing.
"""

import importlib
import re
import uuid
from copy import deepcopy

from test_support.agent_delegation import execute_functions, module_stub


def real_keyvault_agent_save_helper(settings):
    """Return the real keyvault_agent_save_helper, reading ``settings`` as the app settings."""
    if settings.get("enable_key_vault_secret_storage"):
        raise ValueError("The real save helper would write to Key Vault; turn storage off for the test.")
    credential_contracts = importlib.import_module("agent_credential_contracts")
    namespace = {
        **{name: value for name, value in vars(credential_contracts).items() if not name.startswith("__")},
        "deepcopy": deepcopy, "re": re, "uuid": uuid,
        "app_settings_cache": module_stub("app_settings_cache", get_settings_cache=lambda: settings),
        "validate_secret_name_dynamic": lambda value: False,
    }
    execute_functions("functions_keyvault.py", {"keyvault_agent_save_helper"}, namespace)
    return namespace["keyvault_agent_save_helper"]
