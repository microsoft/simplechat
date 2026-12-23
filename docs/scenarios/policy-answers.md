---
layout: page
title: "Answer HR, IT, and service desk questions for everyone"
description: "Publish your procedures in a public workspace so everyone who signs in gets the same cited answers, and the people who own the procedures keep them current."
permalink: /scenarios/policy-answers/
nav_section: scenarios
map:
  stages:
    - title: An admin turns on
      nodes:
        - { icon: bi-globe2, title: "Public workspaces", text: "Off by default", who: admin }
    - title: The procedure owners
      nodes:
        - { icon: bi-journal-text, title: "A public workspace per area", text: "HR, IT, service desk", who: user }
        - { icon: bi-person-gear, title: "Admins and DocumentManagers", text: "Keep the documents current", who: user }
    - title: Everyone who signs in
      nodes:
        - { icon: bi-chat-dots, title: "Chat with all public", text: "Or pick one workspace under Documents", who: user }
        - { icon: bi-quote, title: "Cited answers", text: "From the same approved source for everyone", who: user }
---

## What you end up with

Your HR, IT, and service desk procedures live in public workspaces. Anyone who
can sign in to SimpleChat asks about them in chat, such as "what do I do on a new
starter's first day?", and gets an answer that cites the current procedure.
The teams who own the procedures update them in one place, and nobody has to
join a group first.

Public means everyone who signs in to your SimpleChat, not the internet. It
isn't anonymous access.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Turn on **Enable Public Workspaces**. It is off by default. To limit who can create one, turn on **Require CreatePublicWorkspaces App Role** and assign that role in Microsoft Entra ID. See [Workspaces settings]({{ '/admin/workspaces/' | relative_url }}). |
| Admin, optional | Change the name people see for public workspaces with **End-user display name**, for example "Company knowledge". |
| Procedure owners | Create a workspace for each area and add the people who maintain it as **Admins** or **DocumentManagers**. |

## Steps

1. Open **Public Workspaces** and choose **Create**. Make one workspace per
   area, such as HR, IT, and Service desk, so each team manages its own.
2. In **Members**, add the people who maintain the procedures.
3. Upload the procedures. To try the scenario first, use the sample HR, IT, and
   service desk documents in [Workspace scenarios]({{ '/explanation/scenarios/workspaces/' | relative_url }}).
4. Ask a few questions yourself and open the citations to confirm the answers
   come from the right documents.
5. Tell people where to start: **Chat with all public** in the Public Workspaces
   directory, or a [chat link]({{ '/guides/create-workspace-chat-links/' | relative_url }})
   from the workspace's **Links**.
6. When a procedure changes, replace the document. If someone asks to publish
   a document to the workspace, its managers [review the request]({{ '/guides/use-public-workspaces/' | relative_url }}).

{% include media.html src="scenarios/policy-answers-chat-with-all-public.png"
                      alt="The Public Workspaces directory listing HR, IT, and Service desk workspaces, with the Chat with all public action at the top."
                      capture="Open Public Workspaces in the Modern interface with three sample workspaces named HR, IT, and Service desk, at a wide window size." %}

## Prompts to try

> I'm hiring someone who starts on the 3rd. What does HR need from me before
> then?

> My laptop won't connect to the VPN since this morning. What should I try
> before I raise a ticket?

> We think someone's account has been compromised. What do we do in the first
> hour, and who needs to know?

> One of my team keeps missing deadlines. When does informal coaching turn into
> a formal improvement plan?

## Related

- [Use public workspaces]({{ '/guides/use-public-workspaces/' | relative_url }})
- [Workspace scenarios]({{ '/explanation/scenarios/workspaces/' | relative_url }}): sample documents and demo questions.
- [Work with ServiceNow tickets from chat]({{ '/guides/servicenow/' | relative_url }}): when the answer should become a ticket.
