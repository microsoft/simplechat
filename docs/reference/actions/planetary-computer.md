---
layout: page
title: "Planetary Computer"
description: "Reference for the Planetary Computer SimpleChat action, which searches Earth-observation imagery."
section: "Reference"
audience: user
---

<!-- action-slug: planetary-computer -->

{% include media.html src="reference/actions-planetary-computer-configuration.png" alt="The Configuration section of a Planetary Computer action in the V2 interface, with the public data catalog as the source, two allowed collections, an empty list of render presets, and 50 as the most scenes per search." title="Planetary Computer action configuration" capture="Capture the Configuration section of a Planetary Computer action in the V2 interface with the public data catalog selected and one allowed collection entered." %}

## What this action does

Lets an agent search satellite imagery, elevation, land cover and other Earth-observation data by place and date, and
describe what it finds. Available from version **1.0.364**.

An action reads one of two catalogs:

| Catalog source | What it reaches | Sign-in |
| --- | --- | --- |
| **Planetary Computer data catalog** (the default) | Microsoft's public catalog, with Sentinel-2, Landsat, elevation, land cover and more than a hundred other collections | None |
| **GeoCatalog** (Planetary Computer Pro) | Your organization's own GeoCatalog resource | SimpleChat's managed identity |

## Why and when to use it

Use it when an answer depends on which imagery exists for a place and time: the latest low-cloud scene over a site, the
land cover years available for a county, or what bands a collection has. It returns facts about scenes, not pixel values,
and it does not draw scenes on a map.

## Before you start

- Agents enabled with `enable_semantic_kernel`.
- An admin has turned on **Planetary Computer** under Admin Settings, Actions (`enable_planetary_computer_action`). It is
  off by default, and the type is not listed until it is on.
- For a GeoCatalog: an admin adds the action as a global action. See
  [Set up imagery search]({{ '/guides/set-up-imagery-search/' | relative_url }}).

## Configuration overview

| Field | What to enter |
| --- | --- |
| Catalog source | The public data catalog, or a GeoCatalog. |
| GeoCatalog URI | Shown for a GeoCatalog. The address of the resource, such as `https://name.id.region.geocatalog.spatio.azure.com`. |
| Allowed collections | Collection ids the action may read, one per line, such as `sentinel-2-l2a`. Empty allows every collection. |
| Allowed render presets | Preset names the action offers, one per line. Empty offers every preset a collection has. |
| Most scenes per search | From 1 to 50. A search returns 10 unless the agent asks for more. An admin can set a lower limit for every action. |

Add and change this action in the V2 interface. The classic interface doesn't offer this action type.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## What the agent can do

| Function | What it returns |
| --- | --- |
| `list_collections` | Collections in the catalog, with id, title, description, time span, extent and licence. A keyword narrows the list. |
| `describe_collection` | A collection's bands or assets with resolution, the fields a search can filter on, its licence, and its render presets. |
| `search_scenes` | Scenes over an area and period, with date, cloud cover and extent. The area is a bounding box or a GeoJSON geometry. |
| `describe_scene` | One scene's properties, footprint and assets. |
| `prepare_map_layer` | From 1.0.460. One scene, or 2 to 10 as a mosaic, ready for the Azure Maps action to put on a map. It changes no map itself. Offered only while **Imagery Layers on Maps** is on in Admin Settings. |

Dates are read as UTC. A date with no time means the whole day.

## Render presets

A preset is a named way of drawing a collection. `describe_collection` lists the presets with what each one shows and its
legend, so an agent can say which view suits a question.

| Preset | Collections | What it shows |
| --- | --- | --- |
| `natural_colour` | Sentinel-2 L2A, Landsat Collection 2 L2 | True colour |
| `shortwave_infrared` | Sentinel-2 L2A | Burn scars, and ground hidden by smoke |
| `ndvi` | Sentinel-2 L2A, Landsat Collection 2 L2 | Vegetation index, from -1 to 1 |
| `nbr` | Sentinel-2 L2A, Landsat Collection 2 L2 | Burn index, from -1 to 1 |
| `land_cover_classes` | Annual land use and land cover (`io-lulc-annual-v02`) | Named land cover classes |
| `default` | Any collection with a published view | The collection's own first published view |

A GeoCatalog collection offers the render options configured on it there, under their own ids.

## What people see in chat

{% include media.html src="reference/actions-planetary-computer-scenes.png" alt="A scene list under a reply, titled Sentinel-2 Level-2A, with four scenes. Each row shows the date, cloud cover, extent and scene id, and a line below names the data providers and licence." title="Scenes found by a search" capture="Capture a scene list card under a chat reply, with several low-cloud scenes listed." %}

In the V2 interface, a search adds a card under the reply with each scene's date, cloud cover, extent and id, and the data's providers and
licence. The card says when the catalog has more scenes than it shows.

## Troubleshoot the connection check

The check reads the catalog's collection list and reports how many collections there are.

| Message | What to do |
| --- | --- |
| Planetary Computer actions are turned off | Ask an admin to turn on **Planetary Computer** under Admin Settings, Actions. |
| Only a global action can read a GeoCatalog | Ask an admin to add the action under **Global Actions**. |
| Enter the GeoCatalog URI from its Azure resource | Copy the URI again from the resource. It has no path after the host name. |
| The GeoCatalog refused SimpleChat's identity | Give SimpleChat's managed identity the **GeoCatalog Reader** role on the resource. |
| The catalog could not be reached | Check that the deployment's outbound network rules allow the catalog's host. |

## Privacy

The place, dates and filters of a search are sent to the catalog. SimpleChat does not write the searched area or filters
to its logs. They are kept with the conversation, as the inputs of every tool call are.
