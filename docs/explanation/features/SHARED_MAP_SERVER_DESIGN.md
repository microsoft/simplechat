# Shared map server design

Prepared: **2026-10-04**. Repository: **microsoft/simplechat**.

Planned against version: **0.261.233** (`application\single_app\config.py`). This design is documentation only, so it
doesn't change the version. Each build phase records the version it ships in.

Status: **Phase 1 (map server core) built in 0.261.254**, scoped as a proof
of concept. **Phases 2 and 3 (SimpleChat integration and the V2 live map panel) built in 1.0.75**, which also moved the
map server to `application/external_apps/map_server/` and gave it a deployer. **Maps in Documents, sharing and archiving
built in 1.0.367** ([Workspace artifacts](WORKSPACE_ARTIFACTS.md)). **GeoJSON and KML export built in 1.0.449**
(map server 0.9.0). No GitHub issue for phases 1 to 3.

Dependencies: the Azure Maps action (`semantic_kernel_plugins/azure_maps_openlayers_plugin.py`,
`functions_azure_maps.py`), the Simple Chat action (`semantic_kernel_plugins/simplechat_plugin.py`,
`functions_simplechat_operations.py`), the workflow visualization mirror (`functions_workflow_runner.py`), and the V2
UI (`application\v2_ui`).

## Why

Agents draw maps today with `create_map_visualization`. Each call returns a self-contained snapshot: a `map_payload`
holding every marker, path and area, a view, and a tile URL that wraps the action's Azure Maps key in an encrypted,
expiring token. The snapshot is stored in that message's `agent_citations`, and each message draws its own map.

That works for a one-off map. It doesn't work when a team builds up a picture over a long conversation, such as an
investigation, an incident response, a field survey or a logistics plan:

- Nothing connects one message's map to the next. To show the whole picture, the model has to send every point again,
  which costs tokens and lets points drift, drop out or change between messages.
- Nobody can tell what was learned when. A map shows the current points, not which stage of the work found them.
- People read a long thread of separate maps instead of one current picture.
- A workflow's map reaches its created conversation as a copy, not as something the team keeps adding to.

The shared map server keeps **one persistent map per piece of work**, a common operating picture that agents add to over
time. Every addition is tagged with the **phase** of the work that produced it. Each message shows what it changed, and
one live map shows everything, filterable by phase and replayable in order.

## Decisions

Made 2026-10-04:

1. **Standalone service.** The map server is its own deployable service with a REST API. SimpleChat reaches it through
   a new action and never calls Azure Maps directly for shared maps.
2. **Ownership.** A map belongs to a person or a group, and can be linked to any number of conversations in that scope.
   A workflow run and the team's conversation can build one map, and the map outlives any one conversation.
3. **Messages show a change card; the conversation has one live map.** A message no longer embeds a full map. It shows
   what it added, updated or retracted and in which phase, and opens the live map at that point.
4. **Design first.** This document is reviewed before any code is written.

Made 2026-10-04 in review. This is a proof of concept, so version 1 stays small:

5. **SimpleChat only.** SimpleChat is the map server's only client. Version 1 has no MCP endpoint and no other clients.
6. **The server makes every change.** Revised in 1.0.434 and 1.0.438. Agents, including workflow runs, create maps, start phases, link
   conversations, and add, update or retract features. A person can put back what the map already held, by undoing a
   change or restoring a version, and can describe a change in Ask AI, which is applied as typed operations. Every change is logged, and nobody draws or drags features by hand.
7. **Shared through its document.** Revised in 1.0.367. A map stays in its owner's scope and links only to conversations
   in that scope. Sharing its entry in Documents lets other people and groups view it, never change it.
8. **Archived, not deleted.** Revised in 1.0.367. Deleting a map's document archives the map: it takes no more writes and
   can still be read, so conversations that used it keep showing it. Retention is still out of scope.
9. **Black background without Azure Maps.** When map tiles aren't available, the map draws its features on a plain
   black background. Revised in 1.0.368: a map's basemap is one of a short list the deployment sets, road and imagery
   by default, or none.
10. **One Azure Maps action, two map sources.** Revised in 1.0.75: shared maps are not a separate action type. The
    Azure Maps action gets a **Map source** choice. **Azure Maps** keeps today's behaviour (`create_map_visualization`,
    a map in each answer, the action's own key). **SimpleChat shared map server** gives the agent the shared map
    functions instead and needs no key. An admin picks the source per action, and agents are configured the same way
    for both.

## Concepts

