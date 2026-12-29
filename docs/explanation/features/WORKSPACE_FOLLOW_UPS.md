# Workspace Follow-ups

## Overview

Follow-ups is a list in each group workspace of what the team is still waiting on or looking for. Each one has a title, detail, the person it is assigned to, a due date, tags and a history. A follow-up is open or closed, and nobody can delete one.

**Version implemented: 1.0.467**, with the web search from **1.0.482** and the agents from **1.0.490**

**Dependencies:** group workspaces, Azure Cosmos DB, the new interface (V2).

## Technical specifications

### Who can do what

| Action | Who |
| --- | --- |
| Read the list, add a follow-up, write a note | Every member |
| Edit the title, detail, due date or tags | The Owner, Admins and the person it is assigned to. The person who added it, while it is open |
| Assign it to a member, or to nobody | The Owner and Admins |
| Close or reopen it | The Owner, Admins and the person it is assigned to |
| Delete it | Nobody. Only deleting the group removes it |

Changes need an active group. In a group that is locked or has uploads turned off, members can read the list and nothing else.

In a group that asks for its [workspace agreement](WORKSPACE_AGREEMENTS.md) before opening it, a member accepts the agreement before reading or changing follow-ups, as for prompts. Without that the answer is a 403 with code `workspace_agreement_required`.

The server sends the operations each member may use with every follow-up, and checks them again on each change.

### History

Every change writes a history entry in the same transaction as the change, so neither is saved without the other.

| Entry | Holds |
| --- | --- |
| `created` | Who added it, and who it was assigned to |
| `edited` | Each changed field, with its value before and after |
| `note` | What someone wrote |
| `closed` | The reason and an optional note |
| `reopened` | Who reopened it |
| `finding_linked` | A [monitoring](WORKSPACE_MONITORING.md) finding about it that someone accepted, from 1.0.472. The history links to it from 1.0.473 |

Entries are never changed. The reasons for closing are `resolved`, `no_longer_needed` and `added_by_mistake`.

A change sends the `revision` that was opened. If someone else changed the follow-up since, nothing is saved and the answer is a 409. Adding a note doesn't change the revision.

### Storage

One container, `group_follow_ups`, partitioned by `/group_id`. It holds records of type `follow_up` and `note`. The Bicep and Terraform deployments create it, the application creates it on start if it is missing, and backups include it with the other workspace data.

### API

| Route | Action |
| --- | --- |
| `GET /api/groups/<group_id>/follow-ups` | List. Takes `status`, `assigned_to` (`me` or a user ID), `tag`, `search`, `page` and `page_size` |
| `POST /api/groups/<group_id>/follow-ups` | Add one. Takes `title` (required), `detail`, `due_on`, `tags`, `assigned_to`, `look_outside` and `search_text` |
| `GET /api/groups/<group_id>/follow-ups/options` | The group's tags and, for the Owner and Admins, its members |
| `GET /api/groups/<group_id>/follow-ups/<id>` | One follow-up with its history. Takes `history_limit`, up to 1,000 |
| `PATCH /api/groups/<group_id>/follow-ups/<id>` | Edit. Takes `revision` and the fields that changed. `check_outside_again` goes with a change to the title, the details or the search terms |
| `POST /api/groups/<group_id>/follow-ups/<id>/notes` | Add a note. Takes `text` |
| `POST /api/groups/<group_id>/follow-ups/<id>/close` | Close. Takes `revision`, `reason` and `note` |
| `POST /api/groups/<group_id>/follow-ups/<id>/reopen` | Reopen. Takes `revision` |

Every route answers 404 while the setting is off.

### Limits

| Item | Limit |
| --- | --- |
| Title | 200 characters |
| Detail, and each note | 4,000 characters |
| Closing note | 2,000 characters |
| Tags | 20, from the group's own tags |
| Search terms | 3, of 200 characters each |

### Looking outside the workspace for a follow-up

