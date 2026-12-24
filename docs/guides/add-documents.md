---
layout: showcase-page
title: "Add Documents"
permalink: /guides/add-documents/
menubar: docs_menu
accent: blue
eyebrow: "How-To Guide"
description: "Use this guide when you need a practical, repeatable workflow for adding files to personal, group, or public workspaces and making them searchable."
hero_icons:
  - bi-file-earmark-arrow-up
  - bi-folder2-open
  - bi-search
hero_pills:
  - Personal, group, and public scopes
  - Searchable after processing completes
  - Classification and citations supported
hero_links:
  - label: "Document tutorial"
    url: /guides/upload-and-manage-documents/
    style: primary
  - label: "Admin overview"
    url: /admin_configuration/
    style: secondary
section: "Guides"
redirect_from:
  - /how-to/add_documents/
---

Treat uploads as an ingestion workflow, not just a file transfer. The target workspace, enabled services, and metadata choices determine whether the file becomes grounded chat context, searchable workspace content, or an item waiting on a missing dependency.

<section class="latest-release-card-grid">
		<article class="latest-release-card">
				<div class="latest-release-card-icon"><i class="bi bi-folder2-open"></i></div>
				<h2>Choose the right workspace</h2>
				<p>Upload into the personal, group, or public scope that matches who should discover and cite the file later.</p>
		</article>
		<article class="latest-release-card">
				<div class="latest-release-card-icon"><i class="bi bi-file-earmark-check"></i></div>
				<h2>Prepare a clean source file</h2>
				<p>Clear filenames, readable text, and well-structured documents make extraction, chunking, and retrieval more reliable.</p>
		</article>
		<article class="latest-release-card">
				<div class="latest-release-card-icon"><i class="bi bi-hourglass-split"></i></div>
				<h2>Wait for processing to finish</h2>
				<p>Uploads are only useful for grounding after extraction, indexing, and metadata processing complete successfully.</p>
		</article>
		<article class="latest-release-card">
				<div class="latest-release-card-icon"><i class="bi bi-check2-square"></i></div>
				<h2>Verify searchability</h2>
				<p>Test retrieval from the workspace UI or chat flow so you know the document is ready before relying on it in user workflows.</p>
		</article>
</section>

<div class="latest-release-note-panel">
		<h2>Uploads depend on the search and extraction stack</h2>
		<p>If workspace grounding is enabled, document ingestion usually depends on embeddings, Azure AI Search, and Document Intelligence being configured correctly. Optional features like enhanced citations, speech, or video support add more dependencies on top of that core path.</p>
</div>

## Recommended upload flow

1. Pick the destination workspace based on who should be able to discover the file.
2. Confirm the file type is supported and the document is readable enough for extraction.
3. Upload the file and watch for processing completion in the workspace experience.
4. Add or verify metadata such as classification, title, or extraction results when your environment uses them.
5. Run a search or grounded chat prompt to confirm the document is discoverable.

## Upload OneNote notes

From version **0.261.142** on the React v2 branch, workspace uploads accept `.one` sections and `.onepkg`
notebook exports. A package becomes one document, with section and page titles
retained in its searchable text. Use this when a notebook contains typed notes
or tables you want to reference alongside other workspace documents.

In React v2, use **My workspace > Documents > Upload** or drag the export onto
the document list. Expand **Supported file types** to see the enabled formats.
Group and public uploads still use their existing workspace pages.

Upload from the workspace page, not the chat attachment picker. Check the file
size against the configured upload limit, and wait for processing to finish
before querying it. Handwriting, image OCR, and embedded attachments are excluded;
media-only notes will not provide searchable text. Respect your organization's
OneNote export and sensitivity-label policies.

