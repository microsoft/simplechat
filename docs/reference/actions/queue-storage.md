---
layout: page
title: "Queue Storage"
description: "Reference for the Queue Storage SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: queue-storage -->

{% include media.html src="reference/actions-queue-storage-configuration.png" alt="Queue Storage action setup or assignment UI." title="Queue Storage action" capture="Capture the Queue Storage action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Sends messages to an Azure Queue Storage queue.

## When to use it

- **Choose it when** you maintain an existing action that hands work to another system through a queue.
- **Choose something else when** you need to store content: a queue isn't storage.

## Example request

> Queue a reprocessing request for invoice batch 2026-11.

## What an admin sets up

- Nothing new: existing records keep working, and the type isn't offered for new actions. It uses the app's managed identity or a key.

## Where it's used

- **Agents** that already have it attached, in chat and in workflows that run those agents.

## Before you start

- Queue endpoint and identity or key auth; the create-action UI hides `queue_storage`.
- Users also need access to the action through workspace or governance policy where applicable.


## Configuration overview

`queue_storage` is hidden from new-action creation because it is a legacy/internal integration. Existing queue manifests continue to load for review or migration where governance permits.

The Modern interface editor no longer offers ad hoc custom fields; preserved legacy values remain available in **Advanced → JSON**.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