| Concept | What it is |
|---|---|
| Map | A titled, persistent picture owned by a user or a group. It has phases, features, a change log, a monotonically increasing `version`, a basemap, and links to conversations. |
| Phase | A named, ordered, colored stage of the work, such as "Initial enrichment" or "Follow-up". One phase is current; writes without a phase go to it. A phase records who started it and when, and can be closed. |
| Feature | One thing on the map: a point, a path or an area, with a label, category, time observed, source record, optional photo and labelled fields. It records the phase that added it and who added it. |
| Layer | Imagery between the basemap and the features, from map server `0.4.0`. It names a scene and how to draw it, never an address. See [Map raster layers](MAP_RASTER_LAYERS.md). From `0.11.0` a layer can also be the features of an uploaded file. See [Map data layers](MAP_DATA_LAYERS.md). |
| Change | One entry in the map's append-only log: what was added, updated or retracted, by whom, in which phase, from which conversation, message or workflow run, and the map version after the change. |
| Link | A map shown in a conversation. Linking lets the conversation's participants view the map; it doesn't change who can edit it. A map links only to conversations in its own scope. |

Features are never deleted by agents. They're **retracted**, with a reason, so the history stays explainable and an
earlier version of the map can still be shown.

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        V2[V2 chat: change cards and live map panel]
        CL[Classic chat: change cards and map page]
    end
    subgraph SimpleChat["SimpleChat (Flask)"]
        ACT[Shared map action]
        RTS[Map routes: snapshot, export, events, tiles]
    end
    subgraph MapServer["Map server (container app)"]
        API[REST API /v1]
        TIL[Tile proxy]
    end
    DB[(Cosmos DB: maps, map_links)]
    AZM[Azure Maps]

    V2 --> RTS
    CL --> RTS
    ACT -->|managed identity + actor context| API
    RTS -->|managed identity + actor context| API
    RTS --> TIL
    API --> DB
    TIL -->|managed identity| AZM
