# Large GeoTIFF Uploads

Implemented in version: **1.0.458**

Tracking issues: [#2270](https://github.com/microsoft/simplechat/issues/2270), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264)

## Overview

A GeoTIFF can be sent to a personal, group or public workspace in small blocks. An upload that loses its
connection goes on from the blocks that arrived. The file may be larger than the 5 GB one request can carry, up to
50 GB by default.

Each block goes through SimpleChat into blob storage. The browser never holds a storage address or credential, and
storage can stay behind a private endpoint. Neither the upload nor the indexing writes the file to the
application's disk or holds it in memory.

This version has the server side: the routes, the settings and the processing. **The upload screens come in the
next change**, so for now the routes are used by a client that calls them.

> **The defaults have not been measured on a deployed instance.** The runs that set them are in
> [Deployed upload test](#deployed-upload-test) and have not been done.

**Dependencies:** Enhanced Citations, which provides the storage; [GeoTIFF support](GEOTIFF_SUPPORT.md); and the
Cosmos DB container `upload_sessions`, which the application creates at startup and the deployers include.

## Technical specifications

### Sequence

```mermaid
sequenceDiagram
    participant B as Browser
    participant S as SimpleChat
    participant C as Cosmos DB
    participant T as Blob storage
    B->>S: Start: name, size, workspace
    S->>S: Switch, size, permission, quota
    S->>C: Session
    S-->>B: Session id, block size, block count
    loop Each block, a few at a time
        B->>S: Block and its SHA-256
        S->>S: Length and digest
        S->>T: Stage block
    end
    Note over B,S: After a lost connection
    B->>S: Which blocks arrived?
    S->>T: List of staged blocks
    S-->>B: Numbers and digests
    B->>S: Complete: every digest, in order
    S->>T: Commit exactly those blocks
    S->>T: Read the header, a few megabytes
    S->>C: Document record
    S-->>B: Document id
    S->>S: Index from storage
```

### Routes

All need a signed-in person, and answer only the person who started the session.

| Route | Purpose |
|---|---|
| `POST /api/uploads/sessions` | Start. Body: `file_name`, `file_size`, `last_modified`, `workspace_type`, `workspace_id`. Returns the unfinished session, with its blocks, when the same file was started before |
| `GET /api/uploads/sessions` | The person's unfinished uploads |
| `GET /api/uploads/sessions/{id}` | State, and the blocks that arrived |
| `PUT /api/uploads/sessions/{id}/blocks/{n}?sha256=` | One block as the raw body, sent as `application/octet-stream` |
| `POST /api/uploads/sessions/{id}/complete` | Body: `blocks`, the SHA-256 of every block in order |
| `DELETE /api/uploads/sessions/{id}` | Cancel, and remove what was stored |

A refusal is JSON with `error` for the person and `error_code` for the client. `blocks_missing` also lists
`missing_blocks`.

### How it stays whole

- **A block is checked twice**, for its exact length and for the digest the browser made. A damaged block is refused
  and sent again.
- **Storage's own list of staged blocks is the record of what arrived.** A block's id holds its number and digest, so
  sending one twice is harmless and a block costs no database write.
- **The browser names every block when it completes.** Exactly those are committed, in order, once. A repeated
  request to complete gets the first answer.
- **The bytes decide.** The first block must start as a TIFF. After the commit, the file must be a georeferenced TIFF
  of the declared size. Otherwise it is removed and the reason is given.
- **The document is made last.** Until then the earlier version of a file with the same name stays current.
- **Each upload has a path of its own**, `{workspace}/geo-rasters/{document id}/{file name}`. Removing an unfinished
  upload can't touch a document, and archiving or restoring a version never copies the file.

### Reading a stored file

`BlobRangeOpener` in `functions_blob_ranges.py` gives the raster library a file that is read in 1 MB ranges by the
application's own storage client. Checking a header is stopped after 64 MB. The preview is drawn the same way and
stopped after 2 GB: a file stored in blocks without overviews may need more, and then has no preview.

A GeoTIFF over 64 MB is never loaded whole. It downloads in pieces. A `.zip` of several files leaves it out and
names it in `Files not included.txt`.

### Configuration

Admin Settings in the V2 interface, Document Extraction, **Maximum File Size**:

| Setting | Default | Range | Effect |
|---|---|---|---|
| `enable_large_geospatial_uploads` | Off | | Turns the routes on. Needs Enhanced Citations |
| `max_geospatial_file_size_mb` | 51200 | 1 to 204800 | Largest file |
| `large_upload_block_size_mb` | 8 | 4 to 32 | One request, held in memory. Raised by itself for a file that would need over 50,000 blocks |
| `large_upload_session_idle_hours` | 24 | 1 to 168 | An upload with no activity for this long is removed |
| `large_upload_max_sessions_per_user` | 2 | 1 to 20 | Unfinished uploads per person |
| `large_upload_max_pending_gb_per_user` | 100 | 1 to 1000 | Total size of a person's unfinished uploads |

- A background task on one instance removes abandoned uploads every 15 minutes. No session lasts over 7 days, when
  storage drops staged blocks itself. The record of a finished session is kept for 30 days.
- The limits for a file sent in one request are unchanged. See [Upload size limits](UPLOAD_SIZE_LIMITS.md).
- Only GeoTIFF files can be sent this way. Other map files are loaded into memory to be read, so a larger one could be
  stored and not indexed.

### Security

- Every call reads the session and checks its owner. Permission to upload to the workspace is checked when an upload
  starts and completes, and at least once a minute between.
- **Content screening:** a large upload is refused while it is on, because screening reads a whole file and can't take
  one this size. Nothing enters unscreened.
- **Malware scanning by the storage account is not waited for.** A deployment that relies on it should leave the
  switch off.
- Session ids are random, and only their first 8 characters are logged. File names, storage paths and coordinates are
  not.

### Files

`functions_upload_sessions.py`, `route_backend_upload_sessions.py`, `functions_blob_ranges.py`,
`functions_geotiff.py`, `functions_documents.py`, `content_screening/access.py`, `background_tasks.py`, `config.py`
and `deployers/`.

## Upload or catalog

Leave data in a catalog and read it with the [Planetary Computer action](PLANETARY_COMPUTER_ACTION.md) when it is a
collection of many scenes, when it is already in cloud storage, or when one file is over the limit. Upload a file
when it is one mosaic, elevation model or scene that people will search for and ask about beside their documents.

## Deployed upload test

Run these on the reference deployment, once the upload screens are deployed, and record the results here. Then set
the default limit, block size and number of parallel blocks from them.

1. **Prepare.** Turn on Enhanced Citations and **Allow GeoTIFF Uploads Over 5 GB**. Set the person's unfinished data
   to 200 GB. Make three GeoTIFFs of about 5, 20 and 50 GB: one cloud-optimized, one striped without compression, and
   one with several bands. Use synthetic or public data.
2. **Time each file** from start to **Processing complete**, with 1, 4 and 8 blocks in parallel, and with 8, 16 and
   32 MB blocks for the 20 GB file.
3. **Load.** Send the 20 GB file from three signed-in people at once.
4. **Interrupt.** During the 20 GB file, turn off the network for five minutes, reload the page, and restart the
   application. Resume after each. Compare the SHA-256 of a download with the original.
5. **Abandon.** Leave an upload half sent, with the idle time set to 1 hour. Check that its blocks are gone from
   storage after the next clean-up.
6. **Private endpoint.** Repeat the 5 GB file with public access to the storage account off.
7. **Read.** Check the document's coordinate system, extent and bands, and ask about it in chat.

| Measure | Where to read it | 5 GB | 20 GB | 50 GB |
|---|---|---|---|---|
| Upload time and MB per second | Browser | Not run | Not run | Not run |
| Completion request time | Browser network log | Not run | Not run | Not run |
| Time to indexed | Document status | Not run | Not run | Not run |
| Application memory, highest | App Service metrics | Not run | Not run | Not run |
| Application CPU, highest | App Service metrics | Not run | Not run | Not run |
| Temporary disk used | App Service metrics | Not run | Not run | Not run |
| Storage transactions | Storage account metrics | Not run | Not run | Not run |

It passes when every file completes, a resumed file matches its original, and memory and temporary disk do not grow
with file size.

## Testing and validation

- `functional_tests/test_large_geospatial_uploads.py`: the whole path in all three scopes, resume, damaged, repeated
  and missing blocks, files that are not GeoTIFFs, ownership, lost permission, quotas, expiry, failures at each step,
  range reads, downloads, and the guards on every route.
- The same session code was run once against the Azurite storage emulator: out-of-order and repeated blocks, two
  versions of one block, resume, an exact commit, refusing to replace a stored file, removal with and without blocks,
  a file name that is not ASCII, and a file that changes while it is read. An emulator is not the service: see
  [Deployed upload test](#deployed-upload-test).

### Known limitations

- Two uploads started by one person at the same moment can pass the quota by one.
- The bytes pass through the web app, so its network is the ceiling on speed. If the measurements show that it
  matters, sending blocks straight to storage with a short-lived, write-only credential is the alternative.
