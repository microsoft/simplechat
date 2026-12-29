---
layout: page
title: "Geospatial"
description: "Reference for the Geospatial SimpleChat action, which computes distances, areas and overlaps, searches map files and saves shapes as a file."
section: "Reference"
audience: user
---

<!-- action-slug: geospatial -->

{% include media.html src="reference/actions-geospatial-configuration.png" alt="A new Geospatial action in the V2 interface. The action type is chosen, a description says what agents can do with it, and only a name and a description are filled in." title="Geospatial action configuration" capture="Capture the Identity and type section of a new Geospatial action in the V2 interface." %}

## What this action does

Computes distances, areas, buffers and overlaps on the ground, and converts coordinates between systems. The numbers come
from code, not from the model, and each one names its unit and how it was computed. Available from version **1.0.386**.
From **1.0.478** it also saves points, lines and areas as a GeoJSON file.

From version **1.0.387** it also finds, counts and ranks the features of an uploaded map file: GeoJSON, KML, KMZ, GPX,
GeoPackage or a zipped shapefile.

The work is done inside SimpleChat. Nothing is sent to another service.

## Why and when to use it

Use it whenever an answer states a distance, a length, an area or an overlap: how far a site is from a protected area, how
many acres a parcel covers, or how much of a 500 m buffer lies inside a flood zone. Use it too when an answer depends on
which features of a file are near a place, or on how many there are. A language model that works these out
from coordinates is often wrong.

It measures straight over the ground. For a driving distance or a travel time, use the location lookups of the
[Azure Maps OpenLayers](../azure-maps-openlayers/) action.

## Before you start

