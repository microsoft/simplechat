---
layout: page
title: "Share documents with your team and chat over them"
description: "Create or join a group workspace, give each teammate the right role, add the team's documents, and ask questions that cite them."
section: "Guides"
audience: user
---

A group workspace is a shared library with a membership list. Everyone in the group can ask
questions over the same documents and get answers that cite them, and only the people you
choose can add or remove files. This guide takes a team from no workspace to its first cited
answer.

<section class="latest-release-card-grid">
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-flag"></i></div>
        <h2>You will have</h2>
        <p>A group workspace with your teammates in it, the team's documents processed, and a chat that cites them.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-person-check"></i></div>
        <h2>You need</h2>
        <p>Group workspaces turned on by your admin. To create a group, permission to create one; otherwise an invitation to an existing group.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-clock"></i></div>
        <h2>Time</h2>
        <p>About fifteen minutes, plus processing time for large files.</p>
    </article>
</section>

## How it fits together

<div class="docs-pipeline">
    <div class="docs-pipe"><i class="bi bi-people" aria-hidden="true"></i><b>Create or join</b><span>Create a group, or ask to join one from the directory.</span></div>
    <div class="docs-pipe"><i class="bi bi-person-plus" aria-hidden="true"></i><b>Add members</b><span>Give each person a role: who reads, who manages files, who manages people.</span></div>
    <div class="docs-pipe"><i class="bi bi-upload" aria-hidden="true"></i><b>Upload</b><span>Someone who manages files adds the team's documents.</span></div>
    <div class="docs-pipe"><i class="bi bi-hourglass-split" aria-hidden="true"></i><b>Wait for processing</b><span>Each file becomes searchable once processing finishes.</span></div>
    <div class="docs-pipe"><i class="bi bi-chat-text" aria-hidden="true"></i><b>Chat</b><span>Any member asks questions and gets answers that cite the group's files.</span></div>
</div>

## Who can do what

Pick roles before you invite people. A group has one Owner. Everyone else is an Admin, a
Document manager, or a Member.

| Role | Ask questions over the group's documents | Add and remove documents | Add members, approve requests, change roles | Transfer ownership |
| --- | --- | --- | --- | --- |
| Owner | Yes | Yes | Yes | Yes |
| Admin | Yes | Yes | Yes | No |
| Document manager | Yes | Yes | No | No |
| Member | Yes | No | No | No |

Give **Document manager** to the people who keep the library current, and **Member** to
everyone who only needs answers. Keep **Admin** for the one or two people who look after
membership with you.

## Before you start

- **Group workspaces are turned on.** Open **Group Workspaces** in the sidebar. If the page says
  *Group workspaces are not enabled*, ask your admin.
- **You can create a group, or you have one to join.** **Create group** appears in the group
  directory only when your admin allows it, and some organizations limit it to people assigned
  the `CreateGroups` app role. If you can't create one, ask an admin to set it up for you. See
  [Set up a group workspace for a new team]({{ '/guides/admin-set-up-a-team-workspace/' | relative_url }}).
- **Your files are ready to share.** Anything in the group can be found by every member. Leave
  out drafts and anything with a narrower audience.

These steps use the Modern interface.

## Step 1: Create the group, or join one

1. **Open the group directory.**
   Select **Group Workspaces** in the sidebar, then **Browse all groups**. The **Group
   directory** lists **My groups** and lets you **Discover** others.
2. **Check that the group doesn't already exist.**
   Search with **Search groups by name or description**. If your team's group is there, select
   **Request to join** on it and skip to Step 4 once the owner approves you.
3. **Create the group.**
   Select **Create group**. In **Create a group**, enter a **Group name** your teammates will
   recognize and a short **Description** of what belongs in it, then create it. You are its
   Owner.
{: .docs-steps}

{% include media.html src="guides/share-documents-with-your-team-create.png"
                      alt="The Create a group dialog with a group name and a one-line description filled in."
                      title="Create the group"
                      capture="In the Modern interface, open Group Workspaces, Browse all groups, then Create group. Fill in a sample team name and description before you create it." %}

