---
layout: page
title: "Review approval requests"
description: "Find, approve, or deny requests that need reviewer action."
section: "Guides"
audience: user
version: "0.261.428"
---

## What this does

The **Approval Requests** page lists pending and historical requests such as ownership changes, document deletion, group deletion, user actions, and agent template submissions. Reviewers inspect details, comment, and approve or deny eligible requests.

{% include media.html type="video"
                      title="Review approval requests walkthrough"
                      poster="video-posters/guide-review-approval-requests.png"
                      capture="Recording planned. Show review approval requests end to end and explain why this task helps a user." %}

## Why you would use this

Approvals create a checkpoint before sensitive actions execute. Use this page when a request can affect another user, remove shared content, or publish a template. Microsoft 365 outgoing actions also appear here so a saved email or invitation remains recoverable when its chat response is interrupted.

## Before you start

- You must have reviewer access for the request type.
- Agent template approvals depend on `enable_agent_template_gallery`; see [Agents settings]({{ '/admin/agents-actions/' | relative_url }}).
- Safety and feedback review roles may be governed from [Safety settings]({{ '/admin/security/' | relative_url }}).

## Steps

1. Open **Approval Requests**.
2. Use **Search approvals...** to find a request.
3. Set **Pending Only** or **All Statuses**.

{% include media.html src="guides/review-approval-requests-step-3.png"
                      alt="The Approval Requests page with the search box, the Pending Only status filter, the request type filter, and the results table, shown here with an empty queue."
                      title="Review approval requests step 3"
                      capture="Capture the review approval requests task at this step in SimpleChat with realistic sample data and redact secrets." %}

4. Use **All Types** to filter by request type.
5. Open the request action from **Actions**.
6. Review **Request Details**, including **Request Type**, **Target**, **Requested By**, **Date**, and **Reason**.
7. Add a comment and select **Approve & Execute** or **Deny Request**.

{% include media.html src="guides/review-approval-requests-step-7.png"
                      alt="Screenshot showing review approval requests step 7."
                      title="Review approval requests step 7"
                      capture="Capture the review approval requests task at this step in SimpleChat with realistic sample data and redact secrets." %}

8. For templates, use **Agent Template Approvals** and its status filters.

## In the V2 interface

From **0.261.287**, **Approval requests** in the V2 sidebar opens a full-page view laid out like V2 Admin Settings. A left rail groups the queues so you review one kind of request at a time, the center lists the requests in that queue, and the right pane shows the selected request with its decision controls.

| Category | What it holds |
| --- | --- |
| **Dashboard** | What is waiting on you, what you asked for, and what was decided recently. From **0.261.298**. |
| **All requests** | Every approval request you can see. The page opens here. |
| **Group requests** | Ownership changes, document and group deletion, user document deletion, and requests to read a group's conversations. |
| **Microsoft 365** | Source-sharing, extended file analysis, and workflow Run as approvals. |
| **Support data** | Administrator requests to release your whole personal-conversation snapshots. Only the actual owner can decide. From **0.261.428**. |
| **Safety remediation** | Warn, suspend and block requests raised from safety violation reviews. Shown to the **Admin**, **ControlCenterAdmin** and **SafetyViolationAdmin** roles. From **0.261.298**. |
| **Content screening** | Screened documents waiting for review. Withheld from 1.0: upgrading removed these requests, and none are created. |
| **Outgoing actions** | Emails and other Microsoft 365 actions waiting for you to send or cancel. |
| **Waiting requests** | Saved chat requests paused for an approval or a sign-in, with **Resume** or connect-and-resume. |
| **Agent templates** | Templates submitted for the shared gallery. Shown to admins only. |

The badge on the active category counts its pending items, and **Refresh** reloads the current queue. Each selected request has its own address, such as `/v2/approvals/group/<id>`, so it can be bookmarked or shared with another reviewer. Links in notifications and older bookmarks (`?approval_id=`, `?m365_approval=`, `#agent-template-approvals`) open the matching request. On a narrow screen the rail becomes a category picker, and the rail can be collapsed on wider screens; that choice is remembered.

### Dashboard

The **Dashboard** category counts the requests you can see, the same ones the lists show you: requests waiting on you, those of them that expire within 24 hours, your own pending requests, every pending request you can see, requests decided in the last 7, 30 or 90 days by outcome, pending requests by type, and the oldest requests waiting on you. Select a figure to open the list it counts; the list keeps that filter in its address, such as `/v2/approvals/all?show=mine` for requests waiting on you, so it can be bookmarked too.

### Safety remediation

Safety reviewers can follow the suspensions and blocks they requested, and approvers can find the ones waiting for them, without searching every request. **Group requests** no longer lists these requests. Which requests you see, and whether you can approve them, is still decided by the server as for every other request.

## Requests to read a group's conversations

A **Read Group Conversations** request comes from an owner or admin of a group who needs to read
conversations that used the group's documents. It shows the reason, the case number, how long the
access lasts, what the reader can and can't do, and the conversations.