- Agents enabled with `enable_semantic_kernel`.
- **Geospatial** turned on under Admin Settings, Actions (`enable_geospatial_action`). It is on by default.
- To read an uploaded map file: **Enhanced Citations** turned on before the file is uploaded, and the file in a personal,
  group or public workspace. SimpleChat keeps a file's features only then. See
  [Read an uploaded map file](#read-an-uploaded-map-file).

## Configuration overview

There is nothing to configure and no sign-in. In the V2 interface, give the action a name, save it, and add it to an
agent. The classic interface doesn't offer this action type.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## What the agent can do

| Function | What it returns |
| --- | --- |
| `measure_distance` | The distance between two points, or the length along a line. |
| `measure_geometry` | A polygon's area and perimeter, or a line's length, with the vertex count, bounding box and centroid. |
| `buffer_geometry` | The area within a distance of a point, line or polygon, as a shape that can be drawn on a map. |
| `relate_geometries` | Whether two shapes contain, cross, touch or miss each other, the area they share and its share of each, and the shortest distance between them. The first shape can be widened by a distance first. |
| `convert_coordinates` | Positions in another coordinate system, with the transformation used and its stated accuracy. |
| `summarize_features` | How many features an uploaded map file has and their total area and length, for the whole file or a part of it, and by the values of a property. It also lists the file's layers and properties. |
| `find_features` | The features of a file inside an area, crossing a shape or within a distance of one, and with given property values. |
| `nearest_features` | The features of a file closest to a point, with the distance to each. |
| `raster_values` | From 1.0.468. Each band's value in an uploaded GeoTIFF at up to 50 places, such as the elevation at a point. |
| `raster_statistics` | From 1.0.468. The lowest, highest, mean and median value of one band of a GeoTIFF over an area, or the share of each class. A large area is sampled, and the answer says so. |
| `create_geojson_file` | A GeoJSON file in the conversation, holding the features it is given with their properties. From 1.0.486 an Azure Maps action can draw the file as a layer colored by one of them. |

Shapes are GeoJSON geometries in WGS 84, with longitude before latitude. Coordinate systems are named by code, such as
`EPSG:32610`.

Lengths are in metres, and areas in square metres. Each also comes in other units, so the model has nothing to convert:

| Measure | Also given in |
| --- | --- |
| Length | Kilometres, miles, nautical miles, feet |
| Area | Hectares, square kilometres, acres, square miles |

## Read an uploaded map file

```mermaid
flowchart LR
    Up["Map file uploaded<br/>to a workspace"] --> EC{"Enhanced Citations<br/>on?"}
    EC -- "Yes" --> Keep["Features kept,<br/>one by one"]
    EC -- "No" --> Index["Text index only"]
    Keep --> Fn["Find, count and<br/>rank features"]
    Index --> No["The action says the<br/>features were not kept"]
    Fn --> Calc["Calculate with a feature<br/>by its number"]
```

| The file | Can the action read its features? |
| --- | --- |
| In a workspace, uploaded with Enhanced Citations on | Yes |
| In a workspace, uploaded with Enhanced Citations off | No. Turn it on and upload the file again. |
| Uploaded before version 1.0.387 | No. Upload the file again. |
| Attached only to a chat | No. Upload it to a workspace. |
| A shared map an agent made, listed in Documents | No. It has no file. |

The agent asks for the file's layers and properties first, then filters on them. A filter can combine:

| Part | Example |
| --- | --- |
| Layer | `parcels` |
| Property | `priority` is High or Medium; `acres` is at least 10; `name` contains "ridge" |
| Place | Inside an area, crossing a shape, or within 500 m of one |

Every match is counted, also when an answer lists only some of them. Totals of area and length are of whole features,
including any part outside the place asked about.

Each feature has a number. To measure a feature or compare it with something, the agent names it by that number, so its
coordinates are never copied through the model.

**Example.** "How far is the proposed site from the nearest protected area in this file, and how much of a 2 km buffer
overlaps it?" The agent calls `nearest_features` with the site, then `relate_geometries` with the site, the number of the
feature it found, and a buffer of 2,000 m.

## How a number is computed

```mermaid
flowchart LR
    Ask["How much of the 500 m buffer<br/>is protected land?"] --> Agent["Agent"]
    Agent -- "shapes and distance" --> Action["Geospatial action"]
    Action --> Q{"Does it need<br/>a flat plane?"}
    Q -- "No: distance, length, area" --> G["Geodesic<br/>on the WGS 84 ellipsoid"]
    Q -- "Yes: buffer, overlap, contains" --> P["Local projection<br/>centred on the shapes"]
    P --> G2["Overlap measured<br/>geodesically"]
    G --> N["Value + unit + method"]
    G2 --> N
    N --> Answer["Answer quotes the number"]
```

| Result | Method |
| --- | --- |
| Distance, length, perimeter, area | Geodesic, on the WGS 84 ellipsoid. The edge between two positions is the shortest path over the ground. |
| Buffer, contains, intersects, touches | Planar, in a projection centred on the shapes. The result gives the centre and the largest scale error over their extent. |
| Overlap area, length inside | The overlap is found in that projection, then measured geodesically. |

## Save shapes as a file

Ask for the file in the request, for example "Buffer each site by 500 m and give me the buffers as GeoJSON". The file is
listed under the answer, where you can download it. It opens in GIS tools.

In a planned answer, SimpleChat lists a file only when the action saved it. If you asked for a file and it was not saved,
the answer says so.

The file is kept with the conversation, like every other file an answer makes. This needs the storage account that holds
generated chat files.

## Limits

| Limit | Value |
| --- | --- |
| Vertices in one shape | 20,000. An admin can set 100 to 100,000. |
| Buffer distance | 1,000 km |
| Width of the shapes in a buffer or comparison | 2,000 km together. Distances between points and the area of each shape have no such limit. |
| Buffer shape returned to the agent | 2,000 vertices. A larger one is measured and described, and its coordinates are left out. |
| Positions converted in one call | 1,000 |
| Features listed in one answer | 500. An admin can lower it. Counts and totals always cover every match. |
| Coordinates in one answer | 2,000 vertices. A larger feature gives its extent and vertex count. |
| Features tested against a place in one call | 2,000,000 vertices |
| Features in one saved file | 2,000, in up to 512 KB of text |

A polygon is taken as the smaller side of its ring, so a shape larger than half the Earth is not supported.

## Shapes that are not valid

A polygon that crosses itself, or whose ring is not closed, is reported with the reason and is not measured. The agent can
ask for a repair. The result then says what changed, and the answer should too.

## Troubleshoot a refused calculation

| Message | What to do |
| --- | --- |
| Geospatial actions are turned off | Ask an admin to turn on **Geospatial** under Admin Settings, Actions. |
| Is not a valid shape | Correct the shape, or ask the agent to repair it and to say what changed. |
| Has latitude outside -90..90 | The positions are probably latitude first. Put longitude first. |
| Is too wide to compute this accurately | Use a smaller area, or measure each shape on its own. |
| The features were not kept | Turn on Enhanced Citations, then upload the file again. |
| This file was attached to the chat and not kept | Upload the file to a workspace. |
| The file has no property named | Ask the agent which properties the file has. Names must match exactly. |
| Must be a code such as EPSG:4326 | Name the coordinate system by its code. |
| Names a coordinate system other than WGS 84 | Ask the agent to convert the positions before it saves the file. |
| The file could not be saved | Ask an admin to check the storage account for generated chat files. |

## Privacy

A person's access to a file is checked each time its features are read.

Coordinates stay inside SimpleChat and are not written to its logs. They are kept with the conversation, as the inputs of
every tool call are.
