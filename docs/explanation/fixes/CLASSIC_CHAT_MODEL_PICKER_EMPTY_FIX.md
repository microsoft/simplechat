# Empty Model Picker With Only the Classic Chat Deployment

Version: 1.0.39
Fixed in: 1.0.39

## Issue

After an upgrade from 0.261.x to 1.0, a deployment whose chat runs on the classic Azure OpenAI
GPT settings (one endpoint, one deployment selected in `gpt_model`) showed an empty model picker:

- the classic chat page showed "No models available" (`window.chatModelOptions` was `[]`);
- the V2 picker showed "Nothing available".

Chat still answered, on the classic deployment, so users could not see or pick the model they
were using. 0.261.053 showed the same empty classic picker in this setup.

## Root cause

0.261.053 ships with `enable_multi_model_endpoints` ("Use AI Connections for chat") defaulting
to `True`. A deployment installed on it starts with the switch on and no connections. When an
administrator then configures the classic GPT section, nothing is carried into a connection:
the admin save migrates the classic endpoint only when the switch is turned on, and it was
already on. In 1.0, the embeddings import adds an embeddings-only connection, which serves no chat.

With the switch on, `build_chat_model_catalog` read only connections and returned no rows. The
classic-settings fallback added in 28e5d092d runs only when the switch is off, so it never ran.
The chat route behaved differently: a request that names no connection returns `None` from
`resolve_streaming_multi_endpoint_gpt_config` and falls through to the classic deployment.

The other two suspects were ruled out:

- **Capability filter.** `supports_model_capability` keeps a classic record with or without
  `modelName` (its "legacy" rule keeps any named deployment). It is not what empties the list.
- **Bootstrap cache.** `get_cached_chat_bootstrap_payload` returned what the catalog built,
  which was already empty. The V2 bootstrap does not use that cache, and it was empty too.

## Technical details

### Files modified

- `application/single_app/functions_chat_model_catalog.py`
  - `_classic_chat_model_rows` builds the classic rows: `gpt_model.selected`, or the APIM
    deployments, through the same capability filter as before.
  - With the switch off, `build_chat_model_catalog` returns those rows unchanged.
  - With the switch on, it lists them only when `_has_global_chat_connection` is false, that
    is, when no enabled global connection publishes an enabled chat model. They are listed as
    Global rows (`scope_type`/`scope_id` `global`) with no `endpoint_id` or `model_id`.
  - Once a chat connection exists, the classic rows are not listed, whether or not governance
    lets a given user see that connection.
- `application/single_app/static/js/chat/chat-messages.js`
  - `getCurrentModelSelection` and the explicit model-tag target fell back to the option's
    value for `model_id`.
  - For a row without an endpoint, that sent a `model_id` with no `model_endpoint_id`, which
    the chat route rejects ("Selected model endpoint is missing").
  - They now fall back to the value only when the option has an endpoint. The V2 client
    already sent a deployment only for such a row (`buildModelIdentity`).
- `functional_tests/test_chat_model_catalog_classic_fallback.py`: new test.
- `application/single_app/config.py`: version 1.0.39.

### Behaviour

| AI Connections for chat | Global chat connection | Picker lists |
|---|---|---|
| Off | (any) | Classic deployments (unchanged) |
| On | None, or only embeddings or image connections | Classic deployments, as Global |
| On | At least one enabled chat model | Connections only (unchanged) |

Selecting the classic row sends `model_deployment` set to that deployment, with Global scope
and no connection identity. The chat route resolves no connection and uses the classic client
with that deployment. A retry of such an answer matches the row by deployment.

### Impact

- Deployments in this state see and can select the model they already chat with.
- No settings are rewritten and no connection is created. Turning on a real chat connection
  later replaces the classic rows, as before.

## Validation

`test_chat_model_catalog_classic_fallback.py`:

- switch on with no connections, an embeddings-only connection, a disabled connection, or a
  disabled chat model: the classic row is listed as Global with no endpoint identity (APIM too);
- an enabled chat connection hides the classic rows;
- switch off: the rows are unchanged, with no scope fields;
- capability filter: a record with no metadata is kept, while `supportsChat: false`, an
  embedding model, `enabled_capabilities: ["embeddings"]` and `enabled: false` are dropped;
- replay resolves the classic row by deployment;
- the classic client sends the deployment and no `model_id` for the row, and keeps the
  identity of a connection row;
- the real app, offline:
  - `/chats` renders the row cold, writes it to the bootstrap cache and renders it again from
    the cache;
  - `/api/v2/bootstrap` lists it;
  - the connection resolver hands the deployment-only request to the classic path, and refuses
    the old client's `model_id` without an endpoint.

Before the fix, 5 of the 7 tests fail. After it, all pass.

Before and after, in the upgraded state above:

| | Before | After |
|---|---|---|
| Classic page | "No models available" | the classic deployment, under Global |
| V2 picker | "Nothing available" | the classic deployment |
| Chat request | runs on the classic deployment, unseen | runs on the selected classic deployment |
