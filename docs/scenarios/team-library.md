---
layout: page
title: "Give your team one shared library"
description: "Keep the team's documents in one group workspace so everyone asks about the same current files, and new people can find answers on day one."
permalink: /scenarios/team-library/
nav_section: scenarios
map:
  stages:
    - title: An admin turns on
      nodes:
        - { icon: bi-people, title: "Group workspaces", text: "On by default; group creation can be limited", who: admin }
    - title: The group's managers
      nodes:
        - { icon: bi-person-gear, title: "Members and roles", text: "Owners, Admins, DocumentManagers, Users", who: user }
        - { icon: bi-cloud-arrow-up, title: "Shared documents and tags", text: "Added once, for everyone", who: user }
        - { icon: bi-arrow-repeat, title: "File sync", text: "Keeps the library current from its source", who: user, optional: true }
    - title: Every member
      nodes:
        - { icon: bi-chat-dots, title: "Chat with the group's documents", text: "Cited answers from the same files", who: user }
        - { icon: bi-link-45deg, title: "A chat link", text: "Opens a chat with the library already chosen", who: user, optional: true }
---

## What you end up with

One group workspace holds the documents your team works from. Members ask about
them in chat and get answers that cite the same current files, instead of
everyone keeping their own copies. The group's managers decide who can add or
change documents; everyone else reads.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Group workspaces are on by default (**Enable Group Workspaces**). An admin can turn off group creation or require the **CreateGroups** app role to create one. See [Workspaces settings]({{ '/admin/workspaces/' | relative_url }}). |
| Admin, optional | Turn on **File Sync** for groups so a group can import documents from an SMB share, Azure Files, or Azure Blob Storage. See [Create a file sync]({{ '/guides/create-a-file-sync/' | relative_url }}). |
| You | Create the group, or ask its owner to add you. |

## Steps

1. Open **Group Workspaces** and choose **Create group**, or find the group in
   the directory and choose **Request to join**. See
   [Manage group workspaces]({{ '/guides/manage-group-workspaces/' | relative_url }}).
2. In **Members**, add your team. Give the people who maintain the library the
   **Admin** or **DocumentManager** role; everyone else is a **User**, who can
   read and chat but not change documents.
3. Upload the team's documents and add [tags]({{ '/guides/create-and-manage-tags/' | relative_url }})
   for the ways people look things up, such as by product or by process.
4. Optional: [create a file sync]({{ '/guides/create-a-file-sync/' | relative_url }}) so
   the library follows a file share or storage folder you already keep up to
   date.
5. Select documents and choose **Chat**, or open chat and pick the group under
   **Documents**.
6. Optional: under the group's **Links**, [make a chat link]({{ '/guides/create-workspace-chat-links/' | relative_url }})
   that opens a chat with the library already chosen, and pin it in your team's
   channel. A link never grants access: only members can use it.

## Prompts to try

> I'm new on the team. What do I need to know about how we hand work over to
> operations?

> Which of our runbooks cover a database failover, and do they agree on who
> makes the call?

> What changed between the 2025 and 2026 versions of the support policy?

> Pull together everything we have on the Contoso account into a one-page
> brief.

## Related

- [Manage group workspaces]({{ '/guides/manage-group-workspaces/' | relative_url }})
- [Build an assistant for one job]({{ '/scenarios/assistant-for-one-job/' | relative_url }}): a group can share agents too.
- [Answer HR, IT, and service desk questions for everyone]({{ '/scenarios/policy-answers/' | relative_url }})
