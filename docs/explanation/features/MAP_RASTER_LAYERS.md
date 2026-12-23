# Map raster layers

Implemented in version: **1.0.368** (the layer contract and the shared map server's part) **1.0.378** (tiles),
**1.0.385** (agent functions), **1.0.407** (the layers drawer in V2) and **1.0.429** (comparing two layers in V2).

GitHub issues: [#2268](https://github.com/microsoft/simplechat/issues/2268) and
[#2274](https://github.com/microsoft/simplechat/issues/2274), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264).

Dependencies: the [shared map server](SHARED_MAP_SERVER_DESIGN.md), version `0.4.0` or later, and the
[Planetary Computer action](PLANETARY_COMPUTER_ACTION.md), whose scenes and render presets a layer names.

## Overview

A raster layer puts imagery, such as a satellite scene, a vegetation index or a land cover map, between a map's
basemap and its features. The feature is built in steps:

| Part | State |
|---|---|
| The layer contract, and layers in the shared map server's versions | Built in 1.0.368 |
| The tile route, and the token that lets a browser load a layer's tiles | Built in 1.0.378 |
| Agent functions that add, change and remove layers | Built in 1.0.385 |
| The layers drawer, and layers on maps, in V2 | Built in 1.0.407 |
| Comparing two layers, and the strip of dates, in V2 | Built in 1.0.429 |
| Layers in the classic interface | Not built yet |

**The classic interface doesn't draw layers yet.** With the setting on, people who use it see the map without its imagery.

## How a layer is described

A layer never holds an address. It names the action that found the scene, the collection, the scene and a render preset,
each as an id that can't contain `:` or `/`. SimpleChat builds the address from those ids when it draws the layer.

```mermaid
flowchart LR
    A[Agent adds a scene] --> C{Layer contract}
    C -->|an unknown field, an address,<br>or a value out of range| R[Refused with a message<br>naming the field]
    C -->|accepted| M[Shared map server]
    M --> V[New map version<br>and a change in the log]
    V --> S[Snapshot of any version:<br>basemap, layers, features]
```

```json
{
  "id": "L-0001",
  "kind": "raster",
  "title": "Sentinel-2, 24 Aug 2026",
  "source": {
    "type": "planetary_computer",
    "action_id": "5b1f0c1e",
    "action_scope": "global",
    "collection": "sentinel-2-l2a",
    "item": "S2C_MSIL2A_20260824T185911_R013_T10TET",
    "render": "natural_colour"
  },
  "acquired_at": "2026-08-24T18:59:11Z",
  "bounds": [-123.0, 46.86, -121.53, 47.85],
  "min_zoom": 6,
  "max_zoom": 14,
  "opacity": 1,
  "visible": true,
  "order": 1,
  "attribution": "Contains modified Copernicus Sentinel data",
  "legend": null
}
```

| Field | Rule |
|---|---|
| `title`, `attribution` | Plain text, up to 160 and 200 characters. Always shown as text, never as markup or a link. |
| `source.type` | `planetary_computer` or `geocatalog`. `uploaded_raster` is reserved for uploaded GeoTIFFs and refused until they can be drawn. |
| `source.action_id`, `action_scope`, `action_owner_id` | The action the scene came from. A `group` or `personal` action also needs its owner's id, because it can't be found without it. A `global` action has none. |
| `source.item` or `source.items` | One scene, or a mosaic of 2 to 10 different scenes. |
| `acquired_at`, or `acquired_from` with `acquired_to` | One moment, or a range, stored in UTC. A mosaic has a range. A single scene can have one too, such as a land cover map of a year. Undated data has neither. |
| `bounds` | `[west, south, east, north]` in degrees. It can't cross the 180° line. |
| `min_zoom`, `max_zoom` | 0 to 22. |
| `opacity`, `visible`, `order` | 0 to 1, yes or no, and 0 to 9999, highest on top. A new layer goes on top unless it says otherwise. |
| `legend` | None, a `ramp` of 2 to 16 color stops with a range and unit, or 1 to 64 named `classes`. Colors are six-digit hex. |

Unknown fields are refused, not dropped. After a layer is added, only its `title`, `opacity`, `visible` and `order` can
change: the rest describe the picture itself.

A snapshot adds `created_version`, `updated_version` and `added_by` to each layer.

### One contract, several readers

`map_layer_contract.py` exists with the same content in SimpleChat and in the map server, because the two deploy
separately. A test fails when the copies differ. `functional_tests/test_support/map_layer_contract_cases.json` lists
layers every reader must accept or refuse. The V2 reader, `mapLayers.ts`, is tested against the same list, so a layer the
server would refuse isn't drawn.

## How an agent adds imagery

The imagery action finds the picture. The map action changes the map. A small reference passes between them.

```mermaid
sequenceDiagram
    participant G as Agent
    participant P as Imagery action
    participant A as Map action
    participant C as Imagery catalog
    participant M as Map
    G->>P: prepare_map_layer (collection, scenes, view)
    P->>C: Read the scenes
    P-->>G: Reference, dates, bounds, legend
    G->>A: add_map_layer (reference)
    A->>A: May this person use that imagery action?
    A->>C: Read the scenes again
    A->>M: Layer built from the catalog's answer
    M-->>G: Change card, new version
```

A reference holds the action, the collection, the scene ids, the view and a title. Dates, bounds, legend and
attribution aren't in it: the map action reads them from the catalog again. A reference that an agent changed or made up
gets no further than one the person could have asked for.

| Function | Action | What it does |
|---|---|---|
| `prepare_map_layer` | Planetary Computer | Checks 1 to 10 scenes and a view, and returns the reference. Several scenes make one mosaic. It changes no map. |
| `add_map_layer`, `update_map_layer`, `remove_map_layer` | Azure Maps, shared map | Change the map's layers. Each makes one version and one change card. |
| `set_basemap` | Azure Maps, shared map | Sets the map's background to one the map server offers. |
| `compare_map_layers` | Azure Maps, shared map | Opens two of the map's layers side by side. It changes nothing on the map. |
| `create_map_visualization` with `layers_json` | Azure Maps, map in a reply | Draws up to 8 layers under the features. |
| `create_map_visualization` with `compare_json` | Azure Maps, map in a reply | Opens the map comparing two of those layers, named by their place in the list: `{"left": 1, "right": 2}`. |

`get_map_summary` lists a map's layers. The layer functions are offered only while imagery layers are on. `set_basemap`
doesn't depend on that setting.

### Maps in a saved reply

A map in a reply is stored with its layers and their tokens. When someone reads the message later, SimpleChat makes each
layer a new token for that person from the stored one, even if it has expired. The stored token proves that SimpleChat put
the layer there. Map data typed into the text of a message never gets a new token.

## The layers drawer

In V2, a shared map and a map in an answer both have a **Layers** button in the header. Its badge counts the map's
imagery layers. The drawer it opens is the same in both places.

![The layers drawer beside a shared map, with three imagery layers, a phase and two legends](../../images/map-layers/layers-drawer.png)

| Section | What it does |
|---|---|
| Background | Road, Satellite or None: the basemaps the map server offers, and the map's own. |
| Imagery | The layers, top one first, each with its date or range. Show or hide one, set its opacity, or zoom to it. |
| Phases | A shared map's phases, to show or hide. Before 1.0.407 these were in the **Map** tab. |
| Legend | The color ramp or classes of each layer that's shown, then the feature categories. Layers with the same legend share one entry. |

![A map in an answer with its layers drawer open](../../images/map-layers/inline-map-layers.png)

- **Only the reader sees a change.** Nothing in the drawer writes to the map or makes a version. To change the map for
  everyone, ask an agent.
- **What is remembered.** On a shared map, the background, hidden layers and opacity stay in that browser, for that person
  and map, for the last 50 maps. Only what differs from the map is kept, so the rest follows the map when it changes.
  Hidden phases last until the map is closed, and choices on a map in an answer until the page is left. **Reset to map
  defaults** clears them all.
- **When a layer can't be drawn**, the drawer says why beside it, with **Try again**. The rest of the map keeps drawing.
- **When a token ends**, the map is read again once and the layer carries on with its new token. If a new token doesn't
  work either, the drawer says to reload the page.
- **Where it sits.** Beside the map in full screen, over its right side everywhere else. Escape closes it and returns to
  the button.
- The imagery's attribution is shown on the map while the layer is.

![A layer whose tiles failed, with the reason and Try again](../../images/map-layers/layers-drawer-problem.png)

## Comparing two layers

Turn on **Compare** to put two imagery layers on either side of a divider, such as the same place before and after a date.
Places, routes and areas stay on top of both sides.

![A shared map comparing June on the left with August on the right, with the strip of dates below](../../images/map-layers/compare.png)

| Part | What it does |
|---|---|
| **Compare** | In the date strip and in the Layers drawer. It needs two layers that can be drawn. It starts with the oldest on the left and the newest on the right. |
| Divider | Drag it, or focus it and use the arrow keys. Shift with an arrow, Page Up and Page Down move it further, and Home and End go to the edges. |
| Labels | Each side's date and title. The legend is shown once when both layers share it, and under each label when they don't. |
| Left and Right in the drawer | Choose either side's layer. A layer without a date can be chosen here. |

### The strip of dates

A shared map with two or more dated layers shows their dates below it, oldest first. Each has a small picture of the middle
of the map, which is one tile. That tile is loaded for hidden layers too, and counts toward the person's tile limit. The pictures wait
until the map has settled on its first view, so none is loaded for a view nobody chose.

| | Choosing a date | **Set left**, or Shift and choosing |
|---|---|---|
| Not comparing | Shows that layer alone | |
| Comparing | Puts it on the right side | Puts it on the left side |

Choosing the layer that's on the other side swaps the two. The strip only lists layers on the map. In a conversation,
**Find more dates** writes a request in the message box for an agent to search. Nothing is sent until the person sends it.
It's shown to people who can change the map.

### From an agent

![A reply that compared two layers, and the map it opened](../../images/map-layers/compare-chat.png)

A reply that used `compare_map_layers` has **Open comparison**, which opens the map at that version with those two layers. A
map inside an answer opens comparing when the agent asked for it, or when it has exactly two layers with different dates.
It has the divider and the drawer, and no strip.

![A map inside an answer comparing two dates](../../images/map-layers/compare-inline.png)

### What is kept

```mermaid
stateDiagram-v2
    state "The reader's own layers" as own
    state "Comparing two layers" as comparing
    [*] --> own
    [*] --> comparing: Open comparison
    own --> comparing: Compare
    comparing --> own: Compare again
    comparing --> own: Reset to map defaults
```

- **Leaving compare** brings back the layers that were shown before it. Nothing about them changes while it's on.
- On a shared map, the two layers and the divider's place are remembered in that browser with the reader's other choices.
  A comparison opened from a reply isn't remembered until the reader changes it.
- **At another version of the map**, a layer that wasn't there yet is replaced by the closest date while that version is
  shown. With fewer than two layers there's nothing to compare, and the map is shown as usual.

An admin can turn it off with **Allow Comparing Imagery Layers**. It is on by default.

## Layers and map versions

- Adding, changing or removing a layer each makes one new map version and one entry in the map's change log, like a
  feature does. The entry lists the layers in `layers_added`, `layers_updated` and `layers_removed`.
- The map as of an earlier version shows the layers it had then, with the opacity, order and visibility they had then. A
  layer removed later is still there.
- Adding a picture that's already on the map returns the layer that's there and makes no new version.
- A map holds up to 8 layers at a time. Removed layers don't count.
- The basemap has a history too, so an earlier version shows its own basemap.
- When a map has layers and no features, it opens centered on the imagery.

The map server stores the record only. It never fetches imagery.

## Basemaps

A map's basemap is one the map server offers: `microsoft.base.road` and `microsoft.imagery` by default, or `none` for a
black background. The map server refuses to set or fetch any other, and a map that has one from before is shown with the
default. Change the list with `MAP_SERVER_ALLOWED_BASEMAPS`.

## Tiles

A browser never contacts an imagery catalog. It asks SimpleChat for each tile and sends a token and three numbers.

```mermaid
sequenceDiagram
    participant B as Browser
    participant S as SimpleChat
    participant M as Shared map server
    participant C as Imagery catalog
    B->>S: Open a map
    S->>S: May this person open it?
    S->>M: Read the map
    M-->>S: Layers as ids
    S-->>B: Layers, each with a tile token
    B->>S: GET /api/map-layers/tile?token&z&x&y
    S->>S: Token current and theirs? Action still on?
    S->>C: Tile address built from the ids
    C-->>S: Picture
    S-->>B: Picture, or a clear tile
```

- **The token** is encrypted, lasts 30 minutes and works only for the person it was made for. SimpleChat makes it when
  it answers with a map, after checking that the person may open that map. It holds the layer's ids, bounds and zoom range.
- **Who sees a layer.** Anyone who can open the map, including someone it was shared with, while the action that added
  the layer still exists, is on, and still allows that collection and preset. An action is read again after a minute, so
  turning one off stops its layers within a minute. Someone who loses access to a map can load its tiles until their
  token ends.
- **Drawing parameters** come from SimpleChat's own presets, or from the view the catalog publishes. A published view
  that asks for anything outside a fixed list of parameters isn't drawn.
- **Outside a layer** a tile is clear. SimpleChat doesn't ask the catalog for a tile outside the layer's bounds or zoom range.
- **A mosaic** is drawn from its listed scene ids. SimpleChat reads each scene's tile and combines them, with the first
  listed scene on top. No mosaic is registered and nothing is saved on the catalog. A mosaic tile can take one
  request per scene, and stops when the tile is full. A GeoCatalog can also combine listed scenes itself in one request,
  but with the two scenes tried it put the newest on top whatever order they were listed in. SimpleChat doesn't use that
  route, so the listed order always decides.
- **Limits.** Each worker process keeps up to 2,000 recent tiles or 64 MB for an hour, runs up to 8 catalog requests at a
  time, and counts how many tiles it fetched for each person. A tile it already has doesn't count.
- **Logs** name the catalog, the collection and the outcome. They hold no token, place, scene or tile number.

| Answer | When |
|---|---|
| 200 | The tile as WebP, clear where there's no picture. The browser keeps it for an hour. |
| 401 `token_expired` | The token ended. Reading the map again gives a new one. |
| 403 `token_invalid` | The token was changed, or was made for someone else. |
| 404 `layers_off`, `layer_unavailable` | Imagery layers are off, or the action behind the layer can't be used any more. |
| 429 `too_many_tiles` | The person reached the limit. `Retry-After` says when to try again. |
| 502, 503 | The catalog failed or is busy, or too much imagery is loading. |

### Settings

In **Admin Settings**, **Actions**, **Imagery Layers on Maps**:

| Setting | Default | Purpose |
|---|---|---|
| `enable_map_raster_layers` | Off | Serves tiles and gives out tokens. Planetary Computer actions must be on too. |
| `enable_map_compare` | On | Compare, the divider and `compare_map_layers`. Needs the setting above. The strip of dates stays. |
| `map_layer_tile_limit_per_user` | 600 | Tiles fetched from a catalog for one person in the window. |
| `map_layer_tile_limit_window_seconds` | 300 | The window. |

## Map server API

| Method and path | Purpose |
|---|---|
| `POST /v1/maps/{id}/layers` | Add a layer, sent as `layer`. |
| `GET /v1/maps/{id}/layers` | The layers on the map now, from the bottom one up. |
| `PATCH /v1/maps/{id}/layers/{layer_id}` | Change a layer, sent as `changes`, with an optional `expected_revision`. |
| `POST /v1/maps/{id}/layers/{layer_id}:remove` | Remove a layer from this version on, with a reason. |

`GET /v1/maps/{id}/snapshot` also returns `layers` and `basemaps`. A layer that breaks the contract answers 400
`invalid_layer`, and a full map answers 409 `too_many_layers`. Access follows the map's own rules.

| Variable | Purpose |
|---|---|
| `MAP_SERVER_ALLOWED_BASEMAPS` | Azure Maps tileset IDs separated by commas. Defaults to `microsoft.base.road,microsoft.imagery`. The default basemap is always offered. |
| `MAP_SERVER_MAX_LAYERS` | Layers per map, 1 to 32. Defaults to 8. |

## Files

| Path | What it holds |
|---|---|
| `application/single_app/map_layer_contract.py`, `application/external_apps/map_server/mapserver/map_layer_contract.py` | The contract. |
| `mapserver/engine.py`, `store.py`, `cosmos_store.py` | Layers as `layer` and `layer_rev` items beside the map's features. |
| `application/single_app/functions_map_layer_builder.py` | Makes a layer from a reference, or from an imagery action's scenes. |
| `application/single_app/functions_map_layer_tokens.py` | Makes, reads and renews tile tokens. |
| `application/single_app/functions_map_layers.py`, `route_backend_map_layers.py` | Checks, limits, the tile cache and the tile route. |
| `functions_shared_map_action.py`, `azure_maps_openlayers_plugin.py`, `planetary_computer_plugin.py` | The agent functions. |
| `application/single_app/functions_planetary_computer.py` | Reads one scene's tile from either catalog. |
| `application/v2_ui/src/lib/mapLayers.ts`, `mapLayerPreferences.ts` | The browser's reader of a layer, its dates and legends, and a reader's saved choices. |
| `application/v2_ui/src/components/chat/mapImagery.ts`, `useMapLayers.ts`, `MapLayersDrawer.tsx` | Drawing the tiles, the choices in use, and the drawer. Used by `SharedMapPanel.tsx` and `InlineMapCard.tsx`. |
| `application/v2_ui/src/lib/mapCompare.ts`, `components/chat/MapSwipe.tsx`, `MapDateStrip.tsx` | Which layers are compared and in what order, the divider with its labels, and the strip of dates. |
| `application/single_app/functions_shared_maps.py` | The client's layer calls. It checks a layer before it sends it. |

## Testing and validation

- `functional_tests/test_map_layer_contract.py`: every case in the shared list, defaults, and that no id can hold an
  address.
- `functional_tests/test_map_server_layers.py`: versions, as-of reads, the limit, repeated and simultaneous writes,
  access, basemaps, and maps from before layers.
- `functional_tests/test_map_layer_functions.py`: building a layer, who may use a reference, changes to a shared map, and
  tokens in replies and saved messages.
- `functional_tests/test_map_layer_tiles.py`: tokens, the action behind a layer, catalog addresses, mosaics, limits and
  what is passed on when a catalog fails.
- `functional_tests/test_shared_map_server_integration.py`: a layer sent by SimpleChat's client comes back unchanged.

- `functional_tests/test_v2_map_layers_logic.mjs`: the browser's reader on every case in the shared list, dates, legends,
  saved choices, and what happens when a token ends.
- `ui_tests/test_v2_shared_map_layers_drawer.py` and `ui_tests/test_v2_inline_map_layers.py`: the drawer in Chromium on both
  kinds of map, with synthetic tiles.

- `functional_tests/test_map_compare.py` and `test_v2_map_compare_logic.mjs`: the agent function, the setting, the pair a map
  in an answer opens with, date order, what stands in for a missing layer, and what is kept.
- `ui_tests/test_v2_map_compare.py` and `ui_tests/test_v2_map_compare_chat.py`: the colors drawn on each side of the divider,
  dragging, the keyboard, the strip, leaving compare, a phone's width, and opening a comparison from a reply.

## Known limitations

- Compare shows two layers at a time. It doesn't play through dates or measure what changed.
- Compare is in the V2 interface only. The classic interface doesn't draw layers yet.

- The drawer was tested with synthetic tiles. It hasn't been run against a live catalog or a deployed SimpleChat yet.
- A map in an answer whose result isn't stored separately can't get a new token by itself. After 30 minutes its imagery
  needs the page reloaded.

- Imagery that crosses the 180° line can't be a layer.
- The tile limit is counted in each worker process, so with several workers a person can load more than the number set.
- Mosaics of scenes that sit side by side haven't been checked on a live GeoCatalog. The two test scenes cover the same
  area.
- Single scenes and small mosaics were drawn from a live GeoCatalog and from the public catalog on 2026-12-22, with
  read-only requests. SimpleChat's managed identity wasn't part of that check: it used a signed-in person's access.
