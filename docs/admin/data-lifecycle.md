---
layout: page
title: "Data lifecycle settings"
description: "Data Lifecycle decides how long conversations and documents are kept, which labels a document can carry, and whether a deleted conversation can still be reviewed."
section: "Administration"
audience: admin
admin_tab: data-lifecycle
---

## What this group controls

Data Lifecycle decides three things about the data people create in SimpleChat:

- **Retention**: how long conversations and documents are kept before they are deleted
  automatically, set separately for personal, group and public workspaces.
- **Classification**: the labels a document can carry, such as *Confidential* or *Public*.
- **Archiving**: whether a deleted conversation is gone or kept for review.

## Why it matters

Retention is the only part of SimpleChat that deletes user data on a schedule without anyone
asking. Classification tells readers and reviewers how sensitive a document is before they open
it. Archiving decides whether a deletion, whether a user made it or retention did, can be
reviewed afterwards. Together they are your organisation's records position, so agree them
with whoever owns that policy before switching anything on.

{% include media.html src="admin/data-lifecycle-overview.png" alt="Screenshot placeholder for the Data Lifecycle group in Admin Settings." title="Data Lifecycle settings" capture="Capture the Data Lifecycle group in Admin Settings showing its tabs." %}

## Before you change anything

- Agree a period for each workspace type with your records owner. Personal drafts, group
  records and organisation-wide knowledge rarely share one answer.
- Decide whether deletions must be reviewable before retention runs. Archiving only covers
  deletions made while it is on.
- Agree the classification labels first. Renaming or removing a label later does not relabel
  the documents that already carry it.

## Retention {#retention}

### Retention Policy {#retention-policy-section}

Retention is switched on separately for each workspace type. Switching a type on lets that
type's owners choose how long their conversations and documents are kept; until they choose,
the organization defaults set here apply. **No automatic deletion** keeps everything, and it is
the starting default for every type.

#### Who chooses the period

| Workspace type | Who chooses | What the period governs |
| --- | --- | --- |
| Personal | Each user, from their own settings | Their documents, and their conversations other than chats grounded in a group or public workspace |
| Group | Group owners and admins | The group's documents, and every conversation grounded in the group, including members' own chats |
| Public | Workspace owners and admins | The workspace's documents, and every conversation grounded in it, including other users' chats with its documents |

A conversation is *grounded* in its primary workspace, which is usually the workspace whose
documents it cited first. That workspace's policy governs the conversation, not its owner's
personal period. Public workspaces have no conversations of their own, so their conversation
period applies only to chats grounded in them. Deleting a public workspace leaves the chats
grounded in it in place, and they return to their owners' personal periods.

If retention is off for a workspace type, nothing grounded in that type is deleted by
retention, including chats that would otherwise have followed an owner's personal period.

#### What a run deletes

