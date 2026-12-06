# Yamcs Functions Read Only the Configured Instance

Version: 1.0.44
Fixed in: 1.0.44

## Issue

Run 16 tested build 1.0.28. In case AGT-02, a chat agent with a Yamcs action was asked about the
battery voltage of a spacecraft, called "Orbit-1" here. The agent made two calls and then ended
its turn:

1. `get_parameter_values("Orbit-1 battery voltage")`. The Yamcs client refused it as a validation
   error, because it needs a qualified parameter name.
2. `list_parameters(instance="orbit-1", search="battery")`. The agent passed the spacecraft's name
   as the Yamcs instance. The plugin answered with its typed refusal, "The instance argument names
   no instance on this server. Nothing was read.", and listed the supported choices. The agent
   stopped there.

Orchestration was not affected in run 16, because its action steps never passed an instance.

## Root cause

- Every Yamcs data function took an optional `instance` argument. When it was empty, the function
  used the action's configured instance (`additionalFields.instance`). The argument was in each
  function's tool schema, so the model saw an "instance" it could fill.
- A spacecraft and a Yamcs instance are different things, and nothing in the schema told them
  apart. The model filled the argument with the spacecraft, and the server had no instance by
  that name.
- This was the second time. In the ninth test run (build 0.261.552), an orchestration action
  step named the spacecraft as the instance in the same way. From 0.261.553, a 404 for a named
  instance was refused as a request (`error_type: invalid_argument`), so the model could
  correct it ([ninth run findings](ORCHESTRATION_NINTH_RUN_FINDINGS_FIX.md)). In run 16 the
  agent got that refusal and stopped anyway.
- An action is configured for exactly one instance. Both editors require one `instance` string,
  and the settings schema, the health check and the plugin's own validation reject an action
  without it. The argument offered the model a choice the configuration never made.

This is not a name-mapping problem, so the fix is not a mapping from spacecraft names to
instances. The argument is removed.

The first call has a cause of its own. Yamcs addresses a parameter by its qualified name
(`/SPACE/SYSTEM/Name`) or by an alias written `NAMESPACE/NAME`, and the Yamcs client refuses any
other name with a `ValueError`. The plugin reported that as `error_type: validation`, with the
client's message. An orchestration action step records `validation` as a finding the model
cannot correct, though nothing was read and the call only needed a qualified name.

## Technical details

### Files modified

- `application/single_app/semantic_kernel_plugins/yamcs_plugin.py`
  - `list_links`, `list_parameters`, `describe_parameter`, `list_commands`,
    `get_parameter_values`, `list_parameter_history`, `list_events`, `list_packets`,
    `list_alarms` and `execute_archive_sql` no longer take `instance`. Each one reads the
    configured instance and still reports it as `instance` in its result.
  - The plugin's method list (`metadata["methods"]`) no longer lists the argument.
  - `_resolve_instance` and `_refused_instance` are removed, along with the refusal branch in
    `_run`. No call can name an instance now, so nothing could reach them. A not-found answer
    from the server, such as a parameter that does not exist, is reported as before: as the
    server's failure, with `error_type: yamcs`.
  - `list_instances` stays, for discovery. Its result now also carries `configured_instance`,
    the instance every other function reads.
  - `get_parameter_values`, `describe_parameter` and `list_parameter_history` check each
    parameter name before connecting (`_refused_parameter_names`). The rule is the client's
    own: a name starts with `/` or contains `/`. A name of neither form is refused as the
    call's argument, with `error_type: invalid_argument`, `code: parameter_name_not_qualified`,
    the `argument`, the refused `names` and the instance. Nothing is read. An empty name is
    still reported by the function as required.
- `application/single_app/templates/_plugin_modal.html`,
  `application/v2_ui/src/lib/workspaceActionRegistry.ts` and
  `application/single_app/static/json/schemas/yamcs_plugin.additional_settings.schema.json`:
  the instance field's help says every function reads this instance, and that reading another
  one takes another Yamcs action. The classic editor and the schema called it the "default"
  instance.
