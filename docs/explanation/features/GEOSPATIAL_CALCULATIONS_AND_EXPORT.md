# Geospatial Calculations and Export

## Overview

A built-in action type that computes distances, areas, buffers and overlaps in code, so an answer never states a number the
model worked out from coordinates.

- **Implemented in version:** 1.0.386; map export in 1.0.388; files saved by an agent in 1.0.435
- **Issue:** microsoft/simplechat#2273, part of microsoft/simplechat#2264
- **Dependencies:** `shapely` 2.2.0 (new) and `pyproj` 3.8.0 (from vector file support). No GDAL.
- **On by default:** `enable_geospatial_action`. It makes no outbound call.

It works on shapes given in a call. Reading the features of an uploaded file and drawing data layers on a map are separate
changes of #2273.

## Where a number comes from

```mermaid
flowchart TB
    Call["Agent calls a function<br/>GeoJSON, longitude first"] --> Parse["parse_geometry<br/>structure, limits, validity"]
    Parse -- "not valid" --> Refuse["Refused with the reason<br/>repaired only when asked"]
    Parse --> Measure["measure_distance, measure_geometry"]
    Parse --> Plane["_LocalPlane<br/>azimuthal equidistant, centred on the shapes"]
    Measure --> Geod["pyproj Geod<br/>WGS 84 ellipsoid"]
    Plane --> Shapely["shapely<br/>buffer, intersection, tests"]
    Shapely --> Back["Back to longitude and latitude"]
    Back --> Geod
    Geod --> Quantity["value + unit + method<br/>and other units"]
```

## Technical specifications

| File | Role |
| --- | --- |
| `geospatial_settings.py` | The switch, the vertex limit and what a saved action holds |
| `functions_geospatial_operations.py` | The calculations. No storage, no request |
| `semantic_kernel_plugins/geospatial_plugin.py` | The five calculations, which only read, and `create_geojson_file` |
| `static/json/schemas/geospatial.definition.json` | `NoAuth` only |
| `route_backend_plugins.py` | Defaults on save; the type cannot be created while turned off |
| `functions_action_catalog.py`, `semantic_kernel_loader.py` | A turned-off action is neither offered to a plan nor loaded |

### Method

- **Geodesic** results use pyproj's `Geod` on the WGS 84 ellipsoid. Degrees are never used as a planar unit.
- **Planar** results use an azimuthal equidistant projection centred on the middle of the shapes' extent. Edges longer than
  25 km are divided along their geodesic first, so they stay the path they are measured along. The largest scale error is
  returned: 0.4% at the widest extent allowed for a comparison, and none for a buffer round a point.
- **Overlap** area and length are measured geodesically from the rings the projection gives.
- Shapes are compared to one centimetre, so two parcels that share an edge are found to touch.
- A buffer's quarter circle has 32 segments. Its radius is short by at most 0.03% between vertices.

### The 180th meridian and the poles

A ring that crosses the 180th meridian or goes round a pole is measured as it lies on the ground. A buffer that crosses the
meridian is returned cut there, as RFC 7946 asks. A shape that was cut there is joined again before it is compared. Its
perimeter includes the cut, and the result says so. A bounding box whose west is greater than its east crosses the meridian.

### Limits

| Limit | Value | Where |
| --- | --- | --- |
| Vertices in one shape | 20,000 | `geospatial_max_vertices`, 100 to 100,000 |
| Text in one argument | 512 KB | `MAX_INPUT_CHARACTERS` |
| Buffer distance | 1,000 km | `MAX_BUFFER_METERS` |
| Distance from the centre of the projection | 1,000 km | `MAX_LOCAL_RADIUS_METERS` |
| Vertices after long edges are divided | 200,000 | `MAX_DENSIFIED_VERTICES` |
| Vertices in a buffer | 20,000 computed, 2,000 returned | `MAX_RESULT_VERTICES`, `MAX_RETURNED_VERTICES` |
| Positions converted in a call | 1,000 | `MAX_CONVERTED_POSITIONS` |

On a developer workstation, a buffer of a 20,000-vertex polygon took 0.5 seconds, and comparing two of them took 1 second.

### Security

- PROJ's network access is switched off, so no grid file is downloaded.
- A coordinate system is named by its EPSG or ESRI code. A PROJ or WKT definition is refused, because one can name a file.
- Coordinates are left out of the logs, for each call and for an unexpected failure.

## Map export

A shared map downloads as GeoJSON or KML from its panel in V2 and its page in the classic chat. An inline map downloads as
GeoJSON.

```mermaid
flowchart LR
    Menu["Download menu<br/>version and phases on screen"] --> Route["GET /api/shared-maps/&lt;map_id&gt;/export"]
    Route --> Access["Access through the conversation<br/>or the document"]
    Access --> Server["Map server<br/>GET /v1/maps/{id}/export"]
    Server --> AsOf["Features as they were<br/>at that version"]
    AsOf --> G["GeoJSON, RFC 7946"]
    AsOf --> K["KML 2.2"]
    Inline["Inline map in a message"] --> Browser["GeoJSON written<br/>in the browser"]
```

