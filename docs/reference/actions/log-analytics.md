---
layout: page
title: "Log Analytics"
description: "Reference for the Log Analytics SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: log-analytics -->

{% include media.html src="reference/actions-log-analytics-configuration.png" alt="The Log Analytics configuration pane showing workspace ID, cloud and API endpoint fields, Managed Identity authentication with a note about the Log Analytics Reader role, and a Test Connection button." title="Log Analytics action configuration" capture="Capture the Log Analytics action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Discovers Azure Log Analytics table schemas and runs read-only KQL queries against one workspace.

## When to use it

- **Choose it when** you want to investigate operational telemetry, errors, or performance in plain language.
- **Choose something else when** you want business data: use the action for the database that holds it.

## Example request

> How many failed requests did the API log in the last 24 hours, by status code?

## What an admin sets up

- The Log Analytics workspace ID.
- The app's managed identity, a service principal, the signed-in person's access, or a key, with read access to the workspace.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- Workspace ID plus identity, user, service principal, or key access.
- Users also need access to the action through workspace or governance policy where applicable.


## Configuration overview

Set Workspace ID, Cloud, optional endpoints, and Authentication Method. The internal `query_history` cache is not shown as a configurable field because it is runtime state, not an owner-controlled setting.

Connection testing appears in **Authentication**, after credentials. The Modern interface editor no longer offers ad hoc custom fields; preserved legacy values remain available in **Advanced → JSON**.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
