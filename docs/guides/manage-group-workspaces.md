---
layout: page
title: "Manage group workspaces"
description: "Use group workspaces for shared documents, prompts, agents, actions, and workflows."
section: "Guides"
audience: user
version: "0.261.428"
---

## What this does

Group workspaces are shared spaces for team documents and reusable AI assets. This guide helps you find or create a group, select it, and use the available workspace tabs.

Choose membership and management roles before adding shared knowledge.
Being able to use a group's documents is different from managing its
members, files, agents, or workflows; the steps below retain those distinctions.

## Why you would use this

Use a group workspace when a team needs common source documents, prompts, agents, and workflows instead of each person maintaining copies. It keeps shared material in one place and lets owners manage contribution; use personal workspaces for private drafts.

## Before you start

- Admins must enable `enable_group_workspaces`; creating groups also depends on `enable_group_creation` and may require `require_member_of_create_group`; see [Workspaces settings]({{ '/admin/workspaces/' | relative_url }}).
- You need group membership, or permission to create groups. From version **0.261.150** you can find, join and create groups in V2; the classic **Profile** page still offers them too.
- Tabs such as **Sync**, **Workflows**, **Agents**, and **Actions** require their own admin toggles.

## Use group workspaces in V2

The shared V2 shell was implemented in version **0.261.127**. It uses the same
grouped navigation and overview as My Workspace.

Open **Group Workspaces**, then choose a group in **Group workspace**. Selection
makes that group active and loads its name, description, owner, role, status,
and available sections. Your saved active group is restored on a later visit.
If no valid selection exists, the page asks you to choose rather than selecting
an arbitrary group.

From version **0.261.371**, leaving a group, being removed from it, or having it
deleted no longer makes its saved active selection block ordinary chat. Legacy
chat and V2 clear the invalid selection when loading chat state or sending a
message. They do not choose a replacement group. You can continue model-only
chat or use an authorized personal/global agent even if you belong to no groups;
the former group's resources remain unavailable.

**Search your groups** searches the full membership list, not just the displayed
page. From version **0.261.162** it ignores case and matches a group's name or
description, like the group directory. A selected group stays selected when
searching or changing result pages.
Section URLs include the group ID, so a bookmark opens the intended group.

### Read overview counts

From version **0.261.310**, the overview shows a count beside each available
resource card, including **Members**, like My workspace. Counts belong to the
selected group and cover the complete visible collection, not just the first
page. Tags count distinct labels; Members counts current members, not pending
join requests. When Actions offers only Call agent tools, its count covers those
tools rather than the full action collection.

A zero means the collection is empty. Counts stay blank while loading; a small
red circled X means that count could not be loaded, without hiding the other
counts or blocking navigation. Returning to Overview or refreshing workspace
access reloads the counts. Locked cards and Settings, Activity, and Statistics
do not show resource counts.

### Find, join, or create a group

From version **0.261.150**, choose **Browse all groups** in the header, or
**Browse the group directory** when no group is selected. The directory has
three views: **All**, **My groups** and **Discover**. Search matches a group's
name or description, and the view, search and page stay in the address, so a
link or the back button returns to the same list.

- **Open** a group you belong to, to go to its workspace.
- **Request to join** a group you don't belong to. An owner or admin approves
  the request in **Members** (from version **0.261.155**), or on the classic
  manage page. **Cancel request** takes it back.
- **Create group** appears when your organization lets you create groups. Give
  it a name of up to 80 characters, and optionally a description. The new
  group's workspace opens, with you as its owner.

The directory shows each group's name, description, member count and owner's
name, and your role or request. It never shows the owner's email.

#### Create a legal workspace

From version **1.0.402**, **Create group** also asks for a **Workspace type** when
your organization uses legal workspaces and lets you create them. Choose
**Legal** for an investigation or a case.

- The workspace is on legal hold from the start, and the hold can't be released.
- Deleting a document, prompt or agent memory needs a second person. The workspace
  itself, and the conversations that use its documents, can't be deleted for now,
  with the exception in the next point. Check what you upload.
- Your organization can have the workspace keep its own copy of the
  conversations that use it. Chat then shows a **Case record** line above the
  message box. You can delete such a conversation from your own list if it has
  no files or saved results, and the workspace keeps its copy.
