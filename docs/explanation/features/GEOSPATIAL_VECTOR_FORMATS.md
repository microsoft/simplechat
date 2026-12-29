# Geospatial Vector Formats and Coordinate Systems

Implemented in version: **1.0.366**. Choosing a coordinate system: **1.0.399**

Tracking issues: [#2272](https://github.com/microsoft/simplechat/issues/2272), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264)

## Overview

Personal, group and public workspaces and chat accept these map files beside GeoJSON:

| Extension | Format | What is read |
|---|---|---|
| `.kml` | KML | Placemarks: points, lines, polygons with holes, mixed geometry and recorded tracks, with name, description, times and extended data |
| `.kmz` | Zipped KML | `doc.kml`, or the first KML at the top level. Pictures and other files in the archive are not read |
| `.gpx` | GPS exchange | Waypoints, routes and tracks, with their start and end times |
| `.gpkg` | GeoPackage | Every feature layer, with its attributes |
| `.zip` | Shapefile bundle | Every shapefile in the archive. Each needs `.shp`, `.shx` and `.dbf`, and should have its `.prj` |

Each file is converted to GeoJSON in WGS 84 longitude and latitude. From there it takes the path an
uploaded `.geojson` file takes: the same validation, index text, chunk size and document fields. See
[GeoJSON upload support](GEOJSON_UPLOAD_SUPPORT.md).

A `.geojson` file that names another coordinate system in a `crs` member, as files written before
RFC 7946 can, is converted too.

**Dependencies:** `pyproj` 3.8.0 (coordinate systems) and `pyshp` 3.1.9 (shapefiles). `defusedxml`,
already in use, reads KML and GPX, and Python's own `sqlite3` reads GeoPackages.

## Technical specifications

### Architecture

```mermaid
flowchart LR
    U["Upload<br/>(workspace or chat)"] --> D["Content check<br/>must match the extension"]
    D --> R["Reader<br/>KML, KMZ, GPX,<br/>GeoPackage, shapefile"]
    D --> J["GeoJSON"]
    R --> C{"Coordinate system<br/>declared?"}
    J --> C
    C -- no --> H["Held: Coordinate system needed<br/>source kept in Blob Storage"]
    H -- "a person chooses" --> P
    P -- "choice doesn't fit" --> H
    C -- "WGS 84" --> V["RFC 7946 validation"]
    C -- other --> P["Convert to WGS 84<br/>(PROJ, network off)"]
    P --> V
    V --> S["Index: summary and<br/>feature records"]
    V --> F["Document record<br/>geo_* fields"]
```

`functions_geospatial_convert.convert_vector_file()` is the one entry point for all six extensions.
`process_geospatial()` in `functions_documents.py` calls it for workspace uploads and `/upload` calls it
for a chat attachment with no workspace copy.

### Coordinate systems

- KML and GPX are WGS 84 by definition. A shapefile's system comes from its `.prj` file, a GeoPackage
  layer's from the package, and a GeoJSON file's from its `crs` member. GeoJSON with no `crs` is WGS 84.
- **A system is never guessed.** A shapefile with no `.prj`, a GeoPackage layer marked undefined and a GeoJSON
  file whose `crs` is a link wait for a person to choose. See [Choosing a system](#choosing-a-system).
- If the coordinates cannot be converted, or fall outside the world afterwards, the error names the stated
  system and says it is probably wrong.
- Converted longitude and latitude are rounded to nine decimals, about a tenth of a millimetre.
  Coordinates already in WGS 84 are not changed.
- Heights are kept as the file stores them. They are not converted.

### Choosing a system

A workspace file with an undeclared system is not an error and not in progress. Its status is
**Coordinate system needed**, nothing is indexed, and its source is kept in Blob Storage whether or not Enhanced
Citations is on. Document filters list it with the errors, because someone has to act on it.

| Request | Purpose |
|---|---|
| `GET /api/coordinate-systems?q=` | Search PROJ's own EPSG catalogue by code, name or area. Up to 25 results; deprecated systems are not listed |
| `POST /api/coordinate-systems/placement` | Where a system would put the file's extent, and whether that is in the area the system is meant for |
| `POST /api/documents/{id}/coordinate-system` | Choose for a personal document. Owner only |
| `POST /api/groups/{id}/documents/{id}/coordinate-system` | Choose in a group: Owner, Admin or Document Manager |
| `POST /api/public-workspaces/{id}/documents/{id}/coordinate-system` | Choose in a public workspace: the same roles |

The choice is saved against the version of the record the server read, then a background job reads the stored file
again through the same processor an upload uses. A choice that doesn't fit the coordinates returns the document to
**Coordinate system needed** with the reason. The choice applies only to layers that declare nothing: a system the
file states is always used. It can be changed later only for a file that needed one. A shared map's record in
Documents has no file and never offers it.

A file is refused, with what to add, where it could not wait: a chat attachment with no workspace copy, a file being
screened, a generated file being published, and an installation without Blob Storage. A new version of a file is held
again, because its coordinates may be in another system.

**Accuracy.** Converting a projection on the same datum is exact. A change of datum uses the best
transformation that needs no extra grid file, because no grids are installed and PROJ is not allowed to
download any. For NAD27 in the United States PROJ states 7 m. Where PROJ states no accuracy, as from NAD83
to WGS 84, the document says so; those two systems differ by about one to two metres. The transformation and
its stated accuracy are stored on the document and in the index summary. Do not use the result for survey
work.

### Document fields

These join the four shared fields in
[GeoJSON upload support](GEOJSON_UPLOAD_SUPPORT.md#shared-geospatial-document-metadata). Every map file has them.

| Field | Meaning |
|---|---|
| `geo_source_format` | `GeoJSON`, `KML`, `KMZ`, `GPX`, `GeoPackage` or `Shapefile` |
| `geo_source_crs` | The system or systems the file was in, by name and code |
| `geo_reprojected` | Whether coordinates were converted |
| `geo_transformation` | The PROJ transformation used; absent when nothing was converted |
| `geo_transformation_accuracy_m` | Its stated accuracy in metres; absent when PROJ states none |
| `geo_layers` | Name, feature count and geometry types of the first 50 layers. Empty for GeoJSON |
| `geo_layer_count` | How many layers the file has |

A file that names no system also has:

| Field | Meaning |
|---|---|
| `geo_crs_state` | `needed` while it waits, `assigned` once a chosen system was used, otherwise empty |
| `geo_crs_layers`, `geo_crs_extent` | The layers with no system, and their raw extent when the file gives one |
| `geo_crs_note` | Why the document is waiting |
| `geo_assigned_crs` | The EPSG code a person chose |

The V2 details pane shows them under **Map data**.

### Layers

Every layer in a file is indexed in one document. Each feature record names its layer, and the summary
lists them. KML folders are layers, named by their path, such as `Roads / Main`. GPX has the layers
Waypoints, Routes and Tracks.

### What is left out

The index summary lists what was not read: network links, image overlays, 3D models, image tile layers,
curves, and lines or polygons with too few positions. A feature whose shape cannot be read keeps its attributes.

### Limits

| Limit | Value |
|---|---|
| File size | **Map File Limit (MB)**, 100 MB by default |
| Total size once unzipped | The same limit |
| Files in a shapefile `.zip` | 64 |
| Files in a `.kmz` | 1,000 |
| Compression ratio, for a file over 10 MB unzipped | 100 to 1 |
| Features | 100,000 |
| Positions in one feature | 1,000,000 |
| Positions in the file | 5,000,000 |
| Reading a GeoPackage | 120 seconds |

A file over a limit is refused with the limit in the message. Nothing is simplified or cut short.

Converting a file and splitting it into index chunks on a developer workstation, five files at once:

| File | Contents | Time | Peak memory |
|---|---|---|---|
| KML, 99 MB | 20,000 polygons of 201 positions | 38 s | 807 MB |
| GeoPackage, 78 MB | The same, converted from UTM | 41 s | 623 MB |
| Shapefile, 31 MB zipped, 64 MB unzipped | The same, converted from UTM | 43 s | 624 MB |
| Shapefile, 2 MB zipped, 10 MB unzipped | 100,000 points, converted from UTM | 5 s | 154 MB |
| GPX, 82 MB | 10 tracks of 90,000 points | 25 s | 188 MB |

That is within the range measured for GeoJSON, so the formats share its
[size limit](UPLOAD_SIZE_LIMITS.md#geojson-measurements).

### Security

- Nothing in an archive is written to disk under its own name. Members are read into bounded temporary
  files, and their size is counted as it comes out, not taken from the archive's header.
- An archive with an unsafe path, a link, an encrypted file, two files of one name or another archive
  inside it is refused.
- XML entities are refused. Links in a KML file are never followed.
- A GeoPackage is opened read-only with views and triggers off. Only ordinary tables are read.
- PROJ's network access is switched off.

### GDAL

GDAL reads these formats and many more, but it adds a large set of native libraries to the image, each of
which parses untrusted files. These five formats do not need it. File geodatabase, DXF and MapInfo files
would, and are not supported.

## Usage

1. Upload the file to a workspace, or attach it in chat.
2. Ask about it, for example: "Which parcels are zoned industrial?" or "Put the hydrants layer on a map."

No setting turns this on. Admins can change the size limit under
**Knowledge > Document Extraction > Maximum File Size**.

## Testing and validation

- `functional_tests/test_geospatial_vector_formats.py`: geometry, attributes, encodings and layers for each format
- `functional_tests/test_geospatial_reprojection.py`: known positions in projected and older systems, undeclared
  and wrong systems, and PROJ's network setting
- `functional_tests/test_geospatial_hostile_input.py`: archive bombs, unsafe paths, XML entities, active GeoPackage
  content, damaged files and the limits
- `functional_tests/test_geospatial_coordinate_system_choice.py`: the hold, the catalogue, placement, who may choose,
  the background job and the routes
- `ui_tests/test_v2_coordinate_system_choice.py`: the picker
- `functional_tests/test_classic_pages_without_geospatial.py`: how the classic lists show a waiting file
- `functional_tests/test_geojson_upload_support.py`: every server and browser file-type list, and the shared processor

### Limitations

- One system is chosen for the whole file. A file whose undeclared layers use different systems has to be corrected
  and uploaded again.
- While a changed choice is being read, the document can't be searched, and the Geospatial action can't read its
  features. The features kept for the earlier choice are removed.
- A plain `.zip` is accepted by the file pickers, and by File Sync, only as a shapefile bundle. Any other
  `.zip` fails with a message that says so.
- With Enhanced Citations, the original file is stored and, from 1.0.387, so are its converted features, for the
  [Geospatial action](GEOSPATIAL_CALCULATIONS_AND_EXPORT.md). Without it, neither is.
- The choice is made in the V2 interface only. The classic lists show a waiting file as stopped, with the reason.
