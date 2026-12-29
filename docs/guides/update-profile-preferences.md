---
layout: page
title: "Update profile preferences"
description: "Adjust personal SimpleChat preferences such as appearance, tutorials, notifications, memory, and retention."
section: "Guides"
audience: user
---

## What this does

The Profile page combines account information, usage statistics, and personal preferences. This guide opens settings and saves changes that affect only your SimpleChat experience.

Keep memories specific and editable, and do not store secrets in them.
Personal instructions, voice choices, and interface preferences do not
override organization policy, source permissions, or deployment capabilities.

## Why you would use this

Profile preferences are for personal comfort and control: font size, navigation behavior, tutorial buttons, desktop notifications, fact memory, retention, microphone permission, and text-to-speech. They replace admin requests for account-only changes; they do not change tenant-wide settings.

## Before you start

- You must be signed in.
- Some cards appear only when admins enable features such as `enable_desktop_notifications`, `enable_fact_memory_plugin`, or retention policy toggles.
- Browser permission may be required for microphone or desktop notifications.

## Steps

1. Open **Profile**.
2. Choose **Settings**.
3. In **Appearance Preferences**, pick **Font size** and select **Save Font Size**.

{% include media.html src="guides/update-profile-preferences-step-3.png"
                      alt="The profile Settings tab showing preference cards for font size, response completion audio, navigation, Latest Features visibility, tutorials, desktop notifications, conversation navigation, fact memory, microphone permission, and text-to-speech voice."
                      title="Update profile preferences step 3"
                      capture="Capture the update profile preferences task at this step in SimpleChat with realistic sample data and redact secrets." %}

4. In **Navigation Preferences**, choose the sidebar hide button style and select **Save Navigation Preferences**.
5. In **Tutorial Preferences**, choose whether tutorial buttons appear and select **Save Tutorial Preferences**.

{% include media.html src="guides/update-profile-preferences-step-5.png"
                      alt="The Tutorial Preferences card with the switch that shows or hides the floating guided tutorial launchers on Chat and Personal Workspace, and its Save Tutorial Preference button."
                      title="Update profile preferences step 5"
                      capture="Capture the update profile preferences task at this step in SimpleChat with realistic sample data and redact secrets." %}

6. If shown, configure **Desktop Conversation Notifications**, **Fact Memory**, retention settings, microphone permission, or text-to-speech settings.
7. In **Workflow Alert Sounds**, choose whether workflow alerts can play sounds in this browser. The switch takes effect at once and applies only to this browser, so a shared operations screen and your own laptop can differ. See [Alerts that need acknowledgment]({{ '/guides/manage-notifications/#alerts-that-need-acknowledgment' | relative_url }}).

## In the new interface

### Choose modern or classic

Implemented in version: **0.261.449** (`application/single_app/config.py`).

If your administrator allows both interfaces, the account menu contains **Switch
to modern UI** in classic and **Switch to classic UI** in modern. The switch saves
your account preference before navigating, so it follows you across browsers and
sign-ins. Where possible, it keeps the page or conversation you were viewing.
A save error leaves you on the current page so you can retry.

