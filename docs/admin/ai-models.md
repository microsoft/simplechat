---
layout: page
title: "AI Models settings"
description: "Configure shared chat, image, and embedding connections, independent task defaults, APIM, and model request identity."
section: "Administration"
audience: admin
admin_tab: ai-models
version: "0.261.428"
---


# AI Models settings

## What this group controls

AI Models configures chat, embeddings, image generation, APIM, multi-endpoint routing, and model endpoint identity behavior. Chat, images, and embeddings share AI Connections with independent defaults. Embedding support was implemented in **0.261.106**.

## Why it matters

Model endpoints are production dependencies for every generated answer, embedding, and image. Keep provider model names, Azure deployment names, API contracts, and authentication aligned with the services operators support.

{% include media.html src="admin-settings/ai-models.png" alt="Screenshot of the AI Models group in Admin Settings." title="AI Models settings" %}

{% include media.html type="video" title="AI Models settings walkthrough" poster="video-posters/admin-ai-models.png" capture="Recording planned. Walk through each tab in the AI Models group and explain when to change each setting." %}

## Before you change anything

- Provision Azure OpenAI, APIM, and image resources before pointing SimpleChat to them.
- Choose authentication supported by the connection and grant required permissions: Azure discovery uses managed identity or a service principal; Custom API connections support API keys, bearer tokens, or OAuth2 client credentials.
- Identify the models used by background tasks before retiring a connection.

## Model Catalog {#model-catalog}

Since **0.261.126**, [Model Catalog]({{ '/admin/model-catalog/' | relative_url }})
describes model strengths and limitations separately from connections. Associate
an existing deployment with a **Catalog profile** without changing its request
name, credentials, publishing, or defaults. Administrators manage custom profiles,
favorites, and priorities in both classic and React V2. These preferences influence
V2 orchestration's explicit Auto mode, not ordinary manual chat selections.

## AI Connections {#model-endpoints}

### Shared connection manager {#multi-endpoint-configuration}

A connection records a resource's address, provider, authentication, and deployed models. Configure those details once, then select compatible models for chat, image generation, or embeddings without copying endpoint and key settings into each task. Different resources remain separate connections, including an image-only resource in another region.

**Use AI Connections for chat** controls chat only. With it off, chat uses the classic endpoint under Chat, but image generation and embeddings can still use AI Connections. Do not enable this irreversible chat switch merely to configure images or embeddings.

In React V2, each connection is stored on its own: adding, editing, or deleting one takes effect when you save that connection. In the classic admin editor, **Save Endpoint** stages the change in the form; save the main settings form to persist it. Task defaults retain connection/model IDs, so equally named deployments on different resources are not confused.

**Manage access**, the shield on each connection, lists the delegated item policies that narrow that connection and creates new ones without leaving the page. Global endpoint governance is always on: people must pass the Global Endpoints feature policy, then any one of the connection's policies if it has any. With no policy on a connection, everyone who passes the feature policy can use it. See [Governance settings]({{ '/admin/governance/' | relative_url }}#governance-item-policies-section) for how policies combine.

For a task-oriented walkthrough, see [Configure AI connections]({{ '/guides/configure-ai-connections/' | relative_url }}).

### Responses API selection

Implemented in version: **0.261.389**, recorded in
`application/single_app/config.py`.

The React V2 connection editor's **Use Responses API** switch selects Responses
for supported Azure OpenAI and Custom **OpenAI API** text connections. Models
selected from that connection use that preference in chat, local agents,
orchestration, and workflow runners when their native contract supports it.
No second switch is needed on each consumer.

Enter the resource or gateway API base, then select the switch. Pasting a full
`/responses` URL selects it automatically and removes the operation from the saved
endpoint. The base URL and `connection.use_responses_api` choice are stored
separately, so the switch can be cleared without editing the URL again. Existing
operation URLs remain compatible.

Responses inference uses v1 without a dated API query. The previous dated version
is retained for switching back; the editor hides that field while Responses is
selected. A Foundry project URL is for project discovery, not this inference
operation. Anthropic, Gemini and Custom dated Azure API contracts do not acquire
Responses support from the switch.

Since **0.261.410**, one native **Azure AI Foundry** resource/project connection
can serve OpenAI, Grok, and Microsoft **MAI-Thinking-1** models. Inference routes
and default audiences are selected per model; the saved project endpoint stays
available for discovery. MAI uses its native Chat Completions API even when the
connection prefers Responses for OpenAI-style models.

