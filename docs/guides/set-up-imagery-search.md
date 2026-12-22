---
layout: page
title: "Set up imagery search"
description: "Let agents search satellite imagery from the public Planetary Computer catalog or your own GeoCatalog."
section: "Guides"
audience: admin
version: "1.0.364"
---

## What this does

The [Planetary Computer action]({{ '/reference/actions/planetary-computer/' | relative_url }}) lets agents search satellite
imagery, elevation, land cover and other Earth-observation data by place and date. This guide turns it on and connects it
to one of its two catalogs. Available from version **1.0.364**.

## Choose a catalog

| Use | When |
| --- | --- |
| The public Planetary Computer data catalog | You want Sentinel-2, Landsat, elevation, land cover and other open data. It needs no account. |
| Your own GeoCatalog | Your organization keeps imagery in Planetary Computer Pro. |

You can create one action for each and give an agent both.

## Turn on the action type

1. Open **Admin Settings**, **Actions**, **Planetary Computer**.
2. Turn on **Enable Planetary Computer Actions**.
3. Set **Most scenes per search** if you want a limit below 50 for every action.
4. Save.

If your deployment restricts outbound traffic, allow HTTPS to `planetarycomputer.microsoft.com` for the public catalog, or
to your GeoCatalog's host.

## Connect the public catalog

1. Add an action and choose **Planetary Computer**.
2. Keep **Catalog source** on **Planetary Computer data catalog (public)**.
3. To keep agents to certain data, list the collection ids under **Allowed collections**, such as `sentinel-2-l2a`.
4. Select **Test Connection**. It reports the number of collections it read.
5. Save, then add the action to an agent.

People with permission to create actions can also do this in their own or a group workspace.

## Connect a GeoCatalog

SimpleChat reads a GeoCatalog with its own managed identity, so only an admin can add this as a global action.

1. In the Azure portal, open the GeoCatalog resource and copy its URI.
2. On the same resource, open **Access control (IAM)** and give SimpleChat's managed identity the **GeoCatalog Reader**
   role. Assign it on this resource only, not on the resource group or subscription.
3. In SimpleChat, open **Admin Settings**, **Actions**, **Global Actions**, and add a **Planetary Computer** action.
4. Set **Catalog source** to **GeoCatalog (Planetary Computer Pro)** and enter the URI.
5. Select **Test Connection**, then save.

Everyone who can use the action can read whatever that identity can read in the GeoCatalog. Use **Allowed collections** to
narrow the action, and [governance]({{ '/admin/governance/' | relative_url }}) to choose who may use it.

### Azure Government

Both catalogs can be used from Azure Government. A GeoCatalog there has a URI that ends in `geocatalog.spatio.azure.us`,
and SimpleChat requests its token for that cloud. SimpleChat's GeoCatalog connection follows Microsoft's published
reference for Azure Government and has not been run against a GeoCatalog in that cloud. The public data catalog is a public
internet service outside Azure Government: check that your policies allow sending search areas and dates to it.

## Check that it works

Ask an agent that has the action: "Find Sentinel-2 scenes over Seattle in August 2026 with less than 10% cloud." The reply
names scenes with their dates and cloud cover, and lists them in a card.