Admins can require one interface. The switch then disappears, but your preference
is retained for when both become available again. See
[Interface selection](https://github.com/microsoft/simplechat/blob/Development/docs/explanation/features/UI_INTERFACE_SELECTION.md).

### Personal preferences

In the new interface, open **User Settings** from the account menu. The left rail lists
**Preferences**, **Stats**, **Groups**, **Public**, **Feedback**, and
**Violations**. To give the settings more room, collapse the rail to icons with the button
at its top. The rail stays collapsed until you expand it again, on any device.

Each tab is laid out as cards. On wide screens an **On this page** index on the right
lists them, so you can jump straight to a card. Preferences are grouped under
**Appearance**, **Chat**, **Voice and audio**, **Notifications and alerts**, **Help and
guidance**, **Memory and data**, **Connected accounts**, **Files from conversations**, and **Diagrams and charts**. Most changes save as soon as you make them.

**Files from conversations** decides whether files, charts, diagrams and images a conversation makes are saved to a
workspace always, when you ask, or never. See
[Reuse a generated file]({{ '/guides/reuse-generated-files/' | relative_url }}).

### Return to your custom colors

Implemented in version: **0.261.459** (`application/single_app/config.py`).

In **Preferences > Color mode**, choose **Custom**, adjust your colors, and select
**Save my color mode**. Once a palette is saved, the button above your account in
the sidebar cycles **Light -> Dark -> Custom -> Light**. Its label and icon show
the next mode; **Custom mode** has the same palette icon as Custom in Settings.
Switching to Light or Dark keeps your saved colors, so you can return to them
without reopening Settings.

Custom is skipped when no valid palette is saved or your administrator disables
custom modes. The button then switches between Light and Dark as before.
**Match system** remains available in Settings. The sidebar selection saves to
your account and also works when navigation is collapsed or opened on a phone.

### Other personal preferences

The picture beside your name in the rail and at the top of **User Settings** is your Microsoft 365
photo, which SimpleChat reads when it first sees you. If you change your photo in Microsoft 365,
choose **Refresh photo** in the page header to fetch it again; both pictures change as soon as the
new one arrives. If Microsoft 365 returns no photo, your initials are shown and a message says so.
If the refresh fails, your current photo stays and a message says what went wrong, so you can try
again. On a phone the button shows only its icon, and its name is still **Refresh photo**.

Under **Voice and audio**, which cards appear depends on what your administrator has
turned on:

- **Completion sounds** plays a short sound when a reply finishes while you are looking at
  something else, such as another conversation, another page, or another window. Pick a
  sound and volume, and use **Preview** to hear it. **Mute for now** silences it without losing
  your choice.
- **Spoken replies** sets the voice, quality (**HD**, the most natural, or **SD**, which
  starts sooner) and speed used when a reply is read aloud, with a sample you can play. Turn
  on **Read replies aloud automatically** to hear each reply in the open conversation as soon
  as it finishes. The speaker beside the microphone in the message box changes the same
  settings without leaving the chat. See [Listen to replies]({{ '/guides/listen-to-replies/' | relative_url }}).
- **Microphone** shows whether this browser lets the site use your microphone for voice
  input, and lets you allow it.

Under **Help and guidance**:

- **Latest Features** controls the shortcut to recent changes in the navigation rail. Select
  **Hide for this version** to remove it; it returns by itself after the next upgrade, so
  you still hear about new features. You can also hide it with the button beside the
  shortcut, or bring it back with **Show again**. The setting is shared with the classic
  interface.
- **Guided tours** walk you through the controls on a page, one step at a time. Each page
  with a tour has a help button in its header, and **Start now** opens the page and starts
  the tour. Turn individual tours off, or use **Show tour buttons** to turn them all off.
  That switch is shared with the classic interface's tutorial buttons.

Under **Memory and data**, **Fact memory** holds what the assistant should know about you.
Add a memory as an **Instruction**, which shapes every reply, or a **Fact**, which is
recalled only when it is relevant to what you ask. The list beside the editor lets you
search and filter your memories; select one to change its wording or type, or to delete
it. If your administrator has turned fact memory off, the card says so: you can still tidy
your memories, but they are not used until it is turned back on.

Under **Memory and data**, **Suggestions after each answer** has two switches. **Suggest follow-up questions**
shows up to four questions you might ask next under the latest answer; select one to
send it. **Suggest things to remember** lets the assistant offer to save something you mentioned,
such as your role or a project. The offer is a card under the answer with **Save**, **Edit** and
**Not now**. You get the same card when you ask the assistant to remember or change something,
and one with **Forget** when you ask it to forget something. The memory changes only when you
choose **Save** or **Forget**, and the line that replaces the card offers **Undo**.
When a memory is for a whole group, the card says so before you choose.
With this switch off, add and change memories in **Fact memory** instead. You can also turn either one off from the chat, with
**Turn off suggestions** beside the questions or **Don't suggest memories** on an offer;
these switches turn it back on. In the classic interface the same switches are on
**Profile > Settings > Chat Suggestions**.

**Retention** sets how long your own conversations and
documents are kept. You can follow your organization's default, keep them indefinitely, or
pick a period. Select **Save** to apply it: items older than the period are deleted at the
next retention run, and deleted conversations are archived first if your organization has
archiving turned on.

Under **Connected accounts**, the Microsoft 365 cards cover the same ground as the classic
page, described in the next section: **Microsoft 365 sharing**, **Chat connection**,
**Workflow connection**, and **Workflow authorizations**. Every revocation and disconnect asks
you to confirm first. Chat reconnect opens Microsoft sign-in in a pop-up and keeps you on the
page; connecting for workflows signs in through the classic Profile page and returns there.

The **Groups** and **Public** tabs list the workspaces you can use, with your role in each.
From version **0.261.296**, every row has **Open**, which takes you straight to that
workspace, next to **Set active**, which only changes where new work in this interface is
scoped and keeps you in settings. Opening a group also makes it your active group, because a
group's pages work in the active group. Opening a public workspace leaves your active public
workspace as it was.

**Violations** is always listed. If content safety is off for your application, the tab
says so instead of showing an empty list.

## Microsoft 365 data preferences

Calendar, Email, OneDrive, and SharePoint have independent sharing preferences,
so users can control disclosure even when they cannot edit the agent or action.
OneDrive and SharePoint also have separate fast/deeper-analysis preferences.
Workflow connections are explicit, revocable opt-ins and are not implied by
ordinary sign-in.

The workflow connection status is not the status of interactive chat. When
an agent needs Microsoft 365 consent, Chat offers **Connect Microsoft 365**
in the conversation and resumes the saved request after sign-in.
For workflows, select each source once; its supported read/write permissions
are explained before Microsoft's consent step, without extra permission
checkboxes. Action capability limits and outgoing-delivery review still apply.

### Review workflow authorizations

Since **0.261.374**, **Workflow authorizations** shows the current workflow name
instead of its identifier in both User Settings and classic Profile. Choose
**Open** beside an authorization to inspect that workflow's overview in the new
interface, in a new tab, without leaving your settings. Group workflows open in
their own group's workspace; opening a workflow does not run it.

Use **Revoke** to withdraw a pending or approved workflow revision's permission
to use your Microsoft 365 account. Confirmation is still required, and already
published answers and evidence are not removed. Multiple authorizations for
different revisions remain separate.

Deleted workflows and workflows you can no longer access are not listed. Their
authorization audit history is retained, and execution still checks current
access. If the current page has no accessible workflows but more records exist,
choose **Load more authorizations** to continue.

### Reconnect Microsoft 365 for chat

Use the separate **Microsoft 365 chat connection** card to reconnect even when
no chat is waiting or a saved sign-in is already present. Select sources, choose
**Reconnect Microsoft 365 for chat**, and verify your same-account sign-in with
Microsoft. Then retry the original question. This renews the current interactive
connection without changing saved workflow connections, permissions at the
source, or sharing approvals.

Since **0.261.355**, the card distinguishes **saved** chat connections from
**session-only** connections. With Key Vault secret storage configured, reconnect
once to save a separate encrypted chat credential that survives browser restarts
and app sign-out/sign-in. Routine access-token expiry no longer erases the
connected-source list. Microsoft or your organization can still require a new
sign-in. Without Key Vault, the card explains that chat lasts only for the
current app session.

**Disconnect chat** asks for confirmation and removes that chat credential
without disconnecting workflows. Signing out of SimpleChat leaves saved chat
connections intact; disconnect explicitly when you no longer want one saved.

See [Microsoft 365 data and approvals]({{ '/guides/microsoft-365-conversation-data/' | relative_url }})
for approval duration, retained-evidence sharing, and Run as behavior
introduced in **0.261.029** and updated in **0.261.034**.

## Verify it worked

Each card shows a status message after saving. Reload the app and confirm the preference still applies.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| A preference card is missing | The admin disabled that feature | Ask whether the related capability can be enabled. |
| Browser notifications do not appear | Browser permission or profile preference is off | Allow notifications and save the preference again. |
| My picture did not change after I updated my Microsoft 365 photo | SimpleChat keeps the photo it read when it first saw you | Choose **Refresh photo** in the User Settings header in the new interface, or **Refresh Profile Image** on the Profile page in the classic one. |

## Related

- [Manage notifications]({{ '/guides/manage-notifications/' | relative_url }})
- [Manage group workspaces]({{ '/guides/manage-group-workspaces/' | relative_url }})
- [Use public workspaces]({{ '/guides/use-public-workspaces/' | relative_url }})
- [Send feedback]({{ '/guides/send-feedback/' | relative_url }})
- [Safety settings]({{ '/admin/security/' | relative_url }})