Automatic model-name matching remains available. Selecting a built-in model in
**Catalog profile** also fills its canonical **Catalog model ID**, which supports
opaque deployment or gateway aliases without renaming them. Custom descriptive
profiles do not declare a native contract. For gateways, **Custom → OpenAI API**
retains the configured URL and authentication. See
[Microsoft MAI configuration]({{ '/guides/configure-ai-connections/' | relative_url }}#microsoft-mai-text-models)
for mixed-model connections, manual deployment binding, and gateway aliases.
The application version is tracked in `application/single_app/config.py`.

For APIM or another OpenAI-compatible gateway, expose the Responses operation on
the gateway and retain its published prefix. With a Custom connection, **Exact**
URL handling preserves an arbitrary API base, and **Gateway API key header**
can supply `Ocp-Apim-Subscription-Key` or the header required by its policy.
SimpleChat does not create gateway operations or bypass their authentication.
Legacy APIM execution preserves its existing `api-key` convention.

### Authentication and model discovery

The authentication method determines whether SimpleChat can enumerate a resource's deployments for you:

- **Managed identity** and **service principal**, with the required read permissions, can list existing deployments through Azure Resource Manager or the Foundry project API. For an Azure OpenAI resource this needs the subscription id and resource group, because that is how the deployment list is addressed.
- **API key** authenticates to inference only. Discovery is unavailable, so deployment names have to be entered by hand.

Discovered models arrive switched off. Finding a deployment is not the same as publishing it, so each one has to be enabled and made available for the intended task before it can be selected. Discovery includes supported image and embedding models as well as chat models; it does not perform paid inference or prove that an operation works.

Secrets are never returned to the browser. When a key or client secret is already stored, its field shows that it exists and stays empty; leaving it empty keeps the stored value, and typing a new one replaces it. Deleting a connection removes the secrets it owned.

### Custom API connections

Use **Custom** for direct OpenAI, an approved OpenAI-compatible gateway, Custom Azure
OpenAI, Anthropic messages, or Gemini's compatible API. Select the API contract and
enter model names manually; the Azure OpenAI contract instead uses deployment names.
The React V2 **Test connection** action validates Custom configuration rather than
listing Azure deployments. **Test chat** exercises chat only, not image generation
or embeddings. Image and embedding tests use saved bindings and may incur charges.

Custom authentication supports API keys with optional header/prefix overrides, bearer
tokens, and OAuth2 client credentials. Token requests use the same outbound network
policy as model requests. Stored bearer tokens and client secrets remain hidden on
read, and blank fields preserve them.

Automatic URL handling follows the API contract without dropping gateway prefixes.
Exact mode uses the supplied API base without adding a version/deployment prefix; an
Anthropic exact URL names the complete messages operation. mTLS certificates and keys
are deployment-mounted paths, not PEM contents pasted into settings.

Configure the **Custom endpoint network policy** only when an approved private
destination or trust bundle requires it. HTTPS verification and the hard blocks on
loopback, link-local, and platform metadata addresses remain in effect.

For an embedding-only gateway, choose **OpenAI-compatible (embeddings only)**.
This is distinct from the general Custom API contracts above: it uses API key
authentication, manual embedding model identifiers, and the explicit embedding API
base. It does not publish chat or image models.

### Identity header

Model requests reach a gateway under SimpleChat's own credentials, so a gateway cannot tell one user's traffic from another's. The identity header adds a header naming the signed-in user, which lets a gateway attribute usage or apply per-user quotas. The value is HMAC-hashed before it leaves SimpleChat, and a request with no identity omits the header rather than sending a blank one.

Individual connections can override the global choice, which is useful when only some of them sit behind a gateway that expects the header.

For the SimpleChat settings, an example APIM policy, and how to test them together, see [Limit tokens per user with API Management]({{ '/guides/limit-tokens-per-user-with-apim/' | relative_url }}).

### Image input versus image generation

Each model within a connection also records whether it can accept image input. This is what
[Multi-Modal Vision Analysis]({{ '/admin/knowledge/#multimodal-vision-section' | relative_url }}) requires alongside text output, and
getting it wrong is only discovered when a document fails to process.

The checkbox arrives pre-filled. The application ships capability data for known models and
uses it to answer the question before you are asked, and the field says where its answer
came from:

- **Set here** — recorded on this model. This wins over the catalog.
- **From the built-in model capability data** — matched against the shipped catalog, by
  model id or a declared alias, including supported deployment suffixes such as a region.
  Numeric version changes require an explicit catalog match.
- **Inferred from the model name** — neither of the above matched, so the name was used as
  a guess. This is the case worth reviewing: a self-hosted or internally named model may
  well read images without its name saying so.

Correcting the checkbox records your answer on the model, and it is then used in preference
to the catalog from that point on.

Accepting image input is not the same as generating images. Chat output and image
generation have separate capability information, and a model can be technically
capable of both while being published for only one task. Known image-only models
are not offered as text-chat models.

Image-tool support uses exact catalog IDs, declared aliases, or valid dated
snapshots. An arbitrary `gpt-4o-*` variant does not gain image generation merely
by sharing a prefix. The vision/name fallback described above remains separate.

Technical support does not prove current service readiness. An enabled model can
still fail because of provider permissions, quota, gateway operations, or missing
image-tool access. Do not declare image support simply because the model can accept
pictures or call generic tools.

### Provider-qualified image capabilities

The JSON catalog distinguishes a model's publisher from the service hosting it.
OpenAI model documentation does not automatically establish Azure OpenAI or Foundry
image support. Connection/model descriptions identify the effective provider, cloud,
image operation, editing support, and availability evidence.

SimpleChat offers dedicated image models on Azure/Foundry. Supported GPT image-tool
orchestration is available through direct OpenAI **Custom** connections. An explicit
capability declaration cannot make an Azure GPT chat model bypass that policy.

For an unrecognized Custom model, `supportsImageGeneration` and a compatible
`image_generation_api` describe generation. `supportsImageEditing` and
`supportsImageMasking` are separate declarations; generation alone establishes
neither. Known provider/adapter restrictions remain authoritative.

The application hosting cloud is not a feature gate. Government-hosted SimpleChat
can use an approved commercial model endpoint without changing that endpoint's
residency label. Unknown Government image availability is reported as unknown, not
as a fabricated available deployment or a blanket ban.

### Connection settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Use AI Connections for chat | Migrates chat from the classic endpoint to shared connections. Switching this on cannot be undone; it carries over the classic chat configuration when needed without replacing image or embedding connections. | Off | `enable_multi_model_endpoints`; chat-only capability toggle, not required for images or embeddings |
| AI Connections | Shared resource/authentication/model records. Chat, image, and embedding defaults reference these records. | Empty before configuration/import | `model_endpoints`; React V2 saves each connection through its own API; classic edits are staged in the settings form |
| Model availability | Limits a model to the supported tasks administrators intend to publish. Changing availability does not change the model's technical capabilities. | No task-specific restriction when absent | Model `enabled_capabilities`; `chat`, `image_generation`, and `embeddings` are the implemented operations |
| Allow private Custom endpoint hosts | Permits approved private-network Custom destinations without permitting loopback, link-local, or platform metadata addresses. | Off | `allow_private_custom_model_endpoints`; global Custom network policy |
| Allow plaintext HTTP | Allows a Custom HTTP connection only when private-host permission is also enabled. Traffic, including credentials and prompts, is then unencrypted. | Off | `allow_insecure_custom_model_endpoints`; prefer HTTPS with a private CA |
| Custom CA bundle path | Replaces the default public trust roots with an approved deployment-mounted CA bundle for Custom model and OAuth2 requests. | Empty | `custom_model_endpoint_ca_bundle_path`; does not disable certificate verification |
| Send an identity header with model requests | Adds a header identifying the signed-in user to every model request. | Off | `model_endpoint_identity_header_enabled` |
| Header name | Rejected if it collides with a header the model call already sets, such as `authorization`. | x-simplechat-identity-key | `model_endpoint_identity_header_name` |
| Identity sent in the header | The value is always hashed. Object id is stable across a rename. The UPN choices omit the header on background calls that supply only a user ID. Tenant variants qualify the value for a multi-tenant gateway. | Object id and tenant id | `model_endpoint_identity_header_value_type` |

### Per-model routing and live tests

Live-test wiring introduced in **0.261.044**, with workflow and adapter handoff
repairs in **0.261.045** and capability, cancellation, and activation support in
**0.261.046**, tracked in
`application/single_app/config.py`.

New endpoints use per-model routing so one gateway can host different API
contracts and paths. **Preview Route** shows the server-computed POST URL without
contacting the provider. **Test Connection** sends a live request using the saved
endpoint and model route after existing feature, scope, and governance checks;
unsaved route changes must be saved first. The test prompt can incur provider
usage charges. New endpoints start disabled. After saving and testing a
nonproduction endpoint, use **Enable** to make its enabled models available;
**Disable** removes that endpoint from normal model selection. Global changes
must also be persisted with the main settings save. Existing legacy endpoints
are not migrated. Live beta acceptance remains separate from local validation.

In **0.261.053**, the chat page's initial model list and global, personal, and
group model catalogs explicitly support per-model routing. This fixes a chat-page
HTTP 500 when an enabled schema-v2 endpoint is present. Legacy endpoints retain
their existing identifiers, and disabled endpoints remain excluded. On older
builds, temporarily disable the affected endpoint and save settings to restore
chat access while retaining other enabled endpoints.

| Control | Purpose |
| --- | --- |
| Model Library | Associates the row with a published catalogue ID. A new Custom row can take a visible protocol suggestion; an existing explicit choice is preserved. This does not grant gateway capabilities. |
| API Type | Selects the model's API using a request-path template, such as `/openai/deployments/{deploymentid}/chat/completions?api-version={api-version}`. The template describes the protocol default; Preview Route shows the composed URL. Stored API type identifiers do not change. |
| URL Handling | Auto applies that API's route convention. Exact API base preserves the composed base and appends only the operation, not an arbitrary full request URL. |
| API Path | Inserts a relative path immediately after the origin and before the endpoint's existing path. Available on non-Custom rows too. It accepts the documented APIM `<api-id>;rev=<positive integer>` selector for an explicit API revision. |
| API Version / Anthropic Version | Supplies the selected Custom API's applicable protocol version, separately from the published model version. |
| Preview Route | Displays the server-computed POST URL without resolving credentials or contacting the provider. |
| Certificate trust | Keeps existing application trust, selects public roots, or uses an admin-managed shared CA bundle without disabling hostname verification. |
| Custom profile | Selects Generic Custom or the documented text-only GenAI.mil contract; a profile is separate from its wire API type. |
| Custom authentication header | Overrides the API-key header for every model on a Generic Custom endpoint. For APIM, use `Ocp-Apim-Subscription-Key`, not a model-specific setting. Blank uses each model API's default. |
| API key prefix | Adds a required value prefix before the key, such as `Token`. With a custom header, blank sends the raw key. Leave both overrides blank to restore model API defaults. |

For example, an endpoint `https://gateway.example/shared/v1`, an API Path of
`team-a`, and Messages in Auto mode preview as
`https://gateway.example/team-a/shared/v1/messages`. Paths must not contain an
origin, query, fragment, or traversal segments. Preview is structural validation,
not proof of authentication, availability, or network policy approval.

### APIM revision path selectors

Fixed/Implemented in version: **0.261.056**, tracked in
`application/single_app/config.py`.

Use APIM's documented revision selector in **API Path** when testing a
non-current API revision without promoting it. For example,
`shared-foundry;rev=2` with Chat Completions (Azure/Foundry) in Auto mode
resolves to
`/shared-foundry;rev=2/openai/v1/chat/completions`.

The selector must be one path segment in the form
`<api-id>;rev=<positive integer>`. SimpleChat preserves the literal `;rev=`
syntax required by APIM. Arbitrary semicolon parameters, encoded substitutes,
revision zero, malformed selectors, and multiple revision selectors remain
invalid.

Persist multi-endpoint and applicable personal/group enablement before previewing
or testing.
Configure two rows, compare their previews against the gateway contract, then
save/reopen to verify independent routing. Invalid or duplicate routes block the
save; changing the form while validation runs requires saving again. Global
**Save Endpoint** updates the form until the main settings save. Personal/group
editors use their existing scoped save APIs and role restrictions. The server
rejects live tests if the submitted route differs from the saved route. Use a
nonproduction endpoint for testing; schema-v1 records keep
their compatibility behavior. See the [identity and scope requirements]({{ '/guides/model-endpoint-identity-setup/' | relative_url }}).

### Endpoint API-key header overrides

Fixed/Implemented in version: **0.261.054**, tracked in
`application/single_app/config.py` and issue #1518.

Use the endpoint's **Custom authentication header** when an API gateway reads
its subscription key from a different header than the model provider. A gateway
hosting both Messages and Chat Completions can use
`Ocp-Apim-Subscription-Key` with a blank **API key prefix** for both models.
Enter the secret only in **API Key**; leaving that secret blank while editing
preserves the stored key.

These controls are shared by admin, personal, and group endpoint editors.
Clearing both overrides restores the selected model API's defaults. Invalid
header names, reserved transport/cookie headers, and invalid prefixes keep the
editor open and focus the invalid field. GenAI.mil keeps its fixed
`Authorization` header and `Bearer` prefix, so its override controls are hidden.
OAuth2 and static bearer-token editor support remain deferred.

### Verified model capacity

Capacity overrides implemented in version: **0.261.035** (application version in
`application/single_app/config.py`).

Use the collapsed **Default model limits** for verified defaults shared by models
on an endpoint. Use the initially expanded **Model limits** in an individual row when a
deployment has different limits or an arbitrary deployment name needs an exact
catalog identity. These controls are also available in authorized personal and
group workspace endpoint editors.

| Field | Meaning | Scope |
| --- | --- | --- |
| Context Window (tokens) | Shared total that input and generation consume together. | Endpoint and model; `contextWindow` |
| Input Token Limit (tokens) | Independently documented maximum input, not a synonym for context window. | Endpoint and model; `inputTokenLimit` |
| Output Token Limit (tokens) | Hard provider generation ceiling, not the amount requested on each call. | Endpoint and model; `outputTokenLimit` |
| Catalog Model ID | Actual published model ID behind an arbitrary deployment alias; a display name is not authoritative. | Model; `catalogModelId` |
| Model Version | Exact deployed model version or snapshot, separate from the endpoint's API version. | Model; `modelVersion` |
| Token Limit Provider | Hosting profile for the verified limits: Auto / inherit, Azure, OpenAI, Anthropic, Google, Vertex AI, xAI, Publisher, or Custom. This does not reroute requests. | Endpoint and model; `tokenLimitProvider` |
| Output Token Accounting | Whether the allowance covers total generation including reasoning, visible output only, or an unknown accounting contract. Inherit uses the next applicable source. | Endpoint and model; `outputTokenAccounting` |
| Response Length | Per-request generation allowance for standard chat, kept separate from model capacity. | Model; `responseLength` |

Each capacity inherits independently: **model override -> endpoint override ->
exact catalog model**. Leave a field blank to inherit; clearing an existing
override saves `null`. A missing or unknown maximum does not mean unlimited
capacity. Only enter positive whole numbers up to `9007199254740991`; fractions,
scientific notation, negative values, and zero are rejected.

In **0.261.052**, schema-v2 rows have one optional Model Library selector rather
than two editable catalog identities. Library suggestions never fill an Azure
deployment alias or replace an entered request identifier. **Preview Route**
also displays effective capacities and their model/endpoint/catalog sources,
using the runtime resolver. Unknown limits remain explicitly unverified.

### Shared certificates and GenAI.mil

Under **Advanced network and certificate trust**, administrators can expand
**Manage shared CA bundles** to upload certificate-only PEM bundles, inspect
fingerprints/expiry/history/references, replace certificates under a stable ID,
and delete unused bundles with server-side reference checks. The private Blob
container and Cosmos metadata are shared across workers; Enhanced Citations
need not be enabled. Legacy filesystem paths continue to work. See
[shared CA bundle operations](https://github.com/microsoft/simplechat/blob/Development/docs/explanation/features/CUSTOM_ENDPOINT_CA_BUNDLES.md).

For GenAI.mil, choose **Custom profile -> GenAI.mil**, enter the scoped key, and
use **Fetch Models** or manual model entry. Only documented text Chat
Completions fields are sent. Tools, vision, structured output, Messages, and
Responses remain unsupported. Stored keys are not silently reused after an API
origin change. Local implementation does not establish live acceptance or data
authorization. See the
[GenAI.mil profile contract](https://github.com/microsoft/simplechat/blob/Development/docs/explanation/features/GENAI_MIL_MODEL_PROFILE.md).

Server-side validation also rejects invalid overrides before saving the submitted
endpoint configuration or credentials. Personal/group saves return HTTP 400 with
`error_code: model_context_invalid` and a safe field message. The admin settings
form returns to the settings page with the same message instead of saving the bad value.

Independent input and output maxima need not fit simultaneously inside the
context window. The actual request must still fit its shared context and any
independent ceilings. Verify deployment/provider/version specifications before
overriding limits, especially for custom gateways, on-premises deployments, or a
different hosting cloud. Select **Total generation** only when the provider/API
actually includes reasoning and other generated tokens in its allowance.

Chat also makes short background calls beside the answer: it checks whether earlier turns
already answer a follow-up, rewrites a follow-up into a search query, and summarizes older
history. These calls don't use the default reasoning effort. On a reasoning model (as the
capability catalog or the model's own capability settings say, not its deployment name), they
run at the lowest effort the model accepts, with room for reasoning in the completion budget.

Embedding dimensions and per-text embedding input limits are separate
`embedding_config` fields, not chat response allowances. Capacity overrides do not
resize embedding vectors or establish vector-space compatibility.

In classic Admin Settings, **Save Endpoint** updates the form; save the main settings
form to persist it. Workspace editors persist through their existing scoped
save routes. See [declaring verified model capacity]({{ '/guides/model-endpoint-identity-setup/#declare-verified-model-capacity' | relative_url }})
for the workflow and validation checks.

### Chat {#gpt-config}

For the shared connection workflow, see
[Configure AI connections]({{ '/guides/configure-ai-connections/' | relative_url }}).

SimpleChat has two ways to reach a chat model and only one of them is in force at a time. When **Use AI Connections for chat** is on, chat draws from the connections above. When it is off, chat runs on a single classic endpoint — one Azure OpenAI resource, or API Management in front of one — whose address, credentials, API version and deployment are configured on the server-rendered admin page rather than here.

That distinction is worth stating because the two are easy to confuse: connections can be configured and serving images while chat still uses the classic route. This section names the chat route that is actually live, and links to the classic page when that route is the classic one.

Turning connections on is not reversible from the admin interface. The setting is stored as "already on or newly on", so an attempt to switch back is refused rather than silently discarded. When the registry has no chat-eligible configuration, the switch carries the classic chat endpoint into it without replacing imported image connections. Treat it as a chat migration.

### Default model

The default model is the one chat uses when nothing else has chosen — a conversation started before the user has picked anything, or work that begins outside the chat window. It is stored as a reference to a connection and one of that connection's models, not as a copy of the model, so it outlives what it names: deleting a connection, disabling one, or switching off a single model all leave it pointing at nothing.

Rather than let that reference decay into a silent fallback to some other model, SimpleChat clears it whenever the thing it names stops being available, and says so. Only chat-compatible models published on an enabled connection can be chosen. An image-only model cannot become the chat default merely because it is enabled.

The default applies to connections only. With chat on the classic single endpoint there is nothing for it to select from, and a choice made in that state is refused rather than stored.

### Chat settings

The classic single endpoint is configured on the server-rendered admin page. Its values are listed here because they are what chat uses while **Use AI Connections for chat** is off, and because API Management applies to GPT requests that use the classic endpoint whichever mode chat is in.

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Enable multi-endpoint model management | Provides the endpoint or route SimpleChat uses for this service. | On for new instances; existing settings remain unchanged | `enable_multi_model_endpoints`; capability toggle |
| Search Agents | Defines behavior for the related admin workflow; verify the affected feature after saving. | N/A (runtime control) | Runtime UI control |
| Filter | Defines behavior for the related admin workflow; verify the affected feature after saving. | N/A (runtime control) | Runtime UI control |
| Enable header | Provides the endpoint or route SimpleChat uses for this service. | Off | `model_endpoint_identity_header_enabled` |
| Header Name | Provides the endpoint or route SimpleChat uses for this service. | Not specified in defaults | `model_endpoint_identity_header_name` |
| Identity Value | The selected identity is HMAC-hashed before leaving SimpleChat. Missing identity values omit the header. | Not specified in defaults | `model_endpoint_identity_header_value_type` |
| Default model for fallbacks | Used for tasks such as conversation summarization, fallback, and other operations when an agent is selected. | Not specified in defaults | Runtime UI control |
| Default model | The model chat uses when nothing else has chosen one. Cleared automatically if the connection or model it names is deleted or disabled. | Not specified in defaults | `default_model_selection`; connections mode only |
| Apply to new chats | Starts new non-agent conversations with the admin default model instead of each user's last selected chat model. | Off | `enable_default_model_for_new_conversations`; capability toggle |
| Default reasoning effort | Sets the reasoning effort sent with new non-agent conversations when the admin default is enabled. | Model default | `default_reasoning_effort` |
| Send requests through API Management | Routes GPT requests that use the classic endpoint through API Management rather than straight to the Azure OpenAI resource, so a deployment can apply its own governance and monitoring to them. Set on the classic page only — a connection carries its own API Management configuration, so this tab does not offer it. | Off | `enable_gpt_apim`; needs the three APIM values below |
| Azure OpenAI Endpoint | Provides the endpoint or route SimpleChat uses for this service. | Empty | `azure_openai_gpt_endpoint` |
| Authentication Type | Chooses whether SimpleChat authenticates to this service with a key, managed identity, or another supported method. | key | `azure_openai_gpt_authentication_type` |
| Subscription ID | Addresses the resource when listing its deployments. | Empty | `azure_openai_gpt_subscription_id` |
| Resource Group | Addresses the resource when listing its deployments. | Empty | `azure_openai_gpt_resource_group` |
| Azure OpenAI GPT Key | Provides the secret credential used when the selected authentication mode requires one. | Empty | `azure_openai_gpt_key` |
| Azure OpenAI API Version | Pins the service API version SimpleChat sends with requests for this feature. | 2024-05-01-preview | `azure_openai_gpt_api_version` |
| Azure APIM Endpoint | Provides the endpoint or route SimpleChat uses for this service. | Empty | `azure_apim_gpt_endpoint` |
| Azure APIM API Version | Pins the service API version SimpleChat sends with requests for this feature. | Empty | `azure_apim_gpt_api_version` |
| Azure APIM Deployment | Each model defined here will be available in the Chat UI as an option for the User. You can include multiple models seperated by a comma (example: gpt-4o, o-1, o-3). | Empty | `azure_apim_gpt_deployment` |
| Azure APIM Subscription Key | Provides the secret credential used when the selected authentication mode requires one. | Empty | `azure_apim_gpt_subscription_key` |

## Embeddings {#embeddings}

### Embeddings {#embeddings-config}

Embeddings turn text into vectors so a document can be found by meaning rather than by exact words. Every workspace document is embedded when it is indexed, and every question is embedded when it is asked, which makes this route a dependency of search itself rather than of chat: with it misconfigured, indexing fails and citations stop being found, while chat continues to answer from whatever it is given.

Choose the embedding default from **AI Connections**. One global selection serves
personal, group, and public document retrieval, fact memory, and the default
Embedding Model action. Chat and image defaults do not change it.

Azure OpenAI versioned/APIM routes are preserved on import. Current Foundry
connections require an explicit compatible inference endpoint; the project URL
alone cannot serve embeddings. **OpenAI-compatible (embeddings only)** connections
use the API-key credential field with the configured embedding authentication
header and manual model entry, not Azure deployment discovery.
Vendor-native and deprecated Azure Model Inference routes are not supported.

Known models supply catalog-backed limits. Unknown custom models require declared
dimensions and a maximum input budget. The runtime validates returned dimensions
and uses conservative input-size bounds rather than downloading a tokenizer.
In the model's **Capability metadata**, declare **Text embedding support** and,
when needed, set **Embedding dimensions**, **Embedding input token limit**, and
**Embedding model revision**. Blank overrides inherit catalog policy only when
the model has a matching catalog entry; they are not guessed defaults for unknown
models. Enter positive whole numbers, not fractions or scientific notation.
Keep the endpoint's **Embedding inference** operation settings separate from its
chat/image route and authentication controls. Editing embedding settings preserves
the other operation profiles.

The embedding default saves independently of the classic settings form and uses
only saved, enabled, published embedding models. Save connection edits first,
then refresh choices before changing the default. A successful embedding test
reports vector dimensions without storing vectors or changing the default; it
does not bypass the compatibility checks below.

See [Configure AI connections]({{ '/guides/configure-ai-connections/' | relative_url }})
for the workflow and [Change embedding models safely]({{ '/guides/configure-ai-connections/' | relative_url }}#change-embedding-models-safely)
for detailed compatibility requirements.

#### Direct or through API Management

Legacy direct/APIM settings below remain recovery data during a failed import.
After import, edit the shared connection's operation settings instead. The importer
retains both configured routes and selects the previously active one; it does not
copy credentials from one route to another or bypass a gateway.

#### Authentication and deployment discovery

Managed identity avoids storing a credential at all, and it is also what allows SimpleChat to list the resource's deployments for you. That listing goes through Azure Resource Manager, which is why it needs the subscription id and resource group as well as the endpoint: inference is addressed by URL, but a deployment list is addressed by resource. A key authenticates to inference only.

**Fetch deployments** reads the *saved* endpoint, subscription id and resource group, not what is currently on screen, so save changes to those before fetching. The list it returns is a cache of that answer: it can name a deployment that has since been removed, and a deployment the resource no longer reports is dropped from the selection rather than left to fail on the next embedding call.

The stored key is never shown. Its field stays empty whatever is stored, and leaving it empty keeps the stored key rather than clearing it, so saving an API version cannot wipe a working credential. Typing a value replaces it, and **Remove stored value** clears it.

#### Changing the embedding model

An embedding is comparable only with vectors from the same vector space. A model
change is blocked while document indexes or fact-memory vectors remain, including
when the new model uses the same dimensions. Empty/recreate indexes with matching
dimensions and explicitly clear incompatible fact vectors as part of a controlled
external rebuild. SimpleChat does not perform that rebuild on save. Clearing a
default or changing a connection's model metadata cannot bypass the restriction.
The external procedure also resets the conservative write-intent ledger; an
apparently empty, eventually consistent store read is not sufficient on its own.
Follow [Change embedding models safely]({{ '/guides/configure-ai-connections/' | relative_url }}#change-embedding-models-safely).

Existing indexes default to 1,536 dimensions. App-managed index creation uses the
selected profile; field maintenance detects incompatible existing dimensions but
cannot resize them. Additive maintenance also supplies the embedding provenance
field for new shared configurations.

#### Settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Default embedding model | Selects the global connection/model used to generate document, query, and fact-memory vectors. | Imported active legacy selection, or unset | `embedding_model_selection`; shared capability API; incompatible switches require a rebuild |
| Use APIM instead of direct to Azure OpenAI endpoint | Sends embedding requests through API Management rather than straight to the Azure OpenAI resource. Only the selected route is used. | Off | `enable_embedding_apim`; capability toggle |
| Azure OpenAI Embedding Endpoint | The Azure OpenAI resource that produces vectors. Independent of the chat endpoint. | Empty | `azure_openai_embedding_endpoint` |
| Authentication Type | Managed identity stores no credential and enables deployment discovery; a key authenticates to inference only. | key | `azure_openai_embedding_authentication_type` |
| Subscription ID | Addresses the resource when listing its deployments. Inference does not need it. | Empty | `azure_openai_embedding_subscription_id` |
| Resource Group | The other half of the address the deployment list is fetched from. | Empty | `azure_openai_embedding_resource_group` |
| Azure OpenAI Embedding Key | Used only with key authentication. Leaving it blank keeps the stored key. | Empty | `azure_openai_embedding_key` |
| Embedding model | The single deployment every stored embedding comes from. Changing it does not re-embed existing documents. | None selected | `embedding_model`; written through its own API |
| Azure OpenAI Embedding API Version | Pin only when a deployment needs a version other than the default; an unsupported value fails every embedding call. | 2024-05-01-preview | `azure_openai_embedding_api_version` |
| Azure APIM Endpoint | The API Management address that fronts the embedding deployment. | Empty | `azure_apim_embedding_endpoint` |
| Azure APIM API Version | Whatever version the API Management operation publishes; there is no default, because a gateway can publish any. | Empty | `azure_apim_embedding_api_version` |
| Azure APIM Deployment | The deployment name to send embedding requests to. Discovery does not reach through a gateway, so this is typed. | Empty | `azure_apim_embedding_deployment` |
| Azure APIM Subscription Key | Leaving it blank keeps the stored key. | Empty | `azure_apim_embedding_subscription_key` |

## Image Generation {#image-generation}

### Image Generation {#image-config}

Image generation gives chat a tool that produces pictures from a prompt. It is off by
default and has its own global default model, selected from AI Connections. That model
can share a resource with chat or use a separate image-only connection.

The image feature does not depend on **Use AI Connections for chat**. Its default can be
configured while images are disabled, and saving a default does not turn either feature
on. Embedding, speech, and other service settings are unchanged.

### Choose the image default

Choose one image-compatible model from the picker grouped by connection. Its saved
reference identifies the connection and model, not just a deployment name. Two resources
can each have a deployment called `production`; their connection labels distinguish
the choices and their IDs keep requests on the intended resource.

The connection and model must be enabled, technically support the image operation
through their provider, and publish image generation. Changing the chat default does
not change this selection. Users keep the existing chat **Image** control; no second
per-chat image-model picker is introduced.

Deleting or disabling the selected connection/model, or withdrawing its image
availability, invalidates the default with a notice. Choose a compatible replacement;
SimpleChat does not silently substitute another model.

### Which API produces the image

| Model and service | Operation used |
| --- | --- |
| Dedicated GPT Image on Azure OpenAI/Foundry OpenAI | Azure Images generation and supported multipart edits |
| Dedicated GPT Image through direct OpenAI Custom | OpenAI Images generation/edits |
| Verified GPT image-tool model through direct OpenAI Custom | OpenAI Responses with `image_generation`, including supported source/mask edits |
| Foundry MAI Image | MAI generation and multipart reference edits |
| Foundry FLUX.2 and FLUX-1.1-pro | Their documented native Foundry provider operations |
| Foundry FLUX.1-Kontext-pro | The documented v1 Images-compatible generation/multipart-edit interface |

Capability and connection metadata choose the known model's API. There is no second
backing-image chooser. Microsoft does document Azure Responses generation backed by
a separate GPT Image deployment; excluding that route is the deliberate SimpleChat
standalone-only policy, not a claim that the Azure tool never exists.

MAI and eligible FLUX models can edit a reference image without an uploaded mask.
Generation-only profiles instead offer regeneration. The editor never silently
discards an unsupported mask to obtain a successful whole-image replacement.

Rendering options are model-specific. MAI generation requires each dimension to be
at least 768 pixels and total area at most 1,048,576 pixels; GPT landscape/portrait
presets are not interchangeable with MAI presets. Native MAI/FLUX reference edits
do not expose a dimension override here; use regeneration to change dimensions.
MAI preview status is shown, and optional Bing web grounding is not enabled.

New shared Images connections without an image-specific API version use
`2025-04-01-preview` for generations and edits. Explicit image operation versions,
including older imported versions, are preserved, except the previous default
`2024-12-01-preview`, which predates gpt-image support: since **0.261.210** a direct
(non-APIM) image profile or legacy image setting still holding that exact value is
upgraded to `2025-04-01-preview` when settings load. Unmigrated legacy direct Images
settings with no version configured also use `2025-04-01-preview`. An unmigrated legacy
APIM route with no version keeps sending `2024-12-01-preview`, because the gateway decides
which versions it accepts.

These versions do not come from the chat connection's API version or legacy root
settings after shared selection. Direct OpenAI uses `/v1` without an Azure
`api-version` query. MAI uses its `/mai/v1` contract, and Foundry FLUX uses
`api-version=preview`. No image operation changes the chat API version.

### Direct connections and API Management

Store the intended route and credentials in the selected connection. An APIM-backed
connection must retain its gateway path, authentication convention, and supported
operation; a failing gateway request must not be redirected to the backend resource.

Imported legacy APIM image configurations retain their Images route. A Custom gateway
configured for an OpenAI image operation must publish that operation.
Discovery/read permissions and image-inference permissions are separate, so test the
image operation rather than relying on a successful deployment listing or chat test.

### Existing installations and import warnings

Startup imports configured direct and APIM image settings into AI Connections, or
reuses a compatible connection. It preserves the active deployment, credentials, and
operation settings. Newly imported model records initially publish images only,
without changing chat mode or enabling image generation.

The original legacy values remain as backup. After successful import or an explicit
shared-default save, the image reference is authoritative: clearing it does not revive
the old route. The normal configuration workflow no longer needs a duplicate image
endpoint/key form.

A failed import shows a warning and retains legacy image operation. Review the safe
notice and `[AI_CONNECTIONS]` server logs, correct the identified settings or
permissions, and restart to retry. Do not remove working legacy credentials during
recovery.

### Image settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Enable Image Generation | Makes the Image task available in chat. Disabling it stops image requests without changing either task's default. | Off | `enable_image_generation`; independent capability toggle |
| Default image model | The global image model selected from shared connections, independently of the chat default. | None until imported or selected | `image_generation_model_selection`; connection/model/provider reference |

### Legacy image values retained for import

These are the pre-migration image fields, not a second active configuration system.
They remain operational only while import is incomplete and no shared selection has
been saved. After import, edit the shared connection and image default instead.

For API integrations, both `GET` and `PUT /api/v2/admin/model-selection/image`
return `409` with `code: image_catalog_migrated` after import or an explicit shared
selection. This is an intentional handoff, not a successful legacy save. Read or
write the current image reference through
`/api/v2/admin/capability-models/image_generation` instead. The legacy embedding
model-selection API is unchanged.

| Legacy value | What the import preserves | Original default | Settings key |
| --- | --- | --- | --- |
| Use APIM for images | Which legacy route was active when selecting the imported default | Off | `enable_image_gen_apim` |
| Azure OpenAI Image Generation Endpoint | Direct resource address | Empty | `azure_openai_image_gen_endpoint` |
| Authentication Type | Direct image authentication method | key | `azure_openai_image_gen_authentication_type` |
| Subscription ID | Direct-resource discovery context | Empty | `azure_openai_image_gen_subscription_id` |
| Resource Group | Direct-resource discovery context | Empty | `azure_openai_image_gen_resource_group` |
| Azure OpenAI Image Generation Key | Direct-route credential, through scoped secret helpers | Empty | `azure_openai_image_gen_key` |
| Image model | Active direct deployment and saved model metadata | None selected | `image_gen_model` |
| Azure OpenAI Image Gen API Version | Legacy direct Images operation version; independent of chat and of newly selected shared image defaults. A saved `2024-12-01-preview`, the previous default, or a blank value is upgraded to `2025-04-01-preview` when settings load. | 2025-04-01-preview | `azure_openai_image_gen_api_version` |
| Azure APIM Endpoint | Gateway address and path | Empty | `azure_apim_image_gen_endpoint` |
| Azure APIM API Version | Gateway image operation version | Empty | `azure_apim_image_gen_api_version` |
| Azure APIM Deployment | Active gateway deployment name | Empty | `azure_apim_image_gen_deployment` |
| Azure APIM Subscription Key | Gateway credential and existing authentication convention | Empty | `azure_apim_image_gen_subscription_key` |


## Common tasks

1. **Publish models from a new resource.** Add a connection, configure its provider/authentication, discover or enter deployments, then enable and publish the intended operations. Save the connection. Outcome to verify: compatible models appear in the corresponding task picker, not every picker.
2. **Rotate a stored connection key.** Edit the connection, type the replacement into the empty secret field, and save. Outcome to verify: each task using that connection works with the replacement; no copied image key needs updating.
3. **Choose the model chat starts from.** With connections in force, pick a default under Chat. Outcome to verify: a new conversation opens on that model without anyone selecting it.
4. **Retire a connection.** Disable it, review affected chat/image defaults, and select replacements before deleting it. Outcome to verify: its models stop being offered and unavailable defaults are reported instead of silently substituted.
5. **Configure embeddings.** Set the endpoint, authentication and — with managed identity — the subscription id and resource group, then save. Fetch the deployments, choose one, and index a small document. Outcome to verify: indexing completes and the document's citations are found by a question that does not repeat its wording.
6. **Enable image generation.** Select an image-compatible model from AI Connections, then enable the image feature. Outcome to verify: a real Image request returns and stores a picture from that binding without changing chat mode.
7. **Rotate an embedding key.** Update the embedding route's own stored key and save. Outcome to verify: indexing still works. Image keys are rotated in their shared connection instead.
8. **Move images behind API Management.** Configure an APIM-backed connection with the published path, authentication, and image operation, then select its image model. Outcome to verify: generation succeeds through the gateway and no request bypasses it.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| A connection's models never appear in chat | Chat may still use the classic endpoint, or the models may not be chat-compatible and published. | Check the chat route and model availability. Do not enable the irreversible chat switch just to use images. |
| **Use AI Connections for chat** will not turn off | Enabling connections is one-way, because chats, agents and workflows may already reference a model published from one. | Disable the individual connections instead, or point chat at the model you want by making it the default. |
| **Discover models** is unavailable | The connection authenticates with an API key, which reaches inference but not Azure Resource Manager. | Switch to managed identity or a service principal, or add the deployment names by hand. |
| Discovery returns nothing for an Azure OpenAI connection | The subscription id or resource group does not match the resource. | Correct them, then run **Test connection** before discovering again. |
| Models are listed but nobody can choose them | Discovery does not publish models; they may be disabled or unavailable for the requested task. | Enable the connection/model and publish a technically supported operation. |
| A default model reverted to none | The connection/model was deleted, disabled, or made incompatible/unpublished. | Review the notice and select a compatible published model. No alternate image or legacy default is substituted. |
| The chat default model list is empty | Chat may be on the classic route, or no connection has an enabled chat-compatible published model. | Check chat mode and publication. Changing chat mode is a migration, not an image prerequisite. |
| A chat default choice is refused | Chat is on the classic single endpoint. | Keep the classic configuration or deliberately migrate with **Use AI Connections for chat**. |
| The image default list is empty | No enabled connection has a supported, published image model. | Check image capabilities, provider support, and publication in AI Connections; do not change chat mode. |
| Embeddings fail during indexing | Endpoint, deployment, API version, or authentication does not match the Azure resource. | Validate the embedding route with a small document before bulk indexing. |
| **Fetch deployments** returns nothing | Either the endpoint, subscription id and resource group do not name the resource the deployment lives in, or those changes have not been saved yet — fetching reads the saved values. | Save the connection details first, then fetch again. |
| **Fetch deployments** is refused | The route authenticates with a key, which reaches inference but not Azure Resource Manager. | Switch to managed identity, and grant it read access to the resource. |
| An embedding deployment disappeared from the list | The deployment was removed or renamed in Azure, so discovery no longer reports it. The selection is cleared rather than kept, because a request naming it would fail. | Choose a replacement from the refreshed list. |
| Search quality dropped after changing the embedding model | Embeddings are only comparable with others from the same model, and existing chunks were not rewritten. | Re-index the affected workspaces so every chunk comes from one model. |
| A key was cleared without anyone changing it | Nothing in the V2 admin surface clears a secret by saving an empty field, so check the classic admin page, where a blank key field does store a blank. | Re-enter the key. Use the V2 surface's **Remove stored value** when removal is what you want. |
| Image generation is configured but never offered | **Enable Image Generation** is off. | Enable it and verify the shared image default. |
| A GPT responds with text or rejects the image tool | That deployment/resource or gateway may lack the required image operation or backend binding. | Verify image-specific support and permissions on the selected resource; a successful chat test is not sufficient. |
| Image import reports a warning | Connection, settings-write, or Key Vault preparation did not complete. | Retain working legacy values, correct the reported problem, and restart to retry. |
| Images stop after clearing an imported default | The shared selection is authoritative and no longer falls back to legacy values. | Choose a new shared image default or disable image generation. |

## Related

- [Configure AI connections]({{ '/guides/configure-ai-connections/' | relative_url }})
- [Generate images]({{ '/guides/generate-images/' | relative_url }})
- [Administration settings overview]({{ '/admin/' | relative_url }})
- [Agents & Actions settings]({{ '/admin/agents-actions/' | relative_url }})
- [Chat settings]({{ '/admin/chat/' | relative_url }})
