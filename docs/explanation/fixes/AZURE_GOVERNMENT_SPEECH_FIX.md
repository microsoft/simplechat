# Azure Government Speech routing, failure reporting, and deployment configuration (0.261.489)

Speech routing and failure reporting fixed in version: **0.261.450**

Deployment configuration fixed in version: **0.261.489**

Tracking issue: [#1946](https://github.com/microsoft/simplechat/issues/1946).
Application version: `application/single_app/config.py`.

## Issue and root cause

Managed-identity text-to-speech configuration previously used only the configured
region and ignored the endpoint. The Speech SDK region constructor does not
retain the resource-specific Government endpoint. This affects the shared
configuration used for voice discovery and synthesis. Microsoft requires
[endpoint-based SDK construction in sovereign clouds](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/sovereign-clouds).

Separately, chat Speech SDK recognition marked a canceled session complete without
propagating service errors. Failed sessions could appear to be silence or return
only the text recognized before the failure. Reaching the recognition deadline
also returned whatever partial results were available.

These are code-level findings, not a confirmed diagnosis of a customer's incident.
No customer logs, credentials, deployed version, authentication mode, or failing
workflow were available.

Version 0.261.489 addresses a separate deployment-time root cause. The Bicep
Speech account output is an STS token URL ending in
`/sts/v1.0/issuetoken`, while the application requires the resource base
endpoint for Speech SDK configuration. Post-configuration previously persisted
that STS URL verbatim, left authentication on the key default without populating
a key for managed-identity deployments, omitted the Speech resource ID, and did
not enable chat voice input or responses. A live Government deployment confirmed
that this combination returned fallback voices with "Speech service not
configured" even though the Speech resource and App Service identity RBAC were
valid.

## Changes and compatibility

`application/single_app/functions_documents.py` constructs managed-identity
synthesis configuration from the supplied endpoint for `AZURE_ENVIRONMENT` values
`usgovernment` and `custom`. It then assigns the existing
`aad#<resource-id>#<access-token>` authorization value, because the SDK rejects
passing `auth_token` together with `endpoint` in its constructor. Missing endpoints
fail explicitly in these clouds. The existing location and resource ID
requirements remain.

Public-cloud managed identity retains the region constructor. Key authentication
continues to use the configured endpoint and subscription key in all clouds.
Token audience selection in `config.py` is unchanged. For Government deployments,
configure `AZURE_ENVIRONMENT=usgovernment`, the resource's Government endpoint
(for example, `https://<resource-name>.cognitiveservices.azure.us`), matching
location such as `usgovvirginia`, resource ID, and identity permissions.

`deployers/bicep/postconfig.py` now normalizes a deployed Speech endpoint by
removing the STS token path. When a Speech resource is deployed, post-configuration
also enables audio upload transcription, chat speech-to-text, and chat
text-to-speech; persists the selected deployment authentication mode; records the
subscription, resource group, resource name, and full Speech resource ID; and
clears the unused key for managed-identity deployments. If the deployment does
not provision Speech, existing administrator-managed Speech settings are
preserved rather than overwritten with empty values.

`application/single_app/route_backend_speech.py` uses thread-safe completion and
failure signals. Service-error cancellation and unexpected interruption raise
errors even after partial recognition; an incomplete 120-second recognition wait
raises a timeout. End-of-stream and normal session completion still preserve
recognized text, and true silence still follows the existing no-speech response.
The recognizer is stopped on start/wait failures and its callbacks are disconnected.
The route retains its safe generic HTTP 500 response and temporary-file cleanup.

Diagnostics use the existing `[SPEECH]` tag with application-owned `failure_code`
values `speech_sdk_canceled`, `speech_sdk_interrupted`, and `speech_sdk_timeout`.
They do not contain audio, transcript text, tokens, keys, or provider error details.
Raw cancellation/transcript debug output and route traceback printing are removed
from this path. Fast Transcription remains bypassed for Government/custom clouds.

## Offline validation

`functional_tests/test_government_speech.py` loads real application modules in
fresh offline processes. Native SDK configuration checks cover Government/custom
endpoint retention, authorization-token format, public-cloud region compatibility,
key authentication, and required fields. Simulated recognizer events cover normal
recognition, silence, end-of-stream, cancellation with/without partial text,
interruption, timeout with/without partial text, late failure, startup failure,
safe route responses, cleanup, and cloud-specific Fast Transcription selection.
The logger sanitizer is exercised to verify stable failure codes survive.

Related TTS voice fallback, prosody, and V2 Speech resource ID regressions are
retained. The document-module Cosmos inventory is refreshed and its existing
owner-runtime SDK evidence rerun: the Speech helper changes no storage owner,
import binding, point/query consumer, partition routing, or ETag handling.
The 45 affected representative SDK cases pass. The full inventory gate remains
blocked by 18 pre-existing stale reviews in `route_backend_orchestration.py`;
this change does not approve or alter those unrelated reviews.

Validation uses no live Azure services. Native Speech SDK configuration behavior
is checked with both the locally installed 1.47.0 and application's pinned 1.48.2.
This does not prove service availability, RBAC, network access, or successful
recognition/synthesis against a deployed Government resource; those still require
an authorized environment-specific smoke test.

`functional_tests/test_deployment_configuration.py` now runs the real
post-configuration entry point with a Government Speech STS endpoint and verifies
that it persists a base custom-domain endpoint, managed-identity metadata, and
enabled voice capabilities. It also verifies that a deployment without Speech
preserves manual settings.

## Live validation

In the Azure Government deployment, the corrected settings completed a
managed-identity round trip using 556 live voices returned from the configured
Speech resource:

1. Voice discovery returned `source: "azure"` and no warning.
2. `POST /api/chat/tts` returned HTTP 200 `audio/mpeg`.
3. The generated MP3 was converted to 16 kHz mono WAV.
4. `POST /api/speech/transcribe-chat` returned HTTP 200 with
   `Testing Azure government speech integration.`