## Step 2: Add your teammates

1. **Open Members.**
   In the group's workspace, open **Members**.
2. **Add people one at a time.**
   Select **Add member**, find the person with **Search by name or email**, choose their
   **Role**, and add them.
3. **Or add a whole team at once.**
   Select **Import CSV** and choose a file whose first line is
   `userId,displayName,email,role`. The role on each row is `user`, `document_manager` or
   `admin`. If any row has a problem, the whole file is refused and the dialog says which row.
4. **Approve people who asked to join.**
   Anyone who selected **Request to join** appears under **Requests to join**. Select
   **Approve** for each person you expect.
{: .docs-steps}

## Step 3: Add the team's documents

1. **Open Documents in the group.**
   You need to be the Owner, an Admin or a Document manager.
2. **Upload.**
   Select **Upload** and choose the files. You can add several at once.
3. **Wait for processing.**
   Each file shows **Processing** while it's read and indexed. It's ready for chat when that
   status clears. A file that shows **Processing failed** needs attention; see
   [Upload and manage documents]({{ '/guides/upload-and-manage-documents/' | relative_url }}).
4. **Tag what belongs together.**
   Tags let members search one part of the library, such as one project or one year. See
   [Create and manage tags]({{ '/guides/create-and-manage-tags/' | relative_url }}).
{: .docs-steps}

{% include media.html src="guides/share-documents-with-your-team-documents.png"
                      alt="A group's Documents list with three files ready and one still processing, and the Upload and Chat buttons in the command bar."
                      title="The group's documents"
                      capture="In a sample group's Documents, upload four sample files and capture the list while one still shows Processing. Use invented file names." %}

## Step 4: Chat over the group's documents

Every member can do this, whatever their role.

1. **Start from the documents.**
   In the group's **Documents**, select the files you want to ask about, then select **Chat**.
   A new chat opens with those documents as its sources.
2. **Or start from chat.**
   In a new chat, select **Documents**, choose **Choose sources**, open **Group**, pick the
   group and select **Select whole workspace**. Then select **Done**.
3. **Ask, and check the citations.**
   Each answer cites the passages it used. Select a citation to see the text, and confirm it
   came from the group's file.
{: .docs-steps}

To work through the answers together, invite your teammates into the conversation. See
[Collaborate in a conversation]({{ '/guides/collaborate-in-a-conversation/' | relative_url }}).

## When it goes wrong

| What you see | Why | What to do |
| --- | --- | --- |
| There is no **Create group** button | Your admin hasn't allowed people to create groups, or it requires the `CreateGroups` app role | Ask your admin to create the group, or to assign you the role. |
| **Add member** and **Import CSV** are missing | The group is locked or inactive, or you are a Document manager or Member | Ask the group's Owner. A locked or inactive group can only be reopened by an admin. |
| **Upload** is greyed out | Uploads are turned off for this group, or your role can't upload | Ask the Owner for the Document manager role, or ask your admin about the group's status. |
| A teammate can't find the group | They aren't a member yet | Add them under **Members**, or have them **Request to join** and approve it. |
| Answers don't cite a file you uploaded | The file is still processing, or it wasn't selected | Check the file's status, then check what **Documents** has selected. |
| The import says a row is invalid | The header or a role on that row doesn't match | Use exactly `userId,displayName,email,role`, and a role of `user`, `document_manager` or `admin`. |

## Where to go next

- Ask questions that combine the group's files with the web:
  [Research a question across your documents and the web]({{ '/guides/research-across-documents-and-web/' | relative_url }}).
- Share a ready-made chat over these documents with a link:
  [Create workspace chat links]({{ '/guides/create-workspace-chat-links/' | relative_url }}).
- Everything else a group can hold, including prompts, agents and file sources:
  [Manage group workspaces]({{ '/guides/manage-group-workspaces/' | relative_url }}).
