---
layout: page
title: "Text"
description: "Reference for the Text SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: text -->

{% include media.html src="reference/actions-text-configuration.png" alt="Text action setup or assignment UI." title="Text action" capture="Capture the Text action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Provides Semantic Kernel text functions with invocation logging.

## When to use it

- **Choose it when** an agent's workflow needs a deterministic text change.
- **Choose something else when** rewriting or summarizing is needed: the model does that without a tool.

## Example request

> Convert this list of product codes to uppercase and remove the extra spaces.

## What an admin sets up

- **Enable Text Action** under Built-in Actions, on by default.

## Where it's used

- **Every local agent**, while its switch is on, in chat and in workflows that run an agent.

## Before you start

- No credentials; controlled by `enable_text_plugin`.
- Users also need access to the action through workspace or governance policy where applicable.

## Configuration overview

No service-specific configuration beyond enabling/assigning the action.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
