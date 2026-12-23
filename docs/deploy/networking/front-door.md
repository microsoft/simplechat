---
layout: page
title: "Publish through Front Door with a WAF"
description: "Put SimpleChat on the public internet safely: Azure Front Door with a web application firewall in front, the App Service locked to it, and SimpleChat's sign-in set to the Front Door address."
permalink: /deploy/networking/front-door/
---

Use this design when people outside your network need SimpleChat, such as a
partner organization or staff without a VPN. Azure Front Door becomes the only
public way in, its web application firewall (WAF) inspects every request, and
the App Service refuses traffic that didn't come through your Front Door.

If everyone who uses SimpleChat is on your network, you don't need Front Door.
Use a private App Service endpoint, or Application Gateway with a WAF if policy
requires one. [Choose a network design]({{ '/deploy/networking/' | relative_url }})
compares the designs.

SimpleChat's deployment templates don't create Front Door. You add it after
deployment, then point SimpleChat's sign-in at it.

## Before you start

- **Choose the Front Door tier.** Premium can reach the App Service over Private
  Link, so the App Service needs no public access at all, and it supports the
  managed WAF rule sets. Standard reaches the App Service over its public
  endpoint and supports custom WAF rules only.
- **Pick the public host name** people will use, such as `chat.contoso.com`,
  and have a certificate plan for it. Front Door can manage the certificate.
- **Collect the IP ranges** of the organizations that should get in, if access
  should not be open to everyone.
- **Have access to the app registration** SimpleChat signs in with, to add redirect URIs.

## 1. Create Front Door and point it at the App Service

1. Create an Azure Front Door profile and an endpoint.
2. Add an origin group with the App Service as its origin. Use the App
   Service's host name as the origin host header.
3. With Premium, turn on **Private Link** for the origin, then approve the
   private endpoint connection on the App Service under **Networking**.
4. Add a route for `/*` that forwards HTTPS only and redirects HTTP to HTTPS.
5. Leave **caching off** on the route. SimpleChat's pages and `/api/` responses
   are per person and must never be cached.
6. Add your custom domain and certificate.

## 2. Lock the App Service to your Front Door

- **Premium with Private Link:** turn off the App Service's public network
  access. The only way in is your Front Door's private connection.
- **Standard:** add an App Service access restriction that allows the
  `AzureFrontDoor.Backend` service tag, with an `X-Azure-FDID` header filter set
  to your Front Door's ID. Without the header filter, any Front Door could
  reach your app. Deny everything else.

{% include flow.html id="front-door-lockdown" %}

## 3. Add the WAF policy

1. Create a WAF policy for Front Door and associate it with your endpoint.
2. With Premium, add the default managed rule set and the bot manager rule set.
3. To limit access to known organizations, add a custom rule that blocks
   requests whose remote address is **not** in your approved IP ranges.
4. Add a rate limit rule for sign-in and the API if your policy calls for one.
5. Start in **Detection** mode. Use SimpleChat normally for a few days: chat,
   upload documents, delete conversations, run agents and workflows. Review the
   WAF logs for requests the rules would have blocked.
6. Add exclusions for false positives you confirm, then switch to **Prevention**.

Chat messages often contain code, SQL or markup, which managed rules can flag
as attacks. Look for blocked `POST` requests to `/api/` in the logs before you
switch. Large file uploads can also exceed the WAF's request body inspection
limit; upload your largest allowed file as part of the test.

## 4. Tell SimpleChat its public address

Behind Front Door, the App Service sees its own internal host name, not the one
people typed. Sign-in redirects built from it send people somewhere they can't
reach. In SimpleChat:

1. Open **Admin Settings > Security > Network**.
2. Turn on **Behind Azure Front Door or a load balancer**.
3. Enter the **Front Door URL**: the scheme and host only, such as
   `https://chat.contoso.com`.
4. On the app registration in Microsoft Entra ID, add two redirect URIs: the URL
   itself, and the URL followed by `/getAToken`. Add them **before** you save the
   setting, or sign-in fails with a redirect mismatch.
5. Save.

[Security settings]({{ '/admin/security/' | relative_url }}#network) describes the setting.

## 5. Test the whole path

- Sign in through the public address from outside your network, and from an
  address outside your approved ranges, which should be blocked.
- Chat, upload a document, and delete a conversation. `DELETE` requests must
  reach the app; a 501 or 403 from Front Door means a rule or route is blocking
  them.
- Browse straight to the App Service's own host name. It should refuse you.

Then work through the [network edge checklist]({{ '/deploy/networking/edge-checklist/' | relative_url }}).
