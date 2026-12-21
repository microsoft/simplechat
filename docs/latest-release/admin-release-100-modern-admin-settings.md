---
layout: latest-release-feature
title: Admin Settings in the Modern Interface
description: Every Admin Settings group now works in the modern interface, on a full-width page that shows which sections are configured, need configuration, are off or are missing a prerequisite.
section: Latest Release
generated_from_catalog: true
---

Current release version for Admin Settings in the Modern Interface: **1.0.0**

An On this page list beside the cards gives each section's status and counts the ones that need attention, and the category list collapses to icons. The switch a section depends on is highlighted, dependent settings are indented beneath it, and a section that others rely on lists them under Used by. Security, Workspaces, AI Models, Inbound MCP, Scale and Backup & Recovery, which once showed only switches, are complete, and Conversation History adds three summarization settings. A Documents readiness checklist shows whether workspaces, AI Search, embeddings and Document Intelligence are all set up, with a link to whatever is missing. Setup guides for roles, health checks and API documentation open from their section headers, /admin/settings/<section> links straight to a section, and Admin Settings sits in the account menu under your name.

## Why It Matters

This matters because you can read the state of the whole deployment from one page and fix what needs attention without opening every section.

## How to Try It

1. Open Admin Settings from the account menu at the bottom of the navigation rail.
2. Scan the On this page list for sections marked Needs configuration or Prerequisite missing.
3. Open a section that others rely on, such as Redis Cache, and follow its Used by links.
4. Open the setup guides in Logging & Health for health checks and API documentation.
5. Collapse the category list to icons when you want more room for the cards.

## Where to Find It

- **Open Logging & Health** &mdash; Open the health check and API documentation setup guides.
- **Open Redis & Caching** &mdash; See which sections rely on Redis Cache under Used by.
