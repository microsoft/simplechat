---
layout: page
title: "Set up a group workspace for a new team"
description: "Decide who may create groups, create the team's group or let its lead create it, fill the membership, hand over ownership, and confirm the team can chat over its documents."
section: "Guides"
audience: admin
---

A new team asks for "a place for our documents". In SimpleChat that is a group workspace: a
library with its own members and roles. This guide takes an admin from that request to a group
the team owns and uses, and covers what to do when the team changes or the project ends.

<section class="latest-release-card-grid">
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-flag"></i></div>
        <h2>You will have</h2>
        <p>A group owned by the team's lead, with the right members and roles, and a member who has asked a question over its documents.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-person-check"></i></div>
        <h2>You need</h2>
        <p>The <code>Admin</code> app role for Admin Settings, and Control Center access. Rights in the Enterprise App if you assign app roles.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-clock"></i></div>
        <h2>Time</h2>
        <p>About twenty minutes the first time, five after that.</p>
    </article>
</section>

## How it fits together

<div class="docs-pipeline">
    <div class="docs-pipe"><i class="bi bi-sliders" aria-hidden="true"></i><b>Check settings</b><span>Group workspaces on, and a decision on who may create groups.</span></div>
    <div class="docs-pipe"><i class="bi bi-people" aria-hidden="true"></i><b>Create the group</b><span>The team's lead creates it, or you create it for them.</span></div>
    <div class="docs-pipe"><i class="bi bi-person-plus" aria-hidden="true"></i><b>Add members</b><span>One at a time, from a CSV file, or by approving requests.</span></div>
    <div class="docs-pipe"><i class="bi bi-award" aria-hidden="true"></i><b>Hand over</b><span>Make the lead the Owner, so the team runs its own membership.</span></div>
    <div class="docs-pipe"><i class="bi bi-check2-circle" aria-hidden="true"></i><b>Confirm</b><span>A member sees the group and gets an answer that cites its files.</span></div>
</div>

These steps use the Modern interface. **Admin Settings** and **Control Center** are in your
account menu in the sidebar.

## Step 1: Check the workspace settings

1. **Open the settings.**
   Open **Admin Settings**, then **Workspaces**, then **Workspace Types**.
2. **Turn on group workspaces.**
   **Enable Group Workspaces** must be on. Without it nobody sees **Group Workspaces**.
3. **Decide who may create groups.**
   **Allow Users to Create Groups** lets signed-in users create their own. Turn on
   **Require CreateGroups App Role** as well to limit that to people assigned the `CreateGroups`
   app role. The `Admin` app role does not stand in for `CreateGroups`: while the requirement is
   on, an admin without it can't create a group either.
4. **Decide who manages the group's tools.**
   **Require Owner to Manage Group Agents, Actions and Workflows** keeps those in the Owner's
   hands; Admins in the group can then only view them.
5. **Save.**
{: .docs-steps}

