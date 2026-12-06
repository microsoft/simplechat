---
layout: latest-release-feature
title: Scale and Backup & Recovery in the Modern Interface
description: Redis, Cosmos and Backup & Recovery settings now work in the modern interface, with confirmations before every change that costs money or overwrites data.
section: Latest Release
generated_from_catalog: true
---

Current release version for Scale and Backup & Recovery in the Modern Interface: **1.0.0**

Scale covers Redis Cache with a connection test, Redis Metrics with a read-only explorer, Conversation Cache, document access index metrics, Cosmos maintenance, throughput with guardrails and manual scaling, and a container workbench where each policy is edited in place. Backup & Recovery adds a Start Here checklist, full and partial backups, the schedule and retention, a six-step migration wizard, a backup inventory with restore, the Cosmos DB editor and job history. Restore and migration run only from a current, passing review, with typed confirmations. Cosmos Maintenance can also switch new chat streams to replay-only indexing to cut their write cost.

## Why It Matters

This matters because the operations that protect and scale a deployment sit on the same page as its other settings, with guardrails that ask before acting.

## How to Try It

1. Open Admin Settings > Backup and work through the Start Here checklist.
2. Set the backup schedule and retention window, then queue a backup and follow it in job history.
3. Before a restore or migration, run its review and type the confirmation it asks for.
4. Open Cosmos to check maintenance tasks and the throughput guardrails.
5. Consider replay-only indexing in Cosmos Maintenance if Redis is not enabled.

## Where to Find It

- **Open Backup** &mdash; Work through the readiness checklist and schedule backups.
- **Open Cosmos** &mdash; Run maintenance tasks and review throughput guardrails.