See [Native OneNote Ingestion](https://github.com/microsoft/simplechat/blob/13db876626a043e2c7b30f054354f07c9a1633b9/docs/explanation/features/ONENOTE_INGESTION.md) for
deployment requirements, processing limits, and failure guidance.

## Upload map data

Personal, group and public workspaces and chat accept `.geojson` files from version **1.0.338**, and KML,
KMZ, GPX, GeoPackage and zipped shapefiles from version **1.0.366**.
Each point, line and polygon is indexed with its properties and exact coordinates, so you can ask
about the features and, where an agent has the Azure Maps action, have them drawn on a map.

| To upload | Choose |
| --- | --- |
| GeoJSON | The `.geojson` file |
| Google Earth | The `.kml` or `.kmz` file |
| A GPS recording | The `.gpx` file |
| GeoPackage | The `.gpkg` file. Every feature layer is indexed |
| Imagery, elevation or another raster | The GeoTIFF `.tif` file, from version **1.0.393**, in a workspace |
| Shapefile | One `.zip` with the `.shp`, `.shx`, `.dbf` and `.prj` files. Add the `.cpg` file if there is one |

Coordinates in another coordinate system are converted to WGS 84 longitude and latitude. The file normally
says which system it uses: for a shapefile, that is the `.prj` file. If it doesn't, you choose the system, as
described in [Choosing a coordinate system](#choosing-a-coordinate-system). In the V2 interface, select the document and look under
**Map data** to check the system, how it was converted and the layers found.

A GeoTIFF is indexed by where it is, its resolution and its bands, so you can find it and ask about those.
Its preview is under **Map data**, from version **1.0.453**. From version **1.0.468**, choose **Show on map** in its details
to see it on a map, when your admin has turned imagery layers on. A large file is ready sooner if you export it as a
cloud-optimized GeoTIFF.
Its map coordinates have to be inside the `.tif`: export it again if they are in a separate file. A TIFF
without them is read as a picture.

A `.zip` file is accepted only as a shapefile. If a file is refused, the error says what to correct.

See [Geospatial vector formats](../explanation/features/GEOSPATIAL_VECTOR_FORMATS.md) for limits and accuracy,
[GeoJSON upload support](../explanation/features/GEOJSON_UPLOAD_SUPPORT.md) for what is indexed,
and [GeoTIFF support](../explanation/features/GEOTIFF_SUPPORT.md) for rasters.

### Choosing a coordinate system

From version **1.0.399**, a map file that doesn't name its coordinate system is kept in the workspace with the
status **Coordinate system needed**. It can't be searched or drawn until someone chooses the system. SimpleChat
never guesses one, because a wrong system puts every feature in the wrong place.

![The choice in the V2 details pane: a search for "utm 18n", the matching system selected, and where it puts the file]({{ '/images/choose-coordinate-system.png' | relative_url }})

1. Open the choice. In the V2 interface, select the document and look under **Coordinate system**. In
   the classic interface, select **Choose coordinate system** on the document.
2. Search by name, area or EPSG code, for example `utm 18n`, `pennsylvania` or `32618`.
3. Select a system. If the file gives its extent, you see where that system would put it. Check that this is the
   right part of the world.
4. Select **Use this system**. The file is read again and indexed. If its coordinates don't fit the system, the
   document goes back to **Coordinate system needed** and says why, so you can choose another.

If you don't know the system, look for a note, a metadata file or a `.prj` file that came with the data, or ask
whoever made it. These clues help you check an answer, but don't settle it:

| The coordinates look like | Often means |
| --- | --- |
| Between -180 and 180, and -90 and 90 | Longitude and latitude, usually WGS 84 (`EPSG:4326`) |
| Six digits, then seven digits | A UTM zone, in metres. The zone depends on the place |
| Up to about 20 million either way | Web Mercator (`EPSG:3857`), used by web maps |
| Other large numbers | A national or state grid, in metres or feet |

To correct a choice later, use **Change coordinate system** in the document's details (V2) or its menu (classic).
It is offered only for a file that names no system itself.

You can choose for your own files. In a group or public workspace, Owners, Admins and Document Managers can.
A file attached to a chat without a workspace copy has to name its system.

## Metadata choices that improve retrieval

- Use descriptive filenames so citations are meaningful.
- Apply document classification when the workspace relies on category-based filtering.
- Review extracted fields if the environment surfaces metadata extraction results.
- Keep duplicates and outdated copies under control so retrieval does not split relevance across nearly identical files.

## When a file uploads but does not show up in chat

- Verify the workspace type you uploaded to matches the scope you are searching.
- Confirm the document finished processing rather than remaining in an in-progress or failed state.
- Check that embeddings, Azure AI Search, and Document Intelligence are configured if the environment uses grounded retrieval.
- Review the admin settings for file-type restrictions, classification requirements, or disabled workspace features.

## Related guides

- [Uploading and Managing Documents]({{ '/guides/upload-and-manage-documents/' | relative_url }})
- [Document Classification Tutorial]({{ '/guides/classify-documents/' | relative_url }})
- [Application Workflows]({{ '/reference/application-workflows/' | relative_url }})
- [Troubleshooting]({{ '/troubleshooting/' | relative_url }})