While the administrator lets monitoring [search the web](WORKSPACE_MONITORING.md#searching-the-web) or [ask the group's agents](WORKSPACE_MONITORING.md#asking-the-groups-agents), **Edit** also has the choices below. Whoever can edit the follow-up can change them, and the history keeps each change.

- **Look for this outside the workspace** (`look_outside`): one switch for the web search and the agents. It shows what applies now. Until someone changes it, that is the choice in the monitoring setup (`null`). After that the follow-up keeps its own choice, `true` or `false`. A follow-up set to `false` is never looked for outside.
- Under the switch, a line for each place says what it gets. The web search gets the search terms, or the title if there aren't any. Each agent gets the title, the details and the search terms. If the setup covers this follow-up in only one of the two, a button adds the other.
- **Search terms** (`search_text`): up to three, one web search each.
- **Review previous results** (`check_outside_again`): offered when an edit changes the title, the details or the search terms. Results that were not relevant before, or whose finding was dismissed, are then judged again.

The list marks each open follow-up with **Web search**, **Agents** or both, for where it is looked for.

### Activity log

Adding, editing, closing and reopening write `follow_up_created`, `follow_up_edited`, `follow_up_closed` and `follow_up_reopened`. The group's Activity section and the activity log in Control Center show them. The records name the fields that changed. The values are in the follow-up's own history.

### Legal hold, archives and group deletion

- **Legal hold:** nothing deletes a single follow-up, and a group on hold can't be deleted, so a held group keeps all of them. The two-person delete of one held item doesn't cover follow-ups: they can't be deleted with or without a hold. The clean-up after a group is deleted checks for a hold as well. Editing isn't blocked, as for prompts, and the history keeps the earlier values.
- **Archived groups:** from the approval of an archive on, every change is refused with a 409 and code `group_archived`. Members can still read the list.
- **Archive packages:** a package holds every follow-up and its history in `follow_ups/`, even while the setting is off. See [Workspace Archive Package](WORKSPACE_ARCHIVE_PACKAGE.md).
- **Group deletion:** the group's follow-ups are deleted after the group. If some can't be, the reason is in the application log, and Control Center reports it to the administrator.

### Configuration

`enable_workspace_follow_ups`, off by default. It needs `enable_group_workspaces`. Turning it off hides the section and keeps the records.

### Files

- `functions_follow_ups_policy.py`: when a group has follow-ups, and what each member may do
- `functions_follow_ups.py`: reading, changing and deleting them
- `route_backend_follow_ups.py`: the API
- `functions_workspace_context.py`: reports the section to the group page
- `v2_ui/src/pages/workspace/FollowUpsSection.tsx` and `FollowUpForm.tsx`: the screen
- `v2_ui/src/lib/followUps.ts`: the requests, the name shown to people and how the history reads

## Usage

1. In Admin Settings, open **Workspaces** and turn on **Follow-ups**.
2. Open a group and choose **Follow-ups**.
3. Select **Add a follow-up**. Say what is missing, and in the details what would settle it.
4. Add notes as you learn more. Close it with a reason when it is settled.

**Open** lists every open follow-up, **Mine** the open ones assigned to you, and **Closed** the rest. The address of the page includes the selected follow-up, so you can send someone a link to it.

## Testing and validation

- `functional_tests/test_workspace_follow_ups.py`: access, roles, limits, history, conflicts, group status, activity, legal hold and group deletion, through the real service and routes
- `functional_tests/test_v2_follow_ups_logic.mjs`: due dates in every time zone, what an edit sends, and how the history reads
- `ui_tests/test_v2_follow_ups.py`: the screen, on a desktop and a phone

### Limitations

- Group workspaces only. Personal and public workspaces don't have the section.
- The classic interface doesn't have it.
- Nobody is notified when a follow-up is assigned to them or becomes due.
- Renaming or deleting one of the group's tags doesn't change follow-ups that already have it.
- Search looks in titles and details, not in notes.
