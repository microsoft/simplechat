---
layout: page
title: "Time"
description: "Reference for the Time SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: time -->

{% include media.html src="reference/actions-time-configuration.png" alt="Time action setup or assignment UI." title="Time action" capture="Capture the Time action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Provides time-related functions with invocation logging.

## When to use it

- **Choose it when** an answer depends on today's date, such as "what's due this week".
- **Choose something else when** nothing time-related is needed: leave it on, it costs nothing until used.

## Example request

> Which of these contracts expire within 30 days of today?

## What an admin sets up

- **Enable Time Action** under Built-in Actions, on by default.

## Where it's used

- **Every local agent**, while its switch is on, in chat and in workflows that run an agent.

## Before you start

- No credentials; controlled by `enable_time_plugin`.
- Users also need access to the action through workspace or governance policy where applicable.

## Configuration overview

No service-specific configuration beyond enabling/assigning the action.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
