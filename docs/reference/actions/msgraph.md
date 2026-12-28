---
layout: page
title: "Microsoft Graph"
description: "Full guide for the Microsoft Graph SimpleChat action."
section: "Reference"
audience: user
version: "0.261.129"
---

<!-- action-slug: msgraph -->

{% include media.html src="reference/actions-msgraph-configuration.png" alt="The Microsoft Graph configuration pane noting the action uses the signed-in user's delegated permissions, above capability toggles for reading profile, mailbox timezone, calendar events, and mail, and for creating calendar invites and sending mail with their delivery mode selectors." title="Microsoft Graph action configuration" capture="Capture Default Microsoft Graph Capabilities and mail/calendar delivery settings. Redact user identifiers." %}

## What it does

The combined Microsoft Graph action is **legacy-only** from version
**0.261.029**. Existing records remain editable and runnable, but new combined
actions, clones, and recreation after deletion are not supported. For a new
setup, use the separate [Calendar](../m365-calendar/), [Email](../m365-email/),
[OneDrive](../m365-onedrive/), or [SharePoint Online](../m365-sharepoint/) action.
Existing Email, Calendar, and OneDrive operations also follow the new
[sharing acknowledgement rules]({{ '/guides/microsoft-365-conversation-data/' | relative_url }}).

Microsoft Graph uses the signed-in user's delegated permissions and the standard Graph endpoint. Its capabilities include profile, timezone, calendar events, calendar invites, mail read/update/send, directory search, user lookup, OneDrive listing, and security alerts available to the user.

## When to use it

- **Choose it when** you maintain an existing combined Microsoft Graph action.
- **Choose something else when** you're setting up something new: use the separate Calendar, Email, OneDrive, or SharePoint Online action.

Use Microsoft Graph when an agent should help with Microsoft 365 work in the user's own context: drafting mail, checking calendar context, finding people, or listing OneDrive items. Do not use it for app-wide mailbox automation unless delegated-user behavior is intended and consented. Keep mail/calendar sending modes conservative when users must review drafts before delivery.

## Example request

> What's on my calendar tomorrow?

## What an admin sets up

- Nothing new: existing records stay editable and runnable, and new combined actions can't be created.

## Where it's used

- **Agents** that already have it attached, in chat and in workflows that run those agents.

## Before you start

- Microsoft Graph permissions and consent appropriate for enabled capabilities.
- Signed-in users who are allowed to use the action.
- A decision about risky capabilities, especially **Send mail** and **Create calendar invites**.
- Agents/actions enabled with [`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }}).

## Configure the action

1. Open an existing **Microsoft Graph** action for editing.
2. Review **Default Microsoft Graph Capabilities** and enable only needed operations.
3. For mail, choose manual draft, delayed draft, or auto-send where allowed.
4. Set mail delay seconds when using delayed delivery.
5. For calendar invites, choose the invite delivery behavior and delay seconds when applicable.
6. Save and assign the action only to agents that need Microsoft 365 access.

## Example prompts

- "Draft a reply to the latest unread message from Contoso and leave it for my review."
- "Find free time tomorrow afternoon and create a Teams meeting invite for these attendees."
- "Search the directory for Alex Chen and show the likely match with email address."

## Outgoing action review

From **0.261.038**, existing combined Graph actions use the same Chat,
Approvals, and workflow review cards as the separate [Email](../m365-email/)
and [Calendar](../m365-calendar/) actions. Manual operations require the data
owner's Send; delayed operations expose Send now and Cancel until claimed.
Reconnecting refreshes the existing action instead of creating another draft.

Email Send uses the reviewed content and retains the original Outlook draft.
Cancel also leaves the draft and cannot recall a completed send. Check Outlook
before preparing another action when the card reports an unknown outcome.
Historical actions with no trustworthy binding must be prepared again.

## Mail and calendar history

From **0.261.129**, **Read my mail** and **Read my calendar events** in a legacy
action accept the same search words, date ranges, and continuation as the
separate [Email](../m365-email/) and [Calendar](../m365-calendar/) actions, so
an agent can read older mail and past or future events. No capability or
permission change is needed.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Graph calls fail for one user | Delegated permission, consent, or mailbox access is missing for that user. | Confirm Graph scopes and have the user re-consent if required. |
| Mail sends when drafts were expected | The action is configured for auto-send. | Change mail delivery mode to manual draft or delayed draft. |
| Calendar invite lacks group members | The prompt or permissions did not include resolvable group context. | Enable invite capability and include group/workspace context. |
| An orchestrated invite went to only some of a group's members | Since **1.0.325**, an invite that goes out without a card lists the group's members in a form, and only the people the user chose are invited. | Choose everyone meant in the form, or use manual draft delivery so the card shows the attendees. |
| An orchestrated invite to a group was not made | The group's members could not be read for the user, or there were more than 40 of them. | Check the user's group membership, or use manual draft delivery for large groups. |
| The agent says it can only read recent mail or upcoming events | The deployment predates **0.261.129**, whose mail and calendar reads added date ranges and search. | Update SimpleChat, then ask for a specific date range, topic, or sender. |

## Related

- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Agents administration]({{ '/admin/agents-actions/' | relative_url }})
- [Governance]({{ '/admin/governance/' | relative_url }})
