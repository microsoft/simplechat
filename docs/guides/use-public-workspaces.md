---
layout: page
title: "Use public workspaces"
description: "Browse and manage shared public workspace content when your tenant enables it."
section: "Guides"
audience: user
---

## What this does

Public workspaces make selected documents and prompts available through a shared workspace surface. This guide selects a public workspace, browses documents, and uses filters, tags, and chat actions where your role permits.

{% include media.html id="slide-public-workspaces" %}

Here, **public** means visible to signed-in SimpleChat users, not an
anonymous website. The management roster controls who can curate the
workspace; readers do not need to join that roster to use its published content.

{% include media.html type="video"
                      title="Use public workspaces walkthrough"
                      poster="video-posters/guide-use-public-workspaces.png"
                      capture="Recording planned. Show use public workspaces end to end and explain why this task helps a user." %}

## Why you would use this

Use public workspaces for curated materials intended for a broad audience, such as reference libraries, policies, onboarding packs, or published knowledge collections. They reduce duplicate uploads; use group workspaces instead when membership or contribution must be tighter.

## Before you start

- Admins must enable `enable_public_workspaces`; creation may require `require_member_of_create_public_workspace`; see [Workspaces settings]({{ '/admin/workspaces/' | relative_url }}).
- Your role determines whether you can upload, manage prompts, tag documents, or only browse.
- Downloads and File Sync for public workspaces have separate admin controls.

## Use public workspaces in V2

From version **0.261.175**, **Public Workspaces** in V2 opens a directory of
every public workspace you can discover.
- Switch between **All** and **My workspaces** (the ones you own, administer
  or manage documents in), and search by name, description or id.
- **Open** a workspace to go to its page.
- From **0.261.373**, V2 searches every currently available public workspace.
  There are no Visible for chat switches or saved visibility lists in V2.
  Classic keeps its existing choices, but they do not hide sources from V2.
- The directory and the workspace pages use the names your administrator
  gave public workspaces.

The earlier **0.261.355** compatibility fix treats public workspaces created without a stored status
as active in the directory, consistent with chat and workspace
settings. Classic still lets an eligible workspace be made Visible for chat.
V2 no longer requires that step. Explicit inactive or invalid statuses still
prevent using an unavailable workspace.

Public workspace documents open in the same document explorer as My Workspace
and group workspaces, from version **0.261.132**. Open **Public Workspaces** and
choose a workspace. The address includes the workspace, so a bookmark opens the
same one. Choosing a workspace also makes it your active public workspace for
chat, but the page itself never depends on that selection: every request names
the workspace it is for.

From version **0.261.310**, the overview shows counts for available resource
cards, including Documents, Prompts, File sources, Identities, and Members.
Counts cover the complete collection visible to you in the selected workspace,
not the first page of results. Members counts the workspace's Owner, Admins,
and DocumentManagers, not everyone who can read its published content or pending
requests.
Readers who are not on that roster do not get a Members count.

A zero means the collection is empty. Counts remain blank while loading; a small
red circled X means that particular count could not load. Other counts and
navigation keep working. Returning to Overview or refreshing workspace access
reloads them. Locked cards and Settings, Activity, and Statistics stay uncounted.

- **Browse.** Search, filter, sort, and page through the workspace's documents,
  and inspect a document's details and version history. Every member can do
  this.
- **Manage** (version **0.261.133**). Owners, Admins, and DocumentManagers can
  upload files, edit metadata, and tag documents one at a time or in bulk. They
  can also extract metadata, reprocess a document (including changing its
  extraction mode), and delete the current revision or every version.
  Ordinary members can read documents but cannot change them. From version
  **0.261.186**, everyone who can read the workspace can download its documents
  when the administrator allows downloads for it, as in classic; before, only
  Owners, Admins and DocumentManagers could. From version **0.261.167**, an empty workspace tells them who
  can add documents, or why no one can right now, rather than sending them to
  the classic page.
- **Update older documents** (version **0.261.448**). When some documents were
  uploaded before progress tracking, the workspace's Owner, Admins and
  DocumentManagers see an **Update older public workspace documents** notice at
  the top of Documents while the workspace is active. **Update now** updates
  them and reports the result, naming any document it couldn't update;
  **Maybe later** hides the notice until you open Documents again. The update
  clears the title, authors, keywords and abstract of the documents it updates,
  so extract or edit their metadata afterwards. Documents no longer has a
  **Classic tools** button.
