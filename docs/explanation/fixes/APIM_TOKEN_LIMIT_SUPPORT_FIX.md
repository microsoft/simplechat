# Per-User Token Limits With API Management Fix

## Header

- **Title:** Background calls carry the identity header, and a used-up token quota is named
- **Fixed/Implemented in version:** **1.0.277**, tracked in `application/single_app/config.py`
- **Issue:**
  - With the default identity value, **Object id and tenant id**, model calls that state only a user ID sent no identity header. An API Management (APIM) policy then counted them against a shared limit instead of the user's own.
  - When an APIM token quota ran out, chat showed a general error instead of the administrator's rate limit message.
  - The admin help text said that a user principal name is readable in gateway logs. The value has always been hashed.
- **Root cause:**
  - Work without a signed-in session passes `{'user_id': ...}` and no tenant, and the header is left out when a part of the identity is missing.
  - APIM answers a used-up quota with HTTP 403. The provider-condition policy types a limit only from a 429 or the provider's own limit code, and a 403 is normally a denied permission.

## Technical details

### The tenant of a background call

`resolve_model_endpoint_identity_context` fills in a missing tenant from the deployment's `TENANT_ID` when a user ID is known. The value is then the same as the one that user's signed-in requests send.

- A tenant from the session or the caller is never replaced.
- `TENANT_ID` is used only when it is a tenant ID. `common`, `organizations` and domain names are not, so the header is still left out.
- A user principal name cannot be filled in, so those two choices still send no header on these calls.

### A used-up token quota

The application reads one typed signal, never the message text: a 403 that carries the response header `x-simplechat-limit: token-quota`. The administrator adds it in the APIM `<on-error>` section.

- `functions_model_endpoint_diagnostics.py` reads the header from the error, its causes, or an Anthropic response, and keeps it on `SanitizedModelEndpointError`.
- `functions_provider_conditions.py` types it as `provider_quota_exceeded`. No caller waits for it or makes the request again, because a wait does not restore a quota.
- Chat shows the administrator's rate limit message. An orchestration step states that the token quota is used up.
- Any other 403 keeps its message, whatever its body says.

### Files modified

- `functions_model_endpoint_identity_header.py`
- `functions_model_endpoint_diagnostics.py`
- `model_endpoint_clients.py`
- `functions_provider_conditions.py`
- `functions_orchestration_failures.py`
- `functions_orchestration_model_failures.py`
- `route_backend_chats.py`
- `admin_settings_fields.py`

## Validation

- `functional_tests/test_model_endpoint_identity_header.py` covers the background value, a tenant that is already stated, and a `TENANT_ID` that is not a tenant ID.
- `functional_tests/test_gateway_token_quota_condition.py` covers the marked 403, an ordinary 403, other statuses that carry the header, and that no wait is started.

### Limitations

- The sample APIM policy has not been run on a live APIM instance.
- An orchestration planning request that meets a used-up quota keeps the planner's existing failure message.

## Impact

Deployments that already use the identity header with **Object id and tenant id** will see background calls counted against the user who owns the work. To show the rate limit message for a quota, add the `<on-error>` policy from the guide `docs/guides/limit-tokens-per-user-with-apim.md`.
