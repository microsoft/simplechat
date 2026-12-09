---
layout: page
title: "Wait"
description: "Reference for the Wait SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: wait -->

{% include media.html src="reference/actions-wait-configuration.png" alt="Wait action setup or assignment UI." title="Wait action" capture="Capture the Wait action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Provides wait/sleep behavior with invocation logging.

## When to use it

- **Choose it when** a workflow or tool chain must space out calls on purpose, such as between polls of a slow service.
- **Choose something else when** nothing needs to wait: pauses only add time.

## Example request

> Check the export job status, wait 30 seconds, and check again until it's done.

## What an admin sets up

- **Enable Wait Action** under Built-in Actions, on by default.

## Where it's used

- **Every local agent**, while its switch is on, in chat and in workflows that run an agent.

## Before you start

- No credentials; controlled by `enable_wait_plugin`.
- Users also need access to the action through workspace or governance policy where applicable.

## Configuration overview

No service-specific configuration beyond enabling/assigning the action.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
