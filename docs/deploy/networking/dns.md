---
layout: page
title: "DNS for private deployments"
description: "The four things that must resolve in a private SimpleChat deployment, from which network, and how to test them."
permalink: /deploy/networking/dns/
---

Most private deployments that fail, fail at name resolution. The app is
healthy, but a name resolves to a public address where a private one is
expected, or doesn't resolve at all from the network that asks. Four things
must resolve correctly.

## What must resolve, and from where

| What | Must resolve from | To |
| --- | --- | --- |
| **Each Azure service** SimpleChat uses (Cosmos DB, AI Search, Storage, the models and the rest) | The App Service's integrated virtual network | The service's private endpoint address |
| **SimpleChat's own host name** | Every network people sign in from | The App Service private endpoint, or your gateway or Front Door when one sits in front |
| **Microsoft Entra sign-in endpoints** | People's browsers and the App Service | Microsoft's public endpoints, which must stay reachable |
| **Every system an action, agent or File Sync calls** | The App Service's integrated virtual network | An address with a network path to it |

The private DNS zone for each service is listed in
[Deploy on private endpoints]({{ '/deploy/networking/private-endpoints/' | relative_url }}#private-dns-zones).

## Resolving private zones from your own network

People on your network need to resolve SimpleChat's private name, and your DNS
servers don't know about Azure private DNS zones by default. Two common
patterns:

- **Azure DNS Private Resolver** in the virtual network, with conditional
  forwarders on your DNS servers that send the `privatelink` zones to it.
- **DNS forwarders** you run in Azure, such as virtual machines, with the same
  conditional forwarding.

{% include flow.html id="dns-resolution" %}

Link each private DNS zone to the virtual network the resolver or forwarder
sits in. If your organization keeps central private DNS zones in a hub, reuse
them at deployment instead of creating new ones; the `PRIVATE_DNS_ZONE_CONFIGS`
value takes their resource IDs.

## Keep sign-in reachable

SimpleChat signs people in through Microsoft Entra ID. If your DNS filtering or
firewall blocks the Microsoft sign-in host names, people land in a sign-in loop
that ends in HTTP 401. It looks like an outage, but nothing in SimpleChat's logs
explains it. Allow the Entra endpoints for your cloud: `login.microsoftonline.com`
in Azure Commercial and `login.microsoftonline.us` in Azure Government.

## Reaching systems on your network

Actions, agents and File Sync call other systems from the App Service's
integrated virtual network. A target works when:

- its name resolves from that network, through a private DNS zone linked to it
  or your own DNS servers; and
- a network path exists, through VNet peering, a private endpoint, VPN,
  ExpressRoute or an approved firewall.

A system that answers only on a private IP, such as a server behind a reverse
proxy, works the same way. One pattern links a private DNS zone to the
integrated network and points an A record at a firewall that forwards to the
proxy. Routing straight from the integrated network is simpler where your
network allows it.

## Test from the right place

Test from the same network the failing request comes from. A workstation that
gets a public address while the app expects a private one, or a proxy that
inspects TLS, produces symptoms that look like an application bug.

- **For a service:** open the App Service's console (SSH or Kudu) and run
  `nslookup <service host name>`. The answer should be a private address.
- **For SimpleChat itself:** run `nslookup <your SimpleChat host name>` from a
  machine on the user's network.
- **For an action that fails without a clear error:** search Application
  Insights for the action's calls and their errors. A name or connection error
  there points to DNS or routing, not permissions.

Related: [security troubleshooting]({{ '/security/troubleshooting/' | relative_url }}).
