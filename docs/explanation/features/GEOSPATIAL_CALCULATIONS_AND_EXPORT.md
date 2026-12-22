# Geospatial Calculations and Export

## Overview

A built-in action type that computes distances, areas, buffers and overlaps in code, so an answer never states a number the
model worked out from coordinates.

- **Implemented in version:** 1.0.369
- **Issue:** microsoft/simplechat#2273, part of microsoft/simplechat#2264
- **Dependencies:** `shapely` 2.2.0 (new) and `pyproj` 3.8.0 (from vector file support). No GDAL.
- **On by default:** `enable_geospatial_action`. It makes no outbound call.

This version holds the action type and its five calculations on shapes given in a call. Three parts of #2273 follow in their
own changes: reading the features of an uploaded file, data layers on a map, and GeoJSON and KML export of a shared map. The
file functions will need **Enhanced Citations**, because that is the only setting under which the original of an upload is
kept.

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
| `semantic_kernel_plugins/geospatial_plugin.py` | The five functions, all read-only |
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

## Usage

See the [action reference]({{ '/reference/actions/geospatial/' | relative_url }}).

`relate_geometries` takes `buffer_a_meters`, so a question about how much of a buffer overlaps an area is one call. The model
never has to copy a buffer's coordinates from one call into the next.

## Testing and validation

- `functional_tests/test_geospatial_operations.py`: published distances (Geoscience Australia, GeographicLib), the area of
  Antarctica round the pole and an eighth of the ellipsoid, buffers at six places and three sizes, overlaps, repair, limits
- `functional_tests/test_geospatial_plugin.py`: the functions, logging, registration and the switch
- `ui_tests/test_workspace_geospatial_action_modal.py`: the classic wizard

### Known limitations

- A ring is taken as its smaller side, so a shape larger than half the Earth is measured wrongly.
- Datum changes use the best transformation that needs no grid file. Its accuracy is stated when PROJ states one.
- A `GeometryCollection` is refused. Each geometry is sent on its own.