```

- **Service.** Python with FastAPI: async, with a generated OpenAPI document. An MCP endpoint can be mounted in the same
  app later. Source in `application/external_apps/map_server/`, its own container image.
- **Hosting.** Azure Container Apps or an App Service container, with a managed identity. Ingress is internal when
  SimpleChat can reach the environment's network, and external otherwise. Either way every request needs an Entra token
  from an allowed caller.
- **Browser traffic goes through SimpleChat.** The browser talks only to SimpleChat, which checks access and proxies
  map reads, live events and tiles to the map server. This keeps the map server private, needs no CORS or CSP change,
  and works in deployments that use private endpoints. A direct browser-to-server option is listed under alternatives.

## Authentication and authorization

### SimpleChat to the map server

SimpleChat calls the map server with its managed identity and an app role on the map server's app registration
(proposed name `MapServer.ActOnBehalf`). Each call carries an **actor context**: the user ID and display name, the scope
it acts in (`user:<id>` or `group:<id>`), and the conversation, message or workflow run it came from.

The map server accepts an actor context only from callers holding that role. SimpleChat owns users, groups and
conversations, so it checks membership and roles before it calls. The map server then checks that the asserted scope
matches the map's owner scope.

On-behalf-of token exchange isn't enough by itself: scheduled workflow runs have no user session to exchange, and group
membership lives in SimpleChat. It can be added later for interactive calls.

### Why the generic MCP action isn't enough

SimpleChat's MCP action sends one fixed credential per action: a bearer token, key, basic credentials or the managed
identity. The server can't tell which user or group is calling, so it can't enforce per-user or per-group access, and
every write would be attributed to SimpleChat. MCP tool results also pass through the action's result text policy, so a
structured change card can't be returned reliably.

### Access rules

- **Personal map.** Its owner can view it, and agents write to it for the owner.
- **Group map.** Group members can view it. Agents write for the person who invoked them, so a write needs that person's
  group role to allow contributing, the same roles that can add content to the group workspace.
- **Linked conversation.** Everyone who can open a linked conversation can view the map while the link exists. A
  personal map links only to its owner's conversations, and a group map only to that group's conversations.
- **Through its document.** Whoever can read the map's entry in Documents can view the map. Its owner, or a group role
  that can add content, can also change it through an agent. See [Workspace artifacts](WORKSPACE_ARTIFACTS.md).
- **`via`.** From map server `0.3.0` the actor says how the person reached the map: `conversation` (the default),
  `document`, `share` or `system`. The server refuses every write from `share` and `system`.
- **Undo and restore.** Only a personal map's owner, or an Owner or Admin of the map's group. From map server `0.6.0` the
  actor carries `can_restore` with those two calls. See [Map Ask AI and history](MAP_ASK_AI_AND_HISTORY.md).
- **Scope follows the conversation.** A map opened for a group conversation is a group map, and one opened for a
  personal conversation is a personal map.
- **Workflow runs.** A run acts as the workflow's Run-as user. A run that creates a group conversation opens the map for
  that conversation, so it writes to the group's map, and the Run-as user needs a contributing role in that group.

### Tiles

The map server fetches Azure Maps tiles with its managed identity, caches them, and SimpleChat proxies them to the
browser. No Azure Maps key reaches the browser or a token. Today's tile URL carries the key in an encrypted, expiring
token that's refreshed whenever messages load; shared maps don't need that.

The map viewer's background is black. When Azure Maps isn't configured or a tile can't be fetched, the features still
draw, on black.

## Data model

Cosmos DB for NoSQL, in its own database (`mapserver`), so deployments reuse an account type they already run.

**Container `maps`, partition key `/map_id`.** Every item for one map shares a partition, so reads and writes for a map
never cross partitions. Items carry a `type` discriminator and a `schema_version`:

- `map`: title, description, `owner_scope`, basemap (an Azure Maps tileset), `current_phase_id`, `version`, counts,
  created and updated stamps, and two short lists kept on the map so they change under its ETag:
  - `phases`: name, description, color, order, status, started by and at, started and closed versions. Up to 50.
  - `links`: the conversations the map is linked to, with who linked them and when. Up to 50.
- `feature`: the current state of one feature (example below).
- `feature_rev`: an earlier state of an updated feature, valid from one version to another, so the map can be shown as
  of an earlier version.
- `layer` and `layer_rev`: an imagery layer and its earlier states, kept the way features are. The map also carries
  `layer_seq`, `layer_count` and `basemap_history`, the basemap at each version it changed.
- `change`: one log entry, with `version`, action, phase, actor (with its conversation, message and run), the IDs it
  added, updated or retracted, and up to five labels. `origin` is `ask_ai` for a list of operations a person asked for.

Features are separate items, not embedded in the map document, so a large map never nears the 2 MB item limit and each
feature updates on its own. At about 2 KB a feature, a map with 10,000 features and its log is well under the 20 GB
logical partition limit.

**Container `map_links`, partition key `/scope_key`.** Small rows that answer "which maps can I see here" in one
partition: `user:<id>` and `group:<id>` rows for ownership, and `conversation:<id>` rows for links. Each row holds the
`map_id`. A row is written before the map changes and every read checks the map itself, so a failed write can leave an
extra row but never hides a map or shows one outside its scope.

```json
{
  "type": "feature",
  "schema_version": 1,
  "id": "F-0007",
  "map_id": "map-3f6c1a9e2b7d4c8e0a15",
  "kind": "point",
  "geometry": { "type": "Point", "coordinates": [-73.9368, 40.7393] },
  "label": "Storage facility gate",
  "category": "location",
  "description": "Entry recorded by the facility's gate log.",
  "observed_at": "2026-10-04T06:36:00-04:00",
  "phase_id": "P2",
  "last_phase_id": "P2",
  "source": { "system": "records", "record_id": "R-004512" },
  "dup_key": "point|records|R-004512",
  "media": { "image_url": "https://example.org/still.png", "caption": "Gate camera" },
  "fields": [{ "label": "Unit", "value": "214" }],
  "style": {},
  "status": "active",
  "created_version": 7,
  "version_start": 7,
  "retracted_version": null,
  "retract_reason": null,
  "revision": 1,
  "created_by": { "user_id": "user-123", "agent": { "name": "Field analyst" }, "conversation_id": "conv-1" },
  "created_at": "2026-10-04T10:22:41Z"
}
```

### Versions and concurrency

Each write is one Cosmos transactional batch in the map's partition. It replaces the map document with the next
`version` on the condition that its ETag hasn't changed, writes the features and any `feature_rev` items, and creates the
`change`. When another write lands first the ETag check fails, and the write starts again from a fresh read, up to six
times, so versions never skip or repeat. Linking or unlinking a conversation also goes through the ETag check but
doesn't add a version, because the map's content doesn't change.

Showing the map **as of version N** means: features with `created_version <= N` that weren't retracted at N, each in
the state it had at N. A feature that was retracted and came back keeps the versions it was away for in `absent_spans`. A feature updated after N is shown from the `feature_rev` that was current at N. Layers follow the
same rule, and the basemap is the one the map had at N.

### Duplicates

A feature is a duplicate when it repeats the `kind`, `source.system` and `source.record_id` of an active feature on the
same map. The caller chooses whether a duplicate is skipped or updates the existing feature. Features without a source
record are never treated as duplicates.

### Limits

These are checked on the server:

- Up to 40 features per call, configurable up to 49. A Cosmos transactional batch holds 100 operations, and updating a
  feature takes two: its revision and its new state.
- Up to 10,000 active features, 8 imagery layers, 8 data layers, 50 phases and 50 linked conversations per map.
- Labels up to 160 characters and descriptions up to 1,000.
- Up to 12 labelled fields, with 60-character labels and 300-character values.
- Photos must be https links of up to 2,048 characters, with captions up to 200. This matches the current map action.
- Up to 2,000 vertices per path or area.
- Latitude between -90 and 90, longitude between -180 and 180.

## Map server API (version 1)

| Method and path | Purpose |
|---|---|
| `POST /v1/maps` | Create a map (title, owner scope, basemap, optional first phase, optional conversation to link). |
| `GET /v1/maps?scope=` | List maps for a scope, read from `map_links`. |
| `GET /v1/maps/{id}` | Map, phases, counts and current version. |
| `PATCH /v1/maps/{id}` | Title, description or basemap, with `If-Match`. |
| `POST /v1/maps/{id}:apply` | Apply a list of typed operations as one version, or none of them, with a finding for each problem. See [Map Ask AI and history](MAP_ASK_AI_AND_HISTORY.md). |
| `POST /v1/maps/{id}:restore`, `POST /v1/maps/{id}/changes/{change_id}:undo` | Put the map back to a version, or take back one change, as new versions. |
| `POST /v1/maps/{id}:archive` | Stop the map. Later writes answer 409 `map_archived`; reads still work. Safe to repeat. |
| `GET /v1/maps:all` | Every map's id, owner and version, for a `system` actor only. Paged. |
| `POST /v1/maps/{id}/links`, `DELETE /v1/maps/{id}/links/{conversation_id}` | Link or unlink a conversation. |
| `POST /v1/maps/{id}/phases` | Start a phase and make it current. |
| `PATCH /v1/maps/{id}/phases/{phase_id}` | Rename a phase or change its description or color. A phase closes when the next one starts. |
| `POST /v1/maps/{id}/features:batch` | Add features to a phase, with a duplicate rule. Returns the new version and what changed. |
| `PATCH /v1/maps/{id}/features/{feature_id}` | Update a feature, with an optional `expected_revision`. |
| `POST /v1/maps/{id}/features/{feature_id}:retract` | Retract a feature with a reason. |
| `GET /v1/maps/{id}/features` | Features, filtered by phase, category, `since_version`, `as_of_version` or bounding box. Paged. |
| `POST /v1/maps/{id}/layers`, `GET /v1/maps/{id}/layers` | Add an imagery layer, or list the ones on the map. From 0.13.0, `include_removed=true` lists removed ones too. |
| `PATCH /v1/maps/{id}/layers/{layer_id}`, `POST /v1/maps/{id}/layers/{layer_id}:remove` | Change how a layer is shown, or remove it with a reason. |
| `GET /v1/maps/{id}/snapshot` | A render-ready payload, as of a version and for chosen phases, in the shape today's `map_payload` uses, so existing renderers can draw it. |
| `GET /v1/maps/{id}/export` | The map as a file: `format` is `geojson` or `kml`, as of a version and for chosen phases. `include_retracted=true` adds retracted features. From 0.7.0. |
| `GET /v1/maps/{id}/changes` | The change log since a version. Paged. |
| `GET /v1/maps/{id}/events` | Server-sent events, one per change: its id, version, action, phase and time. Before 0.13.0 they also held names. |
| `GET /v1/tiles/{tileset}/{z}/{x}/{y}` | Cached Azure Maps tiles, for the basemaps the server offers. Answers 404 for any other, and when Azure Maps isn't configured. |

## SimpleChat integration

### The Azure Maps action's shared map source

The Azure Maps action (`azure_maps_openlayers`) stores its source in `additionalFields.map_source`: `azure_maps` (the
default, and what every action saved before 1.0.75 uses) or `shared_map_server`. With the shared source the action
offers the functions below instead of `create_map_visualization`, and stores no key. The map server's URL and token
audience are one admin setting for the whole deployment (Admin Settings, Actions, **Shared Map Server**), not part of
each action.

The action resolves the user, group and conversation from the invocation, the same way the Simple Chat action's
`*_for_current_user` operations do. The model never supplies a user or group. It can only name a map or a conversation
the acting user can open, and the action checks that before every call.

| Function | What it does |
|---|---|
| `open_map(title, conversation_id, create_if_missing)` | Use the map linked to a conversation: this one by default, or one the run created. Otherwise find a map with that title in the conversation's scope, or create one, and link it. |
| `start_phase(name, description)` | Start the next phase. |
| `add_to_map(features_json, phase, on_duplicate)` | Add points, paths and areas. `features_json` accepts today's `locations_json`, `paths_json` and `areas_json` shapes, so agent instructions carry over. |
| `update_map_feature(feature_id, changes_json)` | Correct a feature. |
| `retract_map_feature(feature_id, reason)` | Retract a feature. |
| `get_map_summary()` | Phases, counts, recent changes and categories, so an agent can see what's already known before adding. |
| `show_map(as_of, phases)` | Point the conversation at the live map, at a version or for chosen phases. |
| `set_basemap(basemap)` | Set the map's background to one the map server offers. |
| `add_map_layer(layer)`, `update_map_layer(layer_id, changes)`, `remove_map_layer(layer_id, reason)` | Change the map's [imagery layers](MAP_RASTER_LAYERS.md). The last two also change data layers. |
| `add_document_features_to_map(document_id or file_id, layer, title, style_json, label_property)` | Draw an uploaded map file, or a GeoJSON file an agent saved, as a [data layer](MAP_DATA_LAYERS.md). |
| `compare_map_layers(left_layer_id, right_layer_id)` | Open two of the map's layers [side by side](MAP_RASTER_LAYERS.md#comparing-two-layers). It writes nothing. |

The function descriptions teach the working pattern:

- Start a phase when the work moves to a new stage.
- Add each place once, with its source record.
- Update a feature instead of adding it again.
- Retract a feature instead of deleting it.

Each write returns a small result with `render_type: "shared_map_change"`: map ID and title, version, phase (name and
color), counts added, updated and retracted, a few labels, and the change ID. It carries no feature data, so it stays
small in `agent_citations`. Because it has a `render_type`, the workflow visualization mirror
(`_is_visualization_citation`) already copies it into conversations a workflow creates.

`create_map_visualization` stays as it is for actions whose source is Azure Maps (decision 10).

### SimpleChat routes

These are new Flask routes. Each one carries `@swagger_route(security=get_auth_security())`, requires sign-in, checks
access, and is added to the route policy tests.

- `GET /api/conversations/<conversation_id>/shared-maps` lists the maps linked to a conversation the user can open, and
  answers `enabled: false` when shared maps are off.
- `GET /api/shared-maps/<map_id>/snapshot?conversation_id=` proxies a snapshot, optionally `as_of_version` and `phases`.
- `GET /api/shared-maps/<map_id>/export?conversation_id=&format=` downloads the map, optionally `as_of_version` and `phases`.
- `GET /api/shared-maps/<map_id>/changes?conversation_id=` proxies the change log.
- `GET /api/shared-maps/<map_id>/events?conversation_id=` proxies the event stream and honours `Last-Event-ID`.
- `GET /api/shared-maps/tiles/<tileset>/<z>/<x>/<y>` proxies tiles.

Each map route works in the scope of the conversation named in the query, or of the document named by `document_id` and
`workspace`, so a map ID alone opens nothing.

- `POST /api/shared-maps/<map_id>/restore` and `POST /api/shared-maps/<map_id>/changes/<change_id>/undo` put the map back.
- `POST /api/shared-maps/<map_id>/assist` answers a question about the map or makes the change a person described.

Nothing else a browser can call changes a map. Agents link maps to conversations through the action.

### V2 UI

- **Change card** (`SharedMapChangeCard.tsx`). It shows the map title and a phase chip in the phase's color, with
  counts such as "+12 places, 1 route updated, 2 retracted" and a few labels. **Open map at this point** opens the panel
  at that version. It replaces the full inline map in each message.
- **Live map panel** (`SharedMapPanel.tsx`). A docked panel, with a full-screen operations view, showing the
  conversation's linked map.
  - It renders with the vendored OpenLayers that `loadOpenLayers` already loads.
  - A **Layers** tab has the background, imagery, data layers, phases and legends, set for one reader
    ([Map raster layers](MAP_RASTER_LAYERS.md)).
  - Each phase has its own toggle and color, in the **Layers** tab from 1.0.464. You can show one phase, every phase up to one, or what one
    phase added compared with the one before.
  - A legend lists the categories.
  - A timeline replays the map by version or by time observed.
  - A feature popup shows its photo, fields, source, phase and who added it.
  - Changes made since you last looked are highlighted.
  - **Download** saves the version and phases on screen as GeoJSON or KML.
  - Live updates arrive as server-sent events, the same way `collaborationEvents.ts` follows collaboration conversations.
- **Conversation header.** A map button, with a badge when the map changes.

The panel has no drawing or editing. Its **History** tab lists the changes and lets people who may do so undo one or restore
a version ([Map Ask AI and history](MAP_ASK_AI_AND_HISTORY.md)). All feature text is rendered as text, never as HTML.

### Classic UI

The change card renders as a compact card that opens a full-page viewer at `/maps/<map_id>`, which has the same **Download** menu. The docked panel is V2
only.

### Workflows

A run writes as its Run-as user. When it creates a conversation through the Simple Chat action, it opens the map for
that conversation, so the map takes the conversation's scope. The run's change cards, mirrored into that conversation,
open the same live map. A scheduled workflow can start a phase per run, named by the agent or after the run time.

## Phases

Phases are what turn a series of updates into an operating picture you can explain.

- **Ordered and named.** An agent starts a new phase when the work changes stage. Phases keep their order, so later
  work never hides earlier work.
- **Attributed.** Every feature records the phase that added it, and every change records the phase it happened in. An
  update in phase 3 to something first found in phase 1 shows up in both places.
- **Viewable.** You can show each phase as a layer, show the map as it stood at the end of a phase, or compare what one
  phase added with the one before it.

## Security

- No Azure Maps key in the browser, in tokens or in messages.
- Inputs are validated on the server: coordinates, https-only photos with the current action's unsafe-character check,
  and length and count limits.
- Access is checked on every read and write in SimpleChat and again in the map server. Map and feature IDs aren't
  secrets.
- The change log records the actor, the user it acted for, and the conversation or run, for audit.
- Ingress is internal where SimpleChat can reach it, and external otherwise. Every request except the health check needs
  an Entra token from an allowed caller.
- Errors return a stable code and a safe message, never exception text, and request bodies are capped at 1 MB.
- The map server logs to standard output with `[MAP_SERVER]`, `[MAP_SERVER_AUTH]`, `[MAP_SERVER_STORE]` and
  `[MAP_SERVER_TILES]` tags. It doesn't use SimpleChat's `log_event`, which needs SimpleChat's own configuration.

## Deployment

- A new image, `simplechat-map-server`, in the same environment as SimpleChat.
- The map server's managed identity needs data access to the `mapserver` database and read access to Azure Maps.
- SimpleChat gets settings for the map server URL and token audience, and its identity gets the map server's app role.
- The admin setting `enable_shared_map_server` is off by default. It's documented on the relevant admin settings page and
  claimed in `docs/_data/features.yml`, per the documentation coverage rules.
- A script and Bicep module (`application/external_apps/map_server/deploy/`) deploy the map server next to SimpleChat:
  an App Service container on SimpleChat's plan. Terraform and azd modules come later.

## Build plan

Each phase is its own change and PR, and records the version it ships in.

| Phase | Scope | Depends on |
|---|---|---|
| 0 | This design, reviewed and agreed. **Done.** | None |
| 1 | Map server core: data model, REST API, actor-context and role checks, Cosmos store, tile proxy, OpenAPI, local run, deploy script, tests. **Built in 0.261.254.** | 0 |
| 2 | Shared map source on the Azure Maps action, read-only SimpleChat routes, change cards in V2 and classic, admin setting, deployer, docs. **Built in 1.0.75.** | 1 |
| 3 | V2 live map panel: phase layers, timeline replay, live updates. **Built in 1.0.75.** | 2 |

### Later

Out of scope for the proof of concept:

- An MCP endpoint (Streamable HTTP at `/mcp`) for clients outside SimpleChat, with tools that mirror the REST API.
- Drawing or editing features by hand.
- Retention.
- Rate limiting per caller and per person.
- Basemaps for clouds without Azure Maps.
- A static map image for documents.
- Deployer modules and private networking.

### Location lookups

Built in map server `0.2.0` (SimpleChat **1.0.346**). The map server answers six lookups with its own Azure Maps
identity, so an action that uses the shared map still needs no key: `POST /v1/geocode`, `/v1/reverse-geocode`,
`/v1/search`, `/v1/route`, `/v1/reachable-area` and `/v1/timezone`. They need the caller's app role and no actor,
because they store nothing. Each takes a typed request with its own limits and returns Azure Maps' JSON. Without an
Azure Maps account they answer 404 `lookups_unavailable`. See
[Azure Maps location services](AZURE_MAPS_LOCATION_SERVICES.md).

### Imagery and data layers

From map server `0.11.0` (SimpleChat **1.0.465**) a layer can also be the features of an uploaded map file. The map server
stores a record of the file and its colors, never its features. See [Map data layers](MAP_DATA_LAYERS.md).

From map server `0.12.0` (SimpleChat **1.0.468**) an imagery layer can be an uploaded GeoTIFF. The map server stores which
file and how to draw it, never the file. See [GeoTIFF support](GEOTIFF_SUPPORT.md#on-a-map).

From map server `0.13.0` (SimpleChat **1.0.480**) live events and exported files name no layer, because a person may not be
allowed to see one. See [Layers a person may not see](MAP_RASTER_LAYERS.md#layers-a-person-may-not-see).

Imagery was built in map server `0.4.0` (SimpleChat **1.0.368**). A map can hold imagery layers, each a versioned record beside its
features. The map server never fetches the imagery. The contract and the rules are in [Map raster layers](MAP_RASTER_LAYERS.md).

### Typed operations

Built in map server `0.5.0` (SimpleChat **1.0.431**). `POST /v1/maps/{id}:apply` applies a list of operations as one
version. Ask AI on maps uses it, from map server `0.8.0` (SimpleChat **1.0.438**). The operations are in [Map Ask AI and history](MAP_ASK_AI_AND_HISTORY.md).

## Phase 1 as built

Phase 1 shipped in version **0.261.254**. The map server reports its own version, starting at `0.1.0`.

### Code layout

All under `application/external_apps/map_server/` (moved there in 1.0.75):

| Path | What it holds |
|---|---|
| `mapserver/app.py` | FastAPI app factory (`create_app`), routes, error handlers, the request guard and the event stream. |
| `mapserver/auth.py` | Entra token validation (`TokenValidator`) and the actor context (`Actor`, `X-Map-Actor`). |
| `mapserver/engine.py` | What each call does, access checks, versioned writes and as-of reads. |
| `mapserver/draft.py` | The next version of a map while it is put together: the items a write reads and changes, and the batch they become. |
| `mapserver/map_operations.py` | The typed operations of `:apply` and their checks. The same file is in SimpleChat. |
| `mapserver/validation.py` | Normalizes features, enforces limits, and keeps photos and source links to safe https URLs. |
| `mapserver/map_layer_contract.py` | What an imagery or data layer may hold. The same file is in SimpleChat. |
| `mapserver/export.py` | Writes a map's features as GeoJSON or KML. |
| `mapserver/store.py`, `mapserver/cosmos_store.py` | The storage interface, an in-memory store and the Cosmos DB store. |
| `mapserver/tiles.py` | The Azure Maps tile proxy and its cache. |
| `mapserver/settings.py`, `mapserver/models.py`, `mapserver/errors.py` | Configuration, request bodies and error codes. |
| `Dockerfile`, `requirements.txt` | The image, built from the repository root with the same Azure Linux pattern as SimpleChat. |
| `deploy/Deploy-MapServer.ps1`, `deploy/mapServer.bicep` | The deployer: an App Service container on SimpleChat's plan (from 1.0.75; Phase 1 used Azure Container Apps). |

### Calling the map server

Every request except `GET /healthz` sends:

- `Authorization: Bearer <token>`: an Entra token for the map server's audience, from a caller holding the
  `MapServer.ActOnBehalf` app role, or from an object ID in `MAP_SERVER_ALLOWED_CALLER_IDS`.
- `X-Map-Actor: <base64url JSON>`: the person the caller acts for, as `user_id`, `display_name`, `scope` (`user:<id>` or
  `group:<id>`), `access` (`read` or `write`), and optionally `conversation_id`, `message_id`, `run_id` and
  `agent` (`id`, `name`). The map server reads it only after the token passes, and refuses unknown fields.

Tiles need only the token.

### Configuration

| Variable | Purpose |
|---|---|
| `MAP_SERVER_TENANT_ID`, `MAP_SERVER_AUDIENCES` | Required. The tenant and the accepted token audiences, such as `api://<app id>,<app id>`. |
| `MAP_SERVER_REQUIRED_ROLE` | The app role callers need. Defaults to `MapServer.ActOnBehalf`. |
| `MAP_SERVER_ALLOWED_CALLER_IDS` | Optional object IDs allowed without the role, for tenants where the role can't be assigned. |
| `MAP_SERVER_ISSUERS`, `MAP_SERVER_AUTHORITY_HOST`, `MAP_SERVER_JWKS_URL` | Optional overrides. By default the v1 and v2 issuers of the tenant are accepted. |
| `MAP_SERVER_STORE` | `cosmos` (default) or `memory`. |
| `MAP_SERVER_COSMOS_ENDPOINT` | Required for the Cosmos store. The managed identity signs in unless `MAP_SERVER_COSMOS_KEY` is set. |
| `MAP_SERVER_COSMOS_DATABASE`, `MAP_SERVER_MAPS_CONTAINER`, `MAP_SERVER_LINKS_CONTAINER` | Default to `mapserver`, `maps` and `map_links`. |
| `AZURE_CLIENT_ID` | The user-assigned managed identity's client ID. |
| `AZURE_MAPS_CLIENT_ID` or `AZURE_MAPS_KEY` | Azure Maps with the managed identity, or with a key. Without either, tiles answer 404 and the viewer stays black. |
| `MAP_SERVER_DEFAULT_BASEMAP`, `MAP_SERVER_ALLOWED_BASEMAPS` | The basemap a new map gets, `microsoft.base.road` by default, and the ones a map can have, `microsoft.base.road,microsoft.imagery` by default. Keep `microsoft.base.road` in the list: Test connection loads it. |
| `MAP_SERVER_MAX_LAYERS` | Imagery layers per map, 8 by default. |
| `MAP_SERVER_MAX_VECTOR_LAYERS` | Data layers per map, 8 by default. |
| `MAP_SERVER_MAX_FEATURES_PER_CALL`, `MAP_SERVER_MAX_ACTIVE_FEATURES`, `MAP_SERVER_TILE_CACHE_ENTRIES` | Limits: 40, 10,000 and 1,024 by default. |
| `MAP_SERVER_EVENTS_POLL_SECONDS`, `MAP_SERVER_EVENTS_KEEPALIVE_SECONDS`, `MAP_SERVER_EVENTS_MAX_SECONDS` | Event stream timing: 2, 15 and 600 seconds by default. |
| `MAP_SERVER_LOCAL_DEV_KEY` | Local runs only. A shared key of at least 32 characters, accepted only with `MAP_SERVER_STORE=memory`. |

