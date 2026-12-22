# Map raster layers

Implemented in version: **1.0.367** (the layer contract and the shared map server's part).

GitHub issues: [#2268](https://github.com/microsoft/simplechat/issues/2268), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264).

Dependencies: the [shared map server](SHARED_MAP_SERVER_DESIGN.md), version `0.4.0` or later, and the
[Planetary Computer action](PLANETARY_COMPUTER_ACTION.md), whose scenes and render presets a layer names.

## Overview

A raster layer puts imagery, such as a satellite scene, a vegetation index or a land cover map, between a map's
basemap and its features. The feature is built in steps:

| Part | State |
|---|---|
| The layer contract, and layers in the shared map server's versions | Built in 1.0.367 |
| The tile route, and the token that lets a browser load a layer's tiles | Not built yet |
| Agent functions that add, change and remove layers | Not built yet |
| The layers drawer in V2, and layers in the classic interface | Not built yet |

**Nothing changes for people or agents yet.** The map server can hold layers, and SimpleChat's client can write
them, but no agent function calls it and no map draws them.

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
layers every reader must accept or refuse, and the browser's readers will be tested against the same list.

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
| `application/single_app/functions_shared_maps.py` | The client's layer calls. It checks a layer before it sends it. |

## Testing and validation

- `functional_tests/test_map_layer_contract.py`: every case in the shared list, defaults, and that no id can hold an
  address.
- `functional_tests/test_map_server_layers.py`: versions, as-of reads, the limit, repeated and simultaneous writes,
  access, basemaps, and maps from before layers.
- `functional_tests/test_shared_map_server_integration.py`: a layer sent by SimpleChat's client comes back unchanged.

## Known limitations

- Imagery that crosses the 180° line can't be a layer.
- GeoCatalog layers follow the same contract, but none has been drawn from a live GeoCatalog.
