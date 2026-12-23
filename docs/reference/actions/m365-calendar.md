---
layout: page
title: "Microsoft 365 Calendar"
description: "Read and search calendar events in any time range and prepare invitations using delegated Microsoft 365 access."
section: "Reference"
audience: user
version: "0.261.321"
---

<!-- action-slug: m365-calendar -->

## What it does

Microsoft 365 Calendar gives an agent calendar events, mailbox time zone, and
invitation capabilities without also granting it Email, OneDrive, or SharePoint
tools. Interactive requests use the person asking, not the agent's creator.

Use it to discuss past or upcoming meetings, find a meeting by topic or
attendee, or prepare an invitation. Calendar writes
keep their configured manual, delayed, or automatic delivery behavior; permission
to share calendar context does not replace invitation approval.

## When to use it

- **Choose it when** people want to find meetings, check their schedule, or prepare an invitation in chat.
- **Choose something else when** an app-wide account should send invitations on its own: the action works only with the asking person's own access.

## Example request

> What meetings do I have with the finance team next week, and when is everyone free for an hour?

## What an admin sets up

- Microsoft 365 turned on under Admin Settings > Enterprise Connections, with the delegated Microsoft Graph permissions the chosen capabilities need.
- An invitation delivery mode: manual review keeps people in control of what's sent.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.
- **Workflows** with a Microsoft 365 **Run as** account, which run as that person after they approve.

## Configure and use

Create a **Microsoft 365 Calendar** action, enable the required capabilities,
and assign it to an agent. Choose conservative invitation delivery settings if
users should review invitations before sending.

Chat offers **Connect Microsoft 365** before model execution when Calendar
consent is missing. Selecting Calendar requests its event, invitation,
timezone, and recipient-lookup permission bundle in one consent flow.
This does not enable invitation capabilities that the action owner disabled.

Microsoft Entra consent is separate from SimpleChat's sharing acknowledgement.
In a shared conversation, the acknowledgement explains that calendar context
may be disclosed to participants. The action's maximum acknowledgement duration
can be shorter than the user's saved preference.

Example: "What meetings do I have tomorrow, and prepare an invitation for the
project review without sending it yet."

Since **0.261.321**, Orchestrate can use this action directly or through an authorized
agent. Explicit operation intent allows configured invitation creation and complete
named inputs from earlier work. Gathering intent remains read-only. Plan approval
does not replace manual invitation review or change delayed/automatic delivery settings.

## Find past and future events

Implemented in version: **0.261.129** (`application/single_app/config.py`).

**Read my calendar events** reads any time range, past or future, and lists
each occurrence of a recurring meeting separately. The agent narrows a request
with these parameters:

| Parameter | What it does |
|---|---|
| `start_datetime`, `end_datetime` | The time range to read; each requires the other. A date without a time for `end_datetime` includes that whole day. |
| `query` | Plain words that must all appear in the subject, location, organizer, attendees, categories, or description. |
| `order` | `oldest_first` (default) or `newest_first`, for example to find the most recent past meeting on a topic. |
| `starts_in_range` | Leaves out events that were already in progress at `start_datetime`. |
| `top` | Up to 25 events per call. |
| `select_fields` | Extra Graph fields to request. Event identity, subject, times, location, organizer, all-day state and `webLink` are still requested for source cards. |

Dates and times without a time zone are read as UTC, and event times are
returned in UTC. Since **0.261.303** each event also carries a `when_display`
span in the reader's browser time zone, which answers copy as written.
**Read my mailbox timezone** gives the agent the mailbox time zone for other
time questions.

Without a time range, the tool reads events from now through the next 30 days.
Before this version, a call without a range listed the oldest events in the
calendar and returned each recurring series once instead of its occurrences.

Example: "When did I last meet with the Fabrikam team, and who attended?"

### Read a long range

Each result includes a `coverage` summary: the range and order that were read,
how many events were examined, the earliest and latest start returned, and
whether the range was read completely. When more events exist,
`coverage.continue_with` holds the arguments for the next set, and a
continuation doesn't repeat an event from an earlier page.

Microsoft Graph can't search inside a calendar range, so SimpleChat matches
`query` words itself and examines up to 1,000 events per call. The description
is matched through its preview, the start of the event body.

