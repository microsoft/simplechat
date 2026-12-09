---
layout: hub
nav_section: security
title: "Security"
description: "How SimpleChat is secured, layer by layer, and which parts your organization configures and owns."
permalink: /security/
---

## Security at a glance

SimpleChat is an open-source application that each organization deploys into
its own Azure subscription. You choose the Azure services, regions and network
it uses, who can sign in, which sources are indexed, and how long data is kept.
It runs in Azure Commercial and Azure Government. Its capabilities are
switched on one by one in Admin Settings, so you can start with what your
authorization covers and add more as it expands. Orchestrate, actions, and
workflows are off by default, so each organization's admins manage their own
rollout.

{% include flow.html id="security-layers" %}

| Layer | How SimpleChat handles it |
| --- | --- |
| **Identity** | Everyone signs in with Microsoft Entra ID through App Service Authentication and an app registration. App roles, such as Admins and Users, are assigned to people or security groups. See [identity and access]({{ '/security/identity-and-access/' | relative_url }}). |
| **Authorization** | Personal, group and public workspaces are kept apart, and search results are filtered by what each person may see, on every turn. Admins can limit models, agents, actions and knowledge to specific people and groups, and can require approval before shared group files become searchable. |
| **Service authentication** | Each Azure service connection uses managed identity or a key, chosen in Admin Settings. Key Vault can hold the remaining secrets. See [managed identity and roles]({{ '/security/managed-identity-and-roles/' | relative_url }}). |
| **Network** | Optional private endpoints for every Azure service, App Service VNet integration for outbound calls, and private DNS. The default deployment uses public endpoints. See [choose a network design]({{ '/deploy/networking/' | relative_url }}). |
| **Transport** | The App Service accepts HTTPS only, with HTTP/2 on and FTP off. Storage blocks anonymous blob access. See [App Service hardening]({{ '/security/app-service-hardening/' | relative_url }}). |
| **Data protection** | Data stays in the Azure services and regions you deploy. Retention policies, a user agreement before upload, classification banners and message masking are available. See [data flow and privacy]({{ '/security/data-flow/' | relative_url }}). |
| **Content safety** | Azure AI Content Safety can check chat input and output against the category thresholds admins set. |
| **Monitoring and audit** | Application Insights, Log Analytics and SimpleChat's activity logs record administrative and user actions, such as retention changes and user agreement acceptances. |
| **Secure development** | CodeQL runs on pull requests, along with checks for broken access control and cross-site scripting. An outbound request policy guards against server-side request forgery. |

## Who is responsible for what

Security is shared:

- **Microsoft** runs and secures the Azure services SimpleChat is built on.
- **Your organization** owns everything you deploy and configure: the network
  design, identity and role assignments, keys and their rotation, which
  capabilities are turned on, retention, and monitoring.
- **The SimpleChat project** maintains the application code and its security
  checks. Report a vulnerability as the repository's security policy describes,
  not in a public issue.

## Network

Networking has its own pages under Deploy and operate:

- [Choose a network design]({{ '/deploy/networking/' | relative_url }}): private on your network, private behind a WAF, or public through Front Door.
- [Deploy on private endpoints]({{ '/deploy/networking/private-endpoints/' | relative_url }})
- [DNS for private deployments]({{ '/deploy/networking/dns/' | relative_url }})
- [Publish through Front Door with a WAF]({{ '/deploy/networking/front-door/' | relative_url }})
- [Network edge checklist]({{ '/deploy/networking/edge-checklist/' | relative_url }})

The settings admins change in the app are described in
[security settings]({{ '/admin/security/' | relative_url }}).
