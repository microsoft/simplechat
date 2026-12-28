# Map data layers

Implemented in version: **1.0.465**, with map server `0.11.0`. Files an agent saved: **1.0.484**, with map server `0.14.0`.

GitHub issues: [#2273](https://github.com/microsoft/simplechat/issues/2273), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264).

Dependencies: **Enhanced Citations**, which keeps the features of an uploaded map file
([Geospatial calculations](GEOSPATIAL_CALCULATIONS_AND_EXPORT.md)), an
[Azure Maps action](https://github.com/microsoft/simplechat/blob/main/docs/reference/actions/azure-maps-openlayers.md), and, for shared maps, the
[shared map server](SHARED_MAP_SERVER_DESIGN.md) `0.11.0` or later (`0.14.0` for files an agent saved).

## Overview

A data layer draws every feature of an uploaded map file on a map, as it is in the file, colored by a property and with a
legend. The agent names the file and how to color it. The coordinates go from the file to the browser and never through a
model, so a file of thousands of parcels is drawn whole and nothing is copied wrongly.

The file can also be one an agent saved in the conversation from what it computed, such as a grid of cells with a risk score.
See [Results an agent computed](#results-an-agent-computed).

![A shared map with a layer of parcels colored by priority, trails, imagery and a legend](../../images/map-layers/data-layers-tab.png)

### Data layers and map features

```mermaid
flowchart LR
    subgraph Said["What the agent says"]
        A["add_to_map<br/>points, paths, areas"] --> F["Map features<br/>text, source, phase,<br/>kept in the map"]
    end
    subgraph File["What the file says"]
        D["add_document_features_to_map<br/>file, layer, style"] --> L["Data layer<br/>a record of the file<br/>and its colors"]
    end
    F --> M["One map"]
    L --> M
```

| | Map features | Data layer |
|---|---|---|
| Comes from | What the agent wrote | A file, uploaded or saved in the conversation |
| Holds coordinates in the map | Yes | No, only which file and layer |
| Limit | 10,000 on a map | 100,000 in a layer, 8 data layers on a map |
| Changed one by one | Yes | No, only the layer's title, colors, labels, opacity and place in the order |
| When the file is deleted | Stays | The layer stays in the list and says the file is no longer available |

**Only the V2 interface draws layers.**

## What agents can do

| Function | Action | What it does |
|---|---|---|
| `add_document_features_to_map` | Azure Maps, shared map | Adds one layer of a file, with a title, a style and the property that names each feature. |
| `update_map_layer` | Azure Maps, shared map | Changes the title, style, label property, opacity, visibility or order. |
| `remove_map_layer` | Azure Maps, shared map | Takes the layer off from this version on. |
| `create_map_visualization` with `data_layers_json` | Azure Maps, map in a reply | Draws layers of files under the features of a map in an answer. |

They're offered while **Draw Uploaded Map Files on Maps** and **Enhanced Citations** are both on. Every change to a layer is
one version of the map, so an earlier version shows the colors it had then.

### Colors

A style can be as little as `{"color_by": "priority"}`. SimpleChat looks at what the file holds and picks the rest.

| The property holds | What is drawn | Legend |
|---|---|---|
| Up to 12 different values of text, or yes and no | One color for each value | The values, and **Other or none** |
| Numbers | A ramp from the smallest to the largest | The ramp with its range and unit, and **No number** |
| More than 12 different values | Refused, with the values listed, so the agent names the ones that matter | |

```json
{
  "color": "#185fa5",
  "fill_opacity": 0.25,
  "line_width": 2,
  "color_by": {"property": "Risk score", "ramp": "yellow_red", "min": 0, "max": 100, "unit": "points"}
}
```

- Ramps are `yellow_red`, `blue`, `viridis` and `purple_green`. Colors chosen by the agent are six-digit hex.
- A property or value the file doesn't have is refused, and the message lists what it does have. Nothing is drawn in a color
  that means nothing.
- Values are matched exactly: `High`, `high` and `HIGH` are three values, and `1` isn't `"1"`.
- A number past the ends of a range takes the color of that end.

![A layer colored by a number, with its ramp in the legend](../../images/map-layers/data-layers-by-number.png)

## Results an agent computed

From 1.0.484 an agent can save shapes it computed as a GeoJSON file and draw that file as a data layer, colored by one of its
properties.

```mermaid
flowchart LR
    C["Computed cells<br/>shape, score"] --> G["create_geojson_file<br/>Geospatial action"]
    G --> F["GeoJSON file in the<br/>conversation, under the answer"]
    G -- "file_id" --> D["add_document_features_to_map<br/>file_id, color by score"]
    D --> L["Data layer<br/>with a legend"]
    F -- "features, when the<br/>map is opened" --> L
```

- `create_geojson_file` returns a `file_id`. `add_document_features_to_map` and `data_layers_json` take it in place of
  `document_id`, and everything else about the layer is the same.
- The agent needs a **Geospatial** action and an **Azure Maps** action.
- The file is found only in the conversation the agent is working in, and only if the person it works for can open it there.
  Anyone who can open the map then sees the layer.
- Only GeoJSON files saved by an action can be drawn this way, up to 16 MB. A new file holds up to 2,000 features.
- When the file or its conversation is deleted, the layer stays in the list and says the file is no longer available. For a
  map that should outlast the conversation, save the file to a workspace and draw it from there.

## In the Layers tab

**Data layers** is a section of its own above **Imagery** in the
[**Layers** tab](MAP_RASTER_LAYERS.md#the-layers-tab) of a shared map, and under a map in an answer. Each layer has its feature count, a switch, opacity and zoom. Selecting a feature shows its label, the layer, and up to 12 of its
properties as plain text.

![A feature's properties in a popup, shown as text](../../images/map-layers/data-layer-popup.png)

A layer with more than one answer can hold is loaded for the part of the map on screen. When that still holds too much,
nothing is drawn and the list says **Zoom in to see this layer.** Shapes are never thinned or simplified.

![The Layers tab, where one data layer says to zoom in](../../images/map-layers/data-layers-zoom-in.png)

## How features reach the browser

```mermaid
sequenceDiagram
    participant G as Agent
    participant S as SimpleChat
    participant M as Shared map server
    participant K as Kept features of the file
    participant B as Browser
    G->>S: add_document_features_to_map
    S->>S: May this person read the file?
    S->>K: Properties, counts, extent
    S->>M: The layer's record, with no features
    B->>S: Open the map
    S-->>B: Layers, each with a token
    B->>S: GET /api/map-layers/features?token&bbox
    S->>S: Token current and theirs? File there and not held?
    S->>K: Features near the box
    S-->>B: GeoJSON
```

- **Who sees a layer.** Anyone who can open the map. The person who adds the layer must be able to read the file, and that's
  checked when it's added and when its colors or labels change. A person's own file added to a shared conversation's map is
  therefore shown to everyone in that conversation. A file an agent saved is shown the same way wherever the map is opened.
- **When it stops.** At once when the file is deleted, held by content screening or not yet approved, or when an admin turns data layers off.
  Turning **Enhanced Citations** off stops new layers, and layers already on maps keep drawing.
- **The token** is the kind [imagery layers](MAP_RASTER_LAYERS.md#tiles) use: encrypted, for one person, 30 minutes. It names the
  file, the layer and the properties to send first.
- **Logs** hold the outcome and counts. They hold no token, place, file name or property value.

| Limit | Value |
|---|---|
| Features, positions and size of one answer | 5,000, 200,000 and 16 MB |
| Properties of one feature | 40, with the color and label ones first. The rest are counted. |
| Characters of one value | 500 |
| Features read at once in a worker process | 4 layers |

| Answer | When |
|---|---|
| 200 | GeoJSON with `complete`, which is true when it holds the whole layer. With `reason` `too_many` or `too_detailed` it holds no features. |
| 400 `invalid_box`, `invalid_layer` | The box isn't one, or the token is for imagery. |
| 401 `token_expired`, 403 `token_invalid` | The token ended, was changed, or was made for someone else. |
| 404 `layers_off`, `layer_unavailable` | Data layers are off, or the file is gone or held. |
| 503 | Too many layers are loading. The browser tries once more. |

On a developer workstation, from a layer of 50,000 polygons with 250,000 positions, 4,900 features took 0.19 seconds (1.3 MB)
and 441 took 0.02 seconds. That doesn't include reading from Blob Storage.

## The layer's record

A data layer is the `vector` kind of the [layer contract](MAP_RASTER_LAYERS.md#how-a-layer-is-described). Like an imagery layer
it holds ids and no address.

```json
{
  "kind": "vector",
  "title": "Survey parcels",
  "source": {"type": "uploaded_vector", "document_id": "5f0e", "document_scope": "group", "layer_key": "l0"},
  "bounds": [-96.1, 29.4, -94.9, 30.3],
  "feature_count": 1840,
  "vertex_count": 51200,
  "style": {
    "color": "#185fa5", "fill_opacity": 0.25, "line_width": 2,
    "color_by": {
      "type": "categories", "property": "priority",
      "categories": [{"value": "High", "color": "#a32d2d"}, {"value": "Low", "color": "#3b6d11"}],
      "other_color": "#888780"
    }
  },
  "label_property": "parcel",
  "opacity": 1, "visible": true, "order": 2
}
```

For a file an agent saved, `source` is `{"type": "generated_vector", "conversation_id": "...", "file_id": "...", "layer_key": "l0"}`.

After it's added, `title`, `style`, `label_property`, `opacity`, `visible` and `order` can change. Adding the same layer of the
same file again returns the one that's there. The legend isn't stored: it's read from the style, so the two can't disagree.

## Settings

| Setting | Default | Purpose |
|---|---|---|
| `enable_map_data_layers` | On | Offers the functions, gives out tokens and serves features. In the V2 **Admin Settings**, **Actions**, **Geospatial**. |
| `enable_enhanced_citations` | Off | Needed to add a layer. Files uploaded before it was on have to be uploaded again. |
| `MAP_SERVER_MAX_VECTOR_LAYERS` | 8 | On the map server: data layers per map, 1 to 32. Imagery has its own limit. |

An older map server isn't sent a data layer. The agent is told that the map server needs an update.

## Files

| Path | What it holds |
|---|---|
| `map_layer_contract.py` (SimpleChat and map server) | The contract, both kinds. |
| `application/single_app/map_layer_styles.py` | Turns what an agent asked for into colors, from what the file holds. |
| `application/single_app/functions_map_data_layers.py` | Makes a layer from a file, and reads its features for the route. |
| `application/single_app/functions_saved_map_files.py` | Reads the features of a file an agent saved, after checking who may open it. |
| `application/single_app/route_backend_map_layers.py` | `GET /api/map-layers/features`. |
| `functions_shared_map_action.py`, `azure_maps_openlayers_plugin.py` | The agent functions. |
| `application/v2_ui/src/lib/mapLayers.ts` | The browser's reader, colors and legends. |
| `application/v2_ui/src/components/chat/mapDataLayers.ts` | Loads and draws the features. |

## Testing and validation

- `functional_tests/test_map_vector_layers.py`: colors, adding and changing a layer, access, versions, undo, limits, and what is
  served and refused, for uploaded files and for files an agent saved.
- `functional_tests/test_map_layer_contract.py` and `test_v2_map_layers_logic.mjs`: the same list of layers accepted and refused
  by both servers and the browser, and that a feature's color is the one in its legend.
- `functional_tests/test_map_layer_functions.py`: a file drawn on a map in a reply.
- `ui_tests/test_v2_map_data_layers.py` and `test_v2_inline_map_layers.py`: the tab, legends, popups, the zoom-in note and
  ended tokens in Chromium, with synthetic features.

## Known limitations

- Not run yet on a deployed SimpleChat, with Blob Storage, or with a live model calling the functions.
- A file attached only to a chat can't be a layer. It has to be in a workspace.
- A layer that crosses the 180° line covers the whole width of the map when it's zoomed to.
- Property names and values are shown as they are in the file. Values longer than 500 characters are cut.
- The distance, area and lookup functions of the Geospatial action read uploaded files only, not files an agent saved.
