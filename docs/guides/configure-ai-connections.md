---
layout: page
title: "Configure AI connections"
description: "Configure shared AI resources once and choose independent chat, image, and embedding defaults."
section: "Guides"
audience: admin
version: "0.261.461"
---

## What this does

AI Connections keeps a resource's address, authentication, and models together. Chat,
image generation, and embeddings select models from that shared source instead of keeping separate
copies of the same endpoint and key. Rotating a shared connection's credential then
updates the connection used by its published tasks.

Implemented in version: **0.261.105**.
Provider-qualified image operations and Custom image connections were implemented
in version **0.261.107**, tracked in `application/single_app/config.py`.
[Issue #1436](https://github.com/microsoft/simplechat/issues/1436) tracks the shared
connection and GPT image-generation changes.

## When to use shared connections

Use one connection when chat and images use the same resource and authentication. They
can use different models on that resource, or the same model when it supports both
operations. Their defaults stay independent: changing the chat default does not change
the image default.

Use a separate connection for an image-only resource, another region, different
credentials, or an API Management gateway with a different route. It still appears in
the same manager; you do not have to move images onto your chat resource.

Embeddings joined AI Connections in **0.261.106**. Transcription, speech, and other
services retain their separate configuration.

## Before you start

- Sign in with the SimpleChat **Admin** role to manage global connections and defaults.
  This image default is global; personal and group chat connections do not become
  global image choices.
- For Azure/Foundry, have an existing supported deployment and its actual deployment
  name, not just the underlying model family name. Direct OpenAI Custom connections
  instead use the provider's model name. SimpleChat does not provision either.
- Decide whether requests must go through API Management. Keep its published path,
  authentication convention, and supported operations; do not substitute the backend
  resource URL to make a failing gateway request work.
- Grant the identity used by SimpleChat the appropriate inference permissions.
  Deployment discovery also needs management/project read access. An inference API
  key alone cannot enumerate Azure resource deployments.
- If using Key Vault, ensure the configured application identity can read and save
  connection secrets. See [model endpoint identity setup]({{ '/guides/model-endpoint-identity-setup/' | relative_url }})
  for provider-specific access guidance.

A model appearing in discovery does not prove that its image operation is available.
Azure region, entitlement, deployment support, quota, and gateway operations still
matter. A GPT deployment that accepts images as input or calls generic tools is not
automatically an image generator.

## Configure a connection once

1. Open **Admin Settings → AI Models → AI Connections**. For an upgraded installation,
   review any imported image connection before adding another copy.
2. Give the connection a recognizable resource or purpose label, such as
   **Team Azure** or **Creative gateway**. Select the existing provider and configure
   the endpoint and authentication for that resource.
3. Discover existing deployments with managed identity or service-principal access,
   or enter deployment names manually when using inference-only credentials.
   Record the underlying model accurately so capability information is meaningful.
4. Review which operations each model supports, enable the intended models, and
   publish only the operations people should use. Finding a deployment does not
   publish it automatically.
5. Save the connection. Connections are saved individually; there is no need to
   duplicate the resource details in the image settings.

Treat **technical support**, **publication**, and **readiness** separately. A model may
support both chat and images but be published only for images. Conversely, publishing
an image operation cannot grant service access the resource does not have.

If you manually declare support for an internally named model, verify the provider's
operation contract first. Do not mark it image-capable just to make an empty picker
show a choice.

## Add a model persona

Implemented in version: **0.261.461** for tracked work in
[microsoft/simplechat#1929](https://github.com/microsoft/simplechat/issues/1929).

An eligible chat model can carry supplemental Markdown behavior without being
converted into an agent. In the model row, enable **Model persona**, enter up to
8,000 Unicode characters, preview the result, and choose whether ordinary users
can read the persona text. Users can always see when a persona is active. The
model row remains compact when disabled; enabling the persona reveals the
Markdown and visibility controls without clearing the draft.

In the chat model picker, a person icon marks models with active personas. Hover
or focus shows a short preview when the text is visible. Click or tap the icon
to read the full basic-Markdown persona without changing the selected model.
When the persona text is hidden, the picker still shows that a persona is
enabled but does not reveal its content.

The persona is added to direct text-generation requests and is never saved into
conversation history. It applies to chat, direct workflows, summaries, and other
tasks bound to that exact AI Connection model. Agents do not use model personas;
they continue to use agent instructions. Embedding-only and image-only models do
not offer persona controls, and direct embedding or image operations do not
receive persona text.

Keep persona guidance supplemental. Application safety, authorization, required
task formats, and grounding remain in force. Long personas increase token usage,
and SimpleChat summarizes earlier context before reporting that a request no
longer fits.

Disabling a persona is an immediate rollback and keeps its draft text. Clear the
text and save the disabled state to remove it. Model persona content is not a
secret store: a model can repeat instructions in a generated response.

### Direct OpenAI through Custom

Use the **Custom** connection type and the **OpenAI API** contract for
`https://api.openai.com/v1`. Enter the credentials and model names on that connection,
then publish the supported image operation and choose it as the global image default.
There is no separate image endpoint/key form to keep synchronized.

Known models obtain their image operation from the provider-qualified catalog. For
an unrecognized model, declare a compatible image API and generation support
explicitly; editing and masking require separate capabilities. A new GPT version
does not gain image support just because its name begins with `gpt-`.

An OpenAI-compatible gateway is not automatically the direct OpenAI service. Preserve
its configured path and provide compatible metadata where its backend cannot be
identified. Use the Azure OpenAI API contract for Azure endpoints rather than
mislabeling them as direct OpenAI.

### Microsoft MAI text models

Implemented in version: **0.261.410**, with the version update in
`application/single_app/config.py`.

Microsoft is the model publisher, not a new connection provider. Create one
**Azure AI Foundry** connection using the resource or project endpoint, then add
its OpenAI, Grok, and Microsoft MAI deployments:

```text
https://<resource>.services.ai.azure.com
https://<resource>.services.ai.azure.com/api/projects/<project>
```

For a native public Foundry endpoint, SimpleChat resolves the inference API for
each selected model. OpenAI and Grok retain the OpenAI-compatible v1 surface,
including the documented project prefix when a project endpoint is configured.
**MAI-Thinking-1** uses the resource's `/mai/v1/chat/completions` operation.
Anthropic models retain their messages API. You do not need separate connections
or vendor-specific URL suffixes for models sharing that resource.

The saved endpoint remains unchanged for deployment discovery. Native inference
does not send a dated `api-version` query. **Use Responses API** is a preference
for compatible OpenAI-style models; native MAI and Anthropic use their own supported
APIs automatically. A shared Responses preference does not force MAI onto Responses.

Discovery supplies underlying model names when available. If a deployment is missing
from discovery, add its exact deployment name manually. Automatic matching recognizes
known model names. For an opaque deployment alias, choose the actual built-in model
in **Catalog profile**: that explicit selection fills **Catalog model ID** and
the native underlying model name without changing the deployment name.
Custom profiles remain descriptive and do not
establish a native API contract. Existing capability and capacity overrides remain
authoritative.

Use managed identity when the resource disables API keys. With **Foundry scope**
blank, the inference audience follows the selected native model, including Cognitive
Services for MAI. An explicit audience override is still authoritative. Automatic
routing does not grant permissions or change resource authentication policy.

Publish **chat**, save the connection, and select the model for the intended
conversation. Manually configured native models do not require project discovery
coordinates. Saving does not replace chat, image, embedding, or planner defaults.

The verified profile is preview, text-only, and supports streaming, reasoning, and
function calling. Its shared context is **256,000 tokens**, and its generation
ceiling is **64,000 tokens**, including reasoning. **Response length** is a request
allowance within that ceiling, not a separate visible-answer allowance. No
independent input maximum is invented by subtracting output from context.
SimpleChat uses the model's default reasoning; it does not invent effort levels
or request the optional encrypted reasoning envelope. JSON-schema output, images,
and embeddings are not enabled for this text model.

For an approved APIM or other gateway, choose **Custom → OpenAI API**, not the
separate **OpenAI-compatible (embeddings only)** provider. Keep the gateway's
published base and use **Exact** URL handling when no version prefix should be
added. Enter the model identifier the gateway expects. Selecting the built-in
MAI model supplies canonical model metadata for compatible request parameters,
but never rewrites the Custom URL or request alias. Manually supplied or imported
descriptive profile links alone do not establish numeric identity or a wire contract.

Retain the gateway's own API key/header, bearer token, or OAuth2 configuration.
For example, an APIM subscription policy may require
`Ocp-Apim-Subscription-Key` with an empty prefix; a direct MAI resource using an
enabled resource key requires `api-key`. Custom connections do not acquire the
application's managed-identity token automatically. Backend identity forwarding,
gateway operations, TLS, and network policy remain the administrator's
responsibility.

See Microsoft's [MAI-Thinking-1 API documentation](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/use-foundry-models-mai-thinking)
and [model specifications](https://learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure#microsoft-models-sold-by-azure).
Automatic native routing is limited to trusted public Foundry
`*.services.ai.azure.com` authorities. Other endpoint hosts, including gateways,
keep their explicit routing. Discovery, catalog support, and successful local
compatibility tests do not prove live access, quota, regional availability, or
gateway readiness.

### Endpoint cloud and availability

The endpoint's provider/cloud determines capability information, not where SimpleChat
is hosted or which authority authenticates the application. A Government-hosted
installation can use a configured commercial endpoint when organizational policy
permits it. The catalog does not authorize cross-cloud data transfers.

The reviewed Government model table does not establish availability of GPT Image,
MAI Image, or FLUX. Such entries are marked unknown rather than given invented
availability or a blanket Government restriction. Published model capability,
service access, network policy, and live readiness remain separate requirements.

## Select task-specific defaults

### Chat

Implemented in version: **0.261.389**, with the version update in
`application/single_app/config.py`: resource-root legacy Azure inference needs
a dated API version. A v1 inference endpoint uses `/openai/v1/` without a dated
query; setting the version field to `v1` alone does not change a legacy route.
Foundry project discovery keeps its own version field.

For explicit Custom model routes in **0.261.436**, choose **Request API** on
each model in either editor. Select **Responses (/v1/responses)** or
**Responses (/openai/v1/responses)** to match the gateway; **Anthropic
Messages** is a separate choice. **Preview Route** resolves the URL without
saving, using credentials, or running inference. **Test Connection** uses the
saved model and credentials. Existing connection-wide settings are not
silently converted. Dated Azure Responses is not a supported choice.

On legacy connections that expose the switch, select **Use Responses API**
to opt in on a supported OpenAI/Azure model. Enter the resource or gateway
API base; pasting a full operation such as
`https://<resource>.openai.azure.com/openai/v1/responses` checks the switch and
saves the base without `/responses`. The API choice is stored separately and
can be changed without reconstructing the URL.

Select that connection's model in chat, a local agent, or a workflow runner.
Personal and group Endpoints use the same editor when their governance policies
allow changes. Configure reasoning effort on the agent itself when using one.
For APIM, publish the Responses operation on the gateway first; Custom OpenAI
connections preserve exact API bases and configurable authentication headers.
The switch does not rewrite YAMCS/database plugins, migrate stored connections,
or establish that a gateway supports Responses. See
[V2 model tools and evidence status](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/features/V2_MODEL_TOOLS_AND_EVIDENCE_STATUS.md)
for stateless continuation, streaming behavior, and limitations.

If you already use **Use AI Connections for chat**, choose an enabled, chat-compatible
model as its default under **Chat**.

If chat still uses the classic endpoint, keep that configuration unless you intend to
migrate chat. **Use AI Connections for chat is irreversible** through the admin interface.
It is not a prerequisite for shared image generation.

### Image generation

1. Under **Image Generation**, choose the default image model from the single picker
   grouped by connection. The choice identifies both the connection and model.
2. Enable **Image Generation** when you are ready to offer it to users. You can
   configure its default while the feature is off without enabling it or changing
   chat mode.
3. Generate a test image using that default before relying on it in production.

Known models select the operation automatically. Azure/Foundry image choices are
dedicated GPT Image, MAI Image, and supported FLUX deployments. Verified direct OpenAI
GPT models can invoke the hosted image tool through Custom connections.

Microsoft documents an Azure Responses tool backed by a separate image deployment,
but SimpleChat deliberately does not offer that Azure orchestration route. There is
no backing-image chooser or automatic fallback to another service.

Users continue to use the chat **Image** control. The normal chat-model choice does not
override this global image default, and this release adds no per-chat image-model picker.

### Disambiguate equal deployment names

Two resources can both have a deployment named `production`. Choose by the displayed
connection and model labels, not that name alone. SimpleChat saves connection/model
IDs, so **production on Team Azure** and **production on Creative gateway** remain
different choices even when their deployment names match.

An image-only model remains available for its image task without becoming a text
chat, agent, or workflow model.

### Text embeddings

Use the independent embedding default for document indexing, semantic retrieval,
fact memory, and the default Embedding Model action. It is global across personal,
group, and public workspaces; it does not require enabling chat connections.

As of **0.261.436**, publish the model with **Use for embeddings** in AI
Connections and edit its **Embedding routing** details there. A model without
an override uses its saved connection's embedding settings or provider defaults.
Use a model-specific override when only that model needs a different base, API
version, or gateway header. Credentials stay on the connection. In **Embeddings**,
see the effective request URL, test the saved default, or jump back to its model
to edit it. An upgrade does not automatically migrate existing routes or vectors.

For Foundry, keep the project endpoint for deployment discovery and configure an
explicit **embedding inference base URL** on its embedding model. A project URL containing
`/api/projects/` does not route embeddings. Current Azure-compatible inference uses
the resource API base ending in `/openai/v1/`.

For an approved self-hosted service or gateway, choose **Custom** with the OpenAI or
Azure OpenAI API type and API key/bearer authentication. Enter request model names
or deployment names according to that API type. Unknown embedding models need
explicit dimensions and input limits; declaring support is not proof of readiness.
The older `openai_compatible` embedding-only type remains available for existing
references and exact base paths. Both forms use the shared Custom network policy
and DNS-pinned transport; neither can bypass blocked loopback/metadata destinations.

Use the embedding-specific test to confirm that the saved model returns valid
vectors with the configured dimensions. This incurs an inference request but does
not change the default, index documents, or prove that a model switch is safe.

Changing models requires an explicit rebuild **even when vector dimensions are
unchanged**. A new model cannot be activated while existing document or fact-memory
vectors remain. Clearing the default does not clear this restriction or restore
legacy settings. See [Change embedding models safely](#change-embedding-models-safely)
before preparing a switch.

### Spoken replies and dictation

Two speech defaults live in **Admin Settings** > **Audio & Video** > **Voice**, next to the Speech
resource they can replace:

| Default | Models it lists |
| --- | --- |
| **Spoken replies model** | MAI voices on an **Azure Speech** connection; text-to-speech deployments such as `gpt-4o-mini-tts` on Azure OpenAI or Foundry connections. |
| **Dictation transcription model** | MAI-Transcribe 2.5 and 2 on an **Azure Speech** connection; transcription deployments such as `gpt-4o-transcribe`. |

To use MAI models, add a connection with the provider **Azure Speech (MAI voices and
transcription)**:

1. Enter the Speech or Foundry resource endpoint, for example
   `https://my-speech.cognitiveservices.azure.com`, and its region. Choose a resource in a region
   that offers the MAI models.
2. Choose **API key** or **Managed identity**. A managed identity needs the resource ID and the
   **Cognitive Services Speech User** role on the resource.
3. Select **Discover models**. The connection lists MAI-Voice 2.1 and MAI-Transcribe 2.5 and 2;
   keep the ones you want and save.

These models are used only for speech: they never appear in the chat, image or embedding
defaults. Azure Speech connections are added in the application-wide AI Connections list, not in
workspaces. MAI voices and MAI-Transcribe are in preview.

Leaving a default on **Azure Speech settings above** keeps the Speech resource. Live dictation
uses only that resource, so choosing a dictation transcription model switches voice input to
record and upload.

## Change embedding models safely

This release guards model changes but does not provide a bulk re-embedding or
zero-downtime cutover workflow. Preparing a switch is a separate maintenance task,
not an effect of saving a default.

1. Preserve source documents, metadata, fact text, and backups. Confirm that every
   document to be rebuilt has a recoverable source; historical uploads may not.
2. Upgrade and stop all app workers, ingestion, and fact-memory backfill. Plan for
   retrieval downtime while vector stores are empty.
3. Explicitly empty/recreate personal, group, and public search indexes with the
   intended dimensions. Preserve fact text while removing incompatible fact vectors.
   If `simplechat-case-conversations-index` exists, turn off searching case
   conversations and delete it. SimpleChat creates and fills it again when you turn that
   back on. Do the same for `simplechat-own-conversations-index` and **People can search
   their own conversations**.
4. With workers stopped and writer/fence leases expired, reset only
   `embedding_vectors_written` to `false` on the
   `data_management_search_write_gate_global` document in the Cosmos
   `data_management_jobs` container. Leave its other fields intact. If that gate
   has not been established, use index maintenance before scheduling the reset.
5. Restart workers and save the new default after schema and empty-store checks pass.
6. Deliberately reprocess/re-upload documents and backfill facts. Include every
   workspace scope and video-derived text in the rebuild.

Index deletion and vector removal are administrator-controlled external operations.
Field maintenance can add missing provenance fields, but cannot resize existing
vector fields. SimpleChat does not accept a populated external rebuild through an
unchecked "trust this data" override.

The write-intent ledger prevents a stale empty-store response from approving an
unsafe switch, so unsuccessful vector writes may also require a deliberate reset.
An interrupted activation can leave vector operations blocked; reload and
explicitly save the intended default again rather than deleting the gate.

Activation and index maintenance require Search schema permissions. Normal
indexing and retrieval do not: legacy data-plane-only access still works, and
shared profiles use retained schema metadata.

## What happens during an upgrade

Embedding configuration is imported independently of the image configuration
described below. The importer retains direct/APIM routes, the active deployment,
authentication and API version. It does not recreate indexes or regenerate vectors.
An embedding import failure retains the legacy operation and provides a separate
recovery notice; a completed image import does not suppress an embedding import.

Startup automatically imports existing direct and APIM image configuration into AI
Connections, or conservatively reuses a compatible connection. If both routes were
configured, both are retained and the previously active deployment stays the image
default. Authentication, API version, and gateway transport information are retained.

Newly imported image models initially publish only image generation. The import does
not enable images, enable connections for chat, or publish an extra chat model merely
because the imported deployment can also produce text.

The original legacy values are retained as backup. After a successful import or an
explicit shared-default save, they are no longer the active image configuration.
Clearing the shared default does **not** switch back to those values.

Import preserves configuration, not provider availability. For example,
[Azure retired DALL-E 3 on March 4, 2026](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/dall-e),
and existing deployments no longer work. If an imported default names a retired
deployment, choose an approved replacement; the migration does not silently change
the selected model.

### Recover a failed import

An import warning means the shared migration did not finish; existing legacy image
operation is retained. Review the safe error notice and server `[AI_CONNECTIONS]`
logs, then correct the connection, settings-write access, or Key Vault configuration
identified by the failure. Restart after correcting it to retry the import.

Do not delete a working legacy endpoint or secret while investigating. Concurrent
settings writes are retried only a bounded number of times to avoid overwriting another
administrator's edits. Avoid simultaneous connection edits during the retry.

If you deliberately configure and save a shared image default instead, that selection
becomes authoritative; subsequent clearing is not a legacy fallback.

## Change or retire a connection safely

- **Rotate a key:** edit the shared connection, supply the replacement, save, and test
  each task that uses it. Stored secret values are not shown; leaving the secret field
  empty preserves an existing value.
- **Stop publishing one operation:** keep the model's technical capability information
  accurate and change its publication instead. A dual-capable model can remain
  available for chat while no longer being offered for images.
- **Disable or delete a selected model/connection:** review the default-unavailable
  notice and choose a compatible replacement. SimpleChat does not silently select
  another connection or revive old image settings.
- **Intentionally stop image generation:** disable the image feature. Merely clearing
  its default leaves enabled image requests without a configured model.

## Verify the operation, not just connectivity

Discovery verifies the deployment-listing path, and a chat test verifies chat.
Neither establishes image generation. Use an image-specific test where available,
or follow [Generate images]({{ '/guides/generate-images/' | relative_url }}) with a
small request such as “Create a simple blue circle on a white background.”

Check that the conversation contains an actual image, not a text description. If the
request uses API Management, confirm the request went through the expected gateway.
Repeat the relevant operation after changing a deployment, credential, or route.
Generation tests can incur provider charges.

Check the intended edit operation too. Direct OpenAI Responses/Images and compatible
Azure GPT Image profiles can support masks. MAI and eligible FLUX profiles support
reference-image edits without promising a mask interface. Generation-only models
offer clearly labeled whole-image regeneration.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The image picker has no choices | Enable a connection and model, establish supported image capability for its provider, and publish image generation. Enabling chat connections is not the fix |
| A model supports images but is not selectable | Technical support alone is insufficient: the connection/model may be disabled or image generation may not be published |
| Chat changed but image output still uses the old model | The defaults are independent; change the image default explicitly |
| A default becomes unavailable | The selected record was deleted, disabled, or made incompatible/unpublished. Choose a valid replacement rather than relying on a fallback |
| Discovery fails but inference works | The identity lacks management/project read access, or inference-only key authentication is in use. Supply deployment names manually or correct discovery permissions |
| An Azure GPT model is excluded from images | Select a dedicated Azure/Foundry image model. The approved SimpleChat policy excludes Azure GPT orchestration even when an administrator declares image support |
| A direct OpenAI GPT model produces no image or the service rejects the tool | Confirm the Custom API contract, exact model capability, account access, and gateway operation. A successful text response is not image readiness |
| Images worked before an import warning | Preserve the legacy values, correct the reported configuration/permissions, and restart to retry |
| Images fail after clearing a successfully imported default | Clearing was authoritative. Choose a new shared default or disable image generation; legacy values will not be reactivated |
| An older settings integration reports `409` / `image_catalog_migrated` | The legacy image catalog is no longer authoritative. Use AI Connections or update the integration to `GET`/`PUT /api/v2/admin/capability-models/image_generation`; retrying the old catalog write will not update the default |

## Related

- [AI Models settings]({{ '/admin/ai-models/' | relative_url }})
- [Generate images]({{ '/guides/generate-images/' | relative_url }})
- [Use managed identity]({{ '/guides/use-managed-identity/' | relative_url }})
- [Model endpoint identity setup]({{ '/guides/model-endpoint-identity-setup/' | relative_url }})
- [Limit tokens per user with API Management]({{ '/guides/limit-tokens-per-user-with-apim/' | relative_url }})