- The type can't be changed after the workspace is created.
- A bar on every section tells members that the workspace is on hold. **What this
  means** opens the full rules, and for the Owner and Admins a link to **Legal hold**. The directory shows a badge only to members.
- Your organization can also let the workspace's Owner and Admins read its copy of a
  conversation. The agreement and the **Case record** line in chat tell you when they can. See
  [Read a case's conversations](#read-a-cases-conversations).

#### Use a case together with other sources

From version **1.0.484**, chat asks you a question when you press **Send** and your message uses a legal
workspace together with your own documents, another group or another case. It asks only when the
workspace's Owner and Admins can read its conversations.

- **Agree and send** lets the Owner and Admins of the case read the conversation from here on,
  including what it takes from the other sources you see in the question. If you use two cases, the
  Owner and Admins of each can read it.
- **Send without agreeing** sends your message too. The case still keeps a copy, and someone has to get
  approval before reading the conversation from that point on.
- **Go back** returns to your message, so you can change its sources.

You're asked once for each combination in a conversation, and again if you add another source. To answer
differently for the same sources, start a new conversation.

#### Keep the case details

From version **1.0.439**, a legal workspace has a **Case** page under **Manage**. Every member can read it, and
the Owner and Admins can edit it. It holds the case number and title, type, lead
investigator, status, opened and closed dates, records schedule, disposition date,
classification, reference numbers, related cases and any fields your administrators added.

The page starts with a summary and the case's dates. Choose **Edit** on a card to change
that card. A case with nothing in it yet opens every card so you can fill it in at once.

- **Status** is open, cold or closed. Closing a case fills in today's date if you leave
  **Closed** empty.
- **Related cases** offers the legal workspaces you belong to. Other members see a related
  case only if they belong to it too.
- **Disposition date** reminds the Owner and Admins when it arrives. It doesn't delete anything.

#### Accept a workspace agreement

Some groups have an agreement that every member accepts first. A legal workspace always has
one. Open the group, read the text, tick **I have read this agreement** and choose **Accept**. Until then its documents, prompts,
follow-ups, conversations and workflows stay closed to you, and a chat that names the group tells you to
open it. **Members**, **Settings** and, for the Owner and Admins, **Legal hold** stay available. A group can also ask only before you
add documents or chat. Then its overview has **Read and accept the agreement**. If the Owner changes the text, everyone
accepts again.

A workflow or File Sync source runs as a person. If that person hasn't accepted, it doesn't
run, and they get a notification with a link to the group.

As the Owner, write the agreement under **Settings**, **Workspace agreement**. You can use
Markdown. In a group that isn't legal, also choose whether to ask before opening the group,
uploading or chatting. **Review changes** shows what changes and who has to accept before
you save. A new text asks everyone again, you included, and members' scheduled workflows and
File Sync stop until each person accepts.

In a legal workspace, a note tells you when the standard text has changed. Your own text stays
as it is unless you choose **Use it**.

### Browse group documents

Native document browsing is available from version **0.261.128**, with
permission-aware document management added in **0.261.129**.
Choose **Documents** to search by filename/title, use shared-workspace tags and
classification filters, sort results, and page through the group's sources.
Counts describe the whole visible workspace rather than the current page.

Inspect a document for available metadata, its owning/shared-group relationship,
processing or screening status, and **Version history**. Pending shares and held
sources remain restricted and cannot be selected for chat. From version
**0.261.159**, a held document's details explain the hold and offer only the
cleanup the group allows, such as **Delete** for a document your group owns
whose scan was rejected or failed; chat, download, tagging, editing and sharing
wait until a reviewer resolves the hold in Content review. (Content Screening
is withheld from 1.0: upgrading released every held document, so no document is
held in 1.0.) On narrow screens,
use **Filters** and the details toggle to open the same controls in dialogs.

When your administrator has turned on document version hashes, select the arrow
beside a document to see every version: its number, date, size, who added it, how
it arrived, and the SHA-256 hash of the file. Compare the hash with the original
file's to check that they are the same. Versions added before this was turned on
show **Not recorded**. Personal and public workspaces have the same list.

Select eligible documents and choose **Chat** to start a new conversation with
their group/document context attached. From version **0.261.226**, this always
opens a new conversation rather than adding the documents to whichever
conversation was open, and a reply still being written there keeps going.
Current access is checked again before those sources are adopted. This does not
create a group-only retrieval mode or change an existing conversation's
workspace lock.

### Manage group files and tags

Owners, Admins, and DocumentManagers can use the available upload, metadata,
tag, extraction, reprocessing, deletion, and download commands. Each command
also depends on group status and the selected files; readable incoming shares
are not editable source documents. Ordinary User membership stays read-only.
From version **0.261.167**, a member who can't upload sees who can add
documents to an empty group, or why no one can right now, instead of a link to
the classic workspace, which couldn't help either.
On compact screens, **Actions** holds selected-file commands while Upload and
Filters stay directly reachable.

Use **Tags** to create, rename, recolour, or remove the group's vocabulary.
Changes apply to current documents owned by that group, not historical
revisions or incoming shared sources. If propagation or a vocabulary update
only partly succeeds, the old vocabulary can remain until the reported
failures are resolved. If someone else changes the group's tags at the same
moment, the change is refused with "The group's tags or permissions changed.
Refresh and retry.", and nothing is lost by refreshing and trying again. From
version **0.261.168** that's also true of metadata edits and bulk tagging: they
save nothing when refused.

Review each upload/bulk result. Queued extraction or metadata screening is not
finished processing, and a partial outcome is not an instruction to retry the
successful items. Failed metadata saves keep the draft.

Before deleting, confirm the selected files and whether the operation covers
only the current revision or every version. Files managed by sync or linked
to conversations can require additional explicit choices. Historical or
restricted content does not acquire ordinary editing rights merely because it
is visible in the explorer.

Share a document with another group, withdraw a share, accept a document
another group shared with yours, or remove your group's access from the same
explorer (version **0.261.131**). A generated file that a member asked to
publish into the group waits for an owner-side decision, and reviewers approve,
reject or cancel it without leaving the workspace. Group-specific saved views
and content previews remain deferred.

### Keep track of what is missing

When your administrator has turned on **Follow-ups**, choose it to see what the
team is still waiting on or looking for, such as a signed copy or a missing
receipt.

- **Add a follow-up** with a title. The detail, a due date and tags are
  optional. Every member can add one.
- **Add a note** when you learn something. Every member can write notes.
- **Edit** and **Close** are for the Owner, Admins and the person it is
  assigned to. You can also edit one you added while it is open. Owners and
  Admins choose who it is assigned to.
- Closing asks for a reason. A closed follow-up keeps its history and can be
  reopened. Nobody can delete one, so close a mistake as **Added by mistake**.

When a group is archived, follow-ups can still be read but not added or changed.

**Mine** lists the open ones assigned to you. The history shows every change
with who made it, when, and the earlier values. If someone else changes a
follow-up while you edit it, your text stays in the form and you can save again.

### Prompts, actions, and agents

These sections use the same editors as My Workspace. Each one reads and saves
through the selected group, never through whichever group your account last
made active.

- **Prompts** (version **0.261.136**). Owners, Admins, and DocumentManagers
  create, edit, duplicate, and delete the group's prompts while the group is
  active. Everyone in the group can read them and use them in chat. Rewording a
  group prompt in the chat composer applies to that one message and never
  changes the saved prompt.
- **Actions** (version **0.261.137**). Owners and Admins create, edit, test,
  and delete group actions. When an administrator requires it, only the Owner
  can. Everyone else sees read-only details. Actions provided by an
  administrator appear as **Provided · Read only**. From version **0.261.139**
  an action can use one of the group's reusable identities. Saved MCP
  preconfigurations cannot yet be chosen in the group action editor.
- **Agents** (version **0.261.138**). Owners and Admins create, edit, and delete
  group agents, under the same owner-only rule. Everyone in the group can open
  an agent and use it in chat. **Use in chat** opens the agent in its own
  group. An agent's model list, assigned knowledge, actions, and instruction
  drafting are all resolved for the selected group. The model list holds the
  administrator's connections you may use, plus the group's own when allowed.
  From version **0.261.145**, **Discover agents** also works for a
  group-scoped Foundry connection. It needs an Owner or Admin in an active
  group.

From version **0.261.428**, classic group views show capability summaries when
you cannot manage an action or agent. Permitted managers can review non-secret
configuration, but stored credential values remain write-only, including for
Owners and Admins. Leave configured values unchanged to retain them, enter a
replacement, or select an explicit **Clear** control. A required credential may
need a corresponding authentication-mode change before it can be cleared.
See the [credential-editing guidance]({{ '/guides/workspace-agents-and-actions/' | relative_url }}#configure-an-action).

If two people edit the same prompt, action, or agent at once, the second save
is refused and the editor keeps your changes. From version **0.261.152**, when
you refresh a group prompt after that, the other person's changes are loaded
into the fields you didn't touch and your edits are kept. A field you both
changed is named. Identities, endpoints and file sources work the same way. When
group agents are turned off for your organization, the Agents
section is not offered. When only group actions are off, **Actions** keeps the
**Call agent** manager. From version **0.261.166** it reads as read-only, and
offers no choice, when you can't change it: when you don't manage the group's
automation, when the group isn't active, and for everyone when an administrator
has turned group actions off.

### Identities

From version **0.261.139**, Owners, Admins, and DocumentManagers manage the
group's reusable identities in **Identities**. These are the credentials that
File Sync sources and actions use. Stored secrets are never shown; enter a new
value to replace one. A new value only takes effect when the save succeeds. You
cannot delete an identity while a File Sync source or an action still uses it:
the editor lists what uses it, so you can move those to another identity first.
Ordinary members do not see identities.

### Endpoints

From version **0.261.145**, **Endpoints** is native. It lists the model
connections the group owns for its own agents and workflows. These are separate
from the connections an administrator shares with everyone. The section is
offered when your organization allows group endpoints.

- Everyone in the group can open a connection and see its models. Stored keys
  and secrets are never shown.
- Owners and Admins add, edit, enable or disable, and delete connections while
  the group is active. They can also discover a connection's models and test
  chat before saving.
- Editing keeps a stored key unless you enter a new one.
- A connection an agent or workflow still uses can't be deleted. The dialog
  names what uses it, so you can move those to another connection, or disable
  this one instead.
- If someone else changed the connection since you opened it, the save is
  refused and your changes stay in the editor. Choose **Reload latest**: the
  other person's changes fill the fields you didn't touch, your edits stay, and
  any field you both changed is named. Review, then save again.

### File sources

From version **0.261.147**, **File sources** is native. It lists the
connections the group syncs documents from: SMB shares, Azure Files shares and
Azure Blob Storage containers. Owners, Admins, and DocumentManagers manage them
when File Sync is enabled for the group. Ordinary members do not see file
sources.

- In an active group, managers can add, edit, and delete sources, and choose
  **Sync now**. In a locked or uploads-disabled group they get a read-only list.
- The editor can **Test connection** and **Browse** the remote location before
  you save. A source can use one of the group's reusable identities, or
  credentials entered directly. Stored passwords and secrets are never shown;
  leave the field blank to keep one.
- While browsing a saved source, **Ignore** skips a path on the next run, and
  **Restore** brings it back.
- Deleting asks whether to keep the documents the source brought in, or delete
  them too. If only part of a delete succeeds, the section says what was
  removed.
- Each source can show its recent runs.
- From version **0.261.171**, the editor also chooses which folders and files to
  sync (with **Browse**), the fixed tags every synced file gets, how folders
  become tags, and what happens to the SimpleChat copy when a source file is
  deleted.

### Use group tools and manage the workspace

Use **Workflows** for the native workflow editor and run history. From version
**0.261.178**, every member of an active group can run and cancel its
workflows, as in classic; creating, editing and deleting them stays with the
roles allowed to manage group workflows. From version
**0.261.141**, workflow managers can also set a group workflow to run when File
Sync finds changes, or to sync first before each run. From **0.261.144**,
workflow alerts are set up in the same editor; see [Create a workflow]({{ '/guides/create-a-workflow/' | relative_url }}).
From version **0.261.153** every section of the group workspace is native, so
none of them sends you to the classic page. From version **0.261.448**, the
legacy-document upgrade is native as well. When some of the group's documents
were uploaded with an older version, owners, admins and document managers of an
active group see an **Update older group documents** notice at the top of
Documents. **Update now** updates them and reports the result, naming any
document it couldn't update, and **Maybe later** hides the notice until you
open Documents again. The upgrade clears the title, authors, keywords and
abstract of the documents it updates, so extract or edit their metadata
afterwards. The **Classic tools** button is gone.

From version **0.261.165**, a group's settings, activity and statistics are
native too (see **Settings, activity and statistics** below). From version
**0.261.448** the last exits to classic are gone: **Manage group (classic)** no
longer appears for any status, because the owner and admins of a locked,
inactive or unrecognized-status group keep Members, Settings, Activity and
Statistics in V2, and **Delete group** deletes natively. The classic manage page
itself keeps working. From version **0.261.151**, membership
changes made there no longer overwrite each other. For example, two admins
approving and removing members at the same time both take effect. Approving
someone who is already a member no longer adds them twice, and a bulk removal
reports its results correctly. From version **0.261.154**, saving the group's
settings there doesn't undo other changes either. Renaming the group, or
changing its color, logo, download setting or retention periods, keeps a
membership change made at the same moment. Retention can be set back to
**Using organization default**. **Delete group** now asks the owner to remove
the group's documents first when it has any; before, it counted none. From
version **0.261.160**, creating, renaming or deleting a tag in the classic group
workspace also keeps changes made to the group at the same moment.

Save or cancel open changes before switching groups. Navigating away from an
unfinished editor asks whether to discard it. Returning to the browser refreshes
workspace access without replacing a retained draft on a temporary failure.
If access cannot be confirmed, saving is disabled until refresh succeeds.
Revoked membership removes the cached workspace content.

If another tab changes the active group, the current page keeps its explicit
group and explains the difference. **Make this group active** selects it again.
After an uncertain switch, use **Refresh workspace selection** to reconcile the
server's selection without repeating the change.

Public workspaces are native in V2 too; see
[Use public workspaces]({{ '/guides/use-public-workspaces/' | relative_url }}).

### Manage members

From version **0.261.155**, **Members**, under **Manage** in the group's
navigation, lists everyone in the group with their role. Search by name or
email, and filter by role.
- Owners and admins can **Add member** from the directory, **Import CSV** in
  the classic format, change roles, remove members, and approve or reject
  **Requests to join**.
- Select several members to change their role or remove them together. Each
  member's result is shown, and the ones that failed stay selected.
- The owner can **Make owner** another member, which makes you a member.
- Anyone except the owner can **Leave this group**.
- In a locked, inactive or unrecognized-status group, owners and admins still
  see Members, but **Add member** and **Import CSV** are off and a note says why
  (from version **0.261.448**). Changing roles, removing members and reviewing
  requests still work. Other members are told Members isn't available in an
  inactive group.

### Settings, activity and statistics

From version **0.261.165**, **Settings**, **Activity** and **Statistics** sit
under **Manage** beside Members. They're for the group's owner and admins; other
members see them locked, with the reason. From version **0.261.448** they stay
available to the owner and admins when the group is locked, inactive or has an
unrecognized status, with the name, description, colour and logo read-only and
the reason shown.

- **Settings:**
  - the owner edits the group's name, description and colour, with a preview
    of the header, and uploads or removes its logo;
  - owners and admins can turn off file downloads for the group, and set how
    long conversations and documents are kept, when an administrator has turned
    those options on;
  - a control you can't change says why.

  Unsaved edits survive switching browser tabs, and leaving asks first.
  **Discard changes** puts them back to the saved settings. If someone else
  changed the settings meanwhile, your edits are kept on top of theirs.
- **Delete this group** is at the bottom of Settings, for the owner. It shows
  how many documents the group still holds. While it holds any, the group can't
  be deleted, so remove them first. When it holds none, **Delete group** asks
  you to confirm, says that every member loses access right away and that the
  group's conversations, prompts, agents, actions and other saved items are left
  behind rather than deleted with it, and then deletes the group and takes you
  back to your groups (from version **0.261.448**; before, it opened the classic
  page). Save or discard any unsaved settings edits first. If the delete is
  refused, the dialog says why and you can try again.
- **Activity** lists the group's recent events: what happened, who did it and
  when. Choose to show 10, 20 or 50.
- **Statistics** charts the group's documents, token usage and storage over 7,
  30 or 90 days or a custom range. **Export** downloads the same CSV as the
  classic page.

### See which conversations used the group's documents

From version **1.0.356**, **Conversations** sits under **Manage** when an
administrator has turned the list on. It's for the group's owner and admins.

- Each entry shows the title, who had the conversation, when it used the
  group's documents and which ones. It never shows what was said.
- A conversation stays listed after it's archived or deleted, marked with what
  happened to it. **From history** marks one from before the list was turned on;
  its dates are approximate and its turns weren't counted.
- Filter by title, state or date, then choose **Apply**. **Export CSV** downloads
  everything that matches.
- Viewing and exporting are recorded in the activity log, and appear in
  **Activity**.

Everyone who opens the group sees a notice that its conversations can be listed.

### Read a conversation with approval

When an administrator has turned on approved access, an owner or admin can ask to
read conversations in the list. A different person has to approve.

1. In **Conversations**, choose **Ask to read** on each conversation you need. It's
   added to **Your request**, beside the list or, on a small screen, below it. Your
   choices stay while you search or change pages. To ask for every conversation that
   used the group's documents up to now, choose **ask for all of them** there.
2. In **Your request**, enter a reason and, if you have one, a case number. Choose
   how long you need, then choose the **Ask to read** button.
3. The conversations show **Waiting for approval**. The request expires after three
   days if nobody reviews it. To cancel it, choose **Open request** and deny it.
4. Once it's approved, choose **Read** on a conversation. It opens in place of the
   list, with your reason, who approved it and the time left in **Your access**.
   Choose **Back to conversations** to return.

You can read the conversation, but not change, export or join it. Masked text stays
masked, and attached files and images are shown by name only. Every conversation you
open is recorded, and the people in it may be told that it can be read.

**Who can read** lists the access that has been given. Any owner or admin who sees it
can choose **End access**. You can also end your own while you read. If a request or
access covers one of your own conversations, it isn't shown to you.

#### Read a case's conversations

In a legal workspace, your organization can let the Owner and Admins read the workspace's own copy of
its conversations without a request.

1. Open **Conversations** in the workspace and choose one. On a wide screen it opens beside the list.
2. Read it. You can't change, export or join it, and each one you open is recorded.
3. If some questions are hidden, choose **Ask to read** to request access. Someone else reviews your
   request.

A conversation opens only if it began after everyone in it accepted the workspace agreement. From the
point where it uses another private source, such as a member's own documents, nothing more opens unless the member
agreed to it in chat. A conversation that a member removed from their own list stays here.

## Use the classic workspace

1. Open **Profile** and choose **Groups** when you need to create or find a group.
2. Use **Create Group** when permitted, or **Find Group** to locate an existing group.
3. Open **Group Workspaces**.

{% include media.html src="guides/manage-group-workspaces-step-3.png"
                      alt="The Group Workspace page showing the active group banner, the group selector with the viewer's role, and the Documents, Prompts, Identities, Sync, Actions, Agents, and Workflows tabs."
                      title="The group workspace and its tabs"
                      capture="Capture the manage group workspaces task at this step in SimpleChat with realistic sample data and redact secrets." %}

4. Select the active group from the group selector.
5. Use **Documents** to upload, filter, tag, and chat with shared files.

{% include media.html src="guides/manage-group-workspaces-step-5.png"
                      alt="The group Documents tab with search and filter fields expanded, showing filters for file name, author, keywords, abstract, and tags above the shared document list."
                      title="Filtering shared group documents"
                      capture="Capture the manage group workspaces task at this step in SimpleChat with realistic sample data and redact secrets." %}

6. Use **Prompts**, **Sync**, **Workflows**, **Agents**, or **Actions** when those tabs are enabled and your role allows them.

## Verify it worked

The active group name appears, documents load for that group, and group-scoped assets are visible only when the selected group and your role allow them.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Users cannot create groups | Group creation is disabled or the `CreateGroups` role is required | Ask an admin to enable group creation or assign the role. |
| The Sync tab is missing | Group File Sync is disabled | Ask an admin to enable `enable_file_sync` and `enable_file_sync_group`. |

## Related

- [Create a file sync]({{ '/guides/create-a-file-sync/' | relative_url }})
- [Create an agent with actions]({{ '/guides/create-an-agent-with-actions/' | relative_url }})
- [Workspaces settings]({{ '/admin/workspaces/' | relative_url }})