- **Review publish requests** (version **0.261.134**). When someone asks to
  publish a generated file into the workspace, the request waits in the
  explorer. A reviewer approves, rejects, or withdraws it without leaving the
  workspace. From version **0.261.183**, only the Owner, Admins and
  DocumentManagers see a request before it's approved; other readers don't see
  it at all, in V2 or in chat's document picker.

From version **0.261.177**, a public workspace's **Prompts** are in V2 too.
Everyone can read them and use them in chat. Owners, Admins and
DocumentManagers can create, edit and delete them while the workspace is
active. **Use in chat** in V2 is not restricted by classic visibility preferences. The
classic page's prompt changes also need an active workspace from this version.

From version **0.261.179**, the Owner and Admins manage the workspace's
**Members** in V2, under **Manage**: add Admins and DocumentManagers, change
roles, remove members, decide DocumentManager requests, and, for the Owner,
transfer ownership. Nobody can remove themselves. DocumentManagers see members'
names but not their emails. The directory offers **Create** to people allowed
to create public workspaces.

From version **0.261.182**, a workspace's Owner, Admins and DocumentManagers
keep its **Identities** and **Sync** (File Sync sources) in V2, when File Sync
is enabled for the workspace. They can create, edit and delete them, test and
browse connections, and start a sync while the workspace is active. Readers
don't see either section. See
[Create a file sync]({{ '/guides/create-a-file-sync/' | relative_url }}).

From version **0.261.184**, the directory lets you ask to manage a workspace's
documents, and cancel the request, from its row. Its former visibility and
saved-list controls were removed from V2 in **0.261.373**; classic retains them.

The directory's **Chat with all public** action opens a fresh native V2 chat.
From **0.261.395**, its eligible public workspaces become selected source chips,
rather than a separate aggregate-public mode. Wait for those sources to load
before sending; use **Retry sources** after a failed load or **Choose other
sources** to review another selection. If no workspace qualifies, the request
explains the empty scope rather than searching somewhere else.

Open **Documents → Choose sources** to inspect or change the individual public
workspaces, documents, and tags. In Orchestrate, use **Manual controls → Documents**
when available. Selections are additive, so including an entire workspace does
not limit it to another selected document. **Search all documents** instead uses
all accessible workspace scopes within the conversation's lock, not only public
sources. A new ordinary chat starts with document search off. See the
[document-source picker]({{ '/reference/chat-controls/#react-v2-document-source-picker' | relative_url }}).

From version **0.261.185**, the Owner and Admins manage the workspace's
**Settings** (name, description, color and logo for the Owner; file downloads
and retention for both), read its **Activity**, and chart and export its
**Statistics**, which DocumentManagers can also see, under **Manage**. From
version **0.261.448** the Owner also deletes the workspace in V2, from the
bottom of Settings. It shows how many current documents the workspace holds and
won't delete one that still holds any; for an empty one it asks you to confirm,
says that everyone loses access right away and that its prompts, identities and
file sources are left behind rather than deleted with it, then deletes the
workspace and returns you to the list. Save or discard unsaved settings edits
first; if the delete is refused, the dialog says why and you can try again. See
[Workspaces settings]({{ '/admin/workspaces/' | relative_url }}) and
[Data Lifecycle settings]({{ '/admin/data-lifecycle/' | relative_url }}).

From version **0.261.448**, an Owner or Admin can keep managing a public
workspace in V2 after an administrator has made it inactive, or when it has a
status SimpleChat doesn't recognize, so there's no need to go to the classic
page for it. **Members**, **Settings**, **Activity** and **Statistics** stay
available to them, and DocumentManagers keep **Statistics**. In **Members** you
can remove people, decide requests to manage documents and, as the Owner, hand
over ownership. In **Settings** you can still change file downloads and
retention, and the Owner can delete an empty workspace. Documents, Tags,
Prompts and the connection sections stay closed, with the status as the reason,
because the workspace can't be viewed, and nobody can chat with an inactive one.
A locked workspace works the same way for these sections, while its documents
stay readable.

In a locked, inactive or unrecognized-status workspace, adding members,
importing members from a CSV file and changing roles are switched off, and a
note says so, and the Owner's name, description, colour and logo are read-only.
To change them, ask an administrator to make the workspace active again in
Control Center. The classic page doesn't have these limits for the profile and
for adding members.

