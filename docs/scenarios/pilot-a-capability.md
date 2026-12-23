---
layout: page
title: "Roll out a new capability to a pilot group first"
description: "Turn on agents, Orchestrate, workflows, or research for a small group, check it works for them and stays hidden from everyone else, then widen it."
permalink: /scenarios/pilot-a-capability/
nav_section: scenarios
map:
  stages:
    - title: Before the switch
      nodes:
        - { icon: bi-hdd-network, title: "Services and identities", text: "Models, keys or managed identity, quotas", who: admin }
        - { icon: bi-sliders, title: "Limits and allowlists", text: "Domains, sizes, run limits", who: admin }
    - title: Narrow the audience
      nodes:
        - { icon: bi-person-badge, title: "An app role", text: "Assigned to the pilot in Microsoft Entra ID", who: admin }
        - { icon: bi-shield-check, title: "Feature Governance", text: "Who may use agents, actions, endpoints", who: admin, optional: true }
    - title: Turn it on and test
      nodes:
        - { icon: bi-toggle-on, title: "The capability", text: "Then a pilot user and a non-pilot user", who: admin }
    - title: Widen it
      nodes:
        - { icon: bi-graph-up, title: "Watch, then widen", text: "Logs, feedback, and a rollback note", who: admin }
---

## What you end up with

A capability such as agents, Orchestrate, workflows, or Deep Research works for
a pilot group and is invisible to everyone else. You know it works because
someone in the pilot used it, someone outside the pilot couldn't, and you know
how to turn it off again. Then you widen it on your own timetable.

Orchestrate, actions, and workflows are off by default, so each organization's
admins manage their own rollout.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Read the capability's settings page under [Administration]({{ '/admin/' | relative_url }}) and list everything it depends on: a model, a service, a key or managed identity role, storage, an app role. |
| Entra admin | Create the pilot group and assign it the app role the capability can require. Assign the role before you require it: requiring a role nobody holds takes the capability away from everyone. |
| You | Two test accounts that aren't admins: one in the pilot, one outside it. |

## Steps

1. Set up what the capability depends on before you turn it on. A switch turned
   on too early shows people a control that fails when they use it.
2. Set its limits first: allowed domains for URL Access, run and file limits
   for workflows and File Sync, step and time limits for Orchestrate.
3. Narrow the audience. These capabilities can require an app role:

   | Capability | Requirement |
   | --- | --- |
   | Personal workflows | **Require WorkflowUser App Role** |
   | Group workflows | **Require Group Assignment to Use Workflow** |
   | Orchestrate | **Require OrchestrationUser App Role** |
   | Microsoft 365 sources | **Require M365User App Role** |
   | Deep Research | **Require DeepResearchUser App Role** |
   | URL Access | **Require UrlAccessUser App Role** |
   | Creating groups or public workspaces | **Require CreateGroups App Role**, **Require CreatePublicWorkspaces App Role** |

   **App Role Requirements** under Security shows every requirement in one
   place. For agents, actions, and model endpoints, use [Feature Governance]({{ '/admin/governance/' | relative_url }})
   to decide who may use them.
4. Turn the capability on.
5. Sign in as the pilot user and do the smallest real task. Then sign in as the
   other user and check the control is hidden or refused.
6. Watch logs and feedback for a while, and keep a note of what you changed so
   you can turn it off quickly. Then widen the audience.

[Enable a capability safely]({{ '/guides/admin-enable-a-capability/' | relative_url }})
covers each step, and [Feature guidance]({{ '/explanation/feature_guidance/' | relative_url }})
helps you decide the order.

## Prompts to try

These are for the pilot users, to check each capability on its first day.

> I've selected last quarter's sales file. Give me the top ten customers by
> revenue as an Excel file. (Orchestrate)

> Every Monday at 9, list the documents added to our team library last week.
> (Workflows)

> Here's the regulator's guidance page. Does our retention policy meet it?
> (URL Access)

> What's the latest public guidance on passkeys for staff accounts? Check a few
> sources. (Deep Research)

## Related

- [Enable a capability safely]({{ '/guides/admin-enable-a-capability/' | relative_url }})
- [Security settings]({{ '/admin/security/' | relative_url }})
- [Governance settings]({{ '/admin/governance/' | relative_url }})
- [Keep content checked and review what's flagged]({{ '/scenarios/content-checks/' | relative_url }})