- Another owner or admin of the group, or a platform administrator, can approve it, as the
  administrator has set. The person who asked can't.
- If one of the conversations is yours, you don't see the request.
- Before you can approve, choose **Tell them** or **Don't tell them**. The notification the people in
  the conversations would get is shown, and it doesn't name the reader. An administrator can decide
  this for every request instead, and then the page says which it is.
- Choose **Approve reading**, or enter a comment and deny the request.
- Approving gives read-only access that ends by itself. To end it sooner, open the request again and
  choose **End access**.

## Support conversation data requests

Implemented in **0.261.428**, support-data requests use a separate owner-only
queue, not the generic administrative **Approve & Execute** action. In V2,
open **Support data**; on the classic page, use **Support data requests**.
Personal notifications open the specific request.

Review the requesting administrator, purpose, conversations, cutoff, expiry
and privacy mode. **Review my snapshot preview** prepares a fingerprint-bound
release; approval covers the whole requested text snapshot, not only the
small preview or the diagnostic log window. If AI privacy processing is
selected, approval includes sending already-scrubbed text to the indicated
default model.

You can approve, decline, or revoke future transcript downloads. An Admin or
ControlCenterAdmin role does not grant approval authority over another
person's messages. Changes to content/availability or disclosure require a
new review. Downloaded copies and already-submitted AI inputs cannot be
recalled. The regular approval Dashboard/All requests lists remain the
administrative queue; support-data decisions live in their own category.

See [Export diagnostic logs for support]({{ '/guides/export-support-logs/' | relative_url }}).

## Microsoft 365 outgoing actions

From **0.261.038**, the Microsoft 365 outgoing-actions section references the
same records as Chat and workflow activity, not a second executable request.
Only the data owner can review the complete content and send or cancel.
Other approval-reviewer roles do not grant permission to send another person's
email or invitation.

Manual actions wait for **Send**. Delayed actions offer **Send now** and
**Cancel** while still pending. Refreshing this page, reconnecting, or reaching
zero on a countdown does not send anything. A status-refresh failure remains
visible instead of being presented as an empty inbox.

Cancel leaves an existing Outlook draft and does not recall a sent message.
Email Send also retains the draft; do not send it a second time from Outlook.
For an unknown outcome, inspect Outlook before preparing a replacement.
Source-sharing, analysis, and workflow Run as approvals remain separate
decisions. See [Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }}).

## Verify it worked

The request status changes in the table. Approved executable requests complete the requested action, while denied requests remain recorded with the decision.

## Safety violation actions

From **0.261.297**, a safety reviewer's **Warn user** is sent as soon as the review is saved and no longer creates an approval request: a warning restricts nothing, so it does not need a second person. **Suspend user** and **Block user** still create one, because they take away a person's access. Another eligible reviewer must approve them; the reviewer who requested one can deny it to cancel it but can never approve it. Eligible reviewers hold the `Admin` role, or `ControlCenterAdmin` when Control Center requires that role. A **Warn User** request created before 0.261.297 can still be approved, and the warning is then sent.

When an approved suspension or block takes effect, the user sees an **Access restricted** screen whenever they sign in, with the notification from the request and, for a suspension, when access returns. Accounts with the `Admin` role are not affected by access restrictions. See [Review safety violations]({{ '/guides/admin-review-safety-violations/' | relative_url }}).

From **0.261.298**, denying a suspension or block request, or letting it expire after three days without a decision, unlocks the violation it was raised from, which then shows the outcome. The safety reviewer can choose another action or request it again from the violation.

## Review screened document content

> **Withheld from 1.0:** Content Screening is not part of the 1.0 release. Upgrading to 1.0 released every held document and removed its review requests, and content review is not available. This section describes the capability for when it returns.

Content-screening requests use a dedicated evidence and remediation workflow rather than the generic **Approve & Execute** action. The whole document stays unavailable until its complete scan and required review are resolved.

From **0.261.230**, a note at the top of **Approval Requests** links to **Content review** while content screening is turned on. Each content-screening request also has its own **Open content review** link, so documents held before screening was turned off can still be reviewed.

For this review type, personal owners and group/public workspace Owners, Admins, and DocumentManagers can review their own uploads. That does not change the self-approval rules for other request types. Follow [Screen and review workspace documents]({{ '/guides/review-screened-documents/' | relative_url }}) to accept a retained flag, remove precise content, or publish a clean candidate.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| You cannot approve a request | You are not an eligible reviewer | Ask an eligible reviewer or admin to handle it. |
| Completed requests are hidden | The status filter is **Pending Only** | Change it to **All Statuses**. |

## Related

- [Create an agent]({{ '/guides/create-an-agent/' | relative_url }})
- [Agents settings]({{ '/admin/agents-actions/' | relative_url }})
- [Safety settings]({{ '/admin/security/' | relative_url }})