Each setting is described in [Workspaces settings]({{ '/admin/workspaces/' | relative_url }}#group-workspaces-section).

{% include media.html src="guides/admin-set-up-a-team-workspace-settings.png"
                      alt="Admin Settings, Workspaces, Workspace Types, with Enable Group Workspaces and Allow Users to Create Groups on and Require CreateGroups App Role off."
                      title="Workspace Types"
                      capture="In the Modern interface, open Admin Settings, Workspaces, Workspace Types, and capture the Group Workspaces settings with Enable Group Workspaces and Allow Users to Create Groups on." %}

## Step 2: Create the group

Choose one path.

**The team's lead creates it.** This keeps you out of the group's membership entirely.

1. **Give the lead the role, if your deployment requires it.**
   In the Microsoft Entra admin center, open the Enterprise App for SimpleChat, then **Users and
   groups**, and assign the lead the `CreateGroups` role.
2. **Have the lead sign in again.**
   App roles arrive with sign-in, so the lead signs out and back in.
3. **The lead creates the group.**
   Point them at
   [Share documents with your team and chat over them]({{ '/guides/share-documents-with-your-team/' | relative_url }}).
{: .docs-steps}

**You create it for them.** Use this when the team can't create groups.

1. **Create the group.**
   Open **Group Workspaces**, select **Browse all groups**, then **Create group**. Give it the
   name and description the team asked for. You are its Owner for now.
2. **Add the lead.**
   In the group, open **Members**, select **Add member**, find the lead and give them the
   **Admin** role.
3. **Hand over ownership.**
   On the lead's row, select **Make owner**. The lead becomes the Owner and you become a
   Member. Remove yourself afterwards if you don't belong in the team.
{: .docs-steps}

## Step 3: Fill the membership

Whoever owns the group, you can add people from the Control Center without being a member.

1. **Open the group.**
   Open **Control Center**, then **Groups**, and select the group.
2. **Add people.**
   On the **Members** tab, select **Add member** for one person, or **Import CSV** for a list.
   The file's first line is `userId,displayName,email,role`, and each role is `user`,
   `document_manager` or `admin`.
3. **Agree the roles with the lead.**
   Document managers add and remove files. Members only read and chat. Admins also manage
   membership.
{: .docs-steps}

<div class="docs-callout">
<p><strong>Group roles are not app roles.</strong> Owner, Admin, Document manager and Member
belong to one group and are set inside SimpleChat. App roles such as <code>Admin</code> and
<code>CreateGroups</code> belong to the whole deployment and are set in Microsoft Entra.</p>
</div>

## Step 4: Confirm the team can use it

1. **Check the group's details.**
   On the group's **Overview** tab, confirm the Owner and the member count.
2. **Ask a member to try it.**
   A Document manager uploads one file, waits until it is no longer **Processing**, and any
   member asks a question about it. The answer should cite the file.
{: .docs-steps}

## Later in the group's life

| Situation | What to do |
| --- | --- |
| The Owner leaves the organization | In **Control Center**, **Groups**, open the group's **Ownership** tab. Choose a member under **Transfer to a member** and select **Request ownership transfer**, or **Request to take ownership** yourself. The change waits for approval from the Owner or another administrator. |
| The project is finished but people still need to read | On the **Status** tab, set the status to `locked`. Members can still view and chat, but nobody can upload or delete. |
| The library is complete and shouldn't grow | Set the status to `upload_disabled`. Members can still delete files and chat. |
| The group should close | Set the status to `inactive`. Only administrators can see it. Members lose access to it at once. |
| The team wants old content removed automatically | The group's Owner or an Admin sets retention days on the **Retention** tab, once your organization has turned on retention for groups. See [Data lifecycle settings]({{ '/admin/data-lifecycle/' | relative_url }}). |

Changing the status to `locked` or `inactive` asks you for a reason, which is kept in the
group's status history.

## When it goes wrong

| What you see | Why | What to do |
| --- | --- | --- |
| The lead has the `CreateGroups` role but no **Create group** button | They haven't signed in since the role was assigned, or **Allow Users to Create Groups** is off | Have them sign out and back in. Check the setting. |
| You can't create a group yourself | **Require CreateGroups App Role** is on and you don't hold `CreateGroups` | Assign yourself the role, or create the group through the lead. |
| **Add member** is missing | The group is `locked` or `inactive` | Set the status back to `active` or `upload_disabled` first. |
| A member can't see the group | They were added to a different group, or the group is `inactive` | See [Help someone who can't sign in or can't see a workspace]({{ '/guides/admin-help-with-access/' | relative_url }}). |
| The import refuses the file | The header or a role doesn't match exactly | Fix the row the dialog names. One bad row refuses the whole file. |

## Where to go next

- Let a few teams try a new capability first:
  [Pilot a capability with a group of people]({{ '/guides/admin-pilot-a-capability/' | relative_url }}).
- Everything a group workspace can hold:
  [Manage group workspaces]({{ '/guides/manage-group-workspaces/' | relative_url }}).
- The rest of the Control Center: [Use the Control Center]({{ '/guides/v2-control-center/' | relative_url }}).
