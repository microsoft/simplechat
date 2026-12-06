---
layout: latest-release-feature
title: Decide How Far Chat Reaches Into Workflows
description: Separate switches decide whether chat may propose workflows, start saved ones, wait for quick ones, repeat a plan on a schedule, hand large work to a one-time workflow, or use workflow results. All are off by default.
section: Latest Release
generated_from_catalog: true
---

Current release version for Decide How Far Chat Reaches Into Workflows: **1.0.0**

Propose Workflows From Chat and Run Workflows From Chat are independent capabilities under Chat Orchestration, and both need personal workflows. Wait For Quick Workflows In Chat lets a plan use a short run's result in the same answer, and Repeat Chat Plans On A Schedule saves a finished plan as a paused workflow that replays it exactly. Hand Off Large Work From Chat starts one-time background work that keeps running with the user's access, so it has a daily limit of its own. Use Workflow Results In Chat, in Workflow settings, lets people ask about a finished run and receive results posted back. Limits cap how many workflows chat creates per user and how often they may run, Workflow Minimum Schedule Interval sets a floor for every workflow, and a plan that starts a workflow always waits for the user's approval.

## Why It Matters

This matters because each switch lets a conversation create standing work that runs later, possibly as the user in Microsoft 365, so you can open the door one step at a time.

## How to Try It

1. Check that personal workflows are on under Admin Settings > Workflow, and set Workflow Minimum Schedule Interval.
2. Under Chat Orchestration > Capabilities, turn on Propose Workflows From Chat and Run Workflows From Chat when you are ready.
3. Under Limits, set Workflows Created From Chat Per User and the minimum schedule interval for workflows created from chat.
4. Turn on Use Workflow Results In Chat in Workflow settings so results can be posted back and asked about.
5. Add Wait For Quick Workflows, Repeat Chat Plans On A Schedule and Hand Off Large Work From Chat one at a time, and set the hand-off daily limit.

## Where to Find It

- **Open Capabilities** &mdash; Turn on the workflow capabilities chat may plan.
- **Open Limits** &mdash; Cap the workflows chat creates and how often they run.
- **Open Workflow** &mdash; Set the minimum schedule interval and workflow results in chat.
