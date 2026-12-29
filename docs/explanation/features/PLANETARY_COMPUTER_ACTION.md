# Planetary Computer Action

## Overview

A built-in action type that searches Earth-observation catalogs, describes what it finds, and lists the scenes in chat. It
is the first imagery source for raster layers on maps (microsoft/simplechat#2268).

- **Implemented in version:** 1.0.364
- **Issue:** microsoft/simplechat#2267, part of microsoft/simplechat#2264
- **Dependencies:** none added. Requests use `requests` through the guarded action transport; a GeoCatalog uses `azure-identity`.
- **Off by default:** `enable_planetary_computer_action`

This version holds the action type, both catalog sources, `list_collections`, `describe_collection`, `search_scenes`,
`describe_scene`, the render preset definitions and the scene list. Since **1.0.460**, `prepare_map_layer` prepares a scene
or a mosaic for a map ([Map raster layers](MAP_RASTER_LAYERS.md)). Pixel values and area statistics come later.

## How a call flows

```mermaid
flowchart LR
    Agent["Agent calls search_scenes"] --> Plugin["planetary_computer_plugin<br/>switch on? collection allowed?"]
    Plugin --> Checks["functions_planetary_computer<br/>check area, dates, filters, limit"]
    Checks --> Client["CatalogClient<br/>fixed host and path"]
    Client --> Guard["Guarded session<br/>address checks, no redirect, size and time limits"]
    Guard --> Public["Public data catalog<br/>no sign-in"]
    Guard --> Geo["GeoCatalog<br/>managed identity token"]
    Public --> Normalize["Copy named fields<br/>no address, token or tiler parameter"]
    Geo --> Normalize
    Normalize --> Card["Scene list in chat"]
    Normalize --> Agent
```

## Technical specifications

| File | Role |
| --- | --- |
| `planetary_computer_settings.py` | The two sources, configuration checks, the switch and the scope rule |
| `functions_planetary_computer.py` | Input checks, presets, normalization, the client |
| `semantic_kernel_plugins/planetary_computer_plugin.py` | The functions |
| `static/json/schemas/planetary_computer.definition.json`, `planetary_computer_plugin.additional_settings.schema.json` | Sign-in types and additional fields |
| `route_backend_plugins.py` | Defaults on save, the switch and scope checks, `POST /api/plugins/test-planetary-computer-connection` |
| `functions_action_catalog.py`, `semantic_kernel_loader.py` | A turned-off action is neither offered to a plan nor loaded |
| `SceneResultsCard.tsx`, `sceneResults.ts` | The scene list in the V2 chat |

### Requests

- The host is `planetarycomputer.microsoft.com` or the action's GeoCatalog, which must end in `.geocatalog.spatio.azure.com`
  or `.geocatalog.spatio.azure.us`. The path is built in code from checked ids. No address in a reply is requested,
  including asset links, `next` links and TileJSON.
- 5 seconds to connect, 20 seconds between reads, 45 seconds in all, no redirect. Replies are capped: 4 MB for the
  collection list, 2 MB for a search, 1 MB for an item or a collection, 256 KB for render options.
- A search is one page of up to 50 scenes. The limit is the lower of the action's and the admin's.
- An area is a bounding box or a Point, Polygon or MultiPolygon of up to 500 positions. A filter is a property, one of
  `eq`, `lt`, `lte`, `gt`, `gte`, `in`, and a value. Raw CQL is not accepted.
- What a catalog says about its collections is kept in memory for 15 minutes. Scenes and areas are not cached.

### Render presets

A preset is defined in `RENDER_PRESETS` with its tiler parameters and legend. An answer carries its name, meaning and
legend, never its parameters. Adding a preset is a code change with a test. A GeoCatalog's presets are the render options
configured on the collection there.

The natural colour, shortwave infrared, NDVI and land cover presets use the parameters the catalog publishes. The catalog
does not publish a burn index: `nbr` is `(B8A-B12)/(B8A+B12)` for Sentinel-2 and `(nir08-swir22)/(nir08+swir22)` for
Landsat, drawn from red (low) to green (high).

### Logging

Each request logs its operation, source, collection id, HTTP status, outcome and duration. `search_scenes`
is recorded with `plugin_function_logger(..., log_content=False)`, so the log and the console hold neither its arguments nor
its error text. The values stay in the conversation's record of the call.

## Endpoints confirmed

Checked on 2026-12-21, and the rows marked with a later date then.

| Endpoint | How it was confirmed |
| --- | --- |
| Public STAC: `GET /api/stac/v1/collections`, `/collections/{id}`, `/collections/{id}/items/{item}`, `POST /search` | Called |
| Public render options: `GET /api/data/v1/mosaic/info?collection=` | Called |
| Public preview, point value and TileJSON: `/api/data/v1/item/preview.png`, `/item/point/{lon},{lat}`, `/item/tilejson.json` | Called; not used in this version |
| Public class legend: `GET /api/data/v1/legend/classmap/{name}` | Called; the colours are in code |
| Public mosaic registration and area statistics | Not called |
| Public scene tiles: `/api/data/v1/collections/{collection}/items/{item}/tiles/WebMercatorQuad/{z}/{x}/{y}@1x.webp` | Called on 2026-12-22 |
| GeoCatalog STAC under `/stac`, `api-version=2026-04-15`, render options at `/collections/{id}/configurations/render-options` | Called on 2026-12-22 |
| GeoCatalog scene tiles: `/data/collections/{collection}/items/{item}/tiles/WebMercatorQuad/{z}/{x}/{y}@1x.webp` | Called on 2026-12-22 |
| The same GeoCatalog tiles under `/data/mosaic/collections/{collection}/items/{item}/...` | Called on 2026-12-23; a tile of the same size. Not used |
| GeoCatalog mosaic from listed scenes, nothing saved: `/data/mosaic/collections/{collection}/tiles/WebMercatorQuad/{z}/{x}/{y}@1x.webp?ids={id},{id}` | Called on 2026-12-23. With the two scenes tried, the newest is on top whatever the order of `ids`. SimpleChat's own mosaics put the first listed scene on top. `sortby=+datetime` puts the oldest on top. 404 when no scene matches. Not used |
| GeoCatalog mosaic registration: `POST /data/mosaic/register` with `collections` and `ids`, answering `searchid`; tiles under `/data/mosaic/searches/{searchid}/tiles/...` | Published reference only; never called and not used. The reference lists no way to delete a registration |
| GeoCatalog token scope `https://geocatalog.spatio.azure.com/.default` | Used on 2026-12-22 |
| GeoCatalog token scope in Azure Government, `https://geocatalog.spatio.azure.us/.default` | Published reference only |

Both catalogs answer 424 for a tile outside the scene. A GeoCatalog publishes a view's options unencoded, so the `+` in an
expression such as `(B08-B04)/(B08+B04)` has to be encoded before it is sent. [Map raster layers](MAP_RASTER_LAYERS.md)
describes how SimpleChat serves these tiles.

## Usage

See the [action reference](../../reference/actions/planetary-computer.md) and
[Set up imagery search](../../guides/set-up-imagery-search.md).

## Testing and validation

- `functional_tests/test_planetary_computer_plugin.py`: requests, input checks, limits, normalization from recorded
  replies, hosts, tokens, presets, logging.
- `functional_tests/test_planetary_computer_connection.py`, `test_planetary_computer_admin_switch.py`,
  `test_planetary_computer_search_logging.py`, `test_v2_scene_results_logic.mjs`.
- `ui_tests/test_classic_modern_only_actions.py`: the classic wizard leaves the action to the V2 interface.

### Known limitations

- The action is set up and changed in the V2 interface only, and so are its admin settings. The scene list shows there too.
- The automated tests use recorded replies. Requests to a live GeoCatalog were checked by hand in the commercial cloud
  only, with a signed-in person's access rather than SimpleChat's managed identity.
- The catalog publishes no request limit. A 429 reply is reported to the agent and not retried.
- An area that crosses the 180 degree line must be searched as two boxes.
