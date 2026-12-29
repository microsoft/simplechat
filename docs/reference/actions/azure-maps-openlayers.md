---
layout: page
title: "Azure Maps OpenLayers"
description: "Reference for the Azure Maps OpenLayers SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: azure-maps-openlayers -->

{% include media.html src="reference/actions-azure-maps-openlayers-configuration.png" alt="The Configuration step of the Add Action wizard for Azure Maps, showing the built-in action notice, the Azure Maps subscription key field, and a Test Connection button." title="Azure Maps OpenLayers action configuration" capture="Capture the Azure Maps OpenLayers action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Draws maps in chat from places, routes and areas an agent knows about. The action has two map sources:

- **Azure Maps** (the default): each reply gets its own map, drawn from the action's result, with Azure Maps tiles
  loaded through SimpleChat using the action's subscription key.
- **SimpleChat shared map server**: each conversation gets one live map that the agent builds up over several turns.
  The agent opens the map, adds places in phases, updates or retracts what it got wrong, and each reply shows a card
  saying what changed. People open the live map beside the chat. Available from version **1.0.75**.

## When to use it

- **Choose it when** an answer is about locations: sites, a route, or a service area. It can also look up a place, a route or the area within reach of a point.
- **Choose something else when** people need full GIS editing or geocoding of whole files.

## Example request

> Show our five warehouse locations on a map and outline the delivery area around each.

## What an admin sets up

- An Azure Maps subscription key, or a deployed shared map server turned on under **Shared Map Server**.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- Agents enabled with `enable_semantic_kernel`.
- For the Azure Maps source: an Azure Maps account, and either its subscription key or managed identity access to it.
- For the shared map server source: a deployed map server, turned on by an admin under Admin Settings, Actions,
  **Shared Map Server** (`enable_shared_map_server`). The action itself needs no key.
- Users also need access to the action through workspace or governance policy where applicable.


## Configuration overview

Choose the **Map source** in Configuration. For Azure Maps, choose the **Azure Maps service** the account is in, set up **Authentication** with a subscription key or [managed identity](#sign-in-with-managed-identity), then run the connection check from the same section after the credential is present. For the shared map server, Authentication shows no key field: SimpleChat reaches the map server with its own identity, and the map server reaches Azure Maps with its own. Actions saved before the choice existed use Azure Maps.

The service, managed identity and location lookups are chosen in the V2 interface. The classic wizard offers the map source and
a subscription key, and saving an action there keeps those choices.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Sign in with managed identity

From version **1.0.347**, an action with the Azure Maps source can sign in with SimpleChat's own identity, so no key is
stored. It covers tiles, location lookups and the connection check.

1. In the Azure portal, open the Azure Maps account, then **Access control (IAM)**. Give the identity of SimpleChat's
   App Service the **Azure Maps Data Reader** role.
2. On the account's **Authentication** page, copy the **Client ID**.
3. In the action, choose the **Azure Maps service** the account is in: Global, United States or Europe data residency,
   or Azure Government.
4. Choose **Managed identity** as the sign-in method and paste the client ID.
5. Run the connection check. A new role can take a few minutes to work.

Managed identity works only with those four service addresses.

## Troubleshoot the connection check

With the shared map server source, the check loads one basemap tile through the map server. It fails with a message
when shared maps are off, the URL or audience is wrong, or the map server doesn't accept SimpleChat's identity.

With the Azure Maps source, the check requests a road tile through SimpleChat with the action's sign-in.
It reports success only when Azure returns HTTP 200 with an image content type.
If the first tile returns **HTTP 204 (No Content)**, SimpleChat tries one different tile
using the time remaining in the connection check's request timeout budget.

If both tiles return 204, Azure was reached but did not return tile content, so map
image retrieval remains unverified. This response is not a sign-in rejection.
Try the check again; if it persists, check Azure Maps service availability.
HTTP 401 or 403 follows a separate failure path: verify the action's subscription key
and that it belongs to the intended Azure Maps account. With managed identity, check the
role and the account's client ID.

The alternate-tile check was implemented in version **0.261.453**. It does not change
tile rendering in chat or prove why Azure returned no content for a particular request.

## Modern interface editor cleanup

The Modern interface editor no longer offers ad hoc custom fields for this action. Use **Advanced → JSON** only when reviewing preserved legacy values that are not part of the supported Azure Maps setup.

## What people see in chat

The map appears under the agent's reply, in personal conversations and in group conversations
that receive the reply. In both the classic and the new chat it opens fitted to every marker, path
and area, and people can pan, zoom and click a point to read its label and description.

The new chat also shows a point's details on hover, has a **Full screen** button, and lists
everything on the map as text under **List what the map shows**. There the mouse wheel zooms only
with Ctrl (Cmd on a Mac), so scrolling a conversation never zooms a map by accident.

From **1.0.439**, when an admin allows Ask AI on maps, a map in an answer has an **Edit** button. A person describes a change,
and it becomes a new version of that map without a new message. The agent reads the version that is kept.

## Shared maps

With the shared map server source, the agent has these functions instead of `create_map_visualization`:

| Function | What it does |
|---|---|
| `open_map` | Opens the conversation's map, or creates one with a first phase. |
| `start_phase` | Starts the next phase when the work moves to a new stage. The previous phase closes. |
| `add_to_map` | Adds points, paths and areas to the current phase. A feature with the same source record is skipped, or updated with `on_duplicate` `update`. |
| `update_map_feature`, `retract_map_feature` | Corrects or retracts one feature. A retracted feature stays in the map's history. |
| `get_map_summary` | Phases, counts and recent changes, so the agent can see what's already there. |
| `show_map` | Points the conversation at the map, optionally as it stood at an earlier version. |
| `export_map` | Saves the map, or chosen phases of it, as a GeoJSON or KML file in the conversation. From 1.0.478. |
| `set_basemap` | From 1.0.460. Sets the map's background: streets, satellite or none. Needs map server 0.4.0 or later. |
| `add_map_layer`, `update_map_layer`, `remove_map_layer` | From 1.0.460. Add imagery that a [Planetary Computer action](planetary-computer.md) prepared, change its title, opacity, visibility or order, or take it off. From 1.0.468, a layer can also be an uploaded [GeoTIFF](../../explanation/features/GEOTIFF_SUPPORT.md), which needs map server 0.12.0. From 1.0.480, an agent is told how many layers the person it works for may not see, and can't change them. Offered only while **Imagery Layers on Maps** is on in Admin Settings. Only the V2 interface draws them. |
| `add_document_features_to_map` | From 1.0.465. Draws every feature of an uploaded map file as a layer, in one color or colored by a property, with a legend. The file has to be in a workspace the person can read and uploaded while **Enhanced Citations** is on. Anyone who can open the map sees the layer. Needs map server 0.11.0 or later. From 1.0.486 it also draws a GeoJSON file that a [Geospatial action](geospatial.md) saved in the conversation, such as computed cells colored by a score, which needs map server 0.14.0. `update_map_layer` and `remove_map_layer` work on these layers too. Only the V2 interface draws them. |
| `compare_map_layers` | From 1.0.471. Opens two of the map's imagery layers side by side with a divider, in the V2 interface. It changes nothing on the map. Offered while **Allow Comparing Imagery Layers** is on too. |

A map belongs to the conversation's scope: the person's own, or the group's in a group conversation, where Owners,
Admins and Document Managers can change it and other members can view it.

From **1.0.367**, the map is also listed in that workspace's **Documents**, tagged `map`. Open its details to view it, chat
with it, share it or duplicate it. In a conversation where someone selects a map they can only view, the agent can read it
and show it but not change it. If the map was deleted, `open_map` starts a new one.

Each change leaves a card under the reply with the map's title, the phase, what was added, updated or retracted, and the
version. **Open map at this point** shows the map as it stood after that change, and **Open live map** follows it. In
the new chat the map opens in a panel beside the conversation, or full screen, with each phase as a layer you can hide,
a legend by category, a timeline to replay earlier versions, and changes outlined as they arrive. The map button in the
conversation header opens it too. The classic chat opens the map on a page of its own.

From **1.0.438**, when an admin turns it on, the map has an **Ask AI** tab. People who can change the map describe a change
there, and everyone who can open it can ask questions. It works on the map alone and adds nothing to the conversation.

From **1.0.434**, the map's **History** tab lists every change. Its owner, or an Owner or Admin of the map's group, can undo
one change or restore an earlier version there. Agents can't do either; ask them to correct a feature instead. Each undo and
restore is itself a change in the history.

### Download a shared map

{% include media.html src="reference/actions-azure-maps-download.png" alt="A shared map open in the new interface with its Download menu showing GeoJSON, for GIS tools and other apps, and KML, for Google Earth. A line below says the file holds the version and phases on screen, without imagery and photos." title="Download a shared map" capture="Capture the shared map panel with the Download menu open." %}

From **1.0.449**, **Download** on the map saves its places, routes and areas as **GeoJSON**, for GIS tools, or **KML**, for
Google Earth. The file holds the version and the phases on screen, so replay the timeline or hide a phase first to choose
what goes in. It leaves out imagery, photos and the names of the people who added places, and it says what it left out.

From **1.0.478**, you can also ask for the file: "Map the inspection sites and give me the map as KML". The agent saves the
map as it stands then, and the file is listed under the answer. Someone who may only view the map can ask for it too.

A map that belongs to one reply has **Download GeoJSON** below it, unless it shows only imagery.

## Location lookups

From version **1.0.346**, an action can look places up in Azure Maps, with either map source. Without lookups, an agent
only has the coordinates in the conversation, a document or its own memory. With them, it asks Azure Maps and maps the
answer.

### Turn them on

Lookups are off until both of these are done, because Azure Maps bills each one:

1. An admin turns on **Allow Location Lookups** under Admin Settings, Actions, **Azure Maps Location Lookups**, and sets
   how many lookups a person and a conversation can make.
2. The action's Configuration turns on the lookups it should offer.

| Switch on the action | Functions it adds |
|---|---|
| **Look up places, addresses and time zones** | `find_place`, `describe_location`, `get_timezone` |
| **Get routes and reachable areas** | `get_route`, `get_reachable_area` |
| **Find places nearby** | `search_nearby` |

With the Azure Maps source, lookups use the action's own sign-in. With the shared map server source, they go
through the map server, which needs version **0.2.0** or later and an Azure Maps account.

### What each one does

| Function | What it returns | Limits |
|---|---|---|
| `find_place` | Places that match a name or address, with coordinates, address and confidence. | Up to 10 matches |
| `describe_location` | The nearest address or area to a point. | |
| `search_nearby` | Places of a kind near a point, nearest first. | Up to 25 places within 50 km |
| `get_route` | Distance, duration, each leg and the route's line. Driving, truck or walking. | 2 to 25 stops, up to 2,000 points |
| `get_reachable_area` | The area within a travel time or distance. Driving or truck. | Up to 120 minutes or 200 km |
| `get_timezone` | The time zone, UTC offset and local time at a point. | |

When a name could mean more than one place, the agent gets every match and is told to show them and ask, not to choose.
A route with more points than it returns is simplified, and the result says from how many points to how many.

### Privacy and cost

What a person looks up is sent to Azure Maps. SimpleChat's logs record which lookup ran, how long it took and how many
results it had, and never the address, place or coordinates. The lookup and its result stay in the conversation, like
any other tool call. Each lookup is one billed Azure Maps transaction.

### When a lookup doesn't work

| Message | What to do |
|---|---|
| Location lookup isn't configured | The shared map server runs without an Azure Maps account. Deploy it again with `-AzureMapsMode existing` or `new`. |
| The shared map server is an earlier version | Deploy the map server again to update it. |
| Azure Maps refused this action's sign-in | Check the subscription key, or the role and client ID, with Test connection. |
| Has used its location lookups for now | Wait for the time shown, or have an admin raise the limit. |

## Photos and facts on a point

A point can carry a photo of the place and labelled facts about it, so a reader sees the evidence
for a location where it sits on the map instead of matching it up from the reply text. An agent
sends them with each item in `locations_json`:

- `image_url`: an `https` link to the photo. Links that are not `https` are left out, and the
  action's result tells the agent how many it dropped.
- `image_caption`: what the photo shows, used as its caption and its alternative text.
- `fields`: a list of `{label, value}` pairs, such as a reading's time or a transponder ID.

The new chat shows the photo, caption and facts with the point's details, opens the photo full
size when it is clicked, and lists the facts and a thumbnail under **List what the map shows**.
The classic chat shows the point's label and description only.

Tiles load through SimpleChat, so the browser never receives the Azure Maps key. The tile link
stored with a reply expires after four hours and is reissued whenever the conversation is opened,
so maps in older replies keep loading.

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