- `docs/explanation/features/YAMCS_ACTION.md` and `docs/reference/actions/yamcs.md`: the
  function and configuration descriptions. `ORCHESTRATION_NINTH_RUN_FINDINGS_FIX.md` notes
  that its refusal is superseded.
- `application/single_app/config.py`: version 1.0.44.

### Where the model sees the functions

The chat agent and the orchestration action step both build their tool schemas from the
plugin's kernel functions. `register_action_plugin` wraps the plugin with
`KernelPlugin.from_object`, and Semantic Kernel derives each function's parameters from its
signature. No separate manifest, OpenAPI document or orchestration schema lists the Yamcs
parameters. So removing the argument from the signatures removes it from every tool schema.

### An instance the model sends anyway

The argument is in no schema now. If a model still sends one, Semantic Kernel (1.39.4, pinned)
answers "Received unexpected argument(s)" before the function runs. Nothing is read, and the
model can call again without it.

### More than one instance

An action reads one instance. There is one required `instance` field, and no configuration
holds a list. An agent that needs several instances is given one Yamcs action per instance.
The model then chooses an action, which was configured with its instance, and never types an
instance name. There is no other path.

### Saved actions

Saved actions keep `additionalFields.instance` unchanged. It is now the only source of the
instance, so existing actions work as they did. Agents and workflows store action references,
not function arguments, so no saved definition passes `instance`.

### The orchestration's refused-argument type

`functions_orchestration_actions.py` still treats `error_type: invalid_argument` as a call that
did nothing and may be made again. That contract is for any action. Yamcs no longer produces it
for an instance. It produces it for a parameter name it cannot address, so the action step's
ledger records that refusal as a call the model may make again, not as one it cannot correct.

### Impact

- A Yamcs agent can no longer send a read to an instance other than the configured one.
- Results are unchanged, except that `list_instances` also names the configured instance.
- Anyone who relied on an agent switching instances needs one action per instance.

## Validation

- `functional_tests/test_yamcs_no_instance_argument.py` (new)
  - For all eleven functions, these offer the same parameters, and none offers `instance`: the
    chat completions tool schema, the responses tool schema, the metadata the orchestration
    action step passes on, the Python signature and the plugin's method list.
  - Every data function reads the configured instance and reports it.
  - The run 16 search, made as the model can now make it (`list_parameters` with only
    `search`), goes through the kernel's function-call path. It reads the configured instance
    and returns the battery parameter.
  - A call that still carries `instance` reads nothing.
  - `list_instances` lists the server's instances, names the configured one and reads no
    instance.
- `functional_tests/test_yamcs_parameter_name_refusal.py` (new)
  - The run 16 first call, `get_parameter_values("Orbit-1 battery voltage")`, made through the
    kernel, is refused as its `parameters` argument and reads nothing.
  - `describe_parameter` and `list_parameter_history` refuse such a name the same way. One
    unaddressable name in a list refuses the call and is the only one named.
  - Qualified names and `NAMESPACE/NAME` aliases are read as before. An empty name is still
    reported as required.
- `functional_tests/test_orchestration_run13_findings.py`: the 0.261.553 refusal test is
  replaced by a check that no function takes an instance and the refusal helpers are gone.
- Run against the old plugin, the new file fails three tests: the schemas offer `instance`, a
  typed `Orbit-1` is read, and `list_instances` names no configured instance.
- `functional_tests/test_yamcs_action_plugin.py`, `test_yamcs_basic_auth.py` and
  `test_yamcs_tls_verify.py` pass unchanged.

### Before and after

| Call | Before | After |
|---|---|---|
| `list_parameters(search="battery")` | Reads the configured instance | Unchanged |
| `list_parameters(instance="orbit-1", search="battery")` | Server 404, refused as `invalid_argument`; the agent stopped | Not offered. Semantic Kernel answers that `instance` is unexpected, and nothing is read |
| `list_instances()` | Instance rows | Instance rows and `configured_instance` |
| `get_parameter_values("Orbit-1 battery voltage")` | Client `ValueError`, `error_type: validation`; recorded as not correctable in an action step | Refused before connecting: `invalid_argument`, `parameter_name_not_qualified`, `argument: parameters`; the model may call again |
