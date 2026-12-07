---
layout: latest-release-feature
title: Telemetry for Investigating a Run
description: Two switches with automatic turn-off timers send detailed orchestration and Cosmos throughput telemetry only while you investigate, and run records now say why a plan or an answer check went the way it did.
section: Latest Release
generated_from_catalog: true
---

Current release version for Telemetry for Investigating a Run: **1.0.0**

Orchestration Harness Telemetry Logging and Cosmos Throughput Telemetry Logging, under Logging & Health, are off by default. While off, each sends one summary record per turn, attempt, failure or refresh; while on, they add the detail records that made up about two thirds of what one test run sent to Application Insights. Run records say which planned documents a calculation left unread, how many documents each step reads and why an answer check did not pass, and each turn keeps a record of its model calls and attempts with codes and counts only. Deployments can also opt into Azure Monitor Private Link Scope in either cloud.

## Why It Matters

This matters because you can investigate a run in detail when you need to, without paying to send every detail all the time.

## How to Try It

1. Open Admin Settings > Logging & Health and review the two telemetry switches.
2. Before a run you want to investigate, turn on Orchestration Harness Telemetry Logging with a timer.
3. Read the run's records in Application Insights afterwards, and let the timer turn the switch off.
4. Turn on Cosmos Throughput Telemetry Logging only while you tune throughput.

## Where to Find It

- **Open Harness Telemetry** &mdash; Turn on detailed orchestration telemetry with a timer.
- **Open Throughput Telemetry** &mdash; Turn on detailed Cosmos throughput telemetry with a timer.