### Running it locally

```powershell
cd application\external_apps\map_server
python -m pip install -r requirements.txt
$env:MAP_SERVER_STORE = 'memory'
$env:MAP_SERVER_LOCAL_DEV_KEY = [Convert]::ToBase64String((1..32 | ForEach-Object { Get-Random -Maximum 256 }))
python -m mapserver
```

The server listens on `http://127.0.0.1:8080`. Send the developer key as the bearer token. The API description is at
`/openapi.json`. There's no `/docs` page, because FastAPI's page loads its scripts from a CDN.

### Deploying the map server

```powershell
./application/external_apps/map_server/deploy/Deploy-MapServer.ps1 -ResourceGroup <rg> `
    -SimpleChatAppName <simplechat web app> -RegistryName <acr> -CosmosAccountName <cosmos> `
    -AzureMapsMode existing -AzureMapsAccountName <maps account>
```

The script uses your Azure CLI sign-in and can be run again safely. It reads SimpleChat's web app for its App Service
plan, managed identity and virtual network, builds the image in the registry from a staged context, and registers the
map server's API with its `MapServer.ActOnBehalf` app role, assigned to SimpleChat's identity (or, where app roles
can't be assigned, SimpleChat's object ID is allowlisted). It then deploys `deploy/mapServer.bicep`:

