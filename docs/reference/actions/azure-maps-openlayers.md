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

- **Choose it when** an answer is about locations: sites, a route, or a service area.
- **Choose something else when** people need full GIS editing or broad geocoding.

## Example request

> Show our five warehouse locations on a map and outline the delivery area around each.

## What an admin sets up

- An Azure Maps subscription key, or a deployed shared map server turned on under **Shared Map Server**.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- Agents enabled with `enable_semantic_kernel`.
- For the Azure Maps source: an Azure Maps subscription key.
- For the shared map server source: a deployed map server, turned on by an admin under Admin Settings, Actions,
  **Shared Map Server** (`enable_shared_map_server`). The action itself needs no key.
- Users also need access to the action through workspace or governance policy where applicable.


## Configuration overview

Choose the **Map source** in Configuration. For Azure Maps, enter the subscription key in **Authentication**, then run the connection check from the same section after the credential is present. For the shared map server, Authentication shows no key field: SimpleChat reaches the map server with its own identity, and the map server reaches Azure Maps with its own. Actions saved before the choice existed use Azure Maps.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Troubleshoot the connection check

With the shared map server source, the check loads one basemap tile through the map server. It fails with a message
when shared maps are off, the URL or audience is wrong, or the map server doesn't accept SimpleChat's identity.

With the Azure Maps source, the check requests a road tile through SimpleChat using the action's subscription key.
It reports success only when Azure returns HTTP 200 with an image content type.
If the first tile returns **HTTP 204 (No Content)**, SimpleChat tries one different tile
using the time remaining in the connection check's request timeout budget.

If both tiles return 204, Azure was reached but did not return tile content, so map
image retrieval remains unverified. This response is not a subscription-key rejection.
Try the check again; if it persists, check Azure Maps service availability.
HTTP 401 or 403 follows a separate failure path: verify the action's subscription key
and that it belongs to the intended Azure Maps account.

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

A map belongs to the conversation's scope: the person's own, or the group's in a group conversation, where Owners,
Admins and Document Managers can change it and other members can view it.

Each change leaves a card under the reply with the map's title, the phase, what was added, updated or retracted, and the
version. **Open map at this point** shows the map as it stood after that change, and **Open live map** follows it. In
the new chat the map opens in a panel beside the conversation, or full screen, with each phase as a layer you can hide,
a legend by category, a timeline to replay earlier versions, and changes outlined as they arrive. The map button in the
conversation header opens it too. The classic chat opens the map on a page of its own.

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
