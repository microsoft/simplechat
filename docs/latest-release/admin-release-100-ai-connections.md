---
layout: latest-release-feature
title: AI Connections and the Model Catalog
description: Model endpoints are now connections you configure once, with models you discover, test and publish, and a Model Catalog that shows what each model can do.
section: Latest Release
generated_from_catalog: true
---

Current release version for AI Connections and the Model Catalog: **1.0.0**

A connection is one Azure OpenAI, Azure AI Foundry or custom resource: where it is, how SimpleChat signs in to it, and which of its models may be used. Each connection saves on its own, shows only the fields its provider and sign-in method need, and names the field that is wrong. Test connection and Discover models are part of editing, discovered models arrive switched off, and stored secrets are never sent back to the browser. The default chat and image models are chosen from models that can actually serve, one Foundry connection can route OpenAI, Grok and Microsoft MAI models, each model can set its request API and embedding route, and Reads images comes from capability data. The Model Catalog workbench shows each profile's capabilities, connections and evidence.

## Why It Matters

This matters because adding a model is a short, checked task, and a default that no longer resolves is refused instead of quietly falling back to another model.

## How to Try It

1. Open Admin Settings > AI Connections and add a connection, or open an existing one.
2. Choose the provider and sign-in method, then select Test connection.
3. Select Discover models, switch on the models to publish, and test each one.
4. Choose the default chat and image models from the models that can serve.
5. Open Model Catalog to check each profile's capabilities and which connected models use it.

## Where to Find It

- **Open AI Connections** &mdash; Add, test and discover models on a connection.
- **Open Model Catalog** &mdash; Review model profiles, their capabilities and their connections.