- A user-assigned managed identity with AcrPull on the registry.
- The `mapserver` database with its `maps` and `map_links` containers in SimpleChat's Cosmos DB account, and a data
  role scoped to that database.
- Azure Maps access: none (features on black), an existing account, or a new Gen2 account with local keys off, with
  Azure Maps Data Reader for the identity.
- A Linux container web app on SimpleChat's plan, joined to SimpleChat's subnet when it has one, and optionally a
  private endpoint.

It prints the URL and token audience to enter under Admin Settings, Actions, **Shared Map Server**.

## Phases 2 and 3 as built

Built in **1.0.75**, integrating the map server from microsoft/simplechat PR 1638.

### SimpleChat code

| Path | What it holds |
|---|---|
| `shared_map_settings.py` | Validation of the admin's map server URL (https, or http on localhost; no query or credentials) and token audience. |
| `functions_shared_maps.py` | The admin configuration, who a call acts for (`resolve_map_actor`), SimpleChat's token for the map server, and `MapServerClient`. |
| `functions_shared_map_action.py` | The shared map functions, mixed into the Azure Maps action, and their change card results. |
| `semantic_kernel_plugins/azure_maps_openlayers_plugin.py` | Offers the shared map functions or `create_map_visualization`, by the action's map source. |
| `route_backend_shared_maps.py` | The browser routes listed above. |
| `route_frontend_shared_maps.py`, `templates/shared_map_viewer.html`, `static/js/shared-map-viewer.js` | The classic full-page viewer at `/maps/<map_id>`. |
| `static/js/chat/chat-inline-maps.js` | The classic change card. |
| `v2_ui/src/lib/sharedMaps.ts`, `v2_ui/src/stores/sharedMapStore.ts` | Reading change cards and snapshots, and the panel's state. |
| `v2_ui/src/components/chat/SharedMapChangeCard.tsx`, `SharedMapPanel.tsx`, `mapPopup.ts` | The V2 change card, the live map panel and header button, and the text-only popup shared with inline maps. |