- **Conversations** with no activity for longer than their period. With
  [Conversation Archiving](#conversation-archiving-section) on, each is copied to the archive
  before it is removed; with it off, the conversation and its messages are deleted permanently.
- **Documents** not updated for longer than their period. They are always deleted permanently,
  together with their search index entries and stored files.
- **Notifications** follow every run. Users are told about their own items, group members
  through their group, and public workspace managers receive a count of removed conversations.
  The titles of chats grounded in a public workspace go only to each chat's owner, never to the
  workspace's managers.

#### When it runs

Retention runs once a day at the chosen hour, in UTC. The new interface shows the hour on your
own clock beside it, with the last run and the next run.

Saving a new hour, or switching a workspace type on, schedules the next run. Switching every
type off clears it. In the new interface, a save that touches neither leaves a pending run where
it is; the classic page reschedules on every save. The scheduler checks every five minutes, so a
run that is due starts within five minutes.

#### Run now

**Run retention now** deletes everything already past its period without waiting for the daily
run. It opens a review first: choose the workspace types to clean up, check the defaults each
one follows and what happens to conversations given the current archiving setting, then
confirm. The result reports what was removed for each type.

In the new interface:

- Only workspace types whose retention is on in the saved settings can be chosen. The classic
  page's Manual Execution lets you pick a type whose retention is off, and runs it anyway.
- It waits while Retention or archiving changes are unsaved, because a run applies the saved
  settings. Save or discard first.
- A run on a large deployment can take several minutes. If the page stops waiting before the
  run reports back, the run carries on; use **Check again** beside **Last run** to see when it
  finishes.

#### Reset to the defaults

**Reset to the defaults**, called *Force Push Defaults* on the classic page, clears the period
every user, group or public workspace of the chosen types has set, so each follows the
organization defaults again. Nothing is deleted by the reset itself; the next run applies the
defaults. It cannot be undone, because the periods people chose are not kept.

The classic page saves the whole form before pushing. The new interface instead waits until
unsaved Retention changes are saved or discarded, and offers only types whose retention is on.

#### Settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Personal workspaces | Lets each user choose how long their own conversations and documents are kept. | Off | `enable_retention_policy_personal`; "Enable for Personal Workspaces" on the classic page |
| Group workspaces | Lets group owners and admins choose a period for the group and the chats grounded in it. | Off | `enable_retention_policy_group` |
| Public workspaces | Lets public workspace owners and admins choose a period for the workspace's documents and the chats grounded in it. | Off | `enable_retention_policy_public` |
| Default conversation retention (personal) | The conversation period for every user who has not chosen one. | No automatic deletion | `default_retention_conversation_personal` |
| Default document retention (personal) | The document period for every user who has not chosen one. | No automatic deletion | `default_retention_document_personal` |
| Default conversation retention (group) | The conversation period for every group that has not chosen one. | No automatic deletion | `default_retention_conversation_group` |
| Default document retention (group) | The document period for every group that has not chosen one. | No automatic deletion | `default_retention_document_group` |
| Default conversation retention (public) | The period for chats grounded in a public workspace that has not chosen one. | No automatic deletion | `default_retention_conversation_public` |
| Default document retention (public) | The document period for every public workspace that has not chosen one. | No automatic deletion | `default_retention_document_public` |
| Daily run time | The hour, in UTC, at which retention runs each day. | 02:00 UTC | `retention_policy_execution_hour`; a whole hour from 0 to 23. "Scheduled Execution Time" on the classic page |

The defaults offer the same periods in both interfaces: no automatic deletion, 1 to 7 days, 10,
14, 21, 30, 60 and 90 days, six months, one year and two years.

## Classification {#classification}

### Document Classification {#document-classification-section}

Classification lets people label each document with one of a fixed list of categories. The
label shows as a coloured badge on the document, and on the conversations that cite it, so a
reader sees how sensitive the source is before relying on an answer. Documents can be filtered
by it.

These labels support awareness and handling decisions, not permission enforcement.
A Confidential label does not narrow workspace access, and a Public label does
not authorize disclosure or publish the document into a public workspace.

The categories are offered in the order you list them. In the new interface each category is a
row you edit in place: its label, its colour (picked or typed as a hex value), and buttons to
move or remove it. A preview shows the badges as users will see them. The section reads
**Needs configuration** while classification is on with no categories, because users would have
nothing to choose from.

Documents store the label itself rather than a reference to the category. That is why:

- two categories may not share a label, compared without regard to case;
- renaming or removing a category leaves documents that already carry the old label unchanged.

#### Settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Enable Document Classification | Lets users label documents with the categories below. | Off | `enable_document_classification`; capability toggle |
| Categories | The labels and badge colours users choose from, in display order. | None (grey), N/A (grey), Pending (blue) | `document_classification_categories`; labels up to 80 characters, colours as six-digit hex such as `#808080` |

## Archiving {#archiving}

### Conversation Archiving {#conversation-archiving-section}

With archiving on, a deleted conversation and its messages are copied to the archive before
they are removed, and a single deleted message is hidden rather than erased. Deleted messages no
longer appear in the conversation, in search results, or in the context sent to the model.
Archived copies are not shown to users; they are kept for compliance and audit review.

Archiving is not legal hold, an immutable record store, or a tested recovery
mechanism. Plan it separately from [Backup & Recovery]({{ '/admin/backup-recovery/' | relative_url }}).

Retention follows this setting too: conversations past their period are archived before they
are removed. Documents are always deleted permanently, whether archiving is on or off.

**People can search their own conversations** lets a question in chat be answered from the other
conversations the person is in, including the ones shared with them. A person finds only what they can
open at that moment, and nobody can search someone else's conversations with it. The chat page has no
control for it yet, so people won't see a change when you turn it on.

Turning it on creates a search index in Azure AI Search. If that fails, the setting stays off. SimpleChat
then adds everyone's conversations in the background, newest first. In a large deployment that takes a
while, and until it is done an answer says that not every conversation could be searched yet. Each
conversation goes through your embedding model, so expect extra use of that model at first.

When you turn it off, searching and adding stop. The index keeps what it has until you turn the setting on
again or delete the index in Azure. The index isn't in backups, because SimpleChat fills it again. Before
you change the embedding model, turn this off and delete `simplechat-own-conversations-index`.

#### Settings

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| People can search their own conversations | Lets a question in chat be answered from the person's other conversations. | Off | `enable_own_conversation_search`; needs Azure AI Search and an embedding model; capability toggle |
| Archive deleted conversations | Copies deleted conversations and messages to the archive instead of deleting them outright. | Off | `enable_conversation_archiving`; "Enable Conversation Archiving" on the classic page; capability toggle |

#### Workspace conversations

The same section can also record which conversations used each workspace's documents: who, when, the conversation title
and which documents. It never records what was said. An entry stays after its conversation is
deleted, and shows whether the conversation was archived, deleted or removed by retention.

Titles are generated from the conversation, so they can hint at its content. Tell people before
you turn a list on.

Recording starts when the index is turned on. A background task then adds earlier conversations
that saved which documents they used, with approximate dates, and checks for changes once a day.
Entries are not a copy of the conversation: this is not legal hold.

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Record which conversations use workspace documents | Keeps the list for every workspace. Control Center administrators can read it. | Off | `enable_workspace_conversation_usage_index`; capability toggle |
| Personal workspaces can list their conversations | People see conversations that used documents in their personal workspace, including other people's conversations that used a document they shared. | Off | `enable_personal_workspace_conversation_visibility`; needs the index |
| Group owners and admins can list conversations | Owners and Admins see who used the group's documents, when, and the conversation title. | Off | `enable_group_workspace_conversation_visibility`; needs the index |
| Public workspace owners and admins can list conversations | Owners and Admins see who used the workspace's documents, when, and the conversation title. | Off | `enable_public_workspace_conversation_visibility`; needs the index |

**Past conversations**, below the switch, shows how far adding earlier conversations has got, and
can ask for all history to be read again.

The lists are in the new interface: **Conversations** under **Manage** in a workspace, and the
**Conversations** tab of a group or public workspace in Control Center. Every view and export is
recorded in the activity log. While a list is on, people see a notice on the workspace's page and
in chat that says who can list their conversations.

**Legal hold on group workspaces** lets a group's Owner or Admin, or a Control Center
administrator, put a group on hold. The group, its documents, prompts, agent memory,
follow-ups and monitoring findings, and the conversations that used its documents then can't be deleted by people, by retention or by file
sync, whatever the retention periods say. It needs conversation
recording, and neither can be turned off while a group is on hold. Let **Past conversations**
finish before relying on a hold for older conversations. Ending a hold takes two people: one asks,
and another Owner or Admin of the group, or a platform admin, approves it on the **Approvals** page.
One held document, prompt or agent memory can also be deleted while the hold stays, with the same two people.
What an answer already quoted from it stays in the conversation.
In the group, its Owner and Admins use the **Legal hold** section, which also lists the history; in Control Center, use the
group's **Legal hold** tab. To ask for one item, open the document or prompt, marked **Kept: legal hold**, and choose **Ask to delete**. An agent memory is requested through the API; see [Legal Hold](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/LEGAL_HOLD.md).

**Legal workspaces** lets people create a group workspace for an investigation or a case. It is on
legal hold from the moment it is created, and its type can't be changed afterwards. Turn on legal
hold first. The hold of a legal workspace can't be released, even by two people. Deleting one
document, prompt or agent memory needs a second person. For now nobody can delete the workspace
itself, not even an administrator. The conversations that used its documents can't be deleted either, by
people or by retention, unless the workspace keeps its own copy of them (see below). Turning legal workspaces off stops new ones; existing ones stay legal and on hold.

Each legal workspace has case details that its members read and its Owner and Admins edit. **Case
types** is the list they choose a type from, and **Extra case fields** adds your own fields: text, a
date, a number or a choice. Renaming a field keeps its values. Removing a type or a field doesn't
change what cases already have. In Control Center, **Groups** has a **Legal workspaces**
list once there is one. It can be filtered by case status, case type and the date a case was opened,
and sorted by case number or that date. The export has the same columns. Every change to a case is recorded in Activity Logs with the values before and after.

**Keep case conversations with the legal workspace** gives each legal workspace its own copy of the
conversations that use its documents. Members and retention can then remove a conversation, and the
copy stays. A conversation with files or saved analysis results stored outside its messages still
can't be removed. Members see a line in chat while a workspace keeps the conversation. The copy alone
lets nobody read more than before. The copies add writes to Azure Cosmos DB for each turn in a legal workspace.
Turning this off keeps the copies that exist and stops new ones; those conversations then can't be
removed. See [Legal Case Records](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/LEGAL_CASE_RECORDS.md).

**Owner and Admins can read case conversations** lets the Owner and Admins of a legal workspace read that
copy without asking for approval. A conversation opens only if it began after everyone in it accepted the
workspace agreement, and only up to the point where it uses another private source. That includes a
member's own documents, other groups, Microsoft 365, agents and workflows. From version **1.0.484**, chat
asks members before they combine a case with their own documents, another group or another case. If they
agree, the conversation stays readable from there on. If they don't, their message is still sent, and
reading it needs approval. The page shows how many
questions are hidden, and readers can request access to them as described above. Each conversation opened is
recorded in Activity Logs, and nothing is shown if that fails. Members accept the agreement again
before anything opens, and the line in chat tells them who can read.

**Owner and Admins can search case conversations** lets them have a question answered from the conversations
they can read in the legal workspace. Since **1.0.502** the chat API and Orchestrate accept such a question.
The chat page has no control for it yet, so people won't see anything new. Leave it off unless a program of
yours calls the API or you want the index filled ahead of time, because it uses your embedding model and
space in Azure AI Search.

The answer stays with the person who asked. From that question on, their chat can't be shared, and it becomes
part of the case's record, which the Owner and Admins can read. Agents and workflows can't search these
conversations.

Turning it on creates a search index for these conversations in Azure AI Search and adds the existing ones
in the background. If the index can't be created, the setting stays off. Results
are limited to what the person searching can read at that moment, and each search is recorded in Activity
Logs with the words searched. The index isn't in backups, because SimpleChat rebuilds it from
the copies. Before you change the embedding model, turn this off and delete
`simplechat-case-conversations-index`.

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Legal hold on group workspaces | Lets a group be put on hold, so it, its documents and the conversations that used them are kept. | Off | `enable_legal_hold`; needs the index; capability toggle |
| Legal workspaces | Lets people create a group workspace that is on legal hold from the start. The hold can't be released. | Off | `enable_legal_workspaces`; needs legal hold; capability toggle |
| Keep case conversations with the legal workspace | Gives a legal workspace its own copy of the conversations that use it. | Off | `enable_legal_case_records`; needs legal workspaces; capability toggle |
| Owner and Admins can read case conversations | Lets a legal workspace's Owner and Admins read its copy of a conversation, within the limits above. | Off | `enable_legal_case_conversation_reading`; needs the setting above; capability toggle |
| Owner and Admins can search case conversations | Builds a search index of the conversations they can read, and lets the chat API and Orchestrate answer their questions from it. The chat page has no control for it yet. | Off | `enable_case_conversation_search`; needs the setting above, Azure AI Search and an embedding model; capability toggle |
| Require CreateLegalWorkspaces App Role | Narrows creating legal workspaces to holders of the `CreateLegalWorkspaces` role. The rules for creating any group still apply. | Off | `require_member_of_create_legal_workspace`; assign the role in the Enterprise App first |
| Case types | The types a case can be given in its case details. | Empty | `case_types`; shown when legal workspaces are on |
| Extra case fields | Fields added to every legal workspace's case details. | Empty | `case_custom_fields`; shown when legal workspaces are on |

Every member of a legal workspace accepts its agreement before its documents, chats and tools open to
them, the Owner included. The Owner can replace the default text, and everyone then accepts again. Each
acceptance is stored with the person, the time, the version and the words. **Workspace agreements** in the
group workspace settings offers the same to other groups.

**Approved access to group conversations** is for reading a conversation, not only listing it. A
group's Owner or Admin can read one that used the group's documents after a different person
approves. Access is read-only, ends automatically and can be revoked, and every conversation opened is
recorded in Activity Logs. Owners and Admins ask in the group's **Conversations** list, and the
request is decided on the **Approvals** page within three days. A person whose own conversation is in
a request is not shown it and can't decide it, even as an Owner, Admin or administrator. While this is
on, the notice on a group's page and in chat says that an owner or admin can read a conversation if a
different person approves. See
[See which conversations used the group's documents]({{ '/guides/manage-group-workspaces/' | relative_url }}) and
[Conversation Content Access](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/CONVERSATION_CONTENT_ACCESS.md).

| Setting | What it does | Default | Notes |
| --- | --- | --- | --- |
| Approved access to group conversations | Lets approved Owners and Admins read conversations that used the group's documents. Turning it off stops all reading at once. | Off | `enable_workspace_conversation_access_requests`; needs the group list; capability toggle |
| Longest access (days) | The most days one approval can last. Lowering it also shortens access already given. | 30 | `conversation_access_max_days`; 1 to 365 |
| Who can approve | Another Owner or Admin of the group, a platform administrator, or either. When nobody in the group can approve, a platform administrator can. | Either | `conversation_access_second_approver`: `either`, `group` or `platform` |
| Tell people their conversation can be read | Notifies everyone in the conversations when access is approved, without naming the reader. | The approver decides each time | `conversation_access_notify_owner`: `approver_decides`, `always` or `never` |
| What approved readers see | The whole conversation, or only turns that used the group's documents. Documents from other workspaces are never named. | The whole conversation | `conversation_access_content_scope` |

**Hash each document version and show every version** (`enable_document_version_hashes`, off by
default) records the SHA-256 hash of each file as it arrives in a personal, group or public
workspace, with who brought it in, when and how. In the new interface, people can then open the
list of a document's versions from the documents list. Anyone who can see a document can see who
added each version. Turn it on before the files you need hashes for are added: earlier versions
show **Not recorded**. See
[Document Version Hashes](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/DOCUMENT_VERSION_HASHES.md).

**Archiving of group workspaces** (`enable_workspace_archive`, off by default) copies a group's
documents with every version, its prompts, its agent memory, its follow-ups, its monitoring findings
and the conversations that used its documents into one package, with a hash of every file. Before you turn it on:

- Set up and test backup storage in [Backup & Recovery]({{ '/admin/backup-recovery/' | relative_url }}). Packages are kept in the same storage account, in a container of their own. The application doesn't encrypt them, so limit who can read that account.
- Turn on conversation recording and let **Past conversations** finish. An archive can't start before that.
- Decide whether to turn on legal hold. If it is on, a group is placed on hold when its archive is approved, and the hold stays until two people end it. If it is off, the request says that no hold is placed.

Archiving takes two people. The group's Owner or an Admin asks under **Settings** in the group, or
a Control Center administrator asks on the group's **Archive** tab. A different Owner or Admin, or a
platform admin, approves on the **Approvals** page within three days.

After approval:

1. The group becomes read-only. Members can still use its documents in chat, but nobody can add or change documents, tags, sharing, prompts, agent memory or follow-ups, or delete an item on legal hold. Monitoring starts no new run. Let uploads finish first: a document still being processed is listed as a gap.
2. The package is built and every file is read back. If that fails, the group stays read-only so it can be retried. **Stop the archive** puts the group back to the status it had. It does not release the legal hold: that needs its own request and a second person.
3. If something is missing, someone other than the requester chooses **Review missing items**, checks off each reason and accepts them.
4. The group is marked archived, with the package's hash. Members see that it is archived and the date. They don't see who asked, the reason or the case number. The case status of a legal workspace becomes **Archived**.

An archived group stays read-only until a Control Center administrator sets its status to active.
Members can still use its documents in chat. Conversations started after the approval aren't in the package.
Don't change backup storage while a group is being archived: the archive can't go on until it is changed back.
A restore or migration that could write to the group is refused until the archive is finished or stopped.

For a legal workspace, the package also has the case details, the current agreement and the workspace's own
copies of its conversations. It doesn't have the related cases or the record of who accepted the agreement.

Some things can still change after a group is archived. The package keeps its own copy:

- Retention can remove content from an archived group that isn't on legal hold. Keep legal hold on.
- The group's name, logo, members, agents, actions, workflows, identities, endpoints and file sources can be changed.
- An administrator can edit records directly in the database.

The screens are in the new interface. For the package's contents and the API, see
[Workspace Archive Package](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/WORKSPACE_ARCHIVE_PACKAGE.md).

For how the list is kept, see
[Workspace Conversation Usage Index](https://github.com/microsoft/simplechat/blob/main/docs/explanation/features/WORKSPACE_CONVERSATION_USAGE_INDEX.md).

## Common tasks

1. **Keep group records for a year.** Switch **Group workspaces** on, set both group defaults
   to *365 days (1 year)*, and save. Groups that never chose their own period follow it from
   the next run. Outcome to verify: **Next run** shows a time.
2. **Bring every group back to the defaults.** Use **Reset to the defaults**, choose **Group
   workspaces**, and confirm. Outcome to verify: the result reports how many groups were reset.
3. **Clean up now after tightening a default.** Save the new default, then use **Run retention
   now**. Outcome to verify: the result lists what was removed and **Last run** updates.
4. **Add a sensitivity label.** Add a category, give it a unique label and a colour, and save.
   Outcome to verify: the badge appears in the preview and in the document classification
   choices.
5. **Make deletions reviewable.** Switch **Archive deleted conversations** on before retention
   or users delete anything you need to keep.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| **Run now** or **Reset to the defaults** cannot be clicked | There are unsaved Retention changes (or, for a run, an unsaved archiving change), or no workspace type has retention on in the saved settings. | Save or discard the changes, or switch a type on and save. |
| **Next run** says it is not set | Retention was switched on without a run time being saved, so no run has been scheduled yet. | Save the run time again, or let the next run set it. |
| A run removed nothing | No owner chose a period and the defaults keep everything, or nothing is older than its period yet. | Check the defaults shown in the review. |
| Chats grounded in a public workspace stopped following a user's personal period | Since 0.261.272 they follow the public workspace's period, as group-grounded chats follow their group's. | Switch **Public workspaces** on and set a default, or let workspace owners choose. |
| Saving categories fails because two categories share a label | Labels must be unique, without regard to case. | Rename one of them. |
| Deleted conversations disappear permanently | Archiving was off when the deletion happened. | Switch archiving on before relying on review of future deletions. |

## Related

- [Administration settings overview]({{ '/admin/' | relative_url }})
- [Backup & Recovery settings]({{ '/admin/backup-recovery/' | relative_url }})
- [Workspaces settings]({{ '/admin/workspaces/' | relative_url }})
- [Governance settings]({{ '/admin/governance/' | relative_url }})
