# Default Global Agent Startup Check Fix (v1.0.289)

## Issue

At startup, `ensure_default_global_agent_exists` in `functions_global_agents.py` creates the
**researcher** global agent when there are no global agents. It then went on to choose a default
global agent and saved it with `save_settings(settings)`, a function that does not exist anywhere
in the app. Had that line run, Python would have raised `NameError`, which the function's own
`except Exception` turned into the log entry "Error ensuring default global agent exists".

## Root cause

The block was left over from when settings were saved as a whole document. It could not do its
job, and it almost never ran:

- `get_settings()` merges its defaults into the stored settings and saves the result. The default
  for `global_selected_agent` is `{"name": "researcher", "is_global": True}`, so a missing
  selection, or one stored as `{}`, becomes **researcher** the first time settings are read. That
  is the agent the startup check creates.
- The block reached `save_settings` only when the stored selection was not a dict, or was a dict
  whose name was exactly `""`. No code in the app writes either value. Only a settings document
  edited by hand or written from outside the app could hold one.

`get_settings()` only adds keys that are missing, so it leaves those two values as they are.

So on a normal deployment, fresh or old, startup logged no error and the block saved nothing.

Fixed in version: **1.0.289**

## Technical details

### Files modified

- `application/single_app/functions_global_agents.py`: the selection block is removed. The
  function now only creates the researcher agent when there are no global agents. Its docstring
  says the selection comes from the settings defaults.
- `functional_tests/test_global_agents_default_selection_startup.py`: new.
- `application/single_app/config.py`: version 1.0.289.
- `functional_tests/cosmos_response_boundaries.json`: refreshed for the changed module.

### Why the block was removed and not repaired

Repairing the call with `update_settings` would have changed which agent people get by default,
and only in the two hand-edited states above:

- With a selection named `""`, chats where the user has not picked an agent of their own load no
  agent today; after a repair they would load the first enabled global agent.
- With a selection stored as a plain string, the admin **Agents** page shows the agent it names; a
  repair would replace it with the first enabled agent, which may be a different one.

"First enabled agent" is whatever an unordered Cosmos query returns first. Removing the block
keeps every deployment's default agent exactly as it is today.

### Testing

`test_global_agents_default_selection_startup.py` loads the real module with the Cosmos, Key Vault
and settings modules replaced by in-memory stand-ins. It checks that the function:

- with agents present and a selection named `""`, saves no agent and neither reads nor writes
  settings;
- with no agents, creates **researcher**, enabled and global, and leaves a string selection as it is;
- leaves an existing selection untouched;
- logs one error when creating the agent fails, and writes no settings.

It also reads the `get_settings()` defaults and checks that the default selection is
**researcher**, which the function's docstring relies on.

### Impact

No change to which agent anyone gets by default, to chats, or to workflows. A missing setting still
becomes **researcher**. A hand-edited setting with a blank name, or one that is not an agent entry,
is still left unchanged, and chats then run as they do with no default agent selected, as before.
The undefined name is gone.

## Validation

- Before the fix: three of the six tests fail. The function reads settings in every case, and with
  a selection named `""` or a string selection it logs "Error ensuring default global agent exists".
- After the fix: all six pass.
