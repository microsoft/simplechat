---
layout: page
title: "Chart"
description: "Reference for the Chart SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: chart -->

{% include media.html src="reference/actions-chart-configuration.png" alt="The Chart configuration pane noting charts render with the internal Chart.js bundle, above toggles for the default chart types including line, bar, pie, doughnut, scatter, area, bubble, radar, and stacked bar." title="Chart action configuration" capture="Capture the Chart action setup or assignment UI with relevant fields visible. Redact secrets and user identifiers." %}

## What it does

Builds validated inline chart payloads for line, bar, pie, scatter, area, bubble, radar, and stacked chart variants.

## When to use it

- **Choose it when** a visual answer is easier to read than prose, such as a trend over time.
- **Choose something else when** the numbers haven't been computed yet: pair it with a data action that computes them first.

## Example request

> Chart our monthly sign-ups for this year as a line chart.

## What an admin sets up

- Nothing external: charts are drawn with SimpleChat's own chart library. Choose which chart types agents may use.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- No external credentials; rendered with SimpleChat internal Chart.js assets.
- Users also need access to the action through workspace or governance policy where applicable.

## Configuration overview

Choose the default chart types exposed to agents.

Shared wizard steps: [Common action setup steps](../#common-action-setup-steps).

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
