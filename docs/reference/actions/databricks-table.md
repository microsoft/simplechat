---
layout: page
title: "Databricks Table"
description: "Reference for the Databricks Table SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: databricks-table -->

{% include media.html src="reference/actions-databricks-table-configuration.png" alt="Databricks Table action setup or assignment UI." title="Databricks Table action" capture="Capture the Databricks Table action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Compatibility wrapper for legacy `databricks_table` manifests.

## When to use it

- **Choose it when** you maintain an existing Databricks table action.
- **Choose something else when** you're setting up something new: use Databricks.

## Example request

> Show me last week's rows from the sales summary table.

## What an admin sets up

- Nothing new: existing records keep working, and the type isn't offered for new actions.

## Where it's used

- **Agents** that already have it attached, in chat and in workflows that run those agents.

## Before you start

- Existing legacy manifest with key auth; the create-action UI hides `databricks_table`.
- Users also need access to the action through workspace or governance policy where applicable.


## Configuration overview

`databricks_table` is hidden from new-action creation. Existing actions continue to load so owners can review, edit, or migrate them, but new governed Databricks work should use [Databricks]({{ '/reference/actions/databricks/' | relative_url }}).

Connection testing, when available for an editable migrated configuration, appears in **Authentication**. The Modern interface editor no longer offers ad hoc custom fields; preserved legacy values remain available in **Advanced → JSON**.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
