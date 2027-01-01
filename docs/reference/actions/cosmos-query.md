---
layout: page
title: "Cosmos Query"
description: "Reference for the Cosmos Query SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: cosmos-query -->

{% include media.html src="reference/actions-cosmos-query-configuration.png" alt="The Cosmos configuration pane showing account endpoint, database, container and partition key path fields, with Managed Identity selected as the authentication method." title="Cosmos Query action configuration" capture="Capture the Cosmos Query action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Runs read-only Azure Cosmos DB for NoSQL queries and validates Cosmos SQL-style queries.

## When to use it

- **Choose it when** reference data or records live in a Cosmos DB container and an agent should look them up.
- **Choose something else when** the data is in a relational database: use SQL Database.

## Example request

> Look up the shipping status for order 48213.

## What an admin sets up

- The Cosmos DB endpoint, database, container, and partition key path.
- The app's managed identity with data read access, or an account key.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- Cosmos endpoint, database, container, partition key path, and managed identity or account key.
- Users also need access to the action through workspace or governance policy where applicable.

## Configuration overview

Set account/container fields, auth method, optional field hints, max items, timeout, and test the connection.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