from version **0.261.448**, a public workspace's **Tags** are in V2 as well, under
**Documents** in the workspace navigation. Everyone who can read the workspace
can browse its tags and see how many documents carry each one. Owners, Admins
and DocumentManagers of an active workspace can also create, recolour, rename,
merge and delete tags; in a locked or upload-disabled workspace the page says
that tag management isn't available and offers browsing only. A change rewrites
only each document's current version, so earlier versions keep their tags. See
[Create and manage tags]({{ '/guides/create-and-manage-tags/' | relative_url }}).

Sharing a public document with other workspaces is not available.

From version **0.261.173**, the classic public workspace pages save changes
conditionally. If someone else changes the same workspace at that moment, a
save that can't be applied answers "The public workspace changed while your
request was being saved. Try again." Nothing else is lost, so try again.

### See which conversations used the workspace's documents

From version **1.0.356**, the owner and admins find **Conversations** under
**Manage** when an administrator has turned the list on. It shows who used the
workspace's documents, when, in which conversation and which documents, never
what was said. Filter it, or choose **Export CSV**. Viewing and exporting are
recorded in the activity log, and everyone who opens the workspace sees a notice
that its conversations can be listed.

## Use the classic workspace

1. Open **Public Workspaces**.
2. Use **Select a workspace...** to choose the public workspace.
3. Review the role indicator.

{% include media.html src="guides/use-public-workspaces-step-3.png"
                      alt="The Public Workspace Directory listing available public workspaces with per-workspace visibility and Chat buttons, plus controls for saving and loading curated visibility lists."
                      title="Use public workspaces step 3"
                      capture="Capture the use public workspaces task at this step in SimpleChat with realistic sample data and redact secrets." %}

4. On **Documents**, use **Show Search/Filters** to search by file name, title, classification, author, keywords, abstract, or tags.
5. Switch between **List**, **Cards**, **Folders**, and **Folders + Cards** views as needed.

{% include media.html src="guides/use-public-workspaces-step-5.png"
                      alt="A public workspace in Cards view, showing the List, Cards, Folders and Folders + Cards view switcher above document cards that each carry status, version, page count, tags, and Chat and Edit actions."
                      title="Use public workspaces step 5"
                      capture="Capture the use public workspaces task at this step in SimpleChat with realistic sample data and redact secrets." %}

6. If permitted, upload files, select documents, use **Chat with Selected**, or manage prompts from **Prompts**.

### Choose which public workspaces classic chat uses

From version **1.0.182**, the classic **Public Directory** shows every public
workspace as visible for chat until you change one, because that is what classic
chat uses when you haven't chosen. Your first change saves the choice for every
workspace, so the ones you didn't touch stay as they were.

**All Visible**, **All Hidden**, a loaded list and **Chat with All** each save once.
If a save fails, the directory says so and shows what is actually saved. Opening
chat from a public workspace's documents no longer narrows chat to that one
workspace when you had never chosen.

## Verify it worked

From version **0.261.347**, chat's **Documents** picker searches public documents
by filename or title across the eligible current revisions before paging the
results. A document does not need a generated title to match its filename.
From **0.261.373**, the ordinary V2 picker ignores classic visibility preferences,
so a processed public guide can be selected alongside personal and group sources
without changing any directory preference. Classic retains its saved visibility
defaults.

If a source request fails, **Documents** and `#` suggestions name the unavailable
source and offer **Retry sources**. Results from successful sources remain usable.
An empty search is not evidence that access was denied.

Document details show **Metadata analysis** separately from content processing.
Failed or empty analysis keeps existing metadata and does not make successfully
indexed content unsearchable. An authorized manager can choose **Retry metadata
analysis** while metadata extraction is enabled. Content screening and generated
artifact approval still determine whether the document's content can be used.

The selected public workspace shows owner, description, role, documents, and prompts. A chat started with selected documents uses public workspace files as context.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| You cannot upload or manage prompts | Your role does not allow management | Ask the public workspace owner to update your role. |
| You cannot add members, import a CSV file, change roles or edit the name and logo | The workspace is locked, inactive or has a status SimpleChat doesn't recognize | Ask an administrator to make the workspace active again in Control Center. Removing members and deciding requests still work. |
| Public workspace navigation is missing | Public workspaces are disabled | Ask an admin to enable `enable_public_workspaces`. |

## Related

- [Use tags in chat]({{ '/guides/use-tags-in-chat/' | relative_url }})
- [Create a file sync]({{ '/guides/create-a-file-sync/' | relative_url }})
- [Workspaces settings]({{ '/admin/workspaces/' | relative_url }})
