---
layout: page
title: "Help someone who can't sign in or can't see a workspace"
description: "Work through the checks in order, from sign-in to app roles, account restrictions, capability settings and group membership, to find why one person is locked out and fix it."
section: "Guides"
audience: admin
---

"I can't get in" and "I can't see our team's documents" have a handful of causes, and each
one leaves a different clue on the person's screen. This guide walks the checks in the order a
request passes through them, so you find the cause in a few minutes rather than guessing.

<section class="latest-release-card-grid">
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-flag"></i></div>
        <h2>You will have</h2>
        <p>The one check the person fails, fixed, and the person back in with what they need.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-person-check"></i></div>
        <h2>You need</h2>
        <p>The <code>Admin</code> app role, Control Center access, and rights to assign roles in SimpleChat's Enterprise App.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-clock"></i></div>
        <h2>Time</h2>
        <p>Five to ten minutes for most cases.</p>
    </article>
</section>

## Start with what they see

Ask the person what is on their screen, or for a screenshot, and start at the first check that
matches.

<div class="docs-pipeline">
    <div class="docs-pipe"><i class="bi bi-box-arrow-in-right" aria-hidden="true"></i><b>1. Sign-in</b><span>A Microsoft sign-in error, before SimpleChat loads.</span></div>
    <div class="docs-pipe"><i class="bi bi-person-badge" aria-hidden="true"></i><b>2. App role</b><span>SimpleChat's home page with your access message and "Signed in as".</span></div>
    <div class="docs-pipe"><i class="bi bi-slash-circle" aria-hidden="true"></i><b>3. Restriction</b><span>An "Access restricted" page.</span></div>
    <div class="docs-pipe"><i class="bi bi-toggles" aria-hidden="true"></i><b>4. Capability</b><span>SimpleChat works, but a button or page they expect is missing.</span></div>
    <div class="docs-pipe"><i class="bi bi-people" aria-hidden="true"></i><b>5. Workspace</b><span>Everything works except one workspace or its documents.</span></div>
</div>

Each check passes before the next one is reached, so someone who sees check 5's symptom has
already passed checks 1 to 4.

These steps use the Modern interface. **Admin Settings** and **Control Center** are in your
account menu in the sidebar.

## Check 1: They can't complete sign-in

The error comes from Microsoft Entra, not from SimpleChat. The usual causes are that the
Enterprise App requires assignment and the person isn't assigned, or the app registration is
misconfigured for everyone.

1. **Find out whether it's one person or everyone.**
   If nobody can sign in, the app registration or App Service Authentication is the problem;
   see the sign-in questions under [Deploy SimpleChat]({{ '/guides/admin-deploy-simplechat/' | relative_url }}).
2. **Check their assignment.**
   In SimpleChat's Enterprise App, open **Users and groups** and confirm the person, or a group
   they belong to, is listed.
{: .docs-steps}

## Check 2: They sign in but see only your access message

SimpleChat's home page shows the **Access Denied Message** you set, with "Signed in as" and
their account. They signed in, but hold neither the `User` nor the `Admin` app role.

1. **Assign the role.**
   In SimpleChat's Enterprise App, open **Users and groups** and assign the person, or a group
   they're in, the `User` role.
2. **Have them sign in again.**
   App roles arrive with sign-in, so they sign out and back in.
3. **Make the message helpful.**
   The text comes from **Security**, **Access & Roles**, **Access Denied Message**. Say who to
   contact and what to ask for, so the next person comes to you with the right request.
{: .docs-steps}

{% include media.html src="guides/admin-help-with-access-no-role.png"
                      alt="The SimpleChat home page for a signed-in account with no app role, showing the organization's access message and the account it is signed in as."
                      title="Signed in without an app role"
                      capture="Sign in with a test account that has no SimpleChat app role and capture the home page with the access message and the signed-in account. Use a test account name." %}

## Check 3: They see "Access restricted"

An administrator denied their access. The page says either *Your access is temporarily
suspended*, with the time it returns, or *Your access has been blocked*, with no return date.
Administrators are never restricted this way.

1. **Find the person.**
   Open **Control Center**, then **Users**, and search for their name or email. The **Access**
   column shows **Denied**.
