---
layout: page
title: "Work with your email, calendar, and files from chat"
description: "Ask about your mail, meetings, OneDrive, and SharePoint in chat, and have SimpleChat prepare replies and invitations that you review before anything is sent."
permalink: /scenarios/email-calendar-files/
nav_section: scenarios
map:
  stages:
    - title: An admin or agent owner sets up
      nodes:
        - { icon: bi-robot, title: "Agents and actions", text: "Enable Agents and an actions scope", who: admin }
        - { icon: bi-microsoft, title: "Microsoft 365 actions", text: "Email, Calendar, OneDrive, SharePoint Online", who: admin }
    - title: You connect, once
      nodes:
        - { icon: bi-box-arrow-in-right, title: "Connect Microsoft 365", text: "Your own sign-in; your own permissions", who: user }
    - title: You ask
      nodes:
        - { icon: bi-chat-dots, title: "An agent, or Orchestrate", text: "Reads only what you can read", who: user }
    - title: You decide
      nodes:
        - { icon: bi-envelope-check, title: "Review before sending", text: "Send, Send now, or Cancel", who: user }
---

## What you end up with

You ask about your own mail, meetings, and files the way you would ask an
assistant: what needs a reply, what's on this week, where the latest version of
a document is. SimpleChat reads them as you, with your own permissions, and when
you ask it to reply or set up a meeting it prepares the message for you to
check before it goes.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Turn on **Enable Agents** and an actions scope. See [Agents and actions settings]({{ '/admin/agents-actions/' | relative_url }}). |
| Admin or agent owner | Create the Microsoft 365 actions the job needs: **Microsoft 365 Email**, **Calendar**, **OneDrive**, and **SharePoint Online** are separate, so an agent gets only what it needs. Keep sending separate from reading, and keep manual review for messages that must not leave without a person checking them. See the [Email]({{ '/reference/actions/m365-email/' | relative_url }}), [Calendar]({{ '/reference/actions/m365-calendar/' | relative_url }}), [OneDrive]({{ '/reference/actions/m365-onedrive/' | relative_url }}), and [SharePoint Online]({{ '/reference/actions/m365-sharepoint/' | relative_url }}) action pages. |
| Admin, optional | Turn on **Enable Chat Orchestration** so a plan can use these actions in a multi-step request. |
| You | Choose **Connect Microsoft 365** the first time chat asks. |

Orchestrate, actions, and workflows are off by default, so each organization's
admins manage their own rollout.

## Steps

1. Start a chat with an agent that has the Microsoft 365 actions, or turn on
   **Orchestrate**.
2. Ask your question. The first time, chat pauses and offers **Connect
   Microsoft 365**. Sign in with your own account; your request then carries on.
3. Read the answer. Emails, events, and files are cited so you can open the
   original.
4. When you ask for a reply or an invitation, chat shows a card with the
   recipients, subject, and full text, or the meeting time and attendees.
   Check it, then choose **Send** or **Cancel**. Approving a plan doesn't send
   a message that is set for review. See
   [Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }}).
5. If you missed the card, open **Approvals** to find it again. See
   [Review approval requests]({{ '/guides/review-approval-requests/' | relative_url }}).

{% include media.html src="scenarios/email-review-card.png"
                      alt="A prepared email card in chat showing the recipient, subject, and full body, with Send and Cancel buttons."
                      capture="Ask an agent with a manual-review Microsoft 365 Email action to draft a reply, and capture the card before sending. Use a test mailbox and made-up names." %}

In a shared conversation, asking about your own Microsoft 365 data shares what
that request reads with the conversation's participants. Ask in a private
conversation when it shouldn't be shared.

## Prompts to try

> What came in from the Fabrikam team this week that I still haven't answered?

> Find a 30-minute slot on Thursday or Friday when Priya and Sam are both free,
> and draft an invite for a budget check-in.

> Where's the latest version of the Q3 board deck? I think it's in the Finance
> SharePoint site.

> Draft a reply to Lee saying we can move the review to next week, and keep it
> short. Don't send it yet.

## Related

- [Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }})
- [Get the same briefing every week]({{ '/scenarios/weekly-briefing/' | relative_url }}): a workflow can read your mail on a schedule.
- [Microsoft Teams app]({{ '/guides/microsoft-teams-app/' | relative_url }})
