# GeoTIFF Support

Implemented in version: **1.0.370**

Tracking issues: [#2269](https://github.com/microsoft/simplechat/issues/2269), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264)

## Overview

A TIFF that carries map coordinates is indexed in a workspace by what it is and where: coordinate system,
extent, resolution, bands and data type. A person can find it by asking for it, and an agent can say where it
is and how fine it is. A TIFF without map coordinates is a picture, as before.

Only the header is read. A raster of any size takes the same small amount of memory, and it is not held to
the 64 MB picture limit.

**Not in this version:** a preview scaled to the raster's values, or any preview over 64 MB, showing it as a map layer, and reading values from it.
Uploads over 5000 MB are [#2270](https://github.com/microsoft/simplechat/issues/2270).

**Dependencies:** `rasterio` 1.5.2, whose wheel carries GDAL and PROJ, and `affine` 3.0.1. `pyproj`, already
in use, names coordinate systems and converts the extent.

## Technical specifications

### Architecture

```mermaid
flowchart LR
    U["TIFF uploaded<br/>to a workspace"] --> S{"GeoTIFF tags in<br/>the first directory?"}
    S -- no --> P["Picture path<br/>text extraction, vision"]
    S -- yes --> L{"Dimensions<br/>within limits?"}
    L -- no --> E["Refused with<br/>the reason"]
    L -- yes --> R["rasterio reads the header<br/>TIFF driver only"]
    R --> I["Index: one summary record"]
    R --> F["Document record<br/>geo_* and raster_* fields"]
    U --> B["Original kept in<br/>Blob Storage"]
```

- `functions_geotiff.py` holds the whole reader. `scan_tiff_header()` reads the first image directory in plain
  Python. `read_geotiff()` returns the facts, or nothing for a picture.
- `process_geotiff()` in `functions_documents.py` stores the original, writes the document fields and saves one
  index record. The upload job calls it before the picture branch.
- **The bytes decide, never the name.** The tags needed are the GeoTIFF key directory and a pixel scale, tie
  points or a transformation. A TIFF without them never reaches the native library.
- Text extraction and vision analysis are skipped for a GeoTIFF. **Change extraction** is refused for one.
- The original is kept under the same rule as any picture. One up to 64 MB is still previewed as a picture. A
  larger one is not: `read_available_document_bytes()` refuses to load it for anything but a download, before any
  byte is read.

### Coordinates

- The extent is converted to WGS 84 along the edges of the raster and not only at its corners, because edges
  curve between systems. An extent that crosses the 180th meridian has its west past its east, as in RFC 7946.
- A raster placed by ground control points has an approximate extent and no pixel size. The record says so.
- A raster whose system can't be related to the earth, such as a site grid, is indexed with no extent. The
  position is never guessed.
- Files beside the TIFF, such as `.tfw` or `.aux.xml`, are not read.
- Dates come only from tags: `Acquired` from an acquisition tag, and `Date recorded in the file` from the
  general TIFF date, which is often when the file was written.

### Document fields

`geo_bbox`, `geo_crs`, `geo_source_format` (`GeoTIFF`) and `geo_source_crs` are the fields every map file has.
A GeoTIFF adds:

| Field | Meaning |
|---|---|
| `raster_file_size` | Bytes |
| `raster_width`, `raster_height` | Pixels |
| `raster_band_count`, `raster_bands` | Band count, and the first 50 bands with description, colour meaning and stored minimum and maximum |
| `raster_dtype`, `raster_nodata` | Data type and no-data value |
| `raster_pixel_size`, `raster_pixel_unit` | Pixel width and height, in the unit of the source system |
| `raster_is_tiled`, `raster_overviews`, `raster_is_cog`, `raster_is_bigtiff`, `raster_compression` | How the file is laid out |
| `raster_acquired_at`, `raster_file_date` | Dates the file states |

### Configuration

Admin Settings, Document Extraction, **Maximum File Size**:

| Setting | Default | Effect |
|---|---|---|
| `enable_geotiff_processing` | On | Off, every TIFF is a picture |
| `upload_limit_raster_mb` | 5000 | Largest GeoTIFF in a workspace |

### Limits

- A TIFF's name doesn't say which kind it is, so while it arrives it may be as large as either limit allows.
  When the request has been read, a TIFF without map coordinates that is over the picture limit is refused.
  The upload job checks again. See [Upload size limits](UPLOAD_SIZE_LIMITS.md).
- A TIFF attached to a chat has the picture limit. One saved to a workspace from a chat is read as a GeoTIFF.
- 2,000,000 pixels on a side and 1,024 bands. A header that claims more is refused before the native library
  opens the file.

### Security

- Every open names the TIFF driver, so no other format GDAL supports can be reached by renaming a file.
- Neighbouring files are not looked for, and the reader's block cache is capped at 128 MB.
- Coordinates are not logged.

## Usage

Upload the `.tif` to a personal, group or public workspace. In the V2 interface, select the document and look
under **Map data**. In chat, ask for example "Where is the north block elevation raster, and what resolution is
it?"

## Testing and validation

- `functional_tests/test_geotiff_support.py`: detection by bytes, both byte orders, BigTIFF, damaged and
  hostile headers, projected, geographic, rotated and control-point rasters, the 180th meridian, the index
  record, all three workspace scopes, and the limits on every upload route.
- `ui_tests/test_v2_map_document_details.py`: the **Map data** section for a raster.
- Memory: reading the header of a 200,000 by 200,000 float raster (160 GB of values) grows the process by less
  than 40 MB. The test runs it in a process of its own.
- The library imports, reads and warps in an image built from the application's builder and distroless base
  stages, as the non-root user and without network. It adds about 119 MB.

**Outstanding:** an upload of a real elevation raster and a real multi-band scene on a deployed instance.