In `oldest_first` order, events already in progress at `start_datetime` come
first. When more of them exist than `top` allows, or more events share one start
time than `top` allows, the note says so and suggests a larger `top`.

### Permissions and limits

Past and future events use the same delegated `Calendars.Read` permission, so
no new consent or app registration change is needed.

- Only the user's default calendar is read. Other calendars, including shared
  and group calendars, aren't included.
- Events that were deleted, by the user or a retention policy, can't be
  returned.

## Cited events and a consistent list

Implemented in version: **0.261.303** (`application/single_app/config.py`).

Every event that **Read my calendar events** returns carries a citation value, and
the answer cites each event it mentions with a chip that shows the event's title.
Clicking the chip opens a card with when, where and the organizer, and **Open in
Outlook** opens the specific event in Outlook on the web in a new tab. Cited events
are also listed under **Calendar** in the conversation's **Documents** pane, with
**Open in Outlook**. The reply's **Sources** panel offers the same action.

Refined in version: **0.261.305** (`application/single_app/config.py`). Custom
selections and keyword matching retain baseline citation metadata when temporary
scan-only fields are removed. Source cards stay readable in light and dark themes.
Saved history is unchanged: a record without an online URL explains that its link
is unavailable. Recall the event again to refresh its details and capture a Graph
link if one is available.

Lists of events always use the same layout:

```text
3 events, earliest first:
1. **Standup** — Thu, Oct 8, 2026, 2:00 PM – 2:30 PM EDT · Teams · Organizer: Ann Lee [citation]
2. ...
```

The time span is in the reader's browser time zone, an all-day event shows
"All day", and the location and organizer parts are left out when they are empty.
Direct-answer guidance avoids routine provenance introductions without removing
meeting locations, organizers, citations or incomplete-coverage disclosures.

## Workflow identity

A workflow uses its explicitly approved **Microsoft 365 Run as** account for
both manual and scheduled runs. Connecting that account in Profile does not
automatically authorize a workflow. Material workflow changes require renewed
approval from the account holder.

## Review an invitation

Implemented in version: **0.261.038** (`application/single_app/config.py`).

In manual mode, the invitation appears as an action card in Chat as soon as it
is saved, even while the agent's answer is streaming. Review the attendees,
subject, body, start/end time, timezone, location, and Teams option before
selecting **Send**. **Cancel** stops the pending invitation without creating an
event. Approvals and workflow activity can recover the same saved card.

Only the data owner can send or cancel. Another conversation participant or
workflow runner cannot approve on the owner's behalf. Shared viewers receive a
read-only summary without private body or attendee lists.

Delayed mode shows the scheduled time and, while allowed, **Send now** and
**Cancel**. The browser never sends an invitation because its countdown expires
or a historical card is loaded. A lost interactive timer requires renewed
review rather than automatic replay after a restart.

Send rechecks current access and the reviewed revision. Reconnect returns to the
same invitation without rerunning the agent or sending automatically. Concurrent
clicks cannot claim separate deliveries. If Graph may have created the event
but the response was interrupted, the card requires checking Outlook instead of
blindly retrying. Cancel is not a recall of an already-created meeting.

Automatic invitation mode retains its immediate behavior, without a second
Send button. Older unbound pending invitations remain visible and cancellable,
but need to be prepared again for safe confirmation.


## Modern interface action configuration

The Modern interface editor registers this as a native Microsoft 365 action instead of relying on the legacy Microsoft Graph action. Capability switches come from the action catalogue and are stored under `additionalFields.m365_capabilities`, so owners can expose only the calendar, email, file, or site operations this action needs.

The Microsoft Graph endpoint is read-only and derived from the deployment cloud: commercial deployments use `graph.microsoft.com`, and US Government deployments use `graph.microsoft.us`. Custom cloud endpoint behavior follows the deployment's configured Microsoft 365 runtime instead of being edited per action.

Connection testing appears in **Authentication**, after the delegated or workflow identity choice. The Modern interface editor no longer offers ad hoc custom fields; preserved legacy values remain available in **Advanced → JSON**.

## Related

- [Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }})
- [Email action]({{ '/reference/actions/m365-email/' | relative_url }})
- [Legacy Microsoft Graph]({{ '/reference/actions/msgraph/' | relative_url }})
