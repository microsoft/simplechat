# Yamcs Action

Implemented in version: **0.250.212**
Personal service/proxy credential sources implemented in: **0.261.333**,
recorded in `application/single_app/config.py`.
Functions read only the configured instance (no `instance` argument) from: **1.0.48**.

Related config.py version update: `application/single_app/config.py` is **0.250.212** for this implementation.

## Overview

The Yamcs action lets users connect SimpleChat agents to a [Yamcs](https://yamcs.org) mission control server through a first-class, read-only action. It uses the official Yamcs Python client, `yamcs-client`, and exposes telemetry, mission database, data link, and archive retrieval tools.

The action has its own configuration workflow in the Add/Edit Action modal, including a **Test Yamcs Connection** button. It does not reuse the OpenAPI, Databricks, or generic action forms.

Fixed/Implemented in version: **0.250.212**

## Safety Model

**This action is strictly read-only.** It cannot issue commands, set parameter values, run scripts, or enable/disable data links. The Yamcs Python client supports all of those operations; SimpleChat deliberately does not expose any of them. `list_commands` returns mission database command *definitions* only and never issues a command.

The read-only guarantee is enforced in three places:

1. Only read functions are declared in `YamcsPlugin.get_functions()` and in the plugin metadata, so no write operation is ever offered to an agent.
2. `additionalFields.read_only` is forced to `true` by `normalize_yamcs_additional_fields()` and cannot be turned off from a stored manifest.
3. The optional archive SQL function is disabled by default and, when enabled, is restricted to `SELECT`, `SHOW`, `DESC`, and `DESCRIBE` statements with a forbidden-keyword guard.

## Dependencies

- Python package: `yamcs-client==2.1.0`
- A reachable Yamcs server URL, for example `https://yamcs.example.com:8090`
- Yamcs username/password, API key, bearer token, or a reusable workspace identity — or no credentials for an unsecured server
- Existing SimpleChat action storage, Key Vault secret handling, and Semantic Kernel plugin loading

### Licensing note

`yamcs-client` is licensed **LGPL-3.0**. It is consumed as an unmodified, dynamically linked pip dependency, which is the standard-compliant usage pattern. It is the first LGPL dependency in this repository, so downstream redistributors should confirm this fits their compliance posture.

### Protobuf compatibility

`yamcs-client` vendorizes its own protobuf runtime under `yamcs/protobuf/_vendor`, so it does **not** conflict with the repository's pinned `protobuf==6.33.5`. This has been verified with both packages installed together.

## Technical Specifications

- Plugin type: `yamcs`
- Runtime plugin: `semantic_kernel_plugins.yamcs_plugin.YamcsPlugin`
- Factory: `semantic_kernel_plugins.yamcs_plugin_factory.YamcsPluginFactory`
- Shared defaults and normalization: `functions_yamcs_operations.py`
- Additional settings schema: `application/single_app/static/json/schemas/yamcs_plugin.additional_settings.schema.json`
- Allowed auth definition: `application/single_app/static/json/schemas/yamcs.definition.json`
- Test connection endpoint: `POST /api/plugins/test-yamcs-connection`

Supported Semantic Kernel functions, all read-only:

| Function | Purpose |
| --- | --- |
| `list_instances` | List Yamcs instances available on the server, for discovery; the result names the configured instance as `configured_instance` |
| `list_links` | List data links with status and packet counts |
| `list_parameters` | List mission database parameters, filterable by name text or parameter type |
| `describe_parameter` | Describe one parameter, including type, units, and enumerations |
| `list_commands` | List command *definitions* only; never issues a command |
| `get_parameter_values` | Read the latest processed values for one or more parameters |
| `list_parameter_history` | Read archived values for a parameter over a time range |
| `list_events` | Read archived events, filterable by severity, source, and text |
| `list_packets` | Read archived telemetry packet metadata |
| `list_alarms` | Read archived alarms |
| `execute_archive_sql` | Run a guarded read-only archive SQL statement; disabled by default |

### Instance

Every function reads the one Yamcs instance the action is configured for
(`additionalFields.instance`), and each result reports it as `instance`. No function takes an
`instance` argument, so a model cannot send a read to another instance, or mistake a
spacecraft's name for one. An agent that needs several instances is given one Yamcs action per
instance and chooses between the actions. Before 1.0.48 every function except `list_instances`
took an optional `instance` argument; see the
[instance argument fix](../fixes/YAMCS_INSTANCE_ARGUMENT_REMOVAL_FIX.md).

### Parameter names

Yamcs addresses a parameter by its qualified name, such as `/YSS/SIMULATOR/BatteryVoltage1`, or
by an alias written `NAMESPACE/NAME`. From 1.0.48, `get_parameter_values`, `describe_parameter`
and `list_parameter_history` check each name before anything is read. A name of neither form,
such as `battery voltage`, is refused as the call's argument: `error_type: invalid_argument`,
`code: parameter_name_not_qualified`, the `argument` and the refused `names`. The model can then
find the qualified name with `list_parameters` and call again. An orchestration action step
records this refusal as a call the model may make again.

### Endpoint handling

The action stores the normalized Yamcs server URL as its `endpoint`, mirrored into `additionalFields.server_url`. A URL entered without a scheme is normalized to `https://`.

This normalization matters: a bare `host:port` address such as `yamcs.example.com:8090` is interpreted by the Yamcs client as **plain HTTP**, and Python's `urlparse` misreads the hostname as a URL scheme. SimpleChat therefore detects the scheme with an explicit `^https?://` check and defaults to HTTPS.

### Result bounding

Every retrieval is bounded before it reaches an agent:

- Yamcs list APIs return lazily paginating iterables, so each call is capped with `itertools.islice(..., max_rows)`.
- Serialized results are truncated at `byte_limit`.
- Responses report `row_count` and a `truncated` flag.
- Error messages pass through a secret redaction filter before being returned or logged.

## Configuration Options

- `server_url`: Yamcs server base URL including port. TLS is derived from the scheme.
- `instance`: the Yamcs instance every function reads, for example `simulator`. To read another instance, add another Yamcs action.
- `processor`: processor used for live parameter reads; defaults to `realtime`.
- `auth_method`: `username_password`, `api_key`, `bearer_token`, or `none`.
- `tls_verify`: verify the server TLS certificate; defaults to `true`.
- `read_only`: always `true`; stored for parity with other connector actions.
- `enable_archive_sql`: allow guarded read-only archive SQL; defaults to `false`.
- `enable_basic_auth`: send an HTTP Basic `Authorization` header so a reverse proxy in front of Yamcs can authenticate the caller; defaults to `false`.
- `basic_auth_username`: username presented to the reverse proxy.
- `basic_auth_password`: password presented to the reverse proxy; stored in Key Vault.
- `basic_auth_identity_id`: optional reusable identity supplying the proxy username and password.
- `max_rows`: per-call row limit, bounded from 1 to 5000; defaults to 500.
- `timeout`: HTTP request timeout in seconds, bounded from 1 to 300; defaults to 30.
- `byte_limit`: approximate serialized result size limit, bounded from 1000 to 2000000.

### TLS verification policy

Corrected in Development version **0.261.442**, with the related patch update in
`application/single_app/config.py`; ported from the [main fix](https://github.com/microsoft/simplechat/pull/1937).

The configured `tls_verify` is passed as a request default for connection testing,
initial login, action API calls, and token renewal. Explicitly disabling
verification is no longer overridden by an environment CA bundle. Verification
remains enabled by default, and verified requests still use the configured CA
bundle. There is no automatic retry with verification disabled.

The [existing container certificate workflow](../../guides/docker-customization.md#custom-certificate-authorities)
is unchanged, as are destination/redirect checks and personal credential recovery.
See the [TLS setting fix](../fixes/YAMCS_TLS_VERIFY_ENV_OVERRIDE_FIX.md)
for the request-policy details and regression coverage.

### Authentication mapping

| UI authentication method | `auth.type` | `auth.identity` | `auth.key` | Yamcs client credential |
| --- | --- | --- | --- | --- |
| Username and Password | `username_password` | username | password | `Credentials(username=..., password=...)` |
| API Key | `key` | — | API key | `APIKeyCredentials(key)`, sent as `x-api-key` |
| Bearer Token | `key` | — | access token | `Credentials(access_token=...)` |
| No Authentication | `NoAuth` | — | — | `None` |
| Reusable Identity | `identity` | identity id | resolved at runtime | resolved from the identity auth type |

Reusable identities are accepted when their auth type is `api_key`, `bearer_token`, or `username_password`.

### Reverse proxy HTTP Basic authentication

Added in version 0.261.012.

A ground segment commonly publishes Yamcs through a reverse proxy, such as Apache, that
enforces HTTP Basic authentication against a directory before a request reaches Yamcs.
Yamcs behind such a proxy often runs with no authentication of its own. `enable_basic_auth`
addresses that topology as a layer independent of the Yamcs authentication method.

| Yamcs `auth_method` | Allowed with `enable_basic_auth` | Runtime behavior |
| --- | --- | --- |
| `none` | Yes | `BasicAuthCredentials(username, password)` is passed to `YamcsClient`, which sends `Authorization: Basic …` on every request. |
| `api_key` | Yes | `APIKeyCredentials` continues to send `x-api-key`, and the plugin sets the `Authorization` header on the client session. |
| `username_password` | No | Yamcs exchanges the credential for a bearer token carried in `Authorization`, and the `/auth/token` request would itself be refused by the proxy. |
| `bearer_token` | No | The bearer token also requires `Authorization`. |

The blocked combinations are a property of HTTP rather than a limitation of the
implementation: only one `Authorization` header can be sent. The rule is enforced in
`YamcsPlugin._validate_basic_auth_configuration`, in `PluginHealthChecker` at save time, in
the test-connection route, and in the action modal.

`BasicAuthCredentials` is imported separately from the other credential classes so a
deployment running a yamcs-client older than 1.8.8 keeps working for every non-proxy
authentication method and receives an actionable upgrade message only when proxy
authentication is actually requested.

`basic_auth_password` is listed in `YAMCS_SENSITIVE_ADDITIONAL_FIELDS`, so it inherits the
existing Key Vault storage, redaction, retrieval, and deletion behavior used by other action
secrets.

### Proxy credential identity mapping

The proxy credential has its own reusable identity reference, separate from the Yamcs
credential reference, so an action can use both at once. Because HTTP Basic authentication
is always a username and password pair, only `username_password` identities are offered.

| Reference | Manifest location | Accepted identity auth types |
| --- | --- | --- |
| Yamcs credential | `identity_id` | `api_key`, `bearer_token`, `username_password` |
| Proxy credential | `additionalFields.basic_auth_identity_id` | `username_password` |

Both references are resolved by `hydrate_action_identity_reference`, so every personal,
group, and global action path picks up the proxy reference without further changes. UI
hydration returns the identity's username but never its password; runtime hydration resolves
both. An identity resolves within the workspace scope that owns the action, so a personal
action paired with a personal identity uses that user's own credential. A shared group
action resolves one group-scoped credential rather than a distinct credential per member.

### Personal credentials on a shared action

With `credential_requirements.version = 1`, a Yamcs action can request a
personal `service` or `proxy` identity from each invoking user. An omitted slot
keeps configured credentials and same-scope identity behavior. Choosing a
personal source explicitly clears competing inline credentials and shared
identity references for that slot.

Users configure the required personal identity in a private chat card on first
use, then **Save and continue** the blocked work. A confirmed authentication
rejection can require replacement. Group/global action authors do not manage or
see the user's secret, and ordinary personal authoring permissions are not
required solely to satisfy an authorized shared action's request.

Personal source does not permit Yamcs username/password or bearer auth alongside
proxy Basic. The same HTTP-header restrictions apply. Connection testing for a
personal slot occurs through saved-action use in chat, not by silently falling
back to an administrator credential.

See [Personal action credentials](PERSONAL_ACTION_CREDENTIALS.md) for the
framework, storage behavior, continuation, and limitations.

Fixed in version **0.261.341**: runtime credential references are translated to
the action catalog's canonical format before reauthorization. This prevents a
correctly configured personal credential source from failing with a generic
validation error before its chat card appears. Existing actions, identities, and
private bindings do not need migration. See the
[personal credential prompt fix](../fixes/YAMCS_PERSONAL_CREDENTIAL_PROMPT_FIX.md).

## Usage Instructions

Create a new action from a personal, group, or admin action surface and choose **Yamcs**. Enter the Yamcs server URL and the instance name, and optionally change the processor from the `realtime` default.

Choose an authentication method and supply the matching credential, or select an action-capable reusable identity from the Yamcs identity selector. Choose **No Authentication** only for unsecured Yamcs instances such as a local simulator.

If the server is published through a proxy that challenges callers, enable **Reverse Proxy Authentication** and supply the proxy username and password. Where that password is reissued periodically, select a reusable identity instead so the credential is rotated once under **Workspace → Identities** rather than by editing every action. Leave the option off when reaching Yamcs directly.

Use **Test Yamcs Connection** to confirm the server is reachable, the credentials are accepted, and the configured instance exists. The test reports the Yamcs version and the number of available instances. When editing a saved action, the stored credential is resolved from Key Vault automatically, so the secret does not need to be re-entered to run a test.

If your agents need ad hoc archive queries, enable **read-only archive SQL**. Leave it off unless it is needed.

After saving the action, assign it to agents that need Yamcs telemetry or archive access. Agents can read whatever the configured Yamcs credentials are authorized to read.

## Testing and Validation

- Functional coverage: `functional_tests/test_yamcs_action_plugin.py` (15 tests)
- Reverse proxy coverage: `functional_tests/test_yamcs_basic_auth.py` (13 tests)
- TLS request-policy coverage: `functional_tests/test_yamcs_tls_verify.py` (7 tests,
  also exercised with optimized Python)
- Route policy coverage: `functional_tests/route_tests/` — the new endpoint is covered by the existing authenticated-route prefix rules
- JavaScript syntax checks: `plugin_modal_stepper.js` and `workspace/view-utils.js`
- Python compile checks cover the Yamcs helper, plugin, factory, loaders, health checker, routes, identity, Key Vault, and governance updates
- The credential mapping, client constructor behavior, and protobuf coexistence were verified against a real `yamcs-client==2.1.0` install

## Known Limitations

- The action is read-only in version 0.250.212. Commanding is intentionally out of scope.
- Yamcs permissions are enforced by Yamcs for the configured credentials.
- Streaming and subscription APIs (parameter, packet, event, and alarm subscriptions) are not exposed, because agent tool calls are request/response.
- Testing a connection that uses a reusable identity requires saving the action first.
- Reverse proxy HTTP Basic authentication cannot be combined with Yamcs username/password or access token authentication, because only one `Authorization` header can be sent.
- Ordinary shared identity references resolve in the action's own workspace. Use an explicit personal credential source when every operator must supply their own identity; only Yamcs supports that source in this release.
- Live connectivity is validated only when credentials and a reachable Yamcs server are configured in the running app.
