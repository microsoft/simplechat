---
layout: page
title: "Choose a network design"
description: "Pick how people reach SimpleChat: privately on your network, privately behind a web application firewall, or publicly through Azure Front Door with a WAF."
permalink: /deploy/networking/
---

SimpleChat deploys with public endpoints by default. Most organizations move it
onto private endpoints so its Azure services talk to each other only inside a
virtual network, then decide how people reach the app itself. That second
decision is the one this page helps with.

{% include flow.html id="network-designs" %}

## Compare the designs

| Design | Choose it when | What you add |
| --- | --- | --- |
| **Private on your network** | Everyone who uses SimpleChat is on your network, a VPN, ExpressRoute or your security service edge. | Private endpoints for every service, including the App Service, and private DNS your users can resolve. Nothing sits in front of the app. |
| **Private behind a web application firewall** | Your policy requires a WAF in front of internal applications. | An Application Gateway with WAF in your virtual network, pointing at the App Service private endpoint. |
| **Public through Front Door** | People outside your network need access, such as partner organizations or staff without VPN. | Azure Front Door Premium with a WAF policy. Lock the App Service so it accepts traffic only from your Front Door. Restrict the WAF to approved IP ranges when access should not be open to everyone. |

The designs differ only in how people reach the app. Behind any of them, the
back-end services can stay on private endpoints.

## What every design needs

- **Microsoft Entra sign-in stays reachable.** People's browsers and the app must
  both reach the Microsoft sign-in endpoints. Blocking them produces a sign-in
  loop that ends in HTTP 401.
- **The edge passes the app's traffic unchanged.** Allow every HTTP method the
  app uses on `/api/` paths, including `DELETE`, and don't cache them. The
  [network edge checklist]({{ '/deploy/networking/edge-checklist/' | relative_url }})
  lists each item.
- **Actions and agents can reach their targets.** Calls to external systems
  leave from the App Service's integrated virtual network. Each target must
  resolve through DNS from that network and have a network path to it.

## Where to go next

- [Deploy on private endpoints]({{ '/deploy/networking/private-endpoints/' | relative_url }}): turn on private networking with azd, Bicep or the PowerShell scripts.
- [DNS for private deployments]({{ '/deploy/networking/dns/' | relative_url }}): what must resolve, from where.
- [Publish through Front Door with a WAF]({{ '/deploy/networking/front-door/' | relative_url }}): the public design, step by step.
- [Enterprise networking, step by step]({{ '/guides/enterprise-networking/' | relative_url }}): build the network by hand, service by service.
- [Security at a glance]({{ '/security/' | relative_url }}): how networking fits with identity, data protection and monitoring.