| Part of the map | In the file? |
| --- | --- |
| Places, routes and areas, with label, category, description, time observed, phase, status, source and labelled fields | Yes |
| Colours | KML only |
| Imagery layers, basemap | No. The file names the layers it leaves out. |
| Marker photos | No. The file says how many it leaves out. |
| Retracted features | Only with `include_retracted=true` on the route. The menus do not offer it. |
| Who added or changed a feature, and the change log | No |

- A labelled field whose name is also one of the file's own, such as `category`, is written as `field: category`.
- GeoJSON carries a `simplechat` member with the map's title, version, export time and what was left out. Other tools ignore it.
- KML has a folder for each phase. It holds no link that a tool would open by itself, and its balloons show an agent's text
  as text.
- Someone whose access to a map ended downloads the last version they could see, under the title it had then.
- A map with more than 2,000,000 positions is refused, with advice to export fewer phases.
- Export needs map server 0.7.0. With an older one, the menu says that an admin must update it.

| File | Role |
| --- | --- |
| `mapserver/export.py`, `mapserver/engine.py` | Write the file from the stored features |
| `functions_shared_maps.py`, `route_backend_shared_maps.py` | The client and the download route |
| `MapDownloadMenu.tsx`, `mapDownload.ts`, `shared-map-viewer.js`, `chat-inline-maps.js` | The menus and the inline download |

## Files an agent saves

From 1.0.435 an agent can save a map file itself: `create_geojson_file` on a Geospatial action, and `export_map` on an Azure
Maps action that uses the shared map server.

```mermaid
flowchart TB
    Step["Action or agent step<br/>may not save files"] --> Call{"Is the function declared<br/>in PUBLISHED_FILE_FORMATS?"}
    Call -- "No" --> Refuse["Refused"]
    Call -- "Yes, in that format" --> Save["save_action_file<br/>one file, this step only"]
    Save --> Store["Conversation's generated files"]
    Save --> Record["Record kept with<br/>the step's result"]
    Record --> Told["Answer step is told<br/>the file is made"]
    Record --> Card["File card under the answer"]
    Record --> Missing["Promised but not recorded:<br/>the answer says so"]
```

- **The permission belongs to the function.** A plugin lists its publishing functions and their formats in
  `PUBLISHED_FILE_FORMATS`. That is the only place it is said: the action catalog, the plan rules and the list of an
  answer's files all read it from the class, so a new action type needs nothing else. An orchestrated step
  still refuses every other way of saving a file, including the other tools of the same agent. The permission covers one
  save, for the step's own person and conversation.
- **A plan can promise the file.** The planner is told which actions save which format, only where the person has one. A
  GeoJSON or KML file deliverable is accepted from an `action_invoke` step that uses such an action, and from no other step.
  An agent step may save a file, but a plan cannot promise one from it.
- **What was saved is read from the save's own record**, never from text. The record is kept with the step's result, so a
  retry that uses the step again still lists the file. A file from an attempt that failed is not listed.
- **A repeated step gives the same file.** The file's address comes from the run, the step, the format, the name and the
  content. For an export the map, version and phases stand for the content, because an export states when it was made.
- The answer lists the file in `generated_analysis_artifacts`, as it does other generated files, so the file card, the saved
  history and a workflow's results show it without a reader of their own. A direct chat and a workflow's agent list it the
  same way.
- A file is saved as given: nothing is repaired, and a coordinate system other than WGS 84 is refused.

| File | Role |
| --- | --- |
| `semantic_kernel_plugins/base_plugin.py`, `semantic_kernel_plugins/plugin_loader.py` | The declaration, and reading it for a stored action |
| `functions_published_files.py` | What a saved file's record holds, and how a run reads it |
| `functions_action_files.py` | `save_action_file`, the one place a plugin saves a file |
| `functions_orchestration_execution_policy.py` | The step's permission: `StepPublications`, `publisher_file_scope` |
| `functions_orchestration_deliverables.py` | What the planner is told, and what a plan may promise |
| `functions_shared_map_action.py` | `export_map` |

## Usage

See the [action reference]({{ '/reference/actions/geospatial/' | relative_url }}).

`relate_geometries` takes `buffer_a_meters`, so a question about how much of a buffer overlaps an area is one call. The model
never has to copy a buffer's coordinates from one call into the next.

## Testing and validation

- `functional_tests/test_geospatial_operations.py`: published distances (Geoscience Australia, GeographicLib), the area of
  Antarctica round the pole and an eighth of the ellipsoid, buffers at six places and three sizes, overlaps, repair, limits
- `functional_tests/test_geospatial_plugin.py`: the functions, logging, registration and the switch
- `ui_tests/test_workspace_geospatial_action_modal.py`: the classic wizard
- `functional_tests/test_shared_map_export.py`: both formats, earlier versions, hostile text, access and refusals
- `functional_tests/test_action_published_files.py`: who may save, what a plan may promise, repeats, and what the answer lists
- `functional_tests/test_v2_map_download_logic.mjs`: an inline map gives the same file in both chats
- `ui_tests/test_shared_map_download.py`: both menus in a browser

### Known limitations

- A file an agent saved cannot be drawn on a map as a data layer yet.
- The map server keeps a polygon's outer ring only, so an exported area has no holes.
- A ring is taken as its smaller side, so a shape larger than half the Earth is measured wrongly.
- Datum changes use the best transformation that needs no grid file. Its accuracy is stated when PROJ states one.
- A `GeometryCollection` is refused. Each geometry is sent on its own.
