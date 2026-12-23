# Upload Size Limits

Version: 1.0.393
Implemented in: 1.0.343
Depends on: the Document Extraction settings and the document upload routes
Issue: [microsoft/simplechat#2266](https://github.com/microsoft/simplechat/issues/2266), part of [microsoft/simplechat#2264](https://github.com/microsoft/simplechat/issues/2264)

## Overview

The default maximum upload size is 5000 MB (it was 150 MB), and a file type whose reader has a lower
limit has a ceiling of its own. A file over its limit is refused before it is sent when the browser can
see that, and always on the server, with a message that names the file, the limit and the reason.

> **The 5000 MB default has not been proven on a deployed instance.** The uploads that prove it are
> described in [Deployed upload test](#deployed-upload-test) and have not been run. If a file that size
> does not complete on the reference deployment, the deployment settings or the default must change.

An existing deployment keeps the general limit it has saved. The per-type ceilings are new settings, so
it receives those with their defaults.

## Technical specifications

### Limits

The limit for a file is the lower of the general limit and its type's ceiling.

| File types | Default | Highest an admin can set | Where the number comes from | Setting |
|---|---|---|---|---|
| All files | 5000 MB | 5000 MB | The request ceiling | `max_file_size_mb` |
| Office files; PDF when Enhanced Citations is off | 500 MB | 500 MB | Document Intelligence S0, [500 MB per document](https://learn.microsoft.com/azure/ai-services/document-intelligence/service-limits). F0 accepts 4 MB | `upload_limit_extraction_mb` |
| Pictures | 64 MB | 500 MB | `MAX_INPUT_IMAGE_BYTES`, the bound for previews and image analysis | `upload_limit_picture_mb` |
| CSV and Excel | 250 MB | 5000 MB | Measured, [below](#spreadsheet-measurements) | `upload_limit_tabular_mb` |
| Map files: GeoJSON, KML, KMZ, GPX, GeoPackage, shapefile `.zip` | 100 MB | 5000 MB | Measured, [below](#geojson-measurements) | `upload_limit_geospatial_mb` |
| GeoTIFF in a workspace | 5000 MB | 5000 MB | Only the header is read. See [GeoTIFF support](GEOTIFF_SUPPORT.md) | `upload_limit_raster_mb` |
| Audio | 300 MB | 500 MB | The limit the audio reader already had. [Fast transcription accepts under 500 MB](https://learn.microsoft.com/azure/ai-services/speech-service/speech-services-quotas-and-limits) | `upload_limit_audio_mb` |
| Video | 2000 MB | 2000 MB | Video Indexer, [2 GB for a file uploaded from a device](https://learn.microsoft.com/azure/azure-video-indexer/avi-support-matrix). The application sends the file itself, not a URL | `upload_limit_video_mb` |
| OneNote | 128 MB | Not adjustable | `ONENOTE_MAX_INPUT_BYTES` | none |

- With Enhanced Citations on, a PDF over 500 MB is split into parts that fit, so only the general limit
  applies to it.
- A TIFF is a picture unless its bytes carry map coordinates. Its name doesn't say which, so while it
  arrives in a workspace it may be as large as either limit allows. A TIFF attached to a chat always has
  the picture limit.
- Any type not in the table has the general limit.

MB is 1024 x 1024 bytes throughout. The request ceiling (`MAX_CONTENT_LENGTH` in `config.py`) is 5 GiB
plus 16 MiB for the multipart framing around the file.

### Where a file is refused

1. **In the browser.** Both interfaces check the same table before sending: classic
   `static/js/upload-size-limits.js`, V2 `lib/uploadSizeLimits.ts`. V2 sends the files that fit; the
   classic workspace pages ask for a new selection.
2. **On `Content-Length`, before the body is read.** Any request over the request ceiling, and a chat
   upload over the general limit. A chat upload carries exactly one file, so the header settles it.
3. **While the body arrives.** A workspace request may carry several files, so its total says nothing
   about one of them. Each file is counted as it is written to disk and the request stops at the byte
   where a file passes its own limit. No file of that request is kept.
4. **When the body has been read**, for a TIFF over the picture limit that turned out to have no map
   coordinates. No file of that request is kept.
5. **In the background job**, for files that arrive another way, such as File Sync.

Steps 2 to 4 are `UploadLimitedRequest`, the Flask request class in `functions_upload_limits.py`. A
check inside the route would be too late: Werkzeug writes every file of a request to a temporary file
the first time a route reads `request.files`. The class acts at that moment, after the route's sign-in
checks. `UPLOAD_ROUTE_RULES` lists the routes, and a test fails if an upload route is missing from it.

### Response

A refused request gets HTTP 413 with JSON:

```json
{
  "error": "\"photo.png\" is too large. Pictures over 64 MB can't be previewed or read by image analysis.",
  "code": "file_too_large",
  "limit_mb": 64
}
```

`code` is `request_too_large` when the request ceiling refused it.

### Files

| File | Role |
|---|---|
| `functions_upload_limits.py` | The table, the messages, the request class |
| `functions_settings.py` | Defaults and `get_max_file_size_bytes`, the one reader of `max_file_size_mb` |
| `config.py`, `app.py` | The request ceiling, the request class and the 413 handler |
| `admin_settings_fields.py`, `templates/admin/_panes/extraction.html` | The admin fields |
| `route_backend_v2.py`, `app.py` | Send the table to V2 and to the classic pages |

## Usage

Set the limits under **Admin Settings > Knowledge > Document Extraction > Maximum File Size**. See
[Knowledge settings]({{ '/admin/knowledge/#file-size-limit-section' | relative_url }}).

## Sizing

- **Temporary disk.** A file is written twice while its request is handled: once as the body arrives and
  once as the copy the background job reads. Allow twice the file size for each upload in progress.
- **Where it lands.** The first copy goes to the system temporary folder. For personal workspace uploads
  the second goes to `/sc-temp-files` when that mount exists; otherwise also to the temporary folder.
- **Text files.** Plain text, Markdown, HTML, JSON, XML, YAML and log files are read into memory whole
  and have only the general limit. Lower the general limit on a host with little memory.

### Spreadsheet measurements

Loading a file as the tabular pipeline does, with every cell as text, on a developer workstation
(Python 3.12, pandas 2.2.3, eight columns):

| File | Rows | Time | Peak memory |
|---|---|---|---|
| CSV, 25.7 MB | 340,000 | 1.2 s | 78 MB |
| CSV, 101.1 MB | 1,320,000 | 3.4 s | 304 MB |
| CSV, 251.3 MB | 3,240,000 | 7.2 s | 744 MB |
| XLSX, 2.7 MB | 50,000 | 16.6 s | 49 MB |
| XLSX, 8.0 MB | 150,000 | 37.1 s | 126 MB |

A CSV needs about three times its size in memory. An Excel file needs about 16 to 18 times its size, and
several seconds per megabyte, so a large workbook is slow well before it reaches the limit. The 250 MB
default was set from the CSV results; no Excel file near that size was measured.

### GeoJSON measurements

The other map formats are measured in
[Geospatial vector formats](GEOSPATIAL_VECTOR_FORMATS.md#limits). For a `.kmz` or a shapefile `.zip` the limit also
applies to the size once unzipped.

Loading, validating and splitting a file into index chunks as an upload does, on the same workstation:

| File | Contents | Time | Peak memory | Index chunks |
|---|---|---|---|---|
| 25 MB | Polygons of 201 positions | 7 s | 195 MB | 465 |
| 25 MB | Points | 4 s | 235 MB | 9,571 |
| 100 MB | Polygons of 201 positions | 25 s | 777 MB | 1,842 |
| 100 MB | Points | 18 s | 942 MB | 38,139 |

A GeoJSON file needs about eight to ten times its size in memory. The 100 MB default keeps the peak near
that of a 250 MB CSV. A file of many small features also makes many chunks, each of which is embedded, so
it takes much longer to index than these times show.

## Deployed upload test

**Status: not run.** Run it on App Service and on the container deployment before relying on the default.

### Procedure

1. Deploy 1.0.343 or later. Set the general limit to 5000 and turn on Enhanced Citations.
2. Record the App Service plan and size, `GUNICORN_WORKERS`, `GUNICORN_THREADS` and `GUNICORN_TIMEOUT`,
   and any gateway in front of the application with its body-size and timeout settings.
3. Make three files that have only the general limit. PowerShell, for 1, 2.5 and 5 GB (5000 MB):

   ```powershell
   foreach ($mb in 1000, 2500, 5000) { fsutil file createnew "upload-$mb.json" ($mb * 1MB) }
   ```

   The files hold zeros, so their processing fails after the upload. That is expected: the test is of the
   upload. Use a real PDF as well to test an upload followed by its processing.
4. Before each upload, note free space in the temporary folder (`df -h /tmp /sc-temp-files`) and the
   memory of the worker processes. Sample both every few seconds until the document is queued.
5. Upload each file to a personal workspace in V2, then in the classic interface. Record the result, the
   time and the connection's upload speed.
6. Upload the 5000 MB file twice at the same time from two sessions, and check that other pages answer
   while both run.
7. Check the refusals. Set the general limit to 1000. In the browser, choose the 2500 MB file and check
   the message. Then send it past the browser check with `curl` and a signed-in session cookie, and
   record whether the 413 message arrives or the connection drops while the body is still being sent.

### What to look for

- **The front-end timeout.** App Service documents
  [about 240 seconds on Linux, 230 on Windows](https://learn.microsoft.com/troubleshoot/azure/app-service/web-request-times-out-app-service)
  for a request that has not returned a response. The documentation does not say whether that applies
  while a body is still arriving. If it does, 5000 MB needs a sustained upload of about 175 Mbps.
- **A gateway's own limit.** The deployers put no Front Door or Application Gateway in front of the
  application. [Documented limits](https://learn.microsoft.com/azure/azure-resource-manager/management/azure-subscription-service-limits)
  for one you add: Front Door 2 GB per request unless the upload is chunked; Application Gateway v2 4 GB,
  and with WAF 750 MB, or 4 GB with a recent rule set.
- **Disk.** Two 5000 MB uploads at once need about 20 GB of temporary space.

### Results

| Deployment | File | Interface | Completed | Time | Upload speed | Peak temporary disk | Peak worker memory |
|---|---|---|---|---|---|---|---|
| App Service | 1000 MB | | Not run | | | | |
| App Service | 2500 MB | | Not run | | | | |
| App Service | 5000 MB | | Not run | | | | |
| App Service | 2 x 5000 MB | | Not run | | | | |
| Container | 1000 MB | | Not run | | | | |
| Container | 2500 MB | | Not run | | | | |
| Container | 5000 MB | | Not run | | | | |
| Container | 2 x 5000 MB | | Not run | | | | |

## Testing and validation

`functional_tests/test_upload_size_limits.py` covers the defaults and fallback, each type's limit, the
messages, admin field parity, the refusals on every upload route with a count of the bytes read, the 413
body and the browser table. It also runs both browser checks (`test_support/upload_size_limits_probe.mjs`) and
compares their messages with the server's.

## Known limitations

- A request refused before its body is read may show in the browser as a failed connection, because the
  browser is still sending. The browser check covers the normal case.
- A chat attachment that is not saved to a workspace is sent to extraction whole, so a PDF over 500 MB
  fails there even with Enhanced Citations on.
- A file over 5 GB can be sent only when it is a GeoTIFF, in blocks. See [Large GeoTIFF uploads](LARGE_GEOSPATIAL_UPLOADS.md).
