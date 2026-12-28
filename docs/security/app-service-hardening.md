---
layout: page
title: "App Service hardening"
description: "App Service settings that tighten SimpleChat's transport and management surface, what the deployment already sets, and why client certificates belong at a gateway."
permalink: /security/app-service-hardening/
---

SimpleChat doesn't handle TLS itself. App Service terminates it in front of the
app, so tightening transport settings needs no change to SimpleChat. Change
them on the App Service, then test sign-in and chat from every kind of client
you support: browsers, the Teams app, and anything that calls the API.

## What the deployment sets

| Setting | Value | Where |
| --- | --- | --- |
| HTTPS only | On | App Service **Configuration > General settings** |
| HTTP/2 | On | Same |
| FTP and FTPS | Off | Same |
| Anonymous blob access | Off | Storage account **Configuration** |
| Redis minimum TLS | 1.2 | Azure Cache for Redis |

## What you can tighten

- **Minimum TLS version.** App Service accepts TLS 1.2 by default. You can raise
  the minimum to 1.3 once every client supports it.
- **Cipher suites.** App Service lets you set a minimum cipher suite. Pick the
  strongest your clients support.
- **Remote debugging.** Keep it off in production.
- **Access restrictions.** Allow only the networks or the Front Door that should
  reach the app; see [choose a network design]({{ '/deploy/networking/' | relative_url }}).
- **Management access.** Limit who holds Contributor on the App Service. They
  can change its settings, including how sign-in works.

Security scanners often flag these settings. Map each finding to a row above
before you change anything else.

## Client certificates (mutual TLS)

Don't set incoming client certificates to **Require** on the App Service.
App Service then refuses every request that doesn't present a certificate,
including the step that returns people from Microsoft Entra sign-in, so nobody
can sign in.

If your policy requires client certificates, terminate mutual TLS at
Application Gateway or another gateway in front of SimpleChat. Give that gateway
a defined process for issuing and validating certificates, and pass traffic to
the App Service over its private endpoint.

{% include flow.html id="mutual-tls" %}

Related: [network edge checklist]({{ '/deploy/networking/edge-checklist/' | relative_url }}),
[security troubleshooting]({{ '/security/troubleshooting/' | relative_url }}).
