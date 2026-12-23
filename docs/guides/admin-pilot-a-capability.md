---
layout: page
title: "Pilot a capability with a group of people"
description: "Turn a capability on for a few people or teams first, check it works for them and stays hidden from everyone else, then widen it or roll it back."
section: "Guides"
audience: admin
---

Turning a capability on for the whole organization at once means everyone meets its rough
edges at the same time. A pilot gives a few people the capability first, so you learn what to
explain, what to limit and what it costs before everyone else arrives. This guide covers the two
ways SimpleChat can narrow a capability, and what to do for the ones it can't.

<section class="latest-release-card-grid">
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-flag"></i></div>
        <h2>You will have</h2>
        <p>A capability on for a named set of people or group workspaces, confirmed working for them and hidden from everyone else.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-person-check"></i></div>
        <h2>You need</h2>
        <p>The <code>Admin</code> app role, rights to assign roles in SimpleChat's Enterprise App, and a test account that isn't in the pilot.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-clock"></i></div>
        <h2>Time</h2>
        <p>About thirty minutes to set up, then as long as the pilot runs.</p>
    </article>
</section>

Orchestrate, actions, and workflows are off by default, so each organization's admins manage
their own rollout.

## Choose how to narrow it

SimpleChat narrows a capability in one of two ways. Which one you use depends on the capability.

| Capability | Narrow it to | Requirement setting | Where |
| --- | --- | --- | --- |
| Deep research | People | **Require DeepResearchUser App Role** | Knowledge, Web & Research |
| Read URLs (URL access) | People | **Require UrlAccessUser App Role** | Knowledge, Web & Research |
| Personal workflows | People | **Require WorkflowUser App Role** | Workflow |
| Orchestrate | People | **Require OrchestrationUser App Role** | Orchestration |
| Microsoft 365 sources | People | **Require M365User App Role** | Enterprise Connections |
| Uploading files into chat | People | **Require ChatFileUploadUser App Role** | Chat, Chat Experience |
| Personal workspace file sync | People | **Require the PersonalFileSyncUser app role** | Knowledge, File Sync |
| Creating group workspaces | People | **Require CreateGroups App Role** | Workspaces, Workspace Types |
| Creating public workspaces | People | **Require CreatePublicWorkspaces App Role** | Workspaces, Workspace Types |
| Group workflows | Group workspaces | **Require Group Assignment to Use Workflow**, then **Assigned Groups** | Workflow |
| Group workspace file sync | Group workspaces | **Restrict to assigned groups**, then **Assigned groups** | Knowledge, File Sync |
| Downloading files from group workspaces | Group workspaces | **Require Group Assignment for Downloads**, then **Groups allowed to download** | Workspaces, Files & Sharing |

**Security**, **Access & Roles**, **App Role Requirements** lists every role requirement in one
place, so you can read the whole access policy before and after the pilot.

Anything not in this table, such as web search and agents, has no setting that
limits it to some people: once it's on, it's on for everyone who can reach it. For those, try it
first in a separate test deployment, then turn it on for everyone with the steps in
[Enable a capability safely]({{ '/guides/admin-enable-a-capability/' | relative_url }}).

## Pilot with people: an app role

<div class="docs-pipeline">
    <div class="docs-pipe"><i class="bi bi-people" aria-hidden="true"></i><b>Pilot group</b><span>A Microsoft Entra security group holds the pilot's people.</span></div>
    <div class="docs-pipe"><i class="bi bi-person-badge" aria-hidden="true"></i><b>Assign the role</b><span>The group gets the capability's app role in SimpleChat's Enterprise App.</span></div>
    <div class="docs-pipe"><i class="bi bi-toggles" aria-hidden="true"></i><b>Turn on both</b><span>The capability and its role requirement, in the same save.</span></div>
    <div class="docs-pipe"><i class="bi bi-box-arrow-in-right" aria-hidden="true"></i><b>Sign in again</b><span>Pilot users sign out and back in to pick up the role.</span></div>
    <div class="docs-pipe"><i class="bi bi-check2-circle" aria-hidden="true"></i><b>Check both sides</b><span>It works for a pilot user and is hidden from anyone else.</span></div>
</div>

1. **Make a pilot group.**
   In Microsoft Entra, create a security group for the pilot and add its people, including
   yourself if you will test it.
