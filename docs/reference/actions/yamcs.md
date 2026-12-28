---
layout: page
title: "Yamcs"
description: "Reference for the Yamcs SimpleChat action."
section: "Reference"
audience: user
version: "1.0.48"
---

<!-- action-slug: yamcs -->

{% include media.html src="reference/actions-yamcs-configuration.png" alt="Yamcs action setup or assignment UI." title="Yamcs action" capture="Capture the Yamcs action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Retrieves read-only Yamcs telemetry, mission database, archive, event, packet, alarm, and link information.

## When to use it

- **Choose it when** mission-control staff want to ask about spacecraft or ground-system telemetry in plain language.
- **Choose something else when** you need to send commands: the action only reads and never commands.

## Example request

> Plot BatteryVoltage1 over the last 15 minutes and tell me if it dipped below nominal.

## What an admin sets up

- The Yamcs server URL, instance, processor, and retrieval limits.
- A username and password, an API key or bearer token, or no sign-in, as the server requires, plus proxy credentials if a proxy sits in front.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- Yamcs server URL, instance, processor, auth method, and retrieval limits.
- If the server sits behind a reverse proxy that challenges callers, the username and password that proxy expects.
- Users also need access to the action through workspace or governance policy where applicable.


## Configuration overview

Set Server URL, Instance, Processor, primary Yamcs Authentication Method, credentials, Max Rows, Timeout, Verify TLS, and optional read-only archive SQL.

**Instance** is the one Yamcs instance every function of the action reads. From **1.0.48** an agent cannot name another instance in a call. To give an agent several instances, add one Yamcs action per instance and assign each one to the agent.

Reverse proxy credentials now live in **Authentication** under **Reverse proxy authentication**, not in Configuration. Turn that switch on only when a proxy in front of Yamcs challenges SimpleChat before the request reaches Yamcs. The proxy username, password, or reusable identity fields appear there when needed.

Connection testing appears in **Authentication**, after both Yamcs and optional proxy credentials. The Modern interface editor no longer offers ad hoc custom fields; preserved legacy values remain available in **Advanced → JSON**.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## TLS verification

**Verify TLS** is enabled by default so the action checks the HTTPS server's
identity against its trusted CA bundle. As of Development **0.261.442**, the
selected setting is honored during connection testing, initial login, action
requests, and token renewal, including when an environment CA bundle is configured.

Disabling verification is an explicit diagnostic choice that weakens server
identity checks; a failed verified connection is never retried without
verification. For organization-issued certificates, use the
[existing container CA workflow](../../guides/docker-customization.md#custom-certificate-authorities)
with verification enabled. That certificate mechanism and the destination checks
below are unchanged.

## Reaching a Yamcs server behind an authenticating proxy

Ground segments often publish Yamcs through a reverse proxy, such as Apache, that
challenges every request with HTTP Basic authentication against a directory before the
request reaches Yamcs at all. Yamcs behind that proxy frequently has no authentication of
its own. Without a way to answer the proxy challenge, SimpleChat cannot reach such a server
even though the Yamcs configuration is correct.

**Reverse Proxy Authentication** covers that case. Turning it on makes the action send an
HTTP Basic `Authorization` header on every request, which satisfies the proxy and is then
consumed before Yamcs sees it. Leave it off when you reach Yamcs directly, such as a local
simulator, so no unnecessary credential is sent.

### Destination checks and existing proxy configurations

Implemented in version: **0.261.435** (`application/single_app/config.py`).

The action still connects to the configured Yamcs/proxy Server URL; enabling
reverse-proxy authentication adds credentials, not a localhost routing hop.
A reachable private proxy FQDN remains valid. Apache forwarding to localhost on
its own machine is not the same as SimpleChat requesting localhost.

The destination guard refuses loopback, link-local and cloud infrastructure
targets, even when DNS or a redirect hides the address. In Azure App Service,
a localhost Server URL points to the SimpleChat worker/container, not a remote
Yamcs server or simulator. Expose a simulator through an appropriate reachable
service endpoint rather than treating an operator's localhost as a server URL.

Unchanged connections retain their credentials, supported Verify TLS behavior,
timeouts and reusable/personal identity sources. No Authentication plus proxy
Basic auth and API Key plus proxy Basic auth remain supported. Changing the
connection origin requires explicit credential replacement or clearing; rotating
credentials at the same origin does not.

See [connection destinations and compatibility]({{ '/guides/workspace-agents-and-actions/' | relative_url }}#connection-destinations-and-compatibility)
for redirect and deployment-wide forward-proxy upgrade considerations.

### Which authentication methods it can be combined with

HTTP Basic authentication uses the `Authorization` header, and so do two of the Yamcs
authentication methods. That makes some combinations impossible rather than merely
unsupported:

| Yamcs Authentication Method | Works with proxy Basic auth | Why |
|---|---|---|
| No Authentication | Yes | Yamcs sends nothing, so the header is free for the proxy. This is the usual case for a proxied dev or mission server. |
| API Key | Yes | The Yamcs API key travels in the `x-api-key` header, leaving `Authorization` for the proxy. |
| Username and Password | No | Yamcs exchanges the credentials for a bearer token carried in `Authorization`, and the token request itself would be refused by the proxy. |
| Access Token | No | The bearer token also needs `Authorization`. |

Choosing a blocked combination is reported when you save the action and when you use
the Authentication connection check, so the conflict surfaces before an agent depends on it.

### Supplying the proxy credential

The proxy username and password can be entered directly on the action. The password is
stored in Key Vault, never in the action document, and is never returned to the browser.

Where the credential expires and is reissued, which is common for directory-issued
temporary passwords, select a **Reusable Identity** instead. The action then stores only a
reference, and the credential is maintained once under **Workspace → Identities**. Rotating
it there updates every action that points at it, so a new password does not require editing
the action. Only username and password identities appear in this list, because HTTP Basic
authentication is always a username and password pair.

An ordinary reusable identity resolves within the workspace that owns the action.
A personal action paired with a personal identity therefore uses that person's own
credential; a group/global reference remains a group/global credential.

### Each user's personal identity

Fixed/Implemented in version: **0.261.333** (`application/single_app/config.py`).

For a shared global or group action, choose **Each user's personal identity** as
the credential source when every operator must sign in independently. Service
and proxy sources are separate. A proxy-only deployment can keep Yamcs
**No Authentication** and request only the user's proxy username/password.
A directly authenticated Yamcs deployment can instead request its service
username/password, API key, or bearer token.

Chat requests the missing identity when the action is actually used. The user
selects an existing compatible personal identity or saves a new one in the
credential card, then chooses **Save and continue**. The shared action and agent
are unchanged, and completed work is not replayed. This works with direct action
orchestration as well as an agent assigned to the action.

Personal credentials use configured Key Vault storage when enabled, otherwise
existing Cosmos identity storage. They are not conversation messages. Users can
complete this setup for an authorized shared action even when personal workspace
authoring is disabled.

Personal sources retain the proxy/service header restrictions above. Save the
action and use it in chat to check a personal identity; ordinary draft connection
testing cannot substitute a shared credential for it.

See [Use your own credentials with a shared action]({{ '/guides/personal-action-credentials/' | relative_url }}).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