2. **Read why before you change it.**
   Open the person and check **Activity**. If the restriction came from a safety review, check
   with whoever made that decision first. See
   [Use the Review center]({{ '/guides/admin-review-center/' | relative_url }}).
3. **Restore access.**
   On **Overview**, under **Account controls**, select **Allow** next to **Access**. It applies
   on their next request.
{: .docs-steps}

To suspend someone for a set time instead, choose **Deny** with an expiry: access returns by
itself at that time.

## Check 4: A capability is missing

SimpleChat works, but they don't see something a colleague has, such as **Deep research**,
**Read URLs**, **Workflows**, attaching a file in chat, or **Create group**.

1. **Check the capability is on.**
   Find its setting in **Admin Settings**. A capability that's off is missing for everyone.
2. **Check for a role requirement.**
   Open **Security**, **Access & Roles**, **App Role Requirements**. If the capability requires
   an app role, such as `DeepResearchUser` or `CreateGroups`, assign it to them in the
   Enterprise App and have them sign in again.
3. **Check their own restrictions.**
   In **Control Center**, **Users**, a **File uploads** status of **Denied** stops uploads to
   their personal workspace even though everything else works. Select **Allow** to restore it.
4. **Check for a team-level limit.**
   Group workflows, group file sync and group downloads can be limited to assigned group
   workspaces. See [Pilot a capability with a group of people]({{ '/guides/admin-pilot-a-capability/' | relative_url }}).
{: .docs-steps}

## Check 5: They can't see a workspace or its documents

1. **Check the workspace type is on.**
   In **Admin Settings**, **Workspaces**, **Workspace Types**: **Enable Personal Workspaces**,
   **Enable Group Workspaces** and **Enable Public Workspaces** each switch a whole type on or
   off.
2. **Check their membership.**
   In **Control Center**, **Users**, open the person and select **Memberships**. If the group
   isn't listed, open **Groups**, select the group, and use **Add member** on its **Members**
   tab, or ask the group's Owner to.
3. **Check the group's status.**
   On the group's **Status** tab, `inactive` hides the group from everyone except
   administrators. `locked` lets members read and chat but not upload or delete, and
   `upload_disabled` stops uploads only.
4. **Check their role in the group.**
   A **Member** can read and chat but can't upload. Uploading needs **Document manager**,
   **Admin** or **Owner**.
5. **Check the document is ready.**
   A document that shows **Processing** or **Processing failed** in the workspace doesn't
   appear in answers yet.
{: .docs-steps}

{% include media.html src="guides/admin-help-with-access-memberships.png"
                      alt="The Control Center Users page with one person open on the Memberships tab, listing two groups and their role in each."
                      title="Check a person's memberships"
                      capture="In the Control Center, open Users, open a test user, and select Memberships so two group memberships show. Use invented names." %}

## Quick reference

| What they see | Most likely cause | Fix |
| --- | --- | --- |
| A Microsoft sign-in error | Not assigned to the Enterprise App | Assign them in **Users and groups**. |
| The home page with your access message | No `User` app role | Assign `User`, then they sign in again. |
| *Your access is temporarily suspended* | Access denied with an expiry | Wait, or select **Allow** in **Control Center**, **Users**. |
| *Your access has been blocked* | Access denied without an expiry | Select **Allow** in **Control Center**, **Users**. |
| Uploads to their own workspace are refused as disabled | **File uploads** denied for them | Select **Allow** next to **File uploads**. |
| A button a colleague has is missing | The capability requires an app role | Assign the role, then they sign in again. |
| *Group workspaces are not enabled* | **Enable Group Workspaces** is off | Turn it on in **Workspace Types**. |
| A group is missing from their list | Not a member, or the group is `inactive` | Add them, or set the group's status. |
| **Upload** is greyed out in a group | Their group role is Member, or the group is `locked` or `upload_disabled` | Change their role, or the group's status. |

## Where to go next

- Give a new team its own workspace: [Set up a group workspace for a new team]({{ '/guides/admin-set-up-a-team-workspace/' | relative_url }}).
- Every role requirement and what it restricts: [Security settings]({{ '/admin/security/' | relative_url }}#app-role-requirements-section).
- Everything the Control Center does: [Use the Control Center]({{ '/guides/v2-control-center/' | relative_url }}).
