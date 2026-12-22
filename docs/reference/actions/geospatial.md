---
layout: page
title: "Geospatial"
description: "Reference for the Geospatial SimpleChat action, which computes distances, areas, buffers and overlaps."
section: "Reference"
audience: user
---

<!-- action-slug: geospatial -->

{% include media.html src="reference/actions-geospatial-configuration.png" alt="The Geospatial configuration step in the Add Action wizard. It says the action computes distances, areas, buffers and overlaps inside SimpleChat, with nothing to configure and no sign-in." title="Geospatial action configuration" capture="Capture the Geospatial action configuration step in the Add Action wizard." %}

## What this action does

Computes distances, areas, buffers and overlaps on the ground, and converts coordinates between systems. The numbers come
from code, not from the model, and each one names its unit and how it was computed. Available from version **1.0.369**.

The work is done inside SimpleChat. Nothing is sent to another service.

## Why and when to use it

Use it whenever an answer states a distance, a length, an area or an overlap: how far a site is from a protected area, how
many acres a parcel covers, or how much of a 500 m buffer lies inside a flood zone. A language model that works these out
from coordinates is often wrong.

It measures straight over the ground. For a driving distance or a travel time, use the location lookups of the
[Azure Maps OpenLayers](../azure-maps-openlayers/) action.

## Before you start

- Agents enabled with `enable_semantic_kernel`.
- **Geospatial** turned on under Admin Settings, Actions (`enable_geospatial_action`). It is on by default.

## Configuration overview

There is nothing to configure and no sign-in. Give the action a name, save it, and add it to an agent.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## What the agent can do

| Function | What it returns |
| --- | --- |
| `measure_distance` | The distance between two points, or the length along a line. |
| `measure_geometry` | A polygon's area and perimeter, or a line's length, with the vertex count, bounding box and centroid. |
| `buffer_geometry` | The area within a distance of a point, line or polygon, as a shape that can be drawn on a map. |
| `relate_geometries` | Whether two shapes contain, cross, touch or miss each other, the area they share and its share of each, and the shortest distance between them. The first shape can be widened by a distance first. |
| `convert_coordinates` | Positions in another coordinate system, with the transformation used and its stated accuracy. |

Shapes are GeoJSON geometries in WGS 84, with longitude before latitude. Coordinate systems are named by code, such as
`EPSG:32610`.

Lengths are in metres, and areas in square metres. Each also comes in other units, so the model has nothing to convert:

| Measure | Also given in |
| --- | --- |
| Length | Kilometres, miles, nautical miles, feet |
| Area | Hectares, square kilometres, acres, square miles |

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

## Limits

| Limit | Value |
| --- | --- |
| Vertices in one shape | 20,000. An admin can set 100 to 100,000. |
| Buffer distance | 1,000 km |
| Width of the shapes in a buffer or comparison | 2,000 km together. Distances between points and the area of each shape have no such limit. |
| Buffer shape returned to the agent | 2,000 vertices. A larger one is measured and described, and its coordinates are left out. |
| Positions converted in one call | 1,000 |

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
| Must be a code such as EPSG:4326 | Name the coordinate system by its code. |

## Privacy

Coordinates stay inside SimpleChat and are not written to its logs. They are kept with the conversation, as the inputs of
every tool call are.