2. **Check the role exists.**
   Open SimpleChat's app registration and look under **App roles** for the role's exact value,
   such as `DeepResearchUser`. If it isn't there, add it with that value. The value is
   case-sensitive.
3. **Assign the role to the group.**
   Open SimpleChat's Enterprise App, then **Users and groups**, and add the pilot group with
   that role. Assigning a group, rather than individual people, needs a Microsoft Entra ID P1
   or P2 licence. Without one, assign the people one at a time.
4. **Turn on the capability and its requirement together.**
   In **Admin Settings**, open the tab from the table, turn on the capability and its
   **Require … App Role** switch, and save once. If you save the capability first, everyone
   has it until the second save.
5. **Have pilot users sign in again.**
   App roles arrive with sign-in, so anyone signed in before the assignment signs out and back
   in.
6. **Check both sides.**
   Sign in as a pilot user and use the capability end to end. Then sign in as your test
   account outside the pilot and confirm the control is gone or refused.
{: .docs-steps}

{% include media.html src="guides/admin-pilot-a-capability-requirement.png"
                      alt="Admin Settings, Knowledge, Web & Research, with Enable Deep Research for chat and Require DeepResearchUser App Role both turned on."
                      title="The capability and its requirement, on together"
                      capture="In the Modern interface, open Admin Settings, Knowledge, Web & Research, and capture Enable Deep Research for chat and Require DeepResearchUser App Role both on, before saving." %}

## Pilot with teams: assigned group workspaces

For group workflows, group file sync and group downloads, the pilot is a list of group
workspaces rather than people.

1. **Choose the pilot groups.**
   Pick one or two group workspaces whose Owners have agreed to try it.
2. **Turn on the capability.**
   For example, **Enable Group Workflows** in **Workflow**.
3. **Require assignment and add the groups.**
   Turn on the assignment switch from the table and add the pilot groups to its list. Do both
   before you save: once the switch is on, every group not on the list loses the capability.
4. **Check both sides.**
   A member of a pilot group uses it. A member of another group doesn't see it.
{: .docs-steps}

## Run the pilot

- **Tell the pilot what to try and how to report.** Point them at the user guide for the
  capability. If User Feedback is on, ask them to rate answers with the feedback buttons under
  each one, so you can read their reports in one place. See
  [Review user feedback]({{ '/guides/admin-review-feedback/' | relative_url }}).
- **Watch usage.** In the Control Center, **Activity Logs** and **Dashboard** show who used what
  and how many tokens it took. See [Use the Control Center]({{ '/guides/v2-control-center/' | relative_url }}).
- **Set limits before you widen.** Deep research, URL access, workflows and file sync each
  have limits on their tab. Tune them on what the pilot used.

## Widen it, or roll it back

| You want to | Do this |
| --- | --- |
| Add more people | Add them to the Entra pilot group. They sign in again. |
| Add more teams | Add their group workspaces to the assigned list. |
| Give it to everyone | Turn the requirement off. Everyone who can reach the capability gets it at once, so tell people first. |
| Stop the pilot | Turn the capability off. Leave the role assignments in place if you plan to try again. |

## When it goes wrong

| What you see | Why | What to do |
| --- | --- | --- |
| A pilot user doesn't see the capability | They haven't signed in since the role was assigned, or the role value doesn't match exactly | Have them sign out and back in. Compare the value in **App roles** with the one the setting names, including case. |
| Nobody can use it, including the pilot | The requirement is on but the role isn't assigned, or is assigned to a different app | Check **Users and groups** in SimpleChat's own Enterprise App. |
| Everyone can use it | The requirement switch is off, or wasn't saved | Turn it on and save. |
| A group outside the pilot lost a capability it had | Assignment was required without that group on the list | Add the group to the list, or turn the assignment switch off. |
| You can't assign the Entra group | Group assignment needs Entra ID P1 or P2 | Assign the people individually. |

## Where to go next

- The general rollout checklist: [Enable a capability safely]({{ '/guides/admin-enable-a-capability/' | relative_url }}).
- When a pilot user reports they can't get in:
  [Help someone who can't sign in or can't see a workspace]({{ '/guides/admin-help-with-access/' | relative_url }}).
- Every role requirement in one place: [Security settings]({{ '/admin/security/' | relative_url }}#app-role-requirements-section).
