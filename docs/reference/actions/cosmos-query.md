---
layout: page
title: "Cosmos Query"
description: "Reference for the Cosmos Query SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: cosmos-query -->

{% include media.html src="reference/actions-cosmos-query-configuration.png" alt="The Cosmos configuration pane showing account endpoint, database, container and partition key path fields, with Managed Identity selected as the authentication method." title="Cosmos Query action configuration" capture="Capture the Cosmos Query action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What this action does

Runs read-only Azure Cosmos DB for NoSQL queries and validates Cosmos SQL-style queries.

## Why and when to use it

Use it for governed lookup over one Cosmos container. Use SQL Query for relational databases.

## Before you start

- Cosmos endpoint, database, container, partition key path, and managed identity or account key.
- Users also need access to the action through workspace or governance policy where applicable.

### Give the app's managed identity read access

Assign the [**Cosmos DB Built-in Data Reader**](https://learn.microsoft.com/en-us/azure/cosmos-db/reference-data-plane-security) role on the Cosmos DB account. It is a Cosmos DB data role, so assign it with the Azure CLI rather than **Access control (IAM)**:

```powershell
az cosmosdb sql role assignment create --resource-group "YOUR-RESOURCE-GROUP" --account-name "YOUR-COSMOS-ACCOUNT" --role-definition-id "00000000-0000-0000-0000-000000000001" --principal-id "APP-OBJECT-ID" --scope "/"
```

`--principal-id` is the **Object (principal) ID** on the App Service's **Identity** page. The scope `/` covers the whole account. To limit the action to one container, use `/dbs/DATABASE/colls/CONTAINER`.

If public network access is turned off for the account, add a private endpoint and private DNS zone for it and connect the app to that network. See [Enterprise networking]({{ '/guides/enterprise-networking/' | relative_url }}). Connecting the app to a network in the Azure portal [restarts it](https://learn.microsoft.com/en-us/azure/app-service/configure-vnet-integration-enable), so choose a quiet time.

## Configuration overview

Set account/container fields, auth method, optional field hints, max items, timeout, and test the connection.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
