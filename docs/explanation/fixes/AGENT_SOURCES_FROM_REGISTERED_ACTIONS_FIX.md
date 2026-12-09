# The Agent's Own Sources Come From The Actions It Was Registered With

Version: 1.0.127
Fixed in: 1.0.127

## Issue

In run 20 (build 1.0.105), AGT-01 and AGT-06 asked the fictional Orbit-1 exercise review agent
about its handbook in classic chat. The handbook is in the agent's assigned knowledge. The agent
has two attached actions: a global Document Search action and a global read-only Yamcs action.
In both cases the agent called nothing and asked the person for the handbook. AGT-01 asked in
text and AGT-06 asked through the question form.

From 1.0.90 a check should catch this. If the agent asks the person, or replies, before it
consults its own sources, its first attempt goes back to it with the typed finding
`knowledge_not_consulted`. In run 20 it never fired. Telemetry held no `[AGENT_SOURCES]` record,
which is logged every time the finding is given, in the 72 hours before the run. The question
function was offered to the agent and both turns loaded both actions (`Loaded 2/2 plugins`),
but no plugin was called.

## Root Cause

The check reads the agent's sources with `describe_read_sources(agent)`. Like
`describe_agent_scope` → `_attached_actions`, it found each configured action through its
kernel functions: `function.method.__self__.manifest`. It then kept only manifests with a
trusted origin (`get_action_origin`).

Every configured action is loaded through `register_action_plugin`, whatever its origin. That
path replaces each kernel function's `method` twice:

- `LoggedPluginLoader._wrap_plugin_functions` replaces each `@kernel_function` method on the
  instance with the invocation-logging wrapper.
- `bind_prepared_action` (`action_usage.py`) replaces `function.method` with the action-usage
  wrapper. This happens for every action whose manifest has a trusted origin.

Both wrappers are `functools.wraps` closures, and these have no `__self__`. So for every action
the loader registers, `__self__` was missing and the manifest lookup returned `None`:

- `read_actions` was empty, so `unconsulted_sources` returned `None`, which means nothing to
  consult.
- The agent's own turn context listed no attached actions.

This affected personal, group and global actions the same way, so it was not specific to merging
global actions into the per-user kernel. The 1.0.90 tests added plugins to the kernel directly
with `kernel.add_plugin`, which keeps `method` bound, so they never took the loader's path.

## Technical Details

### Files Modified

- `application/single_app/action_bound_registry.py` (new)
  - `record_bound_action` keeps a `BoundAction`: the runtime plugin name and a copy of the
    trusted manifest the action was registered with. Only manifests with an origin are recorded.
    The record is private kernel state, kept beside the existing runtime name bindings.
  - `bound_actions(kernel)` returns the recorded actions that are still loaded, in
    registration order.
  - The module imports only `functions_action_manifest`. Putting the record in a leaf module
    keeps `functions_agent_turn_scope` from importing `action_runtime_contracts`, whose
    `action_usage` dependency would close an import cycle back to the action credential
    continuation module.
- `application/single_app/action_runtime_contracts.py`
  - `register_action_plugin` calls `record_bound_action` once the plugin is added.
- `application/single_app/functions_agent_turn_scope.py`
  - `describe_read_sources` and `_attached_actions` read `bound_actions(kernel)` and no longer
    look at `method.__self__`.
  - Plugins added without registration, such as the application's built-in Time, Math and
    tabular plugins, are not listed. This was already the rule.
  - `get_action_origin` is unchanged.
- `application/single_app/config.py`: version 1.0.127.
- `functional_tests/test_agent_sources_loaded_actions.py`: new.
- `functional_tests/test_agent_paths_run17.py` and `test_agent_paths_run18.py` now register their
  actions with `register_action_plugin`, the way the loader does.

### Other Readers Of `method.__self__`

Two other places reach an action's manifest or class through `function.method.__self__`. For
loader-registered actions they also see nothing. This change leaves both as they were:

- `functions_action_credential_continuation._signature` includes each action's manifest and
  origin in the credential checkpoint's change guard. For loaded actions, that list has been
  empty. The guard still covers the agent's configuration, model and function names.
- `functions_orchestration_operations` `function_filter` reads the plugin's class for two
  purposes: to skip journaling for M365 and Microsoft Graph actions, and to allow a safe pause
  for Yamcs and agent actions. For loaded actions it sees no class, so neither applies.

Moving these to `bound_actions` would change the checkpoint guard and orchestration journaling,
so it is separate work.

The other `get_action_origin` callers get their manifests directly from the store or the loader,
not from a kernel function, so they are unaffected.

## Testing

`test_agent_sources_loaded_actions.py` loads a Document Search action and a Yamcs read-only
action through the real `LoggedPluginLoader`. This includes plugin creation, function wrapping
and `register_action_plugin`. The actions are loaded with each of the global, personal and group
origins. The test checks that:

- the wrapped functions still have no `__self__`;
- `describe_read_sources` lists both actions, and marks the Document Search;
- `unconsulted_sources` gives the finding when nothing was called, still lists the Document
  Search after only a Yamcs read, and returns `None` once the Document Search was called;
- `describe_agent_scope` lists both actions as callable, and not a plugin added without
  registration;
- a question asked before searching goes back with `knowledge_not_consulted` that names both
  actions;
- a reply written before searching goes back with `knowledge_not_consulted`, and the agent then
  searches and answers.

## Validation

- Before the fix, all five new tests fail: `read_actions` is empty, the scope lists no actions,
  and no finding is given.
- After the fix, all five pass.
- `test_agent_paths_run17.py`, `test_agent_paths_run18.py`, `test_action_runtime_names.py`,
  `test_action_credentials_sk_continuation.py` and `test_guided_user_input.py` pass.
