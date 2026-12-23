---
layout: page
title: "Deploy on private endpoints"
description: "Turn on private networking when you deploy SimpleChat: every Azure service gets a private endpoint and private DNS, and the App Service reaches them through VNet integration."
permalink: /deploy/networking/private-endpoints/
---

A private deployment keeps SimpleChat's traffic inside a virtual network. Every
Azure service SimpleChat uses gets a private endpoint and a matching private DNS
zone, so the services reach each other by private IP address. The App Service
gets a private endpoint for people coming in, and VNet integration for its own
calls out to the other services.

The default deployment uses public endpoints. You choose private networking when
you deploy, with the Azure Developer CLI, Bicep or the PowerShell scripts.

{% include diagrams/private-network.html %}

## Before you start

- **Decide whether to create a virtual network or reuse one.** The deployment can
  create a new virtual network, or reuse one your network team already manages.
  A reused network can be in another resource group or another subscription.
- **Plan two subnets.** One is for App Service VNet integration and must be
  delegated to `Microsoft.Web/serverFarms`. The other holds the private endpoints.
  When the deployment creates the network, it uses `10.0.0.0/21` with a `/24`
  for each. When you reuse a network, create both subnets first; the deployment
  does not create subnets in a network it didn't create.
- **Decide who owns private DNS.** The deployment can create every private DNS
  zone and link it to the network, or use zones you already have. Many
  organizations keep central zones in a hub subscription.
- **Plan where the deployment runs from.** After the resources are created, the
  deployment turns off their public access. Steps after that, such as
  post-deployment configuration and later updates, must run from a machine that
  can reach the private endpoints. Examples are a build agent in the network, a
  jump box, or a workstation on the VPN.
- **Use non-routable address space for a first deployment if you can.** It keeps
  the boundary small while you test. Move to routable space when agents, actions
  or File Sync need to reach systems on your network.

## Turn on private networking

### Azure Developer CLI or Bicep

Set these environment values before `azd up`, or pass the matching Bicep
parameters:

| azd environment value | Bicep parameter | What it does |
| --- | --- | --- |
| `ENABLE_PRIVATE_NETWORKING=true` | `enablePrivateNetworking` | Creates private endpoints and private DNS for each service, adds VNet integration, and turns off public access afterwards. |
| `EXISTING_VNET_RESOURCE_ID` | `existingVirtualNetworkId` | Reuse this virtual network instead of creating one. |
| `EXISTING_APP_SERVICE_SUBNET_RESOURCE_ID` | `existingAppServiceSubnetId` | The delegated subnet for App Service VNet integration. Required with an existing network. |
| `EXISTING_PRIVATE_ENDPOINT_SUBNET_RESOURCE_ID` | `existingPrivateEndpointSubnetId` | The subnet for private endpoints. Required with an existing network. |
| `PRIVATE_DNS_ZONE_CONFIGS` | `privateDnsZoneConfigs` | Reuse existing private DNS zones by resource ID, and choose whether the deployment links them to the network. Leave empty to create every zone. |
| `ENABLE_AZURE_MONITOR_PRIVATE_LINK=true` | `enableAzureMonitorPrivateLink` | Also make Application Insights and Log Analytics private through Azure Monitor Private Link Scope. Off by default. Turn it on only if every monitoring client can resolve and reach the private endpoints. |

[Azure Developer CLI deployment]({{ '/reference/deploy/azd-cli_deploy/' | relative_url }})
and [Bicep deployment]({{ '/reference/deploy/bicep_deploy/' | relative_url }}) cover the
rest of each deployment.

### PowerShell scripts

`deployers/azurecli/deploy-simplechat.ps1` covers the same choices: create or
reuse a network, the two subnet IDs, and whether to create private DNS zones or
reuse yours. See [Azure CLI with PowerShell]({{ '/reference/deploy/azurecli_powershell_deploy/' | relative_url }}).

## Private DNS zones

Each service resolves through its own private DNS zone. The deployment uses
these names:

| Service | Azure Commercial | Azure Government |
| --- | --- | --- |
| App Service | `privatelink.azurewebsites.net` | `privatelink.azurewebsites.us` |
| Cosmos DB | `privatelink.documents.azure.com` | `privatelink.documents.azure.us` |
| Azure AI Search | `privatelink.search.windows.net` | `privatelink.search.azure.us` |
| Storage (blob) | `privatelink.blob.core.windows.net` | `privatelink.blob.core.usgovcloudapi.net` |
| Key Vault | `privatelink.vaultcore.azure.net` | `privatelink.vaultcore.usgovcloudapi.net` |
| Azure OpenAI | `privatelink.openai.azure.com` | `privatelink.openai.azure.us` |
| Foundry, Document Intelligence, Speech, Content Safety | `privatelink.cognitiveservices.azure.com` | `privatelink.cognitiveservices.azure.us` |
| Container Registry | `privatelink.azurecr.io` | `privatelink.azurecr.us` |
| Azure Cache for Redis | `privatelink.redis.cache.windows.net` | `privatelink.redis.cache.usgovcloudapi.net` |
| Azure Managed Redis | `privatelink.redis.azure.net` | Not available |
| Video Indexer | `privatelink.api.videoindexer.ai` | Not available |
| Azure Monitor (with Monitor Private Link) | `privatelink.monitor.azure.com` and the `oms`, `ods` and `agentsvc` zones | `privatelink.monitor.azure.us` and the matching zones |

[DNS for private deployments]({{ '/deploy/networking/dns/' | relative_url }}) covers
what has to resolve, and from where.

## Services you add later

Anything you connect after deployment needs its own private endpoint and DNS
record, or SimpleChat can't reach it once public access is off. This includes a
new Foundry resource for more models, Speech, Video Indexer, Redis or a second
Search service. A missing endpoint usually shows up as HTTP 403 with a message
about virtual network or firewall rules, for example when an admin fetches the
model list.

For each new service:

1. Create a private endpoint in the private endpoint subnet.
2. Add its record to the right private DNS zone, or let the endpoint register it.
3. Turn off the service's public network access.
4. Give SimpleChat's managed identity the role it needs; see
   [managed identity and roles]({{ '/security/managed-identity-and-roles/' | relative_url }}).
5. Test from the App Service: name resolution first, then the feature that uses it.

## Check the deployment

- From a machine on the network, `nslookup` each service's host name and confirm
  it returns a private address.
- Sign in to SimpleChat, upload a document and ask a question about it. That one
  request touches Cosmos DB, Storage, Document Intelligence, AI Search and the
  model.
- In **Admin Settings**, fetch the model list for each model endpoint.

If something fails, start with [security troubleshooting]({{ '/security/troubleshooting/' | relative_url }}).
To build the network by hand instead, follow
[enterprise networking, step by step]({{ '/guides/enterprise-networking/' | relative_url }}).
