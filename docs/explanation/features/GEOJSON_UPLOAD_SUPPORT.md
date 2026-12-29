# GeoJSON Upload Support

Implemented in version: **1.0.338**

Tracking issues: [#2265](https://github.com/microsoft/simplechat/issues/2265), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264)

## Overview

Personal, group and public workspace uploads and chat uploads now accept GeoJSON
(`.geojson`, `application/geo+json`). Until now, the app rejected these files at upload.

A GeoJSON file is checked against RFC 7946 and then indexed as text the model can use. That
text holds a file summary and one record per feature. Each record carries the feature's id,
properties, geometry type, bounding box, vertex count and exact coordinates. With Enhanced
Citations on, the original file is stored unchanged next to the index, like other workspace
files.

The indexed coordinates are `[longitude, latitude]` arrays. Both map paths take that form: the
Azure Maps action's `create_map_visualization` (`locations_json`, `paths_json`, `areas_json`)
and the shared map server's `add_to_map`. So a chat or orchestration turn can retrieve the
shapes from an uploaded file and draw them on a map with no new map tool.

From version **1.0.366** KML, KMZ, GPX, GeoPackage and shapefile uploads take the same path, and a GeoJSON file
that names another coordinate system is converted. See
[Geospatial vector formats](GEOSPATIAL_VECTOR_FORMATS.md).

**Dependencies:** none new. Validation and extraction use the Python standard library.

## Technical specifications

### Architecture

```mermaid
flowchart LR
    U[".geojson upload<br/>(workspace or chat)"] --> A["allowed_file()<br/>GEOSPATIAL_EXTENSIONS"]
    A --> D["process_document_upload_background<br/>dispatch: .geojson"]
    D --> V["convert_vector_file()<br/>RFC 7946 validation"]
    V -- invalid --> E["Document status: Error<br/>names the failing member"]
    V -- valid --> B["upload_to_blob()<br/>(Enhanced Citations on)"]
    V -- valid --> C["build_geojson_chunks()<br/>summary + feature records"]
    V -- valid --> G["Document record<br/>geo_bbox, geo_feature_count,<br/>geo_geometry_types, geo_crs"]
    C --> S["save_chunks()<br/>Azure AI Search"]
    S --> R["Chat / orchestration retrieval"]
    R --> M["Azure Maps action<br/>or shared map server"]
```

### Validation

`functions_geojson.validate_geojson()` accepts a `FeatureCollection`, a `Feature` or any
geometry type (`Point`, `MultiPoint`, `LineString`, `MultiLineString`, `Polygon`,
`MultiPolygon` or `GeometryCollection`). It checks:

- every feature has `type: "Feature"` and a `geometry` member, which may be `null`;
- `properties` is an object or `null`, and `id` is a string or a number;
- coordinate arrays are nested to the depth their geometry type needs;
- each position is two or more finite numbers, with longitude in -180..180 and latitude in
  -90..90 (RFC 7946 coordinates are WGS 84);
- a `LineString` has at least 2 positions;
- each polygon ring has at least 4 positions and is closed.

A file that fails these checks fails processing. The document status names the failing member,
for example `features[3].geometry.coordinates[0] is a polygon ring whose first and last positions differ`.
That covers files in a projected coordinate system that they do not name, which go past the longitude range.
A chat attachment that fails is refused with the same detail.
From version **1.0.343** a GeoJSON file over 100 MB is refused before it is sent. An admin can change
that limit; see [Upload size limits](UPLOAD_SIZE_LIMITS.md#geojson-measurements).
Validation is structural. It does not test rings for self-intersection or winding order.

### Indexed text

`build_geojson_chunks(data, file_name, max_chunk_chars)` returns:

1. **A summary chunk.** It holds the root type, the feature count, counts by geometry type,
   the total vertices and the coordinate reference. It also holds the overall bounding box
   `[west, south, east, north]`, the `bbox` member if the file declares one, the property keys
   in use and any extra members on the collection, such as a labelling or provenance member.
2. **Feature chunks.** Feature records are packed in file order into chunks no longer than
   the JSON chunk size. Each chunk starts with `GeoJSON file <name>, features <a>-<b> of <n>:`,
   so it reads correctly when retrieved alone. A record looks like this:

   ```text
   Feature 1 of 7
   id: FOOTPRINT-A
   geometry: Polygon
   bbox [west, south, east, north]: [-121.055,41.98,-121.025,42.0]
   vertices: 5
   properties: {"kind":"assumed_footprint"}
   coordinates: [[[-121.055,41.98],[-121.025,41.98],[-121.025,42.0],[-121.055,42.0],[-121.055,41.98]]]
   ```

   A feature whose record cannot fit in one chunk with its coordinates is indexed without
   them. The record keeps the id, properties, bounding box and vertex count, and says the
   stored file holds the full geometry. Coordinates are never rounded or simplified.

Chunks use the **JSON** chunk size setting (`chunk_size_json`, 4000 characters by default).

### Shared geospatial document metadata

These fields are stored on the document record. They are the shared list for geospatial files:
any other geospatial format writes the same fields with the same meaning, and new fields are added
to this table.

| Field | Type | Meaning |
|-------|------|---------|
| `geo_bbox` | array of 4 numbers | `[west, south, east, north]` over every position in the file, in degrees. It is computed from the coordinates, not copied from a declared `bbox` member. The field is absent when the file holds no positions. |
| `geo_feature_count` | integer | Number of features, including those with a null geometry. A bare geometry counts as one. |
| `geo_geometry_types` | array of strings | The geometry types present, sorted, such as `["LineString", "Point"]`. Null geometries are left out. |
| `geo_crs` | string | Coordinate reference system of `geo_bbox` and the indexed coordinates. Always `EPSG:4326`. |

The fields that describe the source file are in
[Geospatial vector formats](GEOSPATIAL_VECTOR_FORMATS.md#document-fields).

A file whose shapes cross the antimeridian gets a `geo_bbox` that spans from its lowest to its
highest longitude. `functions_geojson.geojson_document_metadata()` builds the fields and
`process_geospatial()` saves them after validation. A chat attachment with no workspace copy has no
document record, so it has no fields.

### Upload paths

| Path | Change |
|------|--------|
| `config.py` | `GEOSPATIAL_EXTENSIONS = {'geojson'}` is part of `get_allowed_extensions()`. Upload dialogs show a "Maps and geospatial data" category. `.geojson` is registered as `application/geo+json`. |
| `functions_documents.py` | `process_geospatial()` and its dispatch branch serve personal, group and public workspace uploads, including chat uploads copied to a workspace and file sync. |
| `route_frontend_chats.py` | `.geojson` is in `CHAT_WORKSPACE_UPLOAD_EXTENSIONS`. A chat attachment with no workspace copy is validated and rendered as the same summary and feature text. |
| `functions_mixed_source_orchestration.py` | `.geojson` counts as a narrative source for orchestration source selection. |
| `functions_workflow_document_selection.py`, `application/v2_ui/src/lib/workflowDocumentSelection.ts` | A workflow can select documents by the `geojson` file type. |
| `content_screening/document_scans.py` | When content screening is on, it reads `.geojson` as JSON text, the same way it reads `.json`. |
| `application/v2_ui/src/lib/chatUploads.ts` | The V2 chat's file picker accepts `.geojson`. Pasted or dropped `application/geo+json` files are named `.geojson`. |
| Workspace icons in V2 (`documentPresentation.tsx`) | GeoJSON documents show a map-pin icon. |

### File structure

- `application/single_app/functions_geojson.py`: validation, summary and chunk building
- `functional_tests/test_geojson_upload_support.py`: the functional tests

## Usage

1. Upload a `.geojson` file to a personal, group or public workspace, or attach it in chat.
2. Ask about it, for example: "Which objectives fall inside the flood review area?" or "Put
   the candidate tracks and footprints from the coverage file on a map."
3. Retrieval returns the summary and the feature records. With an Azure Maps action or the
   shared map server enabled, the model passes the retrieved coordinates to the map.

No settings need to be enabled. Keeping the raw file needs Enhanced Citations, as with other
file types.

## Testing and validation

`functional_tests/test_geojson_upload_support.py` covers:

- every root type, and the error message for each invalid shape, out-of-range coordinate and
  open ring;
- the summary values, exact coordinates in the feature records, packing within the chunk
  limit, and an oversize geometry indexed without its coordinates;
- the four metadata fields, including a file with no positions;
- every server and browser file-type list: each one holds `geojson` or is excluded in the test with
  a reason, so a list that is missed fails the test;
- the allow-list, the upload category, the MIME registration, the chat allow-list and both
  chat file pickers;
- `process_geospatial` saving chunks with the workspace scope, storing the raw file only with
  Enhanced Citations, and failing an invalid file before storage and indexing;
- the dispatch branch.

### Limitations and follow-ups

- **The map draws from retrieved text.** The model copies coordinates from the indexed records
  into the map call. A map input that reads features straight from a stored GeoJSON document
  would handle files larger than a chunk, with no copying. That is a follow-up.
- **No spatial calculation tool.** Questions such as "which points fall inside this polygon"
  are answered by the model from the coordinates. There is no tool that computes them yet.
- An area on the map takes one ring. For a polygon with holes, or a `MultiPolygon`, the model
  passes each outer ring as its own area.
- The Microsoft 365 file extraction path does not handle `.geojson` yet.
- The classic chat's file picker doesn't list map files. The classic workspace pages take them and show the general file icon.
