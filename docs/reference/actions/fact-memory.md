---
layout: page
title: "Fact Memory"
description: "Reference for the Fact Memory SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: fact-memory -->

{% include media.html src="reference/actions-fact-memory-configuration.png" alt="Fact Memory action setup or assignment UI." title="Fact Memory action" capture="Capture the Fact Memory action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Stores, updates, deletes, and retrieves persistent facts for agent context.

## When to use it

- **Choose it when** an agent should remember a preference or background fact across conversations, such as a person's region or report format.
- **Choose something else when** the information is a secret, a password, or regulated personal data: don't store it as a memory.

## Example request

> Remember that my team reports in euros, and use that in every summary you write for me.

## What an admin sets up

- **Fact Memory** under Admin Settings > Chat > Chat Experience, on by default. People can review their memories in their profile.

## Where it's used

- **Ordinary chat** uses saved memories on its own, with or without agents.
- **Agents** you attach it to can save, change, and read memories as one of their tools.

## Before you start

- Built-in storage; controlled by `enable_fact_memory_plugin` and user memory preferences.
- The setting lives in [Chat settings]({{ '/admin/chat/#fact-memory-section' | relative_url }}), not in Agents & Actions. Enabling it does not require agents or actions, and standard chat uses memories on its own.
- Assigning this action to an agent lets the agent read and write memories as part of its own tool calls.
- Users also need access to the action through workspace or governance policy where applicable.

## Orchestration context

Since **0.261.104**, private-conversation orchestration also recalls enabled saved
instructions and relevant embedded facts when planning, editing a plan, and
answering. This automatic context is read-only; it does not require assigning
the action to an agent and does not autosave or backfill memory embeddings.
Current requests override saved preferences. Scope and membership are rechecked
before answering, and memory provenance remains available in citations.

Shared conversations, including their hidden backing records, do not receive
this automatic memory context.

## Configuration overview

Assign/enable the built-in memory action; no external service fields are required.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
