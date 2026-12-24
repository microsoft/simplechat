---
layout: page
title: "Managed identity and roles"
description: "Which identity SimpleChat uses for each Azure service, the roles the deployment assigns, and what to check after a redeployment or key rotation."
permalink: /security/managed-identity-and-roles/
---

SimpleChat reaches each Azure service with either its App Service managed
identity or a key. You choose per service in **Admin Settings**. Managed
identity means no secret to store or rotate, and it's the only choice when
your tenant's policy turns off key access, as many do for Cosmos DB.

{% include diagrams/identity-fanout.html %}

## Roles the deployment assigns

With managed identity, the Bicep deployment gives these roles:

| Service | Identity | Role |
| --- | --- | --- |
| Cosmos DB | App Service managed identity | Cosmos DB Built-in Data Contributor (data), Contributor on the account, and a custom role to read and change throughput |
| Azure AI Search | App Service managed identity | Search Index Data Contributor and Search Service Contributor |
| Storage | App Service managed identity | Storage Blob Data Contributor |
| Azure OpenAI | App Service managed identity | Cognitive Services OpenAI User |
| Azure OpenAI, model list | The app registration's service principal | Cognitive Services OpenAI User and Cognitive Services User |
| Document Intelligence, Speech, Content Safety | App Service managed identity | Cognitive Services User |
| Key Vault | App Service managed identity | Key Vault Secrets Officer |
| Container Registry | App Service managed identity | AcrPull |
| Azure Cache for Redis | App Service managed identity | Redis Cache Contributor; Azure Managed Redis uses a database access policy instead |
| Video Indexer | Video Indexer's own identity, on Azure OpenAI | Cognitive Services Contributor and Cognitive Services User |

For models in a Foundry resource or another subscription, see
[model endpoint identity]({{ '/guides/model-endpoint-identity-setup/' | relative_url }}).
Without the Cognitive Services User role, an admin can't fetch the model list;
enter deployment names by hand, or add the role.

## Creating Cosmos DB containers

Cosmos DB's data roles can read and write items but can't create containers.
SimpleChat creates a container it's missing, for example after an upgrade adds
one, so its identity also needs Contributor on the Cosmos DB account. The azd,
Bicep and Terraform deployments assign it. For a deployment that didn't, run
`deployers/Grant-CosmosContainerCreatePermission.ps1`, or create the missing
containers yourself.

## After a redeployment

A system-assigned identity belongs to one App Service. If the App Service is
deleted and recreated, it gets a new identity, and the old role assignments no
longer apply. Symptoms are a container that won't start, Cosmos DB
authentication errors, or documents that seem to be missing.

After recreating the App Service:

1. Find the new identity's object ID under **Identity** on the App Service.
2. Reassign every role in the table above to it.
3. Restart the app and check sign-in, chat and a document search.

A user-assigned identity survives a recreated App Service, because it's a
separate resource.

## Keys you still use

- Keep keys in Key Vault and reference them from app settings, rather than in
  plain app settings.
- Rotate them on a schedule. Azure services have two keys, so you can switch to
  the second, rotate the first and switch back without downtime.
- If SimpleChat reaches models through API Management with a subscription key,
  include that key in the schedule.

Related: [use managed identity]({{ '/guides/use-managed-identity/' | relative_url }}),
[identity and access]({{ '/security/identity-and-access/' | relative_url }}).