### Who a map belongs to

A map takes the scope of the conversation it's opened in. A group collaboration conversation gives the group's scope,
where Owners, Admins and Document Managers can change the map and other members can view it. Every other conversation
gives the person's own scope. SimpleChat checks that the person can open the conversation before every call, and the map
server checks the scope again.

### As built compared with the design

- The live panel replays by version. Replay by time observed, and comparing what one phase added with the one before,
  are left for later.
- The header's map button shows a badge with the number of maps when a conversation has more than one.
- Agents link maps to the conversation they run in. A workflow run that creates a conversation passes that
  conversation to `open_map`.

## Testing and validation

- **Map server.** `functional_tests/test_map_server_api.py` and `functional_tests/test_map_server_storage_tiles_events.py`
  (and `test_map_server_layers.py` for imagery layers and basemaps) cover validation, duplicates, versioning, as-of reconstruction, access checks, the REST contract, the Cosmos batch and
  query shapes, tiles and live events. A concurrency test shows that several writers on one map never skip or repeat a
  version.
- **SimpleChat.** `functional_tests/test_shared_map_server_integration.py` runs the shared map functions against the
  map server engine in memory, checks the settings validation, the scope rules and the route decorators, and checks
  that the change cards, the panel and the classic viewer write action output only as text.
  `functional_tests/test_v2_shared_map_logic.mjs` runs the V2 reading logic in Node.
- **Docs.** The documentation coverage and site quality tests.

## Alternatives considered

- **Built into SimpleChat.** Simpler to secure and deploy. Not chosen (decision 1): a separate service can serve other
  clients later without moving the data.
- **Only the generic MCP action.** It can't carry the user or group, and can't return a structured change card. Not
  chosen.
- **Browser talks to the map server directly.** It would remove a proxy hop, but needs public ingress or private DNS for
  every user, CORS, a CSP change (`frame-src` is `'self' blob:` today), and a second token flow. Not chosen.
- **PostGIS for storage.** It has richer spatial queries, but adds a database type that deployments don't run today.
  Cosmos supports the bounding-box and point queries needed, with spatial indexing if they're needed later.

## Open questions

None. Decisions 5 to 10 settled the review questions.

## Related

- [Azure Maps OpenLayers action reference](../../reference/actions/azure-maps-openlayers.md)
- [MCP action reference](../../reference/actions/mcp.md)
- [Simple Chat action reference](../../reference/actions/simplechat.md)
- [V2 inline media and agent-posted messages](V2_INLINE_MEDIA_AND_AGENT_MESSAGES.md)
