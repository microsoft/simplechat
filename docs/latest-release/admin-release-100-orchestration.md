---
layout: latest-release-feature
title: Roll Out Orchestrate on Your Schedule
description: Orchestrate plans and runs requests in chat for your users. Like most SimpleChat features it is off by default, and every setting it needs is in Admin Settings > Chat Orchestration.
section: Latest Release
generated_from_catalog: true
---

Current release version for Roll Out Orchestrate on Your Schedule: **1.0.0**

Turn on Chat Orchestration, then choose the approval mode (plans wait for the user, run after a countdown, or run at once) and whether users may change it, the capabilities plans may use, the limits on steps, documents and time, and the planner model from the same list as the default chat model. Orchestration reaches only capabilities that are already enabled and honors existing roles, such as those for deep research and URL access, so it grants nobody new access. Require OrchestrationUser App Role narrows Orchestrate to the people you give that app role, so you can start with one group; everyone else keeps the ordinary message box. Recovery is on wherever Orchestrate is on: revising the plan after a failed step, showing attempts as one turn and keeping a record of each turn, each with its own switch so its effect can be measured. Gathering again when an answer states a gap is on for new installations, and every answer is checked claim by claim against what was read. Allow Conversation Context In Web Searches is off by default, so until you turn it on, a web search sends only the current message and the answers given to its questions.

## Why It Matters

This matters because you decide when users get planned answers, how much they approve by hand, and which capabilities a plan may reach.

## How to Try It

1. Open Admin Settings > Chat Orchestration and turn on Chat Orchestration when you are ready for users to see it.
2. To start with a smaller group, assign the OrchestrationUser app role in Entra first, then turn on Require OrchestrationUser App Role.
3. Under Plan Approval, choose the default approval mode and whether users may change it.
4. Under Capabilities, narrow the list if some capabilities should not be planned yet.
5. Under Limits and Planner Model, set the step, document and time limits, and choose a planner model or keep the answer model.
6. Leave the recovery switches on, and turn one off only while you measure its effect with harness telemetry.

## Where to Find It

- **Open Chat Orchestration** &mdash; Turn on Orchestrate and set its capabilities, limits and planner model.
- **Open Plan Approval** &mdash; Choose how plans are approved and whether users may change it.
