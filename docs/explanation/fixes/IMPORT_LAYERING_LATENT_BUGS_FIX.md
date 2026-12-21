# Import Layering Latent Bugs Fix

**Version: 1.0.215**

Fixed in version: **1.0.215**, recorded in `application/single_app/config.py`.

## Issue

Mapping every import of `application/single_app` for the import layering guard
(1.0.214) found four places where a name was used but never bound, or where a file
could not compile. Each failed silently or only on a path nobody exercised:

1. **Group agents requested without a group id never resolved.**
   `route_backend_chats._build_user_accessible_chat_agents` called
   `require_active_group(user_id)` to find the user's active group, but the module
   never imported it. The `NameError` was caught by `except Exception`, so the
   group was always left out: a group agent selected with `is_group` and no
   `group_id` was never among the chat's candidates.
2. **The admin Semantic Kernel plugins endpoint depended on an accident.**
   `list_semantic_kernel_plugins` in `app.py` declared `global kernel`, but
   `app.py` never binds a module-level `kernel`. It worked only because the
   Semantic Kernel loader sets `builtins.kernel` in global mode. In per-user mode,
   or before the loader ran, the endpoint failed with `NameError` (HTTP 500)
   instead of answering "Kernel not initialized".
3. **`encrypt_key` and `decrypt_key` in `functions_settings.py` could never run.**
   They referred to an `app` the module does not define, passed Flask's
   `SECRET_KEY` to Fernet (which needs a 32-byte URL-safe base64 key), and
   `decrypt_key` base64-decoded a Fernet token a second time. Nothing called them:
   no Python module, template, script, JSON file, test or dynamic load, and
   `functions_settings.__all__` does not export them. Secrets are stored through
   Key Vault (`functions_keyvault`).
4. **`functional_tests/force_refresh_public_workspace_metrics.py` did not compile.**
   It used `from config import *` inside a function, which Python rejects.

## Root cause

Function-local imports, star imports and `except Exception` hide a missing name
until the line runs, and then hide the error. The import graph, read from source,
shows each one.

## Technical details

### Files modified

| File | Change |
|---|---|
| `route_backend_chats.py` | Imports `require_active_group` from `functions_group` with the module's other group imports. The `except` now catches only the failures `require_active_group` documents: `ValueError` (no active group), `LookupError` (group not found), `PermissionError` (not a member, or role not allowed). Anything else is raised. |
| `app.py` | `list_semantic_kernel_plugins` reads `getattr(builtins, 'kernel', None)`, the place the loader stores the global-mode kernel, as `route_backend_chats.get_kernel` already does. |
| `functions_settings.py` | `encrypt_key`, `decrypt_key` and their imports (`base64`, `cryptography.fernet`) removed. `cryptography` stays a dependency; other modules use it. |
| `functional_tests/force_refresh_public_workspace_metrics.py` | Imports `cosmos_public_workspaces_container`, the one name it used from `config`. |
| `functional_tests/cosmos_response_boundaries.json` | `module_sha256` refreshed for the 39 owners in `route_backend_chats.py` and `functions_settings.py`. No owner's own code changed. |

### Behavior after the fix

- A chat request for a group agent that carries `is_group: true` and no
  `group_id` now finds the agent in the user's active group, after the same
  membership check as before (`find_group_by_id` and `get_user_role_in_group`).
  With no active group, or a group the user has left, the group is left out as
  intended.
- The plugins endpoint answers `{"error": "Kernel not initialized"}` with 500 when
  no global kernel is loaded, and lists the plugins when one is.

## Validation

`functional_tests/test_import_layering_latent_bugs_fix.py`:

- compiles `_build_user_accessible_chat_agents` from source and checks that the
  active group's agents are returned, that each documented failure leaves the
  group out, and that an unexpected error is raised; it also checks the
  module-level import. Run against the 1.0.210 source it fails on the missing
  import;
- calls `list_semantic_kernel_plugins` with and without `builtins.kernel`;
- checks that `encrypt_key` and `decrypt_key` are gone;
- compiles the metrics script.

`test_group_agent_runtime_compat.py` still passes. The Cosmos boundary check
reports 0 review gaps.
