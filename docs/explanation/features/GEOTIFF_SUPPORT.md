# GeoTIFF Support

Implemented in version: **1.0.393**

Previews and image analysis: version **1.0.400**

Tracking issues: [#2269](https://github.com/microsoft/simplechat/issues/2269), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264)

## Overview

A TIFF that carries map coordinates is indexed in a workspace by what it is and where: coordinate system,
extent, resolution, bands and data type. A person can find it by asking for it, and an agent can say where it
is and how fine it is. A TIFF without map coordinates is a picture, as before.

The facts come from the header, and a small preview is drawn from a sample of the pixels. Neither takes more
memory for a larger file, so a GeoTIFF is not held to the 64 MB picture limit.

**Not yet:** showing a raster as a map layer, and reading values from it.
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
    R --> V["Preview<br/>read at 1280 pixels"]
    V --> K["preview.png kept<br/>beside the original"]
    V --> M["Image analysis,<br/>when it is on"]
    V --> I["Index: one summary record"]
    M --> I
    R --> F["Document record<br/>geo_* and raster_* fields"]
    U --> B["Original kept in<br/>Blob Storage"]
```

- `functions_geotiff.py` holds the whole reader. `scan_tiff_header()` reads the first image directory in plain
  Python. `read_geotiff()` returns the facts, or nothing for a picture.
- `process_geotiff()` in `functions_documents.py` stores the original, writes the document fields and saves one
  index record. The upload job calls it before the picture branch.
- **The bytes decide, never the name.** The tags needed are the GeoTIFF key directory and a pixel scale, tie
  points or a transformation. A TIFF without them never reaches the native library.
- Text extraction is skipped for a GeoTIFF, and **Change extraction** is not offered. Image analysis, when it is
  on, reads the preview and never the original.
- The original is kept under the same rule as any picture.

### Preview

- `render_preview()` reads the raster at the size of the picture, at most 1280 pixels on a side. It uses the
  smallest overview that is large enough, or every nth pixel when the file has none.
- **Values are scaled, not clipped.** The darkest and brightest tones are the 2nd and 98th percentile of the
  sampled values, so an elevation raster shows relief and one bad value doesn't flatten it. That range is on the
  record, in the details and in the index text as "range of most values".
- Bands marked red, green and blue are used; otherwise the first three; a single band is grey. 8-bit red, green
  and blue are shown as they are, and a band of classes keeps its class colours.
- Pixels with no data are transparent.
- The picture is in the file's own orientation. It is not placed on a map.
- With Enhanced Citations it is stored as `{workspace}/geo-rasters/{document id}/preview.png` in the document's
  container, and deleted with the document.
- `read_available_document_bytes()` gives the preview to every reader that shows a document, and the original to
  a download. A GeoTIFF without a stored preview is still shown as a picture up to 64 MB, and not loaded above that.
- There is no preview when the raster has no visible values, holds complex numbers, or is compressed in blocks
  over 256 MB. The upload still completes.
- A chat attachment shows the same preview, and its text says where the raster is and what it holds.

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
| `raster_has_preview` | Whether a preview is stored. Its path is not sent to the browser |
| `raster_render_bands`, `raster_render_low`, `raster_render_high` | The bands drawn, and the values drawn darkest and brightest |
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
- A TIFF attached to a chat has the picture limit, georeferenced or not.
- 2,000,000 pixels on a side and 1,024 bands. A header that claims more is refused before the native library
  opens the file.

### Security

- Every open names the TIFF driver, so no other format GDAL supports can be reached by renaming a file.
- Neighbouring files are not looked for, and the reader's block cache is capped at 128 MB.
- Coordinates are not logged.

## Usage

Upload the `.tif` to a personal, group or public workspace. In the V2 interface, select the document and look
under **Map data** for its preview and facts. In the classic pages, expand the document's row. In chat, ask for example "Where is the north block elevation raster, and what resolution is
it?"

## Testing and validation

- `functional_tests/test_geotiff_support.py`: detection by bytes, both byte orders, BigTIFF, damaged and
  hostile headers, projected, geographic, rotated and control-point rasters, the 180th meridian, the index
  record, all three workspace scopes, and the limits on every upload route.
- `functional_tests/test_geotiff_preview.py`: scaling, missing data, band choice, class colours, storage in all
  three scopes, who gets the preview and who the original, deletion, image analysis, failures and chat.
- `ui_tests/test_v2_map_document_details.py` and `ui_tests/test_classic_map_data_details.py`: the document details.
- Memory: reading the header of a 200,000 by 200,000 float raster (160 GB of values) grows the process by less
  than 40 MB. The test runs it in a process of its own.
- Preview memory: a 40,000 by 40,000 raster (6.4 GB of values) grows the process by less than 300 MB.
  Measured once on a workstation, a real 2.3 GB uncompressed raster took 0.9 seconds and 64 MB.
- The library imports, reads and warps in an image built from the application's builder and distroless base
  stages, as the non-root user and without network. It adds about 119 MB.

**Outstanding:** an upload of a real elevation raster and a real multi-band scene on a deployed instance.
