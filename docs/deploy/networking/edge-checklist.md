---
layout: page
title: "Network edge checklist"
description: "What every proxy, gateway, firewall and WAF between people and SimpleChat must allow, so features don't fail only in production."
permalink: /deploy/networking/edge-checklist/
---

Whatever sits between people and SimpleChat must pass the app's traffic
unchanged. That includes Front Door, Application Gateway, a load balancer, an
API gateway, a reverse proxy, a secure web gateway, a CDN and your firewall.
When a feature fails only in production, compare the production path with a
path that works before you change anything in SimpleChat.

{% include flow.html id="edge-path" %}

## The checklist

- [ ] **Every HTTP method the API uses is allowed on `/api/` paths**: `GET`,
  `POST`, `PUT`, `PATCH` and `DELETE`. A device that blocks `DELETE` breaks
  deleting documents and conversations, often with HTTP 501 or 405.
- [ ] **`/api/` responses are never cached.** They are per person. Caching them
  shows one person's data to another, or stale results to everyone.
- [ ] **Streaming responses aren't buffered.** Chat answers stream as they're
  written. A proxy that buffers the whole response makes answers appear all at
  once at the end, or time out on long ones.
- [ ] **Time-outs allow long requests.** Large uploads and long agent or
  orchestration turns can take minutes.
- [ ] **Request body limits allow your largest upload.**
- [ ] **Microsoft Entra sign-in endpoints are reachable** from people's
  browsers and from the app.
- [ ] **TLS inspection skips the Azure services SimpleChat connects to**, if
  re-signing breaks certificate checks. Cosmos DB (`documents.azure.com`, or
  `documents.azure.us` in Azure Government) is a confirmed case: the app drops
  its database connection when the certificate is replaced.
- [ ] **SimpleChat knows its public address** when a gateway or Front Door
  changes the host name; see
  [Publish through Front Door]({{ '/deploy/networking/front-door/' | relative_url }}#tell-simplechat-its-public-address).

## Tell an edge block from an app error

To check whether a request reaches SimpleChat at all, send a harmless request
that the app can only refuse, such as deleting a document ID that doesn't exist,
through the same path that fails:

- If you get a redirect to sign-in, a 401 or a 403, the request reached
  SimpleChat.
- If you get the same error as before, such as a 501, something in front of the
  app is answering. Find it in the path.

Application Insights shows only requests that reached the app. If the failing
request isn't there, the problem is in front of it.

Related: [DNS for private deployments]({{ '/deploy/networking/dns/' | relative_url }}),
[security troubleshooting]({{ '/security/troubleshooting/' | relative_url }}).
