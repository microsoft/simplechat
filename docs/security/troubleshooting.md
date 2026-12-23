---
layout: page
title: "Security troubleshooting"
description: "Symptoms that security and network controls cause in SimpleChat, what usually causes each, and what to check first."
permalink: /security/troubleshooting/
---

Security and network controls fail in ways that look like application bugs.
Find the symptom, then check the cause before you change SimpleChat.

{% include diagrams/troubleshoot-tree.html %}

| Symptom | Usual cause | Check |
| --- | --- | --- |
| Sign-in loops and ends in HTTP 401 | DNS filtering or a firewall blocks Microsoft sign-in | That people's networks resolve and reach the Entra sign-in endpoints; see [DNS]({{ '/deploy/networking/dns/' | relative_url }}#keep-sign-in-reachable) |
| "Need admin approval" at sign-in | Graph permissions without admin consent | Grant admin consent on the app registration; see [identity and access]({{ '/security/identity-and-access/' | relative_url }}#sign-in) |
| Someone in the right group still can't get in | They're in a group nested inside the assigned group | Only direct members get the role |
| Sign-in fails with a redirect mismatch behind Front Door | Redirect URIs not registered for the public address | Both the Front Door URL and the URL with `/getAToken`; see [Front Door]({{ '/deploy/networking/front-door/' | relative_url }}#tell-simplechat-its-public-address) |
| The connection resets before the app loads | A workstation proxy or TLS inspection | Proxy settings, TLS inspection rules, App Service access restrictions |
| Deleting documents or conversations fails in production only, often with 501 | Something in front of the app blocks `DELETE` | Method rules and caching on `/api/`; see the [edge checklist]({{ '/deploy/networking/edge-checklist/' | relative_url }}) |
| The app loses its Cosmos DB connection | TLS inspection re-signs Cosmos DB traffic | Bypass inspection for `documents.azure.com` (`documents.azure.us` in Azure Government) |
| A model returns 403 citing virtual network or firewall rules | A model resource, such as a new Foundry resource, has no private endpoint | A private endpoint and DNS record for every model resource; see [services you add later]({{ '/deploy/networking/private-endpoints/' | relative_url }}#services-you-add-later) |
| An admin can't fetch the model list | The app registration lacks Cognitive Services User | Add the role, or enter deployment names by hand |
| The container won't start, or Cosmos DB authentication fails | Missing data roles, or key access turned off by policy while SimpleChat uses keys | Role assignments for the current identity; switch to managed identity |
| Documents seem missing after a redeployment | A recreated App Service got a new identity | Reassign roles; see [after a redeployment]({{ '/security/managed-identity-and-roles/' | relative_url }}#after-a-redeployment) |
| Nobody can sign in after client certificates were turned on | App Service requires a certificate nobody presents | Move mutual TLS to a gateway; see [App Service hardening]({{ '/security/app-service-hardening/' | relative_url }}#client-certificates-mutual-tls) |
| An action fails without a clear error | DNS or no network path from the integrated network | The action's calls and errors in Application Insights |
| "Certificate verification failed" calling an internal system | The system's certificate authority isn't trusted | Add the CA chain to the container; see [Docker customization]({{ '/guides/docker-customization/' | relative_url }}). Don't turn verification off. |
| Deployment fails on model capacity | Not enough quota in the region | Request quota, or deploy models in another region |
