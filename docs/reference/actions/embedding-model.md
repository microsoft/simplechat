---
layout: page
title: "Embedding Model"
description: "Reference for the Embedding Model SimpleChat action."
section: "Reference"
audience: user
version: "0.261.106"
---

<!-- action-slug: embedding-model -->

{% include media.html src="reference/actions-embedding-model-configuration.png" alt="Embedding Model action setup or assignment UI." title="Embedding Model action" capture="Capture the Embedding Model action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Creates embeddings for supplied text through a configured embedding endpoint.
The default action uses the global AI Connections embedding default; this integration
was implemented in version **0.261.106**.

## When to use it

- **Choose it when** a specialist agent needs vectors for similarity work outside ordinary document search.
- **Choose something else when** you want document search: workspaces already embed and search documents without this action.

## Example request

> Embed these three product descriptions so I can compare how similar they are.

## What an admin sets up

- **Enable Default Embedding Model Action** under Built-in Actions, off by default.
- A default embedding model in AI Connections. It isn't offered as a new action type.

## Where it's used

- **Agents** that already have it attached, in chat and in workflows that run those agents.

## Before you start

- A configured global embedding model in AI Connections and the
  `enable_default_embedding_model_plugin` capability. Azure identity authentication
  does not require storing an API key.
- Users also need access to the action through workspace or governance policy where applicable.


## Configuration overview

`embedding_model` is hidden from new-action creation because the default embedding action is managed through the global AI Connections embedding selection and governance. Existing explicit manifests remain editable for compatibility.

The Modern interface editor no longer offers ad hoc custom fields; preserved legacy values remain available in **Advanced → JSON**.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
