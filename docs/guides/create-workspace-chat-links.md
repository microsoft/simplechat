---
layout: page
title: "Create workspace chat links"
description: "Make a short link that opens a new chat with an agent or model, and optionally a workspace's documents, already chosen."
section: "Guides"
audience: user
version: "0.261.523"
---

## What this does

A chat link is a short URL that opens a new private chat with an agent or model
already chosen, and optionally a workspace's documents. It does not share a
conversation and never grants access: everyone who opens it must already be
allowed to use everything it names.

Implemented in **0.261.473**. Whole-workspace selection and reasoning
persistence were added in **0.261.474**. In **0.261.523** links moved out of the
chat into a **Links** section in each workspace, gained owners (personal,
group, public and global), and can name no documents at all.

## Where links live

| Where | Who can create and revoke | What the link can use | Who can open it |
| --- | --- | --- | --- |
| **My workspace → Links** | You | Any agent or model you can use; no documents, or your own workspace | Depends on what it uses (see below) |
| **Group workspace → Links** | The group's owner and admins | That group's and global agents and models; no documents, or that group's documents | Group members |
| **Public workspace → Links** | The workspace's owner and admins | Global agents and models; no documents, or that workspace's documents | Everyone who can see the workspace |
| **Control Center → Chat Links → Global links** | Administrators | Global agents and models; no documents, a public workspace's documents, or a whole group | Everyone who has access to what it names |

A group's or public workspace's links belong to that workspace, so its other
owners and admins can see and revoke them, and they keep working if the person
who made them leaves.

A personal link that uses your personal agent or model, or specific documents
from your workspace, works only for you (and for people you have shared those
documents with). A personal link that uses **all documents** in your workspace
opens each person's own workspace, not yours. The builder tells you which of
these applies before you create the link.

## Create a link

1. Open the workspace's **Links** section and select **New link**.
2. Choose **An agent** or **A model**. For a model, choose its reasoning effort
   or leave the model default.
3. Choose the documents: **No documents**, **All documents in a workspace**, or
   **Choose documents** and tick them in the list.
4. Choose when it expires: 7 days, 30 days, 90 days (default), 1 year, or
   Never expires.
5. Select **Create link**, then **Copy**.

You can also start from where you already are:

- **An agent's Create link** in the workspace's **Agents** list, or in an
  agent's details in the **Agents** catalog, opens the builder with that agent
  chosen.
- **Create link** in a workspace's document list opens the builder with the
  selected documents chosen.

These appear only where you are allowed to create links.

## Open a link

The recipient signs in normally and completes any required access or Terms of
Use step. SimpleChat checks every dependency again. If any dependency is
missing, held, revoked, disabled, or unavailable, the whole launch is refused
rather than silently substituting a runner or dropping documents.

SimpleChat prepares a new private chat and does not send a prompt
automatically. Changing the agent, model, reasoning effort or documents before
the first message turns it into an ordinary chat.

## Manage links

Each **Links** section lists the active links it owns with **Copy**, **Open**
and **Revoke**. Revoking stops the link at once for everyone; chats already
started from it are not changed.

Administrators see every active link in **Control Center → Chat Links → All
links** and can revoke any of them. This does not let an administrator open a
link whose resources they cannot otherwise use.

## Turn chat links on or off

Administrators control the feature with **Admin Settings → Chat → Chat
Experience → Chat Links → Enable Chat Links** (on by default). Turning it off
hides every Links section and stops every link from opening. Links are kept and
work again when it is turned back on.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| There is no Links section in a group or public workspace | Only its owner and admins manage its links | Ask an owner or admin, or make a personal link. |
| An agent can only be linked without documents | The agent has its own assigned knowledge and does not accept workspace documents | Link it with **No documents**. |
| The recipient sees a permission message | The recipient is not authorized for the runner, workspace, or a selected document | Grant access through the normal workspace, sharing, or governance process. The link itself cannot grant it. |
| The recipient sees that the link is unavailable | It expired, was revoked, or one of its referenced resources no longer exists | Create a new link. |
| The recipient sees that chat links are turned off | An administrator switched the feature off | Ask an administrator to turn **Enable Chat Links** back on. |
| A link opens but later returns a configuration-changed message | The agent, model or documents changed before the first send | Open the link again and send without changing its setup. |
| Clipboard copy is unavailable | The browser denied clipboard permission | Focus the displayed URL, then copy it yourself. |

## Related

- [Chat interface controls]({{ '/reference/chat-controls/' | relative_url }})
- [V2 Control Center]({{ '/guides/v2-control-center/' | relative_url }})
